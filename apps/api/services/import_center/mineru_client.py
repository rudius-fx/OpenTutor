"""v0.31.0 MinerU Open API v4 异步文档解析客户端（扫描件 PDF → 高精度连续 Markdown/LaTeX）。

安全与健壮性设计：
1. 所有外部请求 URL（mineru_api_base / 预签名 PUT URL / full_zip_url）均强制校验 https，
   并通过 ``PublicHTTPTransport(allow_private=False)`` 阻断 SSRF；
2. 预签名 OSS ``PUT`` 上传与 ZIP 下载全程 1MB 流式读写，绝不整文件进内存；
   且 ``PUT`` 严禁附带 ``Authorization`` / ``Content-Type`` 头（防止 OSS 403 SignatureDoesNotMatch）；
3. 严格校验 MinerU 业务 JSON ``code == 0``，支持 ``page_ranges`` 兼容降级与实时页级进度回调；
4. 临时 ZIP 在 ``try/finally`` 中强制清理，解压前做条目数/未压缩体积/路径穿越防护；
5. 解析结果按 ``{stem}.p{start}-{end}.{model_version}.mineru.md`` 原子落盘缓存，避免重复消耗额度。
"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
import tempfile
import time
from typing import Any, Awaitable, Callable
from urllib.parse import urlparse
import uuid
import zipfile

import httpx

from config import settings
from libs.exceptions import ExternalServiceError, ValidationError
from services.browser.public_http import PublicHTTPTransport
from services.practice.importer import ImportJobCancelledError

logger = logging.getLogger(__name__)

_STREAM_CHUNK_BYTES = 1024 * 1024  # 1 MB
_MAX_ZIP_DOWNLOAD_BYTES = 200 * 1024 * 1024  # 200 MB
_MAX_ZIP_ENTRIES = 5000
_MAX_ZIP_UNCOMPRESSED_BYTES = 300 * 1024 * 1024  # 300 MB
_POLL_INTERVAL_SECONDS = 4.0
_MAX_POLL_SECONDS = 1800.0  # 30 分钟上限，适配 300+ 页整本教材


def _resolve_effective_mineru_config() -> tuple[str, str]:
    """按当前请求/任务上下文解析 MinerU Token 与解析版本（personal > shared > none）。"""
    from services.llm.context import get_llm_context

    ctx = get_llm_context()
    if ctx is not None:
        if ctx.mineru_source == "none" or not ctx.mineru_token:
            return "", "vlm"
        ver = (ctx.mineru_model_version or "vlm").strip().lower()
        return ctx.mineru_token.strip(), ver if ver in {"vlm", "pipeline"} else "vlm"

    token = (getattr(settings, "mineru_api_token", "") or "").strip()
    ver = (getattr(settings, "mineru_model_version", "vlm") or "vlm").strip().lower()
    return token, ver if ver in {"vlm", "pipeline"} else "vlm"


def is_mineru_configured() -> bool:
    """检查当前上下文是否具备可用 MinerU API Token（禁止无授权用户动用全局 Token）。"""
    token, _ = _resolve_effective_mineru_config()
    return bool(token)


def _validate_https_url(url: str, label: str) -> str:
    parsed = urlparse((url or "").strip())
    if parsed.scheme != "https" or not parsed.netloc:
        raise ValidationError(f"Invalid {label}: HTTPS URL required.")
    return url.strip()


def _cache_path_for(
    file_path: Path,
    page_start: int | None,
    page_end: int | None,
    total_pages: int | None,
    model_version: str,
) -> Path | None:
    upload_root = Path(settings.upload_dir).resolve()
    resolved_src = file_path.resolve()
    if not resolved_src.is_relative_to(upload_root):
        return None
    if page_start is None and page_end is None:
        range_tag = "all"
    elif total_pages and (page_start or 1) == 1 and (page_end or total_pages) == total_pages:
        range_tag = "all"
    else:
        range_tag = f"p{page_start or 1}-{page_end or 'end'}"
    safe_ver = "pipeline" if model_version == "pipeline" else "vlm"
    candidate = (resolved_src.parent / f"{resolved_src.stem}.{range_tag}.{safe_ver}.mineru.md").resolve()
    if not candidate.is_relative_to(upload_root):
        return None
    return candidate


def _write_cache_atomic(cache_path: Path, text: str) -> None:
    tmp_path = cache_path.with_suffix(cache_path.suffix + f".tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}")
    try:
        tmp_path.write_text(text, encoding="utf-8")
        os.replace(tmp_path, cache_path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


async def _iter_file_chunks(file_path: Path):
    """以 1MB 块异步流式读取本地大文件，避免整文件常驻内存。"""
    with file_path.open("rb") as fh:
        while True:
            chunk = await asyncio.to_thread(fh.read, _STREAM_CHUNK_BYTES)
            if not chunk:
                break
            yield chunk


def _extract_markdown_from_zip(zip_path: Path) -> str:
    """带 zip-bomb 与路径穿越防护的 MinerU 结果包 Markdown 提取。"""
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            infos = zf.infolist()
            if len(infos) > _MAX_ZIP_ENTRIES:
                raise ExternalServiceError(
                    service="MinerU",
                    message=f"MinerU result archive has too many entries ({len(infos)}).",
                )
            total_uncompressed = 0
            md_candidates: list[zipfile.ZipInfo] = []
            for info in infos:
                if info.filename.startswith("/") or ".." in Path(info.filename).parts:
                    raise ExternalServiceError(
                        service="MinerU",
                        message="MinerU result archive contains unsafe path.",
                    )
                total_uncompressed += info.file_size
                if total_uncompressed > _MAX_ZIP_UNCOMPRESSED_BYTES:
                    raise ExternalServiceError(
                        service="MinerU",
                        message="MinerU result archive exceeds uncompressed size safety limit.",
                    )
                if info.filename.lower().endswith(".md") and not info.is_dir():
                    md_candidates.append(info)

            if not md_candidates:
                raise ExternalServiceError(
                    service="MinerU",
                    message="MinerU result archive contains no Markdown file.",
                )

            # 优先选择 full.md，其次选体积最大的 .md
            target = next(
                (m for m in md_candidates if Path(m.filename).name.lower() == "full.md"),
                max(md_candidates, key=lambda m: m.file_size),
            )
            raw_bytes = zf.read(target)
            return raw_bytes.decode("utf-8", errors="replace").strip()
    except zipfile.BadZipFile as exc:
        raise ExternalServiceError(
            service="MinerU",
            message="MinerU returned a corrupted ZIP archive.",
        ) from exc


def _create_async_client(timeout: float) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=PublicHTTPTransport(allow_private=False),
        timeout=timeout,
        follow_redirects=False,
        trust_env=False,
    )


async def _request_batch_upload_url(
    client: httpx.AsyncClient,
    *,
    api_base: str,
    auth_headers: dict[str, str],
    filename: str,
    is_ocr: bool,
    language: str,
    model_version: str,
    page_ranges: str | None,
) -> tuple[str, str]:
    file_entry: dict[str, Any] = {
        "name": filename,
        "is_ocr": is_ocr,
    }
    if page_ranges:
        file_entry["page_ranges"] = page_ranges

    payload: dict[str, Any] = {
        "enable_formula": True,
        "enable_table": True,
        "language": language,
        "model_version": model_version,
        "files": [file_entry],
    }

    resp = await client.post(f"{api_base}/file-urls/batch", headers=auth_headers, json=payload)
    if resp.status_code >= 400:
        raise ExternalServiceError(
            service="MinerU",
            message=f"MinerU batch init failed (HTTP {resp.status_code}): {resp.text[:240]}",
        )
    data = resp.json()
    code = data.get("code")
    if code != 0:
        msg = str(data.get("msg") or data.get("message") or data)
        # 若因 page_ranges 不兼容报错，交由调用方识别并降级重试
        raise ExternalServiceError(service="MinerU", message=f"MinerU API error (code={code}): {msg}")

    inner = data.get("data") or {}
    batch_id = str(inner.get("batch_id") or "").strip()
    file_urls = inner.get("file_urls") or inner.get("files") or inner.get("file_window") or []
    upload_url = ""
    if file_urls:
        first = file_urls[0]
        if isinstance(first, str):
            upload_url = first
        elif isinstance(first, dict):
            upload_url = str(first.get("url") or first.get("upload_url") or "")
    if not batch_id or not upload_url:
        raise ExternalServiceError(
            service="MinerU",
            message="MinerU batch init returned empty batch_id or upload_url.",
        )
    return batch_id, _validate_https_url(upload_url, "MinerU upload URL")


async def parse_pdf_via_mineru(
    file_path: Path,
    filename: str,
    *,
    page_start: int | None = None,
    page_end: int | None = None,
    total_pages: int | None = None,
    is_ocr: bool = True,
    language: str = "ch",
    on_progress: Callable[[str], Awaitable[None]] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
) -> str:
    """通过 MinerU Open API v4 将 PDF 解析为整本带标准 LaTeX 的连续 Markdown。"""
    token, model_version = _resolve_effective_mineru_config()
    if not token:
        raise ValidationError("MinerU API token is not configured.")

    api_base = _validate_https_url(
        (getattr(settings, "mineru_api_base", "") or "https://mineru.net/api/v4").rstrip("/"),
        "MinerU API base URL",
    )

    cache_path = _cache_path_for(file_path, page_start, page_end, total_pages, model_version)
    if cache_path is not None and cache_path.exists():
        cached_text = await asyncio.to_thread(cache_path.read_text, "utf-8")
        if cached_text.strip():
            if on_progress:
                await on_progress(f"命中 MinerU 缓存：{filename}")
            return cached_text

    # 仅在选定子页码范围时传 page_ranges；全本时不传
    page_ranges: str | None = None
    if page_start is not None or page_end is not None:
        s = page_start or 1
        e = page_end or total_pages
        if e is not None and not (total_pages and s == 1 and e == total_pages):
            page_ranges = f"{s}-{e}"

    auth_headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }

    if is_cancelled and is_cancelled():
        raise ImportJobCancelledError("MinerU parsing cancelled.")

    async with _create_async_client(timeout=60.0) as api_client:
        if on_progress:
            await on_progress(f"MinerU 申请上传通道：{filename}")
        try:
            batch_id, upload_url = await _request_batch_upload_url(
                api_client,
                api_base=api_base,
                auth_headers=auth_headers,
                filename=filename,
                is_ocr=is_ocr,
                language=language,
                model_version=model_version,
                page_ranges=page_ranges,
            )
        except ExternalServiceError as exc:
            if page_ranges and "page_range" in exc.message.lower():
                logger.warning("MinerU rejected page_ranges=%s, retrying full document", page_ranges)
                batch_id, upload_url = await _request_batch_upload_url(
                    api_client,
                    api_base=api_base,
                    auth_headers=auth_headers,
                    filename=filename,
                    is_ocr=is_ocr,
                    language=language,
                    model_version=model_version,
                    page_ranges=None,
                )
            else:
                raise

    if is_cancelled and is_cancelled():
        raise ImportJobCancelledError("MinerU parsing cancelled.")

    # Step 2: 流式 PUT 上传至预签名 OSS URL（绝不带 Authorization 与 Content-Type 头）
    if on_progress:
        await on_progress(f"MinerU 上传文件：{filename}")
    file_size = file_path.stat().st_size
    async with _create_async_client(timeout=300.0) as put_client:
        put_resp = await put_client.put(
            upload_url,
            content=_iter_file_chunks(file_path),
            headers={"Content-Length": str(file_size)},
        )
        if put_resp.status_code not in (200, 201, 204):
            raise ExternalServiceError(
                service="MinerU",
                message=f"MinerU OSS upload failed (HTTP {put_resp.status_code}): {put_resp.text[:240]}",
            )

    # Step 3: 轮询解析状态
    started_at = time.monotonic()
    full_zip_url = ""
    async with _create_async_client(timeout=60.0) as poll_client:
        while True:
            if is_cancelled and is_cancelled():
                raise ImportJobCancelledError("MinerU parsing cancelled.")
            if (time.monotonic() - started_at) > _MAX_POLL_SECONDS:
                raise ExternalServiceError(
                    service="MinerU",
                    message=f"MinerU parsing timed out after {int(_MAX_POLL_SECONDS // 60)} minutes.",
                )

            poll_resp = await poll_client.get(
                f"{api_base}/extract-results/batch/{batch_id}",
                headers=auth_headers,
            )
            if poll_resp.status_code >= 400:
                await asyncio.sleep(_POLL_INTERVAL_SECONDS)
                continue

            poll_json = poll_resp.json()
            if poll_json.get("code") != 0:
                raise ExternalServiceError(
                    service="MinerU",
                    message=f"MinerU poll error (code={poll_json.get('code')}): {poll_json.get('msg')}",
                )

            inner = poll_json.get("data") or {}
            extract_list = inner.get("extract_result") or []
            item = extract_list[0] if extract_list else {}
            state = str(item.get("state") or inner.get("state") or "pending").lower()

            progress = item.get("extract_progress") if isinstance(item.get("extract_progress"), dict) else {}
            done_p = progress.get("extracted_pages")
            tot_p = progress.get("total_pages")
            if on_progress:
                if done_p is not None and tot_p:
                    await on_progress(f"MinerU 高精度解析：{filename}（{done_p}/{tot_p} 页）")
                else:
                    await on_progress(f"MinerU 高精度解析中（{state}）：{filename}")

            if state == "done":
                full_zip_url = str(item.get("full_zip_url") or "").strip()
                if not full_zip_url:
                    raise ExternalServiceError(
                        service="MinerU",
                        message="MinerU finished without returning full_zip_url.",
                    )
                full_zip_url = _validate_https_url(full_zip_url, "MinerU result ZIP URL")
                break
            if state == "failed":
                err_msg = str(item.get("err_msg") or inner.get("err_msg") or "Unknown MinerU error")
                raise ExternalServiceError(service="MinerU", message=f"MinerU extraction failed: {err_msg}")

            await asyncio.sleep(_POLL_INTERVAL_SECONDS)

    # Step 4: 流式下载结果 ZIP（带体积上限与 try/finally 临时文件清理）
    if on_progress:
        await on_progress(f"MinerU 下载解析结果：{filename}")
    fd, tmp_zip_str = tempfile.mkstemp(prefix="mineru_", suffix=".zip")
    os.close(fd)
    tmp_zip_path = Path(tmp_zip_str)
    try:
        downloaded = 0
        async with _create_async_client(timeout=300.0) as dl_client:
            async with dl_client.stream("GET", full_zip_url) as dl_resp:
                if dl_resp.status_code >= 400:
                    raise ExternalServiceError(
                        service="MinerU",
                        message=f"Failed to download MinerU result ZIP (HTTP {dl_resp.status_code}).",
                    )
                with tmp_zip_path.open("wb") as out_f:
                    async for chunk in dl_resp.aiter_bytes(_STREAM_CHUNK_BYTES):
                        if is_cancelled and is_cancelled():
                            raise ImportJobCancelledError("MinerU download cancelled.")
                        downloaded += len(chunk)
                        if downloaded > _MAX_ZIP_DOWNLOAD_BYTES:
                            raise ExternalServiceError(
                                service="MinerU",
                                message="MinerU result ZIP exceeds 200MB safety limit.",
                            )
                        out_f.write(chunk)

        markdown_text = await asyncio.to_thread(_extract_markdown_from_zip, tmp_zip_path)
    finally:
        if tmp_zip_path.exists():
            try:
                tmp_zip_path.unlink()
            except OSError:
                pass

    if cache_path is not None and markdown_text.strip():
        try:
            await asyncio.to_thread(_write_cache_atomic, cache_path, markdown_text)
        except Exception:
            logger.warning("Failed to write MinerU markdown cache %s", cache_path, exc_info=True)

    return markdown_text

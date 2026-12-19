"""v0.24.0 P6 扩展输入（Excel .xlsx / Anki .apkg 手写解析 / 图片 VLM 直读）后端测试。"""

from __future__ import annotations

from contextlib import closing
import io
import json
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import uuid
import zipfile

from httpx import ASGITransport, AsyncClient
import openpyxl
from PIL import Image
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool
import zstandard as zstd

from database import get_db
from libs.exceptions import ValidationError
from main import app
from models.content import CourseContentTree
from models.course import Course
from routers import auth as auth_routes
from services.auth import dependency, jwt as token_service
from services.llm.litellm_client import _build_litellm_user_content
from services.practice import import_jobs, input_parsers
from services.sqlite_migrations import upgrade_sqlite

SECRET = "opentutor-p6-input-ext-secret-32b"  # pragma: allowlist secret
OWNER_EMAIL = "p6_owner@example.com"
PASSWORD = "correct horse battery"  # pragma: allowlist secret


@pytest_asyncio.fixture
async def api(tmp_path, monkeypatch):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'p6_inputs.db'}",
        poolclass=NullPool,
        connect_args={"check_same_thread": False},
    )
    await upgrade_sqlite(engine)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async def _override_get_db():
        async with factory() as session:
            yield session

    settings = SimpleNamespace(
        auth_enabled=True,
        deployment_mode="single_user",
        jwt_secret_key=SECRET,
        jwt_algorithm="HS256",
        jwt_access_token_expire_minutes=30,
        jwt_refresh_token_expire_days=7,
    )
    monkeypatch.setattr(auth_routes, "settings", settings)
    monkeypatch.setattr(dependency, "settings", settings)
    monkeypatch.setattr(token_service, "settings", settings)

    app.dependency_overrides[get_db] = _override_get_db
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            yield SimpleNamespace(client=client, factory=factory)
    finally:
        await import_jobs.cancel_all_import_jobs()
        app.dependency_overrides.pop(get_db, None)
        await engine.dispose()


async def _register_owner(client: AsyncClient) -> tuple[uuid.UUID, dict[str, str]]:
    reg = await client.post(
        "/api/auth/register",
        json={"email": OWNER_EMAIL, "password": PASSWORD, "name": "P6 Owner"},
    )
    assert reg.status_code == 201, reg.text
    login = await client.post(
        "/api/auth/login",
        json={"email": OWNER_EMAIL, "password": PASSWORD},
    )
    assert login.status_code == 200, login.text
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    me = await client.get("/api/auth/me", headers=headers)
    assert me.status_code == 200
    return uuid.UUID(me.json()["id"]), headers


def _make_xlsx_bytes() -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "单选题"
    ws.append(["题干", "题型", "选项A", "选项B", "选项C", "选项D", "答案", "解析", "知识点", "难度"])
    ws.append([
        "TCP 位于 OSI 哪一层？",
        "单选题",
        "网络层",
        "传输层",
        "应用层",
        "物理层",
        "B",
        "TCP 是传输层面向连接协议。",
        "TCP/IP,传输层",
        "1",
    ])
    ws2 = wb.create_sheet("判断题")
    ws2.append(["question", "question_type", "correct_answer", "explanation"])
    ws2.append(["UDP 是无连接协议。", "tf", "True", "UDP 无需握手。"])
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


def _make_anki_sqlite_bytes(rows: list[tuple[str, str]]) -> bytes:
    with tempfile.TemporaryDirectory() as td:
        db_path = Path(td) / "col.sqlite"
        with closing(sqlite3.connect(db_path)) as conn:
            conn.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, flds TEXT, tags TEXT)")
            for idx, (flds, tags) in enumerate(rows, start=1):
                conn.execute("INSERT INTO notes (id, flds, tags) VALUES (?, ?, ?)", (idx, flds, tags))
            conn.commit()
        return db_path.read_bytes()


def _make_apkg_bytes(
    rows: list[tuple[str, str]],
    *,
    db_name: str = "collection.anki21",
    compress_zstd: bool = False,
    corrupt_zstd: bool = False,
    include_placeholder_anki2: bool = False,
) -> bytes:
    sqlite_bytes = _make_anki_sqlite_bytes(rows)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        if compress_zstd:
            payload = b"not-a-zstd-frame" if corrupt_zstd else zstd.ZstdCompressor().compress(sqlite_bytes)
            zf.writestr(db_name, payload)
        else:
            zf.writestr(db_name, sqlite_bytes)
        if include_placeholder_anki2:
            placeholder = _make_anki_sqlite_bytes([("Please update Anki\x1fUpgrade required", "")])
            zf.writestr("collection.anki2", placeholder)
    return buf.getvalue()


def _make_png_bytes(width: int = 320, height: int = 240, *, rgba: bool = False) -> bytes:
    mode = "RGBA" if rgba else "RGB"
    color = (120, 180, 240, 200) if rgba else (120, 180, 240)
    img = Image.new(mode, (width, height), color=color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_parse_xlsx_bytes_and_invalid_signature():
    items = input_parsers.parse_xlsx_bytes(_make_xlsx_bytes())
    assert len(items) == 2
    assert items[0]["question"] == "TCP 位于 OSI 哪一层？"
    assert items[0]["options"] == {"A": "网络层", "B": "传输层", "C": "应用层", "D": "物理层"}
    assert items[0]["correct_answer"] == "B"
    assert items[1]["question"] == "UDP 是无连接协议。"

    with pytest.raises(ValidationError):
        input_parsers.parse_xlsx_bytes(b"not-a-zip-file")


def test_parse_apkg_basic_cloze_zstd_and_no_placeholder_fallback():
    rows = [
        ("<b>什么是 OSI？</b>[sound:a.mp3]\x1f开放系统互连模型<br>共 7 层\x1f补充解析", " 计算机网络 marked leech "),
        ("C++ 动态数组是 {{c1::std::vector}}，复杂度 {{c2::O(1)::均摊}}。", " 数据结构 "),
        ("仅单字段非Cloze应跳过", " tag1 "),
    ]
    apkg = _make_apkg_bytes(rows, db_name="collection.anki21b", compress_zstd=True, include_placeholder_anki2=True)
    cards, warnings = input_parsers.parse_apkg_bytes(apkg)
    assert len(cards) == 2
    assert cards[0].front == "什么是 OSI？"
    assert "开放系统互连模型" in cards[0].back
    assert cards[0].extra == "补充解析"
    assert cards[0].tags == ["计算机网络"]
    assert cards[1].is_cloze is True
    assert "_____" in cards[1].front
    assert "均摊" in cards[1].front
    assert "std::vector" in cards[1].back
    assert "O(1)" in cards[1].back
    assert "apkg_skipped_incomplete:1" in warnings

    # collection.anki21b 损坏时绝不可静默降级读取占位 collection.anki2
    corrupt_apkg = _make_apkg_bytes(
        rows,
        db_name="collection.anki21b",
        compress_zstd=True,
        corrupt_zstd=True,
        include_placeholder_anki2=True,
    )
    with pytest.raises(ValidationError, match="anki21b"):
        input_parsers.parse_apkg_bytes(corrupt_apkg)


def test_image_prepare_resizes_and_litellm_multimodal_payload():
    big_png = _make_png_bytes(3000, 1500, rgba=False)
    prepared = input_parsers.prepare_image_for_vlm("photo.png", big_png)
    assert prepared["media_type"] == "image/jpeg"
    assert len(prepared["data"]) > 0

    alpha_png = _make_png_bytes(400, 300, rgba=True)
    prepared_alpha = input_parsers.prepare_image_for_vlm("alpha.png", alpha_png)
    assert prepared_alpha["media_type"] == "image/png"

    content = _build_litellm_user_content("Extract", [prepared_alpha])
    assert isinstance(content, list)
    assert content[0] == {"type": "text", "text": "Extract"}
    assert content[1]["type"] == "image_url"
    assert content[1]["image_url"]["url"].startswith("data:image/png;base64,")


@pytest.mark.asyncio
async def test_vlm_vision_unsupported_400_restores_health_and_raises_validation_error(monkeypatch):
    class _TextOnlyClient:
        provider_name = "deepseek"

        def __init__(self):
            self.is_healthy = True

        def mark_unhealthy(self, reason: str) -> None:
            self.is_healthy = False

        def mark_healthy(self) -> None:
            self.is_healthy = True

        async def chat(self, system_prompt, user_message, images=None, *, temperature=None):
            self.mark_unhealthy("400 unknown variant image_url")
            err = RuntimeError("Error code: 400 - unknown variant `image_url`, expected `text`")
            setattr(err, "status_code", 400)
            raise err

    fake_client = _TextOnlyClient()
    monkeypatch.setattr(input_parsers, "get_llm_client", lambda: fake_client)

    with pytest.raises(ValidationError, match="does not support image vision input"):
        await input_parsers.extract_problems_from_image({"data": "abc", "media_type": "image/jpeg"})
    # 关键防线：主模型健康状态必须恢复，绝不误触发全局熔断
    assert fake_client.is_healthy is True


@pytest.mark.asyncio
async def test_api_xlsx_apkg_and_vlm_image_end_to_end(api, monkeypatch):
    user_id, headers = await _register_owner(api.client)
    async with api.factory() as db:
        course = Course(user_id=user_id, name="计算机网络")
        db.add(course)
        await db.flush()
        node = CourseContentTree(course_id=course.id, title="传输层 TCP 与 UDP", level=1, order_index=1)
        db.add(node)
        await db.commit()
        course_id = course.id

    # 1. Excel .xlsx 导入题库（零 LLM，parser_used="xlsx"）
    xlsx_resp = await api.client.post(
        "/api/quiz/import-file",
        headers=headers,
        data={"course_id": str(course_id), "dry_run": "false", "use_llm_parser": "false"},
        files={"file": ("bank.xlsx", _make_xlsx_bytes(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert xlsx_resp.status_code == 200, xlsx_resp.text
    xlsx_data = xlsx_resp.json()
    assert xlsx_data["parser_used"] == "xlsx"
    assert xlsx_data["detected_format"] == "xlsx"
    assert xlsx_data["created_count"] == 2

    # 2. Anki .apkg 导入题库（parser_used="apkg"）
    apkg_bytes = _make_apkg_bytes(
        [("HTTP 默认端口是多少？\x1f80", " 应用层 "), ("HTTPS 默认端口是 {{c1::443}}。", " 应用层 ")]
    )
    apkg_quiz_resp = await api.client.post(
        "/api/quiz/import-file",
        headers=headers,
        data={"course_id": str(course_id), "dry_run": "true", "use_llm_parser": "false"},
        files={"file": ("net.apkg", apkg_bytes, "application/octet-stream")},
    )
    assert apkg_quiz_resp.status_code == 200, apkg_quiz_resp.text
    assert apkg_quiz_resp.json()["parser_used"] == "apkg"
    assert len(apkg_quiz_resp.json()["preview_items"]) == 2

    # 3. Anki .apkg 一键导入闪卡批次并被 /due 接口读出
    apkg_fc_resp = await api.client.post(
        "/api/flashcards/import-apkg",
        headers=headers,
        data={"course_id": str(course_id)},
        files={"file": ("net.apkg", apkg_bytes, "application/octet-stream")},
    )
    assert apkg_fc_resp.status_code == 200, apkg_fc_resp.text
    fc_data = apkg_fc_resp.json()
    assert fc_data["saved"] == 2
    assert fc_data["title"] == "net"

    due_resp = await api.client.get(f"/api/flashcards/due/{course_id}", headers=headers)
    assert due_resp.status_code == 200, due_resp.text
    due_cards = due_resp.json()["cards"]
    assert len(due_cards) == 2
    assert due_cards[0]["id"]
    assert due_cards[0]["course_id"] == str(course_id)
    assert due_cards[0]["fsrs"]["state"] == "new"

    # 4. 图片 VLM 直读走异步任务（/api/quiz/import-jobs/file，parser_used="vlm"）
    class _MockVisionClient:
        provider_name = "openai"

        async def chat(self, system_prompt, user_message, images=None, *, temperature=None):
            assert images and len(images) == 1
            assert temperature == 0.0
            return json.dumps(
                [
                    {
                        "question_type": "mc",
                        "question": "图中二叉树的中序遍历结果是？",
                        "options": {"A": "DBEAC", "B": "ABDEC", "C": "DEBCA", "D": "ABCDE"},
                        "correct_answer": "A",
                        "explanation": "左根右遍历。",
                        "knowledge_points": ["二叉树遍历"],
                        "difficulty_layer": 2,
                    }
                ],
                ensure_ascii=False,
            ), {}

    monkeypatch.setattr(input_parsers, "get_llm_client", lambda: _MockVisionClient())
    img_job_resp = await api.client.post(
        "/api/quiz/import-jobs/file",
        headers=headers,
        data={"course_id": str(course_id), "use_llm_parser": "true"},
        files={"file": ("exam.png", _make_png_bytes(), "image/png")},
    )
    assert img_job_resp.status_code == 200, img_job_resp.text
    job_id = img_job_resp.json()["job_id"]
    await import_jobs.wait_for_import_job(uuid.UUID(job_id), timeout=10.0)

    poll_resp = await api.client.get(f"/api/quiz/import-jobs/{job_id}", headers=headers)
    assert poll_resp.status_code == 200
    pdata = poll_resp.json()
    assert pdata["status"] == "completed"
    assert pdata["parser_used"] == "vlm"
    assert pdata["result"]["detected_format"] == "image"
    assert len(pdata["result"]["preview_items"]) == 1

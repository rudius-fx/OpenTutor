#!/usr/bin/env python3
"""OpenTutor 本地代码练习 CLI（零第三方依赖，纯 Python 3.10+ 标准库）。

用法：
  python otp.py pair https://study.rudiusfx.cn <PAIRING_CODE> [--name my-laptop]
  python otp.py do CD-7K3M9X [--dir .]
  python otp.py submit CD-7K3M9X [--test "pytest -q"] [--passed 3 --total 3]
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import platform
import re
import socket
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

CONFIG_PATH = Path.home() / ".opentutor" / "cli.json"
CODE_RE = re.compile(r"^[A-Z0-9_-]{3,32}$")
MAX_ANSWER_CHARS = 5000

_EXT_BY_LANG = {
    "python": ".py",
    "c": ".c",
    "cpp": ".cpp",
    "java": ".java",
    "javascript": ".js",
    "typescript": ".ts",
    "go": ".go",
    "rust": ".rs",
    "sql": ".sql",
}


def validate_code(raw: str) -> str:
    code = (raw or "").strip().upper()
    if not CODE_RE.match(code):
        raise ValueError(f"非法题码格式: {raw!r}（仅允许字母/数字/短横线/下划线）")
    return code


def load_config(config_path: Path = CONFIG_PATH) -> dict:
    if not config_path.exists():
        raise RuntimeError(
            f"未找到配置文件 {config_path}，请先运行: python otp.py pair <BASE_URL> <PAIRING_CODE>"
        )
    data = json.loads(config_path.read_text(encoding="utf-8"))
    if not data.get("base_url") or not data.get("token"):
        raise RuntimeError(f"配置文件 {config_path} 缺少 base_url 或 token，请重新配对。")
    return data


def save_config(base_url: str, token: str, device_name: str, config_path: Path = CONFIG_PATH) -> None:
    config_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "base_url": base_url.rstrip("/"),
        "token": token,
        "device_name": device_name,
    }
    config_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    if os.name != "nt":
        os.chmod(config_path, 0o600)


def api_request(
    base_url: str,
    path: str,
    *,
    method: str = "GET",
    token: str | None = None,
    body: dict | None = None,
    timeout: float = 30.0,
) -> dict:
    url = f"{base_url.rstrip('/')}/api{path}"
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"API 请求失败 (HTTP {exc.code}): {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"无法连接服务端 {url}: {exc.reason}") from exc


def parse_pytest_summary(output: str, returncode: int) -> tuple[int, int]:
    """从 pytest/unittest 输出中提取 (passed, total)，解析失败时按退出码回退 (1, 1)/(0, 1)。"""
    passed_m = re.search(r"(\d+)\s+passed", output)
    failed_m = re.search(r"(\d+)\s+failed", output)
    error_m = re.search(r"(\d+)\s+error", output)
    if passed_m or failed_m or error_m:
        passed = int(passed_m.group(1)) if passed_m else 0
        failed = int(failed_m.group(1)) if failed_m else 0
        errors = int(error_m.group(1)) if error_m else 0
        total = max(1, passed + failed + errors)
        return min(passed, total), total
    return (1, 1) if returncode == 0 else (0, 1)


def scaffold_problem_workspace(resolved: dict, target_root: Path) -> Path:
    """将 resolve 响应安全落盘到本地目录 otp_<CODE>/。"""
    code = validate_code(str(resolved["code"]))
    work_dir = target_root / f"otp_{code}"
    work_dir.mkdir(parents=True, exist_ok=True)

    language = str(resolved.get("language") or "python").lower()
    ext = _EXT_BY_LANG.get(language, ".txt")
    sol_name = f"solution{ext}"

    problem_md = (
        f"# {code} — {resolved.get('course_name') or 'OpenTutor'}\n\n"
        f"- 语言：{language}\n"
        f"- 难度：L{resolved.get('difficulty_layer') or 2}\n"
        f"- 知识点：{', '.join(resolved.get('knowledge_points') or []) or '—'}\n\n"
        f"## 题目描述\n\n{resolved.get('question') or ''}\n"
    )
    (work_dir / "PROBLEM.md").write_text(problem_md, encoding="utf-8")

    sol_path = work_dir / sol_name
    if not sol_path.exists():
        starter = resolved.get("starter_code") or f"# 在此编写 {code} 的解答代码\n"
        sol_path.write_text(str(starter), encoding="utf-8")

    readme = (
        f"# {code} 本地练习说明\n\n"
        f"1. 阅读 `PROBLEM.md` 并在 `{sol_name}` 中编写代码。\n"
        f"2. 在本地 IDE / 终端运行并验证你的代码。\n"
        f"3. 提交回填到 OpenTutor：\n"
        f"   - 自动跑测试并提交：`python otp.py submit {code} --test \"pytest -q\"`\n"
        f"   - 手动填写通过数提交：`python otp.py submit {code} --passed 3 --total 3`\n"
        f"   - 仅提交代码（走服务端 LLM 判分）：`python otp.py submit {code}`\n"
    )
    (work_dir / "README.md").write_text(readme, encoding="utf-8")

    meta = {
        "code": code,
        "problem_id": resolved["problem_id"],
        "course_id": resolved["course_id"],
        "language": language,
        "solution_file": sol_name,
        "source_version": resolved.get("source_version", 1),
        "content_hash": resolved.get("content_hash"),
    }
    (work_dir / ".otp.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return work_dir


def cmd_pair(args: argparse.Namespace) -> int:
    device_name = args.name or socket.gethostname() or "otp-cli"
    res = api_request(
        args.base_url,
        "/auth/device-pairing/exchange",
        method="POST",
        body={"code": args.pairing_code.strip(), "device_name": device_name},
    )
    token = res["token"]
    save_config(args.base_url, token, device_name)
    print(f"配对成功！长期设备令牌已保存至 {CONFIG_PATH}（前缀：{res.get('token_prefix', 'ot_dev_')}）。")
    return 0


def cmd_do(args: argparse.Namespace) -> int:
    cfg = load_config()
    code = validate_code(args.code)
    qs = urllib.parse.urlencode({"code": code})
    resolved = api_request(cfg["base_url"], f"/quiz/resolve?{qs}", method="GET", token=cfg["token"])
    work_dir = scaffold_problem_workspace(resolved, Path(args.dir))
    print(f"已拉取题目 {code} 到：{work_dir}")
    print(f"请打开 {work_dir / 'PROBLEM.md'} 查看题面。")
    return 0


def cmd_submit(args: argparse.Namespace) -> int:
    cfg = load_config()
    code = validate_code(args.code)
    work_dir = Path(args.dir) / f"otp_{code}"
    meta_path = work_dir / ".otp.json"
    if not meta_path.exists():
        raise RuntimeError(f"未找到 {meta_path}，请先运行: python otp.py do {code}")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))

    sol_path = Path(args.file) if args.file else (work_dir / meta["solution_file"])
    if not sol_path.exists():
        raise RuntimeError(f"找不到代码文件: {sol_path}")
    code_text = sol_path.read_text(encoding="utf-8").strip()
    if not code_text:
        raise RuntimeError("代码文件为空，请编写解答后再提交。")
    if len(code_text) > MAX_ANSWER_CHARS:
        raise RuntimeError(f"代码长度 ({len(code_text)}) 超过服务端上限 {MAX_ANSWER_CHARS} 字符，请精简后再提交。")

    evidence = None
    if args.test:
        proc = subprocess.run(
            args.test,
            shell=True,
            cwd=str(work_dir),
            capture_output=True,
            text=True,
            timeout=120,
        )
        combined = f"{proc.stdout}\n{proc.stderr}"
        passed, total = parse_pytest_summary(combined, proc.returncode)
        evidence = {
            "passed": passed,
            "total": total,
            "stdout": proc.stdout[:4000],
            "stderr": proc.stderr[:4000],
            "runtime": f"Python {platform.python_version()} ({platform.system()})",
            "command": args.test[:200],
        }
    elif args.passed is not None or args.total is not None:
        if args.passed is None or args.total is None:
            raise RuntimeError("--passed 与 --total 必须成对提供。")
        evidence = {
            "passed": args.passed,
            "total": args.total,
            "runtime": f"CLI manual ({platform.system()})",
        }

    payload: dict = {
        "problem_id": meta["problem_id"],
        "user_answer": code_text,
        "problem_version": meta.get("source_version"),
        "content_hash": meta.get("content_hash"),
    }
    if evidence is not None:
        payload["execution_evidence"] = evidence

    res = api_request(cfg["base_url"], "/quiz/submit", method="POST", token=cfg["token"], body=payload)
    verdict = "通过 ✓" if res.get("is_correct") else "未通过 ✗"
    score_pct = f" ({round(res['result_score'] * 100)}%)" if res.get("result_score") is not None else ""
    print(f"提交结果：{verdict}{score_pct}  [mode={res.get('judge_mode')}]")
    if "problem_version_drifted" in (res.get("warnings") or []):
        print("提示：服务端题面/用例在你拉取后已更新，建议重新 otp do 拉取最新版。")
    if res.get("grading_feedback"):
        print(f"评语：{res['grading_feedback']}")
    if res.get("explanation"):
        print(f"\n参考解析：\n{res['explanation']}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="otp", description="OpenTutor 本地代码练习 CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_pair = sub.add_parser("pair", help="使用一次性配对码绑定长期设备令牌")
    p_pair.add_argument("base_url", help="服务地址，例如 https://study.rudiusfx.cn")
    p_pair.add_argument("pairing_code", help="设置页生成的 5 分钟一次性配对码")
    p_pair.add_argument("--name", default="", help="设备名称（可选）")
    p_pair.set_defaults(func=cmd_pair)

    p_do = sub.add_parser("do", help="按题码拉取编程题到本地目录")
    p_do.add_argument("code", help="题码，例如 CD-7K3M9X")
    p_do.add_argument("--dir", default=".", help="生成目录的父路径（默认当前目录）")
    p_do.set_defaults(func=cmd_do)

    p_submit = sub.add_parser("submit", help="提交本地代码与可选测试执行结果")
    p_submit.add_argument("code", help="题码，例如 CD-7K3M9X")
    p_submit.add_argument("--dir", default=".", help="题目录所在父路径（默认当前目录）")
    p_submit.add_argument("--file", default="", help="自定义代码文件路径（可选）")
    p_submit.add_argument("--test", default="", help="本地运行的测试命令（可选，例如 \"pytest -q\"）")
    p_submit.add_argument("--passed", type=int, default=None, help="手动填写通过用例数")
    p_submit.add_argument("--total", type=int, default=None, help="手动填写总用例数")
    p_submit.set_defaults(func=cmd_submit)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except Exception as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

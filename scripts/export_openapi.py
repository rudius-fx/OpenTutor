"""离线导出 FastAPI OpenAPI 规范 JSON（不启动服务、不连真实数据库或外网）。

供前端 `npm run gen:api` 生成 TypeScript 端到端类型声明文件使用。
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
API_DIR = REPO_ROOT / "apps" / "api"


def export_openapi_schema() -> dict:
    """在完全隔离的环境变量与 stdout 重定向下构建 FastAPI OpenAPI Schema。"""
    # 强制覆盖隔离变量，避免读取本机 .env 的生产配置、写日志文件或创建 ~/.opentutor
    os.environ["ENVIRONMENT"] = "development"
    os.environ["AUTH_ENABLED"] = "false"
    os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///:memory:"
    os.environ["LOG_FILE"] = ""
    os.environ["SERVE_BUILTIN_UI"] = "false"

    api_dir_str = str(API_DIR)
    if api_dir_str not in sys.path:
        sys.path.insert(0, api_dir_str)

    # 导入 main 及构建 app 期间可能打印安全警告或结构化日志，统一重定向到 stderr
    with contextlib.redirect_stdout(sys.stderr):
        from main import create_app

        app = create_app()
        return app.openapi()


def main() -> int:
    parser = argparse.ArgumentParser(description="离线导出 OpenTutor FastAPI OpenAPI JSON")
    parser.add_argument(
        "--output",
        "-o",
        type=Path,
        default=None,
        help="输出 JSON 文件路径；不传则写入标准输出",
    )
    args = parser.parse_args()

    real_stdout = sys.stdout
    schema = export_openapi_schema()
    rendered = json.dumps(schema, sort_keys=True, indent=2, ensure_ascii=False) + "\n"

    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    else:
        real_stdout.write(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

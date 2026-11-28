# -*- coding: utf-8 -*-
"""一键启动：建表 → 迁移 → 种子 → 起 API。

用法:
  python -m scripts.dev            建库并启动开发服务器
  python -m scripts.dev --no-serve 只建库不启动
"""
from __future__ import annotations

import argparse
import io
import os
import subprocess
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def run(cmd: list[str]) -> None:
    print("$", " ".join(cmd))
    subprocess.run(cmd, cwd=ROOT, check=True)


def migrate() -> None:
    print("== 数据库迁移 ==")
    run([sys.executable, "-m", "alembic", "upgrade", "head"])


def seed() -> None:
    print("== 种子数据 ==")
    from packages.db.seed import seed
    from packages.db.session import session_scope

    with session_scope() as s:
        seed(s)
    print("种子数据就绪")


def serve(host: str, port: int, reload: bool) -> None:
    print("== 启动 API ==")
    cmd = [sys.executable, "-m", "uvicorn", "apps.api.main:app",
           "--host", host, "--port", str(port)]
    if reload:
        cmd.append("--reload")
    subprocess.run(cmd, cwd=ROOT)


def main() -> None:
    ap = argparse.ArgumentParser(description="AI-RD-Company Platform 开发启动")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--reload", action="store_true")
    ap.add_argument("--no-serve", action="store_true", help="只建库与种子，不启动服务")
    args = ap.parse_args()

    os.makedirs(os.path.join(ROOT, "var"), exist_ok=True)
    migrate()
    seed()
    if args.no_serve:
        print("完成（未启动服务）")
        return
    serve(args.host, args.port, args.reload)


if __name__ == "__main__":
    main()

# -*- coding: utf-8 -*-
"""迁移后的种子写入（13 文档第六章启动顺序第二步/第三步）。

migrate 容器执行 `alembic upgrade head && python -m scripts.seed_once`：
迁移成功后才写种子，种子幂等。
"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def main() -> int:
    from packages.db.seed import seed
    from packages.db.session import session_scope

    with session_scope() as session:
        seed(session)
    print("[seed] 种子数据就绪")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

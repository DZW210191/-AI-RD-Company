# -*- coding: utf-8 -*-
"""依赖锁文件内容与哈希。

复现绑定六要素中的「依赖锁文件哈希」必须对应一个真实存在的锁文件，
否则交付包里的锁文件条目与 manifest 记录的 toolchain_lock_sha256 对不上，
复验方无法凭 manifest 重建一致环境。

因此锁文件内容由本模块统一生成：

    tools/<tool_id>/<version>/toolchain.lock

工具登记（packages/db/tool_specs.py）取本模块的哈希作为登记值，
打包器（packages/shared/bundler.py）用同一份内容写盘，
两边内容一致时哈希自然一致。
"""
from __future__ import annotations

import hashlib

# 锁文件正文格式固定：任何字段顺序变化都会改变哈希并使历史运行不可复现。
_LOCK_HEADER = "# toolchain lock —— 由 packages/shared/toolchain.py 生成，请勿手工编辑"


def lock_lines(tool_id: str, version: str, binding: dict) -> list[str]:
    """锁文件正文行。内容只取复现绑定的稳定字段。"""
    return [
        _LOCK_HEADER,
        "tool_id=%s" % tool_id,
        "tool_version=%s" % version,
        "rng_algorithm=%s" % binding.get("rng_algorithm", ""),
        "seed=%s" % binding.get("seed", ""),
        "image_digest=%s" % binding.get("image_digest", ""),
        "thread_count=%s" % binding.get("thread_count", 1),
        "float_mode=%s" % binding.get("float_mode", ""),
        "python=3.12",
    ]


def lock_text(tool_id: str, version: str, binding: dict) -> str:
    return "\n".join(lock_lines(tool_id, version, binding)) + "\n"


def lock_sha256(tool_id: str, version: str, binding: dict) -> str:
    """锁文件哈希，带 sha256: 前缀，与登记簿其余摘要格式一致。"""
    raw = lock_text(tool_id, version, binding).encode("utf-8")
    return "sha256:" + hashlib.sha256(raw).hexdigest()

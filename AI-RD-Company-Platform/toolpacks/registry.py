# -*- coding: utf-8 -*-
"""工具包注册表：tool_id → 工具包。

每个工具包是一个含 manifest.json 的目录。清单登记 tool_id、版本、
入口、产物清单与复现要素。运行层按 tool_id 取清单，
未登记的工具包不得被执行。
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLPACKS_DIR = os.path.join(ROOT, "toolpacks")


@dataclass
class ToolPack:
    """一个工具包的清单。"""

    tool_id: str
    version: str
    entry: str
    cli: str
    network_policy: str
    outputs: list[str]
    artifact_outputs: list[dict] = field(default_factory=list)
    reproducibility: dict = field(default_factory=dict)
    path: str = ""

    def artifact_for(self, filename: str) -> dict | None:
        """按文件名取产物登记项。"""
        for item in self.artifact_outputs:
            if item.get("file") == filename:
                return item
        return None


def _read_manifest(pack_dir: str) -> ToolPack | None:
    manifest_path = os.path.join(pack_dir, "manifest.json")
    if not os.path.exists(manifest_path):
        return None
    with open(manifest_path, encoding="utf-8") as fh:
        data = json.load(fh)
    return ToolPack(
        tool_id=data["tool_id"],
        version=data.get("version", "1.0.0"),
        entry=data.get("entry", ""),
        cli=data.get("cli", ""),
        network_policy=data.get("network_policy", "none"),
        outputs=list(data.get("outputs") or []),
        artifact_outputs=list(data.get("artifact_outputs") or []),
        reproducibility=dict(data.get("reproducibility") or {}),
        path=pack_dir,
    )


def load_toolpacks() -> dict[str, ToolPack]:
    """扫描 toolpacks 目录，读出全部工具包清单。"""
    packs: dict[str, ToolPack] = {}
    if not os.path.isdir(TOOLPACKS_DIR):
        return packs
    for name in sorted(os.listdir(TOOLPACKS_DIR)):
        pack_dir = os.path.join(TOOLPACKS_DIR, name)
        if not os.path.isdir(pack_dir) or name.startswith("_"):
            continue
        pack = _read_manifest(pack_dir)
        if pack is not None:
            packs[pack.tool_id] = pack
    return packs


def get_toolpack(tool_id: str) -> ToolPack | None:
    """按 tool_id 取工具包。未登记返回 None。"""
    return load_toolpacks().get(tool_id)

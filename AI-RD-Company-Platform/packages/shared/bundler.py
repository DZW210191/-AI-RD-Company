# -*- coding: utf-8 -*-
"""交付包打包器 —— 04 文档「文件格式与交付包结构」章的落地。

打包产物是一个真实 ZIP 文件，内容结构固定：

    README.docx        打开方式、运行流程和验证范围
    manifest.json      版本、文件路径、哈希、格式、软件和证据引用
    report/            研究报告、图表、引用及方法
    design/            原生设计、预览和交换格式
    src/               源代码、依赖锁定文件与执行脚本
    data/              获准打包的数据、参数和结果
    tests/             验收矩阵、结果、日志和复验说明

硬规则（04 原文）：

- manifest 记录 release_id、requirement_version、target_os、entries、
  toolchain、tests 和 known_issues。
- 每个条目含 path、sha256、size、media_type、role、open_with、artifact_version。
- 禁止绝对路径及路径穿越。
- manifest.json 自身不参与自哈希，entries 不含 manifest.json 条目。
- 交付包的整体哈希由 ZIP 文件的外部 sha256 记录，manifest 与该记录互相引用
  但不循环：manifest 记 zip_sha256，ZIP 的哈希在 release 表中登记。
- 依赖锁定文件在 entries 中以独立条目登记，media_type 标明其为锁文件，
  role 为依赖锁，其 sha256 与 toolchain_lock_sha256 一致。
"""
from __future__ import annotations

import hashlib
import json
import os
import posixpath
import zipfile
from dataclasses import dataclass, field

from packages.shared.core import iso, now
from packages.shared.errors import ApiError

# 包内固定目录（04 文档「压缩包示例」）
PACKAGE_DIRS = ("report", "design", "src", "data", "tests")

# 条目角色 → 包内目录的映射。role 决定文件落在哪个目录。
ROLE_DIRS = {
    "report": "report",
    "readme": "",
    "design": "design",
    "source": "src",
    "preview": "design",
    "data": "data",
    "test": "tests",
    "log": "tests",
    "manifest": "",
    "output": "data",
}

# 媒体类型 → 默认打开方式（manifest 的 open_with）
DEFAULT_OPEN_WITH = {
    "application/pdf": "PDF 阅读器",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
        "Microsoft Word / LibreOffice Writer",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet":
        "Microsoft Excel / LibreOffice Calc",
    "text/csv": "电子表格或文本编辑器",
    "text/plain": "文本编辑器",
    "application/json": "JSON 查看器",
    "image/png": "图像查看器",
    "image/svg+xml": "矢量图形编辑器",
    "application/zip": "归档工具",
    "application/octet-stream": "按文件类型判断",
}

README_MEDIA_TYPE = ("application/vnd.openxmlformats-officedocument"
                     ".wordprocessingml.document")
README_PATH = "README.docx"

# 锁文件的媒体类型标记（12 文档「role 为 lock 时 sha256 必须等于
# manifest 的 toolchain_lock_sha256」的配套要求）
LOCK_MEDIA_TYPE = "text/plain; charset=utf-8 (toolchain lock)"


@dataclass
class BundleEntry:
    """一个待打包的文件。"""
    path: str                     # 包内相对路径
    data: bytes
    media_type: str = "application/octet-stream"
    role: str = "data"
    open_with: str = ""
    artifact_version: str = ""
    sha256: str = ""
    size: int = 0


@dataclass
class BundleResult:
    zip_path: str
    zip_sha256: str
    manifest: dict
    entries: list[dict] = field(default_factory=list)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def check_package_path(path: str) -> str:
    """校验包内相对路径：禁绝对路径、禁路径穿越、禁空段。

    04 文档「禁止绝对路径及路径穿越」。反斜杠一律视作分隔符，
    Windows 上 '..\\..\\x' 这类写法因此也被拦下。
    """
    if not path or not path.strip():
        raise ApiError("VALIDATION_FAILED", "交付包条目路径为空")
    norm = path.replace("\\", "/")
    if norm.startswith("/") or (len(norm) > 1 and norm[1] == ":"):
        raise ApiError("VALIDATION_FAILED",
                       "交付包条目禁止绝对路径: " + path, {"path": path})
    if len(norm) > 1 and norm[0] == "~":
        raise ApiError("VALIDATION_FAILED",
                       "交付包条目禁止绝对路径: " + path, {"path": path})
    parts = [p for p in norm.split("/") if p]
    if any(p == ".." for p in parts):
        raise ApiError("VALIDATION_FAILED",
                       "交付包条目禁止路径穿越: " + path, {"path": path})
    if not parts:
        raise ApiError("VALIDATION_FAILED", "交付包条目路径为空")
    if norm == "manifest.json":
        raise ApiError("VALIDATION_FAILED",
                       "manifest.json 自身不参与自哈希，不得作为条目",
                       {"path": path})
    return "/".join(parts)


def normalize_entry_path(role: str, filename: str) -> str:
    """按角色把文件放到对应目录，文件名取 basename。"""
    base = posixpath.basename(filename.replace("\\", "/"))
    if not base or base in (".", ".."):
        raise ApiError("VALIDATION_FAILED",
                       "交付包条目文件名非法: " + filename)
    directory = ROLE_DIRS.get(role, "data")
    return check_package_path((directory + "/" + base) if directory else base)


def open_with_for(media_type: str, role: str) -> str:
    if media_type in DEFAULT_OPEN_WITH:
        return DEFAULT_OPEN_WITH[media_type]
    if role == "source":
        return "文本编辑器 / 集成开发环境"
    if role == "lock":
        return "文本编辑器"
    return "按文件类型判断"


def _entry_dict(entry: BundleEntry) -> dict:
    return {
        "path": entry.path,
        "sha256": entry.sha256,
        "size": entry.size,
        "media_type": entry.media_type,
        "role": entry.role,
        "open_with": entry.open_with or open_with_for(entry.media_type, entry.role),
        "artifact_version": entry.artifact_version,
    }


def build_manifest(*, release_id: str, requirement_version: str, target_os: str,
                   entries: list[BundleEntry], toolchain: dict, tests: list[dict],
                   known_issues: list[str], created_at: str | None = None) -> dict:
    """组装 manifest。entries 不含 manifest.json 自身。

    manifest 内不写 ZIP 自身哈希 —— 那是循环引用。manifest 记录该哈希的
    外部登记位置（zip_sha256_ref），外部记录（release 表）反过来记
    manifest 的哈希，二者互相引用而不循环（04 文档「交付包结构」章）。
    """
    manifest_entries = []
    for e in entries:
        if e.path == "manifest.json":
            continue
        manifest_entries.append(_entry_dict(e))
    manifest_entries.sort(key=lambda x: x["path"])
    manifest = {
        "release_id": release_id,
        "requirement_version": requirement_version,
        "target_os": target_os,
        "created_at": created_at or iso(now()),
        "zip_sha256_ref": "release:%s.zip_sha256" % release_id,
        "entries": manifest_entries,
        "toolchain": toolchain,
        "tests": list(tests),
        "known_issues": list(known_issues),
    }
    # 06 契约要求 manifest 含 image_digest、toolchain_lock_sha256、
    # rng_algorithm、thread_count、float_mode，故六要素同时平铺到顶层。
    manifest.update({
        "image_digest": toolchain.get("image_digest", ""),
        "toolchain_lock_sha256": toolchain.get("toolchain_lock_sha256", ""),
        "rng_algorithm": toolchain.get("rng_algorithm", ""),
        "seed": toolchain.get("seed"),
        "thread_count": toolchain.get("thread_count", 0),
        "float_mode": toolchain.get("float_mode", ""),
    })
    return manifest


def write_zip(zip_path: str, entries: list[BundleEntry], manifest_bytes: bytes,
              readme_bytes: bytes) -> None:
    """写出 ZIP。固定时间戳，保证同样内容得到同样的包哈希。

    五个固定目录以目录条目写入，即使该目录暂无文件也保留，
    复验方解压后看到的结构与 04 文档「压缩包示例」一致。
    """
    os.makedirs(os.path.dirname(os.path.abspath(zip_path)), exist_ok=True)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in PACKAGE_DIRS:
            zf.writestr(_zip_info(name + "/"), b"")
        zf.writestr(_zip_info("README.docx"), readme_bytes)
        zf.writestr(_zip_info("manifest.json"), manifest_bytes)
        for e in entries:
            if e.path in ("manifest.json", "README.docx"):
                continue
            zf.writestr(_zip_info(e.path), e.data)


def _zip_info(name: str) -> zipfile.ZipInfo:
    """固定时间戳与权限，使 ZIP 哈希只随内容变化。"""
    info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o644 << 16
    return info


def manifest_bytes(manifest: dict) -> bytes:
    return json.dumps(manifest, ensure_ascii=False, indent=2,
                      sort_keys=False).encode("utf-8")


def build_bundle(*, zip_path: str, release_id: str, requirement_version: str,
                 target_os: str, entries: list[BundleEntry], toolchain: dict,
                 tests: list[dict], known_issues: list[str],
                 readme_bytes: bytes) -> BundleResult:
    """完整打包：写 ZIP、算 ZIP 哈希。

    manifest 内不记 ZIP 自身哈希（循环引用），改记外部登记位置
    zip_sha256_ref；外部记录（release 表）登记本函数返回的 ZIP 哈希。

    README.docx 作为一条 manifest 条目登记（role=readme），manifest.json
    自身除外 —— 04 文档只禁止 manifest.json 自哈希。
    """
    entries = list(entries) + [BundleEntry(
        path=README_PATH, data=readme_bytes, media_type=README_MEDIA_TYPE,
        role="readme", open_with=DEFAULT_OPEN_WITH[README_MEDIA_TYPE])]
    for e in entries:
        e.path = check_package_path(e.path)
        e.sha256 = sha256_bytes(e.data)
        e.size = len(e.data)

    manifest = build_manifest(
        release_id=release_id, requirement_version=requirement_version,
        target_os=target_os, entries=entries, toolchain=toolchain, tests=tests,
        known_issues=known_issues)

    write_zip(zip_path, entries, manifest_bytes(manifest), readme_bytes)
    digest = sha256_file(zip_path)
    return BundleResult(zip_path=zip_path, zip_sha256=digest, manifest=manifest,
                         entries=[_entry_dict(e) for e in entries])


def verify_bundle_zip(zip_path: str, expected_zip_sha256: str,
                      manifest: dict | None = None) -> dict:
    """在「清洁环境」复验下载后的同一个包。

    校验项：ZIP 可解压、条目哈希与 manifest 一致、路径无穿越、
    manifest 不含自身条目、锁文件哈希与 toolchain_lock_sha256 一致。
    """
    if not os.path.exists(zip_path):
        raise ApiError("ARTIFACT_MISSING", "交付包文件不存在")
    actual = sha256_file(zip_path)
    if expected_zip_sha256 and actual != expected_zip_sha256:
        raise ApiError("ARTIFACT_HASH_MISMATCH", "交付包哈希与冻结值不一致",
                       {"expected": expected_zip_sha256, "actual": actual})

    with zipfile.ZipFile(zip_path) as zf:
        names = zf.namelist()
        if "manifest.json" not in names:
            raise ApiError("ARTIFACT_MISSING", "交付包缺少 manifest.json")
        if "README.docx" not in names:
            raise ApiError("ARTIFACT_MISSING", "交付包缺少 README.docx")
        man = json.loads(zf.read("manifest.json").decode("utf-8"))
        if manifest is not None and man != manifest:
            raise ApiError("ARTIFACT_HASH_MISMATCH", "包内 manifest 与登记不一致")

        listed = {e["path"]: e for e in man.get("entries", [])}
        if "manifest.json" in listed:
            raise ApiError("VALIDATION_FAILED", "manifest entries 不得含 manifest.json")

        checked = []
        for name in names:
            if name == "manifest.json":
                continue
            if name.endswith("/"):
                # 目录条目只表达结构，不登记进 manifest。
                continue
            check_package_path(name)
            if name not in listed:
                raise ApiError("ARTIFACT_MISSING",
                               "包内文件未登记进 manifest: " + name,
                               {"path": name})
            data = zf.read(name)
            digest = sha256_bytes(data)
            if digest != listed[name]["sha256"]:
                raise ApiError("ARTIFACT_HASH_MISMATCH",
                               "条目哈希不符: " + name,
                               {"path": name, "expected": listed[name]["sha256"],
                                "actual": digest})
            if len(data) != listed[name]["size"]:
                raise ApiError("ARTIFACT_HASH_MISMATCH",
                               "条目大小不符: " + name, {"path": name})
            checked.append(name)

        lock = man.get("toolchain", {}).get("toolchain_lock_sha256")
        for name, entry in listed.items():
            if entry.get("role") == "lock":
                if not lock or entry["sha256"] != lock:
                    raise ApiError("ARTIFACT_HASH_MISMATCH",
                                   "依赖锁文件哈希与 toolchain_lock_sha256 不一致",
                                   {"path": name, "expected": lock,
                                    "actual": entry["sha256"]})

    return {"zip_sha256": actual, "entry_count": len(checked),
            "entries": sorted(checked), "manifest": man}

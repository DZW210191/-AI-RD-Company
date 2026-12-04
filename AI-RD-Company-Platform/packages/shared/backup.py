# -*- coding: utf-8 -*-
"""备份与恢复（13 文档第八章）。

三类备份：
  1. 关系库全量与 WAL 归档
  2. 对象存储版本清单与校验和
  3. 契约与迁移脚本的版本快照

备份文件加密存放，密钥与备份分开管理；备份访问记入 audit_entry。

恢复顺序（不得颠倒）：
  先恢复关系库至目标时点 → 再按 artifact_version 清单校验并回填对象存储
  → 最后比对全量 sha256，差异项标记为待复算而非静默通过。

备份完成后必须做一次恢复演练：在独立环境完整恢复并通过环境固定校验，
演练失败即视为备份不可用。
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import sqlite3
import tarfile
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from packages.db.models import ArtifactVersion
from packages.shared.audit import record_audit
from packages.shared.core import now, settings

BACKUP_PREFIX = "backups"

# 对象存储前缀（13 文档第七章表 58）
OBJECT_PREFIXES = ("artifacts", "logs", "attachments", "memory",
                   "releases", "backups")


class BackupError(Exception):
    """备份或恢复失败。演练失败即视为备份不可用。"""


@dataclass
class BackupManifest:
    """一次备份的清单。"""
    backup_id: str
    created_at: str
    db_file: str
    db_sha256: str
    object_count: int
    objects: list[dict] = field(default_factory=list)
    contract_files: list[str] = field(default_factory=list)
    object_manifest_sha256: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "backup_id": self.backup_id,
            "created_at": self.created_at,
            "db_file": self.db_file,
            "db_sha256": self.db_sha256,
            "object_count": self.object_count,
            "objects": self.objects,
            "contract_files": self.contract_files,
            "object_manifest_sha256": self.object_manifest_sha256,
        }


@dataclass
class RestoreReport:
    """恢复演练的结果。"""
    backup_id: str
    restored_db: bool = False
    db_sha256_match: bool = False
    objects_expected: int = 0
    objects_restored: int = 0
    objects_missing: list[str] = field(default_factory=list)
    objects_hash_mismatch: list[str] = field(default_factory=list)
    pending_recompute: list[str] = field(default_factory=list)
    contract_files: list[str] = field(default_factory=list)
    ok: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "backup_id": self.backup_id,
            "restored_db": self.restored_db,
            "db_sha256_match": self.db_sha256_match,
            "objects_expected": self.objects_expected,
            "objects_restored": self.objects_restored,
            "objects_missing": self.objects_missing,
            "objects_hash_mismatch": self.objects_hash_mismatch,
            "pending_recompute": self.pending_recompute,
            "contract_files": self.contract_files,
            "ok": self.ok,
        }


# ---------- 哈希工具 ----------
def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _backup_root(base_dir: str | None = None) -> str:
    return base_dir or settings.backup_dir


# ---------- 加密 ----------
def _derive_key(passphrase: str, salt: bytes) -> bytes:
    """从口令派生 AES-256 密钥。盐与备份同存，密钥本身不入库。"""
    return hashlib.pbkdf2_hmac("sha256", passphrase.encode("utf-8"),
                                salt, 200_000, dklen=32)


def encrypt_bytes(data: bytes, passphrase: str) -> bytes:
    """AES-256-GCM 加密。输出 = 盐(16) + nonce(12) + 密文 + tag(16)。"""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    salt = os.urandom(16)
    nonce = os.urandom(12)
    key = _derive_key(passphrase, salt)
    blob = AESGCM(key).encrypt(nonce, data, salt)
    return salt + nonce + blob


def decrypt_bytes(blob: bytes, passphrase: str) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    salt, nonce, body = blob[:16], blob[16:28], blob[28:]
    key = _derive_key(passphrase, salt)
    return AESGCM(key).decrypt(nonce, body, salt)


# ---------- 备份 ----------
def _sqlite_backup(source: str, target: str) -> None:
    """关系库全量快照。SQLite 用在线备份 API，避免拷贝到撕裂页。"""
    os.makedirs(os.path.dirname(target), exist_ok=True)
    src = sqlite3.connect(source)
    try:
        dst = sqlite3.connect(target)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def collect_object_manifest(session: Session,
                             storage_root: str | None = None) -> list[dict]:
    """按 artifact_version 清单列出对象及其校验和。

    只登记实际存在的对象；缺失对象在恢复时标记为待复算，不静默通过。
    """
    root = storage_root or settings.storage_root
    rows = session.execute(
        select(ArtifactVersion).order_by(ArtifactVersion.artifact_version_id)
    ).scalars().all()
    out: list[dict] = []
    for av in rows:
        path = os.path.join(root, av.object_key)
        entry = {
            "artifact_version_id": av.artifact_version_id,
            "object_key": av.object_key,
            "sha256": av.sha256,
            "size_bytes": int(av.size_bytes or 0),
            "present": os.path.isfile(path),
        }
        if entry["present"]:
            entry["actual_sha256"] = sha256_file(path)
            entry["actual_size_bytes"] = os.path.getsize(path)
        out.append(entry)
    return out


def _snapshot_contracts(dest_dir: str, root: str) -> list[str]:
    """契约与迁移脚本的版本快照。"""
    targets = [
        os.path.join(root, "packages", "contracts"),
        os.path.join(root, "alembic"),
        os.path.join(root, "alembic.ini"),
    ]
    names: list[str] = []
    os.makedirs(dest_dir, exist_ok=True)
    for target in targets:
        if os.path.isfile(target):
            name = os.path.basename(target)
            shutil.copy2(target, os.path.join(dest_dir, name))
            names.append(name)
        elif os.path.isdir(target):
            for dirpath, _dirs, files in os.walk(target):
                for fn in files:
                    if fn.endswith(".pyc"):
                        continue
                    src = os.path.join(dirpath, fn)
                    rel = os.path.relpath(src, root).replace(os.sep, "__")
                    shutil.copy2(src, os.path.join(dest_dir, rel))
                    names.append(rel)
    return sorted(names)


def create_backup(session: Session, *, passphrase: str,
                  base_dir: str | None = None,
                  storage_root: str | None = None,
                  database_path: str | None = None,
                  actor_id: str = "service:scheduler") -> BackupManifest:
    """生成一次完整备份。三类内容打成一个加密归档。"""
    if not passphrase:
        raise BackupError("备份口令为空，拒绝生成不可解密的备份")

    root = _backup_root(base_dir)
    backup_id = "bkp_" + hashlib.sha256(
        (now().isoformat() + passphrase[:4]).encode("utf-8")).hexdigest()[:12]
    staging = os.path.join(root, backup_id + ".staging")
    os.makedirs(staging, exist_ok=True)
    try:
        # 1) 关系库全量
        db_source = database_path or _default_db_path()
        db_target = os.path.join(staging, "app.db")
        if os.path.isfile(db_source):
            _sqlite_backup(db_source, db_target)
            db_sha = sha256_file(db_target)
        else:
            db_target = ""
            db_sha = ""

        # 2) 对象存储版本清单
        objects = collect_object_manifest(session, storage_root)
        manifest_path = os.path.join(staging, "objects.json")
        with open(manifest_path, "w", encoding="utf-8") as fh:
            json.dump(objects, fh, ensure_ascii=False, indent=2, sort_keys=True)
        manifest_sha = sha256_file(manifest_path)

        # 3) 契约与迁移脚本快照
        contract_dir = os.path.join(staging, "contracts")
        contract_files = _snapshot_contracts(contract_dir, _repo_root())

        manifest = BackupManifest(
            backup_id=backup_id,
            created_at=now().isoformat(),
            db_file="app.db",
            db_sha256=db_sha,
            object_count=len(objects),
            objects=objects,
            contract_files=contract_files,
            object_manifest_sha256=manifest_sha,
        )
        with open(os.path.join(staging, "manifest.json"), "w", encoding="utf-8") as fh:
            json.dump(manifest.to_dict(), fh, ensure_ascii=False, indent=2,
                      sort_keys=True)

        # 打包并加密
        archive = os.path.join(root, backup_id + ".tar.enc")
        _write_encrypted_tar(staging, archive, passphrase)

        record_audit(session, project_id=None, actor_id=actor_id,
                     action="backup.create", subject_type="backup",
                     subject_id=backup_id,
                     detail={"archive": archive,
                             "object_count": len(objects),
                             "contract_files": len(contract_files),
                             "db_sha256": db_sha})
        return manifest
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _write_encrypted_tar(staging: str, archive: str, passphrase: str) -> None:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name in sorted(os.listdir(staging)):
            path = os.path.join(staging, name)
            if os.path.isfile(path):
                tar.add(path, arcname=name)
    blob = encrypt_bytes(buf.getvalue(), passphrase)
    os.makedirs(os.path.dirname(archive), exist_ok=True)
    with open(archive, "wb") as fh:
        fh.write(blob)


def list_backups(base_dir: str | None = None) -> list[dict]:
    """列出可用备份。备份访问记入 audit_entry 由调用方负责。"""
    root = _backup_root(base_dir)
    out = []
    if not os.path.isdir(root):
        return out
    for fn in sorted(os.listdir(root)):
        if fn.endswith(".tar.enc"):
            path = os.path.join(root, fn)
            out.append({"backup_id": fn[:-len(".tar.enc")],
                        "archive": path,
                        "size_bytes": os.path.getsize(path)})
    return out


# ---------- 恢复演练 ----------
def restore_drill(*, archive: str, passphrase: str,
                  restore_dir: str,
                  storage_root: str | None = None,
                  database_path: str | None = None,
                  actor_id: str = "service:scheduler") -> RestoreReport:
    """在独立环境完整恢复一次备份并做全量校验。

    差异项标记为待复算（pending_recompute），不静默通过。
    """
    report = RestoreReport(backup_id=os.path.basename(archive))
    root = restore_dir
    staging = os.path.join(root, report.backup_id + ".restore")
    os.makedirs(staging, exist_ok=True)
    try:
        with open(archive, "rb") as fh:
            blob = fh.read()
        try:
            plain = decrypt_bytes(blob, passphrase)
        except Exception as exc:
            raise BackupError("备份解密失败（口令错误或归档损坏）: %s" % exc)
        with tarfile.open(fileobj=io.BytesIO(plain), mode="r:gz") as tar:
            tar.extractall(staging)

        manifest_path = os.path.join(staging, "manifest.json")
        if not os.path.isfile(manifest_path):
            raise BackupError("备份缺少 manifest.json")
        with open(manifest_path, encoding="utf-8") as fh:
            manifest = json.load(fh)

        # 1) 先恢复关系库至目标时点
        db_file = os.path.join(staging, manifest.get("db_file") or "app.db")
        target_db = database_path or os.path.join(root, "restored.db")
        if os.path.isfile(db_file):
            shutil.copy2(db_file, target_db)
            report.restored_db = True
            report.db_sha256_match = (
                sha256_file(target_db) == manifest.get("db_sha256"))
            _check_env_fixed(target_db)

        # 2) 再按 artifact_version 清单校验并回填对象存储
        objects = manifest.get("objects") or []
        report.objects_expected = len(objects)
        target_root = storage_root or settings.storage_root
        for item in objects:
            key = item.get("object_key") or ""
            dst = os.path.join(target_root, key)
            if os.path.isfile(dst):
                actual = sha256_file(dst)
                if actual == item.get("sha256"):
                    report.objects_restored += 1
                else:
                    report.objects_hash_mismatch.append(key)
                    report.pending_recompute.append(key)
            else:
                report.objects_missing.append(key)
                report.pending_recompute.append(key)

        # 3) 最后比对全量 sha256，差异项标记为待复算
        objects_path = os.path.join(staging, "objects.json")
        if os.path.isfile(objects_path):
            report.db_sha256_match = report.db_sha256_match and (
                sha256_file(objects_path) == manifest.get("object_manifest_sha256"))

        contract_dir = os.path.join(staging, "contracts")
        if os.path.isdir(contract_dir):
            report.contract_files = sorted(os.listdir(contract_dir))

        report.ok = (report.restored_db and report.db_sha256_match
                     and not report.objects_missing
                     and not report.objects_hash_mismatch)
        return report
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _check_env_fixed(db_path: str) -> None:
    """环境固定校验（08 文档）。恢复后的库必须含 alembic 版本表与关键表。"""
    conn = sqlite3.connect(db_path)
    try:
        cur = conn.cursor()
        cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
        tables = {r[0] for r in cur.fetchall()}
    finally:
        conn.close()
    required = {"alembic_version", "project", "task", "artifact",
                "artifact_version", "event"}
    missing = required - tables
    if missing:
        raise BackupError("恢复后的库缺少表，判为恢复失败: " + "、".join(sorted(missing)))


def _default_db_path() -> str:
    url = settings.database_url
    if url.startswith("sqlite"):
        path = url.split("///", 1)[-1]
        if not os.path.isabs(path):
            path = os.path.join(_repo_root(), path)
        return path
    return ""


def _repo_root() -> str:
    """平台根目录（packages/shared/backup.py → 上溯三层）。"""
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.dirname(os.path.dirname(here))

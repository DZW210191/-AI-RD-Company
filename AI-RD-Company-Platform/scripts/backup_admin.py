# -*- coding: utf-8 -*-
"""备份与恢复演练的运维入口（13 文档第八章）。

用法:
  python -m scripts.backup_admin create --passphrase <口令>
  python -m scripts.backup_admin list
  python -m scripts.backup_admin restore --backup <backup_id> --passphrase <口令>

口令不通过命令行明文传递时，可用环境变量 BACKUP_PASSPHRASE。
备份与密钥分开管理：口令由部署环境的秘密管理注入，本脚本不落盘。
"""
from __future__ import annotations

import argparse
import io
import os
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def _passphrase(args) -> str:
    value = args.passphrase or os.environ.get("BACKUP_PASSPHRASE")
    if not value:
        raise SystemExit("缺少备份口令：--passphrase 或环境变量 BACKUP_PASSPHRASE")
    return value


def cmd_create(args) -> int:
    from packages.db.session import session_scope
    from packages.shared.backup import create_backup

    with session_scope() as session:
        manifest = create_backup(session, passphrase=_passphrase(args),
                                 base_dir=args.dir)
    print("备份完成：%s" % manifest.backup_id)
    print("  关系库 sha256：%s" % manifest.db_sha256)
    print("  对象条目：%d" % manifest.object_count)
    print("  契约快照：%d 个文件" % len(manifest.contract_files))
    return 0


def cmd_list(args) -> int:
    from packages.shared.backup import list_backups

    items = list_backups(args.dir)
    if not items:
        print("无备份")
        return 0
    for item in items:
        print("%s  %d 字节  %s" % (item["backup_id"], item["size_bytes"],
                                 item["archive"]))
    return 0


def cmd_restore(args) -> int:
    from packages.shared.backup import list_backups, restore_drill

    archive = args.archive
    if not archive:
        match = [b for b in list_backups(args.dir)
                 if b["backup_id"] == args.backup]
        if not match:
            print("未找到备份：%s" % args.backup)
            return 1
        archive = match[0]["archive"]

    report = restore_drill(archive=archive, passphrase=_passphrase(args),
                           restore_dir=args.restore_dir)
    print("恢复演练：%s" % report.backup_id)
    print("  关系库恢复：%s（sha256 一致：%s）"
          % (report.restored_db, report.db_sha256_match))
    print("  对象：期望 %d，回填 %d，缺失 %d，哈希不符 %d"
          % (report.objects_expected, report.objects_restored,
             len(report.objects_missing), len(report.objects_hash_mismatch)))
    if report.pending_recompute:
        print("  待复算（差异可定位，未静默通过）：")
        for key in report.pending_recompute:
            print("    - " + key)
    print("  演练结论：%s" % ("通过" if report.ok else "失败 —— 备份视为不可用"))
    return 0 if report.ok else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="备份与恢复演练")
    ap.add_argument("--dir", default=None, help="备份落盘目录（默认 settings.backup_dir）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_create = sub.add_parser("create", help="生成备份")
    p_create.add_argument("--passphrase", default=None)
    p_create.set_defaults(func=cmd_create)

    p_list = sub.add_parser("list", help="列出备份")
    p_list.set_defaults(func=cmd_list)

    p_restore = sub.add_parser("restore", help="恢复演练")
    p_restore.add_argument("--backup", default=None, help="备份标识")
    p_restore.add_argument("--archive", default=None, help="归档文件路径")
    p_restore.add_argument("--passphrase", default=None)
    p_restore.add_argument("--restore-dir", default=None, help="恢复演练的独立环境目录")
    p_restore.set_defaults(func=cmd_restore)

    args = ap.parse_args()
    if args.cmd == "restore" and not args.restore_dir:
        args.restore_dir = os.path.join(ROOT, "var", "restore")
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())

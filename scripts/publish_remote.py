# -*- coding: utf-8 -*-
"""创建远端仓库并推送本地统一仓库。

用法（在仓库根目录执行）：

    GITHUB_TOKEN=<pat> python scripts/publish_remote.py --private

脚本只做三件事：
1. 用 PAT 调 GitHub REST API 创建仓库（已存在则跳过）
2. 把本地 main 推到 origin
3. 打印远端地址与提交数

PAT 只需 repo 权限；脚本不把 Token 写入任何文件，也不打印它。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request

API = "https://api.github.com"


def _request(method: str, url: str, token: str, payload: dict | None = None):
    req = urllib.request.Request(
        url, method=method,
        data=json.dumps(payload).encode("utf-8") if payload is not None else None,
        headers={"Authorization": "Bearer " + token,
                 "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28",
                 "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = resp.read().decode("utf-8")
            return resp.status, json.loads(body) if body else {}
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        return exc.code, body


def ensure_repo(owner: str, name: str, token: str, private: bool) -> str:
    status, body = _request("GET", "%s/repos/%s/%s" % (API, owner, name), token)
    if status == 200:
        return "已存在，跳过创建"
    if status != 404:
        raise SystemExit("查询仓库失败（HTTP %s）：%s" % (status, body))

    status, body = _request("POST", "%s/user/repos" % API, token, {
        "name": name,
        "private": private,
        "description": "AI 研发公司：设计文档与平台实现",
        "has_issues": True,
        "has_wiki": False,
    })
    if status not in (201, 422):
        raise SystemExit("创建仓库失败（HTTP %s）：%s" % (status, body))
    if status == 422:
        return "仓库已存在（同名），跳过创建"
    return "已创建：%s" % body.get("html_url")


def push(remote: str) -> None:
    subprocess.run(["git", "push", "-u", remote, "main"], check=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--owner", default="DZW210191")
    ap.add_argument("--name", default="AI-RD-Company")
    ap.add_argument("--remote", default="origin")
    ap.add_argument("--private", action="store_true", default=False)
    ap.add_argument("--public", dest="private", action="store_false")
    args = ap.parse_args()

    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if not token:
        raise SystemExit("缺少环境变量 GITHUB_TOKEN")

    print(ensure_repo(args.owner, args.name, token, args.private))
    push(args.remote)

    out = subprocess.run(["git", "rev-list", "--count", "main"],
                         capture_output=True, text=True, check=True)
    print("已推送 main，提交数 %s" % out.stdout.strip())
    print("远端地址：https://github.com/%s/%s" % (args.owner, args.name))
    return 0


if __name__ == "__main__":
    sys.exit(main())

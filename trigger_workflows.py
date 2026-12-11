#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
外部定时触发器 —— 解决 GitHub 原生 schedule 在个人低活跃仓库上被延迟/跳过的问题。

背景
----
GitHub Actions 的 `schedule` 在个人小仓库上优先级最低，实测会被漂移数小时
甚至整次跳过（kata-camoufx 配 UTC 02:00，实际 09:46~14:06 才触发；acl-camoufox
建库 3 天一次都没触发过）。官方也说明：仓库连续 60 天无提交会被自动禁用。

可靠做法：用一个真正准时的外部定时器，每天调一次 GitHub 的
`workflow_dispatch` REST 接口来触发工作流。

三种用法
--------
1) 本地/服务器 crontab（最简单，推荐）
   把本脚本放到服务器，然后 crontab -e 加：

       0 10 * * *  /usr/bin/python3 /path/to/trigger_workflows.py >> /var/log/acl-trigger.log 2>&1

   （上面是 UTC 10:00；若服务器是北京时间，想在北京 10:00 跑就写 `0 10 * * *`
     并确认系统时区，或统一用 UTC 表达）

2) 免费在线 cron 服务（无需自己的服务器）
   cron-job.org / UptimeRobot 都能直接发 HTTP 请求，配置见 README。
   它们只能发「静态请求」，所以用下面的 curl 形式即可。

3) 手动补跑
   python trigger_workflows.py --only acl

环境变量
--------
GITHUB_TOKEN   必填，需要 repo 权限（classic）或 Actions:write（fine-grained）
               也可以直接写进 --token 参数
"""

import argparse
import os
import sys
import time

import requests

API = "https://api.github.com"

# 仓库 -> (workflow 文件名, 默认 inputs)
TARGETS = {
    "acl": ("tserverjs/acl-camoufox", "acl-camoufox.yml", {}),
    "kata": ("tserverjs/kata-camoufx", "katabump-renew.yml", {}),
}


def trigger(repo: str, workflow: str, token: str, inputs: dict, ref: str = "main") -> bool:
    url = f"{API}/repos/{repo}/actions/workflows/{workflow}/dispatches"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    payload = {"ref": ref}
    if inputs:
        payload["inputs"] = inputs

    for attempt in range(1, 4):
        try:
            r = requests.post(url, headers=headers, json=payload, timeout=30)
            if r.status_code == 204:
                print(f"✅ 已触发 {repo} / {workflow}  (ref={ref})")
                return True
            # 422 通常是 inputs 声明不匹配，这个重试没用，直接报出来
            if r.status_code == 422:
                print(f"❌ {repo}: inputs 不被接受 —— {r.text[:300]}")
                print("   → 检查 workflow 的 on.workflow_dispatch.inputs 是否声明了这个参数名")
                return False
            print(f"⚠️ {repo}: HTTP {r.status_code} {r.text[:200]}（第 {attempt} 次）")
        except Exception as e:  # noqa: BLE001
            print(f"⚠️ {repo}: 请求异常 {e}（第 {attempt} 次）")
        time.sleep(5)
    return False


def main() -> int:
    ap = argparse.ArgumentParser(description="用外部定时器触发 GitHub Actions 工作流")
    ap.add_argument("--token", default=os.getenv("GITHUB_TOKEN", ""),
                    help="GitHub token（默认读 GITHUB_TOKEN 环境变量）")
    ap.add_argument("--only", choices=list(TARGETS), action="append",
                    help="只触发指定仓库，可重复；不传则全部")
    ap.add_argument("--ref", default="main", help="分支，默认 main")
    ap.add_argument("--dry-run", action="store_true", help="只打印将要发的请求，不真的调用")
    args = ap.parse_args()

    if not args.dry_run and not args.token:
        print("❌ 缺少 token：设置 GITHUB_TOKEN 环境变量或传 --token")
        return 1

    keys = args.only or list(TARGETS)
    results = {}
    for key in keys:
        repo, workflow, inputs = TARGETS[key]
        if args.dry_run:
            print(f"[dry-run] POST {API}/repos/{repo}/actions/workflows/{workflow}/dispatches "
                  f"ref={args.ref} inputs={inputs or '{}'}")
            results[key] = True
            continue
        results[key] = trigger(repo, workflow, args.token, inputs, args.ref)

    print("\n=== 汇总 ===")
    for k, v in results.items():
        print(f"  {k}: {'成功' if v else '失败'}")
    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    sys.exit(main())

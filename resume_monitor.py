#!/usr/bin/env python
from pathlib import Path
REPO_ROOT = Path(__file__).resolve().parent
# -*- coding: utf-8 -*-
"""
run-1793416215 续跑守护：
- 轮询 webapp 上 4a37ae78 任务状态
- running：静默等待
- error / cancelled（看门狗因外部 API 503 过载卡死而终止）：自动 POST /restart 续跑
- done：退出（记日志）
- webapp 进程挂了：自动拉起
用于「外部服务超时导致停止 → 重启继续」的无人值守场景。
"""
import urllib.request, json, time, subprocess, sys, os

_PORT = int(os.environ.get("SHUOHAO_PORT", "8765"))
_HOST = os.environ.get("SHUOHAO_HOST", "127.0.0.1")
API = "http://%s:%d" % (_HOST, _PORT)
JID = "4a37ae78"
WEBAPP_DIR = REPO_ROOT / "webapp"
WEBAPP_LOG = REPO_ROOT / "webapp_run.log"
MON_LOG = REPO_ROOT / "resume_monitor.log"
MAX_RESTARTS = 400
POLL = 60

def log(msg):
    line = "[%s] %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
    print(line, flush=True)
    try:
        with open(MON_LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass

def get_job():
    try:
        with urllib.request.urlopen(API + "/api/job/" + JID, timeout=8) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception as e:
        return {"_err": str(e)[:120]}

def restart_job():
    try:
        req = urllib.request.Request(API + "/api/job/" + JID + "/restart", method="POST")
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.read().decode("utf-8")
    except Exception as e:
        return "ERR:" + str(e)[:160]

def api_up():
    try:
        urllib.request.urlopen(API + "/api/jobs", timeout=5)
        return True
    except Exception:
        return False

def ensure_webapp():
    if api_up():
        return True
    log("webapp 不可达，尝试拉起...")
    try:
        subprocess.Popen(
            ["python", "-u", "server.py", "--port", str(_PORT)],
            cwd=WEBAPP_DIR,
            stdout=open(WEBAPP_LOG, "ab"),
            stderr=subprocess.STDOUT,
        )
        time.sleep(5)
        if api_up():
            log("webapp 已拉起")
            return True
    except Exception as e:
        log("webapp 拉起失败: " + str(e)[:160])
    return False

def main():
    log("=== 续跑守护启动 (job=%s) ===" % JID)
    restarts = 0
    while True:
        j = get_job()
        if "_err" in j:
            log("API 不可达: " + j["_err"])
            ensure_webapp()
            time.sleep(20)
            continue
        st = j.get("status")
        if st == "done":
            log("任务完成 (done)。errors=%d warnings=%d"
                % (len(j.get("errors") or []), len(j.get("warnings") or [])))
            if j.get("errors"):
                log("errors: " + " | ".join(j["errors"])[:500])
            break
        if st == "running":
            steps = j.get("steps") or []
            last = steps[-1] if steps else {}
            log("running | 最后步骤: %s [%s] | 步骤数=%d"
                % (last.get("name"), last.get("status"), len(steps)))
            time.sleep(POLL)
        elif st in ("error", "cancelled"):
            restarts += 1
            if restarts > MAX_RESTARTS:
                log("已达最大续跑次数 %d，停止守护" % MAX_RESTARTS)
                break
            log("任务 %s -> 触发重启续跑 (#%d)" % (st, restarts))
            resp = restart_job()
            log("restart 响应: " + resp[:200])
            time.sleep(12)
        else:
            log("未知状态: " + str(st))
            time.sleep(30)

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log("守护被手动中断")

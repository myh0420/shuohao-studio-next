#!/usr/bin/env python3
from pathlib import Path
REPO_ROOT = Path(__file__).resolve().parent.parent
"""Clean verification of the deterministic pipeline via the web API.
Starts nothing itself; expects a server already listening on BASE.
"""
import http.client
import json
import os
import sys
import time

# Bypass the registry HTTP proxy for local testing.
for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
    os.environ.pop(k, None)

BASE = "127.0.0.1:8799"
ROOT = REPO_ROOT

def req(method, path, body=None):
    conn = http.client.HTTPConnection("127.0.0.1", 8799, timeout=30)
    headers = {"Content-Type": "application/json"} if body is not None else {}
    conn.request(method, path, body=body, headers=headers)
    resp = conn.getresponse()  # single call
    raw = resp.read().decode("utf-8", "replace")
    conn.close()
    try:
        data = json.loads(raw)
    except Exception:
        data = {"_raw": raw, "_status": resp.status}
    return resp.status, data

def main():
    # Load the example outline fixture as the uploaded outline_data.
    outline_path = os.path.join(ROOT, "skills", "novel-outline", "examples", "渡口-outline.json")
    with open(outline_path, encoding="utf-8") as f:
        outline_obj = json.load(f)
    outline_str = json.dumps(outline_obj, ensure_ascii=False)

    payload = json.dumps({
        "outline_data": outline_str,
        "output_dir": os.path.join(ROOT, "output", "verify-run"),
        "default_episodes": 6,
    }, ensure_ascii=False).encode("utf-8")

    status, data = req("POST", "/api/run", payload)
    print(f"[submit] {status} {data}")
    jid = data.get("id")
    if not jid:
        print("NO JOB ID — abort")
        sys.exit(1)

    # Poll until done/error.
    for i in range(60):
        time.sleep(2)
        st, job = req("GET", f"/api/job/{jid}")
        if st == 200 and job.get("status") in ("done", "error"):
            print(f"[poll {i}] status={job.get('status')}")
            result = job.get("result") or {}
            print("ERRORS:", result.get("errors"))
            print("STEPS:")
            for s in result.get("steps", []):
                name = s.get("name")
                state = s.get("status")
                tail = (s.get("stderr") or s.get("stdout") or "")[:120]
                print(f"  - {name}: {state}  {tail if state in ('fail','warn','error','timeout') else ''}")
            out = result.get("output_dir") or job.get("output_dir")
            print("OUTPUT_DIR:", out)
            # List produced files.
            if out and os.path.isdir(out):
                print("FILES:")
                for dp, _, fns in os.walk(out):
                    for fn in fns:
                        fp = os.path.join(dp, fn)
                        rel = os.path.relpath(fp, out)
                        print(f"  {rel}  ({os.path.getsize(fp)} bytes)")
            break
    else:
        print("TIMEOUT waiting for job")

if __name__ == "__main__":
    main()

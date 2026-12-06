#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P2 运行层加固自测：Range 解析、loopback 判定、访问令牌、并发闸门配置。

这些是纯函数/配置合同，不启动真实 HTTP 服务；真实响应头由浏览器手工冒烟。
跑法：python tests/webapp/selftest_http_hardening.py
"""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, WEBAPP  # noqa: E402
sys.path.insert(0, str(WEBAPP))

import server  # noqa: E402

OKS = []
FAILS = []


def check(name, cond, detail=""):
    if cond:
        OKS.append(name)
        print("  ✓ %s" % name)
    else:
        FAILS.append(name)
        print("  ✗ %s%s" % (name, ("  —— " + detail) if detail else ""))


def main():
    print("=" * 62)
    print("P2 运行层加固自测")
    print("=" * 62)

    P = server.Handler._parse_byte_range
    check("无 Range 返回 None", P("", 100) is None)
    check("前闭区间", P("bytes=0-99", 1000) == (0, 99))
    check("开放尾", P("bytes=100-", 1000) == (100, 999))
    check("后缀范围", P("bytes=-100", 1000) == (900, 999))
    check("尾端钳制", P("bytes=0-9999", 1000) == (0, 999))
    check("单字节", P("bytes=0-0", 1) == (0, 0))
    check("起点越界", P("bytes=1000-", 1000) is False)
    check("起止倒置", P("bytes=5-2", 100) is False)
    check("非数字", P("bytes=abc", 100) is False)
    check("空范围", P("bytes=", 100) is False)
    check("非 bytes 单位", P("items=0-1", 100) is False)
    check("零后缀非法", P("bytes=-0", 100) is False)

    check("127.0.0.1 是 loopback", server._is_loopback_host("127.0.0.1"))
    check("::1 是 loopback", server._is_loopback_host("::1"))
    check("[::1] 是 loopback", server._is_loopback_host("[::1]"))
    check("localhost 是 loopback", server._is_loopback_host("localhost"))
    check("0.0.0.0 不是 loopback", not server._is_loopback_host("0.0.0.0"))
    check("局域网 IP 不是 loopback", not server._is_loopback_host("192.168.1.20"))

    old = os.environ.pop("SHUOHAO_ACCESS_TOKEN", None)
    try:
        check("loopback 不启用令牌", server._resolve_access_token("127.0.0.1") == "")
        tok1 = server._resolve_access_token("0.0.0.0")
        check("非 loopback 自动生成令牌", bool(tok1) and len(tok1) >= 20, tok1)
        check("生成后写回环境变量", os.environ.get("SHUOHAO_ACCESS_TOKEN") == tok1)
        check("再次调用保持同一令牌", server._resolve_access_token("0.0.0.0") == tok1)
        os.environ["SHUOHAO_ACCESS_TOKEN"] = "fixed-token"
        check("显式环境变量优先", server._resolve_access_token("0.0.0.0") == "fixed-token")
    finally:
        if old is None:
            os.environ.pop("SHUOHAO_ACCESS_TOKEN", None)
        else:
            os.environ["SHUOHAO_ACCESS_TOKEN"] = old

    check("DEFAULT_CONFIG 默认单任务", server.DEFAULT_CONFIG.get("max_concurrent_jobs") == 1)
    example = json.loads((WEBAPP / "config.example.json").read_text(encoding="utf-8"))
    check("config.example 同步 max_concurrent_jobs",
          example.get("max_concurrent_jobs") == 1, str(example.get("max_concurrent_jobs")))

    src = (WEBAPP / "server.py").read_text(encoding="utf-8")
    for token in ("If-None-Match", "Accept-Ranges", "Content-Range", "413", "_check_access",
                  "max_concurrent_jobs"):
        check("server.py 已接线 %s" % token, token in src)

    print("\n结果：%d 通过，%d 失败" % (len(OKS), len(FAILS)))
    if FAILS:
        for f in FAILS:
            print("  ✗ %s" % f)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
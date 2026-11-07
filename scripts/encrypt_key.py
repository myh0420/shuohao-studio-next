#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
encrypt_key.py — 把模型 API Key 加密为 enc:<base64> 密文，安全写入配置。

支持两种目标存储：
  A) config.json 的 agnes_api_keys（旧链路，--config）
  B) credentials.json 的按 profile 加密数组（新链路，--creds --profile）

用法：
  # 1) 仅打印密文
  python3 scripts/encrypt_key.py --key "sk-xxxx" --master "主密钥"

  # 2) 写入 config.json 的 agnes_api_keys（兼容旧链路）
  python3 scripts/encrypt_key.py --key "sk-aaa" --key "sk-bbb" --master "主密钥" \
      --config webapp/config.json

  # 3) 写入 credentials.json 的某 profile（图片/视频模型多 key）
  python3 scripts/encrypt_key.py --key "sk-openai-A" --key "sk-openai-B" \
      --profile openai --creds webapp/credentials.json --master "主密钥"

  # 4) 查看当前 credentials.json（脱敏）
  python3 scripts/encrypt_key.py --creds webapp/credentials.json --list

  # 5) 删除某 profile 的第 N 个 key（0 基）
  python3 scripts/encrypt_key.py --creds webapp/credentials.json --profile openai --delete-index 0

  # 6) 清空某 profile 的全部 key
  python3 scripts/encrypt_key.py --creds webapp/credentials.json --profile openai --clear

主密钥来源（优先级）：--master > 环境变量 SHUOHAO_MASTER_KEY
密文算法与服务端一致（SHA-256-CTR 流式异或，纯标准库）。
"""
import argparse
import base64
import hashlib
import json
import os
import re
import sys

PLACEHOLDER_KEYS = {"", "test", "sk-test123", "fal-test"}
MASTER_KEY_ENV = "SHUOHAO_MASTER_KEY"


def _keymaterial(master: str, salt: bytes, length: int) -> bytes:
    out = b""
    i = 0
    while len(out) < length:
        out += hashlib.sha256(master.encode("utf-8") + salt + i.to_bytes(4, "big")).digest()
        i += 1
    return out[:length]


def encrypt_secret(plaintext: str, master: str) -> str:
    salt = os.urandom(16)
    data = plaintext.encode("utf-8")
    ks = _keymaterial(master, salt, len(data))
    ct = bytes(a ^ b for a, b in zip(data, ks))
    return "enc:" + base64.b64encode(salt + ct).decode("ascii")


def decrypt_secret(token: str, master: str) -> str:
    blob = base64.b64decode(token[4:])
    salt, ct = blob[:16], blob[16:]
    ks = _keymaterial(master, salt, len(ct))
    return bytes(a ^ b for a, b in zip(ct, ks)).decode("utf-8")


def mask_key(key):
    if not key:
        return ""
    if len(key) <= 8:
        return key[:2] + "***"
    return key[:6] + "***" + key[-2:]


def _resolve(raw, master):
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    out = []
    for r in raw:
        if isinstance(r, str) and r.startswith("enc:"):
            if not master:
                out.append("(密文·主密钥缺失)")
                continue
            try:
                out.append(decrypt_secret(r, master))
            except Exception:
                out.append("(密文·解密失败)")
        else:
            out.append(r)
    return out


def load_creds(path):
    if os.path.exists(path):
        try:
            d = json.load(open(path, encoding="utf-8"))
            if isinstance(d, dict):
                return d
        except Exception:
            pass
    return {}


def save_creds(path, creds):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    json.dump(creds, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=2)


def main():
    ap = argparse.ArgumentParser(description="加密模型 API Key 为 enc: 密文")
    ap.add_argument("--key", action="append", default=[], help="明文 key（可重复多次）")
    ap.add_argument("--master", help="主密钥；缺省读取环境变量 SHUOHAO_MASTER_KEY")
    ap.add_argument("--config", help="[旧] 写入 config.json 的 agnes_api_keys")
    ap.add_argument("--creds", help="[新] credentials.json 路径（按 profile 存多 key）")
    ap.add_argument("--profile", help="目标 profile 名（配合 --creds，如 openai/seedance）")
    ap.add_argument("--list", action="store_true", help="列出 credentials.json（脱敏）")
    ap.add_argument("--delete-index", type=int, help="删除某 profile 的第 N 个 key（0 基）")
    ap.add_argument("--clear", action="store_true", help="清空某 profile 的全部 key")
    args = ap.parse_args()

    master = args.master or os.environ.get(MASTER_KEY_ENV, "")

    # ── list ──
    if args.list and args.creds:
        creds = load_creds(args.creds)
        for name, raw in creds.items():
            resolved = _resolve(raw, master)
            masked = [mask_key(k) for k in resolved]
            print(f"  {name}: {len(resolved)} 个 -> {masked}")
        return

    # ── delete-index / clear ──
    if (args.delete_index is not None or args.clear) and args.creds and args.profile:
        if not master:
            sys.stderr.write("错误：删除需主密钥解密校验（--master 或 SHUOHAO_MASTER_KEY）\n")
            sys.exit(2)
        creds = load_creds(args.creds)
        raw = creds.get(args.profile)
        if isinstance(raw, str):
            raw = [raw]
        if not isinstance(raw, list):
            raw = []
        if args.clear:
            raw = []
            print(f"已清空 {args.profile}")
        elif 0 <= args.delete_index < len(raw):
            removed = _resolve([raw[args.delete_index]], master)
            raw = raw[:args.delete_index] + raw[args.delete_index + 1:]
            print(f"已删除 {args.profile}[{args.delete_index}] = {mask_key(removed[0]) if removed else '?'}")
        else:
            sys.stderr.write(f"错误：index {args.delete_index} 越界（共 {len(raw)} 个）\n")
            sys.exit(1)
        creds[args.profile] = raw
        save_creds(args.creds, creds)
        return

    # ── 加密存储 ──
    if not args.key:
        sys.stderr.write("错误：至少提供一个 --key（或 --list / --delete-index / --clear）\n")
        sys.exit(2)
    if not master:
        sys.stderr.write("错误：缺少主密钥（--master 或环境变量 SHUOHAO_MASTER_KEY）\n")
        sys.exit(2)

    tokens = [encrypt_secret(k, master) for k in args.key]

    if args.config:
        cfg = {}
        if os.path.exists(args.config):
            try:
                cfg = json.load(open(args.config, encoding="utf-8"))
            except Exception as e:
                sys.stderr.write(f"读取 {args.config} 失败：{e}\n")
                sys.exit(1)
        lst = cfg.get("agnes_api_keys")
        if not isinstance(lst, list):
            lst = []
        for t in tokens:
            if t not in lst:
                lst.append(t)
        cfg["agnes_api_keys"] = lst
        json.dump(cfg, open(args.config, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
        print(f"已写入 {len(tokens)} 个密文 key 到 {args.config} 的 agnes_api_keys")
        return

    if args.creds and args.profile:
        creds = load_creds(args.creds)
        raw = creds.get(args.profile)
        if isinstance(raw, str):
            raw = [raw]
        if not isinstance(raw, list):
            raw = []
        for t in tokens:
            raw.append(t)
        creds[args.profile] = raw
        save_creds(args.creds, creds)
        print(f"已写入 {len(tokens)} 个密文 key 到 {args.creds} 的 profile={args.profile}（现共 {len(raw)} 个）")
        return

    # 仅打印
    for k, t in zip(args.key, tokens):
        print(f"# {k[:6]}***  ->  {t}")


if __name__ == "__main__":
    main()

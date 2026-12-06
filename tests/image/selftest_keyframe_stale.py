#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""⑧ 关键帧“按内容跳过”自测。

锁住 agnes_keyframes.py 的两个纯函数：
  [1] 参考图指纹只看文件名/大小/mtime，同图稳定、换图会变
  [2] 新 manifest（有 promptSha/refsSha）严格比指纹
  [3] 旧 manifest（只存 prompt）直接比当次 prompt，能抓住分镜文字/镜头参数变化
  [4] 没 manifest 条目 → 判为变化，宁可多出一张也不拿旧帧冒充新分镜

用法：python tests/image/selftest_keyframe_stale.py
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT  # noqa: E402

sys.path.insert(0, str(ROOT / "skills" / "character-refs" / "scripts"))

import agnes_keyframes as kf  # noqa: E402

passed = 0
failed = []


def check(cond, msg, detail=""):
    global passed
    if cond:
        passed += 1
    else:
        failed.append("%s %s" % (msg, detail))


def main():
    with tempfile.TemporaryDirectory(prefix="selftest_kf_cut_") as td:
        p1 = Path(td) / "ref-1.png"
        p2 = Path(td) / "ref-2.png"
        p1.write_bytes(b"aaaa")
        p2.write_bytes(b"bbbb")

        # [1] 参考图指纹
        fp1 = kf.keyframe_refs_fingerprint([str(p1), str(p2)])
        check(fp1 == kf.keyframe_refs_fingerprint([str(p1), str(p2)]),
              "同参考图指纹稳定")
        p2.write_bytes(b"bbbbbbbb")
        check(fp1 != kf.keyframe_refs_fingerprint([str(p1), str(p2)]),
              "参考图大小变化会改指纹")
        check(fp1 != kf.keyframe_refs_fingerprint([str(p2), str(p1)]),
              "参考图顺序变化会改指纹")

    prompt = "E01-01-c1 当前分镜提示词"
    sha = kf.hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    refs = "refs-aaa"
    prev_new = {"prompt": prompt, "promptSha": sha, "refsSha": refs}

    # [2] 新 manifest：指纹相同复用，任一变化重出
    check(kf.keyframe_cut_changed(prev_new, prompt, sha, refs) is False,
          "新 manifest 指纹相同 → 复用")
    check(kf.keyframe_cut_changed(prev_new, prompt + "改", "sha-other", refs) is True,
          "prompt 变化 → 重出")
    check(kf.keyframe_cut_changed(prev_new, prompt, sha, "refs-bbb") is True,
          "参考图变化 → 重出")
    check(kf.keyframe_cut_changed({"promptSha": sha}, prompt, sha, "refs-bbb") is False,
          "旧条目缺 refsSha → 先复用并补指纹")

    # [3] 旧 manifest：只存 prompt，也能抓住文字变化
    check(kf.keyframe_cut_changed({"prompt": prompt}, prompt, sha, refs) is False,
          "旧 manifest prompt 相同 → 复用")
    check(kf.keyframe_cut_changed({"prompt": "旧提示词"}, prompt, sha, refs) is True,
          "旧 manifest prompt 不同 → 重出")

    # [4] 没有条目 / 坏条目 → 重出
    check(kf.keyframe_cut_changed({}, prompt, sha, refs) is True,
          "无 manifest 条目 → 重出")
    check(kf.keyframe_cut_changed(None, prompt, sha, refs) is True,
          "None 条目 → 重出")

    if failed:
        print("selftest_keyframe_stale: %d passed, %d failed" % (passed, len(failed)))
        for f in failed:
            print("  ✗ " + f)
        return 1
    print("selftest_keyframe_stale: %d passed, 0 failed" % passed)
    return 0


if __name__ == "__main__":
    sys.exit(main())
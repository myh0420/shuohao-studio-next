# -*- coding: utf-8 -*-
"""超长原文「逐章抽提」守卫（2026-12-19）。

旧行为：`_generate_outline_agnes` 里 `duplicate = novel_text[:60000]` 硬截断，
后半本的人物弧光、伏笔回收、结局静默丢失，也不告警——用户只会觉得
「大纲跟后半本没关系」。新行为：有章节结构时先逐章压成功能摘要，整本进 prompt。

判据：
  [1] 章节切分：≥3 个「第N章/回/节」标题才认为有结构，否则回落旧行为
  [2] 分批：单批不超过 DIGEST_BATCH_CHARS 字（允许单章超限独占一批）
  [3] 降级：抽提失败返回 None，meta 标 raw-fallback，调用方仍能跑（截断原文）
  [4] 预算：超过 DIGEST_MAX_BATCHES 批时等距抽样，不无限调用上游
  [5] 集成：超 6 万字且有章节 → 走抽提；≤6 万字 → 完全不调用（零副作用）

用法：python tests/webapp/selftest_outline_digest.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, WEBAPP  # noqa: E402
sys.path.insert(0, str(ROOT / "webapp"))
import creative as C  # noqa: E402
import creative_outline as CO  # noqa: E402  P183：_digest_chapters 的真身在 outline，打桩要打这里
import llm  # noqa: E402  P183：打桩点收敛到 llm
from _src import src_of  # noqa: E402  P183：源码形状断言读碎片拼接

passed = 0
failures = []


def check(cond, label, detail=""):
    global passed
    if cond:
        passed += 1
        print("  ✓ " + label)
    else:
        failures.append(label)
        print("  ✗ %s %s" % (label, detail))


def _mk_novel(n_chapters, per_chapter=800):
    parts = []
    for i in range(1, n_chapters + 1):
        parts.append("第%d章 标题%d\n%s" % (i, i, "正文内容。" * (per_chapter // 5)))
    return "\n".join(parts)


print("[1] 章节切分")
novel = _mk_novel(5)
chs = C._split_chapters(novel)
check(len(chs) == 5, "5 章切出 5 段", str(len(chs)))
check(chs[0]["title"].startswith("第1章"), "首章标题正确", chs[0]["title"])
check("正文内容" in chs[-1]["body"], "末章带正文")
check(C._split_chapters(_mk_novel(2)) == [], "只有 2 章时不认作章节结构")
check(C._split_chapters("没有任何章节标题的散文" * 50) == [], "散文不切章")
cn = "第一章 开端\n内容\n第二章 发展\n内容\n第三章 收束\n内容"
check(len(C._split_chapters(cn)) == 3, "中文数字章节也能切")

print("[2] 分批")
big = [{"title": "第%d章" % i, "body": "x" * 3000} for i in range(1, 7)]
batches = C._batch_chapters(big, limit=6000)
check(all(sum(len(c["body"]) for c in b) <= 6000 for b in batches),
      "每批正文不超过 6000 字")
check(sum(len(b) for b in batches) == 6, "章节不丢")
huge = [{"title": "第1章", "body": "y" * 9000}, {"title": "第2章", "body": "y" * 100}]
check(len(C._batch_chapters(huge, limit=6000)) == 2, "单章超限也独占一批且不丢")

print("[3] 降级")
# P183：`_novel_digest` 与 `_digest_chapters` 拆到同一个模块 creative_outline 后，
# 前者调用后者查的是 creative_outline 的命名空间；patch creative（门面）只是改了门面上
# 那个绑定的副本，桩不会生效 → 会静默跑真函数（假绿）。所以这里必须打 CO。
orig_digest = CO._digest_chapters
CO._digest_chapters = lambda chs, cfg, spec: None
d, meta = C._novel_digest(novel, {}, spec=object())
check(d is None and meta["mode"] == "raw-fallback", "抽提失败 → raw-fallback", str(meta))
check(meta["chapters"] == 5, "失败时仍记录原章节数", str(meta))

print("[4] 预算抽样")
CO._digest_chapters = orig_digest   # [3] 里换成了桩，这里必须换回真函数
calls = {"n": 0}


def fake_call(prompt, cfg, spec, max_tokens=0):
    calls["n"] += 1
    return "第X章 | 摘要 | 转折 | 角色"


orig_call = llm._call_agnes_text
llm._call_agnes_text = fake_call
many = [{"title": "第%d章" % i, "body": "z" * 7000} for i in range(1, 46)]
out = CO._digest_chapters(many, {}, object())
check(out is not None, "45 批仍能产出摘要")
check(calls["n"] == C.DIGEST_MAX_BATCHES,
      "调用次数被夹到上限 %d" % C.DIGEST_MAX_BATCHES, str(calls["n"]))
llm._call_agnes_text = orig_call

print("[5] 正常抽提与集成判据")
CO._digest_chapters = lambda chs, cfg, spec: "第1章 | 梗概 | 转折 | C01"
d2, meta2 = C._novel_digest(novel, {}, spec=object())
check(d2 and meta2["mode"] == "chapter-digest", "有章节 → chapter-digest", str(meta2))
check(meta2["digestChars"] == len(d2), "记录摘要字数", str(meta2))
CO._digest_chapters = orig_digest

check(C._split_chapters(_mk_novel(3)) and len(C._split_chapters(_mk_novel(3))) == 3,
      "3 章正好达到阈值")

# 集成点：确认源码里不再有裸的 6 万字硬截断，且抽提开关存在
# P183：creative.py 拆成 5 个文件，这几句断言要找的代码在 creative_outline /
# creative_script 里，改走 src_of 读碎片拼接（顺序按 _src.FRAGMENTS 登记的原文件先后）。
src = src_of("creative.py")
check("text = novel_text[:60000]" not in src, "旧的 hard slice 已移除")
check("outline_digest" in src, "提供 outline_digest 开关（可 off 回落旧行为）")
check("_novel_digest(raw, cfg, spec=spec)" in src, "大纲主流程真的调用了抽提")

print("\n结果：%d 项通过，%d 项失败" % (passed, len(failures)))
if failures:
    for name in failures:
        print("  FAIL " + name)
    sys.exit(1)

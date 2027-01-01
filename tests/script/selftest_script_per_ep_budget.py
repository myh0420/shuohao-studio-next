#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""⑤剧本逐集 LLM 的输出预算回归自测。

背景（2026-11-27，run-1795759960-e4fe72ca ⑤剧本卡 45 分钟被看门狗杀）：
逐集剧本主轮默认 max_tokens=8192、抢救轮 16384，是「一次出整本」时代的全覆盖
遗留值。但单集节拍有 _max_beats 天花板、产出有上限——实测 LLM 填充成功的
完整单集最大才 ~2133 token（中位 ~1050）。而 8797 free-llm-gateway 的
P14/P6 会把我方传的 max_tokens 当 need 去筛模型：need 8192/16384 时，
out_max 低于它的可用免费模型在预筛就被跳过（不发请求），等于白排掉大半
候选池，加剧「全挂空转 → 挤死故障转移」的死局。

修法（本自测锁定）：
  1. 逐集主轮 _gen_one 默认 max_tokens=4096（覆盖真实最大 2133 的 ~1.9 倍，
     留时长波动余量；让 out_max=4096 的免费模型也进候选池）。
  2. 抢救轮 16384 → 8192（只兜少数失败集二次重写，8192 已绰绰有余，不再全覆盖）。
  3. 不动大纲预算 _outline_token_budget（那是按集数放大的独立场景）与补拍
     _extend_script_agnes 的 16384（整本扩展，非逐集）。

不调真实 LLM，纯源码形状锁。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import WEBAPP  # noqa: E402
sys.path.insert(0, str(WEBAPP))

import creative  # noqa: E402

FAILED = []
PASS = 0


def ok(cond, msg):
    global PASS
    if cond:
        PASS += 1
        print("  ✓ " + msg)
    else:
        FAILED.append(msg)
        print("  ✗ " + msg)


from _src import src_of  # noqa: E402
src = src_of("creative.py")

# 锁定 _generate_script_agnes 函数体（逐集剧本），与大纲函数体隔离
start = src.index("def _generate_script_agnes")
end = src.index("\ndef ", start + 10)
fn = src[start:end]

print("[1] 逐集主轮：_gen_one 默认单集预算 = 4096（非 8192/16384 全覆盖）")
# 精确锁定 _gen_one 的 def 那一行的默认值（函数体里抢救轮合法含 8192，不能整段判 8192 缺席）
_gen_line = fn[fn.index("def _gen_one("):]
_gen_line = _gen_line[: _gen_line.index("\n")]
ok("max_tokens=4096" in _gen_line, "主轮默认 4096")
ok("8192" not in _gen_line and "16384" not in _gen_line, "主轮默认值不含 8192/16384 全覆盖值")

print("[2] 抢救轮：加大预算 = 8192（非 16384 全覆盖）")
ok("max_tokens=8192, extra_note=_rescue_note" in fn, "抢救轮提到 8192")
ok("max_tokens=16384" not in fn, "逐集剧本函数体不再出现 16384 全覆盖值")

print("[3] 不动大纲预算 / 补拍扩展（限定改动面）")
# _outline_token_budget 仍在（按集数放大的独立场景，逐集改不得误伤它）
ok("_outline_token_budget" in src, "大纲预算纯函数仍在")
# 补拍 _extend_script_agnes 的整本扩展 16384 保留（非逐集，不在本次改动范围）；
# 它可能是文件末尾函数，后面没有 \ndef 边界 → find 不到就取到文件末尾，不能崩。
ext_start = src.index("def _extend_script_agnes")
ext_end = src.find("\ndef ", ext_start + 10)
ext = src[ext_start: ext_end if ext_end != -1 else len(src)]
ok("max_tokens=16384" in ext, "补拍扩展仍用 16384（整本扩展，独立场景）")

print("[4] diff/单角色调用点收口（2026-11-27 用户要求：max_tokens 够用即可，不求全覆盖）")
# trim/slim 只回「改动过的拍/台词」（diff），intake 是单角色服装 JSON，
# 都不该用默认 16384 满档——满档会把网关候选池里 out_max 更小的可用免费模型整批筛掉。
# _trim_script_agnes：删拍，只回 remove diff
trim_start = src.index("def _trim_script_agnes")
trim_end = src.find("\ndef ", trim_start + 10)
trim = src[trim_start: trim_end if trim_end != -1 else len(src)]
ok("max_tokens=8192" in trim, "trim 删拍（diff）显式 8192，不再走 _call_agnes_text 默认 16384")
ok("max_tokens=16384" not in trim, "trim 不再用 16384 满档")
# _slim_script_agnes：台词精修，只回 slim diff
slim_start = src.index("def _slim_script_agnes")
slim_end = src.find("\ndef ", slim_start + 10)
slim = src[slim_start: slim_end if slim_end != -1 else len(src)]
ok("max_tokens=8192" in slim, "slim 台词精修（diff）显式 8192，不再走默认 16384")
ok("max_tokens=16384" not in slim, "slim 不再用 16384 满档")
# _gen_intake_agnes 随拆分迁到 creative_cast.py（单角色服装 intake 逻辑）
import creative_cast  # noqa: E402
cast_src = Path(creative_cast.__file__).read_text(encoding="utf-8")
intake_start = cast_src.index("def _gen_intake_agnes")
intake_end = cast_src.find("\ndef ", intake_start + 10)
intake = cast_src[intake_start: intake_end if intake_end != -1 else len(cast_src)]
ok("max_tokens=4096" in intake, "intake 单角色服装 4096（实际 ~0.5k token，8192 虚高）")
ok("max_tokens=8192" not in intake, "intake 不再写死 8192")

print("\n" + "=" * 64)
if FAILED:
    print("⑤剧本逐集输出预算自测：%d 通过 / %d 失败" % (PASS, len(FAILED)))
    for m in FAILED:
        print("  ✗ " + m)
    sys.exit(1)
print("⑤剧本逐集输出预算自测：%d 通过 / 0 失败" % PASS)

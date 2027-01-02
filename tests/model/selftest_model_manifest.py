#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""model_manifest 自测：声明式合同 + 零行为变化 + 第14个模型零代码接入。

覆盖：
  [1] 13 个 profile 都有合法 manifest；apiVersion/auth/ref/response 字段可解析
  [2] 鉴权三态：bearer / key(fal) / none(本地网关) 逐字正确
  [3] 参考图合同：max 截断保序、reject 抛错、agnes 缺省兜底 6 张、字段写入点(agnes vs 其它)
  [4] 响应归一：data[].b64_json / saved[].local_url / task_id / video.local_url / usage
  [5] 工厂接入：manifest 注入 provider；explicit 分支无 manifest 逐字老行为
  [6] schema 校验拒绝非法值；配置写错不打断出图（回落默认）
  [7] **第 14 个模型零代码**：只加配置就能得到正确的鉴权头 / 参考图位置 / 响应归一
  [8] AST 结构锁：11 处鉴权硬编码已清零、工厂注入 manifest、默认合同常量存在

用法：python scripts/selftest_model_manifest.py
"""
import ast
import copy
import json
import sys
from pathlib import Path

# 统一路径锚点：tests/_paths.py 按标志文件向根，测试挪到更深层级也不会断。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, SCRIPTS as HERE, WEBAPP  # noqa: E402
sys.path.insert(0, str(HERE))

import model_manifest as MM  # noqa: E402

passed = 0
failed = []


def check(cond, msg, detail=""):
    global passed
    if cond:
        passed += 1
    else:
        failed.append("%s %s" % (msg, detail))


cfg = json.loads((ROOT / "config" / "models.json").read_text(encoding="utf-8"))

# [1] 所有 profile 有合法 manifest
check(len(cfg["profiles"]) == 13, "13 个 profile", str(len(cfg["profiles"])))
for name, p in cfg["profiles"].items():
    m = p.get("manifest")
    check(isinstance(m, dict), "%s 有 manifest" % name)
    if isinstance(m, dict):
        errs = MM.validate_manifest(m)
        check(not errs, "%s manifest 合法" % name, str(errs))

# [2] 鉴权三态
check(MM.auth_header({"auth": "bearer"}, "sk-x") == {"Authorization": "Bearer sk-x"},
      "bearer 头逐字正确")
check(MM.auth_header({"auth": "key"}, "k1") == {"Authorization": "Key k1"},
      "fal 的 Key 头（不是 Bearer）")
check(MM.auth_header({"auth": "none"}, "ignored") == {}, "none 不发鉴权头（本地网关）")
check(MM.auth_header({}, "sk-x") == {"Authorization": "Bearer sk-x"}, "缺省=bearer 旧行为")
check(MM.auth_header({"auth": "bearer"}, "") == {}, "空 key 不发头")

# [3] 参考图合同
refs = ["r1", "r2", "r3", "r4", "r5", "r6", "r7", "r8"]
m_agnes = MM.manifest_for(cfg, "agnes", "image")
kept, dropped = MM.cap_refs(m_agnes, refs)
check(len(kept) == 6 and kept[0] == "r1" and kept[-1] == "r6", "agnes 6 张上限且保序")
check(dropped == 2, "截掉数量正确", str(dropped))
check(MM.cap_refs(m_agnes, refs[:5])[1] == 0, "未超限不动")
check(MM.cap_refs({}, refs, "agnes-image-2.5-flash")[0] == refs[:6],
      "manifest 缺席时按 model_id 兜底 6 张（旧行为不退化）")
check(MM.cap_refs({"ref": {"max": 9}}, refs)[0] == refs, "max=9 时不截断")
try:
    MM.cap_refs({"ref": {"max": 2, "onOverflow": "reject"}}, refs)
    check(False, "reject 策略应抛错")
except ValueError:
    check(True, "reject 策略抛 ValueError")

p1 = MM.put_refs({"model": "x"}, m_agnes, kept)
check(isinstance(p1.get("extra_body", {}).get("image"), list), "agnes 参考图写进 extra_body.image")
check("image" not in p1, "agnes 不写顶层 image（避免错位）")
p2 = MM.put_refs({"model": "x"}, MM.manifest_for(cfg, "openai", "image"), kept)
check(len(p2.get("image") or []) == 6, "openai 参考图写顶层 image")
check(MM.put_refs({}, {"ref": {"style": "none"}}, refs) == {}, "style=none 不注入参考图")

# [4] 响应归一
resp_img = {"data": [{"b64_json": "AA=="}, {"url": "http://x"}], "usage": {"total_tokens": 12}}
n_img = MM.normalize_response("image", resp_img, MM.DEFAULT_MANIFEST)
check(n_img["bytes"] == "AA==", "优先 data[].b64_json")
check(n_img["usage"] == {"total_tokens": 12}, "usage 抽取")
check(MM.normalize_response("image", {"data": [{"url": "http://x"}]}, MM.DEFAULT_MANIFEST)["bytes"] == "http://x",
      "无 b64 时退 data[].url")
check(MM.get_path({"saved": [{"local_url": "u"}, {"local_url": "v"}]}, "saved[].local_url") == "u",
      "[] 取首个有效元素")

resp_vid = {"task_id": "t-1", "status": "succeeded", "video": {"local_url": "http://v", "url": "http://u"},
            "usage": {"seconds": 10}}
m_vid = MM.manifest_for(cfg, "media-gateway-video", "video")
n_vid = MM.normalize_response("video", resp_vid, m_vid)
check(n_vid["taskId"] == "t-1", "video taskId 归一")
check(n_vid["status"] == "succeeded", "video status 归一")
check(n_vid["videos"] == "http://v", "video.local_url 优先于 video.url")
check(n_vid["usage"] == {"seconds": 10}, "video usage 抽取")

# [5] 工厂接入：零行为变化
sys.path.insert(0, str(ROOT / "webapp"))
import provider_gen as PG  # noqa: E402
from _src import src_of  # noqa: E402  P188 拆包后按碎片清单拼源码

pool = PG.KeyPool(["k-test"])
prov = PG.build_provider("agnes", "image", cfg, pool)
check(prov.manifest.get("auth") == "bearer", "agnes provider 注入 manifest")
check(prov._auth_headers("sk-1") == {"Content-Type": "application/json", "Authorization": "Bearer sk-1"},
      "provider 鉴权头=bearer")
prov_fal = PG.build_provider("seedance", "video", cfg, pool)
check(prov_fal._auth_headers("k-1") == {"Content-Type": "application/json", "Authorization": "Key k-1"},
      "seedance provider 鉴权头=Key")
prov_gw = PG.build_provider("media-gateway-video", "video", cfg, pool)
check(prov_gw._auth_headers("ignored") == {"Content-Type": "application/json"},
      "媒体网关 provider 不发鉴权头（逐字等价旧行为）")
prov_exp = PG.build_provider(None, "image", cfg, pool, explicit={
    "api_base": "http://x", "endpoint": "/v1/images", "model_id": "m"})
check(prov_exp.manifest == {}, "explicit 分支无 manifest（老行为）")
check(prov_exp._auth_headers("sk-9") == {"Content-Type": "application/json", "Authorization": "Bearer sk-9"},
      "explicit 分支仍 bearer")

# [6] schema 校验 + 配置写错回落
check(MM.validate_manifest({"auth": "bad"}), "非法 auth 被校验拒绝")
check(MM.validate_manifest({"ref": {"max": 0}}), "max=0 被拒绝")
check(MM.validate_manifest({"ref": {"onOverflow": "drop"}}), "非法 onOverflow 被拒绝")
bad = copy.deepcopy(cfg)
bad["profiles"]["agnes"]["manifest"]["auth"] = "wrong"
m_bad = MM.manifest_for(bad, "agnes", "image")
check(m_bad["auth"] == "wrong", "配置字段原样透传（校验在保存端，不静默改配置）")
check(MM.auth_header(m_bad, "k") == {"Authorization": "Bearer k"}, "非法 auth 回落 bearer，不打断出图")
check(MM.manifest_for({}, "not-exist", "image")["auth"] == "bearer", "未知 profile 回落默认")
check(MM.manifest_for(cfg, "agnes", "image")["apiVersion"] == MM.API_VERSION, "apiVersion 以代码为准")

# [7] 第 14 个模型：只加配置，零代码
cfg14 = copy.deepcopy(cfg)
cfg14["profiles"]["acme-new"] = {
    "label": "Acme（第14个模型）", "provider": "openai", "api_base": "https://api.acme.test",
    "image": {"endpoint": "/v1/images", "model_id": "acme-4"},
    "manifest": {"apiVersion": "shuohao/v1", "auth": "key",
                 "image": {"ref": {"style": "extra_body", "field": "body.refs", "max": 9, "onOverflow": "reject"},
                           "response": {"bytes": ["images[].b64", "url"]}}},
}
m14 = MM.manifest_for(cfg14, "acme-new", "image")
check(MM.auth_header(m14, "acme-key") == {"Authorization": "Key acme-key"}, "新模型 Key 鉴权零代码")
kept14, _ = MM.cap_refs(m14, refs)
check(len(kept14) == 8, "新模型 9 张上限（8 张不截）")
p14 = MM.put_refs({}, m14, refs)
check(len(p14["body"]["refs"]) == 8, "新模型参考图写 body.refs 零代码")
check(MM.normalize_response("image", {"images": [{"b64": "QQ=="}]}, m14)["bytes"] is not None,
      "新模型响应字段归一零代码")
prov14 = PG.build_provider("acme-new", "image", cfg14, pool)
check(prov14._auth_headers("ak") == {"Content-Type": "application/json", "Authorization": "Key ak"},
      "工厂层零代码拿到新模型鉴权")

# [8] AST 结构锁
pg_src = src_of("scripts/provider_gen.py")
tree = ast.parse(pg_src)
check('"Authorization": "Bearer " + key' not in pg_src and '"Authorization": "Key " + key' not in pg_src,
      "11 处鉴权硬编码已清零")
check("_mf_manifest_for(models_cfg, profile_name, model_type)" in pg_src, "工厂读取 manifest")
check("manifest=None" in pg_src and "self.manifest" in pg_src, "两个基类持有 manifest")
check(MM.DEFAULT_MANIFEST["auth"] == "bearer" and MM.DEFAULT_MANIFEST["ref"]["max"] is None,
      "默认合同常量存在且零行为变化")
mm_src = (HERE / "model_manifest.py").read_text(encoding="utf-8")
check(ast.parse(mm_src) is not None, "model_manifest.py 语法合法")

if failed:
    print("\n失败 %d 项：" % len(failed))
    for f in failed:
        print("  ✗", f)
    raise SystemExit(1)
print("\n✓ %d 项 Manifest 自测全部通过" % passed)

# -*- coding: utf-8 -*-
"""⑨ 视频 prompt json 的 refs 字段必须记「实际传了哪张图」（2026-12-14 报障回归）。

现场：`frames/E01-01/agnes-prompt.json` 里 `refs` 恒为 `{}`，而 seedance.md 里写着
`@图片1 = 青阳宗演武台`、步骤里又写着「141 段使用首帧参考图」——文件看不出这段到底
挂没挂首帧，出问题只能翻步骤日志。根因是写盘时 refs 写死 `{}`，参考图在几十行之后
才由 `_vff_mode` 决定。

判据：
  [1] _refs_from_args：单图 → image、多图 → images、无图 → {}（不写假数据）
  [2] 路径优先写成相对 run 根；不在 run 根下则原样保留（不编造相对路径）
  [3] _merge_refs：保留 declared 图注，image/images 由本次实际结果替换，空值不落盘
  [4] _pj_update_refs：真写盘时 prompt 一字不动；文件缺失/非法/无变化时返回 False
  [5] convert-to-agnes 的声明走 refs.declared（不再和图注混成一层）
  [6] 结构锁：board_video 在参考图定下来之后才回填 refs，且不再无条件写死 {}

用法：python tests/video/selftest_video_prompt_refs.py
"""
import json
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT  # noqa: E402

sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # tests/（P187：让 _src 可 import）
from _src import src_of  # noqa: E402  P187：拆包后按碎片拼回原文件文本
import board_video as board  # noqa: E402

passed = 0
failures = []


def check(cond, label, detail=""):
    global passed
    if cond:
        passed += 1
    else:
        failures.append("%s %s" % (label, detail))


def test_from_args_basic():
    check(board._refs_from_args([]) == {}, "无参数 → 空 refs（纯文生视频）")
    check(board._refs_from_args(None) == {}, "None 也安全 → 空 refs")
    check(board._refs_from_args(["--duration", "10"]) == {},
          "只有别的参数 → 空 refs", str(board._refs_from_args(["--duration", "10"])))

    got = board._refs_from_args(["--ref-image", "/tmp/x.png"])
    check(got == {"image": "/tmp/x.png"}, "单图 → image", str(got))

    got = board._refs_from_args(["--ref-images", "/tmp/a.png,/tmp/b.png"])
    check(got == {"images": ["/tmp/a.png", "/tmp/b.png"]}, "多图 → images", str(got))

    # 多图优先：H3 会先有 --ref-image 再补 --ref-images，此时以多图为准
    got = board._refs_from_args(["--ref-image", "/tmp/a.png",
                                 "--ref-images", "/tmp/a.png,/tmp/b.png"])
    check(got == {"images": ["/tmp/a.png", "/tmp/b.png"]}, "单图+多图 → 以多图为准", str(got))

    # 参数顺序不影响识别
    got = board._refs_from_args(["--duration", "10", "--ref-image", "/tmp/y.png"])
    check(got == {"image": "/tmp/y.png"}, "参数在任意位置都能认出", str(got))

    # 缺值的 --ref-image 不能崩，也不能凭空造路径
    check(board._refs_from_args(["--ref-image"]) == {}, "缺值的 --ref-image 安全跳过")
    check(board._refs_from_args(["--ref-images", " , "]) == {}, "空的多图列表 → 空 refs")


def test_rel_path():
    root = Path(tempfile.mkdtemp(prefix="refroot-"))
    deep = root / "frames" / "E01" / "E01-01-c1.png"
    deep.parent.mkdir(parents=True)
    deep.write_bytes(b"x")

    check(board._rel_ref_path(deep, root) == "frames/E01/E01-01-c1.png",
          "run 根下的图写成相对 posix 路径", board._rel_ref_path(deep, root))

    outside = Path(tempfile.mkdtemp(prefix="outroot-")) / "z.png"
    outside.write_bytes(b"x")
    check(board._rel_ref_path(outside, root).endswith("z.png"),
          "run 根外的图原样保留（不编造相对路径）",
          board._rel_ref_path(outside, root))
    check("/" in board._rel_ref_path(outside, root) and "\\" not in board._rel_ref_path(outside, root),
          "反斜杠统一转 posix", board._rel_ref_path(outside, root))

    check(board._rel_ref_path("", root) == "", "空路径 → 空串")
    check(board._rel_ref_path("/a/b.png", None) == "/a/b.png", "无 run 根时只做斜杠归一")

    got = board._refs_from_args(["--ref-image", str(deep)], root)
    check(got == {"image": "frames/E01/E01-01-c1.png"}, "from_args 接 run 根出相对路径", str(got))


def test_merge_refs():
    declared = {"1": "青阳宗演武台", "2": "平安·身份圣经卡"}
    got = board._merge_refs({"declared": declared}, {"image": "frames/E01/E01-01-c1.png"})
    check(got.get("declared") == declared, "合并保留 declared 图注", str(got))
    check(got.get("image") == "frames/E01/E01-01-c1.png", "合并写入实际首帧", str(got))

    # 换了首帧：旧的 image 必须被替换，不能留两条
    got = board._merge_refs({"image": "old.png", "declared": declared}, {"image": "new.png"})
    check(got.get("image") == "new.png", "新首帧覆盖旧首帧", str(got))
    check("old.png" not in json.dumps(got, ensure_ascii=False), "旧首帧不残留", str(got))

    # 本次纯文生视频（actual 为空）→ 旧的实际路径要清掉，声明保留
    got = board._merge_refs({"image": "old.png", "declared": declared}, {})
    check("image" not in got, "本次没挂图 → 清掉旧 image", str(got))
    check(got.get("declared") == declared, "清 image 时声明仍保留", str(got))

    check(board._merge_refs(None, {}) == {}, "两个都空 → 空对象")
    check(board._merge_refs({"declared": {}}, {}) == {}, "空声明不落盘")


def test_pj_update_refs():
    tmp = Path(tempfile.mkdtemp(prefix="pj-"))
    p = tmp / "agnes-prompt.json"
    prompt = "真人电影感，古装仙侠。镜头【中景】；固定镜头。"
    p.write_text(json.dumps({"prompt": prompt, "refs": {}}, ensure_ascii=False, indent=2),
                 encoding="utf-8")

    ok = board._pj_update_refs(p, {"image": "frames/E01/E01-01-c1.png"})
    data = json.loads(p.read_text(encoding="utf-8"))
    check(ok is True, "有变化 → 返回 True")
    check(data.get("prompt") == prompt, "回填 refs 不动 prompt 一字", data.get("prompt"))
    check(data.get("refs") == {"image": "frames/E01/E01-01-c1.png"}, "refs 写成实际路径", str(data.get("refs")))

    # 再写一次同样的内容：不产生无意义写盘
    check(board._pj_update_refs(p, {"image": "frames/E01/E01-01-c1.png"}) is False,
          "refs 无变化 → 不重复写盘")

    # 声明 + 实际共存
    p.write_text(json.dumps({"prompt": prompt, "refs": {"declared": {"1": "S02"}}},
                            ensure_ascii=False, indent=2), encoding="utf-8")
    board._pj_update_refs(p, {"images": ["a.png", "b.png"]})
    data = json.loads(p.read_text(encoding="utf-8"))
    check(data["refs"].get("declared") == {"1": "S02"}, "declared 与 images 共存", str(data["refs"]))
    check(data["refs"].get("images") == ["a.png", "b.png"], "多图落盘", str(data["refs"]))

    # 缺失 / 非法 / 非对象：一律安全返回 False，不抛异常
    check(board._pj_update_refs(tmp / "nope.json", {"image": "x.png"}) is False, "文件不存在 → False")
    bad = tmp / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    check(board._pj_update_refs(bad, {"image": "x.png"}) is False, "非法 json → False")
    arr = tmp / "arr.json"
    arr.write_text("[]", encoding="utf-8")
    check(board._pj_update_refs(arr, {"image": "x.png"}) is False, "顶层不是对象 → False")
    check(arr.read_text(encoding="utf-8") == "[]", "非法内容不被改写")


def test_convert_declared():
    """convert-to-agnes 的图注必须放 refs.declared，不能再和图注混成一层。"""
    import importlib.util
    cand = ROOT / "scripts" / "convert-to-agnes.py"
    spec = importlib.util.spec_from_file_location("c2a_refs", str(cand))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    parsed = {"refs": {"1": "S02", "2": "沈砚·身份圣经卡"}, "shots": [],
              "blocking": "", "soundscape": "", "music": ""}
    out = mod.to_agnes_with_refs(parsed, "E01-01")
    check(out.get("refs") == {"declared": {"1": "S02", "2": "沈砚·身份圣经卡"}},
          "声明写进 refs.declared", str(out.get("refs")))
    check("prompt" in out and isinstance(out["prompt"], str), "prompt 仍在")

    out2 = mod.to_agnes_with_refs({"refs": {}, "shots": [], "blocking": "",
                                   "soundscape": "", "music": ""}, "E01-02")
    check(out2.get("refs") == {}, "没有图注 → refs 空对象（不是 {'declared': {}}）", str(out2.get("refs")))


def test_assemble_ref_list():
    """⑨ 多图参考组图：人物+场景优先，关键帧只在还有余量时插到最前。"""
    got = board._assemble_ref_list("kf.png", ["a.png", "b.png"], "sc.png", 6)
    check(got == ["kf.png", "a.png", "b.png", "sc.png"], "有余量：关键帧→人物→场景", str(got))

    got = board._assemble_ref_list("kf.png", ["a.png", "b.png", "c.png", "d.png", "e.png"], "sc.png", 6)
    check(got[-1] == "sc.png" and len(got) == 6, "上限 6：人物+场景先吃满", str(got))
    check("kf.png" not in got, "上限 6：关键帧让位，不砍人物", str(got))

    got = board._assemble_ref_list("", ["a.png", "b.png"], "sc.png", 3)
    check(got == ["a.png", "b.png", "sc.png"], "无关键帧：人物在前、场景在后", str(got))
    check(board._assemble_ref_list("sc.png", [], "sc.png", 6) == ["sc.png"],
          "关键帧恰好是场景图 → 去重只喂一张")
    check(board._assemble_ref_list("", [], "", 6) == [], "全空 → 空列表（回落纯文生视频）")
    check(board._assemble_ref_list("kf.png", ["a.png"], "", 2) == ["kf.png", "a.png"],
          "无场景图时名额让给人物，关键帧仍第一")
    check(board._assemble_ref_list("kf.png", ["a.png"], "sc.png", 1) == ["a.png", "sc.png"],
          "非法上限（1）夹到 2：人物+场景优先，关键帧不挤")


def test_pj_set_prompt():
    tmp = Path(tempfile.mkdtemp(prefix="pjset-"))
    p = tmp / "agnes-prompt.json"
    p.write_text(json.dumps({"prompt": "原文", "refs": {"images": ["a.png"]}},
                            ensure_ascii=False, indent=2), encoding="utf-8")
    ok = board._pj_set_prompt(p, "图序说明\n原文")
    data = json.loads(p.read_text(encoding="utf-8"))
    check(ok is True and data["prompt"] == "图序说明\n原文", "实际发出的 prompt 写回文件")
    check(data["refs"] == {"images": ["a.png"]}, "写 prompt 不动 refs")
    check(board._pj_set_prompt(p, "图序说明\n原文") is False, "prompt 无变化 → 不重复写盘")
    check(board._pj_set_prompt(tmp / "nope.json", "x") is False, "文件不存在 → False")


def test_source_lock():
    src = src_of("board_video.py")
    check("_refs_from_args(_ref_args" in src,
          "结构锁：回填用的是实际参考图参数 _ref_args")
    check("_pj_update_refs(" in src, "结构锁：回填走 _pj_update_refs")
    # 回填必须在 _ref_args 定稿之后：找最后一个 --ref-images 追加点与回填点的先后
    i_multi = src.rfind('_ref_args += ["--ref-images"')
    i_back = src.find("_refs_actual = _refs_from_args")
    check(i_multi != -1 and i_back > i_multi,
          "结构锁：H3 多图补完才回填 refs（否则 refs 只记到单图）",
          "multi=%d back=%d" % (i_multi, i_back))
    # 旧的写死 refs 只允许出现在「初写」位置，且必须紧邻 prompt 文本写入
    n_hard = len(re.findall(r'"refs": \{\}', src))
    check(n_hard >= 1, "初写仍保留 refs:{} 占位（随后由回填覆盖）", str(n_hard))
    # 参考模式：关键帧必须进 images 第一位，且提示词说明图序
    check("_assemble_ref_list(_kf_ref" in src, "结构锁：reference 模式用统一组图函数")
    check("_REF_IMAGE_HINT" in src, "结构锁：图序说明存在")
    check("_ref_kf_on" in src and "video_ref_keyframe" in src, "结构锁：关键帧入参考图有开关")
    i_asm = src.find("_assemble_ref_list(_kf_ref")
    i_hint = src.find("_REF_IMAGE_HINT + prompt_text")
    check(i_asm != -1 and i_hint > i_asm, "结构锁：先定参考图、再按结果加图序说明")


def main():
    test_from_args_basic()
    test_rel_path()
    test_merge_refs()
    test_pj_update_refs()
    test_assemble_ref_list()
    test_pj_set_prompt()
    test_convert_declared()
    test_source_lock()
    if failures:
        print("✗ %d 项失败：" % len(failures))
        for f in failures:
            print("   -", f)
        sys.exit(1)
    print("✓ %d 项自测全部通过" % passed)


if __name__ == "__main__":
    main()

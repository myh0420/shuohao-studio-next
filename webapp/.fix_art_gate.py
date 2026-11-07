# 一次性数据修复：让 run-1793875924/art/art.json 通过 novel-art 的两道门禁
# 1) 反向提示词补禁人词（PEOPLE_BAN: people|human|figure|character|crowd）
# 2) image.prompt 去掉混入的中文，并补 sheet.md 硬要求 "Absolutely no people anywhere"
# 3) lighting 从「中文字符串数组」改成规范的 {state, prompt} 对象数组（prompt 为英文）
import json
import pathlib
import shutil

# 仓库根目录（本文件位于 <root>/webapp/），避免硬编码本机绝对路径。
REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
ROOT = REPO_ROOT
P = ROOT / "output/run-1793875924/art/art.json"
BAK = pathlib.Path(str(P) + ".bak-20261106")
if not BAK.exists():
    shutil.copy2(P, BAK)
    print("backup ->", BAK.name)

doc = json.loads(P.read_text(encoding="utf-8"))

BAN = ", people, person, human, human figure, character, crowd, silhouette, warped perspective, melted geometry"
NO_PEOPLE = " Absolutely no people anywhere, empty scene with no human presence."

# image.prompt 里混入的中文 → 英文（报告只点名 S02 / S03）
PROMPT_FIX = {
    "S02": [
        ("with缠绕 vines", "with entwined vines"),
        ("moonlight from upper right穿透 through", "moonlight from upper right piercing through"),
    ],
    "S03": [
        ("两侧回廊可见斗拱层叠结构。仙侠古风，庄严肃穆，电影级场景，宽景深，8K分辨率，无现代元素",
         "Side corridors reveal layered dougong brackets, xianxia ancient style, solemn and majestic, "
         "cinematic scene, deep focus, 8K resolution, no modern elements"),
    ],
}

# state 保留中文标签（报告里给人看），prompt 是英文出图提示词（门禁扫它）
LIGHTING = {
    "S01": [
        ("午后暖金侧光", "Warm golden afternoon side light raking across the platform from upper left, strong chiaroscuro, solemn and imposing"),
        ("法阵幽蓝灵光", "Faint blue spiritual glow emanating from the center of the Bagua formation, subtle and diffused"),
        ("云海柔光", "Soft diffused light scattering through the distant sea of clouds, cool green-teal overall grade, ethereal xianxia mood"),
    ],
    "S02": [
        ("冷月丁达尔光柱", "Cold moonlight around 6500K from the upper right piercing the black fog, visible Tyndall light beams"),
        ("封印残纹金光", "Faint golden light around 3200K from the weathered seal runes on the stone platform, barely visible in darkness"),
        ("黑雾幽蓝光晕", "Blue-violet halo around 4500K enveloping the dark mist at the cliff base"),
    ],
    "S03": [
        ("白昼·暖白日光", "Daytime: warm white daylight slanting through high side windows, Tyndall beams, sacred and solemn"),
        ("夜晚·冷蓝月光", "Night: cool blue moonlight diffusing through the hall, contrasted with golden heavenly balance light"),
        ("高潮·漆黑幽光", "Climax: pitch-black vertical glow piercing the ceiling void above the altar, mingling with residual warm gold light"),
    ],
    "S04": [
        ("金黑强光对冲", "Golden and ink-black light streams colliding in the central conflict zone, high-contrast dramatic lighting"),
        ("冷青灰蓝基调", "Cool teal-grey-blue ambient base tone, fractured skylight leaking through broken cloud edges"),
        ("神力流动辉光", "Flowing luminous trails along the divine energy paths, solemn and epic atmosphere"),
    ],
}

CJK = lambda s: any("\u4e00" <= ch <= "\u9fff" for ch in s)

for sc in doc.get("scenes", []):
    sid = sc.get("id")
    img = sc.setdefault("image", {})
    neg = img.get("negativePrompt", "")
    if "people, person, human" not in neg:
        img["negativePrompt"] = neg.rstrip(", ") + BAN
    prompt = img.get("prompt", "")
    for zh, en in PROMPT_FIX.get(sid, []):
        prompt = prompt.replace(zh, en)
    if "Absolutely no people anywhere" not in prompt:
        prompt = prompt.rstrip(". ") + "." + NO_PEOPLE
    img["prompt"] = prompt
    assert not CJK(img["prompt"]), sid + " prompt still has CJK"
    lights = sc.get("lighting") or []
    if lights and all(isinstance(x, str) for x in lights):
        pairs = LIGHTING.get(sid)
        assert pairs and len(pairs) == len(lights), sid + " lighting mapping missing"
        sc["lighting"] = [{"state": st, "prompt": en} for st, en in pairs]

P.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print("updated:", P)
print("scenes:", len(doc.get("scenes", [])), "props:", len(doc.get("props", [])))

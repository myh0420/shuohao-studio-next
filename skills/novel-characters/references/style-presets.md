# 画风预设（2.x 版本）

> 本文档是 1.x `style-presets.md` 的 2.x 适配版。
> 1.x 的"五块"在 2.x 里拆成了 4 块（medium + style + clean + neg），
> 外加一个场景/道具 sheet 提示词约定。本文件统一说明。

## 核心原则（和 1.x 一致）

**换风格是整套换，不是只换一句"画风"**：每个预设的 `medium / style / clean / neg` 必须整块取用，不能混搭——特别是 `neg`，写实禁 `digital painting`、动漫禁 `photorealistic`，反过来的话画面会变成四不像。

2.x 校验门会检查：
- `clean` 里必须写"white background"（否则背景白度门不过）
- `medium` 只能是 `photo` 或 `drawn`
- 风格与反向提示词不能搞反

## 内置预设

```bash
# 列出全部预设
node scripts/character-refs.mjs looks

# 导出预设模板（改完存成 my-look.json，用 --look my-look.json 传入）
node scripts/character-refs.mjs look-template realistic > my-look.json
node scripts/character-refs.mjs look-template anime > my-look.json
```

### realistic-photo（写实照片，默认）

```json
{
  "id": "realistic-photo",
  "label": { "zh": "写实照片", "en": "Realistic photo", "ja": "写実写真" },
  "medium": "photo",
  "style": "A real photograph, not a render: shot on a full-frame digital camera with an 85mm portrait lens at f/5.6, natural true-to-life colors and white balance. Natural skin texture with the pores and fine lines the person's age calls for, a no-makeup look, no retouching, no beauty filter. Real fabric with natural creases. Subtle film grain.",
  "clean": "White seamless paper backdrop lit to pure white. A soft directional key light from the front-left with a weaker fill, so the face and clothes have gentle natural shadows and volume. Exactly one person, empty hands, no props, no text, no watermark.",
  "neg": "CGI, 3D render, digital painting, illustration, anime, airbrushed skin, smooth plastic skin, waxy skin, doll face, beauty filter, overly symmetrical face, oversharpened, HDR, glossy, over-saturated, flat lighting, porcelain skin, big anime eyes"
}
```

**适用场景**：真实感角色设定图、参考图。2.x 出图时 skin/pores/fabric texture 进提示词。

**注意**：`neg` 里**不**禁 `photorealistic`——写实就是要真实感，禁了会出 CG 渲染风。

---

### anime（动漫/二次元，默认）

```json
{
  "id": "anime",
  "label": { "zh": "动漫", "en": "Anime", "ja": "アニメ" },
  "medium": "drawn",
  "style": "A clean 2D Japanese anime illustration, like official character art for a TV anime: crisp confident line art of even weight, cel shading with one soft shadow tone and a few sharp highlights, flat clean colors, anime-style eyes with clear highlights, a small simplified nose and mouth, hair drawn in smooth clumps with glossy highlight bands. Fabric folds drawn as simple lines.",
  "clean": "Plain pure white background, evenly lit, with at most a faint soft shadow under the feet. Exactly one character, empty hands, no props, no text, no watermark.",
  "neg": "photograph, photorealistic, realistic skin texture, pores, film grain, 3D render, CGI, semi-realistic, painterly, watercolor, sketch, rough lines, messy lines, heavy shading, gradient background, character sheet, multiple views, chibi, super deformed"
}
```

**适用场景**：二次元角色设定图。2.x 出图时毛孔/颗粒/皮肤质感**不会出现**——因为 `neg` 里禁了。

**注意**：`neg` 里**必须**禁 `photorealistic / 3D render / pores`——这三样在动漫风里全是反效果。

---

## 自定义画风

想换风格（国风 / ink3d / 美漫 / …）：

```bash
# 基于最接近的内置预设生成模板，改完存成 my-look.json
node scripts/character-refs.mjs look-template realistic > my-look.json

# 编辑 my-look.json：改 style（渲染描述）、clean（背景与光）、neg（反向词）
# 关键：
#   - medium 写成 'drawn' = 画出来的（不走照片质感）
#   - medium 写成 'photo' = 照片质感（皮肤层进提示词）
#   - clean 里必须保留 white background（白底门必查）
#   - neg 要反过来：如果风格是"画出来的"，要把 'photorealistic' 加进去禁掉
```

**示例：ink3d 国风（基于 realistic 修改）**

```json
{
  "id": "ink3d",
  "label": { "zh": "ink3d 国风", "en": "Ink3D Chinese style" },
  "medium": "drawn",
  "style": "Chinese ink-wash painting meets 3D cinematic rendering: visible brush stroke texture, layered wash of indigo and sepia, misty atmospheric depth, subtle paper grain texture overlaid on a rendered base. Figure quality of 3D concept art with traditional Chinese ink aesthetic infusion.",
  "clean": "Plain pure white background, evenly lit, with at most a faint soft shadow under the feet. Exactly one character, empty hands, no props, no text, no watermark.",
  "neg": "photograph, photorealistic, pores, film grain, HDR, glossy, western comic, western cartoon, anime eyes, kawaii, chibi, oversaturated colors, plastic skin, doll face"
}
```

改完用法：

```bash
node scripts/character-refs.mjs new <intake.json> --out <目录> --look my-look.json
```

## 2.x 校验门对画风的要求

2.x `check` 命令会检查以下条目：

| 门 | 检查项 | 失败原因 |
|---|---|---|
| `white` | 四边白度 ≥95%（face-front 上边+两侧上半） | clean 里没写"white background" |
| `style-consistency` | 同组所有图 medium 一致 | 混用了 photo/drawn |
| `neg-coherent` | neg 不含风格自相矛盾的项 | 写实的 neg 里出现 `photorealistic`（矛盾），或动漫的 neg 没禁 `pores` |

## 场景/道具 sheet 提示词（art.json）

2.x `novel-art` **不出图**，只交提示词。场景/道具的 `image.sheet` 字段是专门写给下游出图用的"版面指令"——它应该包含：
1. 画幅比例（16:9 landscape 或 9:16 portrait）
2. 分区布局（如"LEFT 60% 全景，RIGHT 40% 竖排三张细节"）
3. 白底要求（`PURE WHITE BACKGROUND`）
4. 人物数量（`no people`）
5. 质感短语（`weathered, lived-in materials`）

《尘镜归墟》art.json 的场景 sheet 已遵循此格式，可直接拿去调 `agnes_scene.py` 出图。

## 和 1.x 的差异

| 维度 | 1.x | 2.x |
|---|---|---|
| 预设字段 | `render / surface / lighting / negative / tags`（5 块） | `medium / style / clean / neg`（4 块） |
| 默认画风 | `realistic`（半写实厚涂） | `anime`（动漫） |
| 换画风命令 | `node scripts/novel-characters.mjs styles` | `node scripts/character-refs.mjs look-template <preset>` |
| 画风快照 | 进 `cast.json` | 进 `asset.json` 的 `outfit.look` |
| 换画风 | 重跑 `intake` + `new` | `restyle <asset.json> --look <新画风>` |
| 场景出图 | skill 内出图 | skill **不出图**，交由下游（`agnes_scene.py` 等） |

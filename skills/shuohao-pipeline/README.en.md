[![中文](https://img.shields.io/badge/%E4%B8%AD%E6%96%87-8b1a1a?style=for-the-badge&labelColor=f2e3e3&color=b07070)](README.md)
[![English](https://img.shields.io/badge/English-8b1a1a?style=for-the-badge)](README.en.md)
[![Follow on X](https://img.shields.io/badge/Follow-%40eternityspring-b07070?style=for-the-badge&labelColor=8b1a1a&logo=x&logoColor=f2e3e3)](https://x.com/eternityspring)

# shuohao-pipeline — the fully automatic short-drama pipeline

One command runs every stage ①→⑧ with **no questions, no waiting, no sign-off**.

The user supplies only the novel file path plus episode count / duration / genre / art style; everything else is
automatic. Internally it calls, in order:
`novel-outline` → `novel-characters` → `novel-art` → `novel-script` → `novel-staging` →
`character-refs` → `novel-storyboard` → `shuohao-report`.

## When to use

When the user says "run it fully automatically" / "one-click production" / "full pipeline" and has given the
novel file path plus the basic parameters.

## Prerequisites: the user must supply all of these up front

| Parameter | Example | Note |
| --- | --- | --- |
| Novel file | `E:\Work\小说\尘镜归墟\xxx.docx` | docx or txt |
| Project dir | `E:\Work\小说\尘镜归墟\短剧制作\` | outputs land here |
| Episode count | 5 | |
| Duration per episode | 2 min | |
| Genre | xianxia | determines the hook types |
| Art style | ink3d | ink-wash / ink3d / realistic / anime |
| Prompt language | en | en (MiniMax H3) or zh |

If anything is missing, ask before starting. Do not guess.

## Output layout

```
<project dir>/
├── outline/        ① <title>-outline.json / .md / outline-report.html
├── characters/     ② <title>-cast.json / .md / cast-report.html
├── art/            ③ <title>-art.json / .md / art-report.html
├── script/         ④ <title>-script.json / .md / script-report.html
├── staging/        ⑤ staging-report.html (main deliverable) + staging.json; Markdown on demand
├── storyboard/     ⑦ <title>-storyboard.json / .md + E01-01/ segment folders
└── report.html     ⑧ merged single page (same level as the storyboard segment folders)
```

## Execution order (strict, no skipping)

| Step | skill | Input | Output |
| --- | --- | --- | --- |
| ① | novel-outline | novel txt + episodes / duration / genre | `outline/<title>-outline.json` + `.md` + `outline-report.html` |
| ② | novel-characters | ① outline.json | `characters/<title>-cast.json` + `.md` + `cast-report.html` |
| ③ | novel-art | ① outline.json | `art/<title>-art.json` + `.md` + `art-report.html` |
| ④ | novel-script | ①②③ outputs | `script/<title>-script.json` + `.md` + `script-report.html` |
| ⑤ | novel-staging | ④ script.json + ③ art.json + ① outline.json | `staging/staging-report.html` + `staging.json` |
| ⑥ | character-refs | ② cast.json + `--look` | `cast/<char>/asset.json` + `default/ten-view.v<N>.png` |
| ⑦ | novel-storyboard | ①②③④⑤⑥ outputs | `storyboard/<title>-storyboard.json` + `.md` + `E01-01/` |
| ⑧ | shuohao-report | ①②③④⑦ reports | `report.html` |

Key points:

- In automatic mode ①②③ are marked "no images needed" and emit text settings only; `art.json` carries no real
  scene images, so ⑤ staging results are all marked **draft** mode and upgraded to **refined** once ⑨ produces
  real scene art.
- ① contains a "user sign-off" moment (which thread to cut, which characters to merge, which episode gets the
  big beat). In automatic mode **accept the default recommendation** and pass it to the skill as already
  confirmed — never wait for the user.
- ⑤ blocking sentences are **injected automatically** by the pipeline into each segment's `blocking` in
  board.json — no manual copying. When nobody has been placed on the plan, a fallback sentence is derived
  from the cast, so a fully automatic pipeline needs no manual arranging; placements dragged in the staging
  report survive a full rerun (⑤ skips regeneration when placements exist), and the webapp job detail can
  re-run videos per episode (`POST /api/regen-episode`).
- **staging is not merged into the report** — upstream 2.x report composes only 5 panels
  (outline / characters / art / script / storyboard).
- **⑥ bible cards must exist before ⑦ runs, otherwise storyboard gate 19 fails.**

## ⑥ Generating the ten-view bible card

```bash
CAST_DIR=<project dir>/cast
# 1. turn cast.json into an intake
node <skill>/scripts/character-refs.mjs intake-template > $CAST_DIR/${char}-intake.json
# 2. fill in layers (read from cast.json, or leave blank and let the model default them)
# 3. create the asset dir
node <skill>/scripts/character-refs.mjs new $CAST_DIR/${char}-intake.json \
  --out $CAST_DIR --look <art style>
# 4. generate the ten-view bible card (gen-studio, the success-logic version)
#    --profile follows the current image_profile (default agnes; ark / openai / comfyui_local also fine)
node <skill>/scripts/character-refs.mjs gen-studio $CAST_DIR/$char/asset.json \
  --profile <image_profile>
```

## ⑨ Image generation (optional / standalone)

> ①–⑧ produce text and structure only (prompts + JSON/HTML). No images at all. The real visual assets are
> generated separately after ⑧.

**Trigger**: outside the automatic main chain — run it when the user explicitly asks to "generate images / video".

### Engine selection (Agnes is not hardcoded)

All three branches go through the **multi-model configuration centre** `config/models.json`, driven by
`defaults.image_profile` / `defaults.video_profile` (default `agnes`, byte-for-byte identical to the old
behaviour).

| profile | Capability | Model / key |
| --- | --- | --- |
| `agnes` (default) | image + video + LLM | `agnes-image-2.5-flash` / `agnes-video-2.5-flash`; `AGNES_API_KEY` |
| `ark` | image + video | Doubao `doubao-seedream-4-5-251128` / `doubao-seedance-2-0-250615`; `ARK_API_KEY` |
| `openai` | image (+LLM) | `gpt-image-2`; `OPENAI_API_KEY` |
| `seedance` | video only | `seedance-2.5` (fal.ai) |
| `minimax_h3` | video only | `h3` |
| `comfyui_local` | image + video (local workflow, no key) | local ComfyUI |
| `deepseek` | LLM only | `deepseek-chat` |

`image_profile` accepts only profiles carrying an `image` block, `video_profile` only those with `video`, and
`llm_profile` only those with `llm` — a mismatch degrades or errors for that stage. The three are independent,
so you can mix "images on ark + video on seedance".

Single entry points:
- images → `python scripts/provider_gen.py image --profile <p> --art <art.json> --outdir <dir>`
  (the legacy `agnes_sceneprops.py` is folded into the provider layer)
- video → `python scripts/provider_gen.py video --profile <p> --prompt "<prompt>" --out <file.mp4>`
- ten-view bible card → `node character-refs.mjs gen-studio <asset.json> --profile <p>`

Pick it in the web UI's "model config" page, or switch from the CLI with
`python webapp/model-config.py set image ark` — the two are equivalent.

### The three branches

1. **Character reference images** → the `character-refs` skill: anchor full body + front / side / back + details
   + the **ten-view bible card**
2. **Scene / prop images** → `provider_gen.py image --art <art.json> --outdir <dir>`, fed from ③ `art.json`'s
   frame settings. The resulting scene art can be written back into ⑤ to upgrade staging from **draft** to
   **refined**
3. **Storyboard keyframes / video** → `provider_gen.py image|video`, fed from ⑦ `storyboard.json`'s per-cut
   `frame` / `h3` prompts (batch keyframes also have `scripts/gen_frames_v3.py`). Character refs (branch 1)
   serve as consistency references here

> ⚠️ **Reference-image protocols differ per engine** and are handled internally by `provider_gen.py` /
> `studio_tenview.py`, so callers need not care: `agnes` uses `extra_body.image`, `ark` / `openai` use a
> top-level `image` array, and `comfyui_local` supports no reference images (it degrades to pure text-to-image,
> with lower consistency).

After video generation you can **optionally** run `character-qc` for character drift detection.

## Hard rules (violations fail silently)

- Storyboard segment folders (`E01-01/`) must sit **at the same level** as the storyboard report html — never
  nested under `segments/`
- ⑦ depends on ①②③ outputs for reference settings (text prompts); skip a stage and you lose that class of
  reference
- **staging blocking sentences are injected into board.json automatically — do not copy them by hand**
- **character-refs bible cards must exist before storyboard runs, otherwise gate 19 fails**
- Name output directories after the drama, never "demo" or "test"
- ⚠️ Check local disk quota before generating (e.g. when the E: drive is tight) — batch generation will fill it

## Automatic-mode code of conduct

1. **No questions** — every parameter has a default or was supplied
2. **No sign-off waits** — for novel-outline's "which thread to cut", take the script's recommended default
3. **No confirmation waits** — finish a step and move straight to the next; never ask "shall I continue?"
4. **Errors don't abort silently** — when a step fails, print the error, stop, and report completed steps

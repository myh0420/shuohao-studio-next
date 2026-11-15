[![中文](https://img.shields.io/badge/%E4%B8%AD%E6%96%87-f2e3e3?style=for-the-badge&labelColor=f2e3e3&color=b07070)](README.md)
[![English](https://img.shields.io/badge/English-8b1a1a?style=for-the-badge)](README.en.md)
[![Follow on X](https://img.shields.io/badge/Follow-%40eternityspring-b07070?style=for-the-badge&labelColor=8b1a1a&logo=x&logoColor=f2e3e3)](https://x.com/eternityspring)

# novel-storyboard

Storyboarding for AI short drama: turns novel-script's beat flow into a worklist you can hand straight to a video model. This is the first layer in the pipeline that talks directly to that model, and the premise is baked in: **shots are generated, so one more cut costs almost nothing** — and the short-drama attention span runs on ~3-second cuts. Hence a three-level structure:

```
segment = one video-generation call, ≤ 15s, never crosses scenes
 ├─ cuts × 3–5 = intra-segment edits, 2–5s each (hard gate), each claiming script beats
 ├─ frames    = one keyframe per cut: the master frame pinned at 0.00s,
 │              sub-frames pinned at their own cut marks
 └─ H3 prompt = one per segment; multi-picture alignment + [Shot k] cut times audited verbatim
```

- **A dialogue's shot–reverse-shot lives inside one segment, one generation** — wide, close on A, close on B are separate 2–5s cuts, each composition controlled by its own storyboard frame instead of gambling on prose
- **The alignment instruction is derived, not written** — the multi-picture line (`Picture 2 aligns with the 3.00-second mark…`) and every `[Shot k] At 00:0X.XXX` cut time are computed from cut durations, and validate audits them **character for character**: change a duration without updating the prompt and it blocks
- **Prompts follow the official spec: English by default, one shot per line** — each shot on its own line with its cut time; dialogue, lyrics and on-screen text keep their original language per the official rules (`<d>[Chinese] …</d>` verbatim). `promptLang: 'zh'` switches the whole prompt to Chinese. The writing spec is internalized as `references/h3-prompt.md` — **this skill is self-contained and depends on no external skill**
- **Frames are asset composition, not invention** — every frame carries a reference manifest: the scene / character / prop sheets it must be built from. **This skill does not generate the images**; the prompt and that manifest are the deliverable

Outputs `storyboard.json`, a Markdown shot list, and a self-contained `storyboard-report.html`:

![storyboard-report.html](assets/report.webp)

## Twenty-two quality gates, all code

Same stance as the other four skills in this repo: **a checklist the model grades itself on is worthless.**

| Gate | Rule |
| --- | --- |
| **Full beat coverage** | every script beat claimed exactly once, in order, contiguous, cut-level |
| Segment duration | 0 < Σcuts ≤ 15s (the single-generation cap; tune `params.maxSegmentSeconds`) |
| **Cut duration** | every cut 2–5s — the ~3s rhythm is a **hard gate**, not advice |
| Dialogue fits | dialogue seconds of claimed beats ≤ cut seconds, per cut |
| Episode total | Σ segments within ±15% of the script's `targetSeconds` |
| On-screen cap | ≤ 3 characters per cut, more requires a breakdown note |
| Segment ID discipline | `E01-01` format, sequential — the segment ID is the asset filename |
| Size word | the Chinese shot-size word (e.g. 特写) must appear in the cut's frame prompt |
| Camera vocabulary | camera moves use H3's official terms (`Push In` / `Pan Left` / `Tracking Shot`…) and must appear inside **that cut's own [Shot k] passage** |
| **H3 structure** | the alignment line is **derived from the cut structure and audited verbatim**; three fields in order; every `[Shot k]` cut time equals the running sum of prior cut durations |
| **H3 dialogue verbatim** | every claimed line appears verbatim inside a `<d>` block — one changed punctuation mark fails |
| **Prompt language consistency** | prose audited both ways against `promptLang`: Chinese drama written in English fails, English mode mixing Chinese fails |
| Frame-prompt hygiene | Chinese, non-empty (it names characters on purpose — a name points at the attached design sheet) |
| No names in video prompts | the H3 body (in either language) and the Seedance shot text carry no character names or aliases — required by both official prompt guides. Checked with `--outline` / `--cast`; skipping is **announced** |
| **Composition fields** | `blocking` per segment; lens / camera position / composition / eyeline / focus / stability per cut, stability from the enum |
| **Seedance shot text** | every cut's `shot` is Chinese and non-empty, with no timings, shot numbers, image references, H3 markers or `{}` `<>` `（）` — the program adds those from the real structure |
| Reference integrity | scene index / characters / props all audited against the script scene |
| **Shot recipe** (optional mount) | only checked with `--shots <cards dir>`: a cut's `recipe` id exists in the library, every must-phrase of that card appears in the cut's frame prompt (either the English `must_phrases` or its paired Chinese gloss `must_phrases_zh` — Chinese frame prompts are not failed for lacking English wording), and a multi-cut recipe runs long enough. Without `--shots` the skip is **announced**; so is "no cut references a recipe" |
| **Bible-card check** (optional mount) | only checked with `--char-refs <root dir>`: every character-bearing cut must have its ten-view bible card generated (`default/ten-view.v*.png`); missing cards are flagged cut by cut. After `gen-studio <asset>` (recommended) / `gen <asset> ten-view`, the Seedance export attaches the card as that character's master reference (`kind: tenview`). **The generation engine is irrelevant to storyboard** — character-refs picks it from `config/models.json` → `defaults.image_profile` (default `agnes`; switchable to `ark` / `openai` / `comfyui_local`); this skill only matches filenames. Without the flag the skip is **announced** |

**Roll-call gates (added 2026-11-15; optional mount, off by default)**: these three sit at positions 14–16 in the gate list. Only `--roll-call` really checks them; without the mount they are reported as "unchecked, not counted", so a read-only `checkup` on an old run stays untouched. Priority: `--no-roll-call` > `--roll-call` / `--fix` > env `SHUOHAO_ROLL_CALL_ASSIGN` > **off by default**; `--fix` turns them on so the repair is actually re-verified.

| Gate | Rule |
| --- | --- |
| `no-vague-crowd` | no vague quantifiers pointing at people (一群 / 许多 / 若干 / 众人…; word list in `scripts/vague-quantifiers.mjs` — people only, never "many files" style object counts) |
| `cast-roll-call` | every character-bearing cut writes `cut.rollCall`: who + screen position + orientation + `人数：N 人` |
| `extras-counted` | extras written as `×N`, at least 2 distinct variants per type (mob-sheet floor via `min_mob_variants`, default 2) |

All three have a deterministic repair: `node scripts/novel-storyboard.mjs fix-roll-call sb.json [--cast cast.json]` writes back idempotently (a valid hand-written roll call is never overwritten; a second run changes nothing). The webapp calls it before `validate`; `checkup --fix` also self-heals. Step ⑧ splits the keyframe prompt into a **Characters** section and a **Roll call** section, and stores `rollCall` in `frames/E*/manifest.json` for the L3 precheck. See `SKILL.md` Step 0 and the "Consistency engineering" chapter of `USAGE.md`.

The selftest **defeats every gate on purpose** to prove each one actually blocks.

**Making cuts actually carry a `recipe` (optional producer side)**: `recipe-index` emits a machine-field-only compact index as pure JSON (`kind: recipe` cards only — technique cards also have `must_phrases` and must never enter a cutting prompt). Feed that into the cutting LLM's prompt, **never the card body** (it names specific works, props and example frames). `fix-recipes` is idempotent: whitelist → downgrade short multi-cut runs → append missing Chinese must-phrases to `frame`. It touches only `cut.recipe` and `cut.frame`, never `shot` / `h3Prompt`; unfixable references are cleared rather than faked, with transparent add/downgrade counts. This project's webapp wires both steps between step ⑦ cutting and `validate`, controlled by the `recipe_assign` config toggle (on by default; off reproduces the old behaviour byte-for-byte).

**Shot recipes are an optional vocabulary layer.** A cut may carry an optional `recipe` — a card id from an external optional card library, **per cut, not per segment**, with **multi-cut recipes expressed as a run of consecutive cuts sharing the id** rather than an array. Without an external card library installed everything still runs: this skill is self-contained, down to its own 25-line restricted frontmatter parser instead of a cross-directory import. **This project ships shot-recipes**, and the webapp's validate / render calls mount `--shots` automatically, so the gate is actually checked instead of "unchecked". A must-phrase counts as landed when either the English `must_phrases` or its paired Chinese gloss `must_phrases_zh` appears verbatim in the frame prompt — Chinese frame prompts are not failed for lacking English wording. A card's suggested sizes and cameras are **deliberately not gated** — the report's Recipe column marks deviations with `≠` (hover for the suggestion) and `checkup` prints a note. A recipe is vocabulary, not law; make an optional mount stricter and nobody mounts it, and **a gate that blocks wrongly is worse than no gate**.

## Gate failures accumulate, and `stats` tells you which rule the model breaks most

Every `validate` and `checkup` appends the gate outcome to `.gates.jsonl` in the **current directory**. After a few dozen runs:

```bash
node scripts/novel-storyboard.mjs stats
```

It answers three questions:

| Question | What it tells you |
| --- | --- |
| **Which gate fires most** | That rule is the one the model ignores — **the wording is what needs fixing, not the model** |
| **Which gate never fires** | Either a dead gate, or a rule the model has internalised |
| **What the failure details look like** | Problems that recur without a gate of their own only surface by reading this free text |

This is the one idea worth borrowing from SkillOpt's "the skill document is trainable state": **a document is not a spec written once, it is something you iterate from feedback** — but the iteration needs evidence rather than impressions. The log only accumulates evidence; what to change stays a human call.

Pass `--no-log` to skip it. If the file cannot be written the step is skipped silently and validation is unaffected. `.gates.jsonl` is already in `.gitignore`.

## The report

A single-page, 1600px-wide review document. Reports render with a Chinese UI by default; pass `--lang en` to `render` for a fully English report (zh / en built in). This only switches the UI labels — it is independent of `promptLang`, which controls the H3 prompt language (English by default). In English mode the quality-gate labels are translated too (thresholds kept as computed); failing-gate details and all data stay as authored.

- **KPI band**: segments / cuts with average length / total vs target / generation batches / segments carrying dialogue
- **Cut rhythm strip** (the signature chart): one band per episode, **thick separators = segment boundaries (one generation each)**, slice width = cut duration share, color depth = shot size; click a slice to jump to its segment card
- **Segment cards**: the master frame follows the top-level `aspectRatio` contract (`16:9` by default, `9:16` for a vertical board; legacy `_meta.orientation` and frame-tail tags remain compatibility fallbacks) (an honest prompt placeholder when not generated), a sub-frame strip, then a **50/50 split**: cut rows on the left (start mark · seconds · size · camera · recipe · picture summary **auto-derived from the claimed script beats**), and an H3 prompt panel on the right — one shot per line, with one-click copy
- **Generation batch list**: segments sharing a scene + lighting state form one batch around one environment reference image
- **Audio alignment list**: every dialogue line mapped to **segment#cut** — the worklist for placing TTS audio, fully computed
- **Quality gates** panel + header badge + **Export JSON** (downloads `storyboard.json` verbatim)
- **Thumbnail protocol**: when a `<name>_thumb.webp` sits next to a png, frame/sheet images automatically use the thumbnail as `src` and keep the original in `data-full` (prompt-panel paths always stay original). Thumbnails come from the webapp's `make-thumbs` (400px webp q82); the lightbox reads `data-full` to show the 1080p original — the report no longer chokes on dozens of full-size images. `shuohao-report`'s `rebaseAssets` rewrites `data-full` along with the other asset attributes
- All graphics inline CSS/SVG, zero external resources, opens offline

## The relay — the pipeline closes here

```
novel-outline    → outline.json    (what: structure)
novel-characters → cast.json       (who: character sheets)
novel-art        → art.json        (where: scene & prop sheets)
novel-script     → script.json     (the drama: scenes, beats, lines)
novel-storyboard → storyboard.json (how to shoot: segments, cuts, frames, H3 prompts)
```

`seed <script.json> --eps 1-3 --aspect 16:9` deterministically expands each scene's beat list (numbers, per-beat seconds, speakers) as the cutting worksheet and writes the official top-level `aspectRatio`; accepted values are `16:9` and `9:16`, with `16:9` as the default. `seed --staging staging.json` writes each scene's opening blocking into the skeleton's `seedScenes[].blocking` (the first segment of each scene copies it when cutting); when nobody has been placed on the plan, a fallback sentence is derived from the cast. `render --frames <dir>` looks keyframes up as `<seg.id>/f<N>.png` and also accepts the two-level `gen_frames_v3` layout (`E01-01/f1.png` also matches `E01/s01/f01.png`); images are mounted only when they exist, missing ones show a placeholder. `validate --script` is mandatory; `--outline` / `--cast` enable the name ban, `--art` gets scene names and sheet thumbnails into the report. Each frame ships a prompt plus the reference manifest naming the upstream sheets it must be built from; generation happens downstream. The H3 prompt plus the frame set goes straight to MiniMax H3.

## CLI

```bash
node scripts/novel-storyboard.mjs seed script.json --eps 1 --aspect 16:9
node scripts/novel-storyboard.mjs seed script.json --eps 1 --staging staging.json  # with per-scene opening blocking
node scripts/novel-storyboard.mjs validate sb.json --script script.json --outline outline.json --cast cast.json
node scripts/novel-storyboard.mjs checkup sb.json --script script.json
node scripts/novel-storyboard.mjs validate sb.json --script script.json --shots /path/to/cards   # optional: shot-recipe gate
node scripts/novel-storyboard.mjs recipe-index --shots /path/to/cards   # compact card index (pure JSON, recipe cards only)
node scripts/novel-storyboard.mjs fix-recipes sb.json --shots /path/to/cards   # idempotent recipe repair, writes back
node scripts/novel-storyboard.mjs validate sb.json --script script.json --char-refs /path/to/char-refs-root   # optional: bible-card gate
node scripts/novel-storyboard.mjs validate sb.json --script script.json --roll-call      # really check the roll-call gates
node scripts/novel-storyboard.mjs validate sb.json --script script.json --no-roll-call   # explicit off (manual checkup is off by default)
node scripts/novel-storyboard.mjs fix-roll-call sb.json --cast cast.json   # idempotent roll-call / quantifier / count repair
node scripts/novel-storyboard.mjs checkup sb.json --script script.json --fix   # self-heal, then re-check the three gates
node scripts/novel-storyboard.mjs render sb.json --html --script script.json --outline outline.json --art art.json > storyboard-report.html
node scripts/novel-storyboard.mjs render sb.json --html --lang en --script script.json --outline outline.json --art art.json > storyboard-report.html   # English report UI
node scripts/novel-storyboard.mjs export sb.json --script script.json   # per-segment folders: f1..fN.png + prompt.md
```

## Limits

- No writing or rewriting dialogue, no design sheets, no video generation or editing
- Lip-sync is out of scope for now — that belongs to the generation pipeline
- Seconds are a **generation order, not an estimate**; tune the segment cap and cut-rhythm range in `params` per your model
- Report UI ships in Chinese (default) and English — pick with `--lang`; the prompt language is controlled separately by `promptLang` (English by default)
- Generate the first segment's full frame set (3–5 images) for approval before committing — one episode is ~30–40 frames, and a wrong art direction wastes the batch

## Selftest

```bash
node scripts/selftest.mjs
```

The self-test covers beat expansion, H3 skeleton derivation, Seedance assembly, stats and batching, gate-defeating cases, recipe-card parsing and mounting (including Chinese must-phrase checks), seed, rendering (both report UI languages, frame-slot aspect), H3 and Seedance export — plus the three roll-call gates: defeat cases, the deterministic repair, idempotence, and the default-off mount priority. No model calls, runs in about a second; run `node scripts/selftest.mjs` for the live assertion count.

The bundled example (`examples/渡口-storyboard.json`) is a complete episode-1 storyboard — 10 segments, 34 cuts claiming all 35 script beats at ~3.5s per cut, 119s against a 120s target, 2 generation batches, every segment carrying a fully audited H3 prompt.

**Only tested on macOS + Node 24.**

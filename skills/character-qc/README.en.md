[![中文](https://img.shields.io/badge/%E4%B8%AD%E6%96%87-8b1a1a?style=for-the-badge&labelColor=f2e3e3&color=b07070)](README.md)
[![English](https://img.shields.io/badge/English-8b1a1a?style=for-the-badge)](README.en.md)
[![Follow on X](https://img.shields.io/badge/Follow-%40eternityspring-b07070?style=for-the-badge&labelColor=8b1a1a&logo=x&logoColor=f2e3e3)](https://x.com/eternityspring)

# character-qc

Fixes the problem where a character is recognisable in shot 1 and a stranger by shot 10.

This skill **never regenerates images**. It is **post-generation QC**: it takes frames or storyboard images you
already produced, compares them against the "ten-view identity bible card" from character-refs, scores each
dimension 0–5 with a vision LLM, and emits a pass / warn / fail report.

## Where it sits

```
character-refs (bible card)  ──┐
                               ├─→  novel-storyboard (cuts, card as each shot's master -i ref)
video model frames  ──────────┘            │
                                          ↓
                               character-qc (per-frame scoring against the card)
                                          │
                                   fail → regenerate that cut / that bible card
```

**The upstream generation engine is irrelevant here.** character-refs and storyboard pick their backend from
`config/models.json` → `defaults.image_profile` (default `agnes`; switchable to `ark` / `openai` /
`comfyui_local`). character-qc only matches the filename `default/ten-view.v<N>.png` and does not care which
model painted it.

## Core rules (read before running)

- **One reference only: the ten-view bible card.** It locks the whole identity into a single card
  (headshot / three-body poses / six expression cells / bottom accessory macro strip). QC treats it as ground
  truth and **never compares frames against each other** — frame-to-frame comparison drifts cumulatively.
- **Eight dimensions, each scored 0–5**; scoring notes live in `references/drift-dimensions.md`:
  face shape & bone / features / hair & hairwear / clothing / **signature accessories (heaviest weight)** /
  skin & makeup / age & temperament / body build.
- **Accessories are the top trap, but only for accessories visible in both images**: a confirmed addition,
  removal, relocation or material change scores ≥3. **Never hard-code props, scars or looks from any specific
  work** — per-show accessory hints are extracted dynamically from `asset.json`'s `outfits.default.details`
  and are hints, never a mandatory checklist. If neither image shows a comparable accessory, score 0 and write
  "no comparable anchor" in the note → verdict `undetermined` (not drift).
- **Frame → characters means only characters actually on screen**: the pipeline reads `onScreenCharacters`
  (declared `cut.characters` / explicit `@name` injection) rather than `characters`, which is the list of
  reference images injected at generation time and may include names scraped from scene text.
- **Dual backends**: default `auto` = vision API primary, falling back to OmniStudio local vision on failure.
  Both are OpenAI-compatible vision chat completions, differing only in baseUrl / key / model.
  Missing key or offline is fine — `--dry-run` builds the request without sending.

## Subcommands

```
dims                                                      list the eight dimensions
check <frame> --char <character> --char-refs <cast dir> \
      [--backend auto|api|local] [--dry-run]             single frame, single character
scan  <frames dir> --char-refs <cast dir> \
      [--manifest map.json] [--manifest-only] [--concurrency N] \
      [--backend ...] [--dry-run] [--out result.json] [--resume] batch
pair-scan <pairs.json> --frames <frames dir> \
      [--backend ...] [--concurrency N] [--dry-run] \
      [--out result.json]                                  adjacent-frame L3 check
report <result.json> [--out report.html]                 colour report
```

**Added 2026-11-15** (see `SKILL.md`): `pair-scan` sends two adjacent frames from the same segment in one request and grades only six L3 continuity items (people count / wounds / stains / daylight / light source / prop damage). Pair plans come from `webapp/qc_layers.py` → `qc-l3-pairs.json`, and results are folded into a four-layer score by `python scripts/qc_layers_cli.py score <qc-results.json> --l3 <result.json>` (L1 30 / L2 30 / L3 20 / L4 20 — **60 is a pass line, not a delivery line**). Off by default; the webapp enables it with `qc_l3_pair_scan=true`. `check` / `scan` also read `anchorSlots.face` from a character's `asset.json` and add those three facial features as an **L2 comparison hint**; assets without the field keep byte-identical prompts. The Chinese anchor string never enters the image prompts (the English `en` fields remain the sole source).

- `--char-refs` points at the character-refs cast root: `<root>/<char>/asset.json` +
  `<root>/<char>/default/ten-view.v<N>.png`.
- `--manifest` (optional): `{ "frame filename": ["Char A","Char B"] }` limits comparison to named characters;
  omit it and every frame is checked against every character (filter false positives yourself).
  - **Note**: the pipeline's `seedance-manifest.json` is a segment-level attachment list, not this format;
    the webapp auto-aggregates `frames/E*/manifest.json` into `frames/qc-manifest.json` and feeds that instead.
- `--manifest-only`: when a manifest is given, check only frames listed in it
  (scene images and `*_thumb.webp` thumbnails are skipped automatically — no wasted API calls).
- `--concurrency N`: parallel comparisons (default 1 = serial, legacy behaviour).
- `--resume`: reuse rows already present in `--out` and skip finished pairs. Results are flushed atomically after each pair; `<result>.complete` is written only at the end, so an interrupted run can be resumed without re-billing finished checks.
  A single vision call takes 5–20s; for a 60-frame batch `--concurrency 3` is recommended.
- `--dry-run`: prints the baseUrl / model / image paths / message count that would be sent to the VLM,
  **without network access** — use it to validate the pipeline before you have a key.

## Thresholds and verdicts

| Verdict | Condition |
| --- | --- |
| ✅ pass | every dimension ≤1 |
| ⚠️ warn | max is 2, no dimension at the fail line |
| ❌ fail | any dimension ≥4, **or** accessories ≥3 |
| ⊘ undetermined | no real fail evidence, but ≥1 dimension has "no comparable anchor"; does not block or trigger regeneration |

The report gives each frame × character eight colour-coded cells (green→red) plus per-item evidence.
A `fail` frame goes back to novel-storyboard for regeneration, or back to character-refs for a new bible card
(if an accessory is drawn wrong, re-cut the card — a single bad card is regenerated alone, no cascade).

## Configuration (optional, nothing written to disk)

`{baseDir}/config.local.json`:

```json
{ "backends": {
    "api":   { "baseUrl": "https://your-vision-api/v1", "model": "gpt-4o",        "key": "env:YOUR_KEY" },
    "local": { "baseUrl": "http://localhost:8797/v1",     "model": "glm-4v-flash", "key": "" }
} }
```

Keep keys out of the file — environment variables are safest: `CQ_API_KEY` (or `OPENAI_API_KEY`,
or `AGNES_API_KEY` — the agnes endpoint is OpenAI-compatible and that is the name the pipeline injects);
`CQ_API_BASE` / `CQ_API_MODEL` pick the endpoint and model
(e.g. agnes vision: `CQ_API_BASE=https://apihub.agnes-ai.com/v1`, `CQ_API_MODEL=agnes-2.5-flash`);
`CQ_HTTP_TIMEOUT` (seconds, default 120) / `CQ_HTTP_RETRIES` (default 2) control per-request timeout and retries
(to survive occasional SSL handshake flakes). The local fallback backend reads
`CQ_LOCAL_BASE` / `CQ_LOCAL_MODEL` / `CQ_LOCAL_KEY`.
Dry-run works with no configuration at all.

> Note: this `api` backend is the **QC vision model**, a separate configuration from the generation side's
> `image_profile`. Switching the image engine does not change which model does the scoring.
>
> **The model must actually see images** (verified 2026-11-15): every call sends two `image_url` data URIs
> plus `response_format: json_object`. `omnistudio-vision` is not in the 8797 `/v1/models` list and was
> silently rerouted (`enhanced_route.reason=unknown_model`), so the example now uses the real, stable
> `glm-4v-flash`. Models with a `:free` suffix or those hitting `upstream_fallback` rerouting were
> unreliable (empty `content` on some calls). The config page marks profiles with 👁 (declared vision) /
> ? (legacy, unmarked), and `get_fallback_chain("vision")` excludes `llm.vision=false` text-only profiles.
> `chatVisionOnce` now falls back to `message.reasoning_content` when `content` is empty.

## Layout

```
character-qc/
  SKILL.md                     skill definition and triggers
  README.md / README.en.md     this doc (zh / en)
  scripts/character-qc.mjs     main script (zero deps, node >= 18)
  references/
    drift-dimensions.md        per-dimension scoring detail
```

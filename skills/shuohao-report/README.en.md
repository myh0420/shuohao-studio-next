[![中文](https://img.shields.io/badge/%E4%B8%AD%E6%96%87-8b1a1a?style=for-the-badge&labelColor=f2e3e3&color=b07070)](README.md)
[![English](https://img.shields.io/badge/English-8b1a1a?style=for-the-badge)](README.en.md)
[![Follow on X](https://img.shields.io/badge/Follow-%40eternityspring-b07070?style=for-the-badge&labelColor=8b1a1a&logo=x&logoColor=f2e3e3)](https://x.com/eternityspring)

# shuohao-report

Merges the JSON behind each of the five stages' `*-report.html` (outline / characters / art / script /
storyboard) into **one single-page report**: left-side nav switches panels, and it emits exactly the panels for
the stages you ran. Styles and scripts are scope-isolated; image paths are recomputed automatically
(`src` / `data-img` / `data-src` / `poster` / **`data-full`** are all rebased together — `data-full` holds the
full-size original under the thumbnail protocol; losing it would leave the lightbox with only thumbnails).

It is an **assembler, not a pipeline of its own** — it calls each skill's `render --html`, takes the output and
composes it. The five stage outputs are not modified. **Zero dependencies, zero API keys**; it uses the current
session's quota.

> **staging is not included** — upstream 2.x report merges only 5 panels
> (outline / characters / art / script / storyboard). The staging report stays standalone and is not merged.

## Usage

```bash
# Option 1: auto-discover the five JSONs from a demo directory
# (convention: outline/ characters/ art/ script/ storyboard/ each hold one <title>-*.json)
node {baseDir}/scripts/report.mjs --from <demo dir> --out report.html

# Option 2: specify each one
node {baseDir}/scripts/report.mjs \
  --outline <demo>/outline/<title>-outline.json \
  --cast <demo>/characters/<title>-cast.json \
  --art <demo>/art/<title>-art.json \
  --script <demo>/script/<title>-script.json \
  --storyboard <demo>/storyboard/<title>-storyboard.json \
  --out report.html
```

- **It emits panels for whatever stages exist**: ran only the characters stage and you get one panel — no error.
- Inside the storyboard's `storyboard/` directory, the segment folders (`E01-01/` etc.) must sit **at the same
  level** as the report html. An extra nesting level silently turns every image into a "not generated" placeholder.

## Output

A single-page `report.html`: one panel at a time by default (the five together are nearly 600k characters),
"Tile all" in the bottom-left expands every panel, number keys `1`–`5` switch panels, and deep links such as
`#pane-script` share a single screen. `Cmd/Ctrl+F` searches globally in tiled mode.

## Relationship to the generation engine

This skill **only assembles — it generates nothing and calls no model.** Whether an image shows as "generated"
depends purely on whether a file matching the naming convention exists on disk, not on which engine produced it
(`config/models.json`'s `image_profile` / `video_profile` decide *who* generates those images, not how this
skill finds them).

## Selftest

```bash
node {baseDir}/scripts/report-selftest.mjs   # 92 assertions, no browser
```

## Troubleshooting (WorkBuddy sandbox)

| Symptom | Cause | Fix |
| --- | --- | --- |
| No output, exit code 0, no file written | In the sandbox `process.argv[1]` differs from a direct run, so `isMainModule()` returns false and main is silently skipped | Copy report.mjs, change the trailing `if (isMainModule()) {` to `if (true) {`, run the copy |
| Copy fails to run elsewhere | The script derives `skillsDir` from its own file location | Keep the copy inside this skill dir (next to `scripts/` or under the skills root) |
| Discovery picks the seed draft | `script.json` / `art.json` / `storyboard.json` (seed outputs) inside stage dirs are mistaken for final inputs | Move them to `_workdir/` or rename them |
| Images show as "not yet generated" | Filenames don't match each renderer's convention | novel-art uses `images/<slug(scene or prop Chinese name)>-sheet.png` (slug: Chinese kept, `·`/space → `-`); novel-storyboard frames use `<segment>/f<cut index>.png` (e.g. `E01-01/f1.png`); both resolve relative to the JSON's directory as CWD. Rename manually generated images to match (never invent names outside S01 / f1) |

## Layout

```
shuohao-report/
  SKILL.md                        skill definition and triggers
  README.md / README.en.md        this doc (zh / en)
  scripts/report.mjs              main script (zero deps, node >= 18)
  scripts/report-selftest.mjs     92-assertion selftest
```

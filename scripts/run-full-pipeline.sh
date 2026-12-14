#!/bin/bash
# run-full-pipeline.sh —— 从小说原文到视频成品的全自动串联（Linux/macOS 版）
#
# 重要：novel-outline / novel-characters / novel-art / novel-script / novel-staging
# 的「内容生成」需要 LLM（Claude / Codex 等 Agent 驱动）。本脚本只做确定性编排——
# 把上游产物喂给各 skill 的 seed / render，并跑可选的 圣经卡 / 视频 / 漂移检测。
# 因此大纲（outline.json）必须由调用方提供：--outline <路径> 或 OUTPUT 内已存在。
# （novel-outline 的 --input 已被 skill 移除；脚本不再尝试自动生成大纲正文。）
#
# 用法：
#   ./run-full-pipeline.sh \
#     --novel /path/to/novel.txt \
#     --output /path/to/output \
#     --episodes 5 \
#     --episode-seconds 120 \
#     --genre "仙侠古风" \
#     --look xianxia-cinematic \
#     [--outline /path/to/outline.json]   # 可选：跳过 LLM 生成，直接传入大纲

set -euo pipefail

# ============================================================
# 参数解析
# ============================================================
NOVEL=""
OUTPUT=""
OUTLINE_PATH=""
EPISODES=5
EPISODE_SECONDS=120                 # 单集时长（秒，唯一口径；与 webapp 新建任务页一致）
DURATION=0                          # 遗留兼容：单集时长（分钟），>0 时 ×60 覆盖 EPISODE_SECONDS
GENRE="仙侠古风"
LOOK="xianxia-cinematic"
RESOLUTION="720P"
SEG_DURATION=10
IMAGE_PROFILE="agnes"
PROMPT_LANG="zh"
SKIP_CHARACTER_REFS=false
SKIP_SCENE_PROPS=false
SKIP_VIDEO_GENERATION=false
SKIP_DRIFT_QC=false
VIDEO_GRADE=true          # ⑨ 单段视频生成后是否重编码加电影质感（去 AI 图感）
EPISODE_GRADE=true        # ⑪ 合集视频是否对成片叠加电影质感

while [[ $# -gt 0 ]]; do
    case $1 in
        --novel) NOVEL="$2"; shift 2 ;;
        --output) OUTPUT="$2"; shift 2 ;;
        --outline) OUTLINE_PATH="$2"; shift 2 ;;
        --episodes) EPISODES="$2"; shift 2 ;;
        --episode-seconds) EPISODE_SECONDS="$2"; shift 2 ;;
        --duration) DURATION="$2"; shift 2 ;;
        --genre) GENRE="$2"; shift 2 ;;
        --look) LOOK="$2"; shift 2 ;;
        --prompt-lang) PROMPT_LANG="$2"; shift 2 ;;
        --resolution) RESOLUTION="$2"; shift 2 ;;
        --seg-duration) SEG_DURATION="$2"; shift 2 ;;
        --image-profile) IMAGE_PROFILE="$2"; shift 2 ;;
        --video-grade) VIDEO_GRADE="$2"; shift 2 ;;
        --episode-grade) EPISODE_GRADE="$2"; shift 2 ;;
        --skip-character-refs) SKIP_CHARACTER_REFS=true; shift ;;
        --skip-scene-props) SKIP_SCENE_PROPS=true; shift ;;
        --skip-video-generation) SKIP_VIDEO_GENERATION=true; shift ;;
        --skip-drift-qc) SKIP_DRIFT_QC=true; shift ;;
        *) echo "未知参数: $1"; exit 1 ;;
    esac
done

# 单位统一：全链路只认秒。旧命令 --duration 2（分钟）自动换算成 120 秒，
# 避免「改了 webapp 单位、CLI 仍按分钟」造成两套口径。
if [[ "$DURATION" =~ ^[0-9]+$ ]] && [ "$DURATION" -gt 0 ]; then
    EPISODE_SECONDS=$((DURATION * 60))
fi

if [[ -z "$NOVEL" || -z "$OUTPUT" ]]; then
    echo "用法: $0 --novel <小说路径> --output <输出目录> [--outline <大纲路径>] [选项]"
    exit 1
fi

BASE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SKILLS_DIR="$BASE_DIR/skills"
SCRIPTS_DIR="$BASE_DIR/scripts"
START_TIME=$(date +%s)

# ③ 圣经卡 / ④b 场景道具 / ⑨ 视频 / ⑩ 漂移检测 需要 AGNES_API_KEY。
# 与 web 服务端一致：未配置（或占位符）时跳过这些 LLM/出图步骤。
AGNES_KEY="${AGNES_API_KEY:-}"
HAS_AGNES=false
if [[ -n "$AGNES_KEY" && "$AGNES_KEY" != "test" && "$AGNES_KEY" != "sk-test123" && "$AGNES_KEY" != "fal-test" ]]; then
    HAS_AGNES=true
fi

echo "========================================"
echo "  shuohao-studio-next 全链路流水线"
echo "========================================"
echo "  单集时长: ${EPISODE_SECONDS} 秒"
echo ""

# ============================================================
# 0. 初始化工作目录
# ============================================================
echo "[0] 初始化工作目录..."
mkdir -p "$OUTPUT"/{outline,characters,art,script,staging,storyboard,cast,frames,qc}

# ============================================================
# 1. 提取小说文本
# ============================================================
echo "[1] 提取小说文本..."
if [[ "$NOVEL" == *.docx ]]; then
    python3 -c "
from docx import Document
doc = Document('$NOVEL')
text = '\n'.join(p.text for p in doc.paragraphs if p.text.strip())
with open('$OUTPUT/input.txt', 'w', encoding='utf-8') as f:
    f.write(text)
print(f'  提取 {len(text)} 字符')
"
else
    cp "$NOVEL" "$OUTPUT/input.txt"
fi
NOVEL_TEXT="$OUTPUT/input.txt"

# ============================================================
# 2. ① novel-outline —— 大纲正文需 LLM，脚本只做确定性预处理
# ============================================================
echo "[2] ① novel-outline 大纲处理..."
OUTLINE_JSON="$OUTPUT/outline/outline.json"
if [[ -n "$OUTLINE_PATH" && -f "$OUTLINE_PATH" ]]; then
    cp "$OUTLINE_PATH" "$OUTLINE_JSON"
    echo "    使用已提供的大纲: $OUTLINE_PATH"
elif [[ -f "$OUTLINE_JSON" ]]; then
    echo "    沿用 OUTPUT 中已有的 outline.json"
else
    echo "    未提供 outline.json —— 先对小说做章节切分（确定性），大纲正文需 LLM 生成"
    node "$SKILLS_DIR/novel-outline/scripts/novel-outline.mjs" \
        chunk "$NOVEL_TEXT" "$OUTPUT/volumes" || true
    echo ""
    echo "    ✗ 缺少大纲正文：novel-outline 的『内容生成』需要 LLM（Claude/Codex 等 Agent）。"
    echo "      请先用 novel-outline 技能生成 outline.json，或加 --outline <大纲路径> 传入，"
    echo "      再重新运行本脚本。"
    exit 1
fi
[[ -f "$OUTLINE_JSON" ]] || { echo "    ✗ outline.json 不存在"; exit 1; }
echo "    ✓ outline.json 就绪 ($(wc -c < "$OUTLINE_JSON") bytes)"

# ============================================================
# 3. ② novel-characters —— seed 直接打印 cast.json 到 stdout
# ============================================================
echo "[3] ② novel-characters 角色设定..."
CAST_JSON="$OUTPUT/characters/cast.json"
node "$SKILLS_DIR/novel-characters/scripts/novel-characters.mjs" seed "$OUTLINE_JSON" > "$CAST_JSON"
[[ -f "$CAST_JSON" ]] || { echo "    ✗ cast 生成失败"; exit 1; }
echo "    ✓ cast.json 已生成 ($(wc -c < "$CAST_JSON") bytes)"

# ============================================================
# 4. ③ character-refs 十视图圣经卡生成（可选，需 agnes key）
# ============================================================
if [[ "$SKIP_CHARACTER_REFS" == false && "$HAS_AGNES" == true ]]; then
    echo "[4] ③ character-refs 圣经卡生成（需 AGNES_API_KEY）..."
    CAST_OUT_DIR="$OUTPUT/cast"

    # ⑥ 是 LLM/出图步骤：允许失败但不中断整条流水线（与 web 服务端一致）
    set +e
    # 从 cast.json 读取角色清单（用 fs.readFileSync，避免相对路径被当成模块查找）；
    # 用 真实角色名 命名，使 new 与 gen 的目录一致（不用 intake-template 的占位名）。
    CHARACTERS=$(node -e "const fs=require('fs');const c=JSON.parse(fs.readFileSync('$CAST_JSON','utf8'));console.log((c.characters||[]).map(x=>x.name||x.id).join(' '))" 2>/dev/null)
    if [[ -z "$CHARACTERS" ]]; then echo "    ⚠ 无法从 cast.json 解析角色清单，跳过圣经卡"; set -e; fi

    for CHAR in $CHARACTERS; do
        echo "    生成 $CHAR 的圣经卡..."
        # 按角色构造 intake（name=真实名，避免 new/gen 目录错位）
        node -e "const fs=require('fs');const c=JSON.parse(fs.readFileSync('$CAST_JSON','utf8'));const ch=(c.characters||[]).find(x=>(x.name||x.id)==='$CHAR')||{};const intake={name:'$CHAR',identity:((ch.persona&&ch.persona.identity)||ch.identity||''),layers:ch.layers||{},outfits:ch.outfits||{}};fs.writeFileSync('$CAST_OUT_DIR/${CHAR}-intake.json',JSON.stringify(intake,null,2));" 2>/dev/null
        node "$SKILLS_DIR/character-refs/scripts/character-refs.mjs" new "$CAST_OUT_DIR/${CHAR}-intake.json" --out "$CAST_OUT_DIR" --look "$LOOK"
        # 十视图走「成功逻辑版」gen-studio（分格生成+代码拼贴+锚图驱动；右区六格统一正面只换表情）
        node "$SKILLS_DIR/character-refs/scripts/character-refs.mjs" gen-studio "$CAST_OUT_DIR/$CHAR/asset.json"
        if [[ $? -ne 0 ]]; then echo "    ⚠ $CHAR 圣经卡生成失败（agnes 调用异常），继续后续步骤"; fi
    done
    set -e
    echo "    圣经卡生成完成（或部分跳过）"
else
    echo "[4] ③ 跳过（--skip-character-refs 或 未配置 AGNES_API_KEY）"
fi

# ============================================================

# ============================================================
# 5. ④ novel-art —— seed 直接打印 art.json 到 stdout
# ============================================================
echo "[5] ④ novel-art 美术设定..."
ART_JSON="$OUTPUT/art/art.json"
node "$SKILLS_DIR/novel-art/scripts/novel-art.mjs" seed "$OUTLINE_JSON" > "$ART_JSON"
[[ -f "$ART_JSON" ]] || { echo "    ✗ art 生成失败"; exit 1; }
echo "    ✓ art.json 已生成 ($(wc -c < "$ART_JSON") bytes)"

# ④b 场景/道具出图（需图像 profile 的 key；.sh 侧与 webapp 同一脚本）
if [[ "$SKIP_SCENE_PROPS" == false && -n "${AGNES_API_KEY:-}" ]]; then
    echo "  ④b 场景/道具出图..."
    set +e
    python3 "$SCRIPTS_DIR/provider_gen.py" image --profile "$IMAGE_PROFILE" \
        --art "$ART_JSON" --outdir "$OUTPUT/scene-props"
    _SB_RC=$?
    set -e
    [[ $_SB_RC -ne 0 ]] && echo "    ⚠ 场景出图失败（exit $_SB_RC），继续"

    # ④c 场景图归位：provider_gen 写 scene-props/S0x.png，下游（关键帧/报告）找 frames/scenes/<场景名>.png
    python3 - "$ART_JSON" "$OUTPUT" <<'PYEOF_SCENE'
import json, shutil, sys
from pathlib import Path
art, out = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")), Path(sys.argv[2])
dst = out / "frames" / "scenes"; dst.mkdir(parents=True, exist_ok=True)
n = 0
for sc in art.get("scenes") or []:
    sid, nm = str(sc.get("id") or ""), str(sc.get("name") or sc.get("id") or "")
    if not sid or not nm:
        continue
    for cand in (out / "scene-props" / (sid + ".png"), out / "scene-props" / (nm + ".png")):
        if cand.exists():
            shutil.copyfile(cand, dst / (nm + ".png")); n += 1; break
print("    同步 %d 张场景图到 frames/scenes/" % n)
PYEOF_SCENE
else
    echo "  ④b 跳过（--skip-scene-props 或未配置图像 key）"
fi

# ============================================================
# 6. ⑤ novel-script —— seed 直接打印 script.json（注意：seed 不接受 --art）
# ============================================================
echo "[6] ⑤ novel-script 剧本..."
SCRIPT_JSON="$OUTPUT/script/script.json"
node "$SKILLS_DIR/novel-script/scripts/novel-script.mjs" seed "$OUTLINE_JSON" --eps "1-$EPISODES" > "$SCRIPT_JSON"
[[ -f "$SCRIPT_JSON" ]] || { echo "    ✗ script 生成失败"; exit 1; }
echo "    ✓ script.json 已生成 ($(wc -c < "$SCRIPT_JSON") bytes)"

# ============================================================
# 7. ⑥ novel-staging —— seed 直接打印 staging.json
# ============================================================
echo "[7] ⑥ novel-staging 开场站位..."
node "$SKILLS_DIR/novel-staging/scripts/novel-staging.mjs" \
    seed "$SCRIPT_JSON" --art "$ART_JSON" --outline "$OUTLINE_JSON" \
    > "$OUTPUT/staging/staging.json"
[[ -f "$OUTPUT/staging/staging.json" ]] || { echo "    ✗ staging 生成失败"; exit 1; }
echo "    ✓ staging.json 已生成"

# 8. ⑦ novel-storyboard —— seed 直接打印 board.json
#    （--char-refs 仅在已生成圣经卡时挂载，与 web 服务一致）
# ============================================================
echo "[8] ⑦ novel-storyboard 分镜编排..."
BOARD_JSON="$OUTPUT/storyboard/board.json"
SB_SEED_ARGS=(node "$SKILLS_DIR/novel-storyboard/scripts/novel-storyboard.mjs" seed "$SCRIPT_JSON"
    --staging "$OUTPUT/staging/staging.json"
    --aspect 16:9 --eps "1-$EPISODES"
    --outline "$OUTLINE_JSON" --art "$ART_JSON" --cast "$CAST_JSON")
if [[ -d "$OUTPUT/cast" ]]; then
    SB_SEED_ARGS+=(--char-refs "$OUTPUT/cast")
fi
"${SB_SEED_ARGS[@]}" > "$BOARD_JSON"
[[ -f "$BOARD_JSON" ]] || { echo "    ✗ storyboard 生成失败"; exit 1; }
echo "    ✓ board.json 已生成"

# ============================================================
# 9. ⑧ report —— 与 web 服务端一致，用 novel-storyboard render --html
# ============================================================
echo "[9] ⑧ novel-storyboard render 合成报告..."
RENDER_ARGS=(node "$SKILLS_DIR/novel-storyboard/scripts/novel-storyboard.mjs" render "$BOARD_JSON"
    --script "$SCRIPT_JSON" --html --outline "$OUTLINE_JSON" --art "$ART_JSON")
if [[ -d "$OUTPUT/cast" ]]; then
    RENDER_ARGS+=(--char-refs "$OUTPUT/cast")
fi
"${RENDER_ARGS[@]}" > "$OUTPUT/report.html"
echo "    ✓ report.html 已生成 ($(wc -c < "$OUTPUT/report.html") bytes)"

# ============================================================
# 10. ⑩ 漂移检测 + 闭环（前移到 ⑨ 之前）
#    QC 只依赖 ⑧ 关键帧 + ③ 十视图圣经卡，与 ⑨/⑪ 无关；
#    先体检再出视频，未通过帧按定妆图重出并只复检这些帧。
# ============================================================
QC_BLOCK=0
if [[ "$SKIP_DRIFT_QC" == false && "$HAS_AGNES" == true ]]; then
    echo "[10] ⑩ 漂移检测（先体检再出视频）..."
    set +e
    python3 "$SCRIPTS_DIR/qc_loop_cli.py" \
        --frames "$OUTPUT/frames" --cast "$OUTPUT/cast" \
        --board "$OUTPUT/storyboard/board.json" \
        --scene-props "$OUTPUT/scene-props" \
        --out "$OUTPUT/qc-results.json" --report "$OUTPUT/qc-report.html" \
        --concurrency 3 --regen-rounds 1 --fail-action report --block-max-fails 0
    QC_EXIT=$?
    set -e
    if [[ $QC_EXIT -eq 2 ]]; then
        QC_BLOCK=1
        echo "    ✖ ⑩ 判定未通过（block），将跳过 ⑨视频 / ⑪合集"
    fi
else
    echo "[10] ⑩ 跳过（--skip-drift-qc 或 未配置 AGNES_API_KEY）"
fi

# ============================================================
# 11. ⑨ 视频生成（真实出片，需 AGNES_API_KEY）
# ============================================================
if [[ "$SKIP_VIDEO_GENERATION" == false && "$HAS_AGNES" == true && "$QC_BLOCK" != 1 ]]; then
    echo "[11] ⑨ 视频生成（Agnes AI，resolution=$RESOLUTION）..."
    FRAMES_DIR="$OUTPUT/frames"
    mkdir -p "$FRAMES_DIR"

    # Step A: 导出 Seedance 投产包（提示词清单）
    # ⑨ 含网络调用：允许失败但不中断流水线
    set +e
    EXPORT_ARGS=(node "$SKILLS_DIR/novel-storyboard/scripts/novel-storyboard.mjs" export "$BOARD_JSON"
        --script "$SCRIPT_JSON" --protocol seedance --out "$FRAMES_DIR")
    if [[ -d "$OUTPUT/cast" ]]; then
        EXPORT_ARGS+=(--char-refs "$OUTPUT/cast")
    fi
    "${EXPORT_ARGS[@]}"
    if [[ $? -ne 0 ]]; then echo "    ⚠ 投产包导出失败（agnes 调用异常），跳过视频步骤"; fi
    set -e

    # Step B: 逐段转换提示词并调用 generate-video.py 真实生成
    # 与 run-full-pipeline.ps1 / webapp 同一套逻辑：
    #   board.json 内联 agnesPrompt 优先 → convert-to-agnes.py 兜底 → generate-video.py
    # 已存在的 E{ep}-{n}.mp4 跳过（断点续传）。
    VIDEO_GRADE_FLAG=$([[ "$VIDEO_GRADE" == true ]] && echo true || echo false)
    python3 - "$FRAMES_DIR" "$BOARD_JSON" "$RESOLUTION" "$VIDEO_GRADE_FLAG" "$SCRIPTS_DIR" <<'PYEOF'
import json, os, subprocess, sys
from pathlib import Path

frames_dir, board_json, resolution, video_grade, scripts_dir = (
    Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3],
    sys.argv[4] == "true", Path(sys.argv[5]))

manifest_file = frames_dir / "seedance-manifest.json"
if not manifest_file.exists():
    print("    ⚠ 无 seedance-manifest.json，跳过视频生成")
    sys.exit(0)

# board.json 内联 agnesPrompt 优先（⑦分镜已生成，免再转换）
board_agnes = {}
try:
    b = json.loads(board_json.read_text(encoding="utf-8"))
    for ep in b.get("episodes", []):
        for sg in ep.get("segments", []):
            if sg.get("agnesPrompt"):
                board_agnes[sg.get("id")] = sg["agnesPrompt"]
except Exception:
    pass

manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
ok = fail = skip = 0
for seg in manifest:
    seg_id = seg.get("segment", "")
    if not seg_id:
        continue
    out_video = frames_dir / f"{seg_id}.mp4"
    if out_video.exists() and out_video.stat().st_size > 0:
        skip += 1
        print(f"    ↷ 跳过 {seg_id}（已有 mp4）")
        continue
    seg_dir = frames_dir / seg_id
    seedance_md = seg_dir / "seedance.md"
    prompt_json = seg_dir / "agnes-prompt.json"
    if board_agnes.get(seg_id):
        # 这条 CLI 老路径不挂参考图（下面 generate-video.py 也没传 --ref-image），
        # 所以 refs 空对象就是实情；8765 流水线会在选定首帧后回填 refs.image。
        prompt_json.write_text(json.dumps(
            {"prompt": board_agnes[seg_id], "refs": {}}, ensure_ascii=False, indent=2),
            encoding="utf-8")
    elif seedance_md.exists() and not prompt_json.exists():
        subprocess.run([sys.executable, str(scripts_dir / "convert-to-agnes.py"),
                        "--seedance", str(seedance_md), "--out", str(prompt_json)],
                       capture_output=True, text=True, encoding="utf-8", timeout=60)
    if not prompt_json.exists():
        fail += 1
        print(f"    ⚠ 跳过 {seg_id}（无 agnes-prompt.json）")
        continue
    prompt_text = json.loads(prompt_json.read_text(encoding="utf-8")).get("prompt", "")
    dur = min(max(int(seg.get("seconds", 10)), 4), 12)
    print(f"    → 生成 {seg_id}（{dur}s）...")
    gen_args = [sys.executable, str(scripts_dir / "generate-video.py"),
                "--prompt-text", prompt_text, "--out", str(out_video),
                "--duration", str(dur), "--resolution", resolution, "--aspect", "16:9"]
    if video_grade:
        gen_args.append("--grade")
    r = subprocess.run(gen_args)
    if r.returncode == 0 and out_video.exists():
        ok += 1
        print(f"    ✓ {seg_id}")
    else:
        fail += 1
        print(f"    ✗ {seg_id} 生成失败")
print(f"    ⑨ 汇总：成功 {ok} / 失败 {fail} / 跳过 {skip}")
PYEOF

    if [[ -d "$FRAMES_DIR" ]]; then
        # ⑪ 合集视频：按 board 把各段 mp4 拼成每集一条（可选电影质感）
        echo "[10b] ⑪ 合集视频（episode_grade=$EPISODE_GRADE）..."
        python3 "$SCRIPTS_DIR/grade_concat.py" concat \
            --board "$BOARD_JSON" --frames "$FRAMES_DIR" \
            --episode-grade "$EPISODE_GRADE" || echo "    ⚠ 合集视频跳过（无片段 mp4 或 ffmpeg 缺失）"
    fi
else
    echo "[11] ⑨ 跳过（--skip-video-generation 或 未配置 AGNES_API_KEY）"
fi

# ⑩ 漂移检测已在上面的第 9 步执行（先于 ⑨ 视频，不再等成片做完才出报告）。

# ============================================================
# 完成
# ============================================================
END_TIME=$(date +%s)
RUN_DURATION=$((END_TIME - START_TIME))

echo ""
echo "========================================"
echo "  流水线完成！"
echo "  耗时: $((RUN_DURATION / 60)) 分 $((RUN_DURATION % 60)) 秒"
echo "========================================"
echo ""
echo "产出文件："
find "$OUTPUT" -type f \( -name "*.json" -o -name "*.html" -o -name "*.png" \) | sort | while read f; do
    echo "  $f"
done
echo ""
echo "打开报告: $OUTPUT/report.html"

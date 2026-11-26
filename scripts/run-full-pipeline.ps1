# run-full-pipeline.ps1 —— 从小说原文到视频成品的全自动串联
#
# 功能：
#   1. 文本链路 ①→⑧（outline → characters → art → script → staging → character-refs → storyboard → report）
#   2. 视频生成 ⑨（seedance/miniMax H3 一键生成，可选单段电影质感重编码）
#   3. 合集视频 ⑪（每集 segment 按 board 顺序拼接成一条完整 mp4，可选电影质感）
#   4. 漂移检测 ⑩（character-qc scan）
#   5. 最终合成报告（含 QC 面板）
#
# 用法：
#   ./run-full-pipeline.ps1 -Novel "<你的小说目录>\尘镜归墟\novel.txt" -Episodes 5 -EpisodeSeconds 120 -Genre "仙侠古风" -Look xianxia-cinematic -Output "<你的小说目录>\尘镜归墟\短剧制作"
#
# 电影质感（去 AI 图感）开关：
#   -VideoGrade   <bool, 默认 $true>   ⑨ 单段视频生成后是否重编码加电影质感
#   -EpisodeGrade <bool, 默认 $true>   ⑪ 合集视频是否对成片叠加电影质感
#   例：去掉单段质感、只保留合集质感 →  -VideoGrade:$false -EpisodeGrade:$true

param(
    [Parameter(Mandatory=$true)][string]$Novel,           # 小说原文路径
    [Parameter(Mandatory=$true)][string]$Output,          # 输出目录
    [int]$Episodes = 5,                                   # 总集数
    [int]$EpisodeSeconds = 120,                           # 单集时长（秒，唯一口径；与 webapp 新建任务页一致）
    [int]$Duration = 0,                                   # 遗留兼容：单集时长（分钟），>0 时 ×60 覆盖 EpisodeSeconds
    [string]$Genre = "仙侠古风",                          # 题材
    [string]$Look = "xianxia-cinematic",                  # 画风
    [string]$PromptLang = "zh",                          # 提示词语言
    [string]$Resolution = "720P",                         # 视频分辨率
    [string]$ImageProfile = "agnes",                      # ④b 场景出图用的模型 profile（agnes/ark/openai…）
    [int]$SegDuration = 10,                               # 每段时长（秒）
    [switch]$SkipCharacterRefs,                          # 跳过圣经卡生成（只出文本）
    [switch]$SkipSceneProps,                            # 跳过场景/道具出图（只出提示词）
    [switch]$SkipVideoGeneration,                        # 跳过视频生成
    [switch]$SkipDriftQC,                                # 跳过漂移检测
    [bool]$VideoGrade = $true,                           # ⑨ 单段视频生成后是否重编码加电影质感（去 AI 图感）
    [bool]$EpisodeGrade = $true                          # ⑪ 合集视频是否对成片叠加电影质感
)

$ErrorActionPreference = "Stop"
$StartTime = Get-Date

# 单位统一：全链路只认秒。旧命令 -Duration 2（分钟）自动换算成 -EpisodeSeconds 120，
# 避免「改了 webapp 单位、CLI 仍按分钟」造成两套口径。
if ($Duration -gt 0) { $EpisodeSeconds = $Duration * 60 }
Write-Host "  单集时长: $EpisodeSeconds 秒 (= $([math]::Round($EpisodeSeconds / 60, 2)) 分钟)" -ForegroundColor Gray

Write-Host "========================================" -ForegroundColor Cyan
Write-Host "  shuohao-studio-next 全链路流水线" -ForegroundColor Cyan
Write-Host "========================================" -ForegroundColor Cyan
Write-Host ""

# ============================================================
# 0. 初始化工作目录
# ============================================================
$BaseDir = Join-Path $PSScriptRoot ".."
$SkillsDir = Join-Path $BaseDir "skills"
$ScriptsDir = Join-Path $BaseDir "scripts"

Write-Host "[0] 初始化工作目录..." -ForegroundColor Yellow
New-Item -ItemType Directory -Force -Path $Output | Out-Null
@("outline", "characters", "art", "script", "staging", "storyboard", "cast", "frames", "qc") | ForEach-Object {
    New-Item -ItemType Directory -Force -Path (Join-Path $Output $_) | Out-Null
}
Write-Host "    输出目录: $Output" -ForegroundColor Green

# ============================================================
# 1. 提取小说文本
# ============================================================
Write-Host "[1] 提取小说文本..." -ForegroundColor Yellow
if ($Novel -match "\.docx$") {
    python -c "
from docx import Document
doc = Document('$Novel')
text = '\n'.join(p.text for p in doc.paragraphs if p.text.strip())
with open('$Output/input.txt', 'w', encoding='utf-8') as f:
    f.write(text)
print(f'  提取 {text.Length} 字符')
"
} else {
    Copy-Item $Novel (Join-Path $Output "input.txt")
}
$NovelText = Join-Path $Output "input.txt"

# ============================================================
# 2. ① novel-outline
# ============================================================
Write-Host "[2] ① novel-outline 改编大纲..." -ForegroundColor Yellow
$OutlineDir = Join-Path $Output "outline"
$OutlineJSON = Join-Path $OutlineDir "outline.json"
& node (Join-Path $SkillsDir "novel-outline/scripts/novel-outline.mjs") `
    --input $NovelText `
    --target "${Episodes}集×${EpisodeSeconds}秒" `
    --genre $Genre `
    --out $OutlineJSON `
    --thresholds '{"lead":5,"support":10,"interval":3}' `
    --accept-defaults

if (-not (Test-Path $OutlineJSON)) {
    Write-Host "    ✗ outline 生成失败，停止流水线" -ForegroundColor Red
    exit 1
}
Write-Host "    ✓ outline.json 已生成" -ForegroundColor Green

# ============================================================
# 3. ② novel-characters
# ============================================================
Write-Host "[3] ② novel-characters 角色设定..." -ForegroundColor Yellow
$CastDir = Join-Path $Output "characters"
$CastJSON = Join-Path $CastDir "cast.json"
& node (Join-Path $SkillsDir "novel-characters/scripts/novel-characters.mjs") `
    seed $OutlineJSON | Out-File (Join-Path $CastDir "seed.json") -Encoding utf8
& node (Join-Path $SkillsDir "novel-characters/scripts/novel-characters.mjs") `
    write (Join-Path $CastDir "seed.json") --out $CastJSON --look $Look

if (-not (Test-Path $CastJSON)) {
    Write-Host "    ✗ cast 生成失败" -ForegroundColor Red
    exit 1
}
Write-Host "    ✓ cast.json 已生成" -ForegroundColor Green

# ============================================================
# 4. ③ character-refs 十视图圣经卡生成
# ============================================================
if (-not $SkipCharacterRefs) {
    Write-Host "[4] ③ character-refs 圣经卡生成..." -ForegroundColor Yellow

    # 从 cast.json 读取角色清单
    $Characters = node -e "const c=require('$CastJSON'); console.log(c.characters.map(x=>x.id).join(' '))" 2>$null

    $CastOutDir = Join-Path $Output "cast"
    foreach ($Char in $Characters.Split(' ')) {
        Write-Host "    生成 $Char 的圣经卡..." -ForegroundColor Gray
        # 先建 intake（从 cast.json 转）
        $IntakeFile = Join-Path $CastOutDir "${Char}-intake.json"
        node (Join-Path $SkillsDir "character-refs/scripts/character-refs.mjs") intake-template > $IntakeFile

        # 建资产目录
        node (Join-Path $SkillsDir "character-refs/scripts/character-refs.mjs") new $IntakeFile `
            --out $CastOutDir --look $Look

        # 出十视图圣经卡（成功逻辑版：gen-studio = 分格生成+代码拼贴+锚图驱动，右区六格统一正面只换表情）
        $AssetJSON = Join-Path $CastOutDir "$Char/asset.json"
        node (Join-Path $SkillsDir "character-refs/scripts/character-refs.mjs") gen-studio $AssetJSON
    }
    Write-Host "    ✓ 圣经卡生成完成" -ForegroundColor Green
} else {
    Write-Host "[4] ③ 跳过（--SkipCharacterRefs）" -ForegroundColor Gray
}

# ============================================================

# ============================================================
# 5. ④ novel-art
# ============================================================
Write-Host "[5] ④ novel-art 美术设定..." -ForegroundColor Yellow
$ArtDir = Join-Path $Output "art"
$ArtJSON = Join-Path $ArtDir "art.json"
& node (Join-Path $SkillsDir "novel-art/scripts/novel-art.mjs") `
    seed $OutlineJSON | Out-File (Join-Path $ArtDir "art-seed.json") -Encoding utf8
& node (Join-Path $SkillsDir "novel-art/scripts/novel-art.mjs") `
    write (Join-Path $ArtDir "art-seed.json") --out $ArtJSON --cast $CastJSON

if (-not (Test-Path $ArtJSON)) {
    Write-Host "    ✗ art 生成失败" -ForegroundColor Red
    exit 1
}
Write-Host "    ✓ art.json 已生成" -ForegroundColor Green

# ============================================================
# 4b. ④b 场景/道具出图（可选，需要 AGNES_API_KEY）
# ============================================================
if (-not $SkipSceneProps) {
    Write-Host "[4b] ④b 场景/道具出图（profile=$ImageProfile）..." -ForegroundColor Yellow
    $ScenePropsDir = Join-Path $Output "scene-props"
    New-Item -ItemType Directory -Force -Path $ScenePropsDir | Out-Null

    if ($env:AGNES_API_KEY) {
        # 与 webapp / .sh 统一走 provider_gen.py（多模型引擎）。
        # 旧版用 agnes_sceneprops.py 只认 agnes，选了 ark/openai 的 profile 在这条链上等于没生效。
        & python (Join-Path $ScriptsDir "provider_gen.py") image --profile $ImageProfile `
            --art $ArtJSON --outdir $ScenePropsDir 2>&1 | ForEach-Object {
                if ($_ -match "→|✓|✗|===") { Write-Host "    $_" -ForegroundColor Cyan }
                else { Write-Host "    $_" -ForegroundColor Gray }
            }

        # ④c 场景图归位：provider_gen 写 scene-props/S0x.png，下游（关键帧/报告）找 frames/scenes/<场景名>.png
        $ScenesDir = Join-Path $Output "frames/scenes"
        New-Item -ItemType Directory -Force -Path $ScenesDir | Out-Null
        $ArtData = Get-Content $ArtJSON -Raw -Encoding UTF8 | ConvertFrom-Json
        $copied = 0
        foreach ($sc in $ArtData.scenes) {
            if (-not $sc.id) { continue }
            $nm = if ($sc.name) { $sc.name } else { $sc.id }
            $src = Join-Path $ScenePropsDir "$($sc.id).png"
            if (-not (Test-Path $src)) { $src = Join-Path $ScenePropsDir "$nm.png" }
            if (Test-Path $src) {
                Copy-Item $src (Join-Path $ScenesDir "$nm.png") -Force
                $copied++
            }
        }
        Write-Host "    ✓ 场景/道具出图完成（$copied 张已同步到 frames/scenes/）" -ForegroundColor Green
    } else {
        Write-Host "    ⚠ AGNES_API_KEY 未设置，跳过场景/道具出图（只保留 art.json 中的提示词）" -ForegroundColor Yellow
    }
} else {
    Write-Host "[4b] ④b 跳过（--SkipSceneProps）" -ForegroundColor Gray
}

# ============================================================
# 6. ⑤ novel-script
# ============================================================
Write-Host "[6] ⑤ novel-script 剧本..." -ForegroundColor Yellow
$ScriptDir = Join-Path $Output "script"
$ScriptJSON = Join-Path $ScriptDir "script.json"
& node (Join-Path $SkillsDir "novel-script/scripts/novel-script.mjs") `
    seed $OutlineJSON --eps "1-$Episodes" --art $ArtJSON `
    > (Join-Path $ScriptDir "script-seed.json")
& node (Join-Path $SkillsDir "novel-script/scripts/novel-script.mjs") `
    write (Join-Path $ScriptDir "script-seed.json") --out $ScriptJSON

if (-not (Test-Path $ScriptJSON)) {
    Write-Host "    ✗ script 生成失败" -ForegroundColor Red
    exit 1
}
Write-Host "    ✓ script.json 已生成" -ForegroundColor Green

# ============================================================
# 7. ⑥ novel-staging
# ============================================================
Write-Host "[7] ⑥ novel-staging 开场站位..." -ForegroundColor Yellow
$StagingDir = Join-Path $Output "staging"
& node (Join-Path $SkillsDir "novel-staging/scripts/novel-staging.mjs") `
    seed $ScriptJSON --art $ArtJSON `
    > (Join-Path $StagingDir "staging.json")

if (-not (Test-Path (Join-Path $StagingDir "staging.json"))) {
    Write-Host "    ✗ staging 生成失败" -ForegroundColor Red
    exit 1
}
Write-Host "    ✓ staging.json 已生成" -ForegroundColor Green

# 8. ⑦ novel-storyboard
# ============================================================
Write-Host "[8] ⑦ novel-storyboard 分镜编排..." -ForegroundColor Yellow
$StoryboardDir = Join-Path $Output "storyboard"
$BoardJSON = Join-Path $StoryboardDir "board.json"

# staging 开场走位现已在 novel-storyboard seed --staging 阶段注入 board（seedScenes.blocking），
# 无需在此处再做桩式注入。
& node (Join-Path $SkillsDir "novel-storyboard/scripts/novel-storyboard.mjs") `
    seed $ScriptJSON --staging (Join-Path $StagingDir "staging.json") `
    --aspect 16:9 --eps "1-$Episodes" --seg-duration $SegDuration `
    --char-refs $CastOutDir `
    --outline $OutlineJSON --art $ArtJSON --cast $CastJSON `
    > $BoardJSON

if (-not (Test-Path $BoardJSON)) {
    Write-Host "    ✗ storyboard 生成失败" -ForegroundColor Red
    exit 1
}
Write-Host "    ✓ board.json 已生成" -ForegroundColor Green

# ============================================================
# 9. ⑧ shuohao-report
# ============================================================
Write-Host "[9] ⑧ shuohao-report 合成报告..." -ForegroundColor Yellow
& node (Join-Path $SkillsDir "shuohao-report/scripts/report.mjs") `
    --from $Output `
    --storyboard $BoardJSON `
    --lang $PromptLang `
    --out (Join-Path $Output "report.html")

Write-Host "    ✓ report.html 已生成" -ForegroundColor Green

# ============================================================
# 10. ⑩ 漂移检测 + 闭环（前移到 ⑨ 之前）
#    QC 只依赖 ⑧ 关键帧 + ③ 十视图圣经卡，与 ⑨/⑪ 无关；
#    先体检再出视频，未通过帧按定妆图重出并只复检这些帧。
# ============================================================
$QCBlock = 0
if (-not $SkipDriftQC) {
    Write-Host "[10] ⑩ 漂移检测（先体检再出视频）..." -ForegroundColor Yellow
    $QCFrames = Join-Path $Output "frames"
    $QCCast = Join-Path $Output "cast"
    $QCProps = Join-Path $Output "scene-props"
    & python (Join-Path $ScriptsDir "qc_loop_cli.py") `
        --frames $QCFrames --cast $QCCast --board $BoardJSON --scene-props $QCProps `
        --out (Join-Path $Output "qc-results.json") `
        --report (Join-Path $Output "qc-report.html") `
        --concurrency 3 --regen-rounds 1 --fail-action report --block-max-fails 0
    if ($LASTEXITCODE -eq 2) {
        $QCBlock = 1
        Write-Host "    ✖ ⑩ 判定未通过（block），将跳过 ⑨视频 / ⑪合集" -ForegroundColor Red
    }
} else {
    Write-Host "[10] ⑩ 跳过（--SkipDriftQC）" -ForegroundColor Gray
}

# ============================================================
# 11. ⑨ 视频生成（Agnes AI）
# ============================================================
if ((-not $SkipVideoGeneration) -and ($QCBlock -ne 1)) {
    Write-Host "[11] ⑨ 视频生成（Agnes AI）..." -ForegroundColor Yellow

    # Step A: 导出 Seedance 投产包
    $FramesDir = Join-Path $Output "frames"
    New-Item -ItemType Directory -Force -Path $FramesDir | Out-Null

    & node (Join-Path $SkillsDir "novel-storyboard/scripts/novel-storyboard.mjs") `
        export $BoardJSON --script $ScriptJSON --protocol seedance `
        --char-refs $CastOutDir --out $FramesDir

    # Step B: 对每段 seedance.md 调用 convert + generate-video
    $EpisodesJson = Join-Path $Output "episodes.json"
    $SeedanceManifest = Join-Path $FramesDir "seedance-manifest.json"

    if (Test-Path $SeedanceManifest) {
        $Manifest = Get-Content $SeedanceManifest -Raw | ConvertFrom-Json
        $GenCount = 0
        $FailCount = 0

        foreach ($seg in $Manifest) {
            $SegId = $seg.segment
            $SegDir = Join-Path $FramesDir $SegId
            $SeedanceMd = Join-Path $SegDir "seedance.md"

            if (-not (Test-Path $SeedanceMd)) {
                Write-Host "    ⚠ 跳过 $SegId（无 seedance.md）" -ForegroundColor Gray
                continue
            }

            # 转换提示词
            $PromptJson = Join-Path $SegDir "agnes-prompt.json"
            & python (Join-Path $ScriptsDir "convert-to-agnes.py") `
                --seedance $SeedanceMd --out $PromptJson 2>$null

            # 读取转换结果
            $PromptObj = Get-Content $PromptJson -Raw | ConvertFrom-Json
            $PromptText = $PromptObj.prompt

            # 生成视频
            $OutVideo = Join-Path $FramesDir "${SegId}.mp4"
            Write-Host "    → 生成 $SegId（${seg.seconds}s）..." -ForegroundColor Gray

            $VideoDuration = [Math]::Min([Math]::Max([int]$seg.seconds, 4), 12)

            $GenArgs = @(
                "--prompt-text", $PromptText,
                "--out", $OutVideo,
                "--duration", $VideoDuration,
                "--resolution", $Resolution,
                "--aspect", "16:9"
            )
            if ($VideoGrade) { $GenArgs += "--grade" }
            & python (Join-Path $ScriptsDir "generate-video.py") @GenArgs

            if ($LASTEXITCODE -eq 0) {
                $GenCount++
                Write-Host "    ✓ $SegId" -ForegroundColor Green
            } else {
                $FailCount++
                Write-Host "    ✗ $SegId 失败（exit $LASTEXITCODE）" -ForegroundColor Red
            }
        }

        Write-Host "    视频生成完成：成功 $GenCount，失败 $FailCount" -ForegroundColor Cyan
    } else {
        Write-Host "    ⚠ 未找到 seedance-manifest.json，跳过视频生成" -ForegroundColor Yellow
    }

    # Step C: ⑪ 合集视频（每集 segment 按 board 顺序拼接成一条 mp4，可选电影质感）
    if ($GenCount -gt 0) {
        Write-Host "    → ⑪ 合集视频（episode_grade=$EpisodeGrade）..." -ForegroundColor Gray
        & python (Join-Path $ScriptsDir "grade_concat.py") concat `
            --board $BoardJSON --frames $FramesDir `
            --episode-grade $(if ($EpisodeGrade) { "true" } else { "false" })
        Write-Host "    ✓ 合集视频已生成（frames/episodes/）" -ForegroundColor Green
    } else {
        Write-Host "    ⚠ 无成功片段，跳过合集视频" -ForegroundColor Yellow
    }
} else {
    Write-Host "[11] ⑨ 跳过（--SkipVideoGeneration）" -ForegroundColor Gray
}

# ⑩ 漂移检测已在上面的第 9 步执行（先于 ⑨ 视频，不再等成片做完才出报告）。

# ============================================================
# 完成
# ============================================================
$EndTime = Get-Date
$Elapsed = $EndTime - $StartTime   # 不要复用 $Duration（那是单集时长参数）

Write-Host ""
Write-Host "========================================" -ForegroundColor Cyan
Write-Host "  流水线完成！" -ForegroundColor Cyan
Write-Host "  耗时: $([math]::Round($Elapsed.TotalMinutes, 1)) 分钟" -ForegroundColor Cyan
Write-Host "========================================" -ForegroundColor Cyan
Write-Host ""
Write-Host "产出文件：" -ForegroundColor Green
Get-ChildItem $Output -Recurse -File | ForEach-Object {
    Write-Host "  $($_.FullName.Replace($BaseDir, '.'))" -ForegroundColor Gray
}
Write-Host ""
Write-Host "打开报告: start '$Output\report.html'" -ForegroundColor Cyan

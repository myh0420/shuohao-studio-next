# 准备 Windows 内置运行时：Python 3.13（含 Pillow / edge-tts / python-docx）、Node、ffmpeg
# 用法：powershell -ExecutionPolicy Bypass -File scripts\installer\prepare-runtime-win.ps1
# 源路径默认从本机环境自动发现（不硬编码任何个人路径），可用环境变量精确指定：
#   SHUOHAO_PYTHON_SRC     Python 安装根目录（需含 python.exe）
#   SHUOHAO_SITE_PACKAGES  第三方包目录（含 PIL / edge_tts 等）
#   SHUOHAO_NODE_SRC       node.exe 路径
#   SHUOHAO_FFMPEG_SRC     含 ffmpeg.exe / ffprobe.exe 的目录
$ErrorActionPreference = 'Stop'

$repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$rt = Join-Path $repo 'webapp\electron\runtime'

function Ensure-Dir($p) {
  if (-not (Test-Path $p)) { New-Item -ItemType Directory -Path $p -Force | Out-Null }
}
function Require-Path($p, $label, $hint) {
  if (-not $p -or -not (Test-Path $p)) { throw "$label not found ($p). Set $hint." }
}
function Find-CommandPath($names) {
  foreach ($n in $names) {
    $c = Get-Command $n -ErrorAction SilentlyContinue
    if ($c) { return $c.Source }
  }
  return $null
}

# Python：环境变量 > PATH 上的解释器 > 常见安装位置
$pySrc = $env:SHUOHAO_PYTHON_SRC
if (-not $pySrc) {
  $found = Find-CommandPath @('python3.13', 'python3.12', 'python3.11', 'python')
  if ($found) { $pySrc = Split-Path $found -Parent }
}
if (-not $pySrc -and $env:LOCALAPPDATA) {
  $cand = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python313'
  if (Test-Path (Join-Path $cand 'python.exe')) { $pySrc = $cand }
}
if (-not $pySrc -and (Test-Path 'C:\Python313\python.exe')) { $pySrc = 'C:\Python313' }

# 第三方包：环境变量 > Python 自报的用户 site-packages
$spSrc = $env:SHUOHAO_SITE_PACKAGES
if ($pySrc -and -not $spSrc) {
  $pyExe = Join-Path $pySrc 'python.exe'
  if (Test-Path $pyExe) {
    $spSrc = & $pyExe -c "import site; print(site.getusersitepackages())" 2>$null
  }
}

# Node / ffmpeg：环境变量 > PATH
$nodeSrc = $env:SHUOHAO_NODE_SRC
if (-not $nodeSrc) { $nodeSrc = Find-CommandPath @('node') }
$ffSrc = $env:SHUOHAO_FFMPEG_SRC
if (-not $ffSrc) {
  $ffExe = Find-CommandPath @('ffmpeg')
  if ($ffExe) { $ffSrc = Split-Path $ffExe -Parent }
}

Require-Path $pySrc 'Python runtime' 'SHUOHAO_PYTHON_SRC'
Require-Path (Join-Path $pySrc 'python.exe') 'python.exe' 'SHUOHAO_PYTHON_SRC'
Require-Path $nodeSrc 'node.exe' 'SHUOHAO_NODE_SRC'
Require-Path $ffSrc 'ffmpeg directory' 'SHUOHAO_FFMPEG_SRC'
Require-Path (Join-Path $ffSrc 'ffmpeg.exe') 'ffmpeg.exe' 'SHUOHAO_FFMPEG_SRC'
Require-Path (Join-Path $ffSrc 'ffprobe.exe') 'ffprobe.exe' 'SHUOHAO_FFMPEG_SRC'

$pyDst = Join-Path $rt 'python'
$nodeDst = Join-Path $rt 'node'
$ffDst = Join-Path $rt 'ffmpeg'
Ensure-Dir $rt

# Python：整体复制，保留解释器语义（skill 的 *.mjs 会把 PYTHON 当解释器调用）
Write-Host "[1/4] Copy Python runtime: $pySrc -> $pyDst"
if (Test-Path $pyDst) { Remove-Item $pyDst -Recurse -Force }
Copy-Item -Path $pySrc -Destination $pyDst -Recurse -Force

# 第三方依赖并入内置 site-packages（config.example.json 已覆盖默认配置，无需带本机密钥）
$spDst = Join-Path $pyDst 'Lib\site-packages'
Ensure-Dir $spDst
if (Test-Path $spSrc) {
  Write-Host "[2/4] Copy site-packages: $spSrc"
  Get-ChildItem -Path $spSrc | Where-Object { $_.Name -ne '__pycache__' } | ForEach-Object {
    Copy-Item -Path $_.FullName -Destination $spDst -Recurse -Force
  }
} else {
  Write-Warning "site-packages not found: $spSrc (Pillow/edge-tts missing, install manually)"
}

# 清理字节码缓存，减小体积
Get-ChildItem $rt -Recurse -Directory -Filter '__pycache__' -ErrorAction SilentlyContinue |
  Remove-Item -Recurse -Force -ErrorAction SilentlyContinue

# Node
Write-Host "[3/4] Copy Node: $nodeSrc"
Ensure-Dir $nodeDst
Copy-Item -Path $nodeSrc -Destination (Join-Path $nodeDst 'node.exe') -Force

# ffmpeg / ffprobe
Write-Host "[4/4] Copy ffmpeg: $ffSrc"
Ensure-Dir $ffDst
Copy-Item -Path (Join-Path $ffSrc 'ffmpeg.exe') -Destination (Join-Path $ffDst 'ffmpeg.exe') -Force
Copy-Item -Path (Join-Path $ffSrc 'ffprobe.exe') -Destination (Join-Path $ffDst 'ffprobe.exe') -Force

# 自检：内置 Python 必须能导入项目依赖（用标记文件断言，避免 PowerShell 输出捕获差异）
$env:SHUOHAO_PROBE = Join-Path $rt '.selfcheck.txt'
if (Test-Path $env:SHUOHAO_PROBE) { Remove-Item $env:SHUOHAO_PROBE -Force }
& (Join-Path $pyDst 'python.exe') -c "import os, PIL, edge_tts, docx; open(os.environ['SHUOHAO_PROBE'],'w').write('OK')"
if (-not (Test-Path $env:SHUOHAO_PROBE)) { throw 'Runtime selfcheck failed (missing marker)' }
Remove-Item $env:SHUOHAO_PROBE -Force
Remove-Item Env:\SHUOHAO_PROBE -ErrorAction SilentlyContinue

Write-Host "Runtime prepared at: $rt"


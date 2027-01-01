# P164：清 Electron 的 Chromium 磁盘缓存（只清缓存，不动登录态/本地存储）
# 默认只统计（dry-run）；加 -Apply 才真删。
#   pwsh -File scripts\p164_clean_electron_cache.ps1              # 只报体积
#   pwsh -File scripts\p164_clean_electron_cache.ps1 -Apply       # 真删
param(
  [switch]$Apply,
  [string]$Root = ''
)

$ErrorActionPreference = 'Stop'

# 默认位置：项目上一级（兄弟工具目录）下的 .electron-userdata\shuohao-studio\session。
# 不写死盘符与用户名：本脚本就在 <项目根>\scripts\ 里，上溯两级即得；
# 也可用 ELECTRON_USERDATA 环境变量或 -Root 显式指定。
if (-not $Root) {
  $Root = if ($env:ELECTRON_USERDATA) {
    $env:ELECTRON_USERDATA
  } else {
    Join-Path (Split-Path -Parent (Split-Path -Parent $PSScriptRoot)) '.electron-userdata\shuohao-studio\session'
  }
}

# 只清这些目录：Chromium 的纯缓存，删掉会自动重建
$targets = @('Cache', 'GPUCache', 'DawnGraphiteCache', 'DawnWebGPUCache', 'Code Cache', 'Shared Dictionary', 'VideoDecodeStats')
# 明确保留：Local Storage / Network / Session Storage / shared_proto_db（登录态与站点设置在这里）
$keep = @('Local Storage', 'Network', 'Session Storage', 'shared_proto_db', 'blob_storage')

if (-not (Test-Path -LiteralPath $Root)) { throw "找不到 $Root" }

# 先把体积算清楚
$before = (Get-ChildItem -LiteralPath $Root -Recurse -File -ErrorAction SilentlyContinue | Measure-Object Length -Sum)
"缓存根：$Root"
"当前合计：$($before.Count) 个文件 / $([math]::Round($before.Sum/1MB,1)) MB"

$plan = @()
foreach ($t in $targets) {
  $p = Join-Path $Root $t
  if (-not (Test-Path -LiteralPath $p)) { continue }
  $s = Get-ChildItem -LiteralPath $p -Recurse -File -ErrorAction SilentlyContinue | Measure-Object Length -Sum
  $plan += [pscustomobject]@{ 目录 = $t; 文件数 = $s.Count; MB = [math]::Round($s.Sum/1MB, 1) }
}
$plan | Sort-Object MB -Descending | Format-Table -AutoSize

foreach ($k in $keep) {
  if (Test-Path -LiteralPath (Join-Path $Root $k)) { "保留：$k" }
}

if (-not $Apply) {
  "`n（dry-run）加 -Apply 才真正删除上面这些目录里的文件。"
  return
}

# 只删目录内容，保留目录本身（Chromium 认这个结构）
$freed = 0
foreach ($t in $targets) {
  $p = Join-Path $Root $t
  if (-not (Test-Path -LiteralPath $p)) { continue }
  $items = Get-ChildItem -LiteralPath $p -Force -ErrorAction SilentlyContinue
  foreach ($it in $items) {
    try {
      if ($it.PSIsContainer) { Remove-Item -LiteralPath $it.FullName -Recurse -Force -ErrorAction Stop }
      else { Remove-Item -LiteralPath $it.FullName -Force -ErrorAction Stop }
    } catch { "跳过（占用中）：$($it.Name)" }
  }
}

$after = (Get-ChildItem -LiteralPath $Root -Recurse -File -ErrorAction SilentlyContinue | Measure-Object Length -Sum)
"`n清完：$($after.Count) 个文件 / $([math]::Round($after.Sum/1MB,1)) MB（释放 $([math]::Round(($before.Sum-$after.Sum)/1MB,1)) MB）"
"注意：若桌面端此时正开着，被占用的缓存文件会跳过，关掉应用再跑一次即可。"

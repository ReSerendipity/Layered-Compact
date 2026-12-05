﻿#Requires -Version 5.1
<#
.SYNOPSIS
  Layered-Compact 桌面版 staging 组装：git 跟踪代码 + 官方 See-Through 代码 + 指定 runtime/venv。

.DESCRIPTION
  产物布局（staging 根 = 安装根，壳按 <exe_dir>\app\scripts\desktop_launch.py 判定）：
    <StagingDir>\
      Layered-Compact.exe          # 由 build_desktop_bundle.ps1 复制
      app\
        app\ config\ docs\ scripts\desktop_launch.py   # git 跟踪代码
        external\see-through\    # 官方仓库（common/inference/annotators + 必要脚本）
        external\see-through\.venv\  # 官方推理环境（含 torch 三件套，用户自备权重除外）
        .venv\                   # 主应用 venv（home 指向 app\runtime）
        runtime\                 # CPython 基座（stdlib + DLL，无 site-packages 内容）
        models\seethrough\...    # 空目录 + 放置指南（权重不入包）

  硬约束：
  - 代码只来自 git 跟踪文件（默认 `git archive HEAD`；-SourceMode WorkingTree 仅开发自检用）。
  - weights/models 内容、workspace/、results/、.pytest_cache、__pycache__、*.pyc 一律不进 staging。
  - 归档用 Windows System32\tar.exe，不用 MSYS tar。
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$StagingDir,
    [string]$Version = '',
    [string]$Root = '',
    [string]$RuntimeDir = '',
    [ValidateSet('Head', 'WorkingTree')][string]$SourceMode = 'Head',
    [string]$PythonVersion = '',
    [switch]$SkipRuntime
)

$ErrorActionPreference = 'Stop'

function Write-Step([string]$Text) { Write-Host "`n$Text" -ForegroundColor Yellow }
function Format-Size([long]$Bytes) {
    if ($Bytes -ge 1GB) { return ('{0:N1} GB' -f ($Bytes / 1GB)) }
    if ($Bytes -ge 1MB) { return ('{0:N1} MB' -f ($Bytes / 1MB)) }
    return ('{0:N0} KB' -f ($Bytes / 1KB))
}
function Invoke-Native {
    # Windows PowerShell 5.1 会把原生命令的 stderr（重定向 2>&1 或 2>$null 时）升级为终止错误，
    # 即使 $ErrorActionPreference='Stop'。局部降级为 Continue，成败由 $LASTEXITCODE 判定。
    param(
        [Parameter(Mandatory = $true)][string]$Exe,
        [string[]]$Arguments = @()
    )
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $output = & $Exe @Arguments 2>&1
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previous
    }
    return [pscustomobject]@{ Code = $code; Output = @($output) }
}
function Remove-TreeFast([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path)) { return }
    $full = (Resolve-Path -LiteralPath $Path).Path
    if ($full.Length -lt 12) { throw "拒绝删除可疑路径：$full" }
    Invoke-Native -Exe 'cmd' -Arguments @('/c', "rmdir /s /q `"$full`"") | Out-Null
}
function Copy-TreeBulk([string]$Source, [string]$Dest, [string[]]$ExcludeDirs = @()) {
    if (-not (Test-Path -LiteralPath $Source)) { throw "源不存在：$Source" }
    New-Item -ItemType Directory -Path $Dest -Force | Out-Null
    $roboArgs = @($Source, $Dest, '/E', '/XJ', '/NFL', '/NDL', '/NJH', '/NJS', '/NP', '/R:1', '/W:1')
    if ($ExcludeDirs.Count -gt 0) { $roboArgs += '/XD'; $roboArgs += $ExcludeDirs }
    $r = Invoke-Native -Exe 'robocopy' -Arguments $roboArgs
    if ($r.Code -ge 8) { throw "robocopy 失败（$($r.Code)）：$($r.Output | Select-Object -Last 5)" }
}
function Get-TreeStats([string]$Path) {
    $files = @(Get-ChildItem -LiteralPath $Path -Recurse -File -Force -ErrorAction SilentlyContinue)
    $bytes = [long]0
    foreach ($f in $files) { $bytes += $f.Length }
    return [pscustomobject]@{ Files = $files.Count; Bytes = $bytes }
}
function Copy-RelativeFile([string]$SourceRoot, [string]$RelPath, [string]$DestRoot) {
    $rel = $RelPath.Replace('/', '\')
    $src = Join-Path $SourceRoot $rel
    if (-not (Test-Path -LiteralPath $src)) { return $false }
    $dst = Join-Path $DestRoot $rel
    $parent = Split-Path -Parent $dst
    if (-not (Test-Path -LiteralPath $parent)) { New-Item -ItemType Directory -Path $parent -Force | Out-Null }
    Copy-Item -LiteralPath $src -Destination $dst -Force
    return $true
}

# ---------------------------------------------------------------- 基本参数 ----
if (-not $Root) { $Root = Split-Path -Parent $PSScriptRoot }
$Root = (Resolve-Path -LiteralPath $Root).Path

if (-not $Version) {
    $yaml = Get-Content -LiteralPath (Join-Path $Root 'config\models.yaml') -Raw -Encoding UTF8
    $match = [regex]::Match($yaml, '(?m)^\s{2}version:\s*([0-9]+\.[0-9]+\.[0-9]+)\s*$')
    if (-not $match.Success) { throw '无法从 config/models.yaml 解析 project.version' }
    $Version = $match.Groups[1].Value
}
if ($Version -notmatch '^[0-9]+\.[0-9]+\.[0-9]+$') { throw "版本号必须是三段数字：$Version" }

Write-Host '=============================================='
Write-Host " Layered-Compact staging 组装 v$Version"
Write-Host " staging：$StagingDir"
Write-Host " 源码模式：$SourceMode"
Write-Host '=============================================='

$appDir = Join-Path $StagingDir 'app'
Remove-TreeFast $StagingDir
New-Item -ItemType Directory -Path $appDir -Force | Out-Null

# ------------------------------------------------------------ 代码归档 ----
$archivePaths = @(
    'app',
    'config',
    'docs',
    'scripts/desktop_launch.py',
    'requirements.txt',
    'README.md',
    'LICENSE',
    'NOTICE',
    'docs/THIRD_PARTY_NOTICES.md',
    'run_dev.cmd'
)

if ($SourceMode -eq 'Head') {
    Write-Step '[归档] git archive HEAD（只含跟踪代码）'
    $tarPath = Join-Path $env:TEMP ("layered-stage-{0}.tar" -f [guid]::NewGuid().ToString('N'))
    & git -C $Root archive --format=tar --output=$tarPath HEAD -- @archivePaths
    if ($LASTEXITCODE -ne 0) { throw "git archive 失败（$LASTEXITCODE）" }
    & "$env:SystemRoot\System32\tar.exe" -xf $tarPath -C $appDir
    if ($LASTEXITCODE -ne 0) { throw "解包 git archive 失败（$LASTEXITCODE）" }
    Remove-Item -LiteralPath $tarPath -Force
} else {
    Write-Step '[归档] 工作树（git ls-files + 未跟踪新增，仅开发自检）'
    $tracked = @(& git -C $Root ls-files -- @archivePaths)
    if ($LASTEXITCODE -ne 0) { throw "git ls-files 失败（$LASTEXITCODE）" }
    foreach ($rel in $tracked) {
        if (-not (Copy-RelativeFile $Root $rel $appDir)) { throw "跟踪文件缺失于工作树：$rel" }
    }
    $untracked = @(& git -C $Root ls-files --others --exclude-standard -- @archivePaths)
    if ($untracked.Count -gt 0) {
        Write-Warning ("工作树含 {0} 个未跟踪文件（提交后将进入 staging）：{1}" -f $untracked.Count, ($untracked -join ', '))
        foreach ($rel in $untracked) { Copy-RelativeFile $Root $rel $appDir | Out-Null }
    }
}

$launch = Join-Path $appDir 'scripts\desktop_launch.py'
if (-not (Test-Path -LiteralPath $launch)) { throw 'staging 缺少 scripts/desktop_launch.py' }

# ------------------------------------------------------- 版本一致性 ----
Write-Step '[校验] 主仓版本一致性'
$stagedYaml = Get-Content -LiteralPath (Join-Path $appDir 'config\models.yaml') -Raw -Encoding UTF8
$match = [regex]::Match($stagedYaml, '(?m)^\s{2}version:\s*([0-9]+\.[0-9]+\.[0-9]+)\s*$')
if (-not $match.Success -or $match.Groups[1].Value -ne $Version) {
    throw "staging config/models.yaml project.version 与 $Version 不一致"
}
$configPy = Get-Content -LiteralPath (Join-Path $appDir 'app\config.py') -Raw -Encoding UTF8
$match = [regex]::Match($configPy, '(?m)^APP_VERSION\s*=\s*"([^"]+)"')
if (-not $match.Success -or $match.Groups[1].Value -ne $Version) {
    throw "staging app/config.py APP_VERSION 与 $Version 不一致"
}
foreach ($required in @('app\main.py', 'app\static\index.html', 'config\models.yaml', 'docs\MODELS.md')) {
    if (-not (Test-Path -LiteralPath (Join-Path $appDir $required))) { throw "staging 缺少 $required" }
}
Write-Host "    · config/models.yaml + app/config.py = $Version"

# ------------------------------------- 官方 See-Through 代码（vendored）----
Write-Step '[归档] 官方 See-Through 代码（common + inference + annotators）'
$extSrc = Join-Path $Root 'external\see-through'
if (-not (Test-Path -LiteralPath $extSrc)) { throw "缺少官方仓库：$extSrc" }
$extDest = Join-Path $appDir 'external\see-through'
Copy-TreeBulk $extSrc $extDest -ExcludeDirs @(
    (Join-Path $extSrc '.venv'),
    (Join-Path $extSrc 'training'),
    (Join-Path $extSrc 'ui'),
    (Join-Path $extSrc '.git'),
    '__pycache__'
)
foreach ($required in @(
    'common\utils\inference_utils.py',
    'common\utils\torch_utils.py',
    'inference\scripts\inference_psd.py',
    'inference\scripts\inference_psd_quantized.py',
    'inference\scripts\inference_psd_blockswap.py'
)) {
    if (-not (Test-Path -LiteralPath (Join-Path $extDest $required))) { throw "官方仓库不完整：缺少 $required" }
}
Write-Host '    · common / inference / annotators / requirements / LICENSE 已就位'

# ---------------------------------------------------------------- runtime ----
if ($SkipRuntime) {
    Write-Warning '跳过 runtime/venv 归档（-SkipRuntime，仅开发冒烟）'
} else {
    Write-Step '[归档] runtime 基座 + 主应用 .venv + See-Through .venv'
    if (-not $RuntimeDir) { throw '必须传 -RuntimeDir（含 base/venv/ext-venv 的运行时缓存目录）' }
    $RuntimeDir = (Resolve-Path -LiteralPath $RuntimeDir).Path
    foreach ($required in @('base\python.exe', 'venv\Scripts\python.exe', 'ext-venv\Lib\site-packages')) {
        if (-not (Test-Path -LiteralPath (Join-Path $RuntimeDir $required))) {
            throw "RuntimeDir 缺少 $required：$RuntimeDir"
        }
    }

    Copy-TreeBulk (Join-Path $RuntimeDir 'base') (Join-Path $appDir 'runtime')
    Copy-TreeBulk (Join-Path $RuntimeDir 'venv') (Join-Path $appDir '.venv')
    Copy-TreeBulk (Join-Path $RuntimeDir 'ext-venv') (Join-Path $extDest '.venv')

    if (-not $PythonVersion) {
        $probeRun = Invoke-Native -Exe (Join-Path $appDir 'runtime\python.exe') -Arguments @('-B', '-c', "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}')")
        $probe = $probeRun.Output
        if ($probeRun.Code -ne 0) { throw "runtime 基座无法执行：$probe" }
        $PythonVersion = ($probe | Select-Object -Last 1).Trim()
    }

    # 两个 venv 的 home 指向 staging 内的 runtime；安装期由 NSIS 重写为安装目录路径。
    $venvCfg = @(
        "home = $(Join-Path $appDir 'runtime')",
        'include-system-site-packages = false',
        "version = $PythonVersion"
    ) -join "`r`n"
    foreach ($cfg in @(
        (Join-Path $appDir '.venv\pyvenv.cfg'),
        (Join-Path $extDest '.venv\pyvenv.cfg')
    )) {
        [System.IO.File]::WriteAllText($cfg, ($venvCfg + "`r`n"), [System.Text.Encoding]::ASCII)
    }

    $env:PYTHONDONTWRITEBYTECODE = '1'
    $mainPy = Join-Path $appDir '.venv\Scripts\python.exe'
    $probeRun = Invoke-Native -Exe $mainPy -Arguments @('-B', '-c', "import fastapi, uvicorn, psd_tools, yaml; print('main_venv_ok', psd_tools.__version__)")
    $probe = $probeRun.Output
    if ($probeRun.Code -ne 0) { throw ("主应用 venv 冒烟失败：" + ($probe -join "`n")) }
    Write-Host "    · $probe"

    $extPy = Join-Path $extDest '.venv\Scripts\python.exe'
    $probeRun = Invoke-Native -Exe $extPy -Arguments @('-B', '-c', "import torch, torchvision, diffusers, transformers; print('ext_venv_ok', torch.__version__, torch.cuda.is_available())")
    $probe = $probeRun.Output
    if ($probeRun.Code -ne 0) { throw ("See-Through venv 冒烟失败：" + ($probe -join "`n")) }
    Write-Host "    · $probe（CUDA 可用性以目标机驱动为准）"
    Remove-Item Env:PYTHONDONTWRITEBYTECODE -ErrorAction SilentlyContinue

    $rtStats = Get-TreeStats (Join-Path $appDir 'runtime')
    $mainStats = Get-TreeStats (Join-Path $appDir '.venv')
    $extStats = Get-TreeStats (Join-Path $extDest '.venv')
    Write-Host ("    · runtime {0} 文件 / {1}；主 venv {2} 文件 / {3}；See-Through venv {4} 文件 / {5}" -f `
        $rtStats.Files, (Format-Size $rtStats.Bytes), `
        $mainStats.Files, (Format-Size $mainStats.Bytes), `
        $extStats.Files, (Format-Size $extStats.Bytes))
}

# ------------------------------------------------------------- 模型目录 ----
Write-Step '[准备] 模型目录（空目录 + 放置指南，权重不入包）'
$modelsRoot = Join-Path $appDir 'models'
foreach ($sub in @('seethrough\layerdiff3d', 'seethrough\marigold', 'seethrough\sam_body', 'seethrough\layerdiff3d_nf4', 'seethrough\marigold_nf4')) {
    New-Item -ItemType Directory -Path (Join-Path $modelsRoot $sub) -Force | Out-Null
}
$guide = @'
# 模型放置指南（Layered-Compact 安装包）

安装包**不携带任何模型权重**。真实 See-Through 拆层需要用户自行下载并按下列路径放置；
缺权重时应用照常启动，界面显示 `NOT_READY`，真实推理入口保持禁用（不会用 DEMO 冒充结果）。

## 1. 核心权重（必需，约 12.6 GB）

| 目录（相对 `app\models\seethrough\`） | Hugging Face 仓库 | 就位判据 |
| --- | --- | --- |
| `layerdiff3d` | `layerdifforg/seethroughv0.0.2_layerdiff3d`（9.5 GB） | 该目录含 `model_index.json` |
| `marigold` | `24yearsold/seethroughv0.0.1_marigold`（3.1 GB） | 该目录含 `model_index.json` |

```powershell
hf download layerdifforg/seethroughv0.0.2_layerdiff3d --local-dir "$env:LOCALAPPDATA\Programs\Layered-Compact\app\models\seethrough\layerdiff3d"
hf download 24yearsold/seethroughv0.0.1_marigold --local-dir "$env:LOCALAPPDATA\Programs\Layered-Compact\app\models\seethrough\marigold"
```

## 2. 可选权重（按需，缺失只影响对应可选能力）

| 目录 | 仓库 | 用途 |
| --- | --- | --- |
| `sam_body` | `24yearsold/l2d_sam_iter2`（1.3 GB） | SAM 身体部位解析（另需 detectron2/mmcv/mmdet） |
| `layerdiff3d_nf4` / `marigold_nf4` | NF4 预量化仓库 | 8GB 档 NF4 路径（另需 `bitsandbytes`） |
| LaMa `lama_large_512px.ckpt` | `dreMaz/AnimeMangaInpainting` | TBLR 左右细分修补（`LAYERED_LAMA_CKPT` 指向文件） |

许可：核心权重为 Open RAIL++-M（含用途限制），下载前请阅读上游模型卡；本项目不提供法律意见。

## 3. 路径覆盖

应用默认读取安装目录下 `app\models\seethrough\...`。如需放到其他磁盘，可在启动前设置
`LAYERED_LAYERDIFF_PATH`、`LAYERED_MARIGOLD_PATH`（以及 `LAYERED_SAM_BODY_PATH` 等）为绝对路径。

## 4. 推理解释器

安装包已携带 `app\external\see-through\.venv`（含 torch 2.11.0+cu128 / torchvision / torchaudio /
diffusers / transformers），壳启动时自动设置 `LAYERED_SEETHROUGH_HOME` 与 `LAYERED_SEETHROUGH_PYTHON`。
真实推理依赖 NVIDIA 驱动与对应 CUDA 运行库；`/api/system/status` 只报告应用进程自身的 torch 状态。

更多细节见安装目录 `app\docs\MODELS.md`（含显存档位、许可与已验证范围）。
'@
[System.IO.File]::WriteAllText((Join-Path $modelsRoot 'MODEL_SETUP_GUIDE.md'), $guide, (New-Object System.Text.UTF8Encoding($false)))

# ------------------------------------------------------------ 缓存清理 ----
# 字节码缓存不进入安装包：安装目录必须保持只读，包内也不得携带 __pycache__/*.pyc。
Write-Step '[清理] 字节码缓存'
$cacheDirs = @(Get-ChildItem -LiteralPath $appDir -Recurse -Directory -Filter '__pycache__' -ErrorAction SilentlyContinue)
foreach ($d in $cacheDirs) { Remove-Item -LiteralPath $d.FullName -Recurse -Force }
Get-ChildItem -LiteralPath $appDir -Recurse -File -Filter '*.pyc' -ErrorAction SilentlyContinue | Remove-Item -Force -ErrorAction SilentlyContinue

# ------------------------------------------------------- 零容忍断言 ----
Write-Step '[校验] 权重、数据与缓存零容忍'
foreach ($p in @('workspace', 'results', '.pytest_cache', 'reports')) {
    if (Test-Path -LiteralPath (Join-Path $appDir $p)) { throw "staging 内出现 $p（不得入包）" }
}
$modelFiles = @(Get-ChildItem -LiteralPath $modelsRoot -Recurse -File -ErrorAction SilentlyContinue |
    Where-Object { $_.Name -ne 'MODEL_SETUP_GUIDE.md' })
if ($modelFiles.Count -gt 0) {
    throw ("模型目录内出现文件：" + (($modelFiles | Select-Object -First 5).FullName -join '; '))
}
$weightExts = @('.safetensors', '.ckpt', '.onnx', '.bin', '.pt', '.pth', '.sft')
# venv/runtime 内的 .pth/.bin/.pt 属于第三方库自带数据（setuptools 路径钩子、onnxruntime 示例等），不是本产品权重；
$weightHits = @(Get-ChildItem -LiteralPath $appDir -Recurse -File -ErrorAction SilentlyContinue |
    Where-Object { $weightExts -contains $_.Extension.ToLower() } |
    Where-Object {
        $_.FullName -notlike "$appDir\runtime\*" -and
        $_.FullName -notlike "$appDir\.venv\*" -and
        $_.FullName -notlike "$appDir\external\see-through\.venv\*"
    })
if ($weightHits.Count -gt 0) {
    throw ("staging 内出现模型权重文件（{0} 项）：{1}" -f $weightHits.Count, (($weightHits | Select-Object -First 5).FullName -join '; '))
}
$leftCaches = @(Get-ChildItem -LiteralPath $appDir -Recurse -Directory -Filter '__pycache__' -ErrorAction SilentlyContinue)
if ($leftCaches.Count -gt 0) { throw "staging 内仍有 $($leftCaches.Count) 个 __pycache__ 目录" }
$leftPyc = @(Get-ChildItem -LiteralPath $appDir -Recurse -File -Filter '*.pyc' -ErrorAction SilentlyContinue)
if ($leftPyc.Count -gt 0) { throw "staging 内仍有 $($leftPyc.Count) 个 .pyc 文件" }

# ---------------------------------------------------------------- 统计 ----
$codeStats = Get-TreeStats (Join-Path $appDir 'app')
$allStats = Get-TreeStats $appDir
Write-Host ''
Write-Host ("[统计] app 合计 {0} 文件 / {1}" -f $allStats.Files, (Format-Size $allStats.Bytes))
Write-Host ("       其中 app\app 代码 {0} 文件 / {1}" -f $codeStats.Files, (Format-Size $codeStats.Bytes))

# ------------------------------------------------------------ manifest ----
$gitHead = (& git -C $Root rev-parse HEAD).Trim()
$manifest = [pscustomobject]@{
    schema         = 1
    product        = 'Layered-Compact-Desktop'
    app_version    = $Version
    git_head       = $gitHead
    source_mode    = $SourceMode
    python_version = $PythonVersion
    arch           = 'win-x64'
    created_utc    = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
    staging_dir    = $StagingDir
    app_files      = $allStats.Files
    app_bytes      = $allStats.Bytes
    runtime_source = if ($SkipRuntime) { '(skipped)' } else { $RuntimeDir }
    venv_policy    = '.venv 与 external\see-through\.venv 随包；pyvenv.cfg home 指向 app\runtime，安装期由 NSIS 重写为安装目录绝对路径'
    weights_policy = 'models/seethrough 仅空目录 + MODEL_SETUP_GUIDE.md；LayerDiff 3D(9.5GB)/Marigold(3.1GB)/SAM/NF4 均不入包'
}
# 显式无 BOM 写入：`Set-Content -Encoding utf8` 在 Windows PowerShell 5.1 会写 BOM，pwsh 7 不写。
$manifestJson = ($manifest | ConvertTo-Json -Depth 5)
[System.IO.File]::WriteAllText((Join-Path $StagingDir 'staging-manifest.json'), ($manifestJson + "`n"), (New-Object System.Text.UTF8Encoding($false)))

Write-Host ''
Write-Host '[完成] staging 已组装（数据卷只打包 app/）' -ForegroundColor Green

#Requires -Version 5.1
<#
.SYNOPSIS
  Layered-Compact 桌面版完整构建：runtime/venv 制备 → cargo 门禁 → staging → 冒烟 → 数据分卷 → NSIS → SHA256SUMS。

.DESCRIPTION
  所有 target/staging/分卷/临时解包落构建根（默认 <仓库根>\build，可用 -BuildRoot 覆盖）：
    cargo-target\   CARGO_TARGET_DIR
    tmp\            TEMP/TMP
    runtime\        base(CPython 基座) + venv(主应用) + ext-venv(See-Through 含 torch)
    staging\        app\ + 壳 exe
    dist\           Setup / Data 分卷 / SHA256SUMS / upload-list.json
    logs\           每步构建日志
    smoke\          staging 直启冒烟日志

  门禁（可用开关跳过，跳过后报告必须如实标注）：
    cargo test / cargo clippy -D warnings / cargo build --release
    staging 直启 → /api/health → /api/models NOT_READY → 关窗退出清理
    7z t 回读、Setup ProductVersion、SHA256 校验
#>
[CmdletBinding()]
param(
    [string]$Version = '',
    [string]$Root = '',
    [string]$BuildRoot = '',
    [string]$BasePython = '',
    [string]$VenvDir = '',
    [string]$ExtVenvDir = '',
    [string]$SystemSitePackages = '',
    [string]$SevenZipStandalone = '',
    [string]$MaxPartBytes = '1900MB',
    [int]$Level = 5,
    [ValidateSet('Head', 'WorkingTree')][string]$SourceMode = 'Head',
    [switch]$SkipCargoGates,
    [switch]$SkipSmoke,
    [switch]$SkipInstaller,
    [switch]$ReuseRuntime,
    [switch]$KeepStaging
)

$ErrorActionPreference = 'Stop'

function Write-Step([string]$Text) { Write-Host "`n$Text" -ForegroundColor Yellow }
function Format-Size([long]$Bytes) {
    if ($Bytes -ge 1GB) { return ('{0:N1} GB' -f ($Bytes / 1GB)) }
    if ($Bytes -ge 1MB) { return ('{0:N1} MB' -f ($Bytes / 1MB)) }
    return ('{0:N0} KB' -f ($Bytes / 1KB))
}
function Convert-ToBytes([string]$Text) {
    if ($Text -match '^\s*(\d+(?:\.\d+)?)\s*(MB|GB|B)?\s*$') {
        $value = [double]$Matches[1]
        switch ($Matches[2]) {
            'GB' { return [long]($value * 1GB) }
            'MB' { return [long]($value * 1MB) }
            default { return [long]$value }
        }
    }
    return [long]$Text
}
function Invoke-Native {
    # Windows PowerShell 5.1 会把原生命令的 stderr（只要重定向 2>&1 或 2>$null）升级为终止错误，
    # 即使 $ErrorActionPreference='Stop'。统一在局部降级为 Continue，成败仍由 $LASTEXITCODE 判定。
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
function Copy-TreeBulk([string]$Source, [string]$Dest, [string[]]$ExcludeDirs = @(), [string[]]$ExcludeFiles = @()) {
    if (-not (Test-Path -LiteralPath $Source)) { throw "源不存在：$Source" }
    New-Item -ItemType Directory -Path $Dest -Force | Out-Null
    $roboArgs = @($Source, $Dest, '/E', '/XJ', '/NFL', '/NDL', '/NJH', '/NJS', '/NP', '/R:1', '/W:1')
    if ($ExcludeDirs.Count -gt 0) { $roboArgs += '/XD'; $roboArgs += $ExcludeDirs }
    if ($ExcludeFiles.Count -gt 0) { $roboArgs += '/XF'; $roboArgs += $ExcludeFiles }
    $r = Invoke-Native -Exe 'robocopy' -Arguments $roboArgs
    if ($r.Code -ge 8) { throw "robocopy 失败（$($r.Code)）：$($r.Output | Select-Object -Last 5)" }
}
function Get-TreeStats([string]$Path) {
    $files = @(Get-ChildItem -LiteralPath $Path -Recurse -File -Force -ErrorAction SilentlyContinue)
    $bytes = [long]0
    foreach ($f in $files) { $bytes += $f.Length }
    return [pscustomobject]@{ Files = $files.Count; Bytes = $bytes }
}
function Invoke-Logged([string]$Name, [string]$LogDir, [string]$Exe, [string[]]$Arguments) {
    $log = Join-Path $LogDir "$Name.log"
    $r = Invoke-Native -Exe $Exe -Arguments $Arguments
    $output = $r.Output
    $code = $r.Code
    $output | Tee-Object -FilePath $log | Out-Null
    return [pscustomobject]@{ Code = $code; Output = @($output) }
}
function Find-Standalone7za([string]$Explicit) {
    $candidates = @(
        $Explicit,
        $env:LAYERED_7ZA,
        (Join-Path $Root 'scripts\installer\7za.exe'),
        'C:\Program Files\7-Zip\7za.exe',
        'C:\Program Files (x86)\7-Zip\7za.exe'
    )
    foreach ($c in $candidates) {
        if ($c -and (Test-Path -LiteralPath $c)) { return (Resolve-Path -LiteralPath $c).Path }
    }
    throw ('未找到独立版 7za.exe。NSIS 内嵌工具必须是单文件版（7z.exe 依赖 7z.dll，嵌入后会静默失败）；' +
        '请用 -SevenZipStandalone 指定，或把 7za.exe 放到 scripts\installer\。')
}
function New-VenvCfg([string]$VenvRoot, [string]$HomeDir, [string]$PythonVersion) {
    $text = @("home = $HomeDir", 'include-system-site-packages = false', "version = $PythonVersion") -join "`r`n"
    [System.IO.File]::WriteAllText((Join-Path $VenvRoot 'pyvenv.cfg'), ($text + "`r`n"), [System.Text.Encoding]::ASCII)
}
function Copy-VenvTree([string]$SourceVenv, [string]$DestVenv) {
    Copy-TreeBulk (Join-Path $SourceVenv 'Scripts') (Join-Path $DestVenv 'Scripts') -ExcludeDirs @('__pycache__')
    Copy-TreeBulk (Join-Path $SourceVenv 'Lib\site-packages') (Join-Path $DestVenv 'Lib\site-packages') -ExcludeDirs @('__pycache__')
}

# ---------------------------------------------------------------- 环境 ----
if (-not $Root) { $Root = Split-Path -Parent $PSScriptRoot }
$Root = (Resolve-Path -LiteralPath $Root).Path
if (-not $VenvDir) { $VenvDir = Join-Path $Root '.venv' }
if (-not $ExtVenvDir) { $ExtVenvDir = Join-Path $Root 'external\see-through\.venv' }
if (-not $BasePython) {
    $cfg = Join-Path $VenvDir 'pyvenv.cfg'
    if (-not (Test-Path -LiteralPath $cfg)) { throw "找不到 pyvenv.cfg：$cfg" }
    $line = (Get-Content -LiteralPath $cfg -Encoding UTF8 | Where-Object { $_ -match '^home\s*=' } | Select-Object -First 1)
    if (-not $line) { throw 'pyvenv.cfg 缺少 home 行' }
    $BasePython = ($line -split '=', 2)[1].Trim()
}
$BasePython = (Resolve-Path -LiteralPath $BasePython).Path
if (-not (Test-Path -LiteralPath (Join-Path $BasePython 'python.exe'))) { throw "BasePython 缺少 python.exe：$BasePython" }
foreach ($venv in @($VenvDir, $ExtVenvDir)) {
    if (-not (Test-Path -LiteralPath (Join-Path $venv 'Lib\site-packages'))) { throw "缺少 venv site-packages：$venv" }
}
if (-not $SystemSitePackages) { $SystemSitePackages = Join-Path $BasePython 'Lib\site-packages' }

if (-not $Version -and (Test-Path -LiteralPath (Join-Path $Root 'version.json'))) {
    $Version = (Get-Content -LiteralPath (Join-Path $Root 'version.json') -Raw -Encoding UTF8 | ConvertFrom-Json).version
}
if (-not $Version) {
    $yaml = Get-Content -LiteralPath (Join-Path $Root 'config\models.yaml') -Raw -Encoding UTF8
    $match = [regex]::Match($yaml, '(?m)^\s{2}version:\s*([0-9]+\.[0-9]+\.[0-9]+)\s*$')
    if (-not $match.Success) { throw '无法从 config/models.yaml 解析 project.version' }
    $Version = $match.Groups[1].Value
}
if ($Version -notmatch '^[0-9]+\.[0-9]+\.[0-9]+$') { throw "版本号必须是三段数字：$Version" }

if (-not $BuildRoot) { $BuildRoot = Join-Path $Root 'build' }
$BuildRoot = [System.IO.Path]::GetFullPath($BuildRoot)
$targetDir = Join-Path $BuildRoot 'cargo-target'
$tempDir = Join-Path $BuildRoot 'tmp'
$runtimeDir = Join-Path $BuildRoot 'runtime'
$stagingDir = Join-Path $BuildRoot 'staging'
$distDir = Join-Path $BuildRoot 'dist'
$logDir = Join-Path $BuildRoot 'logs'
$smokeDir = Join-Path $BuildRoot 'smoke'
foreach ($dir in @($targetDir, $tempDir, $stagingDir, $distDir, $logDir, $smokeDir, $runtimeDir)) {
    New-Item -ItemType Directory -Path $dir -Force | Out-Null
}

$env:CARGO_TARGET_DIR = $targetDir
$env:TEMP = $tempDir
$env:TMP = $tempDir
$env:PYTHONNOUSERSITE = '1'
$env:PYTHONUNBUFFERED = '1'

$pythonVersion = (& (Join-Path $BasePython 'python.exe') -B -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}')").Trim()

Write-Host '=============================================='
Write-Host " Layered-Compact 桌面版构建 v$Version"
Write-Host " 仓库：$Root"
Write-Host " 构建根：$BuildRoot"
Write-Host " Python：$pythonVersion（$BasePython）"
Write-Host '=============================================='

# ------------------------------------------------------- 版本一致性 ----
Write-Step '[门禁] 版本与主仓一致（config/models.yaml / app/config.py / 壳三件套）'
$yamlVersion = [regex]::Match(
    (Get-Content -LiteralPath (Join-Path $Root 'config\models.yaml') -Raw -Encoding UTF8),
    '(?m)^\s{2}version:\s*([0-9]+\.[0-9]+\.[0-9]+)\s*$'
).Groups[1].Value
$pyVersion = [regex]::Match(
    (Get-Content -LiteralPath (Join-Path $Root 'app\config.py') -Raw -Encoding UTF8),
    '(?m)^APP_VERSION\s*=\s*"([^"]+)"'
).Groups[1].Value
$pkgVersion = (Get-Content -LiteralPath (Join-Path $Root 'desktop\package.json') -Raw -Encoding UTF8 | ConvertFrom-Json).version
$confVersion = (Get-Content -LiteralPath (Join-Path $Root 'desktop\src-tauri\tauri.conf.json') -Raw -Encoding UTF8 | ConvertFrom-Json).version
$cargoVersion = [regex]::Match(
    (Get-Content -LiteralPath (Join-Path $Root 'desktop\src-tauri\Cargo.toml') -Raw -Encoding UTF8),
    '(?m)^version\s*=\s*"([^"]+)"'
).Groups[1].Value
foreach ($v in @($yamlVersion, $pyVersion, $pkgVersion, $confVersion, $cargoVersion)) {
    if ($v -ne $Version) {
        throw "版本不一致：config=$Version models.yaml=$yamlVersion app/config.py=$pyVersion package.json=$pkgVersion tauri.conf=$confVersion Cargo=$cargoVersion"
    }
}
Write-Host "    · config/models.yaml / app/config.py / package.json / tauri.conf.json / Cargo.toml = $Version"

# ------------------------------------------------------ runtime 制备 ----
$runtimeMarker = Join-Path $runtimeDir 'runtime-prepared.json'
if ($ReuseRuntime -and (Test-Path -LiteralPath $runtimeMarker)) {
    Write-Step '[准备] 复用已制备 runtime/venv'
    $info = Get-Content -LiteralPath $runtimeMarker -Raw -Encoding UTF8 | ConvertFrom-Json
    Write-Host ("    · base {0}，主 venv {1}，See-Through venv {2}（{3}）" -f $info.base_bytes, $info.main_venv_bytes, $info.ext_venv_bytes, $info.prepared_utc)
} else {
    $extSite = Join-Path $runtimeDir 'ext-venv\Lib\site-packages'
    $runtimeReusable = (Test-Path -LiteralPath (Join-Path $runtimeDir 'base\python.exe')) -and
        (Test-Path -LiteralPath (Join-Path $runtimeDir 'venv\Scripts\python.exe')) -and
        (Test-Path -LiteralPath (Join-Path $runtimeDir 'ext-venv\Scripts\python.exe')) -and
        (Test-Path -LiteralPath (Join-Path $runtimeDir 'ext-venv\pyvenv.cfg'))
    if ($ReuseRuntime -and $runtimeReusable) {
        Write-Step '[准备] 复用现有 runtime 目录（跳过复制，仅重跑依赖闭合与入口冒烟）'
    } else {
    Write-Step '[准备] runtime 基座 + 主 venv + See-Through venv（含 torch，无需下载）'
    Remove-TreeFast $runtimeDir
    New-Item -ItemType Directory -Path $runtimeDir -Force | Out-Null

    Copy-TreeBulk $BasePython (Join-Path $runtimeDir 'base') `
        -ExcludeDirs @(
            (Join-Path $BasePython 'Lib\site-packages'),
            (Join-Path $BasePython 'Lib\test'),
            (Join-Path $BasePython 'Lib\tkinter'),
            (Join-Path $BasePython 'Lib\idlelib'),
            (Join-Path $BasePython 'Lib\turtledemo'),
            (Join-Path $BasePython 'Lib\ensurepip'),
            (Join-Path $BasePython 'include'),
            (Join-Path $BasePython 'libs'),
            (Join-Path $BasePython 'tcl'),
            '__pycache__'
        ) `
        -ExcludeFiles @('*.pdb', '*.lib', '*.exp')
    New-Item -ItemType Directory -Path (Join-Path $runtimeDir 'base\Lib\site-packages') -Force | Out-Null

    Copy-VenvTree $VenvDir (Join-Path $runtimeDir 'venv')
    Copy-VenvTree $ExtVenvDir (Join-Path $runtimeDir 'ext-venv')

    $extSite = Join-Path $runtimeDir 'ext-venv\Lib\site-packages'
    foreach ($pkg in @('torch', 'torchvision', 'torchaudio', 'torchgen')) {
        $src = Join-Path $SystemSitePackages $pkg
        if (Test-Path -LiteralPath $src) {
            Copy-TreeBulk $src (Join-Path $extSite $pkg) -ExcludeDirs @('__pycache__')
        }
        foreach ($d in @(Get-ChildItem -LiteralPath $SystemSitePackages -Filter "$pkg-*.dist-info" -Directory -ErrorAction SilentlyContinue)) {
            Copy-TreeBulk $d.FullName (Join-Path $extSite $d.Name)
        }
    }
    # 上游 editable 安装指向开发机另一仓库路径，安装后必然失效；适配器已用 PYTHONPATH=<repo>\common 兜底。
    Get-ChildItem -LiteralPath $extSite -Filter '__editable__*' -Force -ErrorAction SilentlyContinue |
        ForEach-Object { Remove-Item -LiteralPath $_.FullName -Recurse -Force }
    Get-ChildItem -LiteralPath $extSite -Filter 'live2d_common-*.dist-info' -Directory -ErrorAction SilentlyContinue |
        ForEach-Object { Remove-Item -LiteralPath $_.FullName -Recurse -Force }

    New-VenvCfg (Join-Path $runtimeDir 'venv') $BasePython $pythonVersion
    New-VenvCfg (Join-Path $runtimeDir 'ext-venv') $BasePython $pythonVersion
    }

    # -------- 依赖闭合：以「无 system-site-packages」的真实运行态逐轮补缺 --------
    $probePath = Join-Path $tempDir 'probe_ext_env.py'
    $probeCode = @'
import importlib
import re
import sys

MODULES = [
    "torch", "torchvision", "torchaudio", "diffusers", "transformers", "accelerate",
    "safetensors", "kornia", "cv2", "psd_tools", "PIL", "numpy", "scipy", "sklearn",
    "pandas", "matplotlib", "tqdm", "omegaconf", "huggingface_hub", "yaml",
    "filelock", "sympy", "networkx", "jinja2", "fsspec", "regex", "requests",
    "packaging", "typing_extensions", "threadpoolctl", "mpmath", "six", "pytz",
    "dateutil", "pyparsing", "markupsafe", "httpx", "httpcore", "h11", "anyio",
    "certifi", "idna", "urllib3", "cycler", "kiwisolver", "attrs", "kornia_rs",
    "setuptools", "einops",
]
missing = []
for name in MODULES:
    try:
        importlib.import_module(name)
    except Exception as exc:  # noqa: BLE001
        text = str(exc)
        # 顶层模块可能只是被依赖拖累：优先解析异常文本里真正缺失的模块名。
        found = re.findall(r"No module named ['\"]([A-Za-z0-9_]+)", text)
        found += re.findall(r"The '([^']+)' distribution was not found", text)
        if not found:
            candidate = getattr(exc, "name", None)
            ok = isinstance(exc, ModuleNotFoundError) and isinstance(candidate, str) and re.fullmatch(r"[A-Za-z0-9_]+", candidate)
            found = [candidate] if ok else [name]
        for top in sorted(set(item.split(".")[0] for item in found)):
            print(f"MISSING:{top}:{type(exc).__name__}:{exc}")
            missing.append(top)
sys.exit(1 if missing else 0)
'@
    [System.IO.File]::WriteAllText($probePath, $probeCode, (New-Object System.Text.UTF8Encoding($false)))

    $specialMap = @{ 'yaml' = 'PyYAML'; 'PIL' = 'pillow'; 'cv2' = 'opencv_python'; 'sklearn' = 'scikit_learn'; 'skimage' = 'scikit_image' }
    $copied = @()
    $extPy = Join-Path $runtimeDir 'ext-venv\Scripts\python.exe'
    for ($round = 1; $round -le 12; $round++) {
        $env:PYTHONDONTWRITEBYTECODE = '1'
        $probeRun = Invoke-Native -Exe $extPy -Arguments @('-B', $probePath)
        $out = $probeRun.Output
        $code = $probeRun.Code
        if ($code -eq 0) { break }
        $tops = @($out | Select-String -Pattern 'MISSING:([^:]+):' -AllMatches |
            ForEach-Object { $_.Matches } | ForEach-Object { $_.Groups[1].Value } | Sort-Object -Unique)
        if ($tops.Count -eq 0) {
            throw ("See-Through venv 探测失败且无模块名，输出：" + ($out | Select-Object -Last 15 | Out-String))
        }
        foreach ($top in $tops) {
            $existing = (Test-Path -LiteralPath (Join-Path $extSite $top)) -or (Test-Path -LiteralPath (Join-Path $extSite "$top.py"))
            if ($existing) {
                Write-Host "    · 第 $round 轮：$top 已存在，跳过复制（等待其依赖补齐）"
                continue
            }
            $pkgName = if ($specialMap.ContainsKey($top)) { $specialMap[$top] } else { $top }
            $candidates = @((Join-Path $SystemSitePackages $top), (Join-Path $SystemSitePackages "$top.py"))
            $found = $false
            foreach ($cand in $candidates) {
                if (Test-Path -LiteralPath $cand) {
                    Copy-Item -LiteralPath $cand -Destination $extSite -Recurse -Force
                    $found = $true
                }
            }
            foreach ($d in @(Get-ChildItem -LiteralPath $SystemSitePackages -Filter "$pkgName-*.dist-info" -Directory -ErrorAction SilentlyContinue)) {
                Copy-Item -LiteralPath $d.FullName -Destination $extSite -Recurse -Force
            }
            if (-not $found) { throw "系统 site-packages 找不到缺失模块 $top（$candidates）" }
            $copied += $top
            Write-Host "    · 第 $round 轮补齐依赖：$top（来自本机 system site-packages，未联网下载）"
        }
    }
    if ($code -ne 0) { throw 'See-Through venv 依赖闭合失败（12 轮内未补齐）' }
    Write-Host ("    · 依赖补齐清单：" + (($copied | Sort-Object -Unique) -join ', '))
    Remove-Item Env:PYTHONDONTWRITEBYTECODE -ErrorAction SilentlyContinue

    # -------- 官方入口导入冒烟（真实 import，不触发推理） --------
    $repoCommon = Join-Path $Root 'external\see-through\common'
    $engineProbe = @'
import sys
from utils import inference_utils
from utils.inference_utils import apply_layerdiff, apply_marigold, further_extr
import torch
print("engine_import_ok", torch.__version__)
'@
    $engineProbePath = Join-Path $tempDir 'probe_engine_import.py'
    [System.IO.File]::WriteAllText($engineProbePath, $engineProbe, (New-Object System.Text.UTF8Encoding($false)))
    $env:PYTHONPATH = $repoCommon
    $env:PYTHONDONTWRITEBYTECODE = '1'
    $engineRun = Invoke-Native -Exe $extPy -Arguments @('-B', $engineProbePath)
    $out = $engineRun.Output
    if ($engineRun.Code -ne 0) { throw ("官方 See-Through 入口导入失败：" + ($out | Select-Object -Last 20 | Out-String)) }
    Write-Host ("    · " + (($out | Select-Object -Last 1)))
    Remove-Item Env:PYTHONPATH, Env:PYTHONDONTWRITEBYTECODE -ErrorAction SilentlyContinue

    $baseStats = Get-TreeStats (Join-Path $runtimeDir 'base')
    $mainStats = Get-TreeStats (Join-Path $runtimeDir 'venv')
    $extStats = Get-TreeStats (Join-Path $runtimeDir 'ext-venv')
    Write-Host ("    · base {0} 文件 / {1}；主 venv {2} 文件 / {3}；See-Through venv {4} 文件 / {5}" -f `
        $baseStats.Files, (Format-Size $baseStats.Bytes), `
        $mainStats.Files, (Format-Size $mainStats.Bytes), `
        $extStats.Files, (Format-Size $extStats.Bytes))
    $info = [pscustomobject]@{
        schema          = 1
        base_python     = $BasePython
        python_version  = $pythonVersion
        system_site     = $SystemSitePackages
        base_files      = $baseStats.Files
        base_bytes      = $baseStats.Bytes
        main_venv_files = $mainStats.Files
        main_venv_bytes = $mainStats.Bytes
        ext_venv_files  = $extStats.Files
        ext_venv_bytes  = $extStats.Bytes
        extra_top_level = ($copied | Sort-Object -Unique)
        prepared_utc    = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
    }
    # 显式无 BOM 写入（`Set-Content -Encoding utf8` 在 Windows PowerShell 5.1 会带 BOM）。
    $infoJson = ($info | ConvertTo-Json -Depth 5)
    [System.IO.File]::WriteAllText($runtimeMarker, ($infoJson + "`n"), (New-Object System.Text.UTF8Encoding($false)))
}

# ------------------------------------------------------- cargo 门禁 ----
if ($SkipCargoGates) {
    Write-Warning '跳过 cargo test/clippy/build（-SkipCargoGates）'
} else {
    $manifestPath = Join-Path $Root 'desktop\src-tauri\Cargo.toml'
    $cargoExe = (Get-Command cargo -ErrorAction SilentlyContinue).Source
    if (-not $cargoExe) { throw '未找到 cargo' }

    Write-Step '[门禁] cargo test'
    $r = Invoke-Logged 'cargo-test' $logDir $cargoExe @('test', '--manifest-path', $manifestPath)
    if ($r.Code -ne 0) { throw ("cargo test 失败（$($r.Code)），日志：$logDir\cargo-test.log`n" + (($r.Output | Select-Object -Last 15) -join "`n")) }

    Write-Step '[门禁] cargo clippy --all-targets -- -D warnings'
    $r = Invoke-Logged 'cargo-clippy' $logDir $cargoExe @('clippy', '--manifest-path', $manifestPath, '--all-targets', '--', '-D', 'warnings')
    if ($r.Code -ne 0) { throw ("cargo clippy 失败（$($r.Code)），日志：$logDir\cargo-clippy.log`n" + (($r.Output | Select-Object -Last 15) -join "`n")) }

    Write-Step '[构建] cargo build --release'
    $r = Invoke-Logged 'cargo-build' $logDir $cargoExe @('build', '--manifest-path', $manifestPath, '--release')
    if ($r.Code -ne 0) { throw ("cargo build --release 失败（$($r.Code)），日志：$logDir\cargo-build.log`n" + (($r.Output | Select-Object -Last 15) -join "`n")) }
}

$shellExe = Join-Path $targetDir 'release\Layered-Compact.exe'
if (-not (Test-Path -LiteralPath $shellExe)) { throw "找不到壳产物：$shellExe" }
$shellVersion = (Get-Item -LiteralPath $shellExe).VersionInfo.ProductVersion
if ($shellVersion -ne $Version) { throw "壳 ProductVersion=$shellVersion 与主仓 $Version 不一致" }
Write-Host "    · 壳 ProductVersion = $shellVersion"

# ---------------------------------------------------------- staging ----
Write-Step '[组装] staging（代码 + 官方仓库 + runtime/venv）'
& (Join-Path $PSScriptRoot 'assemble_desktop_staging.ps1') `
    -StagingDir $stagingDir -Version $Version -Root $Root -RuntimeDir $runtimeDir `
    -SourceMode $SourceMode -PythonVersion $pythonVersion
if ($LASTEXITCODE -ne 0) { throw "assemble_desktop_staging.ps1 失败（$LASTEXITCODE）" }
Copy-Item -LiteralPath $shellExe -Destination (Join-Path $stagingDir 'Layered-Compact.exe') -Force
$stagedShell = Join-Path $stagingDir 'Layered-Compact.exe'
if ((Get-Item -LiteralPath $stagedShell).VersionInfo.ProductVersion -ne $Version) { throw 'staging 壳 ProductVersion 不一致' }
$stagingStats = Get-TreeStats $stagingDir
Write-Host ("    · staging {0} 文件 / {1}" -f $stagingStats.Files, (Format-Size $stagingStats.Bytes))

# ----------------------------------------------------------- 冒烟 ----
if ($SkipSmoke) {
    Write-Warning '跳过 staging 直启冒烟（-SkipSmoke）'
} else {
    Write-Step '[冒烟] staging 直启 → /api/health + /api/models → 关窗退出'
    Remove-TreeFast $smokeDir
    foreach ($sub in @('logs', 'workspace')) {
        New-Item -ItemType Directory -Path (Join-Path $smokeDir $sub) -Force | Out-Null
    }
    $env:LAYERED_LOG_DIR = Join-Path $smokeDir 'logs'
    $env:LAYERED_WORKSPACE = Join-Path $smokeDir 'workspace'
    $env:LAYERED_STARTUP_TIMEOUT_SECS = '180'
    $env:PYTHONDONTWRITEBYTECODE = '1'
    # 冒烟不读本机 12.6GB 权重：模型路径指向 staging 空目录（壳默认行为即如此）
    foreach ($k in @('LAYERED_LAYERDIFF_PATH', 'LAYERED_MARIGOLD_PATH')) {
        if (Test-Path Env:$k) { Remove-Item "Env:$k" }
    }

    $shellLog = Join-Path $smokeDir 'logs\layered-compact-shell.log'
    $process = Start-Process -FilePath $stagedShell -WorkingDirectory $stagingDir -PassThru
    $deadline = (Get-Date).AddSeconds(150)
    $readyLine = $null
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Milliseconds 500
        if (Test-Path -LiteralPath $shellLog) {
            $readyLine = (Get-Content -LiteralPath $shellLog -Raw -Encoding UTF8 -ErrorAction SilentlyContinue |
                Select-String -Pattern 'Python 服务就绪，端口=(\d+)' | Select-Object -First 1)
            if ($readyLine) { break }
        }
        if ($process.HasExited) { throw "壳提前退出（ExitCode=$($process.ExitCode)），日志：$shellLog" }
    }
    if (-not $readyLine) { throw "150s 内未见「Python 服务就绪」日志：$shellLog" }
    $port = [int]$readyLine.Matches[0].Groups[1].Value

    $health = Invoke-RestMethod -Uri "http://127.0.0.1:$port/api/health" -TimeoutSec 10
    if ($health.version -ne $Version) { throw "staging /api/health 版本 $($health.version) != $Version" }
    if ($health.workspace -ne (Join-Path $smokeDir 'workspace')) {
        throw "staging 工作区未采纳 LAYERED_WORKSPACE：$($health.workspace)"
    }
    if ($health.models.seethrough -ne 'NOT_READY') { throw "staging seethrough 状态应为 NOT_READY：$($health.models.seethrough)" }

    $models = Invoke-RestMethod -Uri "http://127.0.0.1:$port/api/models" -TimeoutSec 10
    $core = $models.models | Where-Object { $_.id -eq 'seethrough' }
    if (-not $core) { throw 'staging /api/models 缺少 seethrough 条目' }
    if ($core.state -ne 'NOT_READY') { throw "staging /api/models seethrough 状态异常：$($core.state)" }
    $missingItems = @($core.missing | ForEach-Object { $_.item })
    foreach ($expected in @('weights.layerdiff', 'weights.marigold')) {
        if ($missingItems -notcontains $expected) { throw "缺失清单缺 $expected：$($missingItems -join ',')" }
    }
    if (-not $core.repo_dir -or -not (Test-Path -LiteralPath $core.repo_dir)) { throw "repo_dir 不存在：$($core.repo_dir)" }
    if ($core.python -ne (Join-Path $stagingDir 'app\external\see-through\.venv\Scripts\python.exe')) {
        throw "LAYERED_SEETHROUGH_PYTHON 未指向随包 venv：$($core.python)"
    }
    if ($missingItems -contains 'official_repo') { throw 'staging 官方仓库未被识别（应随包）' }

    $pythonLog = Get-ChildItem -LiteralPath (Join-Path $smokeDir 'logs') -Filter 'desktop_python_*.log' |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if (-not $pythonLog) { throw '未生成 desktop_python_*.log' }
    $anchor = Select-String -LiteralPath $pythonLog.FullName -Pattern '监听端口: (\d+)' -Encoding UTF8 | Select-Object -First 1
    if (-not $anchor -or [int]$anchor.Matches[0].Groups[1].Value -ne $port) {
        throw "端口日志锚点不一致：shell=$port，python日志=$($anchor.Line)"
    }

    Write-Host "    · 端口 $port；/api/health version=$Version；seethrough=NOT_READY；缺失 $($missingItems -join ',')"
    Write-Host "    · shell 日志：$shellLog"
    Write-Host "    · python 日志：$($pythonLog.FullName)"

    Invoke-Native -Exe 'taskkill' -Arguments @('/PID', "$($process.Id)") | Out-Null
    $graceDeadline = (Get-Date).AddSeconds(20)
    while (-not $process.HasExited -and (Get-Date) -lt $graceDeadline) { Start-Sleep -Milliseconds 500 }
    if (-not $process.HasExited) {
        Write-Warning '壳未在 20s 内退出，强制杀进程树'
        Invoke-Native -Exe 'taskkill' -Arguments @('/PID', "$($process.Id)", '/T', '/F') | Out-Null
    }
    Start-Sleep -Seconds 1

    $orphans = @(Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -like "*$stagingDir*desktop_launch.py*" })
    if ($orphans.Count -gt 0) { throw "退出后仍有 $($orphans.Count) 个孤儿 python 进程" }
    $exitLog = Select-String -LiteralPath $shellLog -Pattern 'Python 进程树已停止|Layered-Compact 壳已退出' -Encoding UTF8 -ErrorAction SilentlyContinue
    if (-not $exitLog) { Write-Warning '壳日志未出现退出清理锚点（可能被强制终止）' }
    Write-Host '    · 退出后无孤儿 python 进程'
    Remove-Item Env:LAYERED_LOG_DIR, Env:LAYERED_WORKSPACE, Env:LAYERED_STARTUP_TIMEOUT_SECS, Env:PYTHONDONTWRITEBYTECODE -ErrorAction SilentlyContinue
}

# ------------------------------------------------ 包前缓存零容忍 ----
# 冒烟直启会在 staging\app 写端口文件（desktop_launch 启动写、正常退出清）；taskkill 收尾等异常路径
# 会残留，属运行态产物而非 HEAD 源码。打包前清理，避免安装包携带构建机的历史端口号。
$portFile = Join-Path $stagingDir 'app\.server_port'
if (Test-Path -LiteralPath $portFile) { Remove-Item -LiteralPath $portFile -Force }
if (Test-Path -LiteralPath $portFile) { throw 'staging 仍含 .server_port（运行态产物不得入包）' }
$cacheDirs = @(Get-ChildItem -LiteralPath $stagingDir -Recurse -Directory -Filter '__pycache__' -ErrorAction SilentlyContinue)
foreach ($d in $cacheDirs) { Remove-Item -LiteralPath $d.FullName -Recurse -Force }
Get-ChildItem -LiteralPath $stagingDir -Recurse -File -Filter '*.pyc' -ErrorAction SilentlyContinue | Remove-Item -Force -ErrorAction SilentlyContinue
$leftCaches = @(Get-ChildItem -LiteralPath $stagingDir -Recurse -Directory -Filter '__pycache__' -ErrorAction SilentlyContinue)
$leftPyc = @(Get-ChildItem -LiteralPath $stagingDir -Recurse -File -Filter '*.pyc' -ErrorAction SilentlyContinue)
if ($leftCaches.Count -gt 0 -or $leftPyc.Count -gt 0) {
    throw "打包前 staging 仍含字节码缓存：__pycache__=$($leftCaches.Count)，pyc=$($leftPyc.Count)"
}

# --------------------------------------------------------- 数据分卷 ----
Write-Step '[打包] 7z 数据分卷（只含 staging\app）'
$sevenZip = (Get-Command 7z -ErrorAction SilentlyContinue).Source
if (-not $sevenZip) {
    foreach ($c in @('C:\Program Files\7-Zip\7z.exe', 'C:\Program Files (x86)\7-Zip\7z.exe')) {
        if (Test-Path -LiteralPath $c) { $sevenZip = $c; break }
    }
}
if (-not $sevenZip) { throw '未找到 7z.exe' }
$maxBytes = Convert-ToBytes $MaxPartBytes
if ($maxBytes -gt 1900MB) { throw "单卷上限不得超过 1900MB（当前 $MaxPartBytes）" }

$archiveBase = Join-Path $distDir 'Layered-Compact-Data.7z'
$stale = @(Get-ChildItem -LiteralPath $distDir -Filter 'Layered-Compact-Data.7z.*' -File -ErrorAction SilentlyContinue)
foreach ($f in $stale) { Remove-Item -LiteralPath $f.FullName -Force }
Push-Location $stagingDir
try {
    $packRun = Invoke-Native -Exe $sevenZip -Arguments @('a', '-t7z', "-mx=$Level", "-v${maxBytes}b", $archiveBase, 'app', '-bso0', '-bsp0')
    if ($packRun.Code -ne 0) { throw ("7z 打包失败（$($packRun.Code)）：" + ($packRun.Output -join "`n")) }
} finally {
    Pop-Location
}
$volumes = @(Get-ChildItem -LiteralPath $distDir -Filter 'Layered-Compact-Data.7z.*' -File | Sort-Object Name)
if ($volumes.Count -eq 0) { throw '未生成任何数据分卷' }
$firstVolume = $volumes[0].FullName
$testRun = Invoke-Native -Exe $sevenZip -Arguments @('t', $firstVolume, '-bso0', '-bsp0')
$out = $testRun.Output
if ($testRun.Code -ne 0) { throw ("7z t 回读失败（$($testRun.Code)）：" + ($out -join "`n")) }
foreach ($v in $volumes) {
    if ($v.Length -gt 1900MB) { throw "分卷 $($v.Name) 超过 1900MB" }
    Write-Host ("    · {0} {1}" -f $v.Name, (Format-Size $v.Length))
}
Write-Host '    · 7z t 回读通过'
$listRun = Invoke-Native -Exe $sevenZip -Arguments @('l', $firstVolume, '-bso0', '-bsp0')
$cacheList = $listRun.Output
if ($listRun.Code -ne 0) { throw "7z l 失败（$($listRun.Code)）" }
$cacheHits = @($cacheList | Select-String -Pattern '__pycache__|\.pyc$|\.server_port$')
if ($cacheHits.Count -gt 0) { throw "数据卷含字节码缓存/运行态端口文件 $($cacheHits.Count) 项，拒绝出包" }
Write-Host '    · 数据卷无 __pycache__/*.pyc/.server_port'

# ------------------------------------------------------------ NSIS ----
$setupExe = Join-Path $distDir "Layered-Compact-Setup-v$Version.exe"
if ($SkipInstaller) {
    Write-Warning '跳过 NSIS 安装器（-SkipInstaller）'
} else {
    Write-Step '[打包] NSIS 当前用户安装器'
    $sevenZipStandalone = Find-Standalone7za $SevenZipStandalone
    if ((Split-Path -Leaf $sevenZipStandalone) -ne '7za.exe') {
        throw "内嵌解压器必须是独立版 7za.exe：$sevenZipStandalone"
    }
    $makensis = (Get-Command makensis -ErrorAction SilentlyContinue).Source
    if (-not $makensis) { throw '未找到 makensis（NSIS 3.x）' }
    $icon = Join-Path $Root 'desktop\src-tauri\icons\icon.ico'
    if (-not (Test-Path -LiteralPath $icon)) { throw "缺少图标：$icon" }
    $nsi = Join-Path $PSScriptRoot 'installer\setup.nsi'
    if (-not (Test-Path -LiteralPath $nsi)) { throw "缺少 $nsi" }

    $estimatedKb = [int]($stagingStats.Bytes / 1024)
    $nsisArgs = @(
        "/DAPP_VERSION=$Version",
        "/DSRC_DIR=$stagingDir",
        "/DOUT_DIR=$distDir",
        "/DSRC_DATA_DIR=$distDir",
        "/DVOLUME_COUNT=$($volumes.Count)",
        "/DSRC_SHELL=$stagedShell",
        "/DSRC_7ZA=$sevenZipStandalone",
        "/DAPP_ICON=$icon",
        "/DESTIMATED_SIZE_KB=$estimatedKb",
        "/DPYVENV_VERSION=$pythonVersion",
        $nsi
    )
    $nsisRun = Invoke-Native -Exe $makensis -Arguments $nsisArgs
    $out = $nsisRun.Output
    $out | Tee-Object -FilePath (Join-Path $logDir 'makensis.log') | Out-Null
    if ($nsisRun.Code -ne 0) { throw ("makensis 失败（$($nsisRun.Code)），日志：$logDir\makensis.log`n" + (($out | Select-Object -Last 15) -join "`n")) }
    if (-not (Test-Path -LiteralPath $setupExe)) { throw "未生成安装器：$setupExe" }
    $setupVersion = (Get-Item -LiteralPath $setupExe).VersionInfo.ProductVersion
    if ($setupVersion -ne $Version) { throw "安装器 ProductVersion=$setupVersion != $Version" }
    Write-Host ("    · {0} / {1} / ProductVersion {2}" -f (Split-Path -Leaf $setupExe), (Format-Size (Get-Item $setupExe).Length), $setupVersion)
    Write-Host ("    · 数据分卷 $($volumes.Count) 个（安装器运行时从同目录读取）")
}

# ------------------------------------------------- SHA256 / 清单 ----
Write-Step '[产出] SHA256SUMS 与 upload-list.json'
$artifacts = @()
if (Test-Path -LiteralPath $setupExe) {
    $artifacts += Get-Item -LiteralPath $setupExe
}
$artifacts += $volumes
$sumLines = @()
$upload = @()
foreach ($file in $artifacts) {
    $hash = (Get-FileHash -LiteralPath $file.FullName -Algorithm SHA256).Hash.ToLower()
    $sumLines += "$hash  $($file.Name)"
    $upload += [pscustomobject]@{ file = $file.Name; bytes = $file.Length; sha256 = $hash }
}
# Git Bash `sha256sum -c` 要求 LF 行尾
[System.IO.File]::WriteAllText((Join-Path $distDir 'SHA256SUMS'), (($sumLines -join "`n") + "`n"), [System.Text.Encoding]::ASCII)
# 显式无 BOM 写入（Windows PowerShell 5.1 的 Set-Content -Encoding utf8 会写 BOM，pwsh 7 不写）。
$uploadJson = ($upload | ConvertTo-Json -Depth 4)
[System.IO.File]::WriteAllText((Join-Path $distDir 'upload-list.json'), ($uploadJson + "`n"), (New-Object System.Text.UTF8Encoding($false)))
$upload | Format-Table -AutoSize | Out-String -Width 200 | Write-Host

if (-not $KeepStaging) { Write-Host '    · staging 保留在 D 盘审计（可用 -KeepStaging 显式声明）' }

Write-Host ''
Write-Host ("[完成] v{0} 产物目录：{1}" -f $Version, $distDir) -ForegroundColor Green
Get-ChildItem -LiteralPath $distDir | Select-Object Name, Length | Format-Table -AutoSize | Out-String -Width 120 | Write-Host

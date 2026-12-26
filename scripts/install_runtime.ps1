# LAY-03: one-click runtime install / preflight for Layered-Compact.
param(
    [switch]$CheckOnly,
    [switch]$Vram
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot

$pythonCmd = $null
foreach ($candidate in @(".venv\Scripts\python.exe", "python")) {
    $path = Join-Path $root $candidate
    if (Test-Path -LiteralPath $path) { $pythonCmd = $path; break }
    if (-not $candidate.Contains("\") -and (Get-Command $candidate -ErrorAction SilentlyContinue)) {
        $pythonCmd = (Get-Command $candidate).Source; break
    }
}
if (-not $pythonCmd) { Write-Error "未找到 Python；需要 3.10-3.12"; exit 1 }

$version = & $pythonCmd -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')"
$okVersion = & $pythonCmd -c "import sys; print(int((3,10) <= sys.version_info[:2] < (3,13)))"
if ($okVersion -ne "1") { Write-Error "Python $version 不在 3.10-3.12 范围"; exit 1 }

if (-not $CheckOnly) {
    if (-not (Test-Path -LiteralPath (Join-Path $root ".venv"))) {
        & $pythonCmd -m venv (Join-Path $root ".venv")
        $pythonCmd = Join-Path $root ".venv\Scripts\python.exe"
    }
    & $pythonCmd -m pip install --disable-pip-version-check -r (Join-Path $root "requirements.lock")
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

& $pythonCmd (Join-Path $root "scripts\runtime_preflight.py") $(if ($Vram) { "--vram" })
exit $LASTEXITCODE

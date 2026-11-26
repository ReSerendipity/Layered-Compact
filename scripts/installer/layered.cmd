@echo off
REM ============================================================================
REM  layered.cmd - CLI launcher for the Layered-Compact desktop installer
REM ============================================================================
REM  Installed to <InstallDir>\layered.cmd by setup.nsi and registered on the
REM  current user's PATH, so `layered ...` works in any terminal (and for AI
REM  agents that shell out). It runs the bundled cli.py with the in-app venv
REM  interpreter, NOT the system Python.
REM
REM  Layout after install (data volume is staging\app extracted to <InstallDir>):
REM    <InstallDir>\app\.venv\Scripts\python.exe        (main application venv)
REM    <InstallDir>\app\app\integrated_app\cli.py       (CLI source; app/app 2-level)
REM    <InstallDir>\app\external\see-through\.venv\Scripts\python.exe  (engine venv)
REM    <InstallDir>\app\models\seethrough\*             (user-supplied weights)
REM
REM  Keep this file ASCII-only: .cmd is parsed under the active code page.
REM ============================================================================
setlocal EnableExtensions

set "APPROOT=%~dp0app"
set "PYEXE=%APPROOT%\.venv\Scripts\python.exe"
set "CLIPY=%APPROOT%\app\integrated_app\cli.py"

if not exist "%PYEXE%" (
    echo [layered] ERROR: bundled venv interpreter not found: %PYEXE% >&2
    echo [layered] The desktop installer may be incomplete; reinstall Layered-Compact. >&2
    exit /b 3
)
if not exist "%CLIPY%" (
    echo [layered] ERROR: CLI entry not found: %CLIPY% >&2
    exit /b 3
)

REM --- Environment: align with scripts/desktop_launch.py + Rust layered_env_pairs.
REM     Only set when the caller has not overridden the variable. ---
set "PYTHONNOUSERSITE=1"
set "PYTHONUNBUFFERED=1"
set "PYTHONDONTWRITEBYTECODE=1"
set "HF_HUB_OFFLINE=1"
set "MODELSCOPE_OFFLINE=1"
if not defined LAYERED_SEETHROUGH_HOME set "LAYERED_SEETHROUGH_HOME=%APPROOT%\external\see-through"
if not defined LAYERED_SEETHROUGH_PYTHON set "LAYERED_SEETHROUGH_PYTHON=%APPROOT%\external\see-through\.venv\Scripts\python.exe"
if not defined LAYERED_LAYERDIFF_PATH set "LAYERED_LAYERDIFF_PATH=%APPROOT%\models\seethrough\layerdiff3d"
if not defined LAYERED_MARIGOLD_PATH set "LAYERED_MARIGOLD_PATH=%APPROOT%\models\seethrough\marigold"
if not defined LAYERED_SAM_BODY_PATH set "LAYERED_SAM_BODY_PATH=%APPROOT%\models\seethrough\sam_body"
if not defined LAYERED_NF4_LAYERDIFF_PATH set "LAYERED_NF4_LAYERDIFF_PATH=%APPROOT%\models\seethrough\layerdiff3d_nf4"
if not defined LAYERED_NF4_MARIGOLD_PATH set "LAYERED_NF4_MARIGOLD_PATH=%APPROOT%\models\seethrough\marigold_nf4"
if not defined LAYERED_WORKSPACE set "LAYERED_WORKSPACE=%LOCALAPPDATA%\Layered-Compact\workspace"
if not defined TORCH_HOME set "TORCH_HOME=%APPROOT%\.cache\torch"
if not defined XDG_CACHE_HOME set "XDG_CACHE_HOME=%APPROOT%\.cache"

"%PYEXE%" "%CLIPY%" %*
exit /b %ERRORLEVEL%

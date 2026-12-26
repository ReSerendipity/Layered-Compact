; Layered-Compact 桌面版 NSIS 当前用户安装器
; 编译：makensis /DAPP_VERSION=... /DSRC_DIR=... /DOUT_DIR=... /DSRC_DATA_DIR=... /DVOLUME_COUNT=... /DSRC_SHELL=... /DSRC_7ZA=... /DAPP_ICON=... /DESTIMATED_SIZE_KB=... /DPYVENV_VERSION=... setup.nsi
; 必须用 UTF-8 BOM 保存（含中文 DetailPrint / MessageBox）。
Unicode true
!include "MUI2.nsh"
!include "LogicLib.nsh"
!include "StrFunc.nsh"
; CLI global command: PATH add/remove needs string search/replace. StrFunc's
; uninstall variants must be Using'd separately from the install variants.
${Using:StrFunc} StrStr
${Using:StrFunc} UnStrStr
${Using:StrFunc} UnStrRep

!define APP_NAME "Layered-Compact"
!define APP_DISPLAY_NAME "Layered-Compact 图层拆分工作台"
!define APP_EXE "Layered-Compact.exe"
!define UNINST_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\Layered-Compact"
!define APP_REG_KEY "Software\Layered-Compact"
!define USER_DATA_DIR "$LOCALAPPDATA\Layered-Compact"
!define DATA_PREFIX "Layered-Compact-Data.7z"
!define MODEL_DIR "$INSTDIR\app\models"
!define UPDATE_RESULT "$LOCALAPPDATA\Layered-Compact\updates\${APP_VERSION}\installer-result-${APP_VERSION}.json"

!macro WriteFamilyUpdateResult SUCCESS MESSAGE
  CreateDirectory "$LOCALAPPDATA\Layered-Compact\updates\${APP_VERSION}"
  FileOpen $9 "${UPDATE_RESULT}" w
  FileWrite $9 '{"success":${SUCCESS},"message":"${MESSAGE}","version":"${APP_VERSION}"}'
  FileClose $9
!macroend

!ifndef APP_VERSION
  !define APP_VERSION "0.1.0"
!endif
!ifndef OUT_DIR
  !define OUT_DIR "."
!endif
!ifndef SRC_DIR
  !define SRC_DIR "..\..\dist\desktop-staging"
!endif
!ifndef SRC_DATA_DIR
  !define SRC_DATA_DIR "."
!endif
!ifndef VOLUME_COUNT
  !define VOLUME_COUNT 1
!endif
!ifndef SRC_SHELL
  !error "缺少 -DSRC_SHELL=<Layered-Compact.exe 路径>"
!endif
!ifndef SRC_7ZA
  !define SRC_7ZA "7za.exe"
!endif
!ifndef APP_ICON
  !define APP_ICON "..\..\desktop\src-tauri\icons\icon.ico"
!endif
!ifndef ESTIMATED_SIZE_KB
  !define ESTIMATED_SIZE_KB 600000
!endif
!ifndef PYVENV_VERSION
  !define PYVENV_VERSION "3.12.10"
!endif

Name "${APP_DISPLAY_NAME}"
OutFile "${OUT_DIR}\${APP_NAME}-Setup-v${APP_VERSION}.exe"
InstallDir "$LOCALAPPDATA\Programs\${APP_NAME}"
InstallDirRegKey HKCU "${APP_REG_KEY}" "InstallDir"
RequestExecutionLevel user
SetCompressor lzma
CRCCheck on
BrandingText "${APP_NAME}"

Var TOOLSDIR
Var KEEP_DATA
Var VOL_INDEX
Var VOL_TOTAL
Var VOL_NAME

; ---------- CLI 全局命令：把 $INSTDIR 追加到当前用户 PATH（幂等）----------
; 无参数：直接使用 $INSTDIR。函数内部 $0/$1/$2/$3 自行压栈保存。
; 只在 PATH 中不存在该条目时追加，避免重复安装/升级产生重复项。
Function AddToUserPath
  Push $0
  Push $1
  Push $2
  Push $3
  ReadRegStr $1 HKCU "Environment" "Path"
  ${StrStr} $2 "$1" "$INSTDIR"
  ${If} $2 == ""
    ${If} $1 == ""
      StrCpy $1 "$INSTDIR"
    ${Else}
      StrCpy $3 "$1" 1 -1
      ${If} $3 == ";"
        StrCpy $1 "$1$INSTDIR"
      ${Else}
        StrCpy $1 "$1;$INSTDIR"
      ${EndIf}
    ${EndIf}
    WriteRegExpandStr HKCU "Environment" "Path" "$1"
    SendMessage ${HWND_BROADCAST} ${WM_WININICHANGE} 0 "STR:Environment" /TIMEOUT=5000
    DetailPrint "已将 CLI 命令目录加入当前用户 PATH: $INSTDIR"
  ${Else}
    DetailPrint "CLI 命令目录已在当前用户 PATH 中，跳过"
  ${EndIf}
  Pop $3
  Pop $2
  Pop $1
  Pop $0
FunctionEnd

; ---------- 卸载：从当前用户 PATH 精确移除 $INSTDIR 条目 ----------
Function un.RemoveFromUserPath
  Push $0
  Push $1
  Push $2
  Push $3
  ReadRegStr $1 HKCU "Environment" "Path"
  ${UnStrStr} $2 "$1" "$INSTDIR"
  ${IfNot} $2 == ""
    ${UnStrRep} $1 "$1" ";$INSTDIR" ""
    ${UnStrRep} $1 "$1" "$INSTDIR;" ""
    ${UnStrRep} $1 "$1" "$INSTDIR" ""
    ${UnStrRep} $1 "$1" ";;" ";"
    ${UnStrRep} $1 "$1" ";;" ";"
    StrCpy $3 "$1" 1
    ${If} $3 == ";"
      StrCpy $1 "$1" "" 1
    ${EndIf}
    StrCpy $3 "$1" 1 -1
    ${If} $3 == ";"
      StrCpy $1 "$1" -1
    ${EndIf}
    WriteRegExpandStr HKCU "Environment" "Path" "$1"
    SendMessage ${HWND_BROADCAST} ${WM_WININICHANGE} 0 "STR:Environment" /TIMEOUT=5000
    DetailPrint "已从当前用户 PATH 移除 CLI 命令目录: $INSTDIR"
  ${EndIf}
  Pop $3
  Pop $2
  Pop $1
  Pop $0
FunctionEnd

; ---------- 终止运行中的壳与 Python 子进程 ----------
!macro KillRunning
  DetailPrint "检测到 ${APP_NAME} 可能正在运行，正在终止..."
  nsExec::ExecToLog 'taskkill /f /im ${APP_EXE} /T'
  Pop $0
  Sleep 1500
!macroend

; ---------- MUI 页面 ----------
!define MUI_ABORTWARNING
!define MUI_ICON "${APP_ICON}"
!define MUI_UNICON "${APP_ICON}"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_LICENSE "${SRC_DIR}\app\LICENSE"
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_RUN "$INSTDIR\${APP_EXE}"
!define MUI_FINISHPAGE_RUN_TEXT "立即运行 ${APP_DISPLAY_NAME}"
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "SimpChinese"

; ---------- 安装 ----------
Section "${APP_DISPLAY_NAME}" SEC_APP
  SetShellVarContext current
  StrCpy $TOOLSDIR "$TEMP\layered-compact-installer"
  RMDir /r "$TOOLSDIR"
  CreateDirectory "$TOOLSDIR"

  !insertmacro KillRunning

  ; 数据卷与安装器同目录分发：逐个存在性校验（静默安装不弹窗，直接 Abort）
  StrCpy $VOL_TOTAL ${VOLUME_COUNT}
  StrCpy $VOL_INDEX 1
  ${DoWhile} $VOL_INDEX <= $VOL_TOTAL
    IntFmt $VOL_NAME "%03d" $VOL_INDEX
    ${IfNot} ${FileExists} "$EXEDIR\${DATA_PREFIX}.$VOL_NAME"
      DetailPrint "缺少数据卷：$EXEDIR\${DATA_PREFIX}.$VOL_NAME"
      ${IfNot} ${Silent}
        MessageBox MB_ICONSTOP "缺少数据卷 ${DATA_PREFIX}.$VOL_NAME。$\r$\n请把安装器与全部分卷（${DATA_PREFIX}.001..）放在同一目录后重试。"
      ${EndIf}
      !insertmacro WriteFamilyUpdateResult "false" "missing data volume"
      Abort
    ${EndIf}
    IntOp $VOL_INDEX $VOL_INDEX + 1
  ${Loop}

  SetOutPath "$TOOLSDIR"
  File /oname=7za.exe "${SRC_7ZA}"

  CreateDirectory "$INSTDIR"
  DetailPrint "正在解压应用、Python 运行时与 See-Through 推理环境（约 5GB，视磁盘速度需数分钟）..."
  ExecWait '"$TOOLSDIR\7za.exe" x "$EXEDIR\${DATA_PREFIX}.001" -o"$INSTDIR" -y -bso0 -bsp0' $0
  Delete "$TOOLSDIR\7za.exe"
  ${If} $0 != 0
    ${IfNot} ${Silent}
      MessageBox MB_ICONSTOP "数据解压失败（7z 错误码 $0）。请检查磁盘空间与分卷完整性（SHA256SUMS）。"
    ${EndIf}
    !insertmacro WriteFamilyUpdateResult "false" "7z extraction failed"
    Abort
  ${EndIf}

  ; 壳 exe（数据卷只含 app/，不含壳）
  SetOutPath "$INSTDIR"
  File /oname=${APP_EXE} "${SRC_SHELL}"
  ${IfNot} ${FileExists} "$INSTDIR\${APP_EXE}"
    ${IfNot} ${Silent}
      MessageBox MB_ICONSTOP "安装异常：未找到 ${APP_EXE}。"
    ${EndIf}
    !insertmacro WriteFamilyUpdateResult "false" "shell exe missing"
    Abort
  ${EndIf}

  ; 重写两个 venv 的 pyvenv.cfg：home 必须是安装后的绝对路径（staging 期路径不可迁移）
  FileOpen $9 "$INSTDIR\app\.venv\pyvenv.cfg" w
  FileWrite $9 "home = $INSTDIR\app\runtime$\r$\n"
  FileWrite $9 "include-system-site-packages = false$\r$\n"
  FileWrite $9 "version = ${PYVENV_VERSION}$\r$\n"
  FileClose $9
  FileOpen $9 "$INSTDIR\app\external\see-through\.venv\pyvenv.cfg" w
  FileWrite $9 "home = $INSTDIR\app\runtime$\r$\n"
  FileWrite $9 "include-system-site-packages = false$\r$\n"
  FileWrite $9 "version = ${PYVENV_VERSION}$\r$\n"
  FileClose $9

  ; 7z 不保留空目录：模型与用户数据目录安装期补建
  CreateDirectory "${MODEL_DIR}\seethrough"
  CreateDirectory "${MODEL_DIR}\seethrough\layerdiff3d"
  CreateDirectory "${MODEL_DIR}\seethrough\marigold"
  CreateDirectory "${MODEL_DIR}\seethrough\sam_body"
  CreateDirectory "${MODEL_DIR}\seethrough\layerdiff3d_nf4"
  CreateDirectory "${MODEL_DIR}\seethrough\marigold_nf4"

  CreateDirectory "${USER_DATA_DIR}"
  CreateDirectory "${USER_DATA_DIR}\workspace"
  CreateDirectory "${USER_DATA_DIR}\logs"

  ; ---------- CLI 全局命令：内嵌 shim + 注册当前用户 PATH ----------
  ; shim 放在安装根目录（PATH 加入的是这一层），运行时再定位 app\.venv。
  SetOutPath "$INSTDIR"
  File "layered.cmd"
  Call AddToUserPath

  ; 快捷方式（桌面 + 开始菜单，固定文件夹名以便静默安装/卸载一致）
  CreateDirectory "$SMPROGRAMS\${APP_NAME}"
  CreateShortcut "$SMPROGRAMS\${APP_NAME}\${APP_DISPLAY_NAME}.lnk" "$INSTDIR\${APP_EXE}"
  CreateShortcut "$SMPROGRAMS\${APP_NAME}\${APP_DISPLAY_NAME} CLI.lnk" "$SYSDIR\cmd.exe" '/k "$INSTDIR\layered.cmd" --help'
  CreateShortcut "$DESKTOP\${APP_DISPLAY_NAME}.lnk" "$INSTDIR\${APP_EXE}"

  ; HKCU 注册
  WriteRegStr HKCU "${APP_REG_KEY}" "InstallDir" "$INSTDIR"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayName" "${APP_DISPLAY_NAME}"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayVersion" "${APP_VERSION}"
  WriteRegStr HKCU "${UNINST_KEY}" "Publisher" "ReSerendipity"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayIcon" "$INSTDIR\${APP_EXE}"
  WriteRegStr HKCU "${UNINST_KEY}" "UninstallString" '"$INSTDIR\uninstall.exe"'
  WriteRegStr HKCU "${UNINST_KEY}" "QuietUninstallString" '"$INSTDIR\uninstall.exe" /S'
  WriteRegStr HKCU "${UNINST_KEY}" "InstallLocation" "$INSTDIR"
  WriteRegDWORD HKCU "${UNINST_KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${UNINST_KEY}" "NoRepair" 1
  WriteRegDWORD HKCU "${UNINST_KEY}" "EstimatedSize" ${ESTIMATED_SIZE_KB}

  WriteUninstaller "$INSTDIR\uninstall.exe"

  ; ---------- 更新路线：自更新第 7 步（安装器自动重启）----------
  ; 应用内更新器下载本安装包后以 `/S /RELAUNCH` 启动；安装完自动拉起主程序，
  ; 实现「退出 → 静默安装 → 自动回来」闭环。普通安装不带该标志，行为不变。
  ; StrFunc 的 StrStr 已在安装段 Using；用 $CMDLINE 检测避免引入额外插件。
  ${StrStr} $0 "$CMDLINE" "/RELAUNCH"
  !insertmacro WriteFamilyUpdateResult "true" "installed"
  ${If} $0 != ""
    DetailPrint "更新安装完成，正在重新启动 ${APP_DISPLAY_NAME}…"
    Exec '"$INSTDIR\${APP_EXE}"'
  ${EndIf}

  RMDir /r "$TOOLSDIR"
SectionEnd

; ---------- 版本信息 ----------
VIProductVersion "${APP_VERSION}.0"
VIAddVersionKey "ProductName" "${APP_DISPLAY_NAME}"
VIAddVersionKey "ProductVersion" "${APP_VERSION}"
VIAddVersionKey "FileDescription" "${APP_DISPLAY_NAME} 安装程序"
VIAddVersionKey "FileVersion" "${APP_VERSION}"
VIAddVersionKey "CompanyName" "ReSerendipity"
VIAddVersionKey "LegalCopyright" "Copyright (C) 2026 ReSerendipity"

; ---------- 卸载 ----------
Section "Uninstall"
  SetShellVarContext current
  !insertmacro KillRunning

  Delete "$DESKTOP\${APP_DISPLAY_NAME}.lnk"
  Delete "$SMPROGRAMS\${APP_NAME}\${APP_DISPLAY_NAME}.lnk"
  Delete "$SMPROGRAMS\${APP_NAME}\${APP_DISPLAY_NAME} CLI.lnk"
  RMDir "$SMPROGRAMS\${APP_NAME}"

  ; CLI 全局命令：先移除 PATH 条目，再删 shim（删注册表键前处理）
  Call un.RemoveFromUserPath
  Delete "$INSTDIR\layered.cmd"

  DeleteRegKey HKCU "${APP_REG_KEY}"
  DeleteRegKey HKCU "${UNINST_KEY}"

  ; 保留用户数据：静默卸载默认保留（/SD IDYES），交互卸载默认答「是」
  StrCpy $KEEP_DATA "1"
  MessageBox MB_YESNO|MB_ICONQUESTION|MB_DEFBUTTON1 \
    "是否保留用户数据（工作区、日志与安装目录下的模型权重）？$\r$\n选择「是」保留；选择「否」删除 ${USER_DATA_DIR} 与 ${MODEL_DIR}（模型权重将一并删除）。" \
    /SD IDYES IDYES layered_keep_data
  StrCpy $KEEP_DATA "0"
  layered_keep_data:

  ; 先删程序（代码 / venv / runtime / 官方仓库 / 文档 / 壳 / 卸载器），模型目录只做空目录回收
  ; 运行态端口文件（desktop_launch 启动写、被 /T /F 杀掉时不会自清）必须显式删除，
  ; 否则隐藏文件会让 $INSTDIR\app 永远非空，空安装目录无法整体回收。
  Delete "$INSTDIR\app\.server_port"
  RMDir /r "$INSTDIR\app\app"
  RMDir /r "$INSTDIR\app\.venv"
  RMDir /r "$INSTDIR\app\external"
  RMDir /r "$INSTDIR\app\runtime"
  RMDir /r "$INSTDIR\app\config"
  RMDir /r "$INSTDIR\app\docs"
  RMDir /r "$INSTDIR\app\scripts"
  Delete "$INSTDIR\app\LICENSE"
  Delete "$INSTDIR\app\NOTICE"
  Delete "$INSTDIR\app\*.md"
  Delete "$INSTDIR\app\*.txt"
  Delete "$INSTDIR\app\run_dev.cmd"
  RMDir "$INSTDIR\app\models\seethrough\layerdiff3d"
  RMDir "$INSTDIR\app\models\seethrough\marigold"
  RMDir "$INSTDIR\app\models\seethrough\sam_body"
  RMDir "$INSTDIR\app\models\seethrough\layerdiff3d_nf4"
  RMDir "$INSTDIR\app\models\seethrough\marigold_nf4"
  RMDir "$INSTDIR\app\models\seethrough"
  ; 放置指南属程序文档而非用户数据：先删它，未放权重的机器才能真正回收空安装目录；
  ; 有权重时上层子目录非空，安装目录仍保留（权重绝不被静默删除）。
  Delete "$INSTDIR\app\models\MODEL_SETUP_GUIDE.md"
  RMDir "$INSTDIR\app\models"
  RMDir "$INSTDIR\app"
  Delete "$INSTDIR\${APP_EXE}"
  Delete "$INSTDIR\uninstall.exe"

  ${If} $KEEP_DATA == "0"
    DetailPrint "按用户选择删除用户数据：${USER_DATA_DIR}"
    RMDir /r "${USER_DATA_DIR}"
    RMDir /r "${MODEL_DIR}"
    RMDir /r "$INSTDIR"
  ${Else}
    DetailPrint "已保留用户数据：${USER_DATA_DIR}；模型目录仅在为空时回收"
    ; 非递归删除：只在目录为空时移除，绝不静默删除用户权重
    RMDir "$INSTDIR"
  ${EndIf}

  ; 兜底：仅当安装目录已空（或用户选择全删）时才延迟清理，避免碰到保留的权重
  ${If} $KEEP_DATA == "0"
    nsExec::Exec 'cmd /c ping -n 4 127.0.0.1 >nul & rd /s /q "$INSTDIR"'
    Pop $0
  ${Else}
    nsExec::Exec 'cmd /c ping -n 4 127.0.0.1 >nul & rd /q "$INSTDIR"'
    Pop $0
  ${EndIf}
SectionEnd

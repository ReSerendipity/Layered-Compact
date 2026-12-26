# Layered-Compact 发版档案（RELEASE_PROFILE）

- 版本单一事实源：`config/models.yaml` 的 `project.version`（当前 `0.1.0`），与 `app/config.py:APP_VERSION` 及桌面壳三件套一致，由 `tests/test_desktop_version.py` 守护。
- 平台：Windows x64（Tauri v2 WebView2 + 当前用户 NSIS 安装器）。
- 产品名：`Layered-Compact`（安装显示名「Layered-Compact 图层拆分工作台」）。

## 1. 端口与启动入口

| 项 | 契约 |
| --- | --- |
| 默认开发端口 | `127.0.0.1:8765`（`run_dev.cmd` / `python -m uvicorn app.main:app`） |
| 桌面壳端口 | 动态回环：壳用 `TcpListener::bind("127.0.0.1:0")` 预抓空闲端口，再以 `--host 127.0.0.1 --port N` 传给启动脚本；禁止固定端口 |
| 启动入口 | `desktop` 壳 → `app/scripts/desktop_launch.py` → `uvicorn.run(app.main:app)` |
| 端口日志锚点 | `desktop_launch.py` 首行输出 `监听端口: N`，落 `%LOCALAPPDATA%\Layered-Compact\logs\desktop_python_*.log` |
| 浏览器 | 壳不调用 `webbrowser.open`；WebView 即界面。启动脚本不得打开浏览器 |

## 2. 健康与就绪

- 健康端点：`GET /api/health`，HTTP 200 且 JSON 可解析即视为「服务已启动」；`GET /api/models` 给出每个模型的状态与缺失项。
- 壳侧就绪判据：`/api/models` 中 `seethrough.state == READY`；`ready=false` 时把 `missing[].item` 逐条显示在加载页与工作台 `NOT_READY` 横幅。
- 壳轮询：500ms 间隔、单次 3s 超时、总超时 300s（可用 `LAYERED_STARTUP_TIMEOUT_SECS` 覆盖，仅测试用）；健康端点响应后导航主窗口到 `http://127.0.0.1:<port>/`（无论 READY 与否，工作台自己渲染 NOT_READY 与放置指南）。
- 缺权重：服务照常启动，`/api/models` 与实际 `/api/jobs` 均拒绝真实推理，页面显示权重目录与 `docs/MODELS.md`；绝不伪造推理结果。

## 3. runtime 与模型边界

| 层 | 策略 |
| --- | --- |
| CPython 基座 | 复制本机 `C:\Python312`（3.12.10）为 `app\runtime`，只含 stdlib/DLL，不含 site-packages；**不重新下载**任何 wheel |
| 主应用环境 | `app\.venv`（项目 `.venv` 的 `Scripts` + `Lib\site-packages`），`pyvenv.cfg home` 指向 `app\runtime`，`include-system-site-packages=false` |
| See-Through 环境 | `app\external\see-through\.venv`（官方 venv 的 `Scripts` + `Lib\site-packages`），另从本机 system site-packages **复制** torch 2.11.0+cu128 / torchvision / torchaudio 及缺失顶层依赖（filelock/sympy/networkx/jinja2/fsspec/regex/requests/PyYAML 等），同样 `home=app\runtime`、关闭 system-site-packages |
| 代码 | 仅归档 git 跟踪代码（`git archive HEAD`）+ 官方 See-Through 的 `common/`、`inference/`、`annotators/` 与 requirements/LICENSE；排除 `.venv`（另行打包）、`training/`、`ui/`、缓存、日志 |
| 模型权重 | `models/seethrough/*`（LayerDiff 3D 9.5GB、Marigold 3.1GB、SAM 1.3GB、NF4 预量化）**不入库、不入包**；staging 内权重类扩展名（`.safetensors/.ckpt/.onnx/.bin/.pt/.pth`）零命中 |
| 权重默认路径 | 安装目录内 `app\models\seethrough\{layerdiff3d,marigold,sam_body,layerdiff3d_nf4,marigold_nf4}`；壳启动前注入 `LAYERED_LAYERDIFF_PATH` 等（外部同名环境变量优先） |
| 官方仓库/解释器 | 壳启动前注入 `LAYERED_SEETHROUGH_HOME=<app>\external\see-through`、`LAYERED_SEETHROUGH_PYTHON=<app>\external\see-through\.venv\Scripts\python.exe` |
| 用户数据 | `LAYERED_WORKSPACE=%LOCALAPPDATA%\Layered-Compact\workspace`（上传/任务/产物）；壳日志 `%LOCALAPPDATA%\Layered-Compact\logs`；两者均不写安装目录（安装目录只写模型权重，由用户放置） |
| 字节码 | 壳注入 `PYTHONDONTWRITEBYTECODE=1`，安装目录不产生 `__pycache__` |

模型放置指南：安装目录 `app\models\MODEL_SETUP_GUIDE.md` 与 `app\docs\MODELS.md`（官方下载地址、许可、显存档位）。

## 4. staging / 安装 / 卸载契约

### staging（`scripts/assemble_desktop_staging.ps1`）

```
<staging>/
├─ Layered-Compact.exe          # cargo build --release 产物（不入数据卷）
├─ staging-manifest.json        # 版本 / git HEAD / 体积 / 权重策略
└─ app/                         # 应用根（数据卷内容）
   ├─ app/ config/ docs/ scripts/desktop_launch.py
   ├─ external/see-through/     # common + inference + annotators（无 training/ui）
   │  └─ .venv/                 # 官方推理环境（含 torch）
   ├─ .venv/                    # 主应用环境
   ├─ runtime/                  # CPython 基座
   └─ models/                   # 空目录 + MODEL_SETUP_GUIDE.md
```

- staging 根即「安装根」：壳 `resolve_app_dir()` 认 `<exe_dir>\app\scripts\desktop_launch.py`；后端模块 `ROOT` 亦为 `app/` 这一级。
- 归档命令：默认 `git archive HEAD` + Windows `System32\tar.exe` 解包；`-SourceMode WorkingTree` 仅供开发自检（提交后产物与 HEAD 逐文件一致）。
- 禁止归档：`models/` 内任何权重、`workspace/`、`results/`、`.pytest_cache`、`__pycache__`、`*.pyc`、日志、`.git`。

### 安装（`scripts/installer/setup.nsi`）

- MUI2、`RequestExecutionLevel user`、`InstallDir "$LOCALAPPDATA\Programs\Layered-Compact"`，无需管理员。
- 安装器**不内嵌分卷**（避免 NSIS 2GB 上限）：运行期从同目录读取 `Layered-Compact-Data.7z.001..NNN`，逐个存在性校验后调用独立 `7za.exe` 解压到 `$INSTDIR`，失败即 Abort。
- 解压后重写 `app\.venv\pyvenv.cfg` 与 `app\external\see-through\.venv\pyvenv.cfg` 的 `home` 为 `$INSTDIR\app\runtime`（staging 期绝对路径不可迁移）。
- 补建 7z 不保留的空目录：`app\models\seethrough\{layerdiff3d,marigold,sam_body,layerdiff3d_nf4,marigold_nf4}`、`%LOCALAPPDATA%\Layered-Compact\{workspace,logs}`。
- 快捷方式：桌面 + 开始菜单；卸载信息写 `HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall\Layered-Compact`（DisplayName/DisplayVersion/UninstallString/QuietUninstallString/InstallLocation/EstimatedSize/NoModify/NoRepair）。
- 所有 MessageBox 均有 `IfSilent` 守卫：`/S` 静默安装不弹窗、不挂起。

### 卸载

- 静默 `/S`：默认**保留**用户数据（`%LOCALAPPDATA%\Layered-Compact`）与安装目录内 `app\models`（权重只在目录为空时回收，绝不静默删除）。
- 程序部分（`app\app`、`app\.venv`、`app\external`、`app\runtime`、`app\config`、`app\docs`、`app\scripts`、壳 exe、卸载器、快捷方式、注册表）全部删除；安装目录若因保留权重而仍有内容则保留，否则整体移除。
- 交互卸载：询问是否保留用户数据（含模型权重），默认「是」；选择「否」才删除 `%LOCALAPPDATA%\Layered-Compact` 与 `app\models`。

## 5. 产物

| 文件 | 说明 |
| --- | --- |
| `Layered-Compact-Setup-v<version>.exe` | NSIS 当前用户安装器（与分卷同目录运行） |
| `Layered-Compact-Data.7z.001..NNN` | 数据卷（`app/` 全量，单卷 ≤1900MB） |
| `SHA256SUMS` | 覆盖 Setup 与全部分卷（LF 行尾，可 `sha256sum -c`） |
| `upload-list.json` | 待上传清单（文件名/字节/SHA256） |

客户端「检查更新」下载同一套资产（Setup + 全部分卷 + `SHA256SUMS`）到
`%LOCALAPPDATA%\Layered-Compact\updates\<version>`，逐文件校验后以 `/S /RELAUNCH` 安装；
缺卷/断号/缺清单/哈希不符均明确失败，不启动安装器。

构建根：默认 `<仓库根>/build/`，可用 `-BuildRoot` 覆盖；`cargo-target`、`runtime`、`staging`、`dist`、`tmp`、`smoke` 均位于该目录。

## 6. 已知边界

- 安装包不携带模型权重；装后首次启动即使无权重也必须得到 `NOT_READY` 而不是假成功。
- 真实推理需要 NVIDIA 驱动与 10GB 级显存（见 `docs/MODELS.md` §3）；`/api/system/status` 只报告应用进程自身的 torch 状态，安装包内的 See-Through 环境另带 torch。
- 安装/卸载不做联网下载；分卷需与 Setup 同目录。客户端更新器需要联网下载完整资产集
  （Setup + 全部分卷 + `SHA256SUMS`），校验通过后才调用安装器。

## FAM-07/08/09 状态

发布清单/安装包必须带 SSH Ed25519 分离签名（`family-release-2026`，命名空间 `family-release`），更新器验签失败即拒绝。安装由 `family_update.ps1` 备份并轮询健康接口，失败回滚。许可接受记录由内置 `family_licensing.py` 持久化。权威细节见仓库 README 的「发布与更新（FAM-07/08/09）」。

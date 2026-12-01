# ADR：Layered-Compact CLI 适配与更新路线

- 状态：Accepted
- 日期：2026-11-26
- 决策者：执行方 Agent（用户已批准改造，按阶段自主推进）

## 1. 背景与问题

仓库现状是「能跑的 FastAPI Web 服务 + Tauri 桌面壳」，缺三类交付能力：

1. 安装后无全局命令；
2. 无人 / AI agent 可稳定调用的结构化 CLI（无子命令族 / Result 信封 / 双输出 / 退出码语义）；
3. 无更新机制（全仓无 updater / check-update / 增量配置——调研确认为「无路线」而非「两条路线」）。

## 2. 功能盘点（动手前源码复核，非照抄任务书）

### 2.1 API 端点（`app/api.py`，前缀 `/api`，共 20 个）

| 类 | 端点 | CLI 暴露 |
|---|---|---|
| 健康 | `GET /health`, `GET /meta`(main.py) | `system health` |
| 模型 | `GET /models`, `POST /models/{id}/load` | `models list/show`, `model load` |
| 系统 | `POST /system/unload`, `GET /system/status` | `model unload`, `system status/gpu` |
| 上传 | `POST /uploads`, `GET /uploads/{id}/image` | 内部（由 layers submit 调用） |
| 任务 | `POST /jobs`, `GET /jobs`, `GET /jobs/{id}`, `POST /jobs/{id}/cancel` | `jobs submit/list/show/cancel` |
| 图层 | `GET /jobs/{id}/layers`, `PATCH /layers/{lid}`, `PUT /layers/order`, `POST /sort-by-depth`, `GET /layers/{lid}/png` | `layers list/rename/visible/order/sort/png` |
| 合成 | `GET /jobs/{id}/composite.png` | `composite export` |
| 深度 | `GET /jobs/{id}/depth.png` | `depth export` |
| 导出 | `POST /jobs/{id}/export` | `export run` |
| 产物 | `GET /artifacts/{id}` | `artifacts list/get` |

### 2.2 引擎（3 个 + DEMO）

- `seethrough`：核心，子进程调官方 `inference_psd*.py`（bf16 / group_offload / nf4 / blockswap 四档 argv 白名单在 `app/adapters/seethrough.py:MODE_COMMANDS`）；
- `marigold`：辅助深度（读 `_depth.psd`，不独立推理）；
- `qwen_image_layered`：**仅对比，未接入**（`registry.preflight` 明确 `ready=False`）——out of scope；
- `demo`：程序化合成，非真实拆层，产物带 `DEMO_` 前缀 + 水印 + `X-Layered-Demo` 头。

### 2.3 假 CLI 辨识

- `app/main.py` 的 `__main__` 仅起 uvicorn，不是产品 CLI；
- `scripts/{desktop_launch,run_seethrough_real,browser_real,verify_psd_upstream}.py` 是 argparse 开发脚本，无 Result / 双输出 / 退出码语义，不是产品 CLI。

## 3. 决策

### 3.1 命令名：`layered`

`layered` 与 `layered-compact` 二选一，选前者：更短、与 shim 文件名一致、与 Python 包名无冲突。写入 `scripts/installer/layered.cmd` 与 `argparse` prog。

### 3.2 CLI 形态：双模式混合 + HTTP 优先 + 直调兜底

- 默认直调 service layer（同进程构造 `ModelRegistry` + adapters + `JobManager`），行为与 Web 一致；
- 存在常驻服务时（S3：显式 `--server` > `LAYERED_CLI_SERVER` > 端口文件），五类动作 + batch 走 HTTP 复用；
- `--no-remote` 强制直调；6 种降级路径回落直调，行为不退化；
- 所有输出走 `Result{ok,command,data|error,error_code,warnings}` 信封；
  `--json` 做 argv 预提取，任意位置生效；stdout 只承载结果，日志/警告走 stderr。

### 3.3 退出码语义

| 码 | 含义 | 触发 error_code 示例 |
|---|---|---|
| 0 | 成功 | — |
| 1 | 业务错误 | `ENGINE_RUN_FAILED` / `EXPORT_FAILED` / `PSD_VERIFY_FAILED` / `INTERNAL_ERROR` |
| 2 | 用法错误 | `USAGE_ERROR` / `VALIDATION_ERROR` / `INVALID_IMAGE` / `UNSUPPORTED_IMAGE` / `UPLOAD_TOO_LARGE` / `NOT_FOUND` / `JOB_NOT_EDITABLE` / `LAYER_NAME_CONFLICT` |
| 3 | 未就绪 | `NOT_READY` / `MODEL_NOT_READY` / `OPTIONAL_CAPABILITY_UNAVAILABLE` / `DEPTH_UNAVAILABLE` / `MODEL_LOAD_FAILED` |

### 3.4 HTTP 状态码 → 错误码映射（`app/errors.py` 复核，含任务书遗漏的 404）

```
400 INVALID_IMAGE       404 NOT_FOUND / DEPTH_UNAVAILABLE
409 MODEL_NOT_READY / OPTIONAL_CAPABILITY_UNAVAILABLE / JOB_NOT_EDITABLE / LAYER_NAME_CONFLICT
413 UPLOAD_TOO_LARGE    415 UNSUPPORTED_IMAGE
422 VALIDATION_ERROR    500 EXPORT_FAILED / PSD_VERIFY_FAILED / INTERNAL_ERROR
502 ENGINE_RUN_FAILED   503 MODEL_LOAD_FAILED
```

映射表实现于 `app/integrated_app/cli_output.py:ERROR_CODE_EXIT` 与 `HTTP_STATUS_ERROR`。

### 3.5 五类动作 → 子命令

| 动作 | 子命令 | submit / 查询 / 取消 |
|---|---|---|
| layers | `layers submit/list/show/rename/visible/order/sort/png` | submit + list/show + jobs cancel |
| composite | `composite export` | 依赖 job，无独立 submit；取消走 jobs cancel |
| depth | `depth export` | 同上 |
| export | `export run` | 同上 |
| artifacts | `artifacts run/list/get` | 查询产物（run 生成产物） |

产物统一落 `results/`（CLI 路径），Web 路径仍落 `workspace/`。每命令独立进程——`model load` 不跨命令保持，这是 S3 常驻改造的动因。

### 3.6 S3 常驻方案：待三项调研后定 A/B

- 方案 A：服务进程内常驻模型（或独立常驻 worker），`/api/models/{id}/load` 真正持有 9.5GB/3.1GB 权重；
- 方案 B：保留子进程加载，如实声明「HTTP 复用只省服务启动，不省权重加载」。

决策写入 §7（调研完成后回填）。

### 3.7 四处可选阻塞三态

待 S4 逐项验证后回填（已修 / 明确报错 / out-of-scope）。

### 3.8 更新路线：单一完整包

全仓无 updater（非「两条路线」）。目标：官网下载与客户端「检查更新」给同一个完整 exe。
自写 NSIS 不认 Tauri `/ARGS`，安装段末尾检测自定义 `/RELAUNCH` 标志后 `Exec` 拉起主程序，实现第 7 步自动重启。
权重 9.5GB + 3.1GB 走应用内下载管理器，不引入差分 / 增量双路线（维护成本 > 流量成本）。

## 4. 约束与纪律

- 只改本仓；其它仓库与 `Agent-Knowledge` 只读（Breeze 隔离模式仅作参照）；
- 只 commit 不 push；禁 force push / `--no-verify`；
- 禁宽 glob 删除；改文件前备份到 `backups/<日期>/`（已 gitignore）；
- 每阶段独立验证、独立提交；pytest 基线 42 test 不退化 + 改动文件 mypy 净增 0；
- 所有结论以命令输出 / 退出码 / `json.loads` / 测试数为准。

## 5. 备选方案与否决理由

| 备选 | 否决理由 |
|---|---|
| 只做 `python -m app.main` 包装 | 无子命令族 / 双输出 / 退出码，AI agent 无法稳定解析 |
| 直接复用 `scripts/*.py` 开发脚本 | 定位是开发冒烟，无 Result 契约；参数语义与产品 CLI 不同 |
| 引入 Typer / Click | 新增依赖，与安装包 venv 约定冲突；argparse 足够 |
| 差分更新省流量 | 权重 9.5GB 主包极大，维护两套产线成本 > 流量成本 |

## 6. 后果

- 正面：人 / agent 可用稳定 machine-readable 接口；桌面安装后 PATH 全局可达；
- 负面：CLI 直调每次新建 `JobManager`（进程内），长任务必须 `--wait`；常驻复用由 S3 解决。

## 7. S3 调研回填

### 7.1 三项前置调研结论（命令输出为准）

1. **端口文件**：源码搜索确认原无端口文件（端口由 `port_manager.rs` bind `:0` 预抓，仅内存传递）；
   已在 `scripts/desktop_launch.py` 增加 `app_root/.server_port` 写入（纯数字）与退出清理，
   `.gitignore` 忽略该文件。CLI 发现优先级：`--server` > `LAYERED_CLI_SERVER` > 端口文件。
2. **端点契约（httpx 实测 2026-11-26）**：
   - `GET /api/health` → 200 `application/json`，裸 dict（**非** Result 信封）；`app=Layered-Compact`
   - `POST /api/uploads` → 201，multipart `file` + form `role`，返回 `{upload_id,width,height,...}`
   - `POST /api/jobs` → 202，JSON `{upload_id,mode,params}`，返回 job dict（含 `job_id`）
   - `GET /api/jobs/{id}` → 200，终态 `SUCCEEDED/FAILED/CANCELLED/TIMEOUT`
   - `GET /api/jobs/{id}/layers` → 200 JSON；`composite.png`/`depth.png` → 200 `image/png` 裸二进制
   - `POST /api/jobs/{id}/export` → 200 `{artifact:{artifact_id,url,bytes,...}}`，产物走 `GET /api/artifacts/{id}`
3. **CSRF / 鉴权**：源码无 middleware，`/api/health` 响应无 `set-cookie`/`X-CSRF-Token` → 无握手，CLI 直连。

### 7.2 方案选择：**方案 B（如实声明）**

真实引擎是**子进程**执行官方 `inference_psd*.py`（`adapters/seethrough.py:Popen`），
权重在子进程内加载；服务进程只保留 registry 的 `READY/NOT_READY` 状态位（`LOADED` 仅占位）。
方案 A 要把 9.5GB/3.1GB 权重改为服务进程内常驻，须改写官方 vendored 脚本的生命期，
超出本仓改造范围且风险过高。故选 B：**HTTP 复用只省服务启动 + 提供跨命令任务共享
（`jobs list/show/cancel` 才可用），不省每任务的权重加载**。CLI 的 `Result.warnings`
会明确提示这一点，绝不夸大 KPI。

### 7.3 KPI 实测（墙钟，2026-11-26）

| 路径 | 第 1 次 | 第 2 次 | 说明 |
|---|---|---|---|
| 直调（DEMO 512 export png） | 1.965s | — | 进程内构造组件，无 HTTP 往返 |
| HTTP 复用（同上） | 4.515s | 4.637s | 多 upload+submit+poll+download 往返；无模型加载可省 |

**结论**：DEMO 路径 HTTP 反而慢 2.36x——因为 DEMO 无权重加载，只剩网络往返开销。
真实 seethrough 路径下 HTTP 仍不省权重加载（子进程每任务加载），收益仅来自省服务启动
（对桌面壳已常驻场景约为 0）。测量条件：本机 GPU 被真实推理任务占用，绝对数字偏大；
相对结论（HTTP 不省权重加载）由架构事实保证，不依赖测量精度。

## 8. S4 调研回填

### 8.1 四处可选阻塞三态结论（源码 + 命令输出复核）

| 能力 | 排查结论 | 三态 | 证据 |
|---|---|---|---|
| TBLR 缺 LaMa | `capabilities._probe_tblr` 检查 `LAYERED_LAMA_CKPT`/torch hub 缓存；CLI 提交前 0 秒拦截 | **明确报错**（已接入前置校验） | `pytest test_tblr_blocked_zero_second`：exit 3 / `OPTIONAL_CAPABILITY_UNAVAILABLE` / 含 LaMa 下载指引；`--no-tblr` 可绕过 |
| SAM 缺 detectron2 | 无 API 开关（仅 `/api/models` 预检展示）；`_probe_sam` 检查权重+3 包+入口脚本 | **明确报错**（预检 state=BLOCKED，不作为可请求路径） | `capability_map` 输出 `runtime.detectron2/mmcv/mmdet` + `weights.sam_body` 全缺；CLI 不暴露 SAM 开关，避免假成功 |
| NF4 缺 bitsandbytes | `_probe_nf4` 检查预量化权重 + `bitsandbytes` + 脚本；CLI 提交前 0 秒拦截 | **明确报错**（已接入前置校验） | `pytest test_nf4_blocked_zero_second`：exit 3 / 错误码 3 / 含 `bitsandbytes` 与预量化权重 repo 指引 |
| blockswap 硬编码 Marigold 仓库 | 上游 vendored 脚本 `external/see-through/inference/scripts/inference_psd_blockswap.py:407` 硬编码 `repo_id_depth='24yearsold/seethroughv0.0.1_marigold'`，其 argparse 无 `--repo_id_depth` | **out-of-scope（上游代码）+ 本仓缓解** | 本仓 `MODE_COMMANDS["blockswap"]["repos"]=("layerdiff",)` 只传 layerdiff；改上游脚本超出硬边界。缓解：预检要求本地权重就位 + 文档披露「离线时依赖 HF 缓存命中该 repo id」；未做真实回归，不冒充可用 |

### 8.2 分派表排查（头号原因排除）

`registry / config/models.yaml / MODE_COMMANDS / adapters` 四处均已注册四类低显存模式；
Web 端与 CLI 端共用同一 `ModelRegistry` + `SeeThroughAdapter`，不存在「Web 有、CLI 漏注册」。
唯一差异是 CLI 新增了提交前 0 秒能力校验（Web 在 `POST /api/jobs` 里做同等校验，行为一致）。

### 8.3 Qwen out-of-scope 声明

`config/models.yaml` 保留 `qwen_image_layered`（53.7GB，20B，role=comparison_only）仅作能力对比；
`ModelRegistry.preflight` 硬编码 `ready=False`，`state=NOT_READY`，无任何加载/推理入口。
CLI `engines`/`models` 会列出它但标注 comparison_only，**不接入**。本轮未尝试接入（任务书红线）。

### 8.4 真实 512 闭环 CLI 冒烟

见 `reports/cli-real-512-smoke.md`：exit 0、engine=SEE_THROUGH、demo=false、17 图层 PNG 全部可 reopen、
17/17 层带深度、源 PSD 1.87MB；墙钟 1197s（steps=10，GPU 被用户 ComfyUI 占用，非性能基准）。
第一次 30 steps/900s 因并发负载超时（TIMEOUT，非引擎缺陷），第二次独占 GPU + 10 steps + 2400s 成功。
日志计数印证方案 B（子进程每任务加载权重）。

## 9. 更新路线回填（U）

### 9.1 「假路线」确认

全仓搜索 `tauri_plugin_updater` / `check-update` / 增量资产配置 → 无；`tauri.conf.json` 无 updater 段，
`Cargo.toml` 无 updater 插件，**确认为无路线**，不是两条路线冲突。

### 9.2 单一完整资产集实现（R5 更新）

- `desktop/src-tauri/src/updater.rs`：资产契约 = 唯一 `Layered-Compact-Setup-v<version>.exe` +
  `Layered-Compact-Data.7z.001..NNN`（三位卷号、从 001 起连续，缺卷/断号即失败）+ `SHA256SUMS`
  （必须恰好覆盖 Setup 与全部分卷，缺项/多项/哈希不符即失败）；`plan_assets` 拒绝任意 exe 与增量包。
  `installer_args()` 返回 `/S /RELAUNCH`；`sha256_file` 64KiB 流式哈希，分卷不整体入内存。
  资产统一落 `%LOCALAPPDATA%\Layered-Compact\updates\<version>`：先写 `.part`，哈希通过后原子改名；
  全部校验通过才 `launch_installer`（`DETACHED_PROCESS|CREATE_NEW_PROCESS_GROUP`），事件先发完。
  HTTP 走系统自带 `curl`（`LAYERED_CURL` 可覆盖），不新增 crate 依赖。
- `main.rs`：`check_update` 返回完整资产集 `UpdateInfo`；`install_update(info)` 下载/校验/安装/`exit(0)`。
- `desktop/src/index.html` 加载页新增「检查更新 / 下载并安装」；`app/static/app.js` 工作台顶栏
  新增「检查更新」入口（Tauri 桥可用时显示），两处都监听 `update-progress`。
- `.github/workflows/verify-relaunch.yml`：workflow_dispatch → `gh release download` 下载 Setup +
  全部分卷 + `SHA256SUMS` → 卷号连续性 + 逐文件 SHA256 → `/S /RELAUNCH` → 断言进程自动出现 + 版本文件正确。

### 9.3 验收层次

| 层 | 手段 | 结果 |
|---|---|---|
| L1 静态契约 | `tests/test_update_relaunch.py` 7 项 | PASS：Rust/NSIS/前端三处成对、无 zip 回退、workflow 契约 |
| L2 NSIS 探针 | 最小脚本真跑 `/S /RELAUNCH` | PASS：带标志生成 `relaunched.flag` + Exec；不带标志不触发；临时目录已送回收站 |
| L3 CI 端到端 | `verify-relaunch.yml` | 未跑：本轮只 commit 不 push，无 Release 资产可下载；需发版后手动触发 workflow |

### 9.4 用词与资产纪律

新用户是「全新安装」，老用户重复运行安装包才是「覆盖安装」；Release 资产默认不动，删除需用户明确授权。
权重 9.5GB + 3.1GB 不进安装包，走应用内下载管理器；不为省流量引入差分/增量双路线（维护成本 > 流量成本）。


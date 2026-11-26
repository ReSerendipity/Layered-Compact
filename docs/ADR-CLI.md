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

### 2.1 API 端点（`app/api.py`，前缀 `/api`，共 19 个）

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
| artifacts | `artifacts list/get` | 查询产物 |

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

## 7. 调研回填（S3/S4 执行后更新）

_待回填：S3 方案 A/B 决策、KPI 墙钟对比；S4 四处阻塞三态结论。_

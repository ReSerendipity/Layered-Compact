// Prevents additional console window on Windows in release
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod health_check;
mod paths;
mod port_manager;
mod python_process;
mod updater;
mod window;

use std::sync::{Arc, Mutex, OnceLock};
use std::time::Duration;

use serde::Serialize;
use tauri::{App, AppHandle, Emitter, Manager, RunEvent};

use python_process::{
    layered_env_pairs, python_candidates, python_mode, resolve_app_dir, resolve_python_exe,
    PythonProcess, PythonState, PythonStatus,
};

/// 加载页/命令共享的启动状态快照（事件 + 轮询双通道，避免事件早于页面订阅）。
#[derive(Debug, Clone, Default, Serialize)]
pub struct StartupSnapshot {
    pub message: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub error: Option<String>,
    pub ready: bool,
    pub missing: Vec<String>,
    pub port: u16,
    pub version: String,
}

pub struct StartupStore(pub Mutex<StartupSnapshot>);

/// 前端 `get_app_info` 返回值（版本与路径诊断用）。
#[derive(Debug, Clone, Serialize)]
struct AppInfo {
    version: String,
    app_dir: String,
    python_mode: String,
    python_exe: String,
    workspace_dir: String,
    log_dir: String,
    models_dir: String,
    seethrough_home: String,
    seethrough_python: String,
}

fn emit_status(app: &AppHandle, snapshot: StartupSnapshot) {
    if let Some(store) = app.try_state::<Arc<StartupStore>>() {
        if let Ok(mut guard) = store.0.lock() {
            *guard = snapshot.clone();
        }
    }
    if let Err(e) = app.emit("startup-status", &snapshot) {
        log::warn!("广播 startup-status 失败：{e}");
    }
}

fn navigate_to_app(app: &AppHandle, port: u16) {
    let Some(win) = app.get_webview_window(window::MAIN_LABEL) else {
        return;
    };
    let target = format!("http://127.0.0.1:{port}/");
    match target.parse::<tauri::Url>() {
        Ok(url) => {
            if let Err(e) = win.navigate(url) {
                log::error!("导航到后端页面失败（{target}）：{e}");
            }
        }
        Err(e) => log::error!("解析后端地址失败（{target}）：{e}"),
    }
}

/// 启动 Python 并等待健康端点，随后导航主窗口。
fn start_python_and_load(app: &AppHandle, state: &Arc<PythonState>) {
    emit_status(
        app,
        StartupSnapshot {
            message: "正在启动本地服务…".into(),
            ..Default::default()
        },
    );

    let started = {
        let mut proc = state.process.lock().unwrap();
        proc.start()
    };
    let port = match started {
        Ok(port) => port,
        Err(e) => {
            log::error!("启动 Python 失败：{e:#}");
            emit_status(
                app,
                StartupSnapshot {
                    message: "启动失败".into(),
                    error: Some(format!("{e:#}")),
                    ..Default::default()
                },
            );
            return;
        }
    };

    log::info!("Python 进程已启动，端口={port}");
    emit_status(
        app,
        StartupSnapshot {
            message: format!("正在等待服务响应（端口 {port}）…"),
            port,
            ..Default::default()
        },
    );

    let timeout_secs = std::env::var("LAYERED_STARTUP_TIMEOUT_SECS")
        .ok()
        .and_then(|v| v.parse::<u64>().ok())
        .unwrap_or(300);

    match health_check::wait_for_ready(port, Duration::from_secs(timeout_secs)) {
        Ok(readiness) => {
            {
                let mut proc = state.process.lock().unwrap();
                proc.mark_running();
            }
            let missing = readiness.missing.clone();
            let message = if readiness.ready {
                format!("服务已就绪（端口 {port}）")
            } else if missing.is_empty() {
                "NOT_READY：模型预检未通过（详见 /api/models）".to_string()
            } else {
                format!("NOT_READY：缺少 {}", missing.join("、"))
            };
            emit_status(
                app,
                StartupSnapshot {
                    message,
                    ready: readiness.ready,
                    missing,
                    port,
                    version: readiness.version.clone(),
                    ..Default::default()
                },
            );
            log::info!(
                "Python 服务就绪，端口={port}，ready={}，version={}，mode={}，workspace={}，模型状态={:?}",
                readiness.ready,
                readiness.version,
                readiness.mode,
                readiness.workspace,
                readiness.models
            );
            navigate_to_app(app, port);
        }
        Err(e) => {
            log::error!("健康检查失败：{e:#}");
            emit_status(
                app,
                StartupSnapshot {
                    message: "启动超时".into(),
                    error: Some(format!("{e:#}")),
                    port,
                    ..Default::default()
                },
            );
        }
    }
}

/// 后台监控：Python 意外退出时最多自动重启 3 次。
fn start_watchdog(app: AppHandle, state: Arc<PythonState>) {
    std::thread::spawn(move || loop {
        std::thread::sleep(Duration::from_secs(2));

        let needs_restart = {
            let mut proc = state.process.lock().unwrap();
            proc.status() == PythonStatus::Running && !proc.is_alive()
        };
        if !needs_restart {
            continue;
        }

        log::warn!("检测到 Python 进程退出，尝试自动重启");
        emit_status(
            &app,
            StartupSnapshot {
                message: "检测到服务退出，正在重启…".into(),
                ..Default::default()
            },
        );

        let restarted = {
            let mut proc = state.process.lock().unwrap();
            proc.try_restart().unwrap_or(false)
        };
        if !restarted {
            emit_status(
                &app,
                StartupSnapshot {
                    message: "已停止自动重启".into(),
                    error: Some("Python 进程多次崩溃，请查看日志后点击「重试启动」。".into()),
                    ..Default::default()
                },
            );
            continue;
        }

        let port = {
            let proc = state.process.lock().unwrap();
            proc.port()
        };
        match health_check::wait_for_ready(port, Duration::from_secs(60)) {
            Ok(readiness) => {
                {
                    let mut proc = state.process.lock().unwrap();
                    proc.mark_running();
                }
                navigate_to_app(&app, port);
                emit_status(
                    &app,
                    StartupSnapshot {
                        message: format!("服务已恢复（端口 {port}）"),
                        ready: readiness.ready,
                        missing: readiness.missing,
                        port,
                        version: readiness.version,
                        ..Default::default()
                    },
                );
            }
            Err(e) => {
                emit_status(
                    &app,
                    StartupSnapshot {
                        message: "重启后服务未就绪".into(),
                        error: Some(format!("{e:#}")),
                        port,
                        ..Default::default()
                    },
                );
            }
        }
    });
}

// ===== Tauri 命令（build.rs AppManifest 与 capabilities 同步）=====

#[tauri::command]
fn get_app_info() -> AppInfo {
    let app_dir = resolve_app_dir();
    let python_exe = resolve_python_exe(&python_candidates(&app_dir, None))
        .map(|p| p.display().to_string())
        .unwrap_or_else(|| "(未找到)".into());
    AppInfo {
        version: env!("CARGO_PKG_VERSION").to_string(),
        python_mode: python_mode(&app_dir).to_string(),
        python_exe,
        app_dir: app_dir.display().to_string(),
        workspace_dir: paths::workspace_dir().display().to_string(),
        log_dir: paths::log_dir().display().to_string(),
        models_dir: paths::models_root(&app_dir).display().to_string(),
        seethrough_home: paths::seethrough_home(&app_dir).display().to_string(),
        seethrough_python: paths::seethrough_python(&app_dir).display().to_string(),
        // 该字段仅用于启动页展示注入结果，按需在日志中复核
    }
}

#[tauri::command]
fn get_startup_status(store: tauri::State<'_, Arc<StartupStore>>) -> StartupSnapshot {
    store
        .0
        .lock()
        .map(|guard| guard.clone())
        .unwrap_or_default()
}

#[tauri::command]
fn retry_start(app: AppHandle, state: tauri::State<'_, Arc<PythonState>>) -> Result<(), String> {
    {
        let mut proc = state.process.lock().unwrap();
        proc.stop().map_err(|e| format!("{e:#}"))?;
    }
    let handle = app.clone();
    let shared = state.inner().clone();
    std::thread::spawn(move || start_python_and_load(&handle, &shared));
    Ok(())
}

#[tauri::command]
fn open_models_dir() -> Result<String, String> {
    let dir = paths::models_root(&resolve_app_dir());
    std::fs::create_dir_all(&dir).map_err(|e| format!("创建模型目录失败：{e}"))?;
    open_in_shell(&dir).map_err(|e| format!("打开模型目录失败：{e}"))?;
    Ok(dir.display().to_string())
}

/// 自更新：校验完整包 SHA256 → 广播 update-installing → 启动 /S /RELAUNCH 安装器。
/// 安装器会 KillRunning 杀掉本进程，事件必须在 spawn 前发完。
#[tauri::command]
fn install_update(app: AppHandle, installer_path: String, expected_sha256: String, version: String) -> Result<(), String> {
    use updater::{asset_name, installer_args, launch_installer, sha256_file, verify_sha256};

    // 单一完整包契约：只接受官网同款完整 exe 名，拒绝增量/任意改名包。
    let expected_name = asset_name(&version);
    let path = std::path::PathBuf::from(&installer_path);
    let actual_name = path.file_name().and_then(|n| n.to_str()).unwrap_or_default();
    if actual_name != expected_name {
        return Err(format!("安装包名不符（单一完整包路线）: expected={expected_name}, actual={actual_name}"));
    }
    if !path.is_file() {
        return Err(format!("安装包不存在: {installer_path}"));
    }
    let actual = sha256_file(&path).map_err(|e| format!("{e:#}"))?;
    verify_sha256(&actual, &expected_sha256).map_err(|e| format!("{e:#}"))?;
    log::info!(
        "更新包校验通过，准备启动安装器（参数 {:?}）: {}",
        installer_args(),
        path.display()
    );
    if let Err(e) = app.emit(
        "update-installing",
        serde_json::json!({"message": "应用即将关闭，安装程序将自动完成更新并重新启动。"}),
    ) {
        log::warn!("广播 update-installing 失败：{e}");
    }
    launch_installer(&path).map_err(|e| format!("{e:#}"))?;
    // 安装器带 /RELAUNCH，装完自动拉起应用；此处有序退出，无需强杀兜底。
    std::process::exit(0);
}

#[tauri::command]
fn open_model_guide() -> Result<String, String> {
    let app_dir = resolve_app_dir();
    let guide = paths::model_guide(&app_dir);
    if !guide.is_file() {
        return Err(format!("模型放置指南不存在：{}", guide.display()));
    }
    #[cfg(windows)]
    let result = std::process::Command::new("notepad.exe").arg(&guide).spawn();
    #[cfg(not(windows))]
    let result = std::process::Command::new("xdg-open").arg(&guide).spawn();
    result.map_err(|e| format!("打开模型放置指南失败：{e}"))?;
    Ok(guide.display().to_string())
}

#[cfg(windows)]
fn open_in_shell(dir: &std::path::Path) -> std::io::Result<()> {
    std::process::Command::new("explorer.exe").arg(dir).spawn()?;
    Ok(())
}

#[cfg(not(windows))]
fn open_in_shell(dir: &std::path::Path) -> std::io::Result<()> {
    std::process::Command::new("xdg-open").arg(dir).spawn()?;
    Ok(())
}

fn setup(app: &mut App) -> Result<(), Box<dyn std::error::Error>> {
    let handle = app.handle().clone();

    let app_dir = resolve_app_dir();
    let log_dir = paths::log_dir();
    let workspace_dir = paths::workspace_dir();
    let models_dir = paths::models_root(&app_dir);

    for sub in ["layerdiff3d", "marigold", "sam_body", "layerdiff3d_nf4", "marigold_nf4"] {
        let dir = models_dir.join("seethrough").join(sub);
        if let Err(e) = std::fs::create_dir_all(&dir) {
            log::warn!("创建模型目录失败 {}：{e}", dir.display());
        }
    }
    for dir in [&log_dir, &workspace_dir] {
        if let Err(e) = std::fs::create_dir_all(dir) {
            log::warn!("创建目录失败 {}：{e}", dir.display());
        }
    }

    log::info!("应用目录：{}", app_dir.display());
    log::info!(
        "解释器：{}（形态 {}）",
        resolve_python_exe(&python_candidates(&app_dir, None))
            .map(|p| p.display().to_string())
            .unwrap_or_else(|| "(未找到)".into()),
        python_mode(&app_dir)
    );
    log::info!("模型根目录：{}", models_dir.display());
    log::info!("工作区：{}", workspace_dir.display());
    log::info!("日志目录：{}", log_dir.display());
    for (key, value) in layered_env_pairs(&app_dir) {
        log::info!("待注入 {key}={}", value.display());
    }

    let python_state = Arc::new(PythonState {
        process: Mutex::new(PythonProcess::new(app_dir, log_dir)),
    });
    app.manage(python_state.clone());
    app.manage(Arc::new(StartupStore(Mutex::new(StartupSnapshot::default()))));

    window::build_main_window(&handle)?;

    let startup_handle = handle.clone();
    let startup_state = python_state.clone();
    std::thread::spawn(move || start_python_and_load(&startup_handle, &startup_state));

    start_watchdog(handle, python_state);
    Ok(())
}

// ===== 日志：stdout + logs/layered-compact-shell.log（5MB × 3 滚动）=====

const SHELL_LOG_MAX_BYTES: u64 = 5 * 1024 * 1024;
const SHELL_LOG_BACKUPS: u32 = 3;

fn rotate_shell_log(path: &std::path::Path) {
    let oldest = path.with_extension(format!("log.{SHELL_LOG_BACKUPS}"));
    let _ = std::fs::remove_file(&oldest);
    for i in (1..SHELL_LOG_BACKUPS).rev() {
        let from = path.with_extension(format!("log.{i}"));
        let to = path.with_extension(format!("log.{}", i + 1));
        if from.exists() {
            let _ = std::fs::rename(&from, &to);
        }
    }
    let _ = std::fs::rename(path, path.with_extension("log.1"));
}

struct DualLogger {
    file: Mutex<Option<std::fs::File>>,
    path: Mutex<Option<std::path::PathBuf>>,
}

impl log::Log for DualLogger {
    fn enabled(&self, _metadata: &log::Metadata) -> bool {
        true
    }

    fn log(&self, record: &log::Record) {
        use std::io::Write;
        let line = format!(
            "[{}] [{}] {}",
            chrono::Local::now().format("%Y-%m-%d %H:%M:%S"),
            record.level(),
            record.args()
        );
        let mut stdout = std::io::stdout();
        let _ = writeln!(stdout, "{line}");
        if let Ok(mut guard) = self.file.lock() {
            if let Some(file) = guard.as_mut() {
                if let Ok(meta) = file.metadata() {
                    if meta.len() > SHELL_LOG_MAX_BYTES {
                        if let Some(p) = self.path.lock().ok().and_then(|p| p.clone()) {
                            let _ = file.flush();
                            *guard = None;
                            rotate_shell_log(&p);
                            if let Ok(new_file) =
                                std::fs::OpenOptions::new().create(true).append(true).open(&p)
                            {
                                *guard = Some(new_file);
                            }
                        }
                    }
                }
                if let Some(file) = guard.as_mut() {
                    let _ = writeln!(file, "{line}");
                }
            }
        }
    }

    fn flush(&self) {
        use std::io::Write;
        if let Ok(mut guard) = self.file.lock() {
            if let Some(file) = guard.as_mut() {
                let _ = file.flush();
            }
        }
    }
}

static LOGGER: OnceLock<Arc<DualLogger>> = OnceLock::new();

fn init_logging() {
    let file = paths::log_dir().join("layered-compact-shell.log");
    if let Some(parent) = file.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    let handle = std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(&file)
        .ok();
    let logger = Arc::new(DualLogger {
        file: Mutex::new(handle),
        path: Mutex::new(Some(file)),
    });
    let _ = LOGGER.set(logger.clone());
    if let Err(e) = log::set_boxed_logger(Box::new(logger)) {
        eprintln!("日志初始化失败：{e}");
    }
    let level = std::env::var("RUST_LOG")
        .unwrap_or_else(|_| "info".into())
        .to_lowercase();
    log::set_max_level(match level.as_str() {
        "debug" => log::LevelFilter::Debug,
        "trace" => log::LevelFilter::Trace,
        "warn" => log::LevelFilter::Warn,
        "error" => log::LevelFilter::Error,
        _ => log::LevelFilter::Info,
    });
}

fn main() {
    init_logging();

    tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            window::show_and_focus(app);
        }))
        .invoke_handler(tauri::generate_handler![
            get_app_info,
            get_startup_status,
            retry_start,
            open_models_dir,
            open_model_guide,
            install_update,
        ])
        .setup(setup)
        .build(tauri::generate_context!())
        .expect("启动 Tauri 应用失败")
        .run(|app, event| {
            if let RunEvent::Exit = event {
                let state = app.state::<Arc<PythonState>>();
                let mut proc = state.process.lock().unwrap();
                if let Err(e) = proc.stop() {
                    log::warn!("退出清理 Python 进程失败：{e:#}");
                }
                log::info!("Layered-Compact 壳已退出");
            }
        });
}

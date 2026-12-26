//! 安装态与用户数据目录。

use std::ffi::OsString;
use std::path::{Path, PathBuf};

/// 用户级应用目录：`%LOCALAPPDATA%\Layered-Compact`。
///
/// 纯函数便于测试：传入 `None` 时回退临时目录（仅在异常环境兜底）。
pub fn local_app_dir_with(base: Option<OsString>) -> PathBuf {
    base.map(PathBuf::from)
        .unwrap_or_else(std::env::temp_dir)
        .join("Layered-Compact")
}

/// 当前用户的 `%LOCALAPPDATA%\Layered-Compact`。
pub fn local_app_dir() -> PathBuf {
    local_app_dir_with(std::env::var_os("LOCALAPPDATA"))
}

/// 环境变量优先，缺省回退指定目录（空字符串视为未设置）。
pub fn env_path(name: &str, fallback: PathBuf) -> PathBuf {
    match std::env::var_os(name) {
        Some(value) if !value.is_empty() => PathBuf::from(value),
        _ => fallback,
    }
}

/// 上传/任务/产物工作区：`%LOCALAPPDATA%\Layered-Compact\workspace`，`LAYERED_WORKSPACE` 覆盖。
pub fn workspace_dir() -> PathBuf {
    env_path("LAYERED_WORKSPACE", local_app_dir().join("workspace"))
}

/// 壳与 Python 日志目录：`%LOCALAPPDATA%\Layered-Compact\logs`，`LAYERED_LOG_DIR` 覆盖。
pub fn log_dir() -> PathBuf {
    env_path("LAYERED_LOG_DIR", local_app_dir().join("logs"))
}

/// 权重根目录：默认安装目录内 `app\models`（壳按安装目录模型路径注入），`LAYERED_MODELS_DIR` 覆盖。
pub fn models_root(app_dir: &Path) -> PathBuf {
    env_path("LAYERED_MODELS_DIR", app_dir.join("models"))
}

/// See-Through 两个核心权重目录（与 `config/models.yaml` 的 default_dir 一致）。
pub fn layerdiff_dir(app_dir: &Path) -> PathBuf {
    models_root(app_dir).join("seethrough").join("layerdiff3d")
}

pub fn marigold_dir(app_dir: &Path) -> PathBuf {
    models_root(app_dir).join("seethrough").join("marigold")
}

/// 官方 See-Through 仓库目录：安装目录内 `app\external\see-through`。
pub fn seethrough_home(app_dir: &Path) -> PathBuf {
    app_dir.join("external").join("see-through")
}

/// 官方推理环境解释器：`external\see-through\.venv\Scripts\python.exe`。
pub fn seethrough_python(app_dir: &Path) -> PathBuf {
    seethrough_home(app_dir)
        .join(".venv")
        .join("Scripts")
        .join("python.exe")
}

/// 模型放置指南（随包文档）。
pub fn model_guide(app_dir: &Path) -> PathBuf {
    app_dir.join("docs").join("MODELS.md")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn local_app_dir_appends_product_folder() {
        // 合成基目录（含空格与层级），避免写死机器形态绝对路径。
        let base = std::env::temp_dir().join("Synthetic User");
        let p = local_app_dir_with(Some(base.clone().into_os_string()));
        assert_eq!(p, base.join("Layered-Compact"));
    }

    #[test]
    fn env_path_falls_back_when_unset_or_empty() {
        let fallback = PathBuf::from(r"C:\fallback");
        assert_eq!(
            env_path("LAYERED_TEST_PATH_SHOULD_BE_UNSET_XYZ", fallback.clone()),
            fallback
        );
    }

    #[test]
    fn models_live_under_app_dir_by_default() {
        let app = PathBuf::from(r"C:\demo\app");
        assert_eq!(
            layerdiff_dir(&app),
            app.join("models").join("seethrough").join("layerdiff3d")
        );
        assert_eq!(
            marigold_dir(&app),
            app.join("models").join("seethrough").join("marigold")
        );
        assert!(seethrough_python(&app).ends_with(r"external\see-through\.venv\Scripts\python.exe"));
    }
}

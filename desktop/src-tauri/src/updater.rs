//! 完整资产集更新路线：Setup + 全部分卷 + SHA256SUMS。
//!
//! NSIS 安装器运行期强制要求同目录 `Layered-Compact-Data.7z.001..NNN`，
//! 只下载 Setup 会在安装阶段因缺卷 Abort。因此 Release 资产集契约为：
//! - 唯一 `<App>-Setup-v<version>.exe`
//! - `<App>-Data.7z.001..NNN`（卷号从 001 起连续，缺卷/断号即失败）
//! - `SHA256SUMS`（覆盖 Setup 与全部分卷，任一缺失/哈希不符即失败）
//!
//! 下载统一落 `%LOCALAPPDATA%\Layered-Compact\updates\<version>`：先写 `.part`，
//! 磁盘逐文件校验 SHA256 通过后才原子改名；全部通过后才以 `/S /RELAUNCH`
//! 启动安装器，事件在进程退出前发完。
//!
//! 不引入差分/增量路线，也绝不回退到增量 zip 或任意 exe。HTTP 走系统自带
//! `curl`（Windows 10+ 内置），避免新增 crate 依赖；可用 `LAYERED_CURL` 覆盖。

use anyhow::{anyhow, Context, Result};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::cmp::Ordering;
use std::collections::{HashMap, HashSet};
use std::fs::File;
use std::io::{BufReader, Read};
use std::path::{Path, PathBuf};
use std::process::Command;
use std::time::Duration;
use tauri::{AppHandle, Emitter, Manager};

const DEFAULT_REPO: &str = "ReSerendipity/Layered-Compact";

/// FAM-12：更新 API 源可配置，只接受 https 或本机回环。
fn family_normalize_base(raw: &str) -> Option<String> {
    family_core::updater::normalize_api_base(raw)
}

fn family_api_base() -> String {
    std::env::var("FAMILY_UPDATE_API_BASE")
        .ok()
        .and_then(|raw| family_normalize_base(&raw))
        .unwrap_or_else(|| "https://api.github.com".to_string())
}

fn latest_release_url() -> String {
    format!("{}/repos/{}/releases/latest", family_api_base(), repo_slug())
}
const USER_AGENT: &str = "Layered-Compact-Updater/1.0";
const SUMS_NAME: &str = "SHA256SUMS";
const SUMS_SIG_NAME: &str = crate::family_update::SUMS_SIG_NAME;
/// Setup 资产模板：只认这一个完整安装包名。
pub const ASSET_TEMPLATE: &str = "Layered-Compact-Setup-v{version}.exe";
/// 数据分卷前缀：后缀必须是三位卷号（001..NNN）。
pub const DATA_PREFIX: &str = "Layered-Compact-Data.7z.";

/// Release 中的一个下载资产（前端据此展示与回传）。
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct UpdateAsset {
    pub name: String,
    pub url: String,
    pub size: u64,
}

/// 一次可用更新：版本、说明与完整资产列表（Setup + 全部分卷 + SHA256SUMS）。
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct UpdateInfo {
    pub version: String,
    #[serde(default)]
    pub notes: String,
    pub assets: Vec<UpdateAsset>,
    #[serde(default)]
    pub volume_count: usize,
    #[serde(default)]
    pub total_bytes: u64,
}

#[derive(Debug, Deserialize)]
struct GhAsset {
    name: String,
    browser_download_url: String,
    size: u64,
}

#[derive(Debug, Deserialize)]
struct GhRelease {
    tag_name: String,
    #[serde(default)]
    body: Option<String>,
    assets: Vec<GhAsset>,
}

/// 已通过结构校验的资产计划：唯一 Setup、连续分卷、唯一清单。
#[derive(Debug)]
struct AssetPlan {
    version: String,
    setup: UpdateAsset,
    volumes: Vec<UpdateAsset>,
    sums: UpdateAsset,
    signature: UpdateAsset,
}

impl AssetPlan {
    fn required_assets(&self) -> Vec<&UpdateAsset> {
        let mut assets = Vec::with_capacity(self.volumes.len() + 1);
        assets.push(&self.setup);
        assets.extend(self.volumes.iter());
        assets
    }

    fn required_names(&self) -> Vec<String> {
        self.required_assets()
            .into_iter()
            .map(|asset| asset.name.clone())
            .collect()
    }

    fn total_bytes(&self) -> u64 {
        let mut total = self.setup.size.saturating_add(self.sums.size);
        total = total.saturating_add(self.signature.size);
        for volume in &self.volumes {
            total = total.saturating_add(volume.size);
        }
        total
    }
}

fn repo_slug() -> String {
    std::env::var("LAYERED_UPDATE_REPO")
        .ok()
        .map(|value| value.trim().to_string())
        .filter(|value| !value.is_empty())
        .unwrap_or_else(|| DEFAULT_REPO.to_string())
}

fn parse_version(value: &str) -> Option<Vec<u64>> {
    let parts: Vec<&str> = value.trim().split('.').collect();
    if parts.is_empty() || parts.len() > 3 {
        return None;
    }
    parts.iter().map(|part| part.parse::<u64>().ok()).collect()
}

fn compare_versions(left: &str, right: &str) -> Ordering {
    let mut a = parse_version(left).unwrap_or_default();
    let mut b = parse_version(right).unwrap_or_default();
    let len = a.len().max(b.len());
    a.resize(len, 0);
    b.resize(len, 0);
    a.cmp(&b)
}

/// 安装包名（唯一完整 exe，不回退任何增量包）。
pub fn asset_name(version: &str) -> String {
    ASSET_TEMPLATE.replace("{version}", version)
}

/// 安装器参数：`/S` 静默 + `/RELAUNCH` 装完自动拉起应用。
pub fn installer_args() -> Vec<&'static str> {
    vec!["/S", "/RELAUNCH"]
}

/// 解析数据分卷卷号：只接受严格三位数字（001..999）。
fn volume_index(name: &str) -> Option<u32> {
    let suffix = name.strip_prefix(DATA_PREFIX)?;
    if suffix.len() != 3 || !suffix.bytes().all(|byte| byte.is_ascii_digit()) {
        return None;
    }
    let index = suffix.parse::<u32>().ok()?;
    if index == 0 {
        return None;
    }
    Some(index)
}

/// 校验完整资产集：唯一 Setup、卷号从 001 起连续、唯一 SHA256SUMS、无未知资产。
fn plan_assets(version: &str, assets: &[UpdateAsset]) -> Result<AssetPlan> {
    if parse_version(version).is_none() {
        return Err(anyhow!("版本号非法：{version}"));
    }
    let expected_setup = asset_name(version);
    let mut setup: Option<UpdateAsset> = None;
    let mut volumes: Vec<(u32, UpdateAsset)> = Vec::new();
    let mut sums: Option<UpdateAsset> = None;
    let mut signature: Option<UpdateAsset> = None;
    let mut seen: HashSet<&str> = HashSet::new();

    for asset in assets {
        let actual_name = asset.name.as_str();
        if !seen.insert(actual_name) {
            return Err(anyhow!("更新资产重复：{actual_name}"));
        }
        if !asset.url.starts_with("https://") {
            return Err(anyhow!("资产 {actual_name} 的下载地址必须是 https"));
        }
        if actual_name == expected_setup {
            if setup.is_some() {
                return Err(anyhow!("更新资产包含多个安装包 {expected_setup}"));
            }
            setup = Some(asset.clone());
        } else if let Some(index) = volume_index(actual_name) {
            volumes.push((index, asset.clone()));
        } else if actual_name == SUMS_NAME {
            if sums.is_some() {
                return Err(anyhow!("更新资产包含多个 {SUMS_NAME}"));
            }
            sums = Some(asset.clone());
        } else if actual_name == SUMS_SIG_NAME {
            if signature.is_some() {
                return Err(anyhow!("更新资产包含多个 {SUMS_SIG_NAME}"));
            }
            signature = Some(asset.clone());
        } else {
            return Err(anyhow!(
                "更新资产含未知文件 {actual_name}：拒绝任意 exe / 增量包"
            ));
        }
    }

    let setup = setup.ok_or_else(|| anyhow!("缺少唯一完整安装包 {expected_setup}"))?;
    let sums = sums.ok_or_else(|| anyhow!("缺少 {SUMS_NAME}，无法校验完整性"))?;
    let signature =
        signature.ok_or_else(|| anyhow!("缺少 {SUMS_SIG_NAME}，拒绝未签名更新"))?;
    if volumes.is_empty() {
        return Err(anyhow!("缺少数据分卷 {DATA_PREFIX}001..NNN"));
    }

    volumes.sort_by_key(|(index, _)| *index);
    for pair in volumes.windows(2) {
        if pair[0].0 == pair[1].0 {
            return Err(anyhow!("数据卷号重复：.{:03}", pair[0].0));
        }
    }
    for (position, (index, _)) in volumes.iter().enumerate() {
        let expected = position as u32 + 1;
        if *index != expected {
            return Err(anyhow!(
                "数据卷号不连续：期望 .{expected:03}，实际 .{index:03}"
            ));
        }
    }

    Ok(AssetPlan {
        version: version.to_string(),
        setup,
        volumes: volumes.into_iter().map(|(_, asset)| asset).collect(),
        sums,
        signature,
    })
}

/// 解析 GitHub Release：只取契约内资产；结构不合法立即失败，绝不回退。
fn resolve_assets(release: GhRelease) -> Result<UpdateInfo> {
    let version = release
        .tag_name
        .trim()
        .strip_prefix('v')
        .unwrap_or(release.tag_name.trim())
        .to_string();
    let wanted_setup = asset_name(&version);
    let mut collected: Vec<UpdateAsset> = Vec::new();
    for asset in &release.assets {
        if asset.name == wanted_setup
            || asset.name == SUMS_NAME
            || asset.name == SUMS_SIG_NAME
            || volume_index(&asset.name).is_some()
        {
            collected.push(UpdateAsset {
                name: asset.name.clone(),
                url: asset.browser_download_url.clone(),
                size: asset.size,
            });
        }
        // 其余资产（增量 zip、其它 exe、孤立的 .sha256）一律忽略且不下载。
    }
    let plan = plan_assets(&version, &collected)
        .map_err(|error| anyhow!("Release 资产集不合法：{error}"))?;

    let mut assets = vec![plan.setup.clone()];
    assets.extend(plan.volumes.iter().cloned());
    assets.push(plan.sums.clone());
    assets.push(plan.signature.clone());
    Ok(UpdateInfo {
        version: plan.version.clone(),
        notes: release.body.unwrap_or_default(),
        volume_count: plan.volumes.len(),
        total_bytes: plan.total_bytes(),
        assets,
    })
}

fn update_timeout() -> Duration {
    let secs = std::env::var("LAYERED_UPDATE_TIMEOUT_SECS")
        .ok()
        .and_then(|value| value.parse::<u64>().ok())
        .filter(|value| *value > 0)
        .unwrap_or(1800);
    Duration::from_secs(secs)
}

fn curl_command() -> Command {
    let program = std::env::var("LAYERED_CURL")
        .ok()
        .map(|value| value.trim().to_string())
        .filter(|value| !value.is_empty())
        .unwrap_or_else(|| "curl".to_string());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        let mut command = Command::new(program);
        command.creation_flags(CREATE_NO_WINDOW);
        command
    }
    #[cfg(not(windows))]
    {
        Command::new(program)
    }
}

/// 拉取小体积 JSON（Release API）：仅用于 8MB 以内的响应。
fn http_get_text(url: &str, timeout: Duration) -> Result<String> {
    let max_time = timeout.as_secs().to_string();
    let mut command = curl_command();
    command
        .args(["--fail", "--location", "--silent", "--show-error"])
        .args(["--connect-timeout", "15"])
        .args(["--max-time", max_time.as_str()])
        .args(["--max-filesize", "8388608"])
        .args(["--user-agent", USER_AGENT])
        .arg("--")
        .arg(url);
    let output = command.output().context("调用 curl 失败")?;
    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr);
        return Err(anyhow!(
            "HTTP 请求失败（curl 退出码 {:?}）：{}",
            output.status.code(),
            stderr.trim()
        ));
    }
    String::from_utf8(output.stdout).context("HTTP 响应不是 UTF-8")
}

/// 检查更新：返回 None 表示已是最新版。网络/资产结构异常均明确报错。
pub fn check_update() -> std::result::Result<Option<UpdateInfo>, String> {
    let url = latest_release_url();
    let body =
        http_get_text(&url, Duration::from_secs(15)).map_err(|e| format!("检查更新失败：{e:#}"))?;
    let release: GhRelease =
        serde_json::from_str(&body).map_err(|e| format!("Release JSON 解析失败：{e}"))?;
    let info = resolve_assets(release).map_err(|e| format!("{e:#}"))?;
    let current = env!("CARGO_PKG_VERSION");
    if compare_versions(&info.version, current) == Ordering::Greater {
        Ok(Some(info))
    } else {
        Ok(None)
    }
}

/// 版本下载目录：`%LOCALAPPDATA%\Layered-Compact\updates\<version>`（可用环境变量覆盖）。
fn updates_dir(version: &str) -> Result<PathBuf> {
    if version.is_empty()
        || !version
            .bytes()
            .all(|byte| byte.is_ascii_digit() || byte == b'.')
    {
        return Err(anyhow!("版本号不能作为目录名：{version}"));
    }
    let root = std::env::var("LAYERED_UPDATES_DIR")
        .ok()
        .map(|value| value.trim().to_string())
        .filter(|value| !value.is_empty())
        .map(PathBuf::from)
        .unwrap_or_else(|| {
            let local = std::env::var("LOCALAPPDATA").unwrap_or_else(|_| ".".to_string());
            Path::new(&local).join("Layered-Compact").join("updates")
        });
    let dir = root.join(version);
    std::fs::create_dir_all(&dir)
        .with_context(|| format!("创建更新下载目录失败：{}", dir.display()))?;
    Ok(dir)
}

/// 计算文件 SHA256（小写 hex）：流式读取，绝不把分卷整体读入内存。
pub fn sha256_file(path: &Path) -> Result<String> {
    let file = File::open(path).with_context(|| format!("打开文件失败：{}", path.display()))?;
    let mut reader = BufReader::new(file);
    let mut hasher = Sha256::new();
    let mut buffer = [0u8; 64 * 1024];
    loop {
        let read = reader
            .read(&mut buffer)
            .with_context(|| format!("读取文件失败：{}", path.display()))?;
        if read == 0 {
            break;
        }
        hasher.update(&buffer[..read]);
    }
    Ok(format!("{:x}", hasher.finalize()))
}

/// 校验 SHA256（大小写不敏感；允许 `<hash>  filename` 格式）。
pub fn verify_sha256(actual_hex: &str, expected_line: &str) -> Result<()> {
    let expected = expected_line
        .split_whitespace()
        .next()
        .ok_or_else(|| anyhow!("SHA256 期望值为空"))?
        .to_ascii_lowercase();
    if actual_hex.to_ascii_lowercase() != expected {
        return Err(anyhow!(
            "SHA256 不匹配: expected={expected}, actual={actual_hex}"
        ));
    }
    Ok(())
}

fn is_sha256_hex(value: &str) -> bool {
    value.len() == 64 && value.bytes().all(|byte| byte.is_ascii_hexdigit())
}

/// 解析 SHA256SUMS：GNU 格式 `hash  filename`（兼容 `*filename` 与 CRLF）。
fn parse_sums(text: &str) -> Result<HashMap<String, String>> {
    let mut manifest = HashMap::new();
    for (line_number, line) in text.lines().enumerate() {
        let line = line.trim();
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        let mut fields = line.split_whitespace();
        let expected = fields.next().unwrap_or("");
        let name = fields.next().unwrap_or("");
        if name.is_empty() || fields.next().is_some() {
            return Err(anyhow!("SHA256SUMS 第 {} 行格式错误", line_number + 1));
        }
        if !is_sha256_hex(expected) {
            return Err(anyhow!(
                "SHA256SUMS 第 {} 行哈希格式非法：{expected}",
                line_number + 1
            ));
        }
        let name = name.strip_prefix('*').unwrap_or(name).to_string();
        if manifest
            .insert(name.clone(), expected.to_ascii_lowercase())
            .is_some()
        {
            return Err(anyhow!("SHA256SUMS 重复条目：{name}"));
        }
    }
    if manifest.is_empty() {
        return Err(anyhow!("SHA256SUMS 为空"));
    }
    Ok(manifest)
}

/// SHA256SUMS 必须恰好覆盖资产集：每个必需文件都有条目，且无资产集外条目。
fn verify_manifest_covers(manifest: &HashMap<String, String>, required: &[String]) -> Result<()> {
    for name in required {
        if !manifest.contains_key(name) {
            return Err(anyhow!("SHA256SUMS 未列出必需资产 {name}"));
        }
    }
    for name in manifest.keys() {
        if !required.iter().any(|required_name| required_name == name) {
            return Err(anyhow!("SHA256SUMS 含资产集外条目 {name}"));
        }
    }
    Ok(())
}

/// 按 SHA256SUMS 逐文件校验磁盘实体（Setup 与全部分卷）。
fn verify_files_against_manifest(
    dir: &Path,
    manifest: &HashMap<String, String>,
    required: &[String],
) -> Result<()> {
    verify_manifest_covers(manifest, required)?;
    for name in required {
        let Some(expected) = manifest.get(name) else {
            return Err(anyhow!("SHA256SUMS 未列出必需资产 {name}"));
        };
        let path = dir.join(name);
        let actual = sha256_file(&path)?;
        verify_sha256(&actual, expected).map_err(|error| anyhow!("{name} 校验失败：{error}"))?;
    }
    Ok(())
}

/// 临时文件成功后原子改名到最终路径（同目录同卷）。
fn commit_part(part: &Path, target: &Path) -> Result<()> {
    if target.exists() {
        std::fs::remove_file(target)
            .with_context(|| format!("删除旧文件失败：{}", target.display()))?;
    }
    std::fs::rename(part, target)
        .with_context(|| format!("重命名 {} -> {} 失败", part.display(), target.display()))
}

/// 用 curl 流式下载到 `.part`；HTTP 失败、字节数不符都明确报错。
/// FAM-13：已有 `.part` 小于期望大小时 `curl -C -` 续传；失败回退整包。
fn download_asset(url: &str, part: &Path, expected_size: u64, timeout: Duration) -> Result<()> {
    let existing = std::fs::metadata(part).map(|meta| meta.len()).unwrap_or(0);
    let can_resume = existing > 0 && (expected_size == 0 || existing < expected_size);
    if !can_resume {
        let _ = std::fs::remove_file(part);
    }
    let max_time = timeout.as_secs().to_string();
    let run = |resume: bool| -> Result<()> {
        let mut command = curl_command();
        command
            .args(["--fail", "--location", "--silent", "--show-error"])
            .args(["--retry", "3", "--retry-delay", "2"])
            .args(["--connect-timeout", "30"])
            .args(["--max-time", max_time.as_str()])
            .args(["--user-agent", USER_AGENT]);
        if resume {
            command.args(["--continue-at", "-"]);
        }
        command
            .arg("--output")
            .arg(part)
            .arg("--")
            .arg(url);
        let status = command
            .status()
            .with_context(|| format!("调用 curl 下载失败：{url}"))?;
        if !status.success() {
            return Err(anyhow!(
                "下载 {url} 失败（curl 退出码 {:?}）",
                status.code()
            ));
        }
        Ok(())
    };
    if let Err(first) = run(can_resume) {
        if can_resume {
            let _ = std::fs::remove_file(part);
            run(false).with_context(|| format!("续传回退整包失败：{url}"))?;
        } else {
            let _ = std::fs::remove_file(part);
            return Err(first);
        }
    }
    let actual_size = std::fs::metadata(part)
        .with_context(|| format!("读取下载文件失败：{}", part.display()))?
        .len();
    if expected_size > 0 && actual_size != expected_size {
        let _ = std::fs::remove_file(part);
        return Err(anyhow!(
            "下载字节数不符：期望 {expected_size}，实际 {actual_size}（{url}）"
        ));
    }
    Ok(())
}

fn emit_progress(app: &AppHandle, index: usize, total: usize, asset: &UpdateAsset) {
    let ratio = if total == 0 {
        1.0
    } else {
        (index as f64 / total as f64).min(1.0)
    };
    let _ = app.emit(
        "update-progress",
        serde_json::json!({
            "ratio": ratio,
            "index": index,
            "total": total,
            "file": asset.name,
            "bytes": asset.size,
        }),
    );
}

#[cfg(windows)]
pub fn launch_installer(exe: &Path) -> Result<()> {
    use std::os::windows::process::CommandExt;
    const DETACHED_PROCESS: u32 = 0x0000_0008;
    const CREATE_NEW_PROCESS_GROUP: u32 = 0x0000_0200;
    let mut command = std::process::Command::new(exe);
    command
        .args(installer_args())
        .creation_flags(DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP);
    command
        .spawn()
        .map_err(|e| anyhow!("启动安装器失败 {}: {e}", exe.display()))?;
    Ok(())
}

#[cfg(not(windows))]
pub fn launch_installer(exe: &Path) -> Result<()> {
    let mut command = std::process::Command::new(exe);
    command.args(installer_args());
    command
        .spawn()
        .map_err(|e| anyhow!("启动安装器失败 {}: {e}", exe.display()))?;
    Ok(())
}

/// FAM-13：安装前磁盘预检。Windows 直接问 kernel32，避免 PowerShell 启动开销。
#[cfg(windows)]
fn available_disk_bytes(path: &Path) -> Option<u64> {
    use std::os::windows::ffi::OsStrExt;
    #[link(name = "kernel32")]
    extern "system" {
        fn GetDiskFreeSpaceExW(
            lpDirectoryName: *const u16,
            lpFreeBytesAvailableToCaller: *mut u64,
            lpTotalNumberOfBytes: *mut u64,
            lpTotalNumberOfFreeBytes: *mut u64,
        ) -> i32;
    }
    let mut wide: Vec<u16> = path.as_os_str().encode_wide().collect();
    wide.push(0);
    let mut free = 0u64;
    let ok = unsafe {
        GetDiskFreeSpaceExW(
            wide.as_ptr(),
            &mut free,
            std::ptr::null_mut(),
            std::ptr::null_mut(),
        )
    };
    (ok != 0).then_some(free)
}

#[cfg(not(windows))]
fn available_disk_bytes(_path: &Path) -> Option<u64> {
    None
}

fn ensure_disk_space(path: &Path, required: u64) -> Result<()> {
    let margin = 256 * 1024 * 1024;
    let need = required.saturating_add(margin);
    if let Some(free) = available_disk_bytes(path) {
        if free < need {
            return Err(anyhow!(
                "磁盘空间不足：更新需要约 {:.1} MiB（含预留），{} 当前可用 {:.1} MiB",
                need as f64 / 1_048_576.0,
                path.display(),
                free as f64 / 1_048_576.0
            ));
        }
    }
    Ok(())
}

/// 下载完整资产集 → 逐文件按 SHA256SUMS 校验 → 发事件 → `/S /RELAUNCH` 安装。
pub fn install_update(app: AppHandle, info: UpdateInfo) -> std::result::Result<(), String> {
    run_install(&app, &info).map_err(|error| format!("{error:#}"))
}

fn run_install(app: &AppHandle, info: &UpdateInfo) -> Result<()> {
    let plan = plan_assets(&info.version, &info.assets).context("更新资产集校验失败")?;
    let dir = updates_dir(&plan.version)?;
    ensure_disk_space(&dir, info.total_bytes)?;
    let timeout = update_timeout();
    let required = plan.required_names();
    let total = required.len() + 2;

    // SHA256SUMS 虽小，也要走临时文件 + 原子改名，保持同一落盘契约。
    let sums_part = dir.join(format!("{SUMS_NAME}.part"));
    download_asset(&plan.sums.url, &sums_part, plan.sums.size, timeout)?;
    commit_part(&sums_part, &dir.join(SUMS_NAME))?;
    emit_progress(app, 1, total, &plan.sums);

    let sig_part = dir.join(format!("{SUMS_SIG_NAME}.part"));
    download_asset(&plan.signature.url, &sig_part, plan.signature.size, timeout)?;
    commit_part(&sig_part, &dir.join(SUMS_SIG_NAME))?;
    crate::family_update::verify_sums_signature(&dir, SUMS_NAME)
        .context("发布清单验签失败")?;
    emit_progress(app, 2, total, &plan.signature);

    let manifest =
        parse_sums(&std::fs::read_to_string(dir.join(SUMS_NAME)).context("读取 SHA256SUMS 失败")?)?;
    verify_manifest_covers(&manifest, &required)?;

    for (position, asset) in plan.required_assets().into_iter().enumerate() {
        let part = dir.join(format!("{}.part", asset.name));
        download_asset(&asset.url, &part, asset.size, timeout)?;
        let actual = sha256_file(&part)?;
        let Some(expected) = manifest.get(&asset.name) else {
            let _ = std::fs::remove_file(&part);
            return Err(anyhow!("SHA256SUMS 未列出必需资产 {}", asset.name));
        };
        if !actual.eq_ignore_ascii_case(expected) {
            let _ = std::fs::remove_file(&part);
            return Err(anyhow!(
                "{} SHA256 不匹配：期望 {expected}，实际 {actual}",
                asset.name
            ));
        }
        commit_part(&part, &dir.join(&asset.name))?;
        emit_progress(app, position + 3, total, asset);
    }

    // 落盘后再按清单复核一遍磁盘实体，任一缺失/不符都不启动安装器。
    verify_files_against_manifest(&dir, &manifest, &required)?;

    log::info!(
        "更新资产集已下载并校验（{} 个文件），准备以 {:?} 启动安装器",
        required.len() + 1,
        installer_args()
    );
    if let Err(error) = app.emit(
        "update-installing",
        serde_json::json!({
            "message": "应用即将关闭，安装程序将自动完成更新并重新启动。",
            "version": plan.version,
            "files": required.len(),
        }),
    ) {
        log::warn!("广播 update-installing 失败：{error}");
    }

    let setup = dir.join(asset_name(&plan.version));
    let exe = std::env::current_exe().context("无法定位当前程序")?;
    let app_dir = exe
        .parent()
        .ok_or_else(|| anyhow!("无法定位安装目录"))?
        .to_path_buf();
    let port = app
        .try_state::<std::sync::Arc<crate::StartupStore>>()
        .and_then(|state| state.0.lock().ok().map(|guard| guard.port))
        .unwrap_or(0);
    let health = if port > 0 {
        format!("http://127.0.0.1:{port}/api/health")
    } else {
        String::new()
    };
    let result_file = dir.join(format!("installer-result-{}.json", plan.version));
    crate::family_update::launch_update_helper(
        &app_dir,
        &setup,
        &exe,
        &plan.version,
        &health,
        &result_file,
    )?;
    // 事件已发、助手已独立存活；将死的应用无法完成自动重启，交给助手。
    std::process::exit(0);
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn temp_dir(label: &str) -> PathBuf {
        let dir =
            std::env::temp_dir().join(format!("layered-updater-{label}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn fake_release(version: &str, names: &[&str]) -> GhRelease {
        let assets: Vec<serde_json::Value> = names
            .iter()
            .enumerate()
            .map(|(index, name)| {
                json!({
                    "name": name,
                    "browser_download_url": format!("https://example.test/{name}"),
                    "size": (index as u64) + 1,
                })
            })
            .collect();
        serde_json::from_value(json!({
            "tag_name": format!("v{version}"),
            "body": "notes",
            "assets": assets,
        }))
        .unwrap()
    }

    fn complete_names(version: &str) -> Vec<String> {
        vec![
            asset_name(version),
            format!("{DATA_PREFIX}001"),
            format!("{DATA_PREFIX}002"),
            SUMS_NAME.to_string(),
            SUMS_SIG_NAME.to_string(),
        ]
    }

    fn names_as_refs(names: &[String]) -> Vec<&str> {
        names.iter().map(String::as_str).collect()
    }

    #[test]
    fn installer_args_contains_silent_and_relaunch() {
        let args = installer_args();
        assert_eq!(args, vec!["/S", "/RELAUNCH"]);
    }

    #[test]
    fn asset_name_is_full_installer_only() {
        assert_eq!(asset_name("0.1.0"), "Layered-Compact-Setup-v0.1.0.exe");
        let name = asset_name("1.2.3");
        assert!(!name.contains("delta"));
        assert!(!name.contains("incremental"));
    }

    #[test]
    fn version_comparison_handles_padding() {
        assert_eq!(compare_versions("0.2.0", "0.1.9"), Ordering::Greater);
        assert_eq!(compare_versions("0.1.0", "0.1"), Ordering::Equal);
        assert_eq!(compare_versions("1.0.0", "2.0.0"), Ordering::Less);
        assert_eq!(compare_versions("bad", "0.1.0"), Ordering::Less);
    }

    #[test]
    fn verify_sha256_accepts_hash_only_and_hash_with_filename() {
        let actual = "aabbccdd";
        assert!(verify_sha256(actual, "AABBCCDD").is_ok());
        assert!(verify_sha256(actual, "aabbccdd  Layered-Compact-Setup-v0.1.0.exe").is_ok());
        assert!(verify_sha256(actual, "deadbeef").is_err());
        assert!(verify_sha256(actual, "").is_err());
    }

    #[test]
    fn sha256_file_matches_known_value() {
        let dir = temp_dir("sha256");
        let file = dir.join("sample.bin");
        std::fs::write(&file, b"abc").unwrap();
        let hash = sha256_file(&file).unwrap();
        assert_eq!(
            hash,
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        );
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn resolve_assets_accepts_complete_set_and_ignores_noise() {
        let mut names = complete_names("0.2.0");
        names.push("app-v0.2.0.zip".to_string());
        names.push("Layered-Compact-Setup-v0.2.0.exe.sha256".to_string());
        let refs = names_as_refs(&names);
        let info = resolve_assets(fake_release("0.2.0", &refs)).unwrap();

        assert_eq!(info.version, "0.2.0");
        assert_eq!(info.notes, "notes");
        assert_eq!(info.volume_count, 2);
        assert_eq!(info.assets.len(), 5);
        assert_eq!(info.assets[0].name, asset_name("0.2.0"));
        assert_eq!(info.assets[1].name, format!("{DATA_PREFIX}001"));
        assert_eq!(info.assets[2].name, format!("{DATA_PREFIX}002"));
        assert_eq!(info.assets[3].name, SUMS_NAME);
        assert_eq!(info.assets[4].name, SUMS_SIG_NAME);
        assert_eq!(info.total_bytes, 1 + 2 + 3 + 4 + 5);
    }

    #[test]
    fn resolve_assets_rejects_missing_setup_without_fallback() {
        // 只有增量 zip / 分卷 / 清单：绝不回退到任意 exe 或 zip。
        let names = vec![
            "app-v0.2.0.zip".to_string(),
            format!("{DATA_PREFIX}001"),
            SUMS_NAME.to_string(),
        ];
        let refs = names_as_refs(&names);
        assert!(resolve_assets(fake_release("0.2.0", &refs)).is_err());
    }

    #[test]
    fn resolve_assets_rejects_missing_first_volume() {
        let names = vec![
            asset_name("0.2.0"),
            format!("{DATA_PREFIX}002"),
            format!("{DATA_PREFIX}003"),
            SUMS_NAME.to_string(),
            SUMS_SIG_NAME.to_string(),
        ];
        let refs = names_as_refs(&names);
        let error = resolve_assets(fake_release("0.2.0", &refs))
            .unwrap_err()
            .to_string();
        assert!(error.contains("不连续"), "unexpected error: {error}");
    }

    #[test]
    fn resolve_assets_rejects_volume_gap() {
        let names = vec![
            asset_name("0.2.0"),
            format!("{DATA_PREFIX}001"),
            format!("{DATA_PREFIX}003"),
            SUMS_NAME.to_string(),
            SUMS_SIG_NAME.to_string(),
        ];
        let refs = names_as_refs(&names);
        let error = resolve_assets(fake_release("0.2.0", &refs))
            .unwrap_err()
            .to_string();
        assert!(error.contains("不连续"), "unexpected error: {error}");
    }

    #[test]
    fn resolve_assets_rejects_duplicate_volume_and_setup() {
        let names = vec![
            asset_name("0.2.0"),
            asset_name("0.2.0"),
            format!("{DATA_PREFIX}001"),
            SUMS_NAME.to_string(),
        ];
        let refs = names_as_refs(&names);
        assert!(resolve_assets(fake_release("0.2.0", &refs)).is_err());

        let names = vec![
            asset_name("0.2.0"),
            format!("{DATA_PREFIX}001"),
            format!("{DATA_PREFIX}001"),
            SUMS_NAME.to_string(),
        ];
        let refs = names_as_refs(&names);
        assert!(resolve_assets(fake_release("0.2.0", &refs)).is_err());
    }

    #[test]
    fn resolve_assets_rejects_missing_checksums() {
        let names = vec![
            asset_name("0.2.0"),
            format!("{DATA_PREFIX}001"),
            format!("{DATA_PREFIX}002"),
        ];
        let refs = names_as_refs(&names);
        let error = resolve_assets(fake_release("0.2.0", &refs))
            .unwrap_err()
            .to_string();
        assert!(error.contains(SUMS_NAME), "unexpected error: {error}");
    }

    #[test]
    fn plan_assets_rejects_unknown_exe_and_insecure_url() {
        let names = complete_names("0.2.0");
        let mut assets: Vec<UpdateAsset> = names
            .iter()
            .map(|name| UpdateAsset {
                name: name.clone(),
                url: format!("https://example.test/{name}"),
                size: 1,
            })
            .collect();
        assets.push(UpdateAsset {
            name: "other-installer.exe".into(),
            url: "https://example.test/other-installer.exe".into(),
            size: 1,
        });
        let error = plan_assets("0.2.0", &assets).unwrap_err().to_string();
        assert!(error.contains("未知文件"), "unexpected error: {error}");

        assets.pop();
        assets[0].url = "http://example.test/setup.exe".into();
        let error = plan_assets("0.2.0", &assets).unwrap_err().to_string();
        assert!(error.contains("https"), "unexpected error: {error}");
    }

    #[test]
    fn parse_sums_accepts_gnu_format_with_star_and_crlf() {
        let first = "a".repeat(64);
        let second = "b".repeat(64);
        let text = format!(
            "{first}  Layered-Compact-Setup-v0.1.0.exe\r\n# comment\r\n{second} *Layered-Compact-Data.7z.001\r\n"
        );
        let manifest = parse_sums(&text).unwrap();
        assert_eq!(manifest.len(), 2);
        assert_eq!(
            manifest
                .get("Layered-Compact-Setup-v0.1.0.exe")
                .map(String::as_str),
            Some(first.as_str())
        );
        assert_eq!(
            manifest
                .get("Layered-Compact-Data.7z.001")
                .map(String::as_str),
            Some(second.as_str())
        );
    }

    #[test]
    fn parse_sums_rejects_malformed_or_duplicate_entries() {
        assert!(parse_sums("").is_err());
        assert!(parse_sums("deadbeef  setup.exe").is_err());
        assert!(parse_sums(&"a".repeat(64)).is_err());
        let hash = "a".repeat(64);
        assert!(parse_sums(&format!("{hash}  dup.exe\n{hash}  dup.exe\n")).is_err());
        assert!(parse_sums(&format!("{hash}  a.exe extra\n")).is_err());
    }

    #[test]
    fn manifest_requires_exact_coverage() {
        let hash = "a".repeat(64);
        let mut manifest = HashMap::new();
        manifest.insert("setup.exe".to_string(), hash.clone());
        manifest.insert("data.7z.001".to_string(), hash.clone());
        assert!(verify_manifest_covers(
            &manifest,
            &["setup.exe".to_string(), "data.7z.001".to_string()]
        )
        .is_ok());
        assert!(verify_manifest_covers(&manifest, &["setup.exe".to_string()]).is_err());
        assert!(verify_manifest_covers(
            &manifest,
            &[
                "setup.exe".to_string(),
                "data.7z.001".to_string(),
                "data.7z.002".to_string()
            ]
        )
        .is_err());

        manifest.insert("extra.exe".to_string(), hash);
        assert!(verify_manifest_covers(
            &manifest,
            &["setup.exe".to_string(), "data.7z.001".to_string()]
        )
        .is_err());
    }

    #[test]
    fn files_are_verified_against_manifest() {
        let dir = temp_dir("files");
        let setup = dir.join("setup.exe");
        let volume = dir.join("data.7z.001");
        std::fs::write(&setup, b"setup-bytes").unwrap();
        std::fs::write(&volume, b"volume-bytes").unwrap();
        let required = vec!["setup.exe".to_string(), "data.7z.001".to_string()];
        let mut manifest = HashMap::new();
        manifest.insert("setup.exe".to_string(), sha256_file(&setup).unwrap());
        manifest.insert("data.7z.001".to_string(), sha256_file(&volume).unwrap());
        assert!(verify_files_against_manifest(&dir, &manifest, &required).is_ok());

        std::fs::write(&volume, b"tampered").unwrap();
        let error = verify_files_against_manifest(&dir, &manifest, &required)
            .unwrap_err()
            .to_string();
        assert!(error.contains("SHA256 不匹配"), "unexpected error: {error}");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn commit_part_is_atomic_final_rename() {
        let dir = temp_dir("commit");
        let part = dir.join("payload.part");
        let target = dir.join("payload.bin");
        std::fs::write(&part, b"first").unwrap();
        assert!(!target.exists());
        commit_part(&part, &target).unwrap();
        assert!(!part.exists());
        assert_eq!(std::fs::read(&target).unwrap(), b"first");

        std::fs::write(&part, b"second").unwrap();
        commit_part(&part, &target).unwrap();
        assert_eq!(std::fs::read(&target).unwrap(), b"second");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[cfg(windows)]
    #[test]
    fn download_asset_streams_local_file_to_part() {
        // transport 是系统 curl；缺失时跳过，不让单测依赖网络。
        if curl_command().arg("--version").output().is_err() {
            return;
        }
        let dir = temp_dir("download");
        let source = dir.join("source.bin");
        let part = dir.join("result.part");
        let payload = b"payload-bytes";
        std::fs::write(&source, payload).unwrap();
        let url = format!(
            "file:///{}",
            source.display().to_string().replace('\\', "/")
        );

        download_asset(&url, &part, payload.len() as u64, Duration::from_secs(30)).unwrap();
        assert_eq!(std::fs::read(&part).unwrap(), payload);

        let error = download_asset(&url, &part, 99, Duration::from_secs(30)).unwrap_err();
        assert!(
            error.to_string().contains("下载字节数不符"),
            "unexpected error: {error}"
        );
        assert!(!part.exists());
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn verifies_real_signature_when_fixture_present() {
        let Ok(dir) = std::env::var("LAYERED_TEST_SIG_DIR") else {
            return;
        };
        crate::family_update::verify_sums_signature(Path::new(&dir), SUMS_NAME)
            .expect("真实签名应通过校验");
    }

    #[test]
    fn plan_assets_orders_volumes_and_reports_total() {
        let names = complete_names("0.2.0");
        let assets: Vec<UpdateAsset> = names
            .iter()
            .map(|name| UpdateAsset {
                name: name.clone(),
                url: format!("https://example.test/{name}"),
                size: 10,
            })
            .collect();
        let plan = plan_assets("0.2.0", &assets).unwrap();
        assert_eq!(plan.volumes.len(), 2);
        assert_eq!(plan.volumes[0].name, format!("{DATA_PREFIX}001"));
        assert_eq!(plan.volumes[1].name, format!("{DATA_PREFIX}002"));
        assert_eq!(plan.total_bytes(), 50);
        assert_eq!(plan.required_names().len(), 3);
    }

    #[test]
    fn family_update_base_accepts_https_and_loopback_only() {
        assert_eq!(
            family_normalize_base(" https://mirror.example/family/ "),
            Some("https://mirror.example/family".to_string())
        );
        assert_eq!(
            family_normalize_base("http://127.0.0.1:9001"),
            Some("http://127.0.0.1:9001".to_string())
        );
        assert!(family_normalize_base("http://evil.example").is_none());
        assert!(family_normalize_base("https://x/../y").is_none());
        assert!(family_normalize_base("https://x/a b").is_none());
    }

    #[test]
    fn disk_space_precheck_rejects_impossible_request() {
        let dir = temp_dir("space");
        assert!(ensure_disk_space(&dir, 1).is_ok());
        let error = ensure_disk_space(&dir, u64::MAX).unwrap_err().to_string();
        assert!(error.contains("磁盘空间不足"), "{error}");
        let _ = std::fs::remove_dir_all(&dir);
    }
}

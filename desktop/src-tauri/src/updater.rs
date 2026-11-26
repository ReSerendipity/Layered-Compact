//! 单一完整包更新路线：官网与客户端「检查更新」下载同一个完整 NSIS exe。
//!
//! 全链路七步中本模块负责第 4/6/7 步的 Rust 侧：
//! - 解析 Release 资产（只认精确 exe 名，不回退增量 zip）；
//! - 计算安装器参数 `/S /RELAUNCH`（自写 NSIS 不认官方 `/ARGS`，见 ADR）；
//! - 以独立进程组启动安装器，使壳被 KillRunning 杀掉后安装器继续存活；
//! - 安装器装完按 /RELAUNCH 自动拉起应用（第 7 步）。
//!
//! 纯函数（asset / args / sha256 校验）带单测，不依赖网络即可验收。

use anyhow::{anyhow, Result};
use sha2::{Digest, Sha256};
use std::path::Path;

/// Release 资产模板：只认这一个完整 exe，与官网下载地址一致。
pub const ASSET_TEMPLATE: &str = "Layered-Compact-Setup-v{version}.exe";

/// 安装器参数：/S 静默 + /RELAUNCH 让安装器装完自动拉起应用。
/// 与 scripts/installer/setup.nsi 的 `${StrStr} $CMDLINE "/RELAUNCH"` 成对。
pub fn installer_args() -> Vec<&'static str> {
    vec!["/S", "/RELAUNCH"]
}

/// 解析版本 → 资产文件名（单一路线契约，不再回退增量包）。
pub fn asset_name(version: &str) -> String {
    ASSET_TEMPLATE.replace("{version}", version)
}

/// 计算文件 SHA256（小写 hex），供下载后校验完整包。
pub fn sha256_file(path: &Path) -> Result<String> {
    let bytes = std::fs::read(path)
        .map_err(|e| anyhow!("读取安装包失败 {}: {e}", path.display()))?;
    let mut hasher = Sha256::new();
    hasher.update(&bytes);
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
        return Err(anyhow!("SHA256 不匹配: expected={expected}, actual={actual_hex}"));
    }
    Ok(())
}

/// 以独立进程组启动 NSIS 静默安装器：应用有序退出后它必须继续存活。
#[cfg(windows)]
pub fn launch_installer(exe: &Path) -> Result<()> {
    use std::os::windows::process::CommandExt;
    const DETACHED_PROCESS: u32 = 0x0000_0008;
    const CREATE_NEW_PROCESS_GROUP: u32 = 0x0000_0200;
    let mut cmd = std::process::Command::new(exe);
    cmd.args(installer_args())
        .creation_flags(DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP);
    cmd.spawn()
        .map_err(|e| anyhow!("启动安装器失败 {}: {e}", exe.display()))?;
    Ok(())
}

#[cfg(not(windows))]
pub fn launch_installer(exe: &Path) -> Result<()> {
    let mut cmd = std::process::Command::new(exe);
    cmd.args(installer_args());
    cmd.spawn()
        .map_err(|e| anyhow!("启动安装器失败 {}: {e}", exe.display()))?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn installer_args_contains_silent_and_relaunch() {
        let args = installer_args();
        assert_eq!(args, vec!["/S", "/RELAUNCH"]);
    }

    #[test]
    fn asset_name_is_full_installer_only() {
        assert_eq!(
            asset_name("0.1.0"),
            "Layered-Compact-Setup-v0.1.0.exe"
        );
        // 单一路线：资产名不含 zip / delta / incremental。
        let name = asset_name("1.2.3");
        assert!(!name.contains("zip"));
        assert!(!name.contains("delta"));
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
        let dir = std::env::temp_dir().join(format!("layered-sha256-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let file = dir.join("sample.bin");
        std::fs::write(&file, b"abc").unwrap();
        let hash = sha256_file(&file).unwrap();
        // sha256("abc") = ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad
        assert_eq!(hash, "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
        std::fs::remove_file(&file).unwrap();
        std::fs::remove_dir(&dir).unwrap();
    }
}

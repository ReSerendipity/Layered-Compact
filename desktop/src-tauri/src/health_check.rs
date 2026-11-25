use anyhow::{anyhow, Result};
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;
use std::io::{Read, Write};
use std::net::TcpStream;
use std::time::{Duration, Instant};

/// `/api/health` 响应（非 200 或不可解析即视为未就绪）。
#[derive(Debug, Clone, Default, Deserialize, Serialize)]
pub struct HealthPayload {
    #[serde(default)]
    pub status: String,
    #[serde(default)]
    pub version: String,
    #[serde(default)]
    pub mode: String,
    #[serde(default)]
    pub workspace: String,
    #[serde(default)]
    pub models: BTreeMap<String, String>,
}

/// `/api/models` 中某模型的一条缺失项。
#[derive(Debug, Clone, Default, Deserialize, Serialize)]
pub struct MissingItem {
    #[serde(default)]
    pub item: String,
    #[serde(default)]
    pub path: String,
    #[serde(default)]
    pub hint: String,
}

/// `/api/models` 的单个模型条目（只取壳关心的字段）。
#[derive(Debug, Clone, Default, Deserialize, Serialize)]
pub struct ModelEntry {
    #[serde(default)]
    pub id: String,
    #[serde(default)]
    pub state: String,
    #[serde(default)]
    pub state_reason: String,
    #[serde(default)]
    pub missing: Vec<MissingItem>,
}

/// `/api/models` 响应。
#[derive(Debug, Clone, Default, Deserialize, Serialize)]
pub struct ModelsPayload {
    #[serde(default)]
    pub models: Vec<ModelEntry>,
}

/// 壳侧就绪快照：`ready` 只看核心 See-Through 预检，不把 DEMO 当成真实就绪。
#[derive(Debug, Clone, Default)]
pub struct Readiness {
    pub version: String,
    pub mode: String,
    pub workspace: String,
    pub ready: bool,
    pub missing: Vec<String>,
    pub models: BTreeMap<String, String>,
}

/// 极简本机 HTTP GET：只连 127.0.0.1，读完整响应后拆头/体。
///
/// 不引入 reqwest/tokio：健康检查只访问本机明文 HTTP，减少壳的依赖面与构建时间。
pub fn fetch_health(port: u16, timeout: Duration) -> Result<HealthPayload> {
    let body = http_get(port, "/api/health", timeout)?;
    serde_json::from_str(&body)
        .map_err(|e| anyhow!("解析 /api/health 失败：{e}；响应体前 160 字符：{}", snippet(&body)))
}

pub fn fetch_models(port: u16, timeout: Duration) -> Result<ModelsPayload> {
    let body = http_get(port, "/api/models", timeout)?;
    serde_json::from_str(&body)
        .map_err(|e| anyhow!("解析 /api/models 失败：{e}；响应体前 160 字符：{}", snippet(&body)))
}

fn http_get(port: u16, path: &str, timeout: Duration) -> Result<String> {
    let raw = http_get_raw(port, path, timeout)?;
    parse_http_body(&raw)
}

fn http_get_raw(port: u16, path: &str, timeout: Duration) -> Result<String> {
    let addr = std::net::SocketAddr::from(([127, 0, 0, 1], port));
    let mut stream = TcpStream::connect_timeout(&addr, timeout)?;
    stream.set_read_timeout(Some(timeout))?;
    stream.set_write_timeout(Some(timeout))?;
    let request = format!(
        "GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\nAccept: application/json\r\n\r\n"
    );
    stream.write_all(request.as_bytes())?;
    let mut raw = String::new();
    stream.read_to_string(&mut raw)?;
    Ok(raw)
}

/// 校验状态行 200 并返回响应体；支持 Content-Length 与 chunked 两种编码。
pub fn parse_http_body(raw: &str) -> Result<String> {
    let (head, body) = raw
        .split_once("\r\n\r\n")
        .ok_or_else(|| anyhow!("响应缺少头部/正文分隔"))?;
    let status_line = head.lines().next().unwrap_or_default();
    if !status_line.starts_with("HTTP/") || !status_line.contains(" 200") {
        return Err(anyhow!("HTTP 状态异常：{status_line}"));
    }
    let chunked = head.lines().any(|line| {
        let lower = line.to_ascii_lowercase();
        lower.starts_with("transfer-encoding:") && lower.contains("chunked")
    });
    if chunked {
        let mut out = String::new();
        let mut rest = body;
        loop {
            let Some((size_line, tail)) = rest.split_once("\r\n") else {
                return Err(anyhow!("chunked 响应截断"));
            };
            let size = usize::from_str_radix(size_line.trim(), 16)
                .map_err(|e| anyhow!("chunked 长度非法：{e}"))?;
            if size == 0 {
                break;
            }
            if tail.len() < size {
                return Err(anyhow!("chunked 数据不足"));
            }
            out.push_str(&tail[..size]);
            rest = tail[size..].strip_prefix("\r\n").unwrap_or(&tail[size..]);
        }
        return Ok(out);
    }
    Ok(body.to_string())
}

fn snippet(body: &str) -> String {
    body.chars().take(160).collect()
}

/// 从两个响应推导壳侧就绪状态（纯函数，便于离线断言）。
pub fn derive_readiness(health: &HealthPayload, models: Option<&ModelsPayload>) -> Readiness {
    let entry = models.and_then(|payload| payload.models.iter().find(|m| m.id == "seethrough"));
    let ready = entry.map(|m| m.state == "READY").unwrap_or(false);
    let missing = entry
        .map(|m| {
            m.missing
                .iter()
                .filter(|item| !item.item.is_empty())
                .map(|item| match &item.path {
                    path if !path.is_empty() => format!("{}（{}）", item.item, path),
                    _ => item.item.clone(),
                })
                .collect()
        })
        .unwrap_or_default();
    Readiness {
        version: health.version.clone(),
        mode: health.mode.clone(),
        workspace: health.workspace.clone(),
        ready,
        missing,
        models: health.models.clone(),
    }
}

/// 轮询直到 `/api/health` 可解析；随后取 `/api/models` 计算 NOT_READY 缺失清单。
/// `/api/models` 取不到不阻塞启动，只把 ready 记为 false。
pub fn wait_for_ready(port: u16, timeout: Duration) -> Result<Readiness> {
    let start = Instant::now();
    let mut last_error = String::from("尚未发起请求");
    while start.elapsed() < timeout {
        match fetch_health(port, Duration::from_secs(3)) {
            Ok(health) => {
                let models = fetch_models(port, Duration::from_secs(3)).ok();
                if models.is_none() {
                    log::warn!("健康端点已响应，但 /api/models 暂不可用（按 NOT_READY 处理）");
                }
                return Ok(derive_readiness(&health, models.as_ref()));
            }
            Err(e) => {
                last_error = format!("{e:#}");
                std::thread::sleep(Duration::from_millis(500));
            }
        }
    }
    Err(anyhow!("服务启动超时（{}s）：{last_error}", timeout.as_secs()))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_plain_200_body() {
        let raw = "HTTP/1.1 200 OK\r\ncontent-type: application/json\r\ncontent-length: 44\r\n\r\n{\"ready\": false, \"missing_weights\": [\"x\"]}";
        let body = parse_http_body(raw).unwrap();
        assert!(body.contains("\"ready\": false"));
    }

    #[test]
    fn rejects_non_200() {
        let raw = "HTTP/1.1 503 Service Unavailable\r\ncontent-length: 0\r\n\r\n";
        assert!(parse_http_body(raw).is_err());
    }

    #[test]
    fn decodes_chunked_body() {
        let raw = "HTTP/1.1 200 OK\r\ntransfer-encoding: chunked\r\n\r\n7\r\n{\"ready\r\n4\r\n\":1}\r\n0\r\n\r\n";
        let body = parse_http_body(raw).unwrap();
        assert_eq!(body.replace("\r\n", ""), "{\"ready\":1}");
    }

    #[test]
    fn missing_header_separator_is_error() {
        assert!(parse_http_body("HTTP/1.1 200 OK").is_err());
    }

    #[test]
    fn readiness_requires_core_seethrough_state() {
        let health: HealthPayload = serde_json::from_str(
            r#"{"status":"ok","version":"0.1.0","mode":"CODE_READY_MODEL_UNTESTED",
                "workspace":"C:\\w","models":{"seethrough":"NOT_READY","demo":"READY"}}"#,
        )
        .unwrap();
        let models: ModelsPayload = serde_json::from_str(
            r#"{"models":[{"id":"seethrough","state":"NOT_READY","missing":[
                    {"item":"weights.layerdiff","path":"C:\\m\\layerdiff3d"},
                    {"item":"weights.marigold","path":"C:\\m\\marigold"}]},
                {"id":"demo","state":"READY","missing":[]}]}"#,
        )
        .unwrap();
        let readiness = derive_readiness(&health, Some(&models));
        assert_eq!(readiness.version, "0.1.0");
        assert!(!readiness.ready);
        assert_eq!(readiness.missing.len(), 2);
        assert!(readiness.missing[0].starts_with("weights.layerdiff"));
    }

    #[test]
    fn readiness_true_only_when_state_read() {
        let health: HealthPayload =
            serde_json::from_str(r#"{"status":"ok","version":"0.1.0","models":{"seethrough":"READY"}}"#)
                .unwrap();
        let models: ModelsPayload =
            serde_json::from_str(r#"{"models":[{"id":"seethrough","state":"READY","missing":[]}]}"#)
                .unwrap();
        let readiness = derive_readiness(&health, Some(&models));
        assert!(readiness.ready);
        assert!(readiness.missing.is_empty());
    }

    #[test]
    fn readiness_false_without_models_payload() {
        let health: HealthPayload =
            serde_json::from_str(r#"{"status":"ok","version":"0.1.0"}"#).unwrap();
        let readiness = derive_readiness(&health, None);
        assert!(!readiness.ready);
        assert!(readiness.missing.is_empty());
    }
}

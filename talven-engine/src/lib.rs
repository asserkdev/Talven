//! Talven's small, local-only engine contract.
//!
//! The Python desktop client can use this process without embedding Rust or
//! opening a network port.  Requests and events are JSON Lines over standard
//! input/output, which keeps the first runtime boundary easy to audit and
//! portable to a future desktop UI.

use serde::{Deserialize, Serialize};
use std::fs;
use std::fs::OpenOptions;
use std::io::{Read, Write};
use std::net::{Shutdown, TcpStream};
use std::path::Path;
use std::process::{Command, Stdio};
use std::time::Duration;

#[cfg(windows)]
use std::os::windows::process::CommandExt;

#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

pub const ENGINE_NAME: &str = "talven-engine";
pub const ENGINE_VERSION: &str = env!("CARGO_PKG_VERSION");

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ModelRole {
    Coding,
    Reasoning,
    Vision,
    ImageGeneration,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ModelState {
    Stopped,
    Loading,
    Ready,
    Failed,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ModelRecord {
    pub id: String,
    pub label: String,
    pub role: ModelRole,
    pub state: ModelState,
    pub endpoint: Option<String>,
    #[serde(default)]
    pub pid: Option<u32>,
    pub model_ref: Option<String>,
    pub estimated_ram_mib: u32,
    pub detail: String,
    /// Native context window requested from the local runtime.
    #[serde(default = "default_context_size")]
    pub context_size: u32,
    /// CPU threads requested from the local runtime.
    #[serde(default = "default_threads")]
    pub threads: u32,
}

fn default_context_size() -> u32 {
    4096
}

fn default_threads() -> u32 {
    8
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct EngineState {
    pub product: String,
    pub engine: String,
    pub version: String,
    pub models: Vec<ModelRecord>,
}

impl Default for EngineState {
    fn default() -> Self {
        Self {
            product: "Talven".to_owned(),
            engine: ENGINE_NAME.to_owned(),
            version: ENGINE_VERSION.to_owned(),
            models: vec![
                ModelRecord {
                    id: "coding".to_owned(),
                    label: "Qwen2.5-Coder 7B".to_owned(),
                    role: ModelRole::Coding,
                    state: ModelState::Stopped,
                    // Talven deliberately uses a new port.  The former app's
                    // server (often on 8080) is never adopted or terminated.
                    endpoint: Some("http://127.0.0.1:8081".to_owned()),
                    pid: None,
                    model_ref: Some("Qwen/Qwen2.5-Coder-7B-Instruct-GGUF:q5_k_m".to_owned()),
                    estimated_ram_mib: 7_500,
                    detail: "Recommended default coding model; not installed yet".to_owned(),
                    context_size: 4096,
                    threads: 8,
                },
                ModelRecord {
                    id: "reasoning".to_owned(),
                    label: "Phi-4 14B".to_owned(),
                    role: ModelRole::Reasoning,
                    state: ModelState::Stopped,
                    endpoint: Some("http://127.0.0.1:8082".to_owned()),
                    pid: None,
                    model_ref: Some("microsoft/phi-4 (GGUF Q4 required)".to_owned()),
                    estimated_ram_mib: 14_000,
                    detail: "Manual adviser only; not installed yet".to_owned(),
                    context_size: 4096,
                    threads: 8,
                },
                ModelRecord {
                    id: "vision".to_owned(),
                    label: "Moondream Vision".to_owned(),
                    role: ModelRole::Vision,
                    state: ModelState::Stopped,
                    endpoint: Some("http://127.0.0.1:18420".to_owned()),
                    pid: None,
                    model_ref: Some("Moondream 1.4B GGUF".to_owned()),
                    estimated_ram_mib: 1_600,
                    detail: "Attachment-only local vision companion".to_owned(),
                    context_size: 2048,
                    threads: 4,
                },
                ModelRecord {
                    id: "image_generation".to_owned(),
                    label: "Local image generation".to_owned(),
                    role: ModelRole::ImageGeneration,
                    state: ModelState::Stopped,
                    endpoint: None,
                    pid: None,
                    model_ref: None,
                    estimated_ram_mib: 0,
                    detail: "No compatible local image generator is configured".to_owned(),
                    context_size: 0,
                    threads: 0,
                },
            ],
        }
    }
}

impl EngineState {
    pub fn load_or_default(path: &Path) -> Self {
        fs::read_to_string(path)
            .ok()
            .and_then(|content| serde_json::from_str::<Self>(&content).ok())
            .filter(|state| state.product == "Talven")
            .unwrap_or_default()
    }

    pub fn save(&self, path: &Path) -> Result<(), String> {
        let parent = path
            .parent()
            .ok_or_else(|| "Catalog has no parent folder".to_owned())?;
        fs::create_dir_all(parent).map_err(|error| error.to_string())?;
        let data = serde_json::to_string_pretty(self).map_err(|error| error.to_string())?;
        // Atomic replace: a crash or a concurrent reader must never observe a
        // half-written catalogue.  Write a sibling temp file, then rename.
        let temp = path.with_extension(format!("json.{}.tmp", std::process::id()));
        fs::write(&temp, &data).map_err(|error| error.to_string())?;
        match fs::rename(&temp, path) {
            Ok(()) => Ok(()),
            Err(rename_error) => {
                // Windows can refuse a replace while another process holds the
                // target open; retry briefly, then fall back to a direct write.
                for _ in 0..5 {
                    std::thread::sleep(Duration::from_millis(25));
                    if fs::rename(&temp, path).is_ok() {
                        return Ok(());
                    }
                    if fs::write(path, &data).is_ok() {
                        let _ = fs::remove_file(&temp);
                        return Ok(());
                    }
                }
                let _ = fs::remove_file(&temp);
                Err(rename_error.to_string())
            }
        }
    }
}

#[derive(Debug, Deserialize)]
pub struct Request {
    pub id: Option<String>,
    pub action: String,
    pub models: Option<Vec<ModelRecord>>,
    pub model_id: Option<String>,
}

#[derive(Debug, Serialize)]
pub struct Response {
    pub id: Option<String>,
    pub ok: bool,
    pub event: &'static str,
    pub state: Option<EngineState>,
    pub error: Option<String>,
}

pub fn handle_request(state: &mut EngineState, request: Request) -> Response {
    match request.action.as_str() {
        "health" | "status" | "models" => Response {
            id: request.id,
            ok: true,
            event: "engine_status",
            state: Some(state.clone()),
            error: None,
        },
        "replace_models" => match request.models {
            Some(models) => {
                state.models = models;
                Response {
                    id: request.id,
                    ok: true,
                    event: "models_updated",
                    state: Some(state.clone()),
                    error: None,
                }
            }
            None => Response {
                id: request.id,
                ok: false,
                event: "engine_error",
                state: None,
                error: Some("replace_models requires a models array".to_owned()),
            },
        },
        "start_model" => match request.model_id {
            Some(id) => start_model(state, request.id, &id),
            None => engine_error(request.id, "start_model requires model_id"),
        },
        "stop_model" => match request.model_id {
            Some(id) => stop_model(state, request.id, &id),
            None => engine_error(request.id, "stop_model requires model_id"),
        },
        "refresh_model_health" => {
            refresh_model_health(state);
            Response {
                id: request.id,
                ok: true,
                event: "model_health_updated",
                state: Some(state.clone()),
                error: None,
            }
        }
        _ => Response {
            id: request.id,
            ok: false,
            event: "engine_error",
            state: None,
            error: Some(format!("Unknown Talven engine action: {}", request.action)),
        },
    }
}

fn engine_error(id: Option<String>, message: impl Into<String>) -> Response {
    Response {
        id,
        ok: false,
        event: "engine_error",
        state: None,
        error: Some(message.into()),
    }
}

/// Perform a bounded local HTTP/1.0 GET and return (status code, body).
///
/// Reads at most 16 KiB, which is enough for llama.cpp's health/status JSON
/// while keeping a misbehaving local server from blocking the engine.
fn http_get(address: &str, path: &str) -> Option<(u16, String)> {
    use std::net::ToSocketAddrs;
    let timeout = Duration::from_millis(900);
    let socket = address.to_socket_addrs().ok()?.next()?;
    let mut stream = TcpStream::connect_timeout(&socket, timeout).ok()?;
    let _ = stream.set_read_timeout(Some(timeout));
    let _ = stream.set_write_timeout(Some(timeout));
    let request = format!(
        "GET {path} HTTP/1.0\r\nHost: 127.0.0.1\r\nAccept: application/json\r\nConnection: close\r\n\r\n"
    );
    stream.write_all(request.as_bytes()).ok()?;
    let mut response = Vec::new();
    let mut buffer = [0_u8; 1024];
    loop {
        match stream.read(&mut buffer) {
            Ok(0) => break,
            Ok(read) => {
                response.extend_from_slice(&buffer[..read]);
                if response.len() >= 16 * 1024 {
                    break;
                }
            }
            Err(_) => break,
        }
    }
    let _ = stream.shutdown(Shutdown::Both);
    if response.is_empty() {
        return None;
    }
    let text = String::from_utf8_lossy(&response);
    let (head, body) = text.split_once("\r\n\r\n").unwrap_or((text.as_ref(), ""));
    let status_line = head.lines().next().unwrap_or("");
    let mut parts = status_line.split_whitespace();
    let protocol = parts.next().unwrap_or("");
    let code_text = parts.next().unwrap_or("");
    if !protocol.starts_with("HTTP/") || code_text.len() != 3 {
        return None;
    }
    let code = code_text.parse::<u16>().ok()?;
    Some((code, body.to_owned()))
}

/// Returns whether a local llama-compatible endpoint is actually serving.
///
/// A TCP connect alone is not readiness: a port can be open while the model is
/// still loading, and llama.cpp answers `/health` with 503 until weights are
/// resident.  Readiness validates both the `/health` response body and the
/// `/v1/models` model list.  The install pipeline additionally runs a bounded
/// smoke-test completion before activating a freshly installed model.
fn endpoint_ready(endpoint: &str) -> bool {
    let address = endpoint
        .strip_prefix("http://")
        .or_else(|| endpoint.strip_prefix("https://"))
        .and_then(|value| value.split('/').next())
        .filter(|value| value.contains(':'));
    let Some(address) = address else {
        return false;
    };
    let Some((health_code, health_body)) = http_get(address, "/health") else {
        return false;
    };
    if health_code != 200 {
        return false;
    }
    let health_lower = health_body.to_lowercase();
    if !(health_lower.contains("\"ok\"")
        || health_lower.contains("\"ready\"")
        || health_lower.contains("healthy")
        || health_lower.trim() == "ok")
    {
        return false;
    }
    let Some((models_code, models_body)) = http_get(address, "/v1/models") else {
        return false;
    };
    models_code == 200 && (models_body.contains("\"data\"") || models_body.contains("\"models\""))
}

fn model_log_path(model_id: &str) -> std::path::PathBuf {
    std::env::current_dir()
        .unwrap_or_else(|_| ".".into())
        .join("data")
        .join("logs")
        .join(format!("{model_id}.log"))
}

fn log_tail(model_id: &str) -> String {
    let Ok(content) = fs::read_to_string(model_log_path(model_id)) else {
        return "No runtime output has been recorded yet.".to_owned();
    };
    let lines: Vec<&str> = content
        .lines()
        .filter(|line| !line.trim().is_empty())
        .collect();
    let tail = lines.into_iter().rev().take(4).collect::<Vec<_>>();
    if tail.is_empty() {
        "The model process has not produced output yet.".to_owned()
    } else {
        tail.into_iter()
            .rev()
            .collect::<Vec<_>>()
            .join(" | ")
            .chars()
            .take(900)
            .collect()
    }
}

#[cfg(windows)]
fn process_running(pid: u32) -> bool {
    Command::new("tasklist")
        .args(["/FI", &format!("PID eq {pid}"), "/FO", "CSV", "/NH"])
        .output()
        .map(|output| {
            let text = String::from_utf8_lossy(&output.stdout);
            output.status.success()
                && text.contains(&pid.to_string())
                && !text.contains("No tasks are running")
        })
        .unwrap_or(false)
}

#[cfg(not(windows))]
fn process_running(_pid: u32) -> bool {
    false
}

/// Starts only language-model roles that Talven owns.  The process is launched
/// detached from the short-lived JSON-lines request process and its PID is saved
/// in the catalog, enabling later stop/health actions without touching unrelated
/// processes.
fn start_model(state: &mut EngineState, id: Option<String>, model_id: &str) -> Response {
    let Some(index) = state.models.iter().position(|model| model.id == model_id) else {
        return engine_error(id, "Unknown Talven model role");
    };
    let model = &state.models[index];
    let requested_context = model.context_size;
    let requested_threads = model.threads;
    if !matches!(model.role, ModelRole::Coding | ModelRole::Reasoning) {
        return engine_error(
            id,
            "This model role is configured externally and cannot be started by Talven yet",
        );
    }
    if model.endpoint.as_deref().is_some_and(endpoint_ready) {
        state.models[index].state = ModelState::Ready;
        state.models[index].detail = "Its local endpoint is already accepting requests.".to_owned();
        return Response {
            id,
            ok: true,
            event: "model_already_ready",
            state: Some(state.clone()),
            error: None,
        };
    }
    if let Some(pid) = state.models[index].pid {
        if !process_running(pid) {
            state.models[index].pid = None;
            state.models[index].state = ModelState::Failed;
            state.models[index].detail = format!(
                "The previous Talven model process (PID {pid}) exited before its endpoint became ready. Latest runtime output: {}",
                log_tail(model_id),
            );
        } else {
            state.models[index].state = ModelState::Loading;
            state.models[index].detail = format!(
                "Talven is waiting for this model's local endpoint. Latest runtime output: {}",
                log_tail(model_id),
            );
            return Response {
                id,
                ok: true,
                event: "model_start_pending",
                state: Some(state.clone()),
                error: None,
            };
        }
    }
    let Some(model_ref) = state.models[index]
        .model_ref
        .clone()
        .filter(|value| !value.trim().is_empty())
    else {
        return engine_error(
            id,
            "Choose a GGUF repository or local model path before starting this role",
        );
    };
    let Some(endpoint) = state.models[index].endpoint.clone() else {
        return engine_error(id, "Configure a local endpoint before starting this role");
    };
    let Some(port) = endpoint
        .rsplit(':')
        .next()
        .and_then(|value| value.parse::<u16>().ok())
    else {
        return engine_error(id, "The model endpoint must include a valid port");
    };
    let server = std::env::current_dir()
        .unwrap_or_else(|_| ".".into())
        .join("runtime")
        .join("llama")
        .join("llama-server.exe");
    if !server.is_file() {
        return engine_error(
            id,
            "Talven's local llama runtime is missing. Reinstall the runtime before starting a model.",
        );
    }
    let mut command = Command::new(server);
    let context_size = if requested_context >= 512 {
        requested_context
    } else {
        4096
    };
    let threads = if requested_threads >= 1 {
        requested_threads
    } else {
        8
    };
    command.args([
        "--host",
        "127.0.0.1",
        "--port",
        &port.to_string(),
        "--ctx-size",
        &context_size.to_string(),
        "--threads",
        &threads.to_string(),
        "--log-verbosity",
        "2",
    ]);
    if model_ref.to_ascii_lowercase().ends_with(".gguf") || Path::new(&model_ref).is_file() {
        command.args(["-m", &model_ref]);
    } else {
        command.args(["--hf-repo", &model_ref]);
    }
    let log_path = model_log_path(model_id);
    if let Some(parent) = log_path.parent() {
        if let Err(error) = fs::create_dir_all(parent) {
            return engine_error(
                id,
                format!("Talven could not create the model log folder: {error}"),
            );
        }
    }
    let mut log_file = match OpenOptions::new().create(true).append(true).open(&log_path) {
        Ok(file) => file,
        Err(error) => {
            return engine_error(id, format!("Talven could not open the model log: {error}"));
        }
    };
    let _ = writeln!(
        log_file,
        "\n===== Talven {} start request: role={}, endpoint={}, model={} =====",
        ENGINE_VERSION, model_id, endpoint, model_ref
    );
    let stderr_log = match log_file.try_clone() {
        Ok(file) => file,
        Err(error) => {
            return engine_error(
                id,
                format!("Talven could not prepare the model error log: {error}"),
            );
        }
    };
    // The short-lived JSON-lines engine must acknowledge a start request
    // immediately. A long-lived llama child must not inherit its request
    // input pipe, otherwise a desktop caller can wait forever while the
    // child downloads or loads a model.
    command
        .stdin(Stdio::null())
        .stdout(Stdio::from(log_file))
        .stderr(Stdio::from(stderr_log));
    #[cfg(windows)]
    command.creation_flags(CREATE_NO_WINDOW);
    match command.spawn() {
        Ok(child) => {
            state.models[index].pid = Some(child.id());
            state.models[index].state = ModelState::Loading;
            state.models[index].detail = format!(
                "Talven started the local model process (PID {}). Downloading or loading can take several minutes on first use. Output is saved to data/logs/{}.log.",
                child.id(),
                model_id
            );
            Response {
                id,
                ok: true,
                event: "model_started",
                state: Some(state.clone()),
                error: None,
            }
        }
        Err(error) => {
            state.models[index].state = ModelState::Failed;
            state.models[index].detail =
                format!("Talven could not start the local model process: {error}");
            Response {
                id,
                ok: false,
                event: "engine_error",
                state: Some(state.clone()),
                error: Some(error.to_string()),
            }
        }
    }
}

fn stop_model(state: &mut EngineState, id: Option<String>, model_id: &str) -> Response {
    let Some(index) = state.models.iter().position(|model| model.id == model_id) else {
        return engine_error(id, "Unknown Talven model role");
    };
    if let Some(pid) = state.models[index].pid {
        let result = Command::new("taskkill")
            .args(["/PID", &pid.to_string(), "/T", "/F"])
            .output();
        let stop_error = match result {
            Err(error) => Some(format!(
                "Talven could not run the stop command for PID {pid}: {error}"
            )),
            Ok(output) if !output.status.success() && process_running(pid) => Some(format!(
                "Windows refused to stop PID {pid}: {}",
                String::from_utf8_lossy(&output.stderr).trim()
            )),
            Ok(output)
                if !output.status.success()
                    && !String::from_utf8_lossy(&output.stderr)
                        .to_ascii_lowercase()
                        .contains("not found") =>
            {
                // Non-zero exit but the process is already gone: that is a
                // successful stop, not a failure.
                None
            }
            Ok(_) => None,
        };
        if let Some(error) = stop_error {
            // Tell the truth: the process may still be running, so the model
            // stays in its previous state instead of claiming "stopped".
            state.models[index].detail = error.clone();
            return Response {
                id,
                ok: false,
                event: "engine_error",
                state: Some(state.clone()),
                error: Some(error),
            };
        }
    }
    state.models[index].pid = None;
    state.models[index].state = ModelState::Stopped;
    state.models[index].detail =
        "Stopped by Talven. Its model files remain available for the next start.".to_owned();
    Response {
        id,
        ok: true,
        event: "model_stopped",
        state: Some(state.clone()),
        error: None,
    }
}

pub fn refresh_model_health(state: &mut EngineState) {
    for model in &mut state.models {
        if model.endpoint.as_deref().is_some_and(endpoint_ready) {
            model.state = ModelState::Ready;
            model.detail = "Its local endpoint is accepting requests.".to_owned();
        } else if let Some(pid) = model.pid {
            if process_running(pid) {
                model.state = ModelState::Loading;
                model.detail = format!(
                    "Talven is waiting for the local endpoint; the first download/load can take several minutes. Latest runtime output: {}",
                    log_tail(&model.id),
                );
            } else {
                model.pid = None;
                model.state = ModelState::Failed;
                model.detail = format!(
                    "Talven's model process (PID {pid}) exited before its endpoint became ready. Latest runtime output: {}",
                    log_tail(&model.id),
                );
            }
        } else if matches!(model.state, ModelState::Ready | ModelState::Loading) {
            model.state = ModelState::Stopped;
            model.detail = "Local endpoint is not running.".to_owned();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn default_engine_exposes_all_model_roles() {
        let state = EngineState::default();
        assert_eq!(state.product, "Talven");
        assert_eq!(state.models.len(), 4);
        assert!(
            state
                .models
                .iter()
                .any(|model| model.role == ModelRole::Coding)
        );
        assert!(
            state
                .models
                .iter()
                .any(|model| model.role == ModelRole::Vision)
        );
    }

    #[test]
    fn status_keeps_engine_local_and_structured() {
        let mut state = EngineState::default();
        let response = handle_request(
            &mut state,
            Request {
                id: Some("one".to_owned()),
                action: "status".to_owned(),
                models: None,
                model_id: None,
            },
        );
        assert!(response.ok);
        assert_eq!(response.event, "engine_status");
        assert_eq!(response.state.expect("state").engine, ENGINE_NAME);
    }

    #[test]
    fn model_updates_require_a_complete_models_array() {
        let mut state = EngineState::default();
        let response = handle_request(
            &mut state,
            Request {
                id: None,
                action: "replace_models".to_owned(),
                models: None,
                model_id: None,
            },
        );
        assert!(!response.ok);
        assert!(response.error.expect("error").contains("models array"));
    }

    #[test]
    fn catalog_round_trip_preserves_model_policy() {
        let path = std::env::temp_dir().join(format!("talven-models-{}.json", std::process::id()));
        let state = EngineState::default();
        state.save(&path).expect("save catalog");
        let loaded = EngineState::load_or_default(&path);
        assert_eq!(loaded.models[0].label, "Qwen2.5-Coder 7B");
        assert_eq!(loaded.models[0].estimated_ram_mib, 7_500);
        let _ = fs::remove_file(path);
    }
    #[test]
    fn endpoint_readiness_requires_health_body_and_model_list() {
        use std::net::TcpListener;
        use std::thread;

        fn serve_once(listener: &TcpListener, response: &'static str) {
            let (mut stream, _) = listener.accept().expect("accept");
            let mut request = [0_u8; 512];
            let _ = stream.read(&mut request);
            let _ = stream.write_all(response.as_bytes());
        }

        let listener = TcpListener::bind("127.0.0.1:0").expect("bind");
        let address = format!("127.0.0.1:{}", listener.local_addr().expect("addr").port());
        let server = thread::spawn(move || {
            serve_once(
                &listener,
                "HTTP/1.0 200 OK\r\nContent-Type: application/json\r\n\r\n{\"status\":\"ok\"}",
            );
            serve_once(
                &listener,
                "HTTP/1.0 200 OK\r\nContent-Type: application/json\r\n\r\n{\"data\":[{\"id\":\"m\"}]}",
            );
        });
        assert!(endpoint_ready(&format!("http://{address}")));
        server.join().expect("server");

        let listener = TcpListener::bind("127.0.0.1:0").expect("bind bad");
        let address = format!("127.0.0.1:{}", listener.local_addr().expect("addr").port());
        let server = thread::spawn(move || {
            serve_once(
                &listener,
                "HTTP/1.0 200 OK\r\nContent-Type: application/json\r\n\r\n{\"status\":\"loading model\"}",
            );
        });
        assert!(!endpoint_ready(&format!("http://{address}")));
        server.join().expect("server");
    }

    #[test]
    fn endpoint_readiness_rejects_503_health() {
        use std::net::TcpListener;
        use std::thread;
        let listener = TcpListener::bind("127.0.0.1:0").expect("bind");
        let address = format!("127.0.0.1:{}", listener.local_addr().expect("addr").port());
        let server = thread::spawn(move || {
            let (mut stream, _) = listener.accept().expect("accept");
            let mut request = [0_u8; 512];
            let _ = stream.read(&mut request);
            let _ = stream.write_all(
                b"HTTP/1.0 503 Service Unavailable\r\nContent-Type: application/json\r\n\r\n{\"error\":{\"message\":\"loading\"}}",
            );
        });
        assert!(!endpoint_ready(&format!("http://{address}")));
        server.join().expect("server");
    }
}

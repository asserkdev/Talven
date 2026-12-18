use std::fs::{self, OpenOptions};
use std::io::{self, BufRead, Write};
use std::path::{Path, PathBuf};
use std::thread::sleep;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use talven_engine::{ENGINE_NAME, ENGINE_VERSION, EngineState, Request, handle_request};

fn catalog_path() -> PathBuf {
    if let Ok(value) = std::env::var("TALVEN_ENGINE_CATALOG") {
        return PathBuf::from(value);
    }
    std::env::current_dir()
        .unwrap_or_else(|_| PathBuf::from("."))
        .join("data")
        .join("talven_models.json")
}

/// Serialise catalogue access across short-lived engine processes.
///
/// The desktop client starts one engine process per request, so two actions can
/// overlap (for example, a health refresh while a start is being recorded).
/// Without a lock the last writer would silently erase the other's PID/state.
fn acquire_lock(catalog: &Path) -> Result<std::fs::File, String> {
    let lock_path = catalog.with_extension("lock");
    if let Some(parent) = lock_path.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    for _ in 0..60 {
        match OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&lock_path)
        {
            Ok(file) => return Ok(file),
            Err(error) if error.kind() == io::ErrorKind::AlreadyExists => {
                // Stale lock (a crashed engine): older than 30s is reclaimed.
                let stale = std::fs::metadata(&lock_path)
                    .and_then(|meta| meta.modified())
                    .ok()
                    .and_then(|modified| modified.elapsed().ok())
                    .is_some_and(|age| age > Duration::from_secs(30));
                if stale {
                    let _ = std::fs::remove_file(&lock_path);
                }
                sleep(Duration::from_millis(20));
            }
            Err(error) => return Err(format!("could not lock the model catalogue: {error}")),
        }
    }
    Err("timed out waiting for the model catalogue lock".to_owned())
}

const STATE_ACTIONS: &[&str] = &[
    "replace_models",
    "start_model",
    "stop_model",
    "stop_all",
    "refresh_model_health",
];

/// Format a UTC timestamp as ISO-8601 with millisecond precision.
fn iso8601(now: SystemTime) -> String {
    let duration = now.duration_since(UNIX_EPOCH).unwrap_or_default();
    let total_secs = duration.as_secs() as i64;
    let millis = duration.subsec_millis();
    let days = total_secs.div_euclid(86_400);
    let rem = total_secs.rem_euclid(86_400);
    let (hour, minute, second) = (rem / 3_600, (rem % 3_600) / 60, rem % 60);
    // Civil-from-days (Howard Hinnant's algorithm), epoch 1970-01-01.
    let z = days + 719_468;
    let era = if z >= 0 { z } else { z - 146_096 } / 146_097;
    let doe = z - era * 146_097;
    let yoe = (doe - doe / 1_460 + doe / 36_524 - doe / 146_096) / 365;
    let mut year = yoe + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let day = doy - (153 * mp + 2) / 5 + 1;
    let month = mp + if mp < 10 { 3 } else { -9 };
    if month <= 2 {
        year += 1;
    }
    format!("{year:04}-{month:02}-{day:02}T{hour:02}:{minute:02}:{second:02}.{millis:03}Z")
}

fn rotated_log(path: &Path, index: usize) -> PathBuf {
    PathBuf::from(format!("{}.{index}", path.to_string_lossy()))
}

fn append_engine_log(line: &str) {
    let path = match std::env::var("TALVEN_RUST_LOG_FILE") {
        Ok(value) if !value.trim().is_empty() => PathBuf::from(value),
        _ => return,
    };
    if let Some(parent) = path.parent() {
        let _ = fs::create_dir_all(parent);
    }
    let max_bytes: u64 = std::env::var("TALVEN_RUST_LOG_MAX_BYTES")
        .ok()
        .and_then(|value| value.parse().ok())
        .unwrap_or(8 * 1024 * 1024)
        .max(64 * 1024);
    let max_files: usize = 4;
    if let Ok(meta) = fs::metadata(&path) {
        if meta
            .len()
            .saturating_add(line.len() as u64)
            .saturating_add(1)
            > max_bytes
        {
            let _ = fs::remove_file(rotated_log(&path, max_files - 1));
            for index in (1..max_files - 1).rev() {
                let source = rotated_log(&path, index);
                let target = rotated_log(&path, index + 1);
                if source.exists() {
                    let _ = fs::rename(&source, &target);
                }
            }
            let _ = fs::rename(&path, rotated_log(&path, 1));
        }
    }
    if let Ok(mut file) = OpenOptions::new().create(true).append(true).open(&path) {
        let _ = writeln!(file, "{line}");
    }
}

#[allow(clippy::too_many_arguments)]
fn log_engine_event(
    severity: &str,
    event: &str,
    action: &str,
    response_event: &str,
    correlation_id: &str,
    started: Instant,
    ok: bool,
    error: Option<&str>,
) {
    let developer_mode = std::env::var("TALVEN_DEVELOPER_MODE")
        .map(|value| value == "1")
        .unwrap_or(false);
    // Ordinary mode stays quiet: only failures are written, while rich
    // request tracing is opt-in through Developer Mode.
    if !developer_mode && severity != "ERROR" && severity != "CRITICAL" {
        return;
    }
    let now = SystemTime::now();
    let timestamp = now
        .duration_since(UNIX_EPOCH)
        .map(|value| value.as_secs_f64())
        .unwrap_or(0.0);
    let duration_ms = (started.elapsed().as_secs_f64() * 1_000_000.0).round() / 1000.0;
    let payload = serde_json::json!({
        "ts": iso8601(now),
        "timestamp": timestamp,
        "severity": severity,
        "subsystem": "engine",
        "event": event,
        "action": action,
        "response_event": response_event,
        "correlation_id": correlation_id,
        "duration_ms": duration_ms,
        "ok": ok,
        "error": error,
        "protocol_version": talven_engine::PROTOCOL_VERSION,
        "engine": ENGINE_NAME,
        "engine_version": ENGINE_VERSION,
    });
    if let Ok(line) = serde_json::to_string(&payload) {
        append_engine_log(&line);
    }
}

fn extract_correlation(raw: &serde_json::Value) -> String {
    raw.get("correlation_id")
        .and_then(|value| value.as_str())
        .or_else(|| {
            raw.get("params")
                .and_then(|params| params.get("correlation_id"))
                .and_then(|value| value.as_str())
        })
        .unwrap_or("")
        .to_owned()
}

fn main() {
    let argument = std::env::args().nth(1).unwrap_or_default();
    match argument.as_str() {
        "--version" | "-V" => {
            println!("{ENGINE_NAME} {ENGINE_VERSION}");
            return;
        }
        "--health" => {
            println!(
                "{{\"ok\":true,\"product\":\"Talven\",\"engine\":\"{ENGINE_NAME}\",\"version\":\"{ENGINE_VERSION}\"}}"
            );
            return;
        }
        "" | "serve" | "--serve" => {}
        _ => {
            eprintln!("Usage: talven-engine [--health|--version|--serve]");
            std::process::exit(2);
        }
    }

    let stdin = io::stdin();
    let catalog = catalog_path();
    for line in stdin.lock().lines() {
        let line = match line {
            Ok(line) => line,
            Err(error) => {
                eprintln!("Talven engine input error: {error}");
                break;
            }
        };
        if line.trim().is_empty() {
            continue;
        }
        // Read the correlation id before typed deserialisation so unknown
        // top-level fields remain backwards compatible with protocol v1/v2.
        let raw: serde_json::Value = serde_json::from_str(&line).unwrap_or(serde_json::Value::Null);
        let correlation_id = extract_correlation(&raw);
        let action_for_log = raw
            .get("action")
            .and_then(|value| value.as_str())
            .unwrap_or("")
            .to_owned();
        let started = Instant::now();
        let output = match serde_json::from_str::<Request>(&line) {
            Ok(request) if request.action == "shutdown" => format!(
                "{{\"ok\":true,\"event\":\"engine_stopped\",\"protocol_version\":{}}}",
                talven_engine::PROTOCOL_VERSION
            ),
            Ok(request) => {
                // Only catalogue/lifecycle actions take the persistence lock
                // and rewrite the catalogue.  Pure tool actions (hashing,
                // fit, workspace search, journal, checkpoints) must never
                // contend on or rewrite model state.
                let mutating = STATE_ACTIONS.contains(&request.action.as_str());
                if !mutating {
                    let mut state = EngineState::load_or_default(&catalog);
                    let response = handle_request(&mut state, request);
                    serde_json::to_string(&response).unwrap_or_else(|error| {
                        format!(
                            "{{\"ok\":false,\"event\":\"engine_error\",\"error\":{}}}",
                            serde_json::to_string(&error.to_string())
                                .unwrap_or_else(|_| "\"serialization failure\"".to_owned())
                        )
                    })
                } else {
                    match acquire_lock(&catalog) {
                        Ok(_lock) => {
                            let mut state = EngineState::load_or_default(&catalog);
                            let response = handle_request(&mut state, request);
                            // Persist state changes even for a failed action:
                            // an error can record a cleared PID or Failed state.
                            if let Err(error) = state.save(&catalog) {
                                eprintln!("Talven engine could not save the catalogue: {error}");
                            }
                            drop(_lock);
                            let _ = std::fs::remove_file(catalog.with_extension("lock"));
                            serde_json::to_string(&response).unwrap_or_else(|error| {
                                format!(
                                    "{{\"ok\":false,\"event\":\"engine_error\",\"error\":{}}}",
                                    serde_json::to_string(&error.to_string())
                                        .unwrap_or_else(|_| "\"serialization failure\"".to_owned())
                                )
                            })
                        }
                        Err(error) => format!(
                            "{{\"ok\":false,\"event\":\"engine_error\",\"error\":{}}}",
                            serde_json::to_string(&error)
                                .unwrap_or_else(|_| "\"catalogue lock failure\"".to_owned())
                        ),
                    }
                }
            }
            Err(error) => format!(
                "{{\"ok\":false,\"event\":\"invalid_request\",\"error\":{}}}",
                serde_json::to_string(&error.to_string())
                    .unwrap_or_else(|_| "\"invalid JSON\"".to_owned())
            ),
        };
        let outcome: serde_json::Value =
            serde_json::from_str(&output).unwrap_or(serde_json::Value::Null);
        let ok = outcome.get("ok").and_then(|v| v.as_bool()).unwrap_or(false);
        let response_event = outcome
            .get("event")
            .and_then(|v| v.as_str())
            .unwrap_or("engine_response")
            .to_owned();
        let error = outcome
            .get("error")
            .and_then(|v| v.as_str())
            .map(|value| value.to_owned());
        log_engine_event(
            if ok { "INFO" } else { "ERROR" },
            "engine_request",
            &action_for_log,
            &response_event,
            &correlation_id,
            started,
            ok,
            error.as_deref(),
        );
        println!("{output}");
        let _ = io::stdout().flush();
        if output.contains("engine_stopped") {
            break;
        }
    }
}

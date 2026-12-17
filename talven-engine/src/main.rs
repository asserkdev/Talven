use std::fs::OpenOptions;
use std::io::{self, BufRead, Write};
use std::path::{Path, PathBuf};
use std::thread::sleep;
use std::time::Duration;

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
        println!("{output}");
        let _ = io::stdout().flush();
        if output.contains("engine_stopped") {
            break;
        }
    }
}

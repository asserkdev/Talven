use std::io::{self, BufRead, Write};

use talven_engine::{ENGINE_NAME, ENGINE_VERSION, EngineState, Request, handle_request};

fn catalog_path() -> std::path::PathBuf {
    if let Ok(value) = std::env::var("TALVEN_ENGINE_CATALOG") {
        return std::path::PathBuf::from(value);
    }
    std::env::current_dir()
        .unwrap_or_else(|_| std::path::PathBuf::from("."))
        .join("data")
        .join("talven_models.json")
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
    let mut state = EngineState::load_or_default(&catalog);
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
            Ok(request) if request.action == "shutdown" => {
                "{\"ok\":true,\"event\":\"engine_stopped\"}".to_owned()
            }
            Ok(request) => {
                let should_save = (request.action == "replace_models" && request.models.is_some())
                    || matches!(
                        request.action.as_str(),
                        "start_model" | "stop_model" | "refresh_model_health"
                    );
                let response = handle_request(&mut state, request);
                if should_save && response.ok {
                    let _ = state.save(&catalog);
                }
                match serde_json::to_string(&response) {
                    Ok(response) => response,
                    Err(error) => format!(
                        "{{\"ok\":false,\"event\":\"engine_error\",\"error\":{}}}",
                        serde_json::to_string(&error.to_string())
                            .unwrap_or_else(|_| "\"serialization failure\"".to_owned())
                    ),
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

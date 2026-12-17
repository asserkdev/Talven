//! Bounded workspace indexing and literal text search.
//!
//! Traversal never follows symlinks, never leaves the workspace root, skips
//! dependency/build/model folders, and enforces file-count, depth and read-size
//! ceilings so a large or hostile tree cannot stall the engine.

use serde_json::{Value, json};
use std::fs;
use std::io::Read;
use std::path::Path;
use std::time::UNIX_EPOCH;

const DEFAULT_MAX_FILES: usize = 5000;
const HARD_MAX_FILES: usize = 50_000;
const DEFAULT_MAX_DEPTH: usize = 8;
const HARD_MAX_DEPTH: usize = 32;
const DEFAULT_MAX_RESULTS: usize = 200;
const HARD_MAX_RESULTS: usize = 2000;
const DEFAULT_MAX_FILE_BYTES: u64 = 2 * 1024 * 1024;
const HARD_MAX_FILE_BYTES: u64 = 16 * 1024 * 1024;

const SKIP_DIRS: &[&str] = &[
    ".git",
    ".hg",
    ".svn",
    "node_modules",
    ".venv",
    "venv",
    "env",
    "__pycache__",
    "target",
    "dist",
    "build",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".tox",
    ".idea",
    ".vscode",
    "data",
    "models",
    ".talven",
    "talven-engine/target",
    "modelscope",
];

fn limit_from(params: &Value, key: &str, default: usize, hard_max: usize) -> usize {
    params
        .get(key)
        .and_then(Value::as_u64)
        .map(|value| (value as usize).clamp(1, hard_max))
        .unwrap_or(default)
}

fn max_file_bytes(params: &Value) -> u64 {
    params
        .get("max_file_bytes")
        .and_then(Value::as_u64)
        .map(|value| value.clamp(1024, HARD_MAX_FILE_BYTES))
        .unwrap_or(DEFAULT_MAX_FILE_BYTES)
}

fn extension_filter(params: &Value) -> Option<Vec<String>> {
    let raw = params.get("extensions")?.as_array()?;
    let list: Vec<String> = raw
        .iter()
        .filter_map(Value::as_str)
        .map(|value| value.trim().trim_start_matches('.').to_ascii_lowercase())
        .filter(|value| {
            !value.is_empty()
                && value
                    .chars()
                    .all(|c| c.is_ascii_alphanumeric() || c == '+' || c == '_')
        })
        .collect();
    if list.is_empty() { None } else { Some(list) }
}

fn language_of(path: &str) -> &'static str {
    let ext = path.rsplit('.').next().unwrap_or("").to_ascii_lowercase();
    match ext.as_str() {
        "py" => "python",
        "rs" => "rust",
        "js" | "mjs" | "cjs" | "jsx" => "javascript",
        "ts" | "tsx" => "typescript",
        "json" | "jsonl" => "json",
        "md" | "markdown" => "markdown",
        "toml" | "yaml" | "yml" | "ini" | "cfg" => "config",
        "html" | "htm" | "css" | "scss" => "web",
        "c" | "h" | "cpp" | "cc" | "hpp" => "c",
        "go" => "go",
        "java" | "kt" => "jvm",
        "sh" | "ps1" | "bat" | "cmd" => "shell",
        "sql" => "sql",
        "txt" | "log" => "text",
        _ => "other",
    }
}

struct WalkState {
    entries: Vec<Value>,
    files_seen: usize,
    max_files: usize,
    truncated: bool,
    skipped_large: usize,
}

fn walk(
    root: &Path,
    dir: &Path,
    depth: usize,
    max_depth: usize,
    max_bytes: u64,
    extensions: Option<&[String]>,
    state: &mut WalkState,
) {
    if depth > max_depth || state.files_seen >= state.max_files {
        state.truncated = true;
        return;
    }
    let Ok(reader) = fs::read_dir(dir) else {
        return;
    };
    let mut entries: Vec<_> = reader.filter_map(Result::ok).collect();
    entries.sort_by_key(|entry| entry.file_name());
    for entry in entries {
        if state.files_seen >= state.max_files {
            state.truncated = true;
            return;
        }
        let Ok(file_type) = entry.file_type() else {
            continue;
        };
        // Never follow symlinks (files or directories): prevents cycles and
        // scanning outside the workspace root.
        if file_type.is_symlink() {
            continue;
        }
        let path = entry.path();
        let name = entry.file_name().to_string_lossy().to_string();
        if file_type.is_dir() {
            if SKIP_DIRS.iter().any(|skip| name.eq_ignore_ascii_case(skip)) {
                continue;
            }
            walk(
                root,
                &path,
                depth + 1,
                max_depth,
                max_bytes,
                extensions,
                state,
            );
            if state.truncated {
                return;
            }
            continue;
        }
        if !file_type.is_file() {
            continue;
        }
        if extensions.is_some_and(|list| {
            let ext = path
                .extension()
                .and_then(|value| value.to_str())
                .unwrap_or("")
                .to_ascii_lowercase();
            !list.contains(&ext)
        }) {
            continue;
        }
        let Ok(metadata) = entry.metadata() else {
            continue;
        };
        state.files_seen += 1;
        if metadata.len() > max_bytes {
            state.skipped_large += 1;
            continue;
        }
        let relative = path
            .strip_prefix(root)
            .unwrap_or(&path)
            .to_string_lossy()
            .replace('\\', "/");
        let modified_ms = metadata
            .modified()
            .ok()
            .and_then(|time| time.duration_since(UNIX_EPOCH).ok())
            .map(|duration| duration.as_millis() as u64)
            .unwrap_or(0);
        state.entries.push(json!({
            "path": relative,
            "size": metadata.len(),
            "modified_ms": modified_ms,
            "language": language_of(&relative),
        }));
    }
}

fn root_from<'a>(params: &'a Value, key: &str) -> Result<&'a Path, (String, String)> {
    let Some(root) = params
        .get(key)
        .and_then(Value::as_str)
        .filter(|text| !text.trim().is_empty())
    else {
        return Err(("invalid_params".to_owned(), format!("{key} is required")));
    };
    let path = Path::new(root);
    if !path.is_dir() {
        return Err((
            "not_found".to_owned(),
            format!("Workspace folder does not exist: {}", path.display()),
        ));
    }
    Ok(path)
}

/// Index files under `root` with bounded traversal.
pub fn index_workspace(params: &Value) -> Result<Value, (String, String)> {
    let root = root_from(params, "root")?;
    let max_files = limit_from(params, "max_files", DEFAULT_MAX_FILES, HARD_MAX_FILES);
    let max_depth = limit_from(params, "max_depth", DEFAULT_MAX_DEPTH, HARD_MAX_DEPTH);
    let max_bytes = max_file_bytes(params);
    let extensions = extension_filter(params);
    let mut state = WalkState {
        entries: Vec::new(),
        files_seen: 0,
        max_files,
        truncated: false,
        skipped_large: 0,
    };
    walk(
        root,
        root,
        0,
        max_depth,
        max_bytes,
        extensions.as_deref(),
        &mut state,
    );
    Ok(json!({
        "root": root.to_string_lossy(),
        "files": state.entries,
        "file_count": state.entries.len(),
        "files_visited": state.files_seen,
        "skipped_large": state.skipped_large,
        "truncated": state.truncated,
    }))
}

fn read_text_bounded(path: &Path, max_bytes: u64) -> Option<String> {
    let metadata = fs::metadata(path).ok()?;
    if metadata.len() > max_bytes {
        return None;
    }
    let mut buffer = Vec::with_capacity(metadata.len() as usize);
    fs::File::open(path)
        .ok()?
        .take(max_bytes + 1)
        .read_to_end(&mut buffer)
        .ok()?;
    if buffer.len() as u64 > max_bytes {
        return None;
    }
    // Binary detection: NUL byte or invalid UTF-8.
    if buffer.contains(&0) {
        return None;
    }
    String::from_utf8(buffer).ok()
}

/// Literal text search across indexed files.  Returns bounded matches with
/// 1-based line and column numbers and a short preview.
pub fn search_workspace(params: &Value) -> Result<Value, (String, String)> {
    let root = root_from(params, "root")?;
    let query = params
        .get("query")
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|text| !text.is_empty())
        .ok_or_else(|| ("invalid_params".to_owned(), "query is required".to_owned()))?;
    if query.chars().count() > 256 {
        return Err((
            "invalid_params".to_owned(),
            "query must be at most 256 characters".to_owned(),
        ));
    }
    let case_sensitive = params
        .get("case_sensitive")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    let max_results = limit_from(params, "max_results", DEFAULT_MAX_RESULTS, HARD_MAX_RESULTS);
    let max_files = limit_from(params, "max_files", DEFAULT_MAX_FILES, HARD_MAX_FILES);
    let max_depth = limit_from(params, "max_depth", DEFAULT_MAX_DEPTH, HARD_MAX_DEPTH);
    let max_bytes = max_file_bytes(params);
    let extensions = extension_filter(params);
    let needle = if case_sensitive {
        query.to_owned()
    } else {
        query.to_lowercase()
    };

    let index = index_workspace(&json!({
        "root": root.to_string_lossy(),
        "max_files": max_files,
        "max_depth": max_depth,
        "max_file_bytes": max_bytes,
        "extensions": extensions,
    }))?;
    let mut matches: Vec<Value> = Vec::new();
    let mut files_scanned = 0usize;
    let mut bytes_scanned: u64 = 0;
    let mut truncated = index["truncated"].as_bool().unwrap_or(false);
    let files = index["files"].as_array().cloned().unwrap_or_default();
    for file in files {
        if matches.len() >= max_results {
            truncated = true;
            break;
        }
        let Some(relative) = file["path"].as_str() else {
            continue;
        };
        let full = root.join(relative);
        let Ok(metadata) = fs::symlink_metadata(&full) else {
            continue;
        };
        if metadata.file_type().is_symlink() || !metadata.is_file() {
            continue;
        }
        let Some(text) = read_text_bounded(&full, max_bytes) else {
            continue;
        };
        files_scanned += 1;
        bytes_scanned += text.len() as u64;
        for (line_index, line) in text.lines().enumerate() {
            let haystack = if case_sensitive {
                line.to_owned()
            } else {
                line.to_lowercase()
            };
            let mut offset = 0usize;
            while let Some(found) = haystack[offset..].find(&needle) {
                let column = offset + found;
                let preview: String = line.chars().take(240).collect();
                matches.push(json!({
                    "path": relative,
                    "line": line_index + 1,
                    "column": column + 1,
                    "preview": preview,
                    "match": line,
                }));
                if matches.len() >= max_results {
                    truncated = true;
                    break;
                }
                offset = column + needle.len().max(1);
                if offset >= haystack.len() {
                    break;
                }
            }
            if truncated && matches.len() >= max_results {
                break;
            }
        }
    }
    Ok(json!({
        "root": root.to_string_lossy(),
        "query": query,
        "matches": matches,
        "result_count": matches.len(),
        "files_scanned": files_scanned,
        "bytes_scanned": bytes_scanned,
        "truncated": truncated,
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn workspace(name: &str) -> std::path::PathBuf {
        let dir = std::env::temp_dir().join(format!(
            "talven-ws-{name}-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(dir.join("src")).unwrap();
        fs::create_dir_all(dir.join("node_modules/pkg")).unwrap();
        fs::create_dir_all(dir.join("data/models")).unwrap();
        fs::write(
            dir.join("src/main.py"),
            "def hello():\n    return 'Needle in haystack'\n",
        )
        .unwrap();
        fs::write(
            dir.join("src/lib.rs"),
            "pub fn needle() {}\n// second needle line\n",
        )
        .unwrap();
        fs::write(
            dir.join("node_modules/pkg/index.js"),
            "needle should be skipped",
        )
        .unwrap();
        fs::write(dir.join("data/models/weights.bin"), b"needle\0binary").unwrap();
        fs::write(dir.join("src/blob.bin"), b"needle\0binary").unwrap();
        dir
    }

    #[test]
    fn index_skips_dependencies_and_data_folders() {
        let dir = workspace("index");
        let result = index_workspace(&json!({"root": dir.to_string_lossy()})).expect("index");
        let paths: Vec<String> = result["files"]
            .as_array()
            .unwrap()
            .iter()
            .map(|item| item["path"].as_str().unwrap().to_owned())
            .collect();
        assert!(paths.contains(&"src/main.py".to_owned()));
        assert!(paths.contains(&"src/lib.rs".to_owned()));
        assert!(!paths.iter().any(|path| path.contains("node_modules")));
        assert!(!paths.iter().any(|path| path.contains("data/")));
        let main = result["files"]
            .as_array()
            .unwrap()
            .iter()
            .find(|item| item["path"] == json!("src/main.py"))
            .expect("main.py indexed");
        assert_eq!(main["language"], json!("python"));
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn search_is_literal_case_insensitive_and_bounded() {
        let dir = workspace("search");
        let result = search_workspace(&json!({"root": dir.to_string_lossy(), "query": "needle"}))
            .expect("search");
        let matches = result["matches"].as_array().unwrap();
        // main.py 1, lib.rs 2 (binary files skipped).
        assert_eq!(matches.len(), 3);
        assert!(
            matches
                .iter()
                .all(|item| item["path"].as_str().unwrap().starts_with("src/"))
        );
        let limited = search_workspace(
            &json!({"root": dir.to_string_lossy(), "query": "needle", "max_results": 1}),
        )
        .expect("limited");
        assert_eq!(limited["result_count"], json!(1));
        assert_eq!(limited["truncated"], json!(true));
        let case = search_workspace(
            &json!({"root": dir.to_string_lossy(), "query": "NEEDLE", "case_sensitive": true}),
        )
        .expect("case");
        assert_eq!(case["result_count"], json!(0));
        let ext = search_workspace(
            &json!({"root": dir.to_string_lossy(), "query": "needle", "extensions": ["rs"]}),
        )
        .expect("ext");
        assert_eq!(ext["result_count"], json!(2));
        let missing =
            search_workspace(&json!({"root": dir.to_string_lossy()})).expect_err("query required");
        assert_eq!(missing.0, "invalid_params");
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn rejects_missing_root() {
        let missing =
            index_workspace(&json!({"root": "Z:/definitely/not/here"})).expect_err("missing");
        assert_eq!(missing.0, "not_found");
    }
}

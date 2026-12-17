//! Durable event journal, checkpoints, and recovery reports.
//!
//! Events are appended as JSON Lines and flushed with `sync_data` before the
//! call returns.  A crash mid-append can leave a partial trailing line; reads
//! ignore it and `journal_recover` trims it atomically.  Checkpoints are
//! written through `hash::atomic_write` so a crash never leaves a half file.

use crate::hash;
use serde_json::{Value, json};
use std::fs;
use std::fs::OpenOptions;
use std::io::{Read, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};

fn params_path(params: &Value, key: &str) -> Result<PathBuf, (String, String)> {
    params
        .get(key)
        .and_then(Value::as_str)
        .filter(|text| !text.trim().is_empty())
        .map(PathBuf::from)
        .ok_or_else(|| ("invalid_params".to_owned(), format!("{key} is required")))
}

fn limit_from(params: &Value, key: &str, default: usize, max: usize) -> usize {
    params
        .get(key)
        .and_then(Value::as_u64)
        .map(|value| (value as usize).clamp(1, max))
        .unwrap_or(default)
}

/// Append one or more JSON events to the journal with a durable flush.
pub fn journal_append(params: &Value) -> Result<Value, (String, String)> {
    let path = params_path(params, "path")?;
    let events: Vec<Value> = match params.get("events") {
        Some(Value::Array(items)) => items.clone(),
        Some(Value::Object(_)) => vec![params["events"].clone()],
        _ => vec![params["event"].clone()]
            .into_iter()
            .filter(|value| !value.is_null())
            .collect(),
    };
    if events.is_empty() {
        return Err((
            "invalid_params".to_owned(),
            "journal_append requires at least one event".to_owned(),
        ));
    }
    if let Some(parent) = path
        .parent()
        .filter(|parent| !parent.as_os_str().is_empty())
    {
        fs::create_dir_all(parent).map_err(|error| {
            (
                "io_error".to_owned(),
                format!("Could not create {}: {error}", parent.display()),
            )
        })?;
    }
    let mut file = OpenOptions::new()
        .create(true)
        .read(true)
        .append(true)
        .open(&path)
        .map_err(|error| {
            (
                "io_error".to_owned(),
                format!("Could not open {}: {error}", path.display()),
            )
        })?;
    // If a previous crash left a line without its newline terminator, start
    // the next record on a fresh line so both remain parseable.
    let mut prefix = String::new();
    let length = file.metadata().map(|meta| meta.len()).unwrap_or(0);
    if length > 0 {
        file.seek(SeekFrom::End(-1))
            .map_err(|error| ("io_error".to_owned(), error.to_string()))?;
        let mut last = [0_u8; 1];
        file.read_exact(&mut last)
            .map_err(|error| ("io_error".to_owned(), error.to_string()))?;
        if last[0] != b'\n' {
            prefix.push('\n');
        }
    }
    let mut buffer = String::from(prefix.as_str());
    let mut count = 0usize;
    for event in &events {
        let line = serde_json::to_string(event).map_err(|error| {
            (
                "invalid_params".to_owned(),
                format!("Event is not serialisable: {error}"),
            )
        })?;
        buffer.push_str(&line);
        buffer.push('\n');
        count += 1;
    }
    file.write_all(buffer.as_bytes()).map_err(|error| {
        (
            "io_error".to_owned(),
            format!("Could not append to {}: {error}", path.display()),
        )
    })?;
    file.sync_data().map_err(|error| {
        (
            "io_error".to_owned(),
            format!("Could not flush {}: {error}", path.display()),
        )
    })?;
    let bytes = file.metadata().map(|meta| meta.len()).unwrap_or(0);
    Ok(json!({"path": path.to_string_lossy(), "appended": count, "bytes": bytes}))
}

fn read_lines(path: &Path) -> Result<Vec<String>, (String, String)> {
    let content = fs::read_to_string(path).map_err(|error| {
        (
            "not_found".to_owned(),
            format!("Could not read {}: {error}", path.display()),
        )
    })?;
    Ok(content.lines().map(str::to_owned).collect())
}

/// Read valid events plus the count of unparseable lines.  `offset` skips the
/// first N lines, `limit` bounds how many valid events are returned.
pub fn journal_read(params: &Value) -> Result<Value, (String, String)> {
    let path = params_path(params, "path")?;
    let offset = params.get("offset").and_then(Value::as_u64).unwrap_or(0) as usize;
    let limit = limit_from(params, "limit", 200, 5000);
    let lines = match read_lines(&path) {
        Ok(lines) => lines,
        Err((code, _))
            if code == "not_found"
                && params
                    .get("missing_ok")
                    .and_then(Value::as_bool)
                    .unwrap_or(false) =>
        {
            return Ok(
                json!({"events": [], "total": 0, "corrupt_lines": 0, "offset": offset, "truncated": false}),
            );
        }
        Err(error) => return Err(error),
    };
    let mut events: Vec<Value> = Vec::new();
    let mut corrupt = 0usize;
    let mut total = 0usize;
    for line in lines.iter().skip(offset) {
        if line.trim().is_empty() {
            continue;
        }
        match serde_json::from_str::<Value>(line) {
            Ok(value) => {
                total += 1;
                if events.len() < limit {
                    events.push(value);
                }
            }
            Err(_) => corrupt += 1,
        }
    }
    let truncated = total > events.len();
    Ok(json!({
        "events": events,
        "total": total,
        "corrupt_lines": corrupt,
        "offset": offset,
        "truncated": truncated,
    }))
}

/// Trim a partially written trailing line (the only corruption an append-only
/// journal can suffer from a crash) using an atomic rewrite.
pub fn journal_recover(params: &Value) -> Result<Value, (String, String)> {
    let path = params_path(params, "path")?;
    if !path.is_file() {
        return Ok(
            json!({"path": path.to_string_lossy(), "recovered": false, "kept": 0, "removed_bytes": 0, "dropped_lines": 0}),
        );
    }
    let bytes = fs::read(&path).map_err(|error| {
        (
            "io_error".to_owned(),
            format!("Could not read {}: {error}", path.display()),
        )
    })?;
    let mut kept = Vec::with_capacity(bytes.len());
    let mut dropped_lines = 0usize;
    let mut start = 0usize;
    for (index, byte) in bytes.iter().enumerate() {
        if *byte == b'\n' {
            let line = &bytes[start..index];
            let valid = line.iter().all(u8::is_ascii_whitespace)
                || serde_json::from_slice::<Value>(line).is_ok();
            if valid {
                kept.extend_from_slice(line);
                kept.push(b'\n');
            } else {
                dropped_lines += 1;
            }
            start = index + 1;
        }
    }
    // Anything after the last newline is an incomplete append; drop it.
    if start < bytes.len() {
        let tail = &bytes[start..];
        let tail_valid = serde_json::from_slice::<Value>(tail).is_ok();
        if tail_valid {
            kept.extend_from_slice(tail);
            kept.push(b'\n');
        } else {
            dropped_lines += 1;
        }
    }
    let removed_bytes = bytes.len().saturating_sub(kept.len());
    let recovered = dropped_lines > 0 || removed_bytes > 0;
    if kept != bytes {
        hash::atomic_write(&path, &kept).map_err(|message| ("io_error".to_owned(), message))?;
    }
    let kept_lines = kept.iter().filter(|byte| **byte == b'\n').count();
    Ok(json!({
        "path": path.to_string_lossy(),
        "recovered": recovered,
        "kept": kept_lines,
        "removed_bytes": removed_bytes,
        "dropped_lines": dropped_lines,
    }))
}

fn safe_checkpoint_name(name: &str) -> Result<String, (String, String)> {
    let trimmed = name.trim();
    let stem = trimmed.strip_suffix(".json").unwrap_or(trimmed);
    if stem.is_empty()
        || stem == "."
        || stem == ".."
        || stem.len() > 80
        || !stem
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, '-' | '_' | '.'))
        || stem.contains("..")
    {
        return Err((
            "invalid_params".to_owned(),
            "Checkpoint name must be a simple identifier".to_owned(),
        ));
    }
    Ok(format!("{stem}.json"))
}

fn checkpoint_dir(params: &Value) -> Result<PathBuf, (String, String)> {
    params_path(params, "dir")
}

/// Atomically write a named checkpoint JSON document.
pub fn checkpoint_save(params: &Value) -> Result<Value, (String, String)> {
    let dir = checkpoint_dir(params)?;
    let Some(name) = params.get("name").and_then(Value::as_str) else {
        return Err(("invalid_params".to_owned(), "name is required".to_owned()));
    };
    let file_name = safe_checkpoint_name(name)?;
    let payload = params.get("payload").cloned().unwrap_or(Value::Null);
    let data = serde_json::to_vec_pretty(&payload)
        .map_err(|error| ("invalid_params".to_owned(), error.to_string()))?;
    let target = dir.join(&file_name);
    hash::atomic_write(&target, &data).map_err(|message| ("io_error".to_owned(), message))?;
    Ok(json!({"path": target.to_string_lossy(), "name": file_name, "bytes": data.len()}))
}

/// Load a named checkpoint.
pub fn checkpoint_load(params: &Value) -> Result<Value, (String, String)> {
    let dir = checkpoint_dir(params)?;
    let Some(name) = params.get("name").and_then(Value::as_str) else {
        return Err(("invalid_params".to_owned(), "name is required".to_owned()));
    };
    let file_name = safe_checkpoint_name(name)?;
    let target = dir.join(&file_name);
    let content = fs::read(&target).map_err(|_| {
        (
            "not_found".to_owned(),
            format!("Checkpoint {file_name} was not found"),
        )
    })?;
    let payload: Value = serde_json::from_slice(&content).map_err(|error| {
        (
            "corrupt_checkpoint".to_owned(),
            format!("Checkpoint {file_name} is not valid JSON: {error}"),
        )
    })?;
    Ok(json!({"name": file_name, "payload": payload, "bytes": content.len()}))
}

/// List checkpoints and the journal state so the desktop can report what is
/// recoverable after an unclean exit without guessing.
pub fn recovery_report(params: &Value) -> Result<Value, (String, String)> {
    let dir = checkpoint_dir(params)?;
    let mut checkpoints: Vec<Value> = Vec::new();
    let mut corrupt = 0usize;
    if let Ok(reader) = fs::read_dir(&dir) {
        let mut entries: Vec<_> = reader.filter_map(Result::ok).collect();
        entries.sort_by_key(|entry| entry.file_name());
        for entry in entries {
            let path = entry.path();
            let name = entry.file_name().to_string_lossy().to_string();
            if !name.ends_with(".json") {
                // Leftover atomic-write temporary files are reported, not deleted.
                if name.contains(".tmp") {
                    checkpoints.push(json!({"name": name, "temporary": true, "valid": false}));
                }
                continue;
            }
            let Ok(metadata) = entry.metadata() else {
                continue;
            };
            if !metadata.is_file() {
                continue;
            }
            let valid = fs::read(&path)
                .ok()
                .and_then(|data| serde_json::from_slice::<Value>(&data).ok())
                .is_some();
            if !valid {
                corrupt += 1;
            }
            let modified_ms = metadata
                .modified()
                .ok()
                .and_then(|time| time.duration_since(std::time::UNIX_EPOCH).ok())
                .map(|duration| duration.as_millis() as u64)
                .unwrap_or(0);
            checkpoints.push(json!({
                "name": name,
                "bytes": metadata.len(),
                "valid": valid,
                "modified_ms": modified_ms,
            }));
        }
    }
    let journal = match params
        .get("journal")
        .and_then(Value::as_str)
        .filter(|text| !text.trim().is_empty())
    {
        Some(path) => {
            let path = PathBuf::from(path);
            if path.is_file() {
                let read = journal_read(
                    &json!({"path": path.to_string_lossy(), "limit": 1, "missing_ok": true}),
                )?;
                let has_partial_tail = fs::read_to_string(&path)
                    .ok()
                    .and_then(|text| {
                        text.lines().last().map(|line| {
                            !line.trim().is_empty() && serde_json::from_str::<Value>(line).is_err()
                        })
                    })
                    .unwrap_or(false);
                json!({
                    "path": path.to_string_lossy(),
                    "exists": true,
                    "total": read["total"],
                    "corrupt_lines": read["corrupt_lines"],
                    "needs_recovery": has_partial_tail || read["corrupt_lines"].as_u64().unwrap_or(0) > 0,
                })
            } else {
                json!({"path": path.to_string_lossy(), "exists": false, "needs_recovery": false})
            }
        }
        None => Value::Null,
    };
    Ok(json!({
        "dir": dir.to_string_lossy(),
        "checkpoints": checkpoints,
        "checkpoint_count": checkpoints.iter().filter(|item| !item.get("temporary").and_then(Value::as_bool).unwrap_or(false)).count(),
        "corrupt_checkpoints": corrupt,
        "journal": journal,
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn temp_dir(name: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!(
            "talven-journal-{name}-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn append_read_and_recover_partial_tail() {
        let dir = temp_dir("append");
        let path = dir.join("events.jsonl");
        journal_append(&json!({"path": path.to_string_lossy(), "events": [{"seq": 1, "type": "run_started"}, {"seq": 2, "type": "checkpoint"}]})).expect("append");
        journal_append(
            &json!({"path": path.to_string_lossy(), "event": {"seq": 3, "type": "run_finished"}}),
        )
        .expect("append one");
        let read = journal_read(&json!({"path": path.to_string_lossy()})).expect("read");
        assert_eq!(read["total"], json!(3));
        assert_eq!(read["corrupt_lines"], json!(0));
        assert_eq!(read["events"][2]["type"], json!("run_finished"));

        // Simulate a crash in the middle of a JSON line.
        let mut file = OpenOptions::new().append(true).open(&path).unwrap();
        file.write_all(b"{\"seq\":4,\"type\":\"half").unwrap();
        file.sync_all().unwrap();
        drop(file);
        let read = journal_read(&json!({"path": path.to_string_lossy()})).expect("read corrupt");
        assert_eq!(read["total"], json!(3));
        assert_eq!(read["corrupt_lines"], json!(1));
        let recovered = journal_recover(&json!({"path": path.to_string_lossy()})).expect("recover");
        assert_eq!(recovered["recovered"], json!(true));
        assert_eq!(recovered["kept"], json!(3));
        let read = journal_read(&json!({"path": path.to_string_lossy()})).expect("read fixed");
        assert_eq!(read["corrupt_lines"], json!(0));
        assert_eq!(read["total"], json!(3));
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn checkpoints_are_atomic_validated_and_reported() {
        let dir = temp_dir("checkpoint");
        let saved = checkpoint_save(&json!({"dir": dir.to_string_lossy(), "name": "active_run", "payload": {"task": "t1", "step": 3}})).expect("save");
        assert!(PathBuf::from(saved["path"].as_str().unwrap()).is_file());
        let loaded =
            checkpoint_load(&json!({"dir": dir.to_string_lossy(), "name": "active_run.json"}))
                .expect("load");
        assert_eq!(loaded["payload"]["step"], json!(3));
        assert!(
            checkpoint_save(
                &json!({"dir": dir.to_string_lossy(), "name": "../escape", "payload": {}})
            )
            .is_err()
        );
        fs::write(dir.join("broken.json"), b"{not json").unwrap();
        fs::write(dir.join(".x.tmp"), b"partial").unwrap();
        let journal = dir.join("events.jsonl");
        fs::write(&journal, b"{\"seq\":1}\n{\"seq\":2").unwrap();
        let report = recovery_report(
            &json!({"dir": dir.to_string_lossy(), "journal": journal.to_string_lossy()}),
        )
        .expect("report");
        assert_eq!(report["checkpoint_count"], json!(2));
        assert_eq!(report["corrupt_checkpoints"], json!(1));
        assert_eq!(report["journal"]["needs_recovery"], json!(true));
        let names: Vec<&str> = report["checkpoints"]
            .as_array()
            .unwrap()
            .iter()
            .map(|item| item["name"].as_str().unwrap())
            .collect();
        assert!(names.contains(&"active_run.json"));
        assert!(names.contains(&"broken.json"));
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn review_limit_and_unknown_checkpoint() {
        let dir = temp_dir("misc");
        let path = dir.join("events.jsonl");
        journal_append(
            &json!({"path": path.to_string_lossy(), "events": [{"n": 1}, {"n": 2}, {"n": 3}]}),
        )
        .expect("append");
        let read = journal_read(&json!({"path": path.to_string_lossy(), "offset": 1, "limit": 1}))
            .expect("read");
        assert_eq!(read["total"], json!(2));
        assert_eq!(read["events"][0]["n"], json!(2));
        assert_eq!(read["truncated"], json!(true));
        let missing = checkpoint_load(&json!({"dir": dir.to_string_lossy(), "name": "nope"}))
            .expect_err("missing");
        assert_eq!(missing.0, "not_found");
        let _ = fs::remove_dir_all(&dir);
    }
}

//! Hardware/model-fit estimates with parity to `src/core/model_fit.py`.
//!
//! Every number is an explicit estimate derived from the supplied hardware
//! report; unknown hardware stays unknown.  The arithmetic mirrors the Python
//! implementation so both sides agree on verdicts and recommendations.

use serde_json::{Map, Value, json};
use std::cmp::Ordering;

const RUNTIME_OVERHEAD_MIB: f64 = 512.0;
const KV_MIB_PER_1K_CONTEXT: f64 = 60.0;
const DEFAULT_CONTEXT: i64 = 4096;

fn quant_preference(quant: &str) -> i32 {
    match quant.to_ascii_uppercase().as_str() {
        "Q4_K_M" => 0,
        "Q4_K_S" => 1,
        "Q5_K_M" => 2,
        "Q3_K_M" => 3,
        "Q5_K_S" => 4,
        "Q4_0" => 5,
        "Q6_K" => 6,
        "Q8_0" => 7,
        "Q2_K" => 8,
        "F16" => 9,
        "BF16" => 10,
        "F32" => 11,
        _ => 20,
    }
}

fn value_int(value: Option<&Value>) -> Option<i64> {
    match value? {
        Value::Number(number) => number.as_i64().or_else(|| {
            number
                .as_f64()
                .filter(|v| v.is_finite())
                .map(|v| v.trunc() as i64)
        }),
        Value::String(text) => text.trim().parse::<i64>().ok(),
        Value::Bool(flag) => Some(i64::from(*flag)),
        _ => None,
    }
}

fn truthy(value: Option<&Value>) -> bool {
    match value {
        Some(Value::Bool(flag)) => *flag,
        Some(Value::Number(number)) => number.as_f64().is_some_and(|v| v != 0.0),
        Some(Value::String(text)) => !text.is_empty(),
        Some(Value::Array(items)) => !items.is_empty(),
        Some(Value::Object(map)) => !map.is_empty(),
        _ => false,
    }
}

fn py_round(value: f64, digits: i32) -> f64 {
    let factor = 10_f64.powi(digits);
    (value * factor).round() / factor
}

fn is_gguf(item: &Value) -> bool {
    item.get("path")
        .and_then(Value::as_str)
        .is_some_and(|path| path.to_ascii_lowercase().ends_with(".gguf"))
}

fn file_size_mib(files: &[Value]) -> Option<f64> {
    let mut total: i64 = 0;
    let mut seen = false;
    for item in files {
        if !is_gguf(item) {
            continue;
        }
        let Some(size) = value_int(item.get("size")) else {
            return None;
        };
        total = total.saturating_add(size);
        seen = true;
    }
    if seen {
        Some(py_round(total as f64 / (1024.0 * 1024.0), 1))
    } else {
        None
    }
}

/// Extract a quantisation label from the explicit `quant` field or the file
/// name (for example `...-Q4_K_M.gguf` or `...-IQ3_XS.gguf`).
pub fn quant_of(item: &Value) -> String {
    if let Some(explicit) = item.get("quant").and_then(Value::as_str) {
        let trimmed = explicit.trim();
        if !trimmed.is_empty() {
            return trimmed.to_ascii_uppercase();
        }
    }
    let path = item.get("path").and_then(Value::as_str).unwrap_or("");
    // Token scan replicating the Python word-boundary regex.
    fn valid_quant_token(upper: &str) -> bool {
        if matches!(upper, "F16" | "BF16" | "F32") {
            return true;
        }
        let rest = if let Some(stripped) = upper.strip_prefix("IQ") {
            stripped
        } else if let Some(stripped) = upper.strip_prefix('Q') {
            stripped
        } else {
            return false;
        };
        let digits = rest.chars().take_while(char::is_ascii_digit).count();
        if digits == 0 {
            return false;
        }
        let mut tail = &rest[digits..];
        while !tail.is_empty() {
            let Some(after) = tail.strip_prefix('_') else {
                return false;
            };
            let count = after
                .chars()
                .take_while(char::is_ascii_alphanumeric)
                .count();
            if count == 0 {
                return false;
            }
            tail = &after[count..];
        }
        true
    }
    for token in path.split(|c: char| !(c.is_ascii_alphanumeric() || c == '_')) {
        if token.is_empty() {
            continue;
        }
        let upper = token.to_ascii_uppercase();
        if valid_quant_token(&upper) {
            return upper;
        }
    }
    String::new()
}

fn shard_match(path: &str) -> Option<(usize, String)> {
    // Match `-NNNNN-of-NNNNN.gguf` at the end, case-insensitively.
    let lower = path.to_ascii_lowercase();
    if !lower.ends_with(".gguf") {
        return None;
    }
    let stem = &path[..path.len() - 5];
    let bytes = stem.as_bytes();
    if bytes.len() < 15 {
        return None;
    }
    let tail = &stem[stem.len() - 15..];
    let bytes = tail.as_bytes();
    if bytes[0] != b'-'
        || &bytes[6..10] != b"-of-"
        || !bytes[1..6].iter().all(u8::is_ascii_digit)
        || !bytes[10..15].iter().all(u8::is_ascii_digit)
    {
        return None;
    }
    Some((stem.len() - 15, tail[10..15].to_owned()))
}

struct Group {
    key: String,
    files: Vec<Value>,
    size: i64,
    size_known: bool,
    quant: String,
}

impl Group {
    fn size_bytes(&self) -> Option<i64> {
        self.size_known.then_some(self.size)
    }
    fn size_mib(&self) -> Option<f64> {
        self.size_known
            .then(|| py_round(self.size as f64 / (1024.0 * 1024.0), 1))
    }
}

fn file_groups(files: &[Value]) -> Vec<Group> {
    let mut groups: Vec<Group> = Vec::new();
    for raw in files {
        if !is_gguf(raw) {
            continue;
        }
        let path = raw.get("path").and_then(Value::as_str).unwrap_or("");
        let size = value_int(raw.get("size"));
        let (key, quant_of_item) = match shard_match(path) {
            Some((offset, total)) => (
                format!("shards:{}:{}", &path[..offset], total),
                quant_of(raw),
            ),
            None => (format!("file:{path}"), quant_of(raw)),
        };
        let index = match groups.iter().position(|group| group.key == key) {
            Some(index) => index,
            None => {
                groups.push(Group {
                    key,
                    files: Vec::new(),
                    size: 0,
                    size_known: true,
                    quant: quant_of_item.clone(),
                });
                groups.len() - 1
            }
        };
        let group = &mut groups[index];
        group.files.push(raw.clone());
        match size {
            Some(value) => group.size = group.size.saturating_add(value),
            None => group.size_known = false,
        }
        if group.quant.is_empty() {
            group.quant = quant_of_item;
        }
    }
    for group in &mut groups {
        group.files.sort_by(|a, b| {
            a.get("path")
                .and_then(Value::as_str)
                .cmp(&b.get("path").and_then(Value::as_str))
        });
    }
    groups
}

fn fmt_thousands(value: i64) -> String {
    let digits = value.unsigned_abs().to_string();
    let mut out = String::new();
    for (index, ch) in digits.chars().enumerate() {
        if index > 0 && (digits.len() - index) % 3 == 0 {
            out.push(',');
        }
        out.push(ch);
    }
    if value < 0 { format!("-{out}") } else { out }
}

fn runtime_estimate(model_mib: Option<f64>, hardware: &Value, gpu_offload: bool) -> Value {
    let Some(model_mib) = model_mib.filter(|value| *value > 0.0) else {
        return json!({"available": false, "basis": "model size unknown"});
    };
    let model_gib = model_mib / 1024.0;
    let cpu = hardware.get("cpu").filter(|value| value.is_object());
    let cores = cpu
        .and_then(|cpu| value_int(cpu.get("physical_cores")))
        .filter(|value| *value != 0)
        .or_else(|| {
            cpu.and_then(|cpu| value_int(cpu.get("logical_cores")))
                .filter(|value| *value != 0)
        })
        .unwrap_or(4);
    let mut base = 45.0 * cores.clamp(2, 16) as f64 / model_gib.max(0.5);
    if gpu_offload {
        base *= 3.0;
    }
    let low = py_round(base * 0.45, 1).max(0.5);
    let high = py_round(base * 1.25, 1);
    json!({
        "available": true,
        "estimated": true,
        "low_tokens_per_sec": low,
        "high_tokens_per_sec": high,
        "basis": "rough llama.cpp heuristic from core count, model size and GPU offload",
        "confidence": "low",
        "assumptions": [
            "CPU-only unless a GPU backend and VRAM were both detected",
            "No competing CPU or GPU workload is running",
            "Actual speed depends on architecture, memory bandwidth and context length",
        ],
        "note": "This is a rough estimate, not a benchmark. Talven runs a measured benchmark after load.",
    })
}

/// Estimate model fit for a set of files on the supplied hardware report.
pub fn estimate_fit(files: &[Value], context_size: Option<i64>, hardware: &Value) -> Value {
    let gguf = files
        .iter()
        .filter(|item| is_gguf(item))
        .collect::<Vec<_>>();
    let owned: Vec<Value> = gguf.into_iter().cloned().collect();
    let model_mib = file_size_mib(&owned);
    let context = context_size.unwrap_or(DEFAULT_CONTEXT);
    let context = context.clamp(512, 131_072);
    let kv_mib = py_round(context as f64 / 1024.0 * KV_MIB_PER_1K_CONTEXT, 1);

    let ram = hardware.get("ram").filter(|value| value.is_object());
    let ram_total = ram.and_then(|ram| value_int(ram.get("total_mib")));
    let ram_available = ram.and_then(|ram| value_int(ram.get("available_mib")));
    let storage = hardware.get("storage").filter(|value| value.is_object());
    let storage_free = storage.and_then(|storage| value_int(storage.get("free_mib")));
    let runtime = hardware.get("runtime").filter(|value| value.is_object());
    let gpus = hardware
        .get("gpus")
        .and_then(Value::as_array)
        .cloned()
        .unwrap_or_default();

    let (estimated_ram, required_storage) = match model_mib {
        Some(size) => (
            Some((size * 1.08 + kv_mib + RUNTIME_OVERHEAD_MIB).ceil() as i64),
            Some((size * 1.15).ceil() as i64),
        ),
        None => (None, None),
    };

    let fits_total = matches!((estimated_ram, ram_total), (Some(est), Some(total)) if est <= total);
    let fits_available =
        matches!((estimated_ram, ram_available), (Some(est), Some(avail)) if est <= avail);
    let storage_ok =
        matches!((required_storage, storage_free), (Some(req), Some(free)) if req <= free);

    let mut gpu_backends = Map::new();
    for name in ["cuda", "vulkan", "rocm"] {
        if truthy(runtime.and_then(|runtime| runtime.get(name))) {
            gpu_backends.insert(name.to_owned(), Value::Bool(true));
        }
    }
    let measured_vram = gpus
        .iter()
        .filter_map(|gpu| value_int(gpu.get("vram_total_mib")))
        .filter(|value| *value != 0)
        .collect::<Vec<_>>();
    let max_vram = measured_vram.iter().copied().max();
    let gpu_offload_possible = !gpu_backends.is_empty() && max_vram.is_some();
    let full_gpu = matches!((model_mib, max_vram), (Some(size), Some(vram)) if size <= vram as f64);
    let partial_gpu =
        matches!((model_mib, max_vram), (Some(size), Some(vram)) if size > vram as f64);

    let mut reasons: Vec<String> = Vec::new();
    let has_gguf = !owned.is_empty();
    let mut verdict = "unknown";
    if !has_gguf {
        verdict = "unsupported";
        reasons.push(
            "No GGUF file was supplied; the bundled llama.cpp runtime only loads GGUF.".to_owned(),
        );
    } else if model_mib.is_none() {
        verdict = "unknown";
        reasons.push(
            "The registry did not publish an exact file size, so fit cannot be estimated."
                .to_owned(),
        );
    } else if required_storage.is_some() && storage_free.is_some() && !storage_ok {
        verdict = "insufficient_storage";
        reasons.push(format!(
            "Needs about {} MiB free for download and temporary data; only {} MiB is free.",
            fmt_thousands(required_storage.unwrap_or(0)),
            fmt_thousands(storage_free.unwrap_or(0))
        ));
    } else if fits_total && (fits_available || ram_available.is_none()) {
        verdict = if gpu_offload_possible {
            "runs_with_gpu_offload"
        } else {
            "runs"
        };
    } else if let (Some(total), Some(est)) = (ram_total, estimated_ram) {
        if est > total {
            verdict = "insufficient_ram";
            reasons.push(format!(
                "Needs about {} MiB RAM including a conservative KV-cache estimate; this machine has {} MiB total.",
                fmt_thousands(est),
                fmt_thousands(total)
            ));
        } else if fits_total {
            verdict = "runs";
        } else if ram_total.is_none() {
            verdict = "unknown";
            reasons.push("RAM could not be measured on this system.".to_owned());
        }
    } else if fits_total {
        verdict = "runs";
    } else if ram_total.is_none() {
        verdict = "unknown";
        reasons.push("RAM could not be measured on this system.".to_owned());
    }

    let mut recommendation = "Unknown";
    if matches!(verdict, "runs" | "runs_with_gpu_offload") {
        recommendation = "Recommended";
        if fits_available {
            if let (Some(avail), Some(est)) = (ram_available, estimated_ram) {
                if est as f64 > avail as f64 * 0.9 {
                    recommendation = "Tight";
                    reasons.push(
                        "It fits in currently available RAM, but leaves less than 10% headroom."
                            .to_owned(),
                    );
                }
            }
        } else if ram_available.is_some() {
            recommendation = "Tight";
            reasons.push(
                "It fits the installed RAM, but not the RAM currently available; close other applications before loading it."
                    .to_owned(),
            );
        }
        if gpu_offload_possible {
            reasons.push(
                "GPU offload is possible with the bundled backend and reported VRAM.".to_owned(),
            );
        }
    } else if matches!(verdict, "insufficient_ram" | "insufficient_storage") {
        recommendation = "Not recommended";
    } else if verdict == "unsupported" {
        recommendation = "Unsupported";
    }

    let runtime_estimate = runtime_estimate(model_mib, hardware, gpu_offload_possible);

    json!({
        "verdict": verdict,
        "recommendation": recommendation,
        "label": recommendation,
        "reasons": reasons,
        "model_size_mib": model_mib,
        "estimated_ram_mib": estimated_ram,
        "estimated_kv_cache_mib": kv_mib,
        "runtime_overhead_mib": RUNTIME_OVERHEAD_MIB,
        "required_storage_mib": required_storage,
        "storage_free_mib": storage_free,
        "storage_ok": storage_ok,
        "ram_total_mib": ram_total,
        "ram_available_mib": ram_available,
        "fits_total_ram": fits_total,
        "fits_available_ram": fits_available,
        "gpu_offload_possible": gpu_offload_possible,
        "gpu_backends": Value::Object(gpu_backends),
        "gpu_vram_mib": max_vram,
        "full_gpu_offload": full_gpu,
        "partial_gpu_offload": partial_gpu,
        "runtime_estimate": runtime_estimate,
        "context_size": context,
        "confidence": "low",
        "estimated": true,
        "assumptions": {
            "runtime_overhead_mib": RUNTIME_OVERHEAD_MIB,
            "kv_cache_mib_per_1024_context": KV_MIB_PER_1K_CONTEXT,
            "storage_headroom_percent": 15,
            "context_size": context,
            "note": "Architecture-specific KV cache and runtime overhead are approximated.",
        },
        "note": "RAM, storage and runtime numbers are estimates for this machine, not guarantees. KV-cache size depends on the model architecture; unknown hardware is reported as unknown rather than zero.",
    })
}

struct Scored {
    fit_rank: u8,
    quant_rank: i32,
    size: i64,
    group: Group,
    fit: Value,
    quant: String,
}

fn fits_rank(fit: &Value, allow_low_memory: bool) -> u8 {
    match fit.get("verdict").and_then(Value::as_str).unwrap_or("") {
        "runs" | "runs_with_gpu_offload" => {
            if fit.get("recommendation").and_then(Value::as_str) == Some("Recommended") {
                0
            } else {
                1
            }
        }
        "unknown" => 2,
        "insufficient_ram" => {
            if allow_low_memory {
                3
            } else {
                5
            }
        }
        "insufficient_storage" => 4,
        _ => 6,
    }
}

/// Choose one quantisation group (with all its shards) that fits the machine.
/// Mirrors `select_model_file` in Python, including tie-breaking order.
pub fn select_model_file(
    files: &[Value],
    context_size: Option<i64>,
    hardware: &Value,
    preferred_quant: &str,
    allow_low_memory: bool,
) -> Option<Value> {
    let groups = file_groups(files);
    if groups.is_empty() {
        return None;
    }
    let preferred = preferred_quant.trim().to_ascii_uppercase();
    let mut scored: Vec<Scored> = groups
        .into_iter()
        .map(|group| {
            let fit = estimate_fit(&group.files, context_size, hardware);
            let fit_rank = fits_rank(&fit, allow_low_memory);
            let quant = group.quant.to_ascii_uppercase();
            let quant_rank = if !preferred.is_empty() && quant == preferred {
                -1
            } else {
                quant_preference(&quant)
            };
            let size = group.size_bytes().unwrap_or(1_i64 << 62);
            Scored {
                fit_rank,
                quant_rank,
                size,
                group,
                fit,
                quant,
            }
        })
        .collect();

    scored.sort_by(|a, b| {
        let key_a = (
            a.fit_rank,
            if a.fit_rank >= 2 { a.size } else { 0 },
            a.quant_rank,
            a.size,
        );
        let key_b = (
            b.fit_rank,
            if b.fit_rank >= 2 { b.size } else { 0 },
            b.quant_rank,
            b.size,
        );
        key_a.cmp(&key_b).then(Ordering::Equal)
    });
    if scored.first().is_some_and(|entry| entry.fit_rank >= 2) {
        scored.sort_by(|a, b| {
            (a.fit_rank, a.size, a.quant_rank).cmp(&(b.fit_rank, b.size, b.quant_rank))
        });
    }
    let best = scored.into_iter().next()?;
    let fits = best.fit_rank == 0;
    let available = best
        .fit
        .get("runtime_estimate")
        .and_then(|value| value.get("available"))
        .and_then(Value::as_bool)
        .unwrap_or(false);
    let recommendation = best
        .fit
        .get("recommendation")
        .and_then(Value::as_str)
        .unwrap_or("Unknown")
        .to_owned();
    Some(json!({
        "key": best.group.key,
        "quant": best.quant,
        "files": best.group.files,
        "size_bytes": best.group.size_bytes(),
        "size_mib": best.group.size_mib(),
        "fit": best.fit,
        "fits": fits,
        "recommendation": recommendation,
        "available": available,
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn hardware(total: i64, available: i64, storage_free: i64, cores: i64) -> Value {
        json!({
            "ram": {"total_mib": total, "available_mib": available},
            "storage": {"free_mib": storage_free},
            "cpu": {"physical_cores": cores, "logical_cores": cores * 2},
            "runtime": {"cpu": true},
            "gpus": [],
        })
    }

    #[test]
    fn fits_small_model_with_recommended_verdict() {
        let hw = hardware(16384, 12000, 100_000, 8);
        let files = vec![json!({"path": "m-Q4_K_M.gguf", "size": 4_000_000_000_i64})];
        let fit = estimate_fit(&files, Some(4096), &hw);
        assert_eq!(fit["verdict"], json!("runs"));
        assert_eq!(fit["recommendation"], json!("Recommended"));
        assert_eq!(fit["estimated_kv_cache_mib"], json!(240.0));
        // ceil(3814.7*1.08 + 240 + 512) = 4872
        assert_eq!(fit["estimated_ram_mib"], json!(4872));
        assert_eq!(fit["runtime_estimate"]["available"], json!(true));
    }

    #[test]
    fn too_large_model_is_not_recommended() {
        let hw = hardware(8192, 8192, 100_000, 4);
        let files = vec![json!({"path": "m-Q8_0.gguf", "size": 12_000_000_000_i64})];
        let fit = estimate_fit(&files, Some(4096), &hw);
        assert_eq!(fit["verdict"], json!("insufficient_ram"));
        assert_eq!(fit["recommendation"], json!("Not recommended"));
    }

    #[test]
    fn tight_available_memory_and_storage_and_gpu_offload() {
        let mut hw = hardware(16384, 4700, 100_000, 8);
        let files = vec![json!({"path": "m-Q4_K_M.gguf", "size": 3_500_000_000_i64})];
        let fit = estimate_fit(&files, Some(4096), &hw);
        assert_eq!(fit["verdict"], json!("runs"));
        assert_eq!(fit["recommendation"], json!("Tight"));
        assert_eq!(fit["fits_available_ram"], json!(true));

        hw["runtime"]["cuda"] = json!(true);
        hw["gpus"] = json!([{"vram_total_mib": 8192}]);
        let gpu_fit = estimate_fit(&files, Some(4096), &hw);
        assert_eq!(gpu_fit["verdict"], json!("runs_with_gpu_offload"));
        assert_eq!(gpu_fit["gpu_vram_mib"], json!(8192));
        assert_eq!(gpu_fit["full_gpu_offload"], json!(true));

        let starved = hardware(16384, 12000, 10, 8);
        let no_disk = estimate_fit(&files, None, &starved);
        assert_eq!(no_disk["verdict"], json!("insufficient_storage"));
    }

    #[test]
    fn non_gguf_and_unknown_hardware_are_honest() {
        let hw = json!({"ram": {}, "storage": {}, "runtime": {}, "gpus": []});
        let none = estimate_fit(
            &[json!({"path": "model.safetensors", "size": 100})],
            None,
            &hw,
        );
        assert_eq!(none["verdict"], json!("unsupported"));
        let unknown = estimate_fit(&[json!({"path": "m.gguf", "size": 100})], None, &hw);
        assert_eq!(unknown["verdict"], json!("unknown"));
        let no_size = estimate_fit(
            &[json!({"path": "m.gguf"})],
            None,
            &hardware(16384, 16000, 100_000, 8),
        );
        assert_eq!(no_size["verdict"], json!("unknown"));
    }

    #[test]
    fn groups_shards_and_prefers_fitting_quant() {
        let hw = hardware(16384, 15000, 100_000, 8);
        let files = vec![
            json!({"path": "big-Q8_0.gguf", "size": 9_000_000_000_i64}),
            json!({"path": "big-Q4_K_M-00001-of-00002.gguf", "size": 2_000_000_000_i64}),
            json!({"path": "big-Q4_K_M-00002-of-00002.gguf", "size": 2_000_000_000_i64}),
        ];
        let selected = select_model_file(&files, None, &hw, "", false).expect("selection");
        assert_eq!(selected["quant"], json!("Q4_K_M"));
        assert_eq!(selected["files"].as_array().unwrap().len(), 2);
        assert_eq!(selected["size_bytes"], json!(4_000_000_000_i64));
        assert_eq!(selected["fits"], json!(true));

        let preferred = select_model_file(&files, None, &hw, "q8_0", false).expect("preferred");
        assert_eq!(preferred["quant"], json!("Q8_0"));

        let tiny = hardware(4096, 3000, 1000, 4);
        let smallest = select_model_file(&files, None, &tiny, "", false).expect("smallest");
        assert_eq!(smallest["quant"], json!("Q4_K_M"));
        assert_eq!(smallest["fits"], json!(false));
    }

    #[test]
    fn quant_of_extracts_from_paths() {
        assert_eq!(
            quant_of(&json!({"path": "x/Qwen2.5-Q4_K_M.gguf"})),
            "Q4_K_M"
        );
        assert_eq!(quant_of(&json!({"path": "x/model-IQ3_XS.gguf"})), "IQ3_XS");
        assert_eq!(quant_of(&json!({"path": "x/model-f16.gguf"})), "F16");
        assert_eq!(
            quant_of(&json!({"path": "x/model.gguf", "quant": "q5_k_s"})),
            "Q5_K_S"
        );
        assert_eq!(quant_of(&json!({"path": "x/model.gguf"})), "");
    }
}

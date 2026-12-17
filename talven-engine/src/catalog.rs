//! Registry payload normalisation with parity to `src/core/model_catalog.py`.
//!
//! Pure metadata work: turn a Hugging Face style registry response into the
//! stable, de-duplicable summary the desktop UI displays.  Provenance keeps
//! registry facts separate from publisher claims.

use crate::fit;
use serde_json::{Map, Value, json};

const MAX_EXCERPT_CHARS: usize = 1200;

fn str_field<'a>(value: &'a Value, key: &str) -> &'a str {
    value.get(key).and_then(Value::as_str).unwrap_or("")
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

fn as_int(value: Option<&Value>) -> Option<i64> {
    match value? {
        Value::Number(number) => number.as_i64().or_else(|| {
            number
                .as_f64()
                .filter(|v| v.is_finite())
                .map(|v| v.trunc() as i64)
        }),
        Value::String(text) => text.trim().parse::<i64>().ok(),
        _ => None,
    }
}

fn truncate_chars(text: &str, limit: usize) -> String {
    text.chars().take(limit).collect()
}

fn is_word_char(c: char) -> bool {
    c.is_alphanumeric() || c == '_'
}

/// Port of `canonical_model_key`: a stable de-duplication key across registries.
pub fn canonical_model_key(model_id: &str) -> String {
    let mut text = model_id.to_lowercase();
    if text.contains('/') && !text.contains(':') && !text.starts_with("http") {
        if let Some(index) = text.rfind('/') {
            text = text[index + 1..].to_owned();
        }
    }
    text = text.replace(':', "-");

    const FAMILY: &[&str] = &[
        "gguf", "ggml", "awq", "gptq", "imatrix", "bnb4", "4bit", "8bit",
    ];
    text = strip_suffixes(&text, |slice| {
        FAMILY
            .iter()
            .find(|name| slice.starts_with(**name))
            .map(|name| name.len())
    });
    text = strip_suffixes(&text, quant_suffix_len);
    // Collapse runs of '-' and '_' into one '-', then trim '-' and '_'.
    let mut collapsed = String::with_capacity(text.len());
    let mut previous_separator = false;
    for c in text.chars() {
        if c == '-' || c == '_' {
            if !previous_separator {
                collapsed.push('-');
            }
            previous_separator = true;
        } else {
            collapsed.push(c);
            previous_separator = false;
        }
    }
    collapsed.trim_matches(['-', '_']).to_owned()
}

fn strip_suffixes(text: &str, match_len: impl Fn(&str) -> Option<usize>) -> String {
    let bytes = text.as_bytes();
    let mut out = String::with_capacity(text.len());
    let mut index = 0;
    while index < bytes.len() {
        if (bytes[index] == b'-' || bytes[index] == b'_') && index + 1 < bytes.len() {
            let rest = &text[index + 1..];
            if let Some(len) = match_len(rest) {
                // Word boundary check: the character after the keyword must not
                // be a word character.
                let after = rest[len..].chars().next();
                if after.is_none_or(|c| !is_word_char(c)) {
                    index += 1 + len;
                    continue;
                }
            }
        }
        let ch = text[index..].chars().next().expect("char boundary");
        out.push(ch);
        index += ch.len_utf8();
    }
    out
}

/// Length of a quantisation suffix (`iq\d(?:_[a-z0-9]+)* | q\d... | f16 | bf16 | f32 | fp16`).
fn quant_suffix_len(rest: &str) -> Option<usize> {
    let lower = rest.to_ascii_lowercase();
    for (prefix, needs_digit) in [
        ("iq", true),
        ("q", true),
        ("bf16", false),
        ("fp16", false),
        ("f16", false),
        ("f32", false),
    ] {
        if !lower.starts_with(prefix) {
            continue;
        }
        if !needs_digit {
            return Some(prefix.len());
        }
        let after_prefix = &lower[prefix.len()..];
        let digits = after_prefix
            .chars()
            .take_while(char::is_ascii_digit)
            .count();
        if digits == 0 {
            continue;
        }
        let mut length = prefix.len() + digits;
        loop {
            let tail = &lower[length..];
            if !tail.starts_with('_') {
                break;
            }
            let count = tail[1..]
                .chars()
                .take_while(char::is_ascii_alphanumeric)
                .count();
            if count == 0 {
                break;
            }
            length += 1 + count;
        }
        return Some(length);
    }
    None
}

/// Port of `_PARAM_RE` search over the model id with '-' replaced by ' '.
pub fn params_from_id(model_id: &str) -> Option<f64> {
    let text = model_id.replace('-', " ");
    let chars: Vec<char> = text.chars().collect();
    let mut index = 0;
    while index < chars.len() {
        if !chars[index].is_ascii_digit() {
            index += 1;
            continue;
        }
        let start = index;
        while index < chars.len() && chars[index].is_ascii_digit() {
            index += 1;
        }
        if index < chars.len()
            && chars[index] == '.'
            && index + 1 < chars.len()
            && chars[index + 1].is_ascii_digit()
        {
            index += 1;
            while index < chars.len() && chars[index].is_ascii_digit() {
                index += 1;
            }
        }
        let number_text: String = chars[start..index].iter().collect();
        let mut cursor = index;
        while cursor < chars.len() && chars[cursor].is_whitespace() {
            cursor += 1;
        }
        if cursor < chars.len()
            && (chars[cursor] == 'x' || chars[cursor] == 'X' || chars[cursor] == '×')
        {
            cursor += 1;
            while cursor < chars.len() && chars[cursor].is_whitespace() {
                cursor += 1;
            }
        }
        if cursor < chars.len() && matches!(chars[cursor], 'b' | 'B' | 'm' | 'M') {
            let after = chars.get(cursor + 1).copied();
            if after.is_none_or(|c| !is_word_char(c)) {
                let value: f64 = number_text.parse().ok()?;
                let unit = chars[cursor].to_ascii_lowercase();
                return Some(
                    value
                        * if unit == 'b' {
                            1_000_000_000.0
                        } else {
                            1_000_000.0
                        },
                );
            }
        }
        index = start + 1;
    }
    None
}

fn valid_quant_at(chars: &[char], start: usize) -> Option<usize> {
    let lower: String = chars[start..]
        .iter()
        .collect::<String>()
        .to_ascii_lowercase();
    let lower_chars: Vec<char> = lower.chars().collect();
    for (prefix, needs_digit) in [
        ("iq", true),
        ("q", true),
        ("f16", false),
        ("bf16", false),
        ("f32", false),
    ] {
        let prefix_chars: Vec<char> = prefix.chars().collect();
        if lower_chars.len() < prefix_chars.len()
            || lower_chars[..prefix_chars.len()] != prefix_chars[..]
        {
            continue;
        }
        if !needs_digit {
            return Some(prefix_chars.len());
        }
        let mut cursor = prefix_chars.len();
        let digits_start = cursor;
        while cursor < lower_chars.len() && lower_chars[cursor].is_ascii_digit() {
            cursor += 1;
        }
        if cursor == digits_start {
            continue;
        }
        loop {
            if cursor >= lower_chars.len() || lower_chars[cursor] != '_' {
                break;
            }
            let mut end = cursor + 1;
            while end < lower_chars.len() && lower_chars[end].is_ascii_alphanumeric() {
                end += 1;
            }
            if end == cursor + 1 {
                break;
            }
            cursor = end;
        }
        return Some(cursor);
    }
    None
}

/// Port of `_QUANT_RE.search(Path(path).stem)` used by `ModelFile.quant`.
pub fn quant_from_path(path: &str) -> String {
    let stem = match path.rfind('.') {
        Some(index) if index > 0 => &path[..index],
        _ => path,
    };
    let chars: Vec<char> = stem.chars().collect();
    for start in 0..chars.len() {
        if let Some(length) = valid_quant_at(&chars, start) {
            return chars[start..start + length]
                .iter()
                .collect::<String>()
                .to_ascii_uppercase();
        }
    }
    String::new()
}

fn shard_of(path: &str) -> Option<(i64, i64)> {
    let lower = path.to_ascii_lowercase();
    if !lower.ends_with(".gguf") || path.len() < 20 {
        return None;
    }
    let stem = &path[..path.len() - 5];
    let tail = &stem[stem.len() - 15..];
    let bytes = tail.as_bytes();
    if bytes[0] != b'-' || &bytes[6..10] != b"-of-" {
        return None;
    }
    if !bytes[1..6].iter().all(u8::is_ascii_digit) || !bytes[10..15].iter().all(u8::is_ascii_digit)
    {
        return None;
    }
    let shard = tail[1..6].parse::<i64>().ok()?;
    let total = tail[10..15].parse::<i64>().ok()?;
    Some((shard, total))
}

fn normalize_file(sibling: &Value) -> Option<Value> {
    let name = {
        let candidate = str_field(sibling, "rfilename");
        if candidate.is_empty() {
            str_field(sibling, "path")
        } else {
            candidate
        }
    };
    if name.is_empty() {
        return None;
    }
    let lfs = sibling.get("lfs").filter(|value| value.is_object());
    let size = sibling
        .get("size")
        .and_then(|value| as_int(Some(value)))
        .or_else(|| lfs.and_then(|lfs| as_int(lfs.get("size"))))
        .filter(|value| *value != 0);
    let sha = sibling
        .get("sha256")
        .and_then(Value::as_str)
        .filter(|text| !text.is_empty())
        .or_else(|| {
            lfs.and_then(|lfs| lfs.get("sha256"))
                .and_then(Value::as_str)
                .filter(|text| !text.is_empty())
        })
        .map(str::to_owned);
    let (shard, shard_total) = if name.to_ascii_lowercase().ends_with(".gguf") {
        shard_of(&name).unwrap_or((0, 1))
    } else {
        (0, 1)
    };
    let size_mib = size.map(|bytes| {
        let value = bytes as f64 / (1024.0 * 1024.0);
        (value * 10.0).round() / 10.0
    });
    Some(json!({
        "path": name,
        "size": size,
        "sha256": sha,
        "shard": shard,
        "shard_total": shard_total,
        "source": "huggingface",
        "tag": "",
        "manifest_url": "",
        "url": "",
        "quant": quant_from_path(&name),
        "size_mib": size_mib,
    }))
}

fn uncensored_label(tags: &[String], card_text: &str) -> (String, Vec<String>) {
    let tag_set: Vec<String> = tags.iter().map(|tag| tag.to_lowercase()).collect();
    let lowered = card_text.to_lowercase();
    let mut evidence: Vec<String> = Vec::new();
    for tag in [
        "uncensored",
        "abliterated",
        "unfiltered",
        "low-refusal",
        "uncensored-model",
    ] {
        if tag_set.iter().any(|item| item == tag) {
            evidence.push(format!("registry tag: {tag}"));
        }
    }
    for phrase in [
        "uncensored",
        "abliterated",
        "low refusal",
        "low-refusal",
        "unfiltered",
        "less restrictive",
        "less-restrictive",
        "no refusals",
    ] {
        if lowered.contains(phrase) {
            evidence.push(format!("model card mentions: {phrase}"));
        }
    }
    evidence.truncate(5);
    if evidence.is_empty() {
        return (String::new(), evidence);
    }
    if lowered.contains("fine-tune") || lowered.contains("finetune") {
        ("Less-restrictive fine-tune".to_owned(), evidence)
    } else {
        ("Publisher-described as uncensored".to_owned(), evidence)
    }
}

fn context_length(payload: &Value, card: &Value) -> (Option<i64>, String) {
    const KEYS: [&str; 6] = [
        "max_position_embeddings",
        "max_sequence_length",
        "context_length",
        "n_ctx",
        "seq_length",
        "n_ctx_train",
    ];
    let mut sources: Vec<(&Value, &str)> = Vec::new();
    if let Some(config) = payload.get("config").filter(|value| value.is_object()) {
        sources.push((config, "registry config"));
    }
    sources.push((card, "model card"));
    for (source, label) in sources {
        for key in KEYS {
            if let Some(value) = source.get(key).and_then(|value| as_int(Some(value))) {
                if value > 0 {
                    return (Some(value), label.to_owned());
                }
            }
        }
    }
    let text = format!(
        "{} {}",
        card.get("description")
            .and_then(Value::as_str)
            .unwrap_or(""),
        card.get("summary").and_then(Value::as_str).unwrap_or("")
    );
    // Regex `(?i)(\d{3,6})\s*(?:token|context)`.
    let lower = text.to_lowercase();
    let chars: Vec<char> = lower.chars().collect();
    let mut index = 0;
    while index < chars.len() {
        if !chars[index].is_ascii_digit() {
            index += 1;
            continue;
        }
        let start = index;
        while index < chars.len() && chars[index].is_ascii_digit() {
            index += 1;
        }
        let digits = index - start;
        if (3..=6).contains(&digits) {
            let mut cursor = index;
            while cursor < chars.len() && chars[cursor].is_whitespace() {
                cursor += 1;
            }
            let rest: String = chars[cursor..].iter().collect();
            if rest.starts_with("token") || rest.starts_with("context") {
                let text: String = chars[start..index].iter().collect();
                if let Ok(value) = text.parse::<i64>() {
                    return (Some(value), "model card text".to_owned());
                }
            }
        }
    }
    (None, String::new())
}

fn license_from_card(payload: &Value, card: &Value, tags: &[String]) -> String {
    let data = card.get("cardData").filter(|value| value.is_object());
    if let Some(license_value) = data.and_then(|data| data.get("license")) {
        match license_value {
            Value::String(text) if !text.is_empty() => return text.clone(),
            Value::Array(items) => {
                let joined = items
                    .iter()
                    .map(|item| match item {
                        Value::String(text) => text.clone(),
                        other => other.to_string(),
                    })
                    .collect::<Vec<_>>()
                    .join(", ");
                if !joined.is_empty() {
                    return joined;
                }
            }
            _ => {}
        }
    }
    for tag in tags {
        if let Some(rest) = tag.strip_prefix("license:") {
            return rest.to_owned();
        }
    }
    let _ = payload;
    String::new()
}

fn card_excerpt(payload: &Value) -> String {
    if let Some(card) = payload.get("cardData").filter(|value| value.is_object()) {
        for key in ["description", "summary", "model-index"] {
            if let Some(Value::String(text)) = card.get(key) {
                let trimmed = text.trim();
                if !trimmed.is_empty() {
                    return truncate_chars(trimmed, 1000);
                }
            }
        }
    }
    let text = {
        let readme = str_field(payload, "readme");
        if readme.is_empty() {
            str_field(payload, "description")
        } else {
            readme
        }
    };
    truncate_chars(text, 1000)
}

fn metadata_provenance(
    summary: &Map<String, Value>,
    verified_files: &[Value],
    has_digest: bool,
) -> Value {
    let context_source = summary
        .get("context_source")
        .and_then(Value::as_str)
        .unwrap_or("");
    let context_length_value = summary
        .get("context_length")
        .cloned()
        .unwrap_or(Value::Null);
    let excerpt = summary
        .get("model_card_excerpt")
        .and_then(Value::as_str)
        .unwrap_or("");
    json!({
        "registry_reported": {
            "source": summary.get("source").cloned().unwrap_or(json!("huggingface")),
            "id": summary.get("id").cloned().unwrap_or(Value::Null),
            "publisher": summary.get("publisher").cloned().unwrap_or(json!("")),
            "downloads": summary.get("downloads").cloned().unwrap_or(json!(0)),
            "likes": summary.get("likes").cloned().unwrap_or(json!(0)),
            "updated": summary.get("updated").cloned().unwrap_or(json!("")),
            "gated": summary.get("gated").cloned().unwrap_or(json!(false)),
            "files": verified_files,
            "has_checksum": has_digest,
        },
        "publisher_claimed": {
            "uncensored_label": summary.get("uncensored_label").cloned().unwrap_or(json!("")),
            "uncensored_evidence": summary.get("uncensored_evidence").cloned().unwrap_or(json!([])),
            "license": summary.get("license").cloned().unwrap_or(json!("")),
            "context_length": if context_source == "registry config" { Value::Null } else { context_length_value.clone() },
            "description": truncate_chars(excerpt, 600),
        },
        "inferred": {
            "parameters": summary.get("parameters").cloned().unwrap_or(Value::Null),
            "context_length": if context_source == "registry config" { context_length_value } else { Value::Null },
        },
        "refusal_behaviour_verified": false,
        "note": "Registry-reported facts are not independently guaranteed. A publisher's 'uncensored' label is not proof that the model never refuses; only a local behavioural test can show that.",
    })
}

/// Normalise one registry payload.  Mirrors `normalize_model(payload, with_files).to_dict()`.
pub fn normalize_model(payload: &Value, with_files: bool) -> Result<Value, (String, String)> {
    let model_id = {
        let id = str_field(payload, "id");
        if id.is_empty() {
            str_field(payload, "modelId").trim()
        } else {
            id.trim()
        }
    };
    if model_id.is_empty() {
        return Err((
            "malformed_response".to_owned(),
            "The registry returned a model without an id.".to_owned(),
        ));
    }
    let tags: Vec<String> = payload
        .get("tags")
        .and_then(Value::as_array)
        .map(|items| {
            items
                .iter()
                .map(|tag| match tag {
                    Value::String(text) => text.clone(),
                    other => other.to_string(),
                })
                .filter(|tag| !tag.trim().is_empty())
                .collect()
        })
        .unwrap_or_default();
    let card = payload
        .get("cardData")
        .filter(|value| value.is_object())
        .cloned()
        .unwrap_or_else(|| json!({}));
    let mut card_text = String::new();
    for key in ["model-index", "description"] {
        if let Some(Value::String(text)) = card.get(key) {
            card_text.push(' ');
            card_text.push_str(text);
        }
    }
    let files: Vec<Value> = payload
        .get("siblings")
        .and_then(Value::as_array)
        .map(|items| items.iter().filter_map(normalize_file).collect())
        .unwrap_or_default();
    let gguf_files: Vec<Value> = files
        .iter()
        .filter(|item| {
            item.get("path")
                .and_then(Value::as_str)
                .is_some_and(|path| path.to_ascii_lowercase().ends_with(".gguf"))
        })
        .cloned()
        .collect();
    let (label, evidence) = uncensored_label(&tags, &card_text);
    let license = license_from_card(payload, &card, &tags);
    let (context, context_source) = context_length(payload, &card);
    let gguf = !gguf_files.is_empty() || tags.iter().any(|tag| tag.eq_ignore_ascii_case("gguf"));
    let title = model_id.rsplit('/').next().unwrap_or(model_id).to_owned();
    let publisher = if model_id.contains('/') {
        model_id.split('/').next().unwrap_or("").to_owned()
    } else {
        String::new()
    };
    let downloads = as_int(payload.get("downloads")).unwrap_or(0);
    let likes = as_int(payload.get("likes")).unwrap_or(0);
    let updated = {
        let last_modified = str_field(payload, "lastModified");
        if last_modified.is_empty() {
            str_field(payload, "last_modified").to_owned()
        } else {
            last_modified.to_owned()
        }
    };
    let gated = payload.get("gated").cloned().unwrap_or(json!(false));
    let private = truthy(payload.get("private"));
    let excerpt = card_excerpt(payload)
        .chars()
        .take(MAX_EXCERPT_CHARS)
        .collect::<String>();
    let selected_files: Vec<Value> = if with_files {
        files.clone()
    } else {
        gguf_files.clone()
    };

    let mut summary = Map::new();
    let insert = |map: &mut Map<String, Value>, key: &str, value: Value| {
        map.insert(key.to_owned(), value);
    };
    insert(&mut summary, "id", json!(model_id));
    insert(
        &mut summary,
        "key",
        json!(format!("huggingface:{model_id}")),
    );
    insert(&mut summary, "title", json!(title));
    insert(&mut summary, "publisher", json!(publisher));
    insert(&mut summary, "downloads", json!(downloads));
    insert(&mut summary, "likes", json!(likes));
    insert(&mut summary, "tags", json!(tags));
    insert(
        &mut summary,
        "pipeline_tag",
        json!(str_field(payload, "pipeline_tag")),
    );
    insert(
        &mut summary,
        "library",
        json!(str_field(payload, "library_name")),
    );
    insert(&mut summary, "updated", json!(updated));
    insert(&mut summary, "gated", gated);
    insert(&mut summary, "private", json!(private));
    insert(&mut summary, "gguf", json!(gguf));
    insert(&mut summary, "uncensored_label", json!(label));
    insert(&mut summary, "uncensored_evidence", json!(evidence));
    insert(&mut summary, "files", json!(selected_files));
    insert(&mut summary, "license", json!(license));
    insert(&mut summary, "model_card_excerpt", json!(excerpt));
    insert(
        &mut summary,
        "url",
        json!(format!("https://huggingface.co/{model_id}")),
    );
    insert(&mut summary, "context_length", json!(context));
    insert(&mut summary, "context_source", json!(context_source));
    insert(&mut summary, "source", json!("huggingface"));
    insert(&mut summary, "provider", json!("huggingface"));
    insert(&mut summary, "provider_label", json!("Hugging Face"));
    insert(&mut summary, "publisher_kind", json!("community"));
    insert(&mut summary, "description", json!(""));
    insert(
        &mut summary,
        "canonical_key",
        json!(canonical_model_key(model_id)),
    );
    insert(&mut summary, "parameters", json!(params_from_id(model_id)));

    let verified_files: Vec<Value> = gguf_files
        .iter()
        .filter(|item| !item["size"].is_null())
        .map(|item| json!({"path": item["path"], "size": item["size"], "sha256": item["sha256"]}))
        .collect();
    let has_digest = verified_files.iter().any(|item| {
        item.get("sha256")
            .and_then(Value::as_str)
            .is_some_and(|text| !text.is_empty())
    });
    let provenance = metadata_provenance(&summary, &verified_files, has_digest);
    insert(&mut summary, "metadata", provenance);
    Ok(Value::Object(summary))
}

/// Attach fit information the way `_attach_fit` does in Python.
pub fn attach_fit(summary: &mut Value, hardware: &Value) {
    let gguf: Vec<Value> = summary
        .get("files")
        .and_then(Value::as_array)
        .map(|items| {
            items
                .iter()
                .filter(|item| {
                    item.get("path")
                        .and_then(Value::as_str)
                        .is_some_and(|path| path.to_ascii_lowercase().ends_with(".gguf"))
                })
                .cloned()
                .collect()
        })
        .unwrap_or_default();
    let context = summary.get("context_length").and_then(Value::as_i64);
    if let Some(selected) = fit::select_model_file(&gguf, context, hardware, "", false) {
        let first_path = selected["files"][0]["path"].clone();
        let paths: Vec<Value> = selected["files"]
            .as_array()
            .map(|items| items.iter().map(|item| item["path"].clone()).collect())
            .unwrap_or_default();
        if let Some(object) = summary.as_object_mut() {
            object.insert("fit".to_owned(), selected["fit"].clone());
            object.insert(
                "selected_file".to_owned(),
                json!({
                    "quant": selected["quant"],
                    "path": first_path,
                    "files": paths,
                    "size_bytes": selected["size_bytes"],
                    "size_mib": selected["size_mib"],
                }),
            );
        }
    } else if let Some(object) = summary.as_object_mut() {
        object.insert(
            "fit".to_owned(),
            json!({
                "verdict": "unsupported",
                "reasons": ["This listing does not expose a downloadable GGUF file."],
                "estimated": true,
                "confidence": "low",
            }),
        );
        object.insert("selected_file".to_owned(), Value::Null);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn canonical_keys_match_python_examples() {
        assert_eq!(
            canonical_model_key("Qwen/Qwen2.5-Coder-7B-Instruct-GGUF"),
            "qwen2.5-coder-7b-instruct"
        );
        assert_eq!(
            canonical_model_key("bartowski/Llama-3.1-8B-Instruct-GGUF"),
            "llama-3.1-8b-instruct"
        );
        assert_eq!(
            canonical_model_key("TheBloke/Mistral-7B-Instruct-v0.2-GGUF"),
            "mistral-7b-instruct-v0.2"
        );
        assert_eq!(
            canonical_model_key("unsloth/phi-4-GGUF:Q4_K_M"),
            "unsloth/phi-4"
        );
        assert_eq!(
            canonical_model_key("TheBloke/Model-7B-GGUF.IQ4_XS"),
            "model-7b.iq4-xs"
        );
        assert_eq!(canonical_model_key("org/model-8B-fp16"), "model-8b");
        assert_eq!(
            canonical_model_key("http://example.com/model-gguf"),
            "http-//example.com/model"
        );
        assert_eq!(canonical_model_key("Model_Q8_0_GGUF"), "model");
    }

    #[test]
    fn params_parsing_matches_python() {
        assert_eq!(
            params_from_id("Qwen/Qwen2.5-Coder-7B-Instruct-GGUF"),
            Some(7e9)
        );
        assert_eq!(params_from_id("Qwen2.5-Coder-1.5B"), Some(1.5e9));
        assert_eq!(params_from_id("org/model-500M"), Some(500e6));
        assert_eq!(params_from_id("org/model-7b"), Some(7e9));
        assert_eq!(params_from_id("org/model-128k"), None);
    }

    #[test]
    fn normalizes_payload_and_attaches_fit() {
        let payload = json!({
            "id": "Qwen/Qwen2.5-Coder-7B-Instruct-GGUF",
            "tags": ["gguf", "code", "license:apache-2.0", "uncensored"],
            "downloads": 1200,
            "likes": 42,
            "pipeline_tag": "text-generation",
            "cardData": {
                "license": "apache-2.0",
                "description": "A fine-tune uncensored coder model. 32768 tokens context.",
                "model-index": "release notes",
            },
            "siblings": [
                {"rfilename": "README.md", "size": 2000},
                {"rfilename": "qwen2.5-coder-7b-instruct-q4_k_m.gguf", "size": 4_000_000_000_i64, "lfs": {"sha256": "abc"}},
                {"rfilename": "qwen2.5-coder-7b-instruct-q8_0.gguf", "size": 8_000_000_000_i64},
            ],
        });
        let summary = normalize_model(&payload, false).expect("normalize");
        assert_eq!(summary["title"], json!("Qwen2.5-Coder-7B-Instruct-GGUF"));
        assert_eq!(summary["publisher"], json!("Qwen"));
        assert_eq!(summary["canonical_key"], json!("qwen2.5-coder-7b-instruct"));
        assert_eq!(summary["license"], json!("apache-2.0"));
        assert_eq!(summary["context_length"], json!(32768));
        assert_eq!(summary["context_source"], json!("model card text"));
        assert_eq!(
            summary["uncensored_label"],
            json!("Less-restrictive fine-tune")
        );
        assert_eq!(summary["files"].as_array().unwrap().len(), 2);
        assert_eq!(summary["files"][0]["quant"], json!("Q4_K_M"));
        assert_eq!(
            summary["metadata"]["registry_reported"]["has_checksum"],
            json!(true)
        );
        assert_eq!(
            summary["metadata"]["publisher_claimed"]["context_length"],
            json!(32768)
        );
        assert_eq!(
            summary["metadata"]["inferred"]["context_length"],
            Value::Null
        );

        let mut with_fit = summary.clone();
        let hw = json!({
            "ram": {"total_mib": 16384, "available_mib": 12000},
            "storage": {"free_mib": 100000},
            "cpu": {"physical_cores": 8, "logical_cores": 16},
            "runtime": {"cpu": true},
            "gpus": [],
        });
        attach_fit(&mut with_fit, &hw);
        assert_eq!(with_fit["fit"]["verdict"], json!("runs"));
        assert_eq!(with_fit["selected_file"]["quant"], json!("Q4_K_M"));
    }

    #[test]
    fn rejecting_payload_without_id() {
        let error = normalize_model(&json!({"siblings": []}), false).expect_err("must reject");
        assert_eq!(error.0, "malformed_response");
    }
}

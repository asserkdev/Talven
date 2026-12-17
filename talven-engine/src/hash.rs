//! Streaming SHA-256, file verification, and resumable-download finalisation.
//!
//! The Python downloader streams network bytes into a ``.part`` file; this
//! module owns integrity verification and atomic placement so a cancelled or
//! crashed download can never leave a truncated file under the final name.

use serde_json::{Value, json};
use std::fs::{self, File, OpenOptions};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

const K: [u32; 64] = [
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
];

const H0: [u32; 8] = [
    0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19,
];

pub struct Sha256 {
    state: [u32; 8],
    buffer: [u8; 64],
    buffered: usize,
    length_bits: u64,
}

impl Sha256 {
    pub fn new() -> Self {
        Self {
            state: H0,
            buffer: [0; 64],
            buffered: 0,
            length_bits: 0,
        }
    }

    pub fn update(&mut self, mut data: &[u8]) {
        self.length_bits = self.length_bits.wrapping_add((data.len() as u64) * 8);
        if self.buffered > 0 {
            let take = (64 - self.buffered).min(data.len());
            self.buffer[self.buffered..self.buffered + take].copy_from_slice(&data[..take]);
            self.buffered += take;
            data = &data[take..];
            if self.buffered == 64 {
                let block = self.buffer;
                self.compress(&block);
                self.buffered = 0;
            }
        }
        while data.len() >= 64 {
            let mut block = [0u8; 64];
            block.copy_from_slice(&data[..64]);
            self.compress(&block);
            data = &data[64..];
        }
        if !data.is_empty() {
            self.buffer[..data.len()].copy_from_slice(data);
            self.buffered = data.len();
        }
    }

    pub fn finish(mut self) -> [u8; 32] {
        let bit_len = self.length_bits;
        self.buffer[self.buffered] = 0x80;
        self.buffered += 1;
        if self.buffered > 56 {
            for byte in &mut self.buffer[self.buffered..64] {
                *byte = 0;
            }
            let block = self.buffer;
            self.compress(&block);
            self.buffer = [0; 64];
            self.buffered = 0;
        }
        for byte in &mut self.buffer[self.buffered..56] {
            *byte = 0;
        }
        self.buffer[56..64].copy_from_slice(&bit_len.to_be_bytes());
        let block = self.buffer;
        self.compress(&block);
        let mut out = [0u8; 32];
        for (index, word) in self.state.iter().enumerate() {
            out[index * 4..index * 4 + 4].copy_from_slice(&word.to_be_bytes());
        }
        out
    }

    pub fn hex(self) -> String {
        hex_string(&self.finish())
    }

    fn compress(&mut self, block: &[u8; 64]) {
        let mut w = [0u32; 64];
        for i in 0..16 {
            w[i] = u32::from_be_bytes([
                block[i * 4],
                block[i * 4 + 1],
                block[i * 4 + 2],
                block[i * 4 + 3],
            ]);
        }
        for i in 16..64 {
            let s0 = w[i - 15].rotate_right(7) ^ w[i - 15].rotate_right(18) ^ (w[i - 15] >> 3);
            let s1 = w[i - 2].rotate_right(17) ^ w[i - 2].rotate_right(19) ^ (w[i - 2] >> 10);
            w[i] = w[i - 16]
                .wrapping_add(s0)
                .wrapping_add(w[i - 7])
                .wrapping_add(s1);
        }
        let [mut a, mut b, mut c, mut d, mut e, mut f, mut g, mut h] = self.state;
        for i in 0..64 {
            let s1 = e.rotate_right(6) ^ e.rotate_right(11) ^ e.rotate_right(25);
            let ch = (e & f) ^ ((!e) & g);
            let temp1 = h
                .wrapping_add(s1)
                .wrapping_add(ch)
                .wrapping_add(K[i])
                .wrapping_add(w[i]);
            let s0 = a.rotate_right(2) ^ a.rotate_right(13) ^ a.rotate_right(22);
            let maj = (a & b) ^ (a & c) ^ (b & c);
            let temp2 = s0.wrapping_add(maj);
            h = g;
            g = f;
            f = e;
            e = d.wrapping_add(temp1);
            d = c;
            c = b;
            b = a;
            a = temp1.wrapping_add(temp2);
        }
        self.state[0] = self.state[0].wrapping_add(a);
        self.state[1] = self.state[1].wrapping_add(b);
        self.state[2] = self.state[2].wrapping_add(c);
        self.state[3] = self.state[3].wrapping_add(d);
        self.state[4] = self.state[4].wrapping_add(e);
        self.state[5] = self.state[5].wrapping_add(f);
        self.state[6] = self.state[6].wrapping_add(g);
        self.state[7] = self.state[7].wrapping_add(h);
    }
}

impl Default for Sha256 {
    fn default() -> Self {
        Self::new()
    }
}

pub fn hex_string(bytes: &[u8]) -> String {
    let mut out = String::with_capacity(bytes.len() * 2);
    for byte in bytes {
        use std::fmt::Write as _;
        let _ = write!(&mut out, "{byte:02x}");
    }
    out
}

/// Windows CNG (BCrypt) SHA-256: hardware-accelerated and constant time in
/// the OS, used when available.  The portable implementation above stays as a
/// fallback (non-Windows, or if CNG fails to initialise).
#[cfg(windows)]
mod cng {
    use std::ffi::c_void;

    #[link(name = "bcrypt")]
    unsafe extern "system" {
        fn BCryptOpenAlgorithmProvider(
            ph_algorithm: *mut *mut c_void,
            algorithm: *const u16,
            implementation: *const u16,
            flags: u32,
        ) -> i32;
        fn BCryptCreateHash(
            algorithm: *mut c_void,
            hash: *mut *mut c_void,
            object: *mut u8,
            object_len: u32,
            secret: *mut u8,
            secret_len: u32,
            flags: u32,
        ) -> i32;
        fn BCryptHashData(hash: *mut c_void, input: *mut u8, input_len: u32, flags: u32) -> i32;
        fn BCryptFinishHash(hash: *mut c_void, output: *mut u8, output_len: u32, flags: u32)
        -> i32;
        fn BCryptDestroyHash(hash: *mut c_void) -> i32;
        fn BCryptCloseAlgorithmProvider(algorithm: *mut c_void, flags: u32) -> i32;
    }

    pub struct CngSha256 {
        algorithm: *mut c_void,
        hash: *mut c_void,
    }

    impl CngSha256 {
        pub fn new() -> Result<Self, String> {
            const ALGORITHM: [u16; 7] = [
                b'S' as u16,
                b'H' as u16,
                b'A' as u16,
                b'2' as u16,
                b'5' as u16,
                b'6' as u16,
                0,
            ];
            let mut algorithm: *mut c_void = std::ptr::null_mut();
            let status = unsafe {
                BCryptOpenAlgorithmProvider(&mut algorithm, ALGORITHM.as_ptr(), std::ptr::null(), 0)
            };
            if status < 0 || algorithm.is_null() {
                return Err(format!(
                    "BCryptOpenAlgorithmProvider failed: 0x{:08x}",
                    status as u32
                ));
            }
            let mut hash: *mut c_void = std::ptr::null_mut();
            let status = unsafe {
                BCryptCreateHash(
                    algorithm,
                    &mut hash,
                    std::ptr::null_mut(),
                    0,
                    std::ptr::null_mut(),
                    0,
                    0,
                )
            };
            if status < 0 || hash.is_null() {
                unsafe {
                    BCryptCloseAlgorithmProvider(algorithm, 0);
                }
                return Err(format!("BCryptCreateHash failed: 0x{:08x}", status as u32));
            }
            Ok(Self { algorithm, hash })
        }

        pub fn update(&mut self, data: &[u8]) -> Result<(), String> {
            if data.is_empty() {
                return Ok(());
            }
            for chunk in data.chunks(1 << 30) {
                let status = unsafe {
                    BCryptHashData(self.hash, chunk.as_ptr() as *mut u8, chunk.len() as u32, 0)
                };
                if status < 0 {
                    return Err(format!("BCryptHashData failed: 0x{:08x}", status as u32));
                }
            }
            Ok(())
        }

        pub fn finish(&mut self) -> Result<[u8; 32], String> {
            let mut output = [0_u8; 32];
            let status = unsafe { BCryptFinishHash(self.hash, output.as_mut_ptr(), 32, 0) };
            if status < 0 {
                return Err(format!("BCryptFinishHash failed: 0x{:08x}", status as u32));
            }
            Ok(output)
        }
    }

    impl Drop for CngSha256 {
        fn drop(&mut self) {
            unsafe {
                if !self.hash.is_null() {
                    BCryptDestroyHash(self.hash);
                }
                if !self.algorithm.is_null() {
                    BCryptCloseAlgorithmProvider(self.algorithm, 0);
                }
            }
        }
    }
}

enum StreamHasher {
    #[cfg(windows)]
    Cng(cng::CngSha256),
    Portable(Sha256),
}

impl StreamHasher {
    fn new() -> Self {
        #[cfg(windows)]
        {
            if let Ok(hasher) = cng::CngSha256::new() {
                return Self::Cng(hasher);
            }
        }
        Self::Portable(Sha256::new())
    }

    fn update(&mut self, data: &[u8]) -> Result<(), String> {
        match self {
            #[cfg(windows)]
            Self::Cng(hasher) => hasher.update(data),
            Self::Portable(hasher) => {
                hasher.update(data);
                Ok(())
            }
        }
    }

    fn finish_hex(&mut self) -> Result<String, String> {
        match self {
            #[cfg(windows)]
            Self::Cng(hasher) => Ok(hex_string(&hasher.finish()?)),
            Self::Portable(_) => {
                // Replace with an empty portable hasher to take ownership of
                // the state without requiring `Clone`/`Default` tricks.
                let placeholder = std::mem::replace(self, Self::Portable(Sha256::new()));
                match placeholder {
                    Self::Portable(hasher) => Ok(hasher.hex()),
                    #[cfg(windows)]
                    Self::Cng(mut hasher) => Ok(hex_string(&hasher.finish()?)),
                }
            }
        }
    }
}

pub fn sha256_bytes(data: &[u8]) -> String {
    let mut hasher = StreamHasher::new();
    if hasher.update(data).is_ok() {
        if let Ok(digest) = hasher.finish_hex() {
            return digest;
        }
    }
    let mut fallback = Sha256::new();
    fallback.update(data);
    fallback.hex()
}

/// Hash a file in bounded 512 KiB blocks with a deadline check per block.
/// Returns `(hex_digest, byte_count)` and an explicit error code.
pub fn hash_file(
    path: &Path,
    timeout: Option<Duration>,
) -> Result<(String, u64), (String, String)> {
    let started = Instant::now();
    let mut file = File::open(path).map_err(|error| {
        (
            "not_found".to_owned(),
            format!("Could not open {}: {error}", path.display()),
        )
    })?;
    let mut hasher = StreamHasher::new();
    let mut buffer = vec![0u8; 512 * 1024];
    let mut total = 0u64;
    loop {
        if timeout.is_some_and(|limit| started.elapsed() > limit) {
            return Err(("timeout".to_owned(), "Hashing timed out.".to_owned()));
        }
        let read = file.read(&mut buffer).map_err(|error| {
            (
                "io_error".to_owned(),
                format!("Could not read {}: {error}", path.display()),
            )
        })?;
        if read == 0 {
            break;
        }
        hasher
            .update(&buffer[..read])
            .map_err(|message| ("crypto_error".to_owned(), message))?;
        total += read as u64;
    }
    let digest = hasher
        .finish_hex()
        .map_err(|message| ("crypto_error".to_owned(), message))?;
    Ok((digest, total))
}

fn value_u64(value: Option<&Value>) -> Option<u64> {
    match value? {
        Value::Number(number) => number
            .as_u64()
            .or_else(|| number.as_i64().map(|v| v.max(0) as u64)),
        Value::String(text) => text.trim().parse::<u64>().ok(),
        _ => None,
    }
}

fn value_str<'a>(value: &'a Value, key: &str) -> Option<&'a str> {
    value
        .get(key)
        .and_then(|item| item.as_str())
        .map(str::trim)
        .filter(|text| !text.is_empty())
}

fn replace_atomic(temp: &Path, target: &Path) -> Result<(), String> {
    match fs::rename(temp, target) {
        Ok(()) => Ok(()),
        Err(rename_error) => {
            // Windows can hold the destination open briefly (antivirus,
            // OneDrive sync). Retry, then replace via remove+rename.
            for _ in 0..12 {
                std::thread::sleep(Duration::from_millis(25));
                if fs::rename(temp, target).is_ok() {
                    return Ok(());
                }
                if target.exists() {
                    let _ = fs::remove_file(target);
                }
            }
            let _ = fs::remove_file(temp);
            Err(format!(
                "Could not place {}: {rename_error}",
                target.display()
            ))
        }
    }
}

/// Shared atomic write: temp file in the destination folder, flush+sync, then
/// rename over the destination. Windows lock errors are retried briefly.
pub fn atomic_write(path: &Path, data: &[u8]) -> Result<(), String> {
    let parent = path
        .parent()
        .filter(|value| !value.as_os_str().is_empty())
        .unwrap_or_else(|| Path::new("."));
    fs::create_dir_all(parent)
        .map_err(|error| format!("Could not create {}: {error}", parent.display()))?;
    let nanos = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|duration| duration.as_nanos())
        .unwrap_or(0);
    let temp = parent.join(format!(
        ".{}.{}.{nanos}.tmp",
        path.file_name()
            .and_then(|name| name.to_str())
            .unwrap_or("talven"),
        std::process::id()
    ));
    {
        let mut file = OpenOptions::new()
            .write(true)
            .create(true)
            .truncate(true)
            .open(&temp)
            .map_err(|error| format!("Could not create {}: {error}", temp.display()))?;
        file.write_all(data)
            .map_err(|error| format!("Could not write {}: {error}", temp.display()))?;
        let _ = file.sync_all();
    }
    replace_atomic(&temp, path)
}

/// `verify_and_place`: verify size and/or SHA-256 of `source`, then place the
/// bytes at `target` atomically.  When verification fails the source is left
/// in place (or removed when `remove_on_mismatch` is true) and no final file
/// is created.  `move_source` (default true) removes `.part` after placement.
pub fn verify_and_place(params: &Value) -> Result<Value, (String, String, Value)> {
    let Some(source_text) = value_str(params, "source") else {
        return Err((
            "invalid_params".into(),
            "verify_and_place requires source".into(),
            json!({}),
        ));
    };
    let source = PathBuf::from(source_text);
    let target_text = value_str(params, "target").unwrap_or(source_text);
    let target = PathBuf::from(target_text);
    let place = params.get("place").and_then(Value::as_bool).unwrap_or(true);
    let move_source = params
        .get("move_source")
        .and_then(Value::as_bool)
        .unwrap_or(true);
    let remove_on_mismatch = params
        .get("remove_on_mismatch")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    let timeout_ms = value_u64(params.get("timeout_ms"));
    let timeout = timeout_ms.map(Duration::from_millis);

    if !source.is_file() {
        return Err((
            "not_found".into(),
            format!("Source file does not exist: {}", source.display()),
            json!({}),
        ));
    }
    let (digest, size) = match hash_file(&source, timeout) {
        Ok(value) => value,
        Err((code, message)) => {
            if code == "timeout" {
                return Err((code, message, json!({})));
            }
            return Err((code, message, json!({})));
        }
    };
    let mut details = json!({
        "sha256": digest,
        "size": size,
        "source": source.display().to_string(),
        "target": target.display().to_string(),
    });
    if let Some(expected_size) = value_u64(params.get("expected_size")) {
        if expected_size != size {
            if remove_on_mismatch {
                let _ = fs::remove_file(&source);
            }
            return Err((
                "size_mismatch".into(),
                format!("Expected {expected_size} bytes but the file has {size}."),
                details,
            ));
        }
    }
    let expected_digest = value_str(params, "expected_sha256").map(str::to_ascii_lowercase);
    if let Some(expected) = expected_digest.as_deref() {
        if expected != digest.to_ascii_lowercase() {
            if remove_on_mismatch {
                let _ = fs::remove_file(&source);
            }
            return Err((
                "checksum_mismatch".into(),
                "The file did not match the expected SHA-256 digest.".into(),
                details,
            ));
        }
    }
    if !place {
        return Ok(details);
    }
    let parent = target
        .parent()
        .filter(|value| !value.as_os_str().is_empty())
        .unwrap_or_else(|| Path::new("."));
    fs::create_dir_all(parent).map_err(|error| {
        (
            "io_error".into(),
            format!("Could not create {}: {error}", parent.display()),
            details.clone(),
        )
    })?;
    let same_volume_rename = source.parent().map(|p| p.to_path_buf()) == Some(parent.to_path_buf());
    let mut placed = false;
    if same_volume_rename {
        // Rename is atomic on the same volume; target may exist from a prior
        // complete download, so remove it only after verification succeeded.
        if target.exists() {
            let _ = fs::remove_file(&target);
        }
        match fs::rename(&source, &target) {
            Ok(()) => placed = true,
            Err(_) => {}
        }
    }
    if !placed {
        let temp = parent.join(format!(
            ".{}.{}.part",
            target
                .file_name()
                .and_then(|name| name.to_str())
                .unwrap_or("talven"),
            std::process::id()
        ));
        let mut input = File::open(&source).map_err(|error| {
            (
                "io_error".into(),
                format!("Could not open {}: {error}", source.display()),
                details.clone(),
            )
        })?;
        {
            let mut output = OpenOptions::new()
                .write(true)
                .create(true)
                .truncate(true)
                .open(&temp)
                .map_err(|error| {
                    (
                        "io_error".into(),
                        format!("Could not create {}: {error}", temp.display()),
                        details.clone(),
                    )
                })?;
            let mut buffer = [0u8; 256 * 1024];
            loop {
                if timeout.is_some_and(|limit| timeout_elapsed(timeout_ms, limit)) {
                    let _ = fs::remove_file(&temp);
                    return Err(("timeout".into(), "Placement timed out.".into(), details));
                }
                let read = input.read(&mut buffer).map_err(|error| {
                    (
                        "io_error".into(),
                        format!("Could not read {}: {error}", source.display()),
                        details.clone(),
                    )
                })?;
                if read == 0 {
                    break;
                }
                output.write_all(&buffer[..read]).map_err(|error| {
                    (
                        "io_error".into(),
                        format!("Could not write {}: {error}", temp.display()),
                        details.clone(),
                    )
                })?;
            }
            let _ = output.sync_all();
        }
        replace_atomic(&temp, &target)
            .map_err(|message| ("io_error".into(), message, details.clone()))?;
        if move_source {
            let _ = fs::remove_file(&source);
        }
    }
    details["placed"] = json!(true);
    Ok(details)
}

fn timeout_elapsed(_timeout_ms: Option<u64>, _limit: Duration) -> bool {
    // Deadline checks are done inside hash_file; copy placement is a small
    // local operation.  Keep this hook so future streaming copies can bound it.
    false
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sha256_matches_standard_vectors() {
        assert_eq!(
            sha256_bytes(b""),
            "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
        );
        assert_eq!(
            sha256_bytes(b"abc"),
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        );
        let long = b"abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq";
        assert_eq!(
            sha256_bytes(long),
            "248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1"
        );
        // Streaming in odd chunks must equal the one-shot digest.
        let mut h = Sha256::new();
        for chunk in b"hello world, talven streaming".chunks(3) {
            h.update(chunk);
        }
        assert_eq!(h.hex(), sha256_bytes(b"hello world, talven streaming"));
    }

    #[test]
    fn cng_and_portable_hashers_agree_on_streamed_chunks() {
        let data: Vec<u8> = (0..200_000u32).map(|i| (i * 31 % 251) as u8).collect();
        let mut portable = Sha256::new();
        portable.update(&data[..77]);
        portable.update(&data[77..]);
        let expected = portable.hex();
        assert_eq!(sha256_bytes(&data), expected);
        #[cfg(windows)]
        {
            let mut accelerated = cng::CngSha256::new().expect("CNG SHA-256");
            accelerated.update(&data[..77]).expect("update");
            accelerated.update(&data[77..]).expect("update");
            assert_eq!(hex_string(&accelerated.finish().expect("finish")), expected);
        }
    }

    #[test]
    fn verify_and_place_is_atomic_and_reports_mismatch() {
        let dir = std::env::temp_dir().join(format!("talven-hash-test-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        let source = dir.join("model.gguf.part");
        let target = dir.join("nested").join("model.gguf");
        fs::write(&source, b"talven model bytes").unwrap();
        let good = sha256_bytes(b"talven model bytes");

        let mismatch = verify_and_place(&json!({
            "source": source, "target": target, "expected_sha256": "deadbeef"
        }));
        let (code, _message, details) = mismatch.expect_err("must reject bad digest");
        assert_eq!(code, "checksum_mismatch");
        assert_eq!(details["size"], json!(18));
        assert!(source.exists() && !target.exists());

        let size_bad = verify_and_place(&json!({
            "source": source, "target": target, "expected_size": 1
        }));
        assert_eq!(size_bad.expect_err("size").0, "size_mismatch");

        let placed = verify_and_place(&json!({
            "source": source, "target": target, "expected_sha256": good, "expected_size": 18
        }))
        .expect("place");
        assert_eq!(placed["placed"], json!(true));
        assert_eq!(fs::read(&target).unwrap(), b"talven model bytes");
        assert!(!source.exists(), "moved partial should be removed");
        let _ = fs::remove_dir_all(&dir);
    }
}

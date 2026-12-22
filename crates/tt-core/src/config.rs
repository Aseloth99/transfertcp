//! `config.json`, shared with 1.x: unknown keys stay, every save leaves a `.bak`, a damaged file is put aside.

use serde_json::{Map, Value, json};
use std::fs;
use std::io::{self, Write};
use std::path::{Path, PathBuf};

pub const DEFAULT_PORT: u16 = 38520;
pub const DEFAULT_DISCOVERY_PORT: u16 = 38521;
/// Defaults of old versions, moved to the new one.
const OLD_PORTS: [i64; 3] = [5000, 52980, 59144];
pub const DEFAULT_CHUNK: usize = 1024 * 1024;
pub const DEFAULT_CONCURRENT: usize = 2;

fn defaults() -> Map<String, Value> {
    let Value::Object(map) = json!({
        "general": {
            "device_name": "", "auto_start": false, "start_minimized": true, "notifications_enabled": true,
            "play_sounds": true, "first_run": true,
        },
        "transfer": {
            "download_folder": "", "port": DEFAULT_PORT, "chunk_size": DEFAULT_CHUNK, "speed_limit": 0,
            "max_concurrent_transfers": DEFAULT_CONCURRENT, "auto_open_file": false, "overwrite_existing": true,
            "auto_resume": true,
        },
        "ui": {"theme": "system", "language": "auto", "accent": "cyan", "design": "neumorphic"},
        "advanced": {
            "enable_logging": true, "log_level": "WARNING", "auto_update_check": true, "auto_update_install": true,
            "encryption_enabled": true, "accept_from_anyone": false, "last_update_check": null,
            "declined_update_version": null, "update_type": "auto", "dismissed_notice": "",
        },
    }) else {
        unreachable!("an object literal")
    };
    map
}

/// Writes through a temporary file next to the target, so a crash leaves the old or the new content, never half.
pub fn atomic_write(path: &Path, bytes: &[u8]) -> io::Result<()> {
    use std::sync::atomic::{AtomicU32, Ordering};
    static NEXT: AtomicU32 = AtomicU32::new(0);
    let mut name = path.file_name().unwrap_or_default().to_os_string();
    name.push(format!(".{}.{}.tmp", std::process::id(), NEXT.fetch_add(1, Ordering::Relaxed)));
    let temp = path.with_file_name(name);
    let written = fs::File::create(&temp).and_then(|mut f| {
        f.write_all(bytes)?;
        f.sync_all()
    });
    // Antivirus and indexers hold fresh files for a moment.
    let mut result = written;
    for wait in [20, 50, 100, 200, 400, 0] {
        if result.is_err() {
            break;
        }
        match fs::rename(&temp, path) {
            Ok(()) => return Ok(()),
            Err(e) if wait == 0 => result = Err(e),
            Err(_) => std::thread::sleep(std::time::Duration::from_millis(wait)),
        }
    }
    let _ = fs::remove_file(&temp);
    result
}

pub fn write_json(path: &Path, value: &Value) -> io::Result<()> {
    let mut out = Vec::new();
    let format = serde_json::ser::PrettyFormatter::with_indent(b"    ");
    let mut writer = serde_json::Serializer::with_formatter(&mut out, format);
    serde::Serialize::serialize(value, &mut writer).map_err(io::Error::other)?;
    atomic_write(path, &out)
}

/// Moves a damaged file to `<name>.corrupt-<time>`; false when that failed (then it must not be overwritten).
pub fn put_aside(path: &Path) -> bool {
    let mut name = path.file_name().unwrap_or_default().to_os_string();
    name.push(format!(".corrupt-{}", chrono::Local::now().format("%Y%m%d-%H%M%S")));
    fs::rename(path, path.with_file_name(name)).is_ok()
}

fn with_suffix(path: &Path, suffix: &str) -> PathBuf {
    let mut name = path.as_os_str().to_os_string();
    name.push(suffix);
    name.into()
}

fn parse(text: &str) -> Option<Map<String, Value>> {
    match serde_json::from_str(text.trim_start_matches('\u{feff}')) {
        Ok(Value::Object(map)) => Some(map),
        _ => None,
    }
}

pub struct Config {
    path: PathBuf,
    values: Map<String, Value>,
    /// The file is damaged and could not be put aside, or cannot be read: it is never overwritten.
    read_only: bool,
}

impl Config {
    /// Loads (or creates) the settings; `temp_dir` = a download folder in there is not kept.
    pub fn load(path: &Path) -> Self {
        let mut config = Self { path: path.into(), values: defaults(), read_only: false };
        if let Some(dir) = path.parent() {
            let _ = fs::create_dir_all(dir);
        }
        match fs::read_to_string(path) {
            Ok(text) => match parse(&text) {
                Some(map) => {
                    config.merge(map);
                    if config.migrate() {
                        let _ = config.save();
                    }
                }
                None => config.recover(),
            },
            Err(e) if e.kind() == io::ErrorKind::NotFound => {
                let _ = config.save();
            }
            Err(e) if e.kind() == io::ErrorKind::InvalidData => config.recover(),
            Err(_) => config.read_only = true,
        }
        config
    }

    fn recover(&mut self) {
        let backup = fs::read_to_string(with_suffix(&self.path, ".bak")).ok().and_then(|t| parse(&t));
        self.read_only = !put_aside(&self.path);
        if let Some(map) = backup {
            self.merge(map);
            self.migrate();
        }
        let _ = self.save();
    }

    fn merge(&mut self, loaded: Map<String, Value>) {
        for (section, value) in loaded {
            match (self.values.get_mut(&section), value) {
                (Some(Value::Object(ours)), Value::Object(theirs)) => ours.extend(theirs),
                (_, value) => {
                    self.values.insert(section, value);
                }
            }
        }
    }

    fn migrate(&mut self) -> bool {
        let mut changed = false;
        let port = self.get("transfer", "port").and_then(Value::as_i64);
        if port.is_none_or(|p| !(1..=65535).contains(&p) || OLD_PORTS.contains(&p)) {
            self.put("transfer", "port", DEFAULT_PORT.into());
            changed = true;
        }
        let folder = self.text("transfer", "download_folder").to_lowercase();
        if folder.contains("\\temp\\") || folder.contains("/temp/") {
            self.put("transfer", "download_folder", "".into());
            changed = true;
        }
        changed
    }

    fn put(&mut self, section: &str, key: &str, value: Value) {
        let slot = self.values.entry(section).or_insert_with(|| json!({}));
        if !slot.is_object() {
            *slot = json!({});
        }
        if let Value::Object(map) = slot {
            map.insert(key.into(), value);
        }
    }

    pub fn save(&self) -> io::Result<()> {
        if self.read_only {
            return Err(io::ErrorKind::PermissionDenied.into());
        }
        write_json(&self.path, &Value::Object(self.values.clone()))?;
        // The copy to fall back on; failing to write it does not fail the save.
        if let Ok(bytes) = fs::read(&self.path) {
            let _ = atomic_write(&with_suffix(&self.path, ".bak"), &bytes);
        }
        Ok(())
    }

    pub fn get(&self, section: &str, key: &str) -> Option<&Value> {
        self.values.get(section)?.get(key)
    }

    pub fn set(&mut self, section: &str, key: &str, value: impl Into<Value>) -> io::Result<()> {
        self.put(section, key, value.into());
        self.save()
    }

    /// These settings get their defaults back, in one save.
    pub fn reset<'a>(&mut self, keys: impl Iterator<Item = (&'a str, &'a str)>) -> io::Result<()> {
        for (section, key) in keys {
            self.put(section, key, Self::default_of(section, key));
        }
        self.save()
    }

    pub fn default_of(section: &str, key: &str) -> Value {
        defaults().get(section).and_then(|s| s.get(key)).cloned().unwrap_or(Value::Null)
    }

    pub fn text(&self, section: &str, key: &str) -> String {
        self.get(section, key).and_then(Value::as_str).unwrap_or("").into()
    }

    pub fn flag(&self, section: &str, key: &str) -> bool {
        self.get(section, key).and_then(Value::as_bool).unwrap_or_else(|| Self::default_of(section, key) == Value::Bool(true))
    }

    pub fn port(&self) -> u16 {
        self.get("transfer", "port").and_then(Value::as_u64).and_then(|p| u16::try_from(p).ok()).filter(|p| *p > 0).unwrap_or(DEFAULT_PORT)
    }

    /// Chunk size of unencrypted sends.
    pub fn chunk_size(&self) -> usize {
        let size = self.get("transfer", "chunk_size").and_then(Value::as_u64).unwrap_or(0) as usize;
        if (1..=crate::protocol::MAX_CHUNK).contains(&size) { size } else { DEFAULT_CHUNK }
    }

    pub fn max_concurrent(&self) -> usize {
        self.get("transfer", "max_concurrent_transfers").and_then(Value::as_i64).map_or(DEFAULT_CONCURRENT, |n| n.clamp(1, 10) as usize)
    }

    /// Bytes per second, 0 = no limit.
    pub fn speed_limit(&self) -> u64 {
        self.get("transfer", "speed_limit").and_then(Value::as_f64).filter(|v| *v > 0.0).map_or(0, |v| v as u64)
    }

    pub fn is_read_only(&self) -> bool {
        self.read_only
    }

    pub fn sections(&self) -> &Map<String, Value> {
        &self.values
    }
}

/// The folder received files go to. Empty = `default`; `~` and relative paths are under `home`.
pub fn download_folder(configured: &str, default: &Path, home: &Path) -> PathBuf {
    let value = configured.trim();
    if value.is_empty() {
        return default.into();
    }
    let value = match value.strip_prefix('~') {
        Some(rest) if rest.is_empty() || rest.starts_with(['/', '\\']) => rest.trim_start_matches(['/', '\\']),
        _ => value,
    };
    home.join(value) // an absolute path replaces the home folder
}

#[cfg(test)]
mod tests {
    use super::*;

    fn home(name: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("tt_core_{}_{name}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn unknown_keys_and_old_ports() {
        let dir = home("keys");
        let path = dir.join("config.json");
        fs::write(&path, r#"{"transfer":{"port":5000,"yeni":1},"baska":{"a":2},"advanced":{"baska":"x"}}"#).unwrap();
        let mut config = Config::load(&path);
        assert_eq!(config.port(), DEFAULT_PORT);
        config.set("general", "device_name", "Masa").unwrap();
        let saved: Value = serde_json::from_str(&fs::read_to_string(&path).unwrap()).unwrap();
        assert_eq!((&saved["transfer"]["yeni"], &saved["baska"]["a"], &saved["advanced"]["baska"]), (&json!(1), &json!(2), &json!("x")));
        assert_eq!(saved["transfer"]["port"], 38520);
        assert_eq!(fs::read(&path).unwrap(), fs::read(dir.join("config.json.bak")).unwrap());
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn a_reset_touches_only_what_it_is_told() {
        let dir = home("reset");
        let path = dir.join("config.json");
        fs::write(&path, r#"{"general":{"device_name":"Masa"},"transfer":{"port":40000,"speed_limit":5},"advanced":{"baska":"x"}}"#).unwrap();
        let mut config = Config::load(&path);
        config.reset([("transfer", "port"), ("transfer", "speed_limit"), ("ui", "accent")].into_iter()).unwrap();
        let again = Config::load(&path);
        assert_eq!((again.port(), again.speed_limit(), again.text("ui", "accent").as_str()), (DEFAULT_PORT, 0, "cyan"));
        assert_eq!((again.text("general", "device_name").as_str(), again.text("advanced", "baska").as_str()), ("Masa", "x"));
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn a_damaged_file_is_kept_and_the_backup_used() {
        let dir = home("corrupt");
        let path = dir.join("config.json");
        Config::load(&path).set("general", "device_name", "Masa").unwrap();
        fs::write(&path, "{bozuk").unwrap();
        let config = Config::load(&path);
        assert_eq!(config.text("general", "device_name"), "Masa");
        let kept = fs::read_dir(&dir).unwrap().filter(|e| e.as_ref().unwrap().file_name().to_string_lossy().contains(".corrupt-")).count();
        assert_eq!(kept, 1);
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn values_out_of_range_fall_back() {
        let dir = home("range");
        let path = dir.join("config.json");
        fs::write(&path, r#"{"transfer":{"port":70000,"chunk_size":0,"max_concurrent_transfers":0,"speed_limit":-4,"download_folder":"C:\\x\\Temp\\y"}}"#).unwrap();
        let config = Config::load(&path);
        assert_eq!((config.port(), config.chunk_size(), config.max_concurrent(), config.speed_limit()), (38520, DEFAULT_CHUNK, 1, 0));
        assert_eq!(config.text("transfer", "download_folder"), "");
        assert!(config.flag("transfer", "auto_resume"));
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn download_folders() {
        let (default, home) = (Path::new("D:\\İndirilenler"), Path::new("C:\\Users\\x"));
        assert_eq!(download_folder(" ", default, home), default);
        assert_eq!(download_folder("~/Gelen", default, home), home.join("Gelen"));
        assert_eq!(download_folder("Gelen", default, home), home.join("Gelen"));
        assert_eq!(download_folder("E:\\G", default, home), Path::new("E:\\G"));
    }
}

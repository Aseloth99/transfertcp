//! The messages of TransferTCP 1.x and the features 2.0 adds. Every field that comes from the other side is checked here.

use serde_json::{Map, Value, json};
use std::collections::BTreeSet;

pub const VERSION: &str = "1.0";
pub const HEADER_SIZE: usize = 8;
pub const MAX_MESSAGE: usize = 8 * 1024 * 1024;
pub const PROTO_VERSION: i64 = 2;

pub const TEXT_MAX_CHARS: usize = 100_000;
pub const ID_MAX: usize = 128;
pub const OFFER_MAX_ITEMS: usize = 5000;
pub const OFFER_NAME_MAX: usize = 255;
pub const OFFER_MAX_FILES: u64 = 10_000_000;
pub const MAX_FILE_SIZE: u64 = 16 * 1024 * 1024 * 1024 * 1024;
pub const OFFER_MAX_BYTES: u64 = MAX_FILE_SIZE * 64;
/// Largest chunk a receiver takes.
pub const MAX_CHUNK: usize = 16 * 1024 * 1024;
/// Chunks on the way before the first ack when both sides know `window`.
pub const WINDOW_CHUNKS: usize = 8;
/// Files in one `sync_query`.
pub const SYNC_MAX_FILES: usize = 2000;

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub enum Feature {
    CompleteAck,
    Sha256,
    ResumeMeta,
    Text,
    Offer,
    /// 2.0: several requests one after another on one connection.
    Session,
    /// 2.0: several chunks on the way before the first ack.
    Window,
    /// 2.0: "which of these files do you still need?" for folder sync.
    Sync,
}

impl Feature {
    pub const ALL: [Feature; 8] = [
        Feature::CompleteAck,
        Feature::Sha256,
        Feature::ResumeMeta,
        Feature::Text,
        Feature::Offer,
        Feature::Session,
        Feature::Window,
        Feature::Sync,
    ];

    pub const fn name(self) -> &'static str {
        match self {
            Feature::CompleteAck => "complete_ack",
            Feature::Sha256 => "sha256",
            Feature::ResumeMeta => "resume_meta",
            Feature::Text => "text",
            Feature::Offer => "offer",
            Feature::Session => "session",
            Feature::Window => "window",
            Feature::Sync => "sync",
        }
    }
}

pub type Features = BTreeSet<Feature>;

/// The features both sides list; empty for 1.0-era peers (no `proto` or no list).
pub fn negotiate(data: &Map<String, Value>) -> Features {
    let modern = data.get("proto").and_then(Value::as_i64).is_some_and(|p| p >= 2);
    let Some(list) = data.get("features").and_then(Value::as_array).filter(|_| modern) else { return Features::new() };
    Feature::ALL.into_iter().filter(|f| list.iter().any(|v| v.as_str() == Some(f.name()))).collect()
}

macro_rules! message_types {
    ($($variant:ident = $name:literal),+ $(,)?) => {
        #[derive(Debug, Clone, Copy, PartialEq, Eq)]
        pub enum MessageType { $($variant),+ }
        impl MessageType {
            pub const fn name(self) -> &'static str { match self { $(Self::$variant => $name),+ } }
            pub fn parse(name: &str) -> Option<Self> { match name { $($name => Some(Self::$variant),)+ _ => None } }
        }
    };
}

message_types! {
    Discover = "discover",
    DiscoverResponse = "discover_response",
    Goodbye = "goodbye",
    Handshake = "handshake",
    HandshakeAck = "handshake_ack",
    HandshakeReject = "handshake_reject",
    FileInfo = "file_info",
    FileInfoAck = "file_info_ack",
    FileInfoReject = "file_info_reject",
    ChunkData = "chunk_data",
    ChunkAck = "chunk_ack",
    Pause = "pause",
    Resume = "resume",
    Cancel = "cancel",
    TransferComplete = "transfer_complete",
    TransferCompleteAck = "transfer_complete_ack",
    TransferError = "transfer_error",
    TextMessage = "text_message",
    TextAck = "text_ack",
    Offer = "offer",
    OfferAck = "offer_ack",
    SyncQuery = "sync_query",
    SyncAnswer = "sync_answer",
    Ping = "ping",
    Pong = "pong",
}

/// One message as it came in: the type may be one this version does not know.
#[derive(Debug, Clone, PartialEq)]
pub struct Message {
    pub kind: Option<MessageType>,
    pub data: Map<String, Value>,
    version: Option<String>,
}

impl Message {
    pub fn new(kind: MessageType, data: Value) -> Self {
        let data = match data {
            Value::Object(map) => map,
            _ => Map::new(),
        };
        Self { kind: Some(kind), data, version: Some(VERSION.into()) }
    }

    /// Same envelope major version (a missing one is an old peer: fine).
    pub fn compatible(&self) -> bool {
        self.version.as_deref().is_none_or(|v| v.split('.').next() == VERSION.split('.').next())
    }

    /// JSON body without the length prefix (discovery datagrams have none).
    pub fn body(&self) -> Vec<u8> {
        let kind = self.kind.map_or("", MessageType::name);
        serde_json::to_vec(&json!({"version": VERSION, "type": kind, "data": self.data})).unwrap_or_default()
    }

    /// Length prefix + body, as it goes over TCP.
    pub fn frame(&self) -> Vec<u8> {
        let body = self.body();
        let mut out = Vec::with_capacity(HEADER_SIZE + body.len());
        out.extend_from_slice(&(body.len() as u64).to_be_bytes());
        out.extend_from_slice(&body);
        out
    }

    pub fn decode(body: &[u8]) -> Option<Self> {
        let Value::Object(mut envelope) = serde_json::from_slice(body).ok()? else { return None };
        let version = envelope.get("version").and_then(|v| match v {
            Value::Null => None,
            Value::String(s) => Some(s.clone()),
            other => Some(other.to_string()),
        });
        let kind = envelope.get("type").and_then(Value::as_str).and_then(MessageType::parse);
        let data = match envelope.remove("data") {
            Some(Value::Object(map)) => map,
            _ => Map::new(),
        };
        Some(Self { kind, data, version })
    }

    pub fn text(&self, key: &str) -> Option<&str> {
        self.data.get(key).and_then(Value::as_str)
    }

    pub fn flag(&self, key: &str) -> Option<bool> {
        self.data.get(key).and_then(Value::as_bool)
    }

    pub fn number(&self, key: &str) -> Option<u64> {
        self.data.get(key).and_then(Value::as_u64)
    }
}

fn feature_names() -> Vec<&'static str> {
    Feature::ALL.iter().map(|f| f.name()).collect()
}

/// Who we are, as told in handshakes and on the network.
#[derive(Debug, Clone, Default)]
pub struct Introduction {
    pub device_name: String,
    pub hostname: String,
    pub fingerprint: String,
}

pub fn handshake(me: &Introduction, encrypt: bool, cert_pem: Option<&str>) -> Message {
    let mut data = json!({
        "device_name": me.device_name, "hostname": me.hostname, "supports_encryption": encrypt,
        "fingerprint": me.fingerprint, "proto": PROTO_VERSION, "features": feature_names(),
    });
    if let Some(pem) = cert_pem {
        data["cert"] = json!(pem);
    }
    Message::new(MessageType::Handshake, data)
}

pub fn handshake_ack(fingerprint: &str, encrypt: bool) -> Message {
    Message::new(
        MessageType::HandshakeAck,
        json!({"supports_encryption": encrypt, "fingerprint": fingerprint, "proto": PROTO_VERSION, "features": feature_names()}),
    )
}

pub fn handshake_reject(reason: &str) -> Message {
    Message::new(MessageType::HandshakeReject, json!({"reason": reason}))
}

/// What a sender says about a file before its bytes.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct FileInfo {
    pub transfer_id: String,
    pub filename: String,
    pub filesize: u64,
    pub mtime_ns: Option<i64>,
    pub offer_id: Option<String>,
    pub relative_path: Option<String>,
    pub folder_name: Option<String>,
    pub folder_total: Option<i64>,
    pub folder_id: Option<String>,
    /// 2.0: this file belongs to a folder sync (`sync_query` with the same id came before).
    pub sync_id: Option<String>,
}

pub fn file_info(info: &FileInfo) -> Message {
    let mut data = json!({
        "transfer_id": info.transfer_id, "filename": info.filename, "filesize": info.filesize, "checksum": "",
        "is_folder": false,
    });
    let map = data.as_object_mut().expect("an object");
    let mut put = |key: &str, value: Option<Value>| {
        if let Some(value) = value {
            map.insert(key.into(), value);
        }
    };
    put("mtime_ns", info.mtime_ns.map(Value::from));
    put("offer_id", info.offer_id.clone().map(Value::from));
    put("relative_path", info.relative_path.clone().map(Value::from));
    put("folder_name", info.folder_name.clone().map(Value::from));
    put("folder_total", info.folder_total.map(Value::from));
    put("folder_id", info.folder_id.clone().map(Value::from));
    put("sync_id", info.sync_id.clone().map(Value::from));
    Message::new(MessageType::FileInfo, data)
}

fn char_len(text: &str) -> usize {
    text.chars().count()
}

/// The fields of a `file_info`, or the reason (for the sender's user) it is refused.
pub fn parse_file_info(data: &Map<String, Value>) -> Result<FileInfo, String> {
    let text = |key: &str| data.get(key).and_then(Value::as_str);
    let transfer_id = text("transfer_id").filter(|t| !t.is_empty() && char_len(t) <= ID_MAX).ok_or("Geçersiz transfer kimliği.")?;
    let filename = text("filename").filter(|n| !n.trim().is_empty() && char_len(n) <= 1024).ok_or("Geçersiz dosya adı.")?;
    let size = data.get("filesize").and_then(Value::as_number).filter(|n| n.is_u64() || n.is_i64()).ok_or("Geçersiz dosya boyutu.")?;
    let filesize = size
        .as_u64()
        .filter(|s| *s <= MAX_FILE_SIZE)
        .ok_or("Geçersiz dosya boyutu (negatif veya izin verilen üst sınırı aşıyor).")?;
    let optional = |key: &str, limit: usize| match data.get(key) {
        None | Some(Value::Null) => Ok(None),
        Some(Value::String(s)) if char_len(s) <= limit => Ok(Some(s.clone())),
        Some(_) => Err(format!("Geçersiz alan: {key}.")),
    };
    let folder_total = match data.get("folder_total") {
        None | Some(Value::Null) => None,
        Some(v) => Some(v.as_i64().ok_or("Geçersiz alan: folder_total.")?),
    };
    Ok(FileInfo {
        transfer_id: transfer_id.into(),
        filename: filename.into(),
        filesize,
        mtime_ns: data.get("mtime_ns").and_then(Value::as_i64),
        relative_path: optional("relative_path", 4096)?,
        folder_name: optional("folder_name", 4096)?,
        folder_id: optional("folder_id", 4096)?,
        offer_id: optional("offer_id", ID_MAX)?,
        sync_id: optional("sync_id", ID_MAX)?,
        folder_total,
    })
}

pub fn file_info_ack(transfer_id: &str, resumed_chunk: u64, resumed_bytes: u64) -> Message {
    let mut data = json!({"transfer_id": transfer_id, "success": true});
    if resumed_bytes > 0 {
        data["resumed_from_chunk"] = json!(resumed_chunk);
        data["resumed_bytes"] = json!(resumed_bytes);
    }
    Message::new(MessageType::FileInfoAck, data)
}

pub fn file_info_reject(transfer_id: &str, reason: &str) -> Message {
    Message::new(MessageType::FileInfoReject, json!({"transfer_id": transfer_id, "reason": reason}))
}

pub fn chunk_data(transfer_id: &str, index: u64, total: u64) -> Message {
    Message::new(MessageType::ChunkData, json!({"transfer_id": transfer_id, "chunk_index": index, "total_chunks": total}))
}

pub fn chunk_ack(transfer_id: &str, index: u64, pause: bool) -> Message {
    let mut data = json!({"transfer_id": transfer_id, "chunk_index": index});
    if pause {
        data["pause_requested"] = json!(true);
    }
    Message::new(MessageType::ChunkAck, data)
}

/// pause, resume or cancel for one transfer.
pub fn control(kind: MessageType, transfer_id: &str) -> Message {
    Message::new(kind, json!({"transfer_id": transfer_id}))
}

pub fn transfer_complete(transfer_id: &str, checksum: &str) -> Message {
    Message::new(MessageType::TransferComplete, json!({"transfer_id": transfer_id, "checksum": checksum}))
}

pub fn transfer_complete_ack(transfer_id: &str) -> Message {
    Message::new(MessageType::TransferCompleteAck, json!({"transfer_id": transfer_id, "success": true}))
}

pub fn transfer_error(transfer_id: &str, error: &str) -> Message {
    Message::new(MessageType::TransferError, json!({"transfer_id": transfer_id, "error": error}))
}

pub fn text_message(message_id: &str, text: &str) -> Message {
    Message::new(MessageType::TextMessage, json!({"message_id": message_id, "text": text}))
}

pub fn text_ack(message_id: &str, error: Option<&str>) -> Message {
    let mut data = json!({"message_id": message_id, "success": error.is_none()});
    if let Some(error) = error {
        data["error"] = json!(error);
    }
    Message::new(MessageType::TextAck, data)
}

/// Why this text cannot be sent or taken (user text), if so.
pub fn text_problem(text: &str) -> Option<&'static str> {
    if text.trim().is_empty() {
        return Some("Metin boş.");
    }
    (char_len(text) > TEXT_MAX_CHARS).then_some("Metin çok uzun.")
}

/// (id, text) of a `text_message`, or (id for the ack, reason).
pub fn parse_text(data: &Map<String, Value>) -> Result<(String, String), (String, String)> {
    let raw = data.get("message_id").and_then(Value::as_str);
    let id: String = raw.unwrap_or_default().chars().take(ID_MAX).collect();
    if raw.is_none_or(|r| r.is_empty() || char_len(r) > ID_MAX) {
        return Err((id, "Geçersiz metin iletisi.".into()));
    }
    let Some(text) = data.get("text").and_then(Value::as_str) else { return Err((id, "Metin boş.".into())) };
    match text_problem(text) {
        Some(problem) => Err((id, problem.into())),
        None => Ok((id, text.into())),
    }
}

/// One top-level name of an offer: a file, or a folder with everything in it.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct OfferItem {
    pub name: String,
    pub size: u64,
    pub files: u64,
    pub folder: bool,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Offer {
    pub offer_id: String,
    pub items: Vec<OfferItem>,
    pub total_files: u64,
    pub total_bytes: u64,
    /// 2.0: this is a folder sync, not a one-time send (shown in the question).
    pub sync: bool,
}

pub fn offer(offer: &Offer) -> Message {
    let items: Vec<Value> =
        offer.items.iter().map(|i| json!({"name": i.name, "size": i.size, "files": i.files, "folder": i.folder})).collect();
    let mut data = json!({
        "offer_id": offer.offer_id, "items": items, "total_files": offer.total_files, "total_bytes": offer.total_bytes,
    });
    if offer.sync {
        data["sync"] = json!(true);
    }
    Message::new(MessageType::Offer, data)
}

pub fn offer_ack(offer_id: &str, reason: Option<&str>) -> Message {
    let mut data = json!({"offer_id": offer_id, "accepted": reason.is_none()});
    if let Some(reason) = reason {
        data["reason"] = json!(reason);
    }
    Message::new(MessageType::OfferAck, data)
}

const BAD_OFFER: &str = "Geçersiz gönderim teklifi.";

/// A checked offer, or (id for the ack, reason).
pub fn parse_offer(data: &Map<String, Value>) -> Result<Offer, (String, String)> {
    let raw = data.get("offer_id").and_then(Value::as_str);
    let offer_id: String = raw.unwrap_or_default().chars().take(ID_MAX).collect();
    let bad = || (offer_id.clone(), BAD_OFFER.to_string());
    if raw.is_none_or(|r| r.is_empty() || char_len(r) > ID_MAX) {
        return Err(bad());
    }
    let list = data.get("items").and_then(Value::as_array).filter(|l| (1..=OFFER_MAX_ITEMS).contains(&l.len())).ok_or_else(bad)?;
    let (mut files, mut bytes) = (0u64, 0u64);
    let mut items = Vec::with_capacity(list.len());
    for entry in list {
        let name = entry.get("name").and_then(Value::as_str).filter(|n| {
            !n.trim().is_empty() && char_len(n) <= OFFER_NAME_MAX && !n.contains('/') && !matches!(*n, "." | "..")
        });
        let folder = match entry.get("folder") {
            None => Some(false),
            Some(v) => v.as_bool(),
        };
        let count = match entry.get("files") {
            None => Some(1),
            Some(v) => v.as_u64(),
        };
        let size = entry.get("size").and_then(Value::as_u64).filter(|s| *s <= OFFER_MAX_BYTES);
        let (Some(name), Some(folder), Some(size), Some(count)) = (name, folder, size, count) else { return Err(bad()) };
        if !(1..=OFFER_MAX_FILES).contains(&count) {
            return Err(bad());
        }
        files += count;
        bytes = bytes.saturating_add(size);
        items.push(OfferItem { name: name.into(), size, files: count, folder });
    }
    let total = |key: &str| data.get(key).and_then(Value::as_u64);
    if total("total_files") != Some(files) || files > OFFER_MAX_FILES || total("total_bytes") != Some(bytes) || bytes > OFFER_MAX_BYTES {
        return Err(bad());
    }
    let sync = data.get("sync").and_then(Value::as_bool).unwrap_or(false);
    Ok(Offer { offer_id, items, total_files: files, total_bytes: bytes, sync })
}

/// One file of the source folder in a `sync_query` (path relative to the download folder, `/` between parts).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SyncEntry {
    pub path: String,
    pub size: u64,
    pub mtime_ns: i64,
}

pub fn sync_query(offer_id: &str, sync_id: &str, files: &[SyncEntry]) -> Message {
    let files: Vec<Value> = files.iter().map(|f| json!([f.path, f.size, f.mtime_ns])).collect();
    Message::new(MessageType::SyncQuery, json!({"offer_id": offer_id, "sync_id": sync_id, "files": files}))
}

pub fn parse_sync_query(data: &Map<String, Value>) -> Option<(String, Vec<SyncEntry>)> {
    let id = data.get("sync_id")?.as_str().filter(|s| !s.is_empty() && char_len(s) <= ID_MAX)?;
    let list = data.get("files")?.as_array().filter(|l| l.len() <= SYNC_MAX_FILES)?;
    let files = list
        .iter()
        .map(|f| {
            let path = f.get(0)?.as_str().filter(|p| !p.is_empty() && char_len(p) <= 4096)?;
            Some(SyncEntry { path: path.into(), size: f.get(1)?.as_u64()?, mtime_ns: f.get(2)?.as_i64()? })
        })
        .collect::<Option<Vec<_>>>()?;
    Some((id.into(), files))
}

pub fn sync_answer(sync_id: &str, need: &[usize]) -> Message {
    Message::new(MessageType::SyncAnswer, json!({"sync_id": sync_id, "need": need}))
}

/// What a device says about itself on the network.
pub fn presence(kind: MessageType, me: &Introduction, port: u16, instance_id: &str, discovery_port: Option<u16>) -> Message {
    let mut data = json!({"device_name": me.device_name, "hostname": me.hostname, "port": port, "instance_id": instance_id});
    if kind != MessageType::Goodbye {
        data["fingerprint"] = json!(me.fingerprint);
        if let Some(port) = discovery_port {
            data["discovery_port"] = json!(port);
        }
    }
    Message::new(kind, data)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn map(value: Value) -> Map<String, Value> {
        value.as_object().unwrap().clone()
    }

    #[test]
    fn frames_decode_back() {
        let message = control(MessageType::Cancel, "a-1");
        let frame = message.frame();
        assert_eq!(u64::from_be_bytes(frame[..8].try_into().unwrap()) as usize, frame.len() - 8);
        assert_eq!(Message::decode(&frame[8..]).unwrap(), message);
        assert!(Message::decode(b"[1]").is_none());
        assert!(Message::decode(br#"{"type":"x"}"#).unwrap().kind.is_none());
    }

    #[test]
    fn envelope_major_version() {
        let of = |v: &str| Message::decode(format!(r#"{{"version":{v},"type":"ping","data":{{}}}}"#).as_bytes()).unwrap().compatible();
        assert!(of("\"1.7\"") && of("null") && of("1"));
        assert!(!of("\"2.0\""));
    }

    #[test]
    fn features_need_proto_2_and_a_list() {
        let names = json!(["sha256", "offer", "future", 5]);
        let got = negotiate(&map(json!({"proto": 2, "features": names})));
        assert_eq!(got, Features::from([Feature::Sha256, Feature::Offer]));
        for bad in [json!({"features": ["offer"]}), json!({"proto": 1, "features": ["offer"]}), json!({"proto": true, "features": ["offer"]}), json!({"proto": 2, "features": "offer"})] {
            assert!(negotiate(&map(bad)).is_empty());
        }
    }

    #[test]
    fn file_info_round_trip_and_refusals() {
        let info = FileInfo {
            transfer_id: "t".into(), filename: "a.txt".into(), filesize: 5, mtime_ns: Some(7), relative_path: Some("k/a.txt".into()),
            folder_total: Some(3), ..Default::default()
        };
        assert_eq!(parse_file_info(&file_info(&info).data).unwrap(), info);
        let with = |key: &str, value: Value| {
            let mut data = file_info(&info).data;
            data.insert(key.into(), value);
            parse_file_info(&data)
        };
        assert_eq!(with("filesize", json!(-1)).unwrap_err(), "Geçersiz dosya boyutu (negatif veya izin verilen üst sınırı aşıyor).");
        assert_eq!(with("filesize", json!(true)).unwrap_err(), "Geçersiz dosya boyutu.");
        assert_eq!(with("filesize", json!(1.5)).unwrap_err(), "Geçersiz dosya boyutu.");
        assert_eq!(with("filename", json!("  ")).unwrap_err(), "Geçersiz dosya adı.");
        assert_eq!(with("transfer_id", json!("x".repeat(129))).unwrap_err(), "Geçersiz transfer kimliği.");
        assert_eq!(with("relative_path", json!(4)).unwrap_err(), "Geçersiz alan: relative_path.");
        assert_eq!(with("folder_total", json!(true)).unwrap_err(), "Geçersiz alan: folder_total.");
        assert_eq!(with("mtime_ns", json!("x")).unwrap().mtime_ns, None);
    }

    #[test]
    fn offers_are_checked() {
        let good = Offer {
            offer_id: "o".into(),
            items: vec![
                OfferItem { name: "a.txt".into(), size: 3, files: 1, folder: false },
                OfferItem { name: "k".into(), size: 10, files: 4, folder: true },
            ],
            total_files: 5,
            total_bytes: 13,
            sync: false,
        };
        assert_eq!(parse_offer(&offer(&good).data).unwrap(), good);
        let broken = |change: &dyn Fn(&mut Offer)| {
            let mut o = good.clone();
            change(&mut o);
            parse_offer(&offer(&o).data).is_err()
        };
        assert!(broken(&|o| o.total_files = 6));
        assert!(broken(&|o| o.total_bytes = 1));
        assert!(broken(&|o| o.items[0].name = "a/b".into()));
        assert!(broken(&|o| o.items[0].name = "..".into()));
        assert!(broken(&|o| o.items[0].files = 0));
        assert!(broken(&|o| o.items.clear()));
        assert!(broken(&|o| o.offer_id.clear()));
    }

    #[test]
    fn texts_are_checked() {
        assert_eq!(parse_text(&text_message("m", "selam").data).unwrap(), ("m".into(), "selam".into()));
        assert!(parse_text(&text_message("m", " \n").data).is_err());
        assert!(parse_text(&text_message("m", &"a".repeat(100_001)).data).is_err());
        assert!(parse_text(&text_message("", "a").data).is_err());
    }

    #[test]
    fn sync_query_round_trip() {
        let files = vec![SyncEntry { path: "k/a".into(), size: 1, mtime_ns: -5 }];
        assert_eq!(parse_sync_query(&sync_query("o", "s", &files).data).unwrap(), ("s".into(), files));
        assert!(parse_sync_query(&map(json!({"sync_id": "s", "files": [["a", -1, 0]]}))).is_none());
    }
}

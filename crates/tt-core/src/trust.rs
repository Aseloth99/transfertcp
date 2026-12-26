//! The trusted device list (`trusted_devices.json`) and the only ways it may change. A claimed fingerprint alone never
//! changes a record in the claimant's favour: only a proven certificate or the user does.

use chrono::{DateTime, FixedOffset, Utc};
use serde_json::{Map, Value, json};

/// One device. Unknown fields of newer versions are kept.
#[derive(Debug, Clone, PartialEq)]
pub struct Record(Map<String, Value>);

impl Record {
    fn text(&self, key: &str) -> &str {
        self.0.get(key).and_then(Value::as_str).unwrap_or("")
    }

    pub fn fingerprint(&self) -> String {
        self.text("fingerprint").to_lowercase()
    }

    pub fn name(&self) -> &str {
        self.text("device_name")
    }

    pub fn ip(&self) -> &str {
        self.text("ip")
    }

    /// SHA-256 of the pinned certificate.
    pub fn pin(&self) -> Option<String> {
        Some(self.text("cert_sha256").to_lowercase()).filter(|p| !p.is_empty())
    }

    pub fn last_seen(&self) -> Option<DateTime<FixedOffset>> {
        DateTime::parse_from_rfc3339(self.text("last_seen")).ok()
    }

    pub fn trusted_at(&self) -> Option<DateTime<FixedOffset>> {
        DateTime::parse_from_rfc3339(self.text("trusted_at")).ok()
    }

    /// Files are taken without asking. Records from before this setting: yes.
    pub fn auto_accept(&self) -> bool {
        self.0.get("auto_accept").and_then(Value::as_bool).unwrap_or(true)
    }

    /// The user takes unencrypted files from this device without a question, at this address only: nothing proves who is
    /// there.
    pub fn plain_from(&self) -> &str {
        self.text("plain_from")
    }

    /// The user sends to this device unencrypted without a question, at this address only.
    pub fn plain_to(&self) -> &str {
        self.text("plain_to")
    }

    fn end_plain(&mut self) {
        self.0.remove("plain_from");
        self.0.remove("plain_to");
    }

    /// Whoever has the old address from now on is not this device.
    fn set_ip(&mut self, ip: &str) {
        if self.ip() != ip {
            self.end_plain();
            self.set("ip", ip);
        }
    }

    fn set(&mut self, key: &str, value: impl Into<Value>) {
        self.0.insert(key.into(), value.into());
    }

    fn seen_within(&self, now: DateTime<Utc>, seconds: i64) -> bool {
        self.last_seen().is_some_and(|seen| (0..seconds).contains(&(now - seen.to_utc()).num_seconds()))
    }
}

/// What to write about a device; `None` leaves the field alone.
#[derive(Debug, Clone, Default)]
pub struct Update<'a> {
    pub fingerprint: &'a str,
    /// Empty = keep the recorded name.
    pub name: &'a str,
    pub ip: &'a str,
    /// Pinned only when the record has no pin yet.
    pub cert: Option<&'a str>,
    pub auto_accept: Option<bool>,
    /// An unchanged record seen this recently is not written again.
    pub touch_seconds: i64,
}

/// Outcome of checking a receiver against its pin (command line).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum PinCheck {
    Verified,
    Mismatch,
    Missing,
    NotPinned,
    Pinned,
}

/// What the claimed fingerprint of a receiver means at this address.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum PeerCheck {
    Known,
    /// Another device was trusted at this address.
    Mismatch,
    Unknown,
}

/// The whole list in memory. Every change says whether the file must be written.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct TrustList {
    root: Map<String, Value>,
    devices: Vec<Record>,
}

impl TrustList {
    /// `None`: not a trust list (the caller keeps the damaged file aside).
    pub fn parse(text: &str) -> Option<Self> {
        let Value::Object(mut root) = serde_json::from_str(text.trim_start_matches('\u{feff}')).ok()? else { return None };
        let list = match root.remove("devices") {
            None => Vec::new(),
            Some(Value::Array(list)) => list,
            Some(_) => return None,
        };
        let devices = list.into_iter().filter_map(|v| if let Value::Object(m) = v { Some(Record(m)) } else { None }).collect();
        Some(Self { root, devices })
    }

    pub fn to_value(&self) -> Value {
        let mut root = self.root.clone();
        root.insert("devices".into(), self.devices.iter().map(|d| Value::Object(d.0.clone())).collect());
        Value::Object(root)
    }

    pub fn devices(&self) -> &[Record] {
        &self.devices
    }

    pub fn find(&self, fingerprint: &str) -> Option<&Record> {
        let fp = fingerprint.to_lowercase();
        self.devices.iter().find(|d| !fp.is_empty() && d.fingerprint() == fp)
    }

    pub fn find_by_ip(&self, ip: &str) -> Option<&Record> {
        self.devices.iter().find(|d| !ip.is_empty() && d.ip() == ip)
    }

    /// The user said another device has this address now: the earlier ones keep their record without an address.
    pub fn release_ip(&mut self, ip: &str, now_at: &str) -> bool {
        let now_at = now_at.to_lowercase();
        let mut changed = false;
        for record in self.devices.iter_mut().filter(|d| !ip.is_empty() && d.ip() == ip && d.fingerprint() != now_at) {
            record.set_ip("");
            changed = true;
        }
        changed
    }

    fn find_mut(&mut self, fingerprint: &str) -> Option<&mut Record> {
        let fp = fingerprint.to_lowercase();
        self.devices.iter_mut().find(|d| !fp.is_empty() && d.fingerprint() == fp)
    }

    /// Adds the device or refreshes its record; true when the file must be written.
    pub fn trust(&mut self, update: &Update, now: DateTime<Utc>) -> bool {
        if update.fingerprint.is_empty() {
            return false;
        }
        let stamp = now.to_rfc3339();
        let cert = update.cert.map(str::to_lowercase).filter(|c| !c.is_empty());
        if let Some(record) = self.find_mut(update.fingerprint) {
            let before = record.clone();
            if !update.name.is_empty() {
                record.set("device_name", update.name);
            } else if record.name().is_empty() {
                record.set("device_name", "Unknown");
            }
            if !update.ip.is_empty() {
                record.set_ip(update.ip);
            }
            if let Some(cert) = cert.filter(|_| record.pin().is_none()) {
                record.set("cert_sha256", cert);
            }
            if let Some(auto) = update.auto_accept {
                record.set("auto_accept", auto);
            }
            if update.touch_seconds > 0 && *record == before && before.seen_within(now, update.touch_seconds) {
                return false;
            }
            record.set("last_seen", stamp);
            return true;
        }
        let name = if update.name.is_empty() { "Unknown" } else { update.name };
        let mut record = json!({
            "fingerprint": update.fingerprint.to_lowercase(), "device_name": name, "ip": update.ip, "trusted_at": stamp,
            "last_seen": stamp, "auto_accept": update.auto_accept.unwrap_or(true),
        });
        if let Some(cert) = cert {
            record["cert_sha256"] = json!(cert);
        }
        let Value::Object(map) = record else { return false };
        self.devices.push(Record(map));
        true
    }

    pub fn set_auto_accept(&mut self, fingerprint: &str, enabled: bool) -> bool {
        let Some(record) = self.find_mut(fingerprint) else { return false };
        record.set("auto_accept", enabled);
        if !enabled {
            record.end_plain(); // "ask me again" means every kind of transfer
        }
        true
    }

    /// "Always accept from this device, also unencrypted", for a device on the list at its recorded address. It says
    /// nothing about sending.
    pub fn take_plain_from(&mut self, fingerprint: &str, ip: &str) -> bool {
        let Some(record) = self.find_mut(fingerprint).filter(|r| !ip.is_empty() && r.ip() == ip) else { return false };
        record.set("plain_from", ip);
        record.set("auto_accept", true);
        true
    }

    /// "Always send to this device, also unencrypted". It says nothing about what comes from there.
    pub fn send_plain_to(&mut self, fingerprint: &str, ip: &str) -> bool {
        let Some(record) = self.find_mut(fingerprint).filter(|r| !ip.is_empty() && r.ip() == ip) else { return false };
        record.set("plain_to", ip);
        true
    }

    /// The user takes both permissions back; everything else about the device stays.
    pub fn end_plain(&mut self, fingerprint: &str) -> bool {
        let Some(record) = self.find_mut(fingerprint) else { return false };
        record.end_plain();
        true
    }

    /// Sending to this device at this address unencrypted needs no question.
    pub fn plain_allowed(&self, fingerprint: &str, ip: &str) -> bool {
        !ip.is_empty() && self.find(fingerprint).is_some_and(|r| r.plain_to() == ip)
    }

    /// The user accepted a changed certificate: only the pin changes (and auto-accept when given).
    pub fn repin(&mut self, fingerprint: &str, cert: &str, auto_accept: Option<bool>, now: DateTime<Utc>) -> bool {
        let Some(record) = self.find_mut(fingerprint).filter(|_| !cert.is_empty()) else { return false };
        record.set("cert_sha256", cert.to_lowercase());
        if let Some(auto) = auto_accept {
            record.set("auto_accept", auto);
        }
        record.set("last_seen", now.to_rfc3339());
        true
    }

    pub fn remove(&mut self, fingerprint: &str) -> bool {
        let fp = fingerprint.to_lowercase();
        let before = self.devices.len();
        self.devices.retain(|d| d.fingerprint() != fp);
        self.devices.len() != before
    }

    pub fn clear(&mut self) -> usize {
        std::mem::take(&mut self.devices).len()
    }

    /// Command line: is this the trusted device? `(outcome, write the file)`.
    pub fn confirm(&mut self, fingerprint: &str, cert: &str, ip: &str, allow_pin: bool, now: DateTime<Utc>) -> (PinCheck, bool) {
        let cert = cert.to_lowercase();
        let Some(record) = self.find_mut(fingerprint) else { return (PinCheck::Missing, false) };
        let pinned = record.pin();
        if pinned.as_ref().is_some_and(|p| *p != cert) {
            return (PinCheck::Mismatch, false);
        }
        if pinned.is_none() && (!allow_pin || cert.is_empty()) {
            return (PinCheck::NotPinned, false);
        }
        let mut changed = false;
        if pinned.is_none() {
            // Trust to send, not to receive from it without asking.
            record.set("cert_sha256", cert);
            record.set("auto_accept", false);
            changed = true;
        }
        if !ip.is_empty() && record.ip() != ip {
            record.set_ip(ip);
            changed = true;
        }
        if changed {
            record.set("last_seen", now.to_rfc3339());
        }
        (if pinned.is_some() { PinCheck::Verified } else { PinCheck::Pinned }, changed)
    }

    pub fn evaluate(&self, fingerprint: &str, ip: &str) -> PeerCheck {
        if self.find(fingerprint).is_some() {
            return PeerCheck::Known;
        }
        match self.find_by_ip(ip) {
            Some(other) if other.fingerprint() != fingerprint.to_lowercase() => PeerCheck::Mismatch,
            _ => PeerCheck::Unknown,
        }
    }

    /// After a session with a receiver from the window: what its proof is worth (1.x rules). True = write the file.
    pub fn record_receiver(&mut self, fingerprint: &str, name: &str, ip: &str, cert: Option<&str>, now: DateTime<Utc>) -> bool {
        let base = Update { fingerprint, name, ip, touch_seconds: crate::admission::TOUCH_SECONDS, ..Default::default() };
        let known = self.find(fingerprint).map(|r| (r.pin().is_some(), r.ip() == ip));
        match known {
            None => self.trust(&Update { cert, auto_accept: Some(false), ..base }, now),
            // Without a certificate it only claims to be this device: a proven record is not changed by that.
            Some((true, _)) => cert.is_some() && self.trust(&base, now),
            // First proof from the recorded address: pinned, but incoming files are asked about once.
            Some((false, true)) => self.trust(&Update { cert, auto_accept: cert.map(|_| false), ..base }, now),
            // Same claim from another address without a pin: could be anyone, nothing changes.
            Some((false, false)) => false,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn now() -> DateTime<Utc> {
        DateTime::parse_from_rfc3339("2026-12-21T10:00:00+00:00").unwrap().to_utc()
    }

    fn list() -> TrustList {
        TrustList::parse(
            r#"{"x":1,"devices":[{"fingerprint":"AA","device_name":"Ev","ip":"10.0.0.2","last_seen":"2026-12-21T09:59:00+00:00","yeni":5},
            {"fingerprint":"bb","device_name":"İş","ip":"10.0.0.3","auto_accept":false,"cert_sha256":"C1"}]}"#,
        )
        .unwrap()
    }

    #[test]
    fn unknown_fields_survive() {
        let value = list().to_value();
        assert_eq!(value["x"], 1);
        assert_eq!(value["devices"][0]["yeni"], 5);
        assert!(TrustList::parse("{\"devices\":4}").is_none());
        assert!(TrustList::parse("[]").is_none());
    }

    #[test]
    fn a_pin_is_never_replaced_by_trust() {
        let mut l = list();
        assert!(l.find("AA").unwrap().auto_accept());
        assert!(l.trust(&Update { fingerprint: "bb", cert: Some("ff"), ..Default::default() }, now()));
        assert_eq!(l.find("BB").unwrap().pin().unwrap(), "c1");
        assert!(l.repin("bb", "FF", Some(false), now()));
        assert_eq!(l.find("bb").unwrap().pin().unwrap(), "ff");
    }

    #[test]
    fn unchanged_recent_records_are_not_rewritten() {
        let mut l = list();
        let same = Update { fingerprint: "aa", ip: "10.0.0.2", touch_seconds: 600, ..Default::default() };
        assert!(!l.trust(&same, now()));
        assert!(l.trust(&Update { ip: "10.0.0.9", ..same.clone() }, now()));
        assert!(!l.trust(&Update { ip: "10.0.0.9", ..same }, now()));
    }

    #[test]
    fn command_line_check() {
        let mut l = list();
        assert_eq!(l.confirm("bb", "C1", "10.0.0.3", false, now()), (PinCheck::Verified, false));
        assert_eq!(l.confirm("bb", "c2", "10.0.0.3", true, now()), (PinCheck::Mismatch, false));
        assert_eq!(l.confirm("aa", "c9", "10.0.0.2", false, now()), (PinCheck::NotPinned, false));
        assert_eq!(l.confirm("aa", "c9", "10.0.0.2", true, now()), (PinCheck::Pinned, true));
        assert!(!l.find("aa").unwrap().auto_accept());
        assert_eq!(l.confirm("zz", "c9", "", true, now()), (PinCheck::Missing, false));
    }

    #[test]
    fn a_claim_from_another_address_changes_nothing() {
        let mut l = list();
        assert!(!l.record_receiver("aa", "Sahte", "10.0.0.66", Some("ee"), now()));
        assert!(l.record_receiver("aa", "Ev PC", "10.0.0.2", Some("ee"), now()));
        let record = l.find("aa").unwrap();
        assert_eq!((record.pin().unwrap().as_str(), record.auto_accept(), record.name()), ("ee", false, "Ev PC"));
        // proven by now: an unencrypted device that only says so moves nothing and ends no permission
        assert!(l.take_plain_from("aa", "10.0.0.2") && !l.record_receiver("aa", "Sahte", "10.0.0.66", None, now()));
        let record = l.find("aa").unwrap();
        assert_eq!((record.ip(), record.name(), record.plain_from()), ("10.0.0.2", "Ev PC", "10.0.0.2"));
        assert!(l.record_receiver("cc", "Yeni", "10.0.0.4", Some("dd"), now()));
        assert!(!l.find("cc").unwrap().auto_accept());
    }

    #[test]
    fn another_device_at_a_known_address() {
        assert_eq!(list().evaluate("cc", "10.0.0.2"), PeerCheck::Mismatch);
        let mut moved = list();
        assert!(moved.release_ip("10.0.0.2", "CC") && !moved.release_ip("10.0.0.2", "cc"));
        assert_eq!((moved.evaluate("cc", "10.0.0.2"), moved.evaluate("aa", "10.0.0.2")), (PeerCheck::Unknown, PeerCheck::Known));
        assert_eq!(list().evaluate("cc", "10.0.0.8"), PeerCheck::Unknown);
        assert_eq!(list().evaluate("aa", "10.0.0.8"), PeerCheck::Known);
    }
}

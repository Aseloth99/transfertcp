//! A folder as a .zip on the fly: nothing is packed on the disk first, and the length is known before the first byte, so
//! the browser shows how far it is. The files are stored as they are ("deflate" blocks without compression: every
//! unpacker reads those, also with the checksum after the data).
use std::fs::File;
use std::io::{self, Read, Write};
use std::path::PathBuf;

use chrono::{DateTime, Datelike, Local, Timelike};

const BLOCK: usize = 65_535;
const BIG: u64 = 0xFFFF_FFFF;
/// Checksum follows the data; names are UTF-8.
const FLAGS: u16 = 1 << 3 | 1 << 11;
const DEFLATE: u16 = 8;

#[derive(Debug, Clone)]
pub struct Entry {
    pub path: PathBuf,
    /// `Folder/sub/file.txt`
    pub name: String,
    pub size: u64,
    pub mtime_ns: i64,
}

fn packed(size: u64) -> u64 {
    size + 5 * size.div_ceil(BLOCK as u64).max(1)
}

/// Entries near 4 GB carry 64-bit sizes.
fn wide(size: u64) -> bool {
    packed(size) >= BIG
}

fn central_extra(size: u64, offset: u64) -> Vec<u8> {
    let mut values = Vec::new();
    if wide(size) {
        values.extend_from_slice(&size.to_le_bytes());
        values.extend_from_slice(&packed(size).to_le_bytes());
    }
    if offset >= BIG {
        values.extend_from_slice(&offset.to_le_bytes());
    }
    if values.is_empty() {
        return values;
    }
    let mut extra = vec![1, 0, values.len() as u8, 0];
    extra.extend(values);
    extra
}

fn local_length(e: &Entry) -> u64 {
    let (extra, descriptor) = if wide(e.size) { (20, 24) } else { (0, 16) };
    30 + e.name.len() as u64 + extra + packed(e.size) + descriptor
}

/// (where the list of entries begins, how long it is)
fn directory(entries: &[Entry]) -> (u64, u64) {
    entries.iter().fold((0, 0), |(offset, list), e| {
        (offset + local_length(e), list + 46 + e.name.len() as u64 + central_extra(e.size, offset).len() as u64)
    })
}

fn needs_wide_end(count: usize, offset: u64, list: u64) -> bool {
    count >= 0xFFFF || offset >= BIG || list >= BIG
}

/// Exactly how many bytes `write` puts out.
pub fn length(entries: &[Entry]) -> u64 {
    let (offset, list) = directory(entries);
    offset + list + if needs_wide_end(entries.len(), offset, list) { 56 + 20 } else { 0 } + 22
}

fn dos_time(mtime_ns: i64) -> (u16, u16) {
    let at: DateTime<Local> = DateTime::from_timestamp_nanos(mtime_ns).into();
    let year = at.year().clamp(1980, 2107) - 1980;
    let time = (at.hour() << 11 | at.minute() << 5 | (at.second() / 2)) as u16;
    ((time), ((year as u32) << 9 | at.month() << 5 | at.day()) as u16)
}

fn put(out: &mut Vec<u8>, numbers: &[u16]) {
    numbers.iter().for_each(|n| out.extend_from_slice(&n.to_le_bytes()));
}

fn put32(out: &mut Vec<u8>, numbers: &[u64]) {
    numbers.iter().for_each(|n| out.extend_from_slice(&((*n).min(BIG) as u32).to_le_bytes()));
}

/// Writes the archive. A file that is shorter by now is an error: the length is promised already.
pub fn write(entries: &[Entry], out: &mut impl Write) -> io::Result<()> {
    let mut sums = Vec::with_capacity(entries.len());
    let mut buffer = vec![0u8; BLOCK + 5];
    for e in entries {
        let (time, date) = dos_time(e.mtime_ns);
        let big = wide(e.size);
        let mut head = b"PK\x03\x04".to_vec();
        put(&mut head, &[if big { 45 } else { 20 }, FLAGS, DEFLATE, time, date]);
        let unknown = if big { BIG } else { 0 };
        put32(&mut head, &[0, unknown, unknown]);
        put(&mut head, &[e.name.len() as u16, if big { 20 } else { 0 }]);
        head.extend_from_slice(e.name.as_bytes());
        if big {
            put(&mut head, &[1, 16]);
            head.extend_from_slice(&[0; 16]);
        }
        out.write_all(&head)?;

        let mut file = File::open(&e.path)?;
        let mut sum = crc32fast::Hasher::new();
        let mut left = e.size;
        loop {
            let n = left.min(BLOCK as u64) as usize;
            left -= n as u64;
            buffer[0] = u8::from(left == 0);
            buffer[1..3].copy_from_slice(&(n as u16).to_le_bytes());
            buffer[3..5].copy_from_slice(&(!(n as u16)).to_le_bytes());
            file.read_exact(&mut buffer[5..5 + n])?;
            sum.update(&buffer[5..5 + n]);
            out.write_all(&buffer[..5 + n])?;
            if left == 0 {
                break;
            }
        }
        let sum = sum.finalize();
        let mut tail = b"PK\x07\x08".to_vec();
        tail.extend_from_slice(&sum.to_le_bytes());
        if big {
            tail.extend_from_slice(&packed(e.size).to_le_bytes());
            tail.extend_from_slice(&e.size.to_le_bytes());
        } else {
            put32(&mut tail, &[packed(e.size), e.size]);
        }
        out.write_all(&tail)?;
        sums.push(sum);
    }

    let mut offset = 0;
    for (e, sum) in entries.iter().zip(sums) {
        let (time, date) = dos_time(e.mtime_ns);
        let extra = central_extra(e.size, offset);
        let version = if extra.is_empty() { 20 } else { 45 };
        let mut row = b"PK\x01\x02".to_vec();
        put(&mut row, &[version, version, FLAGS, DEFLATE, time, date]);
        row.extend_from_slice(&sum.to_le_bytes());
        put32(&mut row, &if wide(e.size) { [BIG, BIG] } else { [packed(e.size), e.size] });
        put(&mut row, &[e.name.len() as u16, extra.len() as u16, 0, 0, 0]);
        put32(&mut row, &[0, offset]);
        row.extend_from_slice(e.name.as_bytes());
        row.extend(extra);
        out.write_all(&row)?;
        offset += local_length(e);
    }
    let (offset, list) = directory(entries);
    let count = entries.len();
    let mut end = Vec::new();
    if needs_wide_end(count, offset, list) {
        end.extend_from_slice(b"PK\x06\x06");
        end.extend_from_slice(&44u64.to_le_bytes());
        put(&mut end, &[45, 45]);
        put32(&mut end, &[0, 0]);
        for n in [count as u64, count as u64, list, offset] {
            end.extend_from_slice(&n.to_le_bytes());
        }
        end.extend_from_slice(b"PK\x06\x07");
        put32(&mut end, &[0]);
        end.extend_from_slice(&(offset + list).to_le_bytes());
        put32(&mut end, &[1]);
    }
    end.extend_from_slice(b"PK\x05\x06");
    let few = count.min(0xFFFF) as u16;
    put(&mut end, &[0, 0, few, few]);
    put32(&mut end, &[list, offset]);
    put(&mut end, &[0]);
    out.write_all(&end)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_length_is_known_in_advance_and_the_archive_unpacks() {
        let dir = std::env::temp_dir().join(format!("tt_zip_{}", crate::new_id()));
        std::fs::create_dir_all(&dir).unwrap();
        let data: Vec<u8> = (0..200_000u32).map(|n| (n * 7 % 251) as u8).collect();
        let mut entries = Vec::new();
        for (name, size) in [("Klasör/boş.txt", 0usize), ("Klasör/alt/bir.bin", 65_535), ("Klasör/alt/iki.bin", 200_000), ("Klasör/ş ğ.txt", 3)] {
            let path = dir.join(format!("{size}.src"));
            std::fs::write(&path, &data[..size]).unwrap();
            entries.push(Entry { path, name: name.into(), size: size as u64, mtime_ns: 1_760_000_000_000_000_000 });
        }
        let mut out = Vec::new();
        write(&entries, &mut out).unwrap();
        assert_eq!(out.len() as u64, length(&entries));
        // Windows' own unpacker has the last word
        let zip = dir.join("paket.zip");
        std::fs::write(&zip, &out).unwrap();
        let to = dir.join("cikti");
        let script = format!("Add-Type -A System.IO.Compression.FileSystem; [IO.Compression.ZipFile]::ExtractToDirectory('{}','{}')", zip.display(), to.display());
        let done = std::process::Command::new("powershell.exe").args(["-NoProfile", "-Command", &script]).output().unwrap();
        assert!(done.status.success(), "{}", String::from_utf8_lossy(&done.stderr));
        for e in &entries {
            assert_eq!(std::fs::read(to.join(&e.name)).unwrap(), std::fs::read(&e.path).unwrap(), "{}", e.name);
        }
        // a file that shrank meanwhile must not end in a wrong archive
        std::fs::write(&entries[2].path, b"kisa").unwrap();
        assert!(write(&entries, &mut io::sink()).is_err());
        let _ = std::fs::remove_dir_all(dir);
    }

    #[test]
    fn very_large_files_get_64_bit_sizes() {
        let e = |size| Entry { path: PathBuf::new(), name: "a".into(), size, mtime_ns: 0 };
        let five = 5 * 1024 * 1024 * 1024;
        assert!(!wide(4_000_000_000) && wide(five));
        assert_eq!(central_extra(10, 0).len(), 0);
        assert_eq!(central_extra(five, 0).len(), 4 + 16);
        assert_eq!(central_extra(five, five).len(), 4 + 24);
        let two = [e(five), e(10)];
        let blocks = five.div_ceil(65_535) * 5;
        let expected = (30 + 1 + 20 + five + blocks + 24) + (30 + 1 + 15 + 16) + (47 + 20) + (47 + 12) + 76 + 22;
        assert_eq!(length(&two), expected);
    }
}

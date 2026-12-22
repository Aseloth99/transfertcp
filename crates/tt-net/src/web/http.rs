//! As much HTTP/1.1 as a browser on the same network needs: requests with a known length, answers with a known length.
use std::io::{self, Read, Write};
use std::net::TcpStream;
use std::time::{Duration, Instant};

use tt_win::sockets::{Ready, wait};

use crate::wire::StopCheck;

const MAX_HEAD: usize = 16 * 1024;
const STEP: Duration = Duration::from_millis(250);

/// The connection: waits are cut short when sharing ends.
pub struct Line {
    stream: TcpStream,
    buffer: Vec<u8>,
    stop: StopCheck,
    /// Silence longer than this ends it.
    pub patience: Duration,
}

#[derive(Debug)]
pub struct Request {
    pub method: String,
    /// Without the query, still encoded.
    pub path: String,
    pub query: String,
    headers: Vec<(String, String)>,
    pub length: Option<u64>,
}

fn invalid(what: &str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, what)
}

impl Request {
    pub fn header(&self, name: &str) -> &str {
        self.headers.iter().find(|(n, _)| n.eq_ignore_ascii_case(name)).map_or("", |(_, v)| v)
    }

    pub fn param(&self, name: &str) -> Option<String> {
        self.query.split('&').filter_map(|p| p.split_once('=')).find(|(n, _)| *n == name).map(|(_, v)| decode(v))
    }

    fn parse(head: &[u8]) -> io::Result<Self> {
        let mut headers = [httparse::EMPTY_HEADER; 64];
        let mut request = httparse::Request::new(&mut headers);
        request.parse(head).map_err(|_| invalid("request"))?;
        let target = request.path.unwrap_or("/");
        let (path, query) = target.split_once('?').unwrap_or((target, ""));
        let headers: Vec<(String, String)> =
            request.headers.iter().map(|h| (h.name.to_string(), String::from_utf8_lossy(h.value).trim().to_string())).collect();
        let mut lengths = headers.iter().filter(|(n, _)| n.eq_ignore_ascii_case("content-length"));
        let length = lengths.next().map(|(_, v)| v.parse::<u64>().map_err(|_| invalid("length"))).transpose()?;
        // two lengths, or one next to chunks, is how requests are smuggled
        if lengths.next().is_some() || headers.iter().any(|(n, _)| n.eq_ignore_ascii_case("transfer-encoding")) {
            return Err(invalid("length"));
        }
        Ok(Self { method: request.method.unwrap_or("").into(), path: path.into(), query: query.into(), headers, length })
    }
}

/// Percent encoding (and `+`) back to text.
pub fn decode(text: &str) -> String {
    let bytes = text.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        let pair = bytes.get(i + 1..i + 3).and_then(|h| std::str::from_utf8(h).ok()).and_then(|h| u8::from_str_radix(h, 16).ok());
        match (bytes[i], pair) {
            (b'%', Some(byte)) => {
                out.push(byte);
                i += 3;
                continue;
            }
            (b'+', _) => out.push(b' '),
            (byte, _) => out.push(byte),
        }
        i += 1;
    }
    String::from_utf8_lossy(&out).into_owned()
}

pub fn encode(text: &str) -> String {
    let plain = |b: u8| b.is_ascii_alphanumeric() || b"-._~".contains(&b);
    text.bytes().map(|b| if plain(b) { (b as char).to_string() } else { format!("%{b:02X}") }).collect()
}

impl Line {
    pub fn new(stream: TcpStream, stop: StopCheck, patience: Duration) -> Self {
        Self { stream, buffer: Vec::new(), stop, patience }
    }

    fn ready(&self, what: Ready) -> io::Result<()> {
        let until = Instant::now() + self.patience;
        loop {
            if (self.stop)() {
                return Err(io::ErrorKind::ConnectionAborted.into());
            }
            if wait(&self.stream, what, STEP)? {
                return Ok(());
            }
            if Instant::now() >= until {
                return Err(io::ErrorKind::TimedOut.into());
            }
        }
    }

    fn receive(&mut self, into: &mut [u8]) -> io::Result<usize> {
        loop {
            match self.stream.read(into) {
                Err(e) if e.kind() == io::ErrorKind::WouldBlock => self.ready(Ready::Read)?,
                Err(e) if e.kind() == io::ErrorKind::Interrupted => {}
                other => return other,
            }
        }
    }

    /// The next request; `None` when the other side is done.
    pub fn request(&mut self) -> io::Result<Option<Request>> {
        let mut searched = 0;
        loop {
            if let Some(at) = self.buffer[searched..].windows(4).position(|w| w == b"\r\n\r\n") {
                let end = searched + at + 4;
                let request = Request::parse(&self.buffer[..end])?;
                self.buffer.drain(..end);
                if request.header("expect").eq_ignore_ascii_case("100-continue") {
                    self.write_all(b"HTTP/1.1 100 Continue\r\n\r\n")?;
                }
                return Ok(Some(request));
            }
            searched = self.buffer.len().saturating_sub(3);
            if self.buffer.len() > MAX_HEAD {
                return Err(invalid("head"));
            }
            let mut piece = [0u8; 4096];
            match self.receive(&mut piece)? {
                0 if self.buffer.is_empty() => return Ok(None),
                0 => return Err(io::ErrorKind::UnexpectedEof.into()),
                n => self.buffer.extend_from_slice(&piece[..n]),
            }
        }
    }

    /// Bytes of the request's body (what came along with the head first). 0 = closed.
    pub fn body(&mut self, into: &mut [u8]) -> io::Result<usize> {
        if self.buffer.is_empty() {
            return self.receive(into);
        }
        let n = into.len().min(self.buffer.len());
        into[..n].copy_from_slice(&self.buffer[..n]);
        self.buffer.drain(..n);
        Ok(n)
    }

    /// A short body as a whole.
    pub fn small_body(&mut self, request: &Request, max: u64) -> io::Result<Vec<u8>> {
        let length = request.length.filter(|n| *n <= max).ok_or_else(|| invalid("body"))? as usize;
        let mut data = vec![0u8; length];
        let mut got = 0;
        while got < length {
            match self.body(&mut data[got..])? {
                0 => return Err(io::ErrorKind::UnexpectedEof.into()),
                n => got += n,
            }
        }
        Ok(data)
    }

    /// An answer without a body of its own length: `length` bytes follow.
    pub fn head(&mut self, status: &str, length: u64, headers: &[(&str, &str)]) -> io::Result<()> {
        let mut text = format!(
            "HTTP/1.1 {status}\r\nContent-Length: {length}\r\nCache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\nReferrer-Policy: no-referrer\r\nX-Frame-Options: DENY\r\n"
        );
        for (name, value) in headers {
            // (nothing a request brought may start a line of its own)
            let value: String = value.chars().filter(|c| !c.is_control()).collect();
            text += &format!("{name}: {value}\r\n");
        }
        text += "\r\n";
        self.write_all(text.as_bytes())
    }

    pub fn answer(&mut self, status: &str, kind: &str, body: &[u8]) -> io::Result<()> {
        self.head(status, body.len() as u64, &[("Content-Type", kind)])?;
        self.write_all(body)
    }

    pub fn json(&mut self, status: &str, value: &serde_json::Value) -> io::Result<()> {
        self.answer(status, "application/json; charset=utf-8", value.to_string().as_bytes())
    }

    /// An answer before the body was read: says so, then reads a little on, so that the answer is not lost in a reset.
    pub fn refuse(&mut self, status: &str, value: &serde_json::Value) -> io::Result<()> {
        let text = value.to_string();
        self.head(status, text.len() as u64, &[("Content-Type", "application/json; charset=utf-8"), ("Connection", "close")])?;
        self.write_all(text.as_bytes())?;
        self.patience = Duration::from_millis(500);
        let _ = self.stream.shutdown(std::net::Shutdown::Write);
        let until = Instant::now() + Duration::from_secs(2);
        let mut sink = vec![0u8; 64 * 1024];
        while Instant::now() < until && self.body(&mut sink).is_ok_and(|n| n > 0) {}
        Err(io::ErrorKind::ConnectionAborted.into())
    }
}

impl Write for Line {
    fn write(&mut self, data: &[u8]) -> io::Result<usize> {
        loop {
            match self.stream.write(data) {
                Err(e) if e.kind() == io::ErrorKind::WouldBlock => self.ready(Ready::Write)?,
                Err(e) if e.kind() == io::ErrorKind::Interrupted => {}
                other => return other,
            }
        }
    }

    fn flush(&mut self) -> io::Result<()> {
        Ok(())
    }
}

/// `Range: bytes=from-to` of something `size` long: (first, how many). `Err` = nothing of it exists.
pub fn range(header: &str, size: u64) -> Result<Option<(u64, u64)>, ()> {
    let Some((from, to)) = header.strip_prefix("bytes=").filter(|r| !r.contains(',')).and_then(|r| r.split_once('-')) else { return Ok(None) };
    let (from, to) = (from.trim().parse::<u64>().ok(), to.trim().parse::<u64>().ok());
    let (first, last) = match (from, to) {
        (Some(first), to) => (first, to.unwrap_or(u64::MAX).min(size.saturating_sub(1))),
        (None, Some(end)) => (size.saturating_sub(end), size.saturating_sub(1)),
        (None, None) => return Ok(None),
    };
    if first >= size || last < first { Err(()) } else { Ok(Some((first, last - first + 1))) }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn requests_are_read_strictly() {
        let ok = Request::parse(b"POST /k/upload?name=tatil%20%C5%9F.jpg&b=1+2 HTTP/1.1\r\nHost: 1.2.3.4:5\r\nContent-Length: 12\r\n\r\n").unwrap();
        assert_eq!((ok.method.as_str(), ok.path.as_str(), ok.length), ("POST", "/k/upload", Some(12)));
        assert_eq!((ok.param("name").as_deref(), ok.param("b").as_deref(), ok.param("x")), (Some("tatil ş.jpg"), Some("1 2"), None));
        assert_eq!(ok.header("HOST"), "1.2.3.4:5");
        for bad in [
            "GET / HTTP/1.1\r\nContent-Length: 1\r\nContent-Length: 2\r\n\r\n",
            "GET / HTTP/1.1\r\nTransfer-Encoding: chunked\r\n\r\n",
            "GET / HTTP/1.1\r\nContent-Length: -1\r\n\r\n",
            "no request at all\r\n\r\n",
        ] {
            assert!(Request::parse(bad.as_bytes()).is_err(), "{bad}");
        }
        assert_eq!(decode("%zz%4"), "%zz%4");
        assert_eq!(decode(&encode("a b/ç&?.txt")), "a b/ç&?.txt");
    }

    #[test]
    fn ranges() {
        assert_eq!(range("", 100), Ok(None));
        assert_eq!(range("bytes=0-", 100), Ok(Some((0, 100))));
        assert_eq!(range("bytes=10-19", 100), Ok(Some((10, 10))));
        assert_eq!(range("bytes=90-500", 100), Ok(Some((90, 10))));
        assert_eq!(range("bytes=-5", 100), Ok(Some((95, 5))));
        assert_eq!(range("bytes=100-", 100), Err(()));
        assert_eq!(range("bytes=0-1,5-6", 100), Ok(None));
        assert_eq!(range("bytes=0-0", 0), Err(()));
    }
}

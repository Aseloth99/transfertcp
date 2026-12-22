//! Socket options std does not offer: exclusive binding, keep-alive times, waiting with a limit.

use std::io;
use std::net::{Ipv4Addr, SocketAddrV4, TcpListener, TcpStream, UdpSocket};
use std::os::windows::io::{AsRawSocket, FromRawSocket, RawSocket};
use std::sync::Once;
use std::time::Duration;
use windows::Win32::Networking::WinSock::{
    AF_INET, INVALID_SOCKET, IPPROTO_TCP, IPPROTO_UDP, POLLRDNORM, POLLWRNORM, SIO_KEEPALIVE_VALS, SIO_UDP_CONNRESET,
    SO_BROADCAST, SO_EXCLUSIVEADDRUSE, SOCK_DGRAM, SOCK_STREAM, SOCKADDR, SOCKADDR_IN, SOCKET, SOL_SOCKET, WSA_FLAG_NO_HANDLE_INHERIT,
    WSA_FLAG_OVERLAPPED, WSAIoctl, WSAPOLLFD, WSAPoll, WSASocketW, bind, listen, setsockopt, tcp_keepalive,
};

fn last_error() -> io::Error {
    io::Error::last_os_error()
}

fn check(result: i32) -> io::Result<()> {
    if result == 0 { Ok(()) } else { Err(last_error()) }
}

/// std starts Winsock with its first socket; our own calls need it before that.
fn start_winsock() {
    static ONCE: Once = Once::new();
    ONCE.call_once(|| {
        let _ = UdpSocket::bind((Ipv4Addr::LOCALHOST, 0));
    });
}

/// A new socket bound to the port and to nobody else.
fn bound(udp: bool, ip: Ipv4Addr, port: u16) -> io::Result<RawSocket> {
    start_winsock();
    let (kind, protocol) = if udp { (SOCK_DGRAM, IPPROTO_UDP) } else { (SOCK_STREAM, IPPROTO_TCP) };
    // SAFETY: plain Winsock calls on a socket this function owns; it is closed on every error path by `Guard`.
    unsafe {
        let socket = WSASocketW(AF_INET.0.into(), kind.0, protocol.0, None, 0, WSA_FLAG_OVERLAPPED | WSA_FLAG_NO_HANDLE_INHERIT)?;
        if socket == INVALID_SOCKET {
            return Err(last_error());
        }
        let guard = UdpSocket::from_raw_socket(socket.0 as RawSocket); // closes the socket when dropped
        let yes = 1u32.to_ne_bytes();
        check(setsockopt(socket, SOL_SOCKET, SO_EXCLUSIVEADDRUSE, Some(&yes)))?;
        if udp {
            check(setsockopt(socket, SOL_SOCKET, SO_BROADCAST, Some(&yes)))?;
        }
        let mut address = SOCKADDR_IN { sin_family: AF_INET, sin_port: port.to_be(), ..Default::default() };
        address.sin_addr.S_un.S_addr = u32::from_ne_bytes(ip.octets());
        check(bind(socket, (&raw const address).cast::<SOCKADDR>(), size_of::<SOCKADDR_IN>() as i32))?;
        if !udp {
            check(listen(socket, 128))?;
        }
        std::mem::forget(guard);
        Ok(socket.0 as RawSocket)
    }
}

pub fn listen_exclusive(ip: Ipv4Addr, port: u16) -> io::Result<TcpListener> {
    // SAFETY: a fresh listening socket whose ownership moves here.
    bound(false, ip, port).map(|s| unsafe { TcpListener::from_raw_socket(s) })
}

/// Broadcast-capable UDP socket; a closed peer's "port unreachable" does not break `recv_from`.
pub fn udp_exclusive(ip: Ipv4Addr, port: u16) -> io::Result<UdpSocket> {
    // SAFETY: a fresh datagram socket whose ownership moves here.
    let socket = unsafe { UdpSocket::from_raw_socket(bound(true, ip, port)?) };
    let (off, mut returned) = (0u32, 0u32);
    // SAFETY: the input is a 4-byte BOOL, no output is asked for.
    unsafe {
        WSAIoctl(raw(&socket), SIO_UDP_CONNRESET, Some((&raw const off).cast()), 4, None, 0, &mut returned, None, None);
    }
    Ok(socket)
}

fn raw(socket: &impl AsRawSocket) -> SOCKET {
    SOCKET(socket.as_raw_socket() as usize)
}

/// No delay, keep-alive after 30 s of silence, never blocking (waits go through `wait`).
pub fn tune(stream: &TcpStream) -> io::Result<()> {
    let _ = stream.set_nodelay(true);
    let values = tcp_keepalive { onoff: 1, keepalivetime: 30_000, keepaliveinterval: 5_000 };
    let mut returned = 0u32;
    // SAFETY: the input is the documented structure with its size; failing leaves the defaults.
    unsafe {
        let size = size_of::<tcp_keepalive>() as u32;
        WSAIoctl(raw(stream), SIO_KEEPALIVE_VALS, Some((&raw const values).cast()), size, None, 0, &mut returned, None, None);
    }
    stream.set_nonblocking(true)
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Ready {
    Read,
    Write,
}

/// Waits until the socket can be read or written (or is closed / broken: the next call then says why).
pub fn wait(stream: &TcpStream, what: Ready, limit: Duration) -> io::Result<bool> {
    let events = if what == Ready::Read { POLLRDNORM } else { POLLWRNORM };
    let mut poll = [WSAPOLLFD { fd: raw(stream), events, revents: Default::default() }];
    let ms = i32::try_from(limit.as_millis()).unwrap_or(i32::MAX);
    // SAFETY: one valid entry; the stream outlives the call.
    match unsafe { WSAPoll(poll.as_mut_ptr(), 1, ms) } {
        0 => Ok(false),
        n if n > 0 => Ok(true),
        _ => Err(last_error()),
    }
}

/// Connects with a limit from any local address.
pub fn connect(address: SocketAddrV4, limit: Duration) -> io::Result<TcpStream> {
    let stream = TcpStream::connect_timeout(&address.into(), limit)?;
    tune(&stream)?;
    Ok(stream)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_port_belongs_to_one_listener() {
        let first = listen_exclusive(Ipv4Addr::LOCALHOST, 0).unwrap();
        let port = first.local_addr().unwrap().port();
        assert!(listen_exclusive(Ipv4Addr::LOCALHOST, port).is_err());
        drop(first);
        listen_exclusive(Ipv4Addr::LOCALHOST, port).unwrap();
        udp_exclusive(Ipv4Addr::LOCALHOST, 0).unwrap();
    }

    #[test]
    fn waiting_has_a_limit() {
        let listener = listen_exclusive(Ipv4Addr::LOCALHOST, 0).unwrap();
        let port = listener.local_addr().unwrap().port();
        let client = connect(SocketAddrV4::new(Ipv4Addr::LOCALHOST, port), Duration::from_secs(2)).unwrap();
        let (server, _) = listener.accept().unwrap();
        assert!(!wait(&client, Ready::Read, Duration::from_millis(20)).unwrap());
        assert!(wait(&client, Ready::Write, Duration::from_millis(20)).unwrap());
        drop(server);
        assert!(wait(&client, Ready::Read, Duration::from_secs(2)).unwrap());
    }
}

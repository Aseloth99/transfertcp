//! IPv4 interfaces: our own addresses and where a broadcast has to go (the real mask of every network card).

use std::net::Ipv4Addr;
use windows::Win32::Foundation::{ERROR_BUFFER_OVERFLOW, NO_ERROR};
use windows::Win32::NetworkManagement::IpHelper::{
    GAA_FLAG_SKIP_ANYCAST, GAA_FLAG_SKIP_DNS_SERVER, GAA_FLAG_SKIP_MULTICAST, GetAdaptersAddresses, IF_TYPE_PPP,
    IF_TYPE_SOFTWARE_LOOPBACK, IP_ADAPTER_ADDRESSES_LH,
};
use windows::Win32::NetworkManagement::Ndis::IfOperStatusUp;
use windows::Win32::Networking::WinSock::{AF_INET, SOCKADDR_IN};

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Interface {
    pub ip: Ipv4Addr,
    pub prefix: u8,
    pub loopback: bool,
    pub point_to_point: bool,
}

impl Interface {
    /// The network's own broadcast address, when it has one worth sending to.
    pub fn broadcast(&self) -> Option<Ipv4Addr> {
        if self.loopback || self.point_to_point || self.ip.is_link_local() || self.prefix == 0 || self.prefix >= 31 {
            return None;
        }
        Some(Ipv4Addr::from_bits(self.ip.to_bits() | (u32::MAX >> self.prefix))).filter(|b| *b != self.ip && *b != Ipv4Addr::BROADCAST)
    }
}

pub fn interfaces() -> Vec<Interface> {
    let flags = GAA_FLAG_SKIP_ANYCAST | GAA_FLAG_SKIP_MULTICAST | GAA_FLAG_SKIP_DNS_SERVER;
    let mut size = 16 * 1024u32;
    let mut buffer: Vec<u64> = Vec::new();
    for _ in 0..4 {
        buffer.resize(size as usize / 8 + 1, 0);
        // SAFETY: the buffer is 8-byte aligned and at least `size` bytes long.
        let status = unsafe { GetAdaptersAddresses(AF_INET.0.into(), flags, None, Some(buffer.as_mut_ptr().cast()), &mut size) };
        if status == NO_ERROR.0 {
            break;
        }
        if status != ERROR_BUFFER_OVERFLOW.0 {
            return Vec::new();
        }
    }
    let mut found = Vec::new();
    let mut adapter = buffer.as_ptr().cast::<IP_ADAPTER_ADDRESSES_LH>();
    // SAFETY: Windows filled the buffer with a linked list that points into itself; it lives until the end of the loop.
    unsafe {
        while let Some(a) = adapter.as_ref() {
            adapter = a.Next;
            if a.OperStatus != IfOperStatusUp {
                continue;
            }
            let mut unicast = a.FirstUnicastAddress;
            while let Some(u) = unicast.as_ref() {
                unicast = u.Next;
                let Some(address) = u.Address.lpSockaddr.cast::<SOCKADDR_IN>().as_ref().filter(|s| s.sin_family == AF_INET) else { continue };
                found.push(Interface {
                    ip: Ipv4Addr::from(address.sin_addr.S_un.S_addr.to_ne_bytes()),
                    prefix: u.OnLinkPrefixLength,
                    loopback: a.IfType == IF_TYPE_SOFTWARE_LOOPBACK,
                    point_to_point: a.IfType == IF_TYPE_PPP,
                });
            }
        }
    }
    found
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn broadcast_addresses() {
        let of = |ip: &str, prefix| Interface { ip: ip.parse().unwrap(), prefix, loopback: false, point_to_point: false }.broadcast();
        assert_eq!(of("192.168.1.20", 24), Some("192.168.1.255".parse().unwrap()));
        assert_eq!(of("172.16.5.4", 22), Some("172.16.7.255".parse().unwrap()));
        assert_eq!(of("10.0.0.2", 32), None);
        assert_eq!(of("169.254.3.4", 16), None);
    }

    #[test]
    fn this_computer_has_a_loopback() {
        assert!(interfaces().iter().any(|i| i.loopback && i.ip == Ipv4Addr::LOCALHOST));
    }
}

from __future__ import annotations

from dataclasses import dataclass
import ipaddress
import logging
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
from urllib.parse import urlsplit

from .config import ProxySettings

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class AdapterInfo:
    name: str
    description: str = ""
    if_index: int = 0
    if_type: int = 0
    ipv4: tuple[str, ...] = ()
    up: bool = True
    is_tun: bool = False


@dataclass(frozen=True)
class RouteInfo:
    destination: str
    if_name: str = ""
    if_index: int = 0
    metric: int = 0


@dataclass(frozen=True)
class SystemProxyInfo:
    enabled: bool = False
    address: str = ""
    source: str = ""

    def public(self) -> dict:
        return {"enabled": self.enabled, "address": self.address, "source": self.source}


@dataclass(frozen=True)
class NetworkEnvironment:
    tun_status: str
    code: str
    adapters: tuple[AdapterInfo, ...]
    default_if_index: int
    default_if_name: str
    split_default_if_names: tuple[str, ...]
    system_proxy: SystemProxyInfo
    proxy_type: str
    error: str = ""

    def public(self) -> dict:
        return {
            "tunStatus": self.tun_status, "code": self.code, "proxyType": self.proxy_type,
            "adapters": [
                {"name": adapter.name, "description": adapter.description,
                 "ifIndex": adapter.if_index, "ifType": adapter.if_type, "ipv4": list(adapter.ipv4),
                 "defaultRoute": _uses_default(adapter, self.default_if_index, self.default_if_name,
                                               self.split_default_if_names)}
                for adapter in self.adapters
            ],
            "defaultIfIndex": self.default_if_index, "defaultIfName": self.default_if_name,
            "splitDefaultIfNames": list(self.split_default_if_names),
            "systemProxy": self.system_proxy.public(), "error": self.error,
        }


_EXCLUDED = re.compile(
    r"hyper-v|vethernet|wsl|vmware|vmnet|virtualbox|vbox|docker|br-|veth|loopback|"
    r"bluetooth|teredo|ip-https|wan miniport|wi-fi direct|npcap", re.I)
_TUN = re.compile(
    r"wintun|sing[- ]?tun|sing[- ]?box|clash|mihomo|\bmeta\b|v2ray|xray|nekoray|"
    r"nekobox|hiddify|flclash|tun2socks|wireguard|tailscale|zerotier|openvpn|tap-windows|"
    r"\b(?:utun|tun|wg)\d*\b", re.I)


def classify_tun_adapters(adapters: list[AdapterInfo] | tuple[AdapterInfo, ...],
                          routed_if_names: tuple[str, ...] = ()) -> tuple[AdapterInfo, ...]:
    result = []
    for adapter in adapters:
        text = f"{adapter.name} {adapter.description}"
        if not adapter.up or adapter.if_type == 24 or _EXCLUDED.search(text):
            continue
        addresses = [ipaddress.IPv4Address(address) for address in adapter.ipv4]
        if (not any(not address.is_unspecified and not address.is_loopback for address in addresses)
                and adapter.name not in routed_if_names):
            continue
        fake_ip = any(address in ipaddress.IPv4Network("198.18.0.0/15") for address in addresses)
        if adapter.is_tun or _TUN.search(text) or fake_ip or adapter.if_type in (53, 131):
            result.append(adapter)
    return tuple(result)


def _uses_default(adapter: AdapterInfo, index: int, name: str, split_names: tuple[str, ...]) -> bool:
    return bool((index and adapter.if_index == index) or (name and adapter.name == name)
                or adapter.name in split_names)


def evaluate_network_environment(
    adapters: list[AdapterInfo] | tuple[AdapterInfo, ...], default_if_index: int = 0,
    default_if_name: str = "", split_default_if_names: tuple[str, ...] = (),
    system_proxy: SystemProxyInfo = SystemProxyInfo(), proxy_settings: ProxySettings = ProxySettings(),
) -> NetworkEnvironment:
    routed = tuple(adapter.name for adapter in adapters
                   if _uses_default(adapter, default_if_index, default_if_name, split_default_if_names))
    tun = classify_tun_adapters(adapters, routed)
    active = any(_uses_default(adapter, default_if_index, default_if_name, split_default_if_names)
                 for adapter in tun)
    status = "active_default" if active else "active_partial" if tun else "inactive"
    manual = proxy_settings.type != "none"
    if active:
        code = "tun_with_proxy" if manual else "tun_direct_ok"
    elif tun:
        code = "partial_tun_with_proxy" if manual else "partial_tun_direct"
    else:
        code = "no_tun_with_proxy" if manual else "no_tun_direct_sysproxy" if system_proxy.enabled else "no_tun_direct"
    return NetworkEnvironment(status, code, tun, default_if_index, default_if_name,
                              split_default_if_names, system_proxy, proxy_settings.type)


def _proxy_address(value: str) -> str:
    parts = []
    mapping = re.match(r"^(?:https?|socks5?|ftp)=", value, re.I)
    for entry in value.split(";") if mapping else (value,):
        protocol, address = "", entry
        if mapping:
            if not re.match(r"^(?:https?|socks5?|ftp)=", entry.strip(), re.I):
                raise ValueError("Invalid system proxy mapping.")
            protocol, address = entry.strip().split("=", 1)
        parsed = urlsplit(address if "://" in address else "//" + address)
        if not parsed.hostname:
            raise ValueError("Invalid system proxy address.")
        host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
        port = f":{parsed.port}" if parsed.port else ""
        parts.append(f"{protocol}={host}{port}" if protocol else f"{host}{port}")
    return "; ".join(parts)


def _environment_proxy() -> SystemProxyInfo:
    for key in ("https_proxy", "HTTPS_PROXY", "http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY"):
        if os.environ.get(key):
            return SystemProxyInfo(True, _proxy_address(os.environ[key]), key)
    return SystemProxyInfo()


def _windows_proxy() -> SystemProxyInfo:
    import winreg

    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                             r"Software\Microsoft\Windows\CurrentVersion\Internet Settings")
    except FileNotFoundError:
        return SystemProxyInfo()
    with key:
        try:
            enabled = winreg.QueryValueEx(key, "ProxyEnable")[0]
        except FileNotFoundError:
            enabled = 0
        if not enabled:
            return SystemProxyInfo()
        address = winreg.QueryValueEx(key, "ProxyServer")[0]
    return SystemProxyInfo(True, _proxy_address(address), "Windows")


def _collect_windows() -> tuple[list[AdapterInfo], list[RouteInfo], SystemProxyInfo]:
    import ctypes as ct

    class SocketAddress(ct.Structure):
        _fields_ = [("address", ct.c_void_p), ("length", ct.c_int)]

    class Unicast(ct.Structure):
        pass

    Unicast._fields_ = [("alignment", ct.c_uint64), ("next", ct.POINTER(Unicast)),
                       ("socket", SocketAddress)]

    class Adapter(ct.Structure):
        pass

    Adapter._fields_ = [
        ("length", ct.c_uint32), ("index", ct.c_uint32), ("next", ct.POINTER(Adapter)),
        ("adapter_name", ct.c_char_p), ("unicast", ct.POINTER(Unicast)),
        ("anycast", ct.c_void_p), ("multicast", ct.c_void_p), ("dns_server", ct.c_void_p),
        ("dns_suffix", ct.c_wchar_p), ("description", ct.c_wchar_p), ("name", ct.c_wchar_p),
        ("physical_address", ct.c_ubyte * 8), ("physical_length", ct.c_uint32),
        ("flags", ct.c_uint32), ("mtu", ct.c_uint32), ("if_type", ct.c_uint32),
        ("oper_status", ct.c_uint32),
    ]

    class ForwardRow(ct.Structure):
        _fields_ = [(name, ct.c_uint32) for name in (
            "destination", "mask", "policy", "next_hop", "index", "type", "protocol",
            "age", "next_hop_as", "metric", "metric2", "metric3", "metric4", "metric5")]

    api = ct.WinDLL("iphlpapi.dll")
    api.GetAdaptersAddresses.argtypes = [ct.c_uint32, ct.c_uint32, ct.c_void_p,
                                        ct.POINTER(Adapter), ct.POINTER(ct.c_uint32)]
    api.GetAdaptersAddresses.restype = ct.c_uint32
    api.GetBestRoute.argtypes = [ct.c_uint32, ct.c_uint32, ct.POINTER(ForwardRow)]
    api.GetBestRoute.restype = ct.c_uint32
    size = ct.c_uint32(15000)
    for _ in range(3):
        buffer = ct.create_string_buffer(size.value)
        head = ct.cast(buffer, ct.POINTER(Adapter))
        status = api.GetAdaptersAddresses(socket.AF_INET, 0xE, None, head, ct.byref(size))
        if status != 111:  # ERROR_BUFFER_OVERFLOW: adapters can change between calls.
            break
    if status not in (0, 232):
        raise OSError(status, "GetAdaptersAddresses failed.")
    adapters = []
    node = head if status == 0 else None
    while node:
        item = node.contents
        addresses = []
        unicast = item.unicast
        while unicast:
            address = unicast.contents.socket
            if address.address and address.length >= 8:
                raw = ct.string_at(address.address, address.length)
                if int.from_bytes(raw[:2], sys.byteorder) == socket.AF_INET:
                    addresses.append(socket.inet_ntoa(raw[4:8]))
            unicast = unicast.contents.next
        adapters.append(AdapterInfo(item.name or "", item.description or "", item.index,
                                    item.if_type, tuple(addresses), item.oper_status == 1))
        node = item.next
    routes = []
    for target in ("1.1.1.1", "129.0.0.1"):
        row = ForwardRow()
        status = api.GetBestRoute(int.from_bytes(socket.inet_aton(target), sys.byteorder), 0, ct.byref(row))
        if status in (1168, 1231):  # No matching route / network unreachable.
            continue
        if status:
            raise OSError(status, "GetBestRoute failed.")
        destination = socket.inet_ntoa(row.destination.to_bytes(4, sys.byteorder))
        mask = socket.inet_ntoa(row.mask.to_bytes(4, sys.byteorder))
        network = str(ipaddress.IPv4Network(f"{destination}/{mask}", strict=False))
        name = next((a.name for a in adapters if a.if_index == row.index), "")
        routes.append(RouteInfo(network, name, row.index, row.metric))
    return adapters, routes, _windows_proxy()


def parse_linux_routes(text: str) -> list[RouteInfo]:
    routes = []
    for line in text.splitlines()[1:]:
        if not line.strip():
            continue
        fields = line.split()
        if len(fields) < 8:
            raise ValueError("Invalid Linux route row.")
        flags = int(fields[3], 16)
        if not flags & 1 or flags & 0x200:
            continue
        destination = socket.inet_ntoa(bytes.fromhex(fields[1])[::-1])
        mask = socket.inet_ntoa(bytes.fromhex(fields[7])[::-1])
        network = str(ipaddress.IPv4Network(f"{destination}/{mask}", strict=False))
        routes.append(RouteInfo(network, fields[0], metric=int(fields[6])))
    return routes


def _collect_linux() -> tuple[list[AdapterInfo], list[RouteInfo], SystemProxyInfo]:
    import errno
    import fcntl
    import struct

    routes = parse_linux_routes(Path("/proc/net/route").read_text())
    adapters = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        for path in Path("/sys/class/net").iterdir():
            state = (path / "operstate").read_text().strip()
            flags = int((path / "flags").read_text().strip(), 16)
            addresses = ()
            try:
                result = fcntl.ioctl(sock.fileno(), 0x8915, struct.pack("256s", os.fsencode(path.name)[:15]))
                addresses = (socket.inet_ntoa(result[20:24]),)
            except OSError as error:
                if error.errno != errno.EADDRNOTAVAIL:
                    raise
            tun_flags = path / "tun_flags"
            is_tun = tun_flags.exists() and bool(int(tun_flags.read_text().strip(), 16) & 3)
            adapters.append(AdapterInfo(path.name, if_index=int((path / "ifindex").read_text()),
                                        ipv4=addresses, up=bool(flags & 1) and state != "down", is_tun=is_tun))
    return adapters, routes, _environment_proxy()


def parse_macos_ifconfig(text: str) -> list[AdapterInfo]:
    adapters = []
    for block in re.split(r"(?=^\S+:\s+flags=)", text, flags=re.M):
        if not block.strip():
            continue
        match = re.match(r"(\S+):\s+flags=\d+<([^>]+)>", block)
        if not match:
            raise ValueError("Invalid macOS interface output.")
        addresses = tuple(re.findall(r"^\s+inet\s+(\d+\.\d+\.\d+\.\d+)", block, re.M))
        adapters.append(AdapterInfo(match[1], ipv4=addresses, up="UP" in match[2].split(",")))
    return adapters


def parse_macos_routes(text: str) -> list[RouteInfo]:
    routes = []
    columns = None
    for line in text.splitlines():
        fields = line.split()
        if "Destination" in fields and "Netif" in fields:
            columns = fields
            continue
        if not fields or columns is None:
            continue
        if len(fields) <= columns.index("Netif"):
            raise ValueError("Invalid macOS route row.")
        flags = fields[columns.index("Flags")]
        if "U" not in flags or any(flag in flags for flag in ("R", "B", "I")):
            continue
        destination = fields[0]
        if destination == "default":
            network = "0.0.0.0/0"
        else:
            address, separator, prefix = destination.partition("/")
            octets = address.split(".")
            address = ".".join(octets + ["0"] * (4 - len(octets)))
            network = str(ipaddress.IPv4Network(f"{address}/{prefix if separator else len(octets) * 8}", strict=False))
        routes.append(RouteInfo(network, fields[columns.index("Netif")]))
    if columns is None:
        raise ValueError("macOS route table is unavailable.")
    return routes


def _collect_macos() -> tuple[list[AdapterInfo], list[RouteInfo], SystemProxyInfo]:
    routes = subprocess.run(["/usr/sbin/netstat", "-rn", "-f", "inet"], capture_output=True,
                            text=True, check=True, timeout=3).stdout
    interfaces = subprocess.run(["/sbin/ifconfig"], capture_output=True, text=True, check=True, timeout=3).stdout
    return parse_macos_ifconfig(interfaces), parse_macos_routes(routes), _environment_proxy()


def _default_interfaces(routes: list[RouteInfo]) -> tuple[int, str, tuple[str, ...]]:
    best = []
    for target in ("1.1.1.1", "129.0.0.1"):
        matching = [route for route in routes if ipaddress.IPv4Address(target) in ipaddress.IPv4Network(route.destination)]
        best.append(min(matching, key=lambda route: (-ipaddress.IPv4Network(route.destination).prefixlen, route.metric))
                    if matching else None)
    first, second = best
    # Both halves must agree; a single /1 (or a host route) is only partial routing.
    if (first and second and first.if_name == second.if_name and first.if_index == second.if_index
            and all(ipaddress.IPv4Network(route.destination).prefixlen <= 1 for route in (first, second))):
        split = (first.if_name,) if first.destination != second.destination else ()
        return first.if_index, first.if_name, split
    return 0, "", ()


def detect_network_environment(proxy_settings: ProxySettings) -> dict:
    try:
        if sys.platform == "win32":
            adapters, routes, system_proxy = _collect_windows()
        elif sys.platform.startswith("linux"):
            adapters, routes, system_proxy = _collect_linux()
        elif sys.platform == "darwin":
            adapters, routes, system_proxy = _collect_macos()
        else:
            raise NotImplementedError("Network environment detection is unsupported on this platform.")
        index, name, split = _default_interfaces(routes)
        return evaluate_network_environment(adapters, index, name, split, system_proxy, proxy_settings).public()
    except (OSError, ValueError, subprocess.SubprocessError, NotImplementedError) as error:
        # Never expose command output or proxy credentials in diagnostics.
        detail = f"Network environment detection failed ({type(error).__name__})."
        log.warning("%s", detail)
        return NetworkEnvironment("unknown", "probe_unknown", (), 0, "", (), SystemProxyInfo(),
                                  proxy_settings.type, detail).public()

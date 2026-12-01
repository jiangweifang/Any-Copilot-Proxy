import json
import subprocess
import unittest
from unittest.mock import patch

from copilot_proxy.config import ProxySettings
from copilot_proxy.net_probe import (
    AdapterInfo, RouteInfo, SystemProxyInfo, _default_interfaces, _proxy_address,
    classify_tun_adapters, detect_network_environment, evaluate_network_environment,
    parse_linux_routes, parse_macos_ifconfig, parse_macos_routes,
)


class NetworkProbeTests(unittest.TestCase):
    def test_tun_recognition_and_exclusions_take_priority(self):
        for name in ("Wintun", "sing-tun", "Meta", "Clash", "WireGuard", "utun4", "tun0",
                     "wg0", "singbox", "Tailscale", "ZeroTier", "tap-windows"):
            with self.subTest(name=name):
                adapter = AdapterInfo(name, ipv4=("10.0.0.1",))
                self.assertEqual(classify_tun_adapters([adapter]), (adapter,))
        for name in ("Hyper-V", "vEthernet (WSL)", "VMware VMnet8", "VirtualBox",
                     "docker0", "br-123", "veth123", "Loopback", "Bluetooth",
                     "Teredo", "IP-HTTPS", "WAN Miniport", "Wi-Fi Direct", "Npcap"):
            with self.subTest(name=name):
                self.assertFalse(classify_tun_adapters([AdapterInfo(name, "Wintun", if_type=53,
                                                                    ipv4=("198.18.0.1",))]))
        for adapter in (AdapterInfo("utun0"), AdapterInfo("tun0", ipv4=("10.0.0.1",), up=False),
                        AdapterInfo("Ethernet", ipv4=("192.168.1.2",)),
                        AdapterInfo("tun0", ipv4=("127.0.0.1",))):
            self.assertFalse(classify_tun_adapters([adapter]))
        for adapter in (AdapterInfo("custom", ipv4=("198.19.0.1",)),
                        AdapterInfo("custom", if_type=131, ipv4=("10.0.0.1",)),
                        AdapterInfo("custom", if_type=53, ipv4=("10.0.0.1",)),
                        AdapterInfo("custom", ipv4=("10.0.0.1",), is_tun=True)):
            self.assertEqual(classify_tun_adapters([adapter]), (adapter,))

    def test_all_seven_decisions_and_public_shape(self):
        tun = AdapterInfo("sing-tun", if_index=7, ipv4=("198.18.0.1",))
        cases = (
            ([tun], 7, "none", False, "active_default", "tun_direct_ok"),
            ([tun], 7, "http", False, "active_default", "tun_with_proxy"),
            ([tun], 3, "none", False, "active_partial", "partial_tun_direct"),
            ([tun], 3, "socks5", False, "active_partial", "partial_tun_with_proxy"),
            ([], 3, "none", True, "inactive", "no_tun_direct_sysproxy"),
            ([], 3, "none", False, "inactive", "no_tun_direct"),
            ([], 3, "http", True, "inactive", "no_tun_with_proxy"),
        )
        for adapters, index, kind, system, state, code in cases:
            with self.subTest(code=code):
                result = evaluate_network_environment(
                    adapters, index, system_proxy=SystemProxyInfo(system, "127.0.0.1:10808"),
                    proxy_settings=ProxySettings(kind, password="private-secret")).public()
                self.assertEqual(result["tunStatus"], state)
                self.assertEqual(result["code"], code)
                self.assertEqual(result["proxyType"], kind)
                self.assertEqual(result["systemProxy"]["enabled"], system)
                self.assertEqual(set(result), {"tunStatus", "code", "proxyType", "adapters",
                                              "defaultIfIndex", "defaultIfName", "splitDefaultIfNames",
                                              "systemProxy", "error"})
                self.assertNotIn("private-secret", json.dumps(result))
                if adapters:
                    self.assertEqual(result["adapters"][0]["defaultRoute"], index == 7)

    def test_default_split_partial_routes_and_priority(self):
        physical = RouteInfo("0.0.0.0/0", "en0", metric=10)
        tun = AdapterInfo("tun0", ipv4=("10.0.0.1",))
        cases = (
            ([physical, RouteInfo("0.0.0.0/0", "tun0", metric=5)], "active_default"),
            ([physical, RouteInfo("0.0.0.0/0", "tun0", metric=20)], "active_partial"),
            ([physical, RouteInfo("0.0.0.0/1", "tun0"), RouteInfo("128.0.0.0/1", "tun0")], "active_default"),
            ([physical, RouteInfo("0.0.0.0/1", "tun0")], "active_partial"),
            ([physical, RouteInfo("1.1.1.1/32", "tun0")], "active_partial"),
        )
        for routes, state in cases:
            with self.subTest(routes=routes):
                index, name, split = _default_interfaces(routes)
                result = evaluate_network_environment([tun], index, name, split)
                self.assertEqual(result.tun_status, state)
        self.assertEqual(_default_interfaces(cases[2][0])[2], ("tun0",))

    def test_linux_route_parser_ignores_down_and_reject_routes(self):
        routes = parse_linux_routes(
            "Iface Destination Gateway Flags RefCnt Use Metric Mask MTU Window IRTT\n"
            "eth0 00000000 0101A8C0 0003 0 0 100 00000000 0 0 0\n"
            "tun0 00000000 00000000 0001 0 0 0 00000080 0 0 0\n"
            "tun0 00000080 00000000 0001 0 0 0 00000080 0 0 0\n"
            "down0 00000000 00000000 0000 0 0 0 00000000 0 0 0\n"
            "reject0 00000000 00000000 0201 0 0 0 00000000 0 0 0\n")
        self.assertEqual([r.destination for r in routes], ["0.0.0.0/0", "0.0.0.0/1", "128.0.0.0/1"])
        self.assertEqual(_default_interfaces(routes), (0, "tun0", ("tun0",)))
        with self.assertRaises(ValueError):
            parse_linux_routes("Iface Destination\nbad row")

    def test_macos_parsers_filter_idle_ipv6_utun(self):
        interfaces = parse_macos_ifconfig(
            "en0: flags=8863<UP,BROADCAST,RUNNING> mtu 1500\n\tinet 192.168.1.2 netmask 0xffffff00\n"
            "utun0: flags=8051<UP,POINTOPOINT,RUNNING> mtu 1380\n\tinet6 fe80::1%utun0 prefixlen 64\n"
            "utun4: flags=8051<UP,POINTOPOINT,RUNNING> mtu 1500\n\tinet 198.18.0.1 --> 198.18.0.1 netmask 0xfffffffc\n")
        self.assertEqual([a.name for a in classify_tun_adapters(interfaces)], ["utun4"])
        routed = evaluate_network_environment(interfaces, default_if_name="utun0")
        self.assertEqual(routed.tun_status, "active_default")
        self.assertIn("utun0", [a.name for a in routed.adapters])
        routes = parse_macos_routes(
            "Routing tables\n\nInternet:\nDestination Gateway Flags Netif Expire\n"
            "default link#8 UGScIg utun0\n"
            "default 192.168.1.1 UGScg en0\n0/1 198.18.0.1 UGSc utun4\n"
            "128.0/1 198.18.0.1 UGSc utun4\n127.0.0.1 127.0.0.1 UH lo0\n"
            "192.168.1 link#4 UCS en0\n")
        self.assertEqual(_default_interfaces(routes), (0, "utun4", ("utun4",)))
        self.assertNotIn("utun0", [route.if_name for route in routes])
        with self.assertRaises(ValueError):
            parse_macos_routes("not a route table")

    def test_proxy_hints_never_expose_credentials_or_url_paths(self):
        self.assertEqual(_proxy_address("http=alice:private@127.0.0.1:80;https=127.0.0.1:443"),
                         "http=127.0.0.1:80; https=127.0.0.1:443")
        self.assertEqual(_proxy_address("http://alice:private@[::1]:8080/secret?token=hidden"), "[::1]:8080")

    def test_platform_dispatch_and_failure_are_explicit_and_read_only(self):
        for platform, collector in (("win32", "_collect_windows"), ("linux", "_collect_linux"),
                                    ("darwin", "_collect_macos")):
            with self.subTest(platform=platform), patch("copilot_proxy.net_probe.sys.platform", platform), \
                    patch(f"copilot_proxy.net_probe.{collector}", return_value=(
                        [AdapterInfo("tun0", ipv4=("10.0.0.1",))],
                        [RouteInfo("0.0.0.0/0", "tun0")], SystemProxyInfo())):
                self.assertEqual(detect_network_environment(ProxySettings())["code"], "tun_direct_ok")
        for error in (PermissionError("secret"), ValueError("secret"), subprocess.TimeoutExpired("secret", 3)):
            with patch("copilot_proxy.net_probe.sys.platform", "win32"), \
                    patch("copilot_proxy.net_probe._collect_windows", side_effect=error), \
                    self.assertLogs("copilot_proxy.net_probe", level="WARNING") as logs:
                result = detect_network_environment(ProxySettings("http"))
                self.assertEqual(result["tunStatus"], "unknown")
                self.assertEqual(result["code"], "probe_unknown")
                self.assertTrue(result["error"])
                self.assertNotIn("secret", json.dumps(result) + str(logs.output))

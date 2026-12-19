"""Read-only network inspection, diagnosis and confirmed changes (Section 20.9).

Design rules enforced here:

* Inspecting network state is read-only and never changes anything.
* Wi-Fi passwords / VPN secrets / credentials are never requested, parsed,
  displayed, logged or stored.  ``netsh`` profile keys are never requested.
* Diagnostics (latency, reachability, DNS) run only against targets the user
  explicitly authorized.  There is no stealth scanning, packet capture or
  traffic interception.
* Every change is previewed first, requires explicit confirmation, never
  elevates silently, and records a reversible undo entry when feasible.
"""
from __future__ import annotations

import base64
import datetime as _dt
import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple


PRIVACY_NOTE = (
    "Talven never reads, displays, logs or uploads Wi-Fi passwords, VPN secrets "
    "or network credentials. Diagnostics run only on targets you authorize."
)

SECRET_LINE_PATTERNS: Tuple[re.Pattern, ...] = (
    re.compile(r"(?i)\b(key\s+content|key\s+material|password|passphrase|psk|pre-shared\s+key|secret|credential)\b.*"),
    re.compile(r"(?i)\b(netsh\s+wlan\s+show\s+profile\b[^\n]*\bkey\s*=\s*clear\b).*"),
    re.compile(r"(?i)\b(bearer|token)\s+[A-Za-z0-9._~+/=-]{8,}"),
)

_VPN_ADAPTER_RE = re.compile(
    r"(?i)\b(vpn|wireguard|openvpn|tap-windows|tap adapter|tailscale|zerotier|"
    r"sstp|ikev2|l2tp|anyconnect|globalprotect|pulse secure|fortinet|fortissl)\b"
)
_PRIVATE_NETWORKS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
)


def _now_iso() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def _no_window() -> int:
    return int(getattr(subprocess, "CREATE_NO_WINDOW", 0) or 0)


def strip_secrets(text: Any) -> str:
    """Remove any credential-looking lines from command output."""
    lines: List[str] = []
    for raw in str(text or "").splitlines():
        line = raw
        if any(pattern.search(line) for pattern in SECRET_LINE_PATTERNS):
            lines.append("[REDACTED]")
        else:
            lines.append(line)
    return "\n".join(lines)


def _ps_literal(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


# ---------------------------------------------------------------------------
# Pure parsers
# ---------------------------------------------------------------------------

def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    return [value]


def _truthy_status(value: Any) -> str:
    return str(value or "unknown").strip() or "unknown"


def parse_wifi_interfaces(text: Any) -> Dict[str, Any]:
    """Parse ``netsh wlan show interfaces`` without exposing any secrets."""
    source = str(text or "")
    if not source.strip():
        return {"available": False, "interfaces": [], "error": "No Wi-Fi interface output."}
    sanitized = strip_secrets(source)
    if re.search(r"(?i)wireless auto config service.*not running|service is not running", sanitized):
        return {"available": False, "interfaces": [], "state": "wlan_service_stopped",
                "error": "The WLAN AutoConfig service is not running."}
    interfaces: List[Dict[str, Any]] = []
    current: Optional[Dict[str, Any]] = None
    for raw in sanitized.splitlines():
        line = raw.rstrip()
        stripped = line.strip()
        if not stripped or set(stripped) <= set("-"):
            continue
        lowered = stripped.casefold()
        field = None
        pattern = None
        if ":" in stripped:
            left, right = stripped.split(":", 1)
            label = re.sub(r"\s+", " ", left).strip().casefold()
            value = right.strip()
            if label == "name":
                field, pattern = "name", None
            elif label == "state":
                field, pattern = "state", None
            elif label == "ssid":
                field, pattern = "ssid", None
            elif label == "bssid":
                field, pattern = "bssid", None
            elif label == "signal":
                field, pattern = "signal", None
            elif label in {"radio type", "radio type / band"}:
                field, pattern = "radio_type", None
            elif label == "authentication":
                field, pattern = "authentication", None
            elif label == "band" or label == "channel":
                field, pattern = label.replace(" ", "_"), None
            elif label == "interface name":
                field, pattern = "name", None
            if field is not None:
                if field == "name":
                    current = {"name": value, "state": "unknown", "ssid": "", "bssid": "",
                               "signal_percent": None, "radio_type": "",
                               "authentication": ""}
                    interfaces.append(current)
                elif current is None:
                    current = {"name": "Wi-Fi", "state": "unknown", "ssid": "", "bssid": "",
                               "signal_percent": None, "radio_type": "",
                               "authentication": ""}
                    interfaces.append(current)
                if field == "signal":
                    match = re.search(r"(\d+)\s*%", value)
                    current["signal_percent"] = int(match.group(1)) if match else None
                elif field == "bssid":
                    current["bssid"] = value
                elif field in {"ssid", "state", "radio_type", "authentication", "band", "channel"}:
                    current[field] = value
        # Some Windows versions indent "SSID" under a profile summary; ignore
        # everything else.
    # When a Wi-Fi interface line was never seen but output has a state line,
    # return the parsed records anyway; interface count zero means unavailable.
    if not interfaces:
        return {"available": False, "interfaces": [],
                "error": "No Wi-Fi interface was reported."}
    return {"available": True, "interfaces": interfaces, "error": ""}


def parse_saved_wifi_profiles(text: Any) -> List[str]:
    """Return saved Wi-Fi profile names from ``netsh wlan show profiles``."""
    names: List[str] = []
    seen = set()
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if ":" not in line:
            continue
        lowered = line.casefold()
        if "profile" not in lowered:
            continue
        # Matches "All User Profile : Name" and "User Profile : Name".
        label, _, value = line.partition(":")
        name = value.strip()
        if not name:
            continue
        key = name.casefold()
        if key in seen:
            continue
        seen.add(key)
        names.append(name)
    return names


def parse_proxy_settings(proxy_enable: Any, proxy_server: Any,
                         proxy_override: Any, auto_config_url: Any = "",
                         env: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    env = env if isinstance(env, dict) else {}
    env_proxy = {
        key: str(env.get(key) or "")
        for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
                    "http_proxy", "https_proxy", "all_proxy", "no_proxy")
        if str(env.get(key) or "").strip()
    }
    enabled = bool(int(proxy_enable)) if str(proxy_enable or "").strip() not in {"", "None"} else False
    server = str(proxy_server or "").strip()
    override = str(proxy_override or "").strip()
    auto_url = str(auto_config_url or "").strip()
    return {
        "system_proxy_enabled": enabled,
        "system_proxy_server": server,
        "system_proxy_bypass": override,
        "auto_config_url": auto_url,
        "environment_proxy": env_proxy,
        "proxy_active": bool(enabled and server) or bool(auto_url) or bool(env_proxy),
        "source": "Windows Internet Settings (HKCU) and environment variables",
    }


def parse_ping_latency(text: Any) -> Optional[float]:
    """Parse the latency value in ms from Windows/Linux ping output."""
    source = str(text or "")
    patterns = (
        r"(?i)(?:time|temps|zeit|tiempo)[=<]\s*(\d+(?:[.,]\d+)?)\s*ms",
        r"(?i)average\s*=\s*(\d+(?:\.\d+)?)\s*ms",
        r"(\d+(?:\.\d+)?)\s*ms",
    )
    for pattern in patterns:
        match = re.search(pattern, source)
        if match:
            try:
                return round(float(match.group(1).replace(",", ".")), 1)
            except ValueError:
                continue
    return None


def parse_powershell_json(result: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(result, dict) or not result.get("ok"):
        return {"ok": False, "data": None,
                "error": str((result or {}).get("error") or "PowerShell probe failed.")}
    data = result.get("data")
    if isinstance(data, str):
        text = data.strip()
        if not text:
            return {"ok": True, "data": {}}
        try:
            data = json.loads(text)
        except ValueError as exc:
            return {"ok": False, "data": None, "error": f"Unparseable network JSON: {exc}"}
    return {"ok": True, "data": data, "error": ""}


def _normalise_adapters(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for item in _as_list(data.get("adapters")):
        if not isinstance(item, dict):
            continue
        name = str(item.get("Name") or item.get("name") or "").strip()
        if not name:
            continue
        rows.append({
            "name": name,
            "description": str(item.get("InterfaceDescription") or item.get("description") or ""),
            "status": _truthy_status(item.get("Status") or item.get("status")),
            "admin_status": _truthy_status(item.get("AdminStatus") or item.get("admin_status")),
            "link_speed": str(item.get("LinkSpeed") or ""),
            "mac_address": str(item.get("MacAddress") or ""),
            "if_index": item.get("ifIndex") if item.get("ifIndex") is not None else item.get("if_index"),
            "media_type": str(item.get("MediaType") or ""),
            "virtual": bool(item.get("Virtual")) if "Virtual" in item else None,
        })
    return rows


def _normalise_ipconfig(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for item in _as_list(data.get("ipconfig")):
        if not isinstance(item, dict):
            continue
        alias = str(item.get("InterfaceAlias") or item.get("interface") or "").strip()
        index = item.get("InterfaceIndex") if item.get("InterfaceIndex") is not None else item.get("if_index")
        def _flat(value: Any) -> List[str]:
            flat: List[str] = []
            for entry in _as_list(value):
                if isinstance(entry, list):
                    for sub in entry:
                        if sub is not None and str(sub).strip():
                            flat.append(str(sub).strip())
                elif isinstance(entry, dict):
                    for key in ("IPAddress", "NextHop", "ServerAddresses", "PrefixLength"):
                        if key in entry:
                            for sub in _as_list(entry.get(key)):
                                if sub is not None and str(sub).strip():
                                    flat.append(str(sub).strip())
                elif entry is not None and str(entry).strip():
                    flat.append(str(entry).strip())
            return flat
        rows.append({
            "interface": alias,
            "if_index": index,
            "ipv4_addresses": _flat(item.get("IPv4") or item.get("ipv4")),
            "prefix_lengths": _flat(item.get("IPv4Mask") or item.get("prefix_lengths")),
            "gateways": _flat(item.get("Gateway") or item.get("gateways")),
            "dns_servers": _flat(item.get("DnsServers") or item.get("dns_servers")),
        })
    return rows


def _normalise_profiles(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for item in _as_list(data.get("profiles")):
        if not isinstance(item, dict):
            continue
        rows.append({
            "name": str(item.get("Name") or item.get("name") or ""),
            "interface": str(item.get("InterfaceAlias") or item.get("interface") or ""),
            "ipv4_connectivity": str(item.get("IPv4Connectivity") or "unknown"),
            "ipv6_connectivity": str(item.get("IPv6Connectivity") or "unknown"),
            "category": str(item.get("NetworkCategory") or ""),
        })
    return rows


# ---------------------------------------------------------------------------
# Default runners (read-only unless a confirmed change executes)
# ---------------------------------------------------------------------------

def _default_ps_json(script: str, timeout: float = 20.0) -> Dict[str, Any]:
    shell = shutil.which("powershell") or shutil.which("pwsh")
    if not shell:
        return {"ok": False, "error": "PowerShell is not available."}
    wrapped = "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; " + script
    try:
        proc = subprocess.run(
            [shell, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", wrapped],
            capture_output=True, text=True, timeout=timeout, encoding="utf-8",
            errors="replace", creationflags=_no_window(),
        )
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    if proc.returncode != 0:
        return {"ok": False, "error": (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()[:500]}
    text = (proc.stdout or "").strip()
    if not text:
        return {"ok": True, "data": {}}
    try:
        return {"ok": True, "data": json.loads(text)}
    except ValueError as exc:
        return {"ok": False, "error": f"Unparseable JSON: {exc}"}


SNAPSHOT_SCRIPT = r"""
$ErrorActionPreference = 'SilentlyContinue'
$adapters = @(Get-NetAdapter | Select-Object Name,InterfaceDescription,Status,LinkSpeed,MacAddress,ifIndex,MediaType,AdminStatus,Virtual)
$ips = @(Get-NetIPConfiguration | ForEach-Object {
  [pscustomobject]@{
    InterfaceAlias = $_.InterfaceAlias
    InterfaceIndex = $_.InterfaceIndex
    IPv4 = @($_.IPv4Address | ForEach-Object { $_.IPAddress })
    IPv4Mask = @($_.IPv4Address | ForEach-Object { $_.PrefixLength })
    Gateway = @($_.IPv4DefaultGateway | ForEach-Object { $_.NextHop })
    DnsServers = @($_.DNSServer | Where-Object { $_.AddressFamily -eq 2 } | ForEach-Object { $_.ServerAddresses })
  }
})
$profiles = @(Get-NetConnectionProfile | Select-Object Name,InterfaceAlias,IPv4Connectivity,IPv6Connectivity,NetworkCategory)
[pscustomobject]@{ adapters = $adapters; ipconfig = $ips; profiles = $profiles } | ConvertTo-Json -Depth 6 -Compress
"""


def _default_command(args: Sequence[str], timeout: float = 15.0) -> Dict[str, Any]:
    try:
        proc = subprocess.run(list(args), capture_output=True, text=True, timeout=timeout,
                              creationflags=_no_window(), encoding="utf-8", errors="replace")
        return {"ok": True, "returncode": proc.returncode,
                "stdout": proc.stdout or "", "stderr": proc.stderr or ""}
    except FileNotFoundError:
        return {"ok": False, "returncode": None, "stdout": "", "stderr": "command not found"}
    except subprocess.TimeoutExpired:
        return {"ok": False, "returncode": None, "stdout": "", "stderr": "timed out"}
    except Exception as exc:
        return {"ok": False, "returncode": None, "stdout": "", "stderr": str(exc)}


def default_wifi_output() -> str:
    if sys.platform != "win32":
        return ""
    result = _default_command(["netsh", "wlan", "show", "interfaces"], timeout=10.0)
    return strip_secrets((result.get("stdout") or "") + "\n" + (result.get("stderr") or "")) if result.get("ok") else ""


def default_saved_profiles_output() -> str:
    if sys.platform != "win32":
        return ""
    result = _default_command(["netsh", "wlan", "show", "profiles"], timeout=10.0)
    return strip_secrets((result.get("stdout") or "") + "\n" + (result.get("stderr") or "")) if result.get("ok") else ""


def default_proxy_reader() -> Dict[str, Any]:
    values = {"proxy_enable": 0, "proxy_server": "", "proxy_override": "", "auto_config_url": ""}
    if sys.platform == "win32":
        try:
            import winreg
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
            ) as key:
                for name, target in (
                    ("ProxyEnable", "proxy_enable"),
                    ("ProxyServer", "proxy_server"),
                    ("ProxyOverride", "proxy_override"),
                    ("AutoConfigURL", "auto_config_url"),
                ):
                    try:
                        values[target] = winreg.QueryValueEx(key, name)[0]
                    except OSError:
                        continue
        except Exception as exc:
            return {"values": values, "error": str(exc)}
    return {"values": values, "error": ""}


class NetworkService:
    """Read-only inspection plus explicitly confirmed, auditable changes."""

    def __init__(
        self,
        *,
        ps_runner: Optional[Callable[[str, float], Dict[str, Any]]] = None,
        wifi_fn: Optional[Callable[[], str]] = None,
        profiles_fn: Optional[Callable[[], str]] = None,
        proxy_fn: Optional[Callable[[], Dict[str, Any]]] = None,
        command_runner: Optional[Callable[[Sequence[str], float], Dict[str, Any]]] = None,
        change_runner: Optional[Callable[[str, Dict[str, Any], Dict[str, Any]], Dict[str, Any]]] = None,
        ping_fn: Optional[Callable[[str, float], Dict[str, Any]]] = None,
        tcp_fn: Optional[Callable[[str, int, float], Dict[str, Any]]] = None,
        resolve_fn: Optional[Callable[[str], Any]] = None,
        admin_fn: Optional[Callable[[], bool]] = None,
        clock: Optional[Callable[[], float]] = None,
        env: Optional[Dict[str, str]] = None,
    ) -> None:
        self._ps_runner = ps_runner or _default_ps_json
        self._wifi_fn = wifi_fn or default_wifi_output
        self._profiles_fn = profiles_fn or default_saved_profiles_output
        self._proxy_fn = proxy_fn or default_proxy_reader
        self._command_runner = command_runner or _default_command
        self._change_runner = change_runner
        self._ping_fn = ping_fn or self._default_ping
        self._tcp_fn = tcp_fn or self._default_tcp
        self._resolve_fn = resolve_fn or socket.getaddrinfo
        self._admin_fn = admin_fn
        self._clock = clock or time.time
        self._env = env
        self._authorized_targets: Dict[str, Dict[str, Any]] = {}
        self._previews: Dict[str, Dict[str, Any]] = {}
        self._history: List[Dict[str, Any]] = []
        self.audit_log: List[Dict[str, Any]] = []

    def _is_admin(self) -> bool:
        if self._admin_fn is not None:
            return bool(self._admin_fn())
        if sys.platform != "win32":
            return False
        try:
            import ctypes
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            return False

    def _audit(self, action: str, detail: str = "", **extra: Any) -> None:
        entry = {"timestamp": _now_iso(), "action": action, "detail": strip_secrets(detail)[:300],
                 "read_only": False, **extra}
        self.audit_log.append(entry)
        if len(self.audit_log) > 300:
            del self.audit_log[:-300]

    def recent_audit(self, limit: int = 40) -> List[Dict[str, Any]]:
        return [dict(item) for item in self.audit_log[-max(1, int(limit)):]]

    # -- read-only snapshot --------------------------------------------
    def snapshot(self) -> Dict[str, Any]:
        unknown: List[str] = []
        ps_result = parse_powershell_json(self._ps_runner(SNAPSHOT_SCRIPT, 20.0))
        data = ps_result.get("data") if ps_result.get("ok") else {}
        if not isinstance(data, dict):
            data = {}
        adapters = _normalise_adapters(data)
        ip_rows = _normalise_ipconfig(data)
        profiles = _normalise_profiles(data)
        if not ps_result.get("ok"):
            unknown.append("adapters")
            unknown.append("ip_configuration")
            unknown.append("connection_profiles")
        else:
            if not adapters:
                unknown.append("adapters")
            if not ip_rows:
                unknown.append("ip_configuration")
            if not profiles:
                unknown.append("connection_profiles")
        # Merge IP configuration into adapters.
        ip_by_alias = {row["interface"].casefold(): row for row in ip_rows if row["interface"]}
        ip_by_index = {str(row["if_index"]): row for row in ip_rows if row.get("if_index") is not None}
        for adapter in adapters:
            match = ip_by_alias.get(adapter["name"].casefold())
            if match is None and adapter.get("if_index") is not None:
                match = ip_by_index.get(str(adapter.get("if_index")))
            if match:
                adapter["ipv4_addresses"] = match["ipv4_addresses"]
                adapter["prefix_lengths"] = match["prefix_lengths"]
                adapter["gateways"] = match["gateways"]
                adapter["dns_servers"] = match["dns_servers"]
            else:
                adapter.setdefault("ipv4_addresses", [])
                adapter.setdefault("prefix_lengths", [])
                adapter.setdefault("gateways", [])
                adapter.setdefault("dns_servers", [])

        # Wi-Fi (read-only; never requests profile keys).
        try:
            wifi_raw = self._wifi_fn() or ""
        except Exception as exc:
            wifi_raw = ""
            unknown.append("wifi")
        wifi = parse_wifi_interfaces(wifi_raw)
        try:
            saved_raw = self._profiles_fn() or ""
            saved_profiles = parse_saved_wifi_profiles(saved_raw)
        except Exception:
            saved_profiles = []
            unknown.append("saved_wifi_profiles")

        # Proxy.
        try:
            proxy_raw = self._proxy_fn() or {}
        except Exception:
            proxy_raw = {}
        proxy_values = proxy_raw.get("values") if isinstance(proxy_raw, dict) and isinstance(proxy_raw.get("values"), dict) else (proxy_raw if isinstance(proxy_raw, dict) else {})
        env = self._env if isinstance(self._env, dict) else os.environ
        proxy = parse_proxy_settings(
            proxy_values.get("proxy_enable", proxy_values.get("ProxyEnable", 0)),
            proxy_values.get("proxy_server", proxy_values.get("ProxyServer", "")),
            proxy_values.get("proxy_override", proxy_values.get("ProxyOverride", "")),
            proxy_values.get("auto_config_url", proxy_values.get("AutoConfigURL", "")),
            env=env,
        )

        # VPN detection (names/descriptions only, no secrets/traffic).
        vpn_adapters = [
            adapter["name"] for adapter in adapters
            if _VPN_ADAPTER_RE.search(adapter.get("name", "") + " " + adapter.get("description", ""))
        ]
        up_adapters = [adapter for adapter in adapters
                       if adapter.get("status", "").casefold() == "up"]
        if profiles:
            ipv4_states = [str(item.get("ipv4_connectivity") or "").casefold() for item in profiles]
            if any(state == "internet" for state in ipv4_states):
                internet_state = "internet"
            elif any(state in {"disconnected", "no traffic", "notraffic"} for state in ipv4_states) and not up_adapters:
                internet_state = "disconnected"
            else:
                internet_state = "not_internet"
        else:
            internet_state = "unknown"
            if ps_result.get("ok"):
                unknown.append("internet_connectivity")

        wifi_connected = any(str(item.get("state") or "").casefold() == "connected"
                             for item in wifi.get("interfaces") or [])
        wifi_interfaces = wifi.get("interfaces") or []
        if not wifi.get("available") and "wifi" not in unknown:
            # No Wi-Fi hardware / service is a fact, not a failure.
            pass

        result: Dict[str, Any] = {
            "captured_at": _now_iso(),
            "reading_kind": "measured",
            "read_only": True,
            "privacy_note": PRIVACY_NOTE,
            "internet_connectivity": internet_state,
            "internet_reachable": internet_state == "internet",
            "adapters": adapters,
            "up_adapter_count": len(up_adapters),
            "connection_profiles": profiles,
            "wifi": {
                "available": bool(wifi.get("available")),
                "interfaces": wifi_interfaces,
                "connected": wifi_connected,
                "saved_profiles": saved_profiles,
                "error": str(wifi.get("error") or ""),
                "note": "SSID/BSSID/signal only; Wi-Fi passwords are never read or shown.",
            },
            "proxy": proxy,
            "vpn": {
                "detected": bool(vpn_adapters) or any(adapter.get("status", "").casefold() == "up" for adapter in adapters if adapter["name"] in vpn_adapters),
                "adapters": vpn_adapters,
                "note": "Detected from adapter names/descriptions; Talven never reads VPN credentials or intercepts tunnel traffic.",
            },
            "unknown_fields": sorted(set(unknown)),
            "sources": {
                "adapters": "Get-NetAdapter/Get-NetIPConfiguration" if ps_result.get("ok") else str(ps_result.get("error") or "unavailable"),
                "wifi": "netsh wlan show interfaces" if wifi.get("available") else str(wifi.get("error") or "unavailable"),
                "proxy": proxy.get("source"),
                "saved_profiles": "netsh wlan show profiles (names only)",
            },
        }
        return result

    # -- authorization for diagnostics ---------------------------------
    @staticmethod
    def _validate_target(target: str, scope: str = "host") -> Tuple[Optional[str], Optional[str]]:
        raw = str(target or "").strip()
        if not raw:
            return None, "A target host or subnet is required."
        if scope == "subnet":
            try:
                network = ipaddress.ip_network(raw, strict=False)
            except ValueError:
                return None, "Subnet targets must be valid CIDR notation such as 192.168.1.0/24."
            if network.prefixlen < 24:
                return None, ("For safety, subnet diagnostics are limited to /24 or smaller "
                              "(at most 254 addresses) and require explicit authorization.")
            if not any(network.subnet_of(private) for private in _PRIVATE_NETWORKS):
                return None, "Subnet diagnostics are limited to private/local networks."
            return str(network), None
        host = raw.strip("[]").lower()
        if re.search(r"[\s/\\;|&`$<>\"']", host):
            return None, "The host name contains unsupported characters."
        try:
            ipaddress.ip_address(host)
            return host, None
        except ValueError:
            pass
        if len(host) > 253 or not re.match(r"^[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?(?::\d{1,5})?$", host):
            return None, "Enter a valid host name or IP address."
        return host, None

    def authorize_target(self, target: str, scope: str = "host") -> Dict[str, Any]:
        """Record an explicitly user-selected host or subnet for diagnostics."""
        scope = str(scope or "host").lower()
        if scope not in {"host", "subnet"}:
            return {"ok": False, "error": "scope must be 'host' or 'subnet'."}
        validated, error = self._validate_target(target, scope)
        if error:
            return {"ok": False, "error": error}
        assert validated is not None
        key = f"{scope}:{validated}"
        self._authorized_targets[key] = {
            "target": validated, "scope": scope, "authorized_at": _now_iso(),
            "selected_by": "user",
        }
        self._audit("authorize_target", f"{scope} {validated}", read_only=True)
        return {"ok": True, "status": "authorized", "target": validated, "scope": scope,
                "message": f"Diagnostics are authorized only for {validated} ({scope})."}

    def revoke_target(self, target: str, scope: str = "host") -> Dict[str, Any]:
        key = f"{str(scope).lower()}:{str(target).strip().lower()}"
        removed = self._authorized_targets.pop(key, None)
        if removed:
            self._audit("revoke_target", f"{scope} {target}", read_only=True)
        return {"ok": removed is not None, "status": "revoked" if removed else "not_found"}

    def authorized_targets(self) -> List[Dict[str, Any]]:
        return [dict(item) for item in self._authorized_targets.values()]

    def is_target_authorized(self, host: str) -> bool:
        host = str(host or "").strip().lower()
        for entry in self._authorized_targets.values():
            if entry["scope"] == "host" and entry["target"] == host:
                return True
            if entry["scope"] == "subnet":
                try:
                    address = ipaddress.ip_address(host)
                    network = ipaddress.ip_network(entry["target"], strict=False)
                    if address in network:
                        return True
                except ValueError:
                    continue
        return False

    # -- probes (only on authorized targets) ---------------------------
    def _default_ping(self, host: str, timeout: float) -> Dict[str, Any]:
        if sys.platform == "win32":
            wait_ms = max(200, int(timeout * 1000))
            result = _default_command(["ping", "-n", "1", "-w", str(wait_ms), host], timeout=timeout + 3)
        else:
            result = _default_command(["ping", "-c", "1", "-W", str(max(1, int(timeout))), host], timeout=timeout + 3)
        text = (result.get("stdout") or "") + "\n" + (result.get("stderr") or "")
        latency = parse_ping_latency(text)
        success = bool(result.get("ok") and result.get("returncode") == 0 and latency is not None)
        return {"reachable": success, "latency_ms": latency if success else latency,
                "output": strip_secrets(text)[-500:]}

    @staticmethod
    def _default_tcp(host: str, port: int, timeout: float) -> Dict[str, Any]:
        started = time.perf_counter()
        try:
            with socket.create_connection((host, int(port)), timeout=timeout):
                latency = round((time.perf_counter() - started) * 1000, 1)
                return {"reachable": True, "latency_ms": latency}
        except OSError as exc:
            return {"reachable": False, "latency_ms": None, "error": str(exc)}

    def check_target(self, host: str, *, port: Optional[int] = None,
                     timeout: float = 2.0) -> Dict[str, Any]:
        """Reachability check on one explicitly authorized host."""
        normalized, error = self._validate_target(str(host or ""), "host")
        if error:
            return {"ok": False, "status": "invalid_target", "error": error, "target": str(host or "")}
        assert normalized is not None
        if not self.is_target_authorized(normalized):
            self._audit("check_target_denied", f"unauthorized target {normalized}")
            return {"ok": False, "status": "target_not_authorized", "target": normalized,
                    "error": ("Diagnostics run only on targets you explicitly authorize. "
                              f"Authorize '{normalized}' first.")}
        if port is not None:
            if not isinstance(port, int) or not (1 <= port <= 65535):
                return {"ok": False, "status": "invalid_port", "target": normalized,
                        "error": "port must be between 1 and 65535."}
        self._audit("check_target", f"target={normalized} port={port or 'icmp'}", read_only=True)
        timeout = max(0.2, min(float(timeout), 10.0))
        if port is not None:
            result = self._tcp_fn(normalized, int(port), timeout) or {}
            method = "tcp"
        else:
            result = self._ping_fn(normalized, timeout) or {}
            method = "icmp"
        reachable = bool(result.get("reachable"))
        return {
            "ok": True, "status": "reachable" if reachable else "unreachable",
            "target": normalized, "port": port, "method": method,
            "reachable": reachable, "latency_ms": result.get("latency_ms"),
            "authorized": True, "checked_at": _now_iso(),
            "output": strip_secrets(result.get("output", "")) if result.get("output") else "",
            "error": str(result.get("error") or ""),
        }

    def resolve_host(self, host: str) -> Dict[str, Any]:
        normalized, error = self._validate_target(str(host or ""), "host")
        if error:
            return {"ok": False, "status": "invalid_target", "error": error}
        assert normalized is not None
        if not self.is_target_authorized(normalized):
            return {"ok": False, "status": "target_not_authorized", "target": normalized,
                    "error": f"Authorize '{normalized}' before resolving it."}
        self._audit("resolve_host", normalized, read_only=True)
        try:
            infos = self._resolve_fn(normalized, None)
            addresses = sorted({str(info[4][0]) for info in infos if info and len(info) > 4})
            return {"ok": True, "status": "resolved", "target": normalized,
                    "addresses": addresses, "resolved": bool(addresses)}
        except Exception as exc:
            return {"ok": True, "status": "resolution_failed", "target": normalized,
                    "addresses": [], "resolved": False, "error": str(exc)}

    # -- diagnosis ------------------------------------------------------
    def diagnose(self, *, target: Optional[str] = None, port: Optional[int] = None,
                 snapshot: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        snap = snapshot if isinstance(snapshot, dict) else self.snapshot()
        issues: List[Dict[str, Any]] = []
        adapters = snap.get("adapters") or []
        wifi = snap.get("wifi") or {}
        proxy = snap.get("proxy") or {}
        vpn = snap.get("vpn") or {}

        def add(issue_id: str, severity: str, title: str, explanation: str,
                repair: str, repair_kind: str = "guidance", changes: bool = False) -> None:
            issues.append({
                "id": issue_id, "severity": severity, "title": title,
                "explanation": explanation, "suggested_repair": repair,
                "repair_kind": repair_kind, "changes_network": changes,
                "applied": False,
            })

        if "adapters" in (snap.get("unknown_fields") or []) or not adapters:
            add("adapters_unknown", "warning", "Adapter state unavailable",
                "Talven could not read network adapter information from Windows.",
                "Run PowerShell as your normal user and check that the Network Connections service is running.", "guidance")
        up = [a for a in adapters if str(a.get("status", "")).casefold() == "up"]
        if adapters and not up:
            disabled = [a["name"] for a in adapters if str(a.get("admin_status", "")).casefold() == "disabled"]
            repair = ("Enable the adapter you want to use after previewing the change."
                      if disabled else "Check the cable/Wi-Fi switch and reconnect.")
            add("no_adapter_up", "critical", "No network adapter is up",
                "Every network adapter reports a down or disconnected state, so nothing can reach the network.",
                repair, "adapter_enable" if disabled else "guidance", changes=bool(disabled))
        if wifi.get("available") and not wifi.get("connected") and snap.get("internet_connectivity") != "internet":
            add("wifi_disconnected", "warning", "Wi-Fi is not connected",
                "A Wi-Fi adapter exists but it is not associated with a network.",
                "Connect to one of your saved Wi-Fi networks (you choose which; Talven never asks for its password).",
                "wifi_connect", changes=bool(wifi.get("saved_profiles")))
        for iface in wifi.get("interfaces") or []:
            signal = iface.get("signal_percent")
            if iface.get("state", "").casefold() == "connected" and signal is not None and signal < 40:
                add("weak_wifi_signal", "warning", "Weak Wi-Fi signal",
                    f"Signal strength for '{iface.get('ssid') or 'the connected network'}' is {signal}%, which can cause drops and slow transfers.",
                    "Move closer to the access point or reduce obstructions; a wired connection is more reliable for large downloads.",
                    "guidance")
        if not any(a.get("gateways") for a in adapters):
            add("no_gateway", "warning", "No default gateway reported",
                "No IPv4 default gateway was found on the active adapters, so internet traffic has no route out.",
                "Reconnect the adapter or renew the DHCP lease; if this is a static network, verify its gateway.",
                "guidance")
        if not any(a.get("dns_servers") for a in adapters) and up:
            add("no_dns", "warning", "No DNS servers reported",
                "Active adapters have no DNS servers configured, so names may not resolve.",
                "Reconnect the adapter to obtain DNS from DHCP, or preview a DNS change only if you intentionally use custom resolvers.",
                "dns_set", changes=True)
        if proxy.get("proxy_active"):
            add("proxy_active", "info", "Proxy configuration is active",
                f"System proxy enabled={proxy.get('system_proxy_enabled')}, server='{proxy.get('system_proxy_server') or '(none)'}', environment proxy variables={list((proxy.get('environment_proxy') or {}).keys())}.",
                "If connections fail, confirm your proxy is running or disable it after previewing the change.", "proxy_set", changes=True)
        if vpn.get("detected"):
            add("vpn_detected", "info", "VPN adapter detected",
                "A VPN adapter is present. VPN tunnels can route or block traffic and may affect local diagnostics. Talven does not read VPN credentials or intercept traffic.",
                "If a site is unreachable, check whether your VPN is intentionally connected or split-tunneled.", "guidance")
        if snap.get("internet_connectivity") == "disconnected":
            add("internet_disconnected", "critical", "Windows reports no internet connectivity",
                "The active network profile reports Disconnected / NoTraffic.",
                "Verify the router/modem link, reconnect Wi-Fi or Ethernet, then re-run diagnosis.", "guidance")
        elif snap.get("internet_connectivity") in {"not_internet", "unknown"}:
            add("internet_unconfirmed", "warning", "Internet connectivity is not confirmed",
                f"Windows connectivity state is '{snap.get('internet_connectivity')}'.",
                "Reconnect the adapter, or authorize a specific target below to test reachability.", "guidance")

        probe: Optional[Dict[str, Any]] = None
        if target:
            normalized, error = self._validate_target(str(target), "host")
            if error:
                return {"ok": False, "status": "invalid_target", "error": error,
                        "issues": issues, "captured_at": snap.get("captured_at")}
            assert normalized is not None
            if not self.is_target_authorized(normalized):
                return {"ok": False, "status": "target_not_authorized", "target": normalized,
                        "error": ("Diagnostics run only on targets you explicitly authorize. "
                                  f"Authorize '{normalized}' first; the target is shown so nothing runs silently."),
                        "issues": issues, "captured_at": snap.get("captured_at")}
            resolution = self.resolve_host(normalized)
            checks = [self.check_target(normalized, port=port)]
            if port is not None:
                checks.append(self.check_target(normalized, timeout=2.0))
            probe = {"target": normalized, "port": port, "dns": resolution, "checks": checks}
            if resolution.get("status") == "resolution_failed":
                add("dns_resolution_failed", "warning", f"Could not resolve {normalized}",
                    f"DNS resolution failed for the authorized target: {resolution.get('error') or 'no answer'}.",
                    "Check DNS servers/gateway above; if DNS is broken, resolving by IP can confirm whether routing works.",
                    "guidance")
            if port is not None and not checks[0].get("reachable"):
                add("tcp_unreachable", "warning", f"TCP port {port} is not reachable on {normalized}",
                    f"Connecting to {normalized}:{port} failed: {checks[0].get('error') or 'no response'}.",
                    "Confirm the service is running and the port is correct; check firewall rules for that host/service.",
                    "guidance")
            elif port is None and not checks[0].get("reachable"):
                add("host_unreachable", "warning", f"{normalized} did not respond to ping",
                    "The authorized target did not answer ICMP echo (it may block ping, or the host/route is down).",
                    "If the host blocks ICMP, test a specific TCP port instead; otherwise check the gateway and VPN.",
                    "guidance")

        return {
            "ok": True,
            "status": "issues_found" if any(i["severity"] in {"critical", "warning"} for i in issues) else "healthy",
            "captured_at": snap.get("captured_at"),
            "reading_kind": "measured",
            "read_only": True,
            "issues": issues,
            "issue_count": len(issues),
            "probe": probe,
            "snapshot": snap,
            "privacy_note": PRIVACY_NOTE,
        }

    # -- previewed, confirmed, reversible changes ----------------------
    def preview_change(self, kind: str, **params: Any) -> Dict[str, Any]:
        kind = str(kind or "").strip().lower()
        snap = self.snapshot()
        adapters = {a["name"].casefold(): a for a in snap.get("adapters") or []}
        wifi = snap.get("wifi") or {}
        wifi_ifaces = wifi.get("interfaces") or []
        saved_profiles = [str(name) for name in wifi.get("saved_profiles") or []]
        proxy = snap.get("proxy") or {}
        change_id = "chg-" + uuid.uuid4().hex[:10]
        requires_admin = False
        reversible = True
        undo: Optional[Dict[str, Any]] = None
        preview: Dict[str, Any] = {}
        summary = ""

        if kind in {"adapter_enable", "adapter_disable"}:
            name = str(params.get("adapter") or params.get("name") or "").strip()
            if not name:
                return {"ok": False, "status": "invalid", "error": "An adapter name is required."}
            adapter = adapters.get(name.casefold())
            if adapter is None:
                return {"ok": False, "status": "not_found",
                        "error": f"No network adapter named '{name}' was found.",
                        "available_adapters": [a["name"] for a in snap.get("adapters") or []]}
            enable = kind == "adapter_enable"
            before = {"adapter": adapter["name"], "status": adapter.get("status"),
                      "admin_status": adapter.get("admin_status")}
            after = dict(before)
            after["status"] = "Up (requested)" if enable else "Disabled (requested)"
            after["admin_status"] = "Up" if enable else "Disabled"
            requires_admin = True
            undo = {"kind": "adapter_disable" if enable else "adapter_enable",
                    "params": {"adapter": adapter["name"]}}
            summary = f"{'Enable' if enable else 'Disable'} network adapter '{adapter['name']}'"
            preview = {"before": before, "after": after}
            params = {"adapter": adapter["name"]}
        elif kind == "wifi_connect":
            ssid = str(params.get("ssid") or "").strip()
            if not ssid:
                return {"ok": False, "status": "invalid", "error": "Choose a saved Wi-Fi network (ssid) to connect to."}
            if re.search(r"[\r\n]", ssid):
                return {"ok": False, "status": "invalid", "error": "The SSID contains invalid characters."}
            if ssid.casefold() not in {p.casefold() for p in saved_profiles}:
                return {"ok": False, "status": "not_saved_profile",
                        "error": (f"'{ssid}' is not one of your saved Wi-Fi profiles. Talven only "
                                  "connects to known, user-selected saved profiles and never asks "
                                  "for or stores Wi-Fi passwords."),
                        "saved_profiles": saved_profiles}
            interface = str(params.get("interface") or "").strip()
            current_ssid = next((str(item.get("ssid") or "") for item in wifi_ifaces
                                 if str(item.get("state") or "").casefold() == "connected"), "")
            before = {"ssid": current_ssid or None, "interface": interface or None,
                      "connected": bool(current_ssid)}
            after = {"ssid": ssid, "interface": interface or None, "connected": True}
            if current_ssid and current_ssid.casefold() == ssid.casefold():
                return {"ok": False, "status": "no_change",
                        "error": f"Already connected to '{ssid}'."}
            if current_ssid and current_ssid.casefold() in {p.casefold() for p in saved_profiles}:
                undo = {"kind": "wifi_connect", "params": {"ssid": current_ssid, **({"interface": interface} if interface else {})}}
            else:
                undo = {"kind": "wifi_disconnect", "params": {**({"interface": interface} if interface else {})}}
            summary = f"Connect Wi-Fi to saved profile '{ssid}'"
            preview = {"before": before, "after": after,
                       "credential_handling": "Uses the saved Windows profile; no password is read or shown."}
            params = {"ssid": ssid, **({"interface": interface} if interface else {})}
        elif kind == "wifi_disconnect":
            interface = str(params.get("interface") or "").strip()
            current_ssid = next((str(item.get("ssid") or "") for item in wifi_ifaces
                                 if str(item.get("state") or "").casefold() == "connected"), "")
            if not current_ssid:
                return {"ok": False, "status": "no_change", "error": "No Wi-Fi network is currently connected."}
            before = {"ssid": current_ssid, "interface": interface or None, "connected": True}
            after = {"ssid": None, "interface": interface or None, "connected": False}
            if current_ssid.casefold() in {p.casefold() for p in saved_profiles}:
                undo = {"kind": "wifi_connect", "params": {"ssid": current_ssid, **({"interface": interface} if interface else {})}}
            else:
                reversible = False
                undo = None
            summary = f"Disconnect Wi-Fi from '{current_ssid}'"
            preview = {"before": before, "after": after}
            params = {**({"interface": interface} if interface else {})}
        elif kind == "dns_set":
            interface = str(params.get("interface") or params.get("adapter") or "").strip()
            servers_raw = params.get("servers")
            if servers_raw is None:
                servers_raw = params.get("server") or []
            servers = [str(item).strip() for item in (servers_raw if isinstance(servers_raw, (list, tuple)) else [servers_raw]) if str(item).strip()]
            if not interface:
                return {"ok": False, "status": "invalid", "error": "An interface name is required."}
            adapter = adapters.get(interface.casefold())
            if adapter is None:
                return {"ok": False, "status": "not_found", "error": f"No adapter named '{interface}' was found."}
            validated_servers: List[str] = []
            for server in servers:
                try:
                    validated_servers.append(str(ipaddress.ip_address(server)))
                except ValueError:
                    return {"ok": False, "status": "invalid", "error": f"'{server}' is not a valid IP address."}
                if len(validated_servers) > 4:
                    return {"ok": False, "status": "invalid", "error": "At most 4 DNS servers can be configured."}
            before_servers = list(adapter.get("dns_servers") or [])
            before = {"interface": adapter["name"], "dns_servers": before_servers}
            after = {"interface": adapter["name"], "dns_servers": validated_servers,
                     "mode": "DHCP/automatic" if not validated_servers else "static"}
            requires_admin = True
            undo = {"kind": "dns_set", "params": {"interface": adapter["name"], "servers": before_servers}}
            summary = (f"Set DNS servers on '{adapter['name']}' to {', '.join(validated_servers)}"
                       if validated_servers else f"Reset DNS on '{adapter['name']}' to automatic")
            preview = {"before": before, "after": after}
            params = {"interface": adapter["name"], "servers": validated_servers}
        elif kind == "proxy_set":
            enabled = bool(params.get("enabled", False))
            server = str(params.get("server") or "").strip()
            if enabled and not re.match(r"^(?:https?=)?[A-Za-z0-9_.\-\[\]:]+(?:;\s*[a-z]+=https?://[A-Za-z0-9_.\-\[\]:]+)*$", server):
                return {"ok": False, "status": "invalid",
                        "error": "Proxy server must look like 'host:port' or 'http=host:port;https=host:port'."}
            bypass = str(params.get("bypass") or "").strip()
            before = {"enabled": bool(proxy.get("system_proxy_enabled")),
                      "server": proxy.get("system_proxy_server") or "",
                      "bypass": proxy.get("system_proxy_bypass") or ""}
            after = {"enabled": enabled, "server": server if enabled else "", "bypass": bypass if enabled else ""}
            undo = {"kind": "proxy_set", "params": {"enabled": before["enabled"], "server": before["server"], "bypass": before["bypass"]}}
            summary = (f"Enable system proxy '{server}'" if enabled else "Disable the system proxy")
            preview = {"before": before, "after": after,
                       "scope": "Current user (HKCU Internet Settings); environment proxy variables are not modified."}
            params = {"enabled": enabled, "server": server if enabled else "", "bypass": bypass if enabled else ""}
        else:
            return {"ok": False, "status": "unsupported",
                    "error": "Supported changes: adapter_enable, adapter_disable, wifi_connect, wifi_disconnect, dns_set, proxy_set."}

        record = {
            "ok": True, "status": "preview", "change": True, "read_only": False,
            "executed": False, "requires_confirmation": True, "change_id": change_id,
            "kind": kind, "params": params, "summary": summary,
            "requires_admin": bool(requires_admin), "reversible": bool(reversible and undo is not None),
            "undo": undo, "preview": preview,
            "message": f"Preview only: {summary}. Nothing has changed yet. Confirm to apply.",
            "created_at": _now_iso(),
        }
        self._previews[change_id] = record
        self._audit("preview_change", summary, kind=kind)
        return {**record, "preview": preview}

    def confirm_change(self, change_id: str, *, confirmed: bool = False,
                       allow_admin: bool = False) -> Dict[str, Any]:
        record = self._previews.get(str(change_id or ""))
        if record is None:
            return {"ok": False, "status": "not_found",
                    "error": "That change preview has expired or was already applied."}
        if not confirmed:
            self._audit("confirm_change_denied", record.get("summary", ""), kind=record.get("kind"))
            return {"ok": False, "status": "needs_confirmation", "change": True,
                    "executed": False, "requires_confirmation": True,
                    "change_id": record["change_id"], "kind": record["kind"],
                    "preview": record.get("preview"), "summary": record.get("summary"),
                    "message": ("No confirmation was given. Nothing changed. "
                                + str(record.get("summary") or ""))}
        if record.get("requires_admin") and not self._is_admin():
            self._audit("confirm_change_needs_elevation", record.get("summary", ""), kind=record.get("kind"))
            return {"ok": False, "status": "needs_elevation", "change": True,
                    "executed": False, "requires_admin": True,
                    "change_id": record["change_id"], "kind": record["kind"],
                    "error": ("This network change needs administrator privileges. Talven will not "
                              "bypass UAC or elevate silently. Run Talven as administrator yourself "
                              "after reviewing the preview, then confirm again.")}
        self._previews.pop(record["change_id"], None)
        result = self._execute_change(record["kind"], dict(record.get("params") or {}),
                                      before=dict((record.get("preview") or {}).get("before") or {}))
        entry = {
            "id": record["change_id"], "kind": record["kind"],
            "summary": record.get("summary"), "applied_at": _now_iso(),
            "result": result, "undo": record.get("undo"), "undone": False,
            "reversible": bool(record.get("reversible")),
        }
        if result.get("ok"):
            self._history.append(entry)
            self._audit("change_applied", str(record.get("summary") or ""), kind=record["kind"],
                        change_id=record["change_id"])
            return {**entry, "ok": True, "status": "changed", "change": True, "executed": True,
                    "verified": result.get("verified"), "verification": result.get("verification"),
                    "message": f"Applied: {record.get('summary')}. " + str(result.get("verification") or "")}
        self._audit("change_failed", f"{record.get('summary')}: {result.get('error')}",
                    kind=record["kind"], change_id=record["change_id"])
        return {"ok": False, "status": "failed", "change": True, "executed": False,
                "change_id": record["change_id"], "kind": record["kind"],
                "error": str(result.get("error") or "The network change failed."),
                "output": result.get("output", ""), "verification": result.get("verification")}

    def _execute_change(self, kind: str, params: Dict[str, Any], *,
                        before: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        before = before or {}
        if self._change_runner is not None:
            try:
                result = self._change_runner(kind, params, before) or {}
            except Exception as exc:
                return {"ok": False, "error": str(exc)}
            if not isinstance(result, dict):
                return {"ok": False, "error": "Change runner returned an invalid result."}
            if result.get("ok") and "verified" not in result:
                verification = self._verify_change(kind, params, before)
                result["verified"] = verification.get("verified")
                result["verification"] = verification.get("detail")
            return result
        if kind in {"adapter_enable", "adapter_disable"}:
            cmdlet = "Enable-NetAdapter" if kind == "adapter_enable" else "Disable-NetAdapter"
            script = f"{cmdlet} -Name {_ps_literal(params['adapter'])} -Confirm:$false"
            output = self._run_ps(script, timeout=25.0)
        elif kind == "wifi_connect":
            args = ["netsh", "wlan", "connect", f"name={params['ssid']}"]
            if params.get("interface"):
                args.append(f"interface={params['interface']}")
            output = self._command_runner(args, 20.0)
        elif kind == "wifi_disconnect":
            args = ["netsh", "wlan", "disconnect"]
            if params.get("interface"):
                args.append(f"interface={params['interface']}")
            output = self._command_runner(args, 15.0)
        elif kind == "dns_set":
            servers = list(params.get("servers") or [])
            if servers:
                quoted = ",".join(_ps_literal(s) for s in servers)
                script = (f"Set-DnsClientServerAddress -InterfaceAlias {_ps_literal(params['interface'])} "
                          f"-ServerAddresses @({quoted})")
            else:
                script = (f"Set-DnsClientServerAddress -InterfaceAlias {_ps_literal(params['interface'])} "
                          "-ResetServerAddresses")
            output = self._run_ps(script, timeout=20.0)
        elif kind == "proxy_set":
            output = self._set_user_proxy(bool(params.get("enabled")), str(params.get("server") or ""),
                                          str(params.get("bypass") or ""))
        else:
            return {"ok": False, "error": f"Unsupported change kind: {kind}"}
        ok = bool(output.get("ok")) and output.get("returncode", 0) in (0, None)
        text = strip_secrets((output.get("stdout") or "") + "\n" + (output.get("stderr") or "")).strip()
        if not ok:
            return {"ok": False, "error": text or "The network command failed.",
                    "output": text[-800:]}
        verification = self._verify_change(kind, params, before)
        return {"ok": True, "output": text[-800:], "verified": verification.get("verified"),
                "verification": verification.get("detail")}

    def _run_ps(self, script: str, timeout: float = 20.0) -> Dict[str, Any]:
        shell = shutil.which("powershell") or shutil.which("pwsh")
        if not shell:
            return {"ok": False, "error": "PowerShell is not available."}
        encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
        try:
            proc = subprocess.run(
                [shell, "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                capture_output=True, text=True, timeout=timeout, encoding="utf-8",
                errors="replace", creationflags=_no_window(),
            )
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": proc.returncode == 0, "returncode": proc.returncode,
                "stdout": proc.stdout or "", "stderr": proc.stderr or "",
                "error": "" if proc.returncode == 0 else strip_secrets(proc.stderr or proc.stdout or "")}

    @staticmethod
    def _set_user_proxy(enabled: bool, server: str, bypass: str) -> Dict[str, Any]:
        if sys.platform != "win32":
            return {"ok": False, "error": "System proxy changes are Windows-only."}
        try:
            import winreg
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
                0, winreg.KEY_SET_VALUE,
            ) as key:
                winreg.SetValueEx(key, "ProxyEnable", 0, winreg.REG_DWORD, 1 if enabled else 0)
                if server:
                    winreg.SetValueEx(key, "ProxyServer", 0, winreg.REG_SZ, server)
                if bypass:
                    winreg.SetValueEx(key, "ProxyOverride", 0, winreg.REG_SZ, bypass)
            return {"ok": True, "returncode": 0, "stdout": "Proxy settings updated.", "stderr": ""}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def _verify_change(self, kind: str, params: Dict[str, Any],
                       before: Dict[str, Any]) -> Dict[str, Any]:
        """Re-read live state after a change. Unknown stays unknown."""
        try:
            snap = self.snapshot()
        except Exception as exc:
            return {"verified": None, "detail": f"Verification could not re-read state: {exc}"}
        if kind in {"adapter_enable", "adapter_disable"}:
            adapter = next((a for a in snap.get("adapters") or []
                            if a["name"].casefold() == str(params.get("adapter", "")).casefold()), None)
            if adapter is None:
                return {"verified": None, "detail": "Adapter was not found when re-reading state."}
            expect_up = kind == "adapter_enable"
            actual_up = str(adapter.get("status", "")).casefold() == "up"
            ok = actual_up == expect_up
            return {"verified": ok,
                    "detail": f"Re-read adapter state: {adapter.get('status')}."}
        if kind == "wifi_connect":
            connected = next((str(i.get("ssid") or "") for i in (snap.get("wifi") or {}).get("interfaces") or []
                              if str(i.get("state") or "").casefold() == "connected"), "")
            ok = connected.casefold() == str(params.get("ssid", "")).casefold()
            return {"verified": ok,
                    "detail": f"Re-read Wi-Fi state: connected to '{connected or 'none'}'."}
        if kind == "wifi_disconnect":
            connected = next((str(i.get("ssid") or "") for i in (snap.get("wifi") or {}).get("interfaces") or []
                              if str(i.get("state") or "").casefold() == "connected"), "")
            return {"verified": not bool(connected),
                    "detail": f"Re-read Wi-Fi state: connected to '{connected or 'none'}'."}
        if kind == "dns_set":
            adapter = next((a for a in snap.get("adapters") or []
                            if a["name"].casefold() == str(params.get("interface", "")).casefold()), None)
            if adapter is None:
                return {"verified": None, "detail": "Adapter was not found when re-reading DNS state."}
            expected = sorted(str(s) for s in params.get("servers") or [])
            actual = sorted(str(s) for s in adapter.get("dns_servers") or [])
            return {"verified": actual == expected,
                    "detail": f"Re-read DNS servers: {', '.join(actual) if actual else 'automatic/none reported'}."}
        if kind == "proxy_set":
            proxy = snap.get("proxy") or {}
            enabled_ok = bool(proxy.get("system_proxy_enabled")) == bool(params.get("enabled"))
            server_ok = (not params.get("enabled")) or (str(proxy.get("system_proxy_server") or "") == str(params.get("server") or ""))
            return {"verified": enabled_ok and server_ok,
                    "detail": f"Re-read proxy state: enabled={proxy.get('system_proxy_enabled')}, server='{proxy.get('system_proxy_server') or ''}'."}
        return {"verified": None, "detail": "No verification rule exists for this change kind."}

    def history(self) -> List[Dict[str, Any]]:
        return [dict(item) for item in self._history]

    def undo_change(self, change_id: str, *, confirmed: bool = False,
                    allow_admin: bool = False) -> Dict[str, Any]:
        change = next((item for item in self._history if item["id"] == str(change_id)), None)
        if change is None:
            return {"ok": False, "status": "not_found", "error": "No applied network change has that id."}
        if change.get("undone"):
            return {"ok": False, "status": "already_undone", "error": "This change was already undone."}
        undo = change.get("undo")
        if not isinstance(undo, dict):
            return {"ok": False, "status": "not_reversible",
                    "error": "Talven cannot safely reverse this change automatically; undo it manually in Windows Settings."}
        undo_preview = {
            "change_id": change["id"], "undo_kind": undo.get("kind"), "undo_params": undo.get("params"),
            "before": (change.get("result") or {}).get("verification"),
            "summary": f"Undo '{change.get('summary')}' by running {undo.get('kind')} with {undo.get('params')}",
            "reversible": True,
        }
        if not confirmed:
            return {"ok": False, "status": "needs_confirmation", "change": True,
                    "executed": False, "requires_confirmation": True, **undo_preview,
                    "message": "Undo preview only. Confirm to reverse this network change."}
        requires_admin = str(undo.get("kind")) in {"adapter_enable", "adapter_disable", "dns_set"}
        if requires_admin and not self._is_admin():
            return {"ok": False, "status": "needs_elevation", "change": True, "executed": False,
                    "requires_admin": True, **undo_preview,
                    "error": "Reversing this change needs administrator privileges; Talven will not elevate silently."}
        result = self._execute_change(str(undo.get("kind")), dict(undo.get("params") or {}),
                                      before={})
        if result.get("ok"):
            change["undone"] = True
            change["undone_at"] = _now_iso()
            self._audit("undo_change", str(change.get("summary") or ""),
                        change_id=change["id"])
            return {"ok": True, "status": "undone", "change": True, "executed": True,
                    **undo_preview, "verification": result.get("verification"),
                    "message": f"Undid: {change.get('summary')}."}
        return {"ok": False, "status": "failed", "change": True, "executed": False,
                **undo_preview, "error": str(result.get("error") or "Undo failed.")}

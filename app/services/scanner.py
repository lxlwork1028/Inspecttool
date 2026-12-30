"""Concurrent subnet and IP range scanner for data-center devices."""

from __future__ import annotations

import ipaddress
import re
import socket
import ssl
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

import httpx

# IPMI v1.5 / RMCP ASF Presence Ping packet (RFC / IPMI 2.0 spec §13.2.3)
_RMCP_PRESENCE_PING = bytes.fromhex(
    "0600ff06"  # RMCP header: version 1.0, reserved 0, seq 0xFF, class ASF (0x06)
    "000011be"  # ASF IANA Enterprise Number (4542)
    "80"        # Message Type: Presence Ping
    "00"        # Message Tag
    "00"        # Reserved
    "00"        # Data Length
)

MAX_SCAN_HOSTS = 1024


def expand_targets(target: str) -> list[str]:
    """Parse CIDR (192.168.1.0/24), single IP, comma-separated, or IP range (10.0.0.1-10.0.0.50)."""
    raw = (target or "").strip()
    if not raw:
        raise ValueError("请输入网段或 IP 范围")

    ips: list[str] = []
    seen: set[str] = set()

    def _add(ip_str: str) -> None:
        if ip_str not in seen:
            seen.add(ip_str)
            ips.append(ip_str)
            if len(ips) > MAX_SCAN_HOSTS:
                raise ValueError(f"单次扫描最多支持 {MAX_SCAN_HOSTS} 个 IP，请缩小网段范围")

    parts = [p.strip() for p in re.split(r"[,;\n]+", raw) if p.strip()]
    for part in parts:
        if "/" in part:
            net = ipaddress.ip_network(part, strict=False)
            if net.num_addresses > MAX_SCAN_HOSTS + 2:
                raise ValueError(f"网段 {part} 包含 {net.num_addresses} 个地址，超过单次扫描上限 {MAX_SCAN_HOSTS}")
            hosts = list(net.hosts()) if net.num_addresses > 2 else list(net)
            for host in hosts:
                _add(str(host))
        elif "-" in part:
            left, right = [x.strip() for x in part.split("-", 1)]
            start_ip = ipaddress.ip_address(left)
            if "." in right or ":" in right:
                end_ip = ipaddress.ip_address(right)
            else:
                # Shorthand like 192.168.1.1-50
                prefix = left.rsplit(".", 1)[0]
                end_ip = ipaddress.ip_address(f"{prefix}.{int(right)}")
            if start_ip.version != end_ip.version or int(end_ip) < int(start_ip):
                raise ValueError(f"无效的 IP 范围：{part}")
            count = int(end_ip) - int(start_ip) + 1
            if count > MAX_SCAN_HOSTS:
                raise ValueError(f"IP 范围 {part} 包含 {count} 个地址，超过单次上限 {MAX_SCAN_HOSTS}")
            for i in range(count):
                _add(str(ipaddress.ip_address(int(start_ip) + i)))
        else:
            _add(str(ipaddress.ip_address(part)))

    return ips


def _check_tcp_port(ip: str, port: int, timeout: float) -> bool:
    sock = socket.socket(socket.AF_INET if ":" not in ip else socket.AF_INET6, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        return sock.connect_ex((ip, port)) == 0
    except OSError:
        return False
    finally:
        sock.close()


def _probe_ssh_banner(ip: str, port: int, timeout: float) -> str:
    sock = socket.socket(socket.AF_INET if ":" not in ip else socket.AF_INET6, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect((ip, port))
        data = sock.recv(256)
        return data.decode("utf-8", errors="replace").strip().splitlines()[0][:120] if data else ""
    except OSError:
        return ""
    finally:
        sock.close()


def _probe_ipmi_rmcp(ip: str, timeout: float) -> bool:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    try:
        sock.sendto(_RMCP_PRESENCE_PING, (ip, 623))
        data, _ = sock.recvfrom(1024)
        # Valid RMCP ASF Presence Pong starts with 0x06 0x00 0xff 0x06
        return len(data) >= 12 and data[0] == 0x06 and data[3] == 0x06
    except OSError:
        return False
    finally:
        sock.close()


def _probe_redfish(ip: str, port: int, timeout: float) -> dict[str, Any]:
    info: dict[str, Any] = {"supported": False, "product": "", "vendor_hint": "", "uuid": ""}
    url_host = f"[{ip}]" if ":" in ip and not ip.startswith("[") else ip
    try:
        with httpx.Client(verify=False, timeout=timeout, follow_redirects=False) as client:
            resp = client.get(f"https://{url_host}:{port}/redfish/v1/")
            if resp.status_code == 200:
                payload = resp.json()
                if isinstance(payload, dict) and ("RedfishVersion" in payload or "@odata.id" in payload):
                    info["supported"] = True
                    info["product"] = str(payload.get("Product", "") or payload.get("Name", "")).strip()
                    info["uuid"] = str(payload.get("UUID", "")).strip()
                    oem = payload.get("Oem", {})
                    if isinstance(oem, dict) and oem:
                        info["vendor_hint"] = _detect_vendor_from_text(" ".join([info["product"], *oem.keys()]))
                    else:
                        info["vendor_hint"] = _detect_vendor_from_text(info["product"])
    except (httpx.HTTPError, ValueError, ssl.SSLError, OSError):
        pass
    return info


def _detect_vendor_from_text(text: str) -> str:
    low = (text or "").lower()
    if any(k in low for k in ("dell", "idrac", "poweredge", "emc", "unity", "powerstore")):
        return "Dell"
    if any(k in low for k in ("hpe", "ilo", "proliant", "hewlett")):
        return "HPE"
    if any(k in low for k in ("huawei", "ibmc", "xfusion", "fusionserver", "oceanstor", "vrp")):
        return "华为/超聚变"
    if any(k in low for k in ("inspur", "ieit", "nf5", "m5", "m6", "as5", "k1")):
        return "浪潮"
    if any(k in low for k in ("h3c", "hdm", "uniserver", "comware")):
        return "H3C"
    if any(k in low for k in ("lenovo", "xclarity", "thinksystem", "xcc")):
        return "联想"
    if any(k in low for k in ("cisco", "nx-os", "ios", "catalyst", "nexus")):
        return "Cisco"
    if any(k in low for k in ("brocade", "connectrix", "fabric os", "fos")):
        return "Brocade"
    if any(k in low for k in ("ruijie", "rgos")):
        return "锐捷"
    return "通用"


def _guess_device_type(open_ports: list[int], redfish_info: dict[str, Any], ssh_banner: str) -> str:
    text = f"{redfish_info.get('product', '')} {ssh_banner}".lower()
    if any(k in text for k in ("oceanstor", "powerstore", "unity", "storage", "nas", "san", "as5")):
        return "storage"
    if any(k in text for k in ("comware", "vrp", "cisco", "ios", "nx-os", "rgos", "ruijie", "brocade", "connectrix", "fabric os", "switch", "catalyst", "nexus")):
        return "switch"
    if redfish_info.get("supported") or 623 in open_ports:
        return "server"
    if 22 in open_ports and not (443 in open_ports or 80 in open_ports):
        return "switch" if any(k in text for k in ("dropbear", "cisco", "huawei", "h3c", "ruijie")) else "server"
    return "other"


def _resolve_hostname(ip: str, timeout: float = 1.0) -> str:
    """Reverse DNS lookup with strict timeout so slow PTR records never stall scans (L15)."""
    holder: dict[str, str] = {}

    def _lookup() -> None:
        try:
            name, _, _ = socket.gethostbyaddr(ip)
            holder["name"] = name
        except OSError:
            pass

    t = threading.Thread(target=_lookup, daemon=True)
    t.start()
    t.join(timeout=timeout)
    return holder.get("name", "")


def scan_single_host(
    ip: str,
    tcp_ports: list[int],
    probe_ipmi: bool,
    probe_redfish: bool,
    probe_ssh_banner: bool,
    timeout: float,
) -> dict[str, Any] | None:
    open_ports: list[int] = []
    for port in tcp_ports:
        if 1 <= port <= 65535 and _check_tcp_port(ip, port, timeout):
            open_ports.append(port)

    ipmi_ok = _probe_ipmi_rmcp(ip, timeout) if probe_ipmi else False
    if ipmi_ok and 623 not in open_ports:
        open_ports.append(623)

    if not open_ports:
        return None

    ssh_banner = ""
    if probe_ssh_banner and 22 in open_ports:
        ssh_banner = _probe_ssh_banner(ip, 22, min(timeout + 0.5, 2.0))

    redfish_info = {"supported": False, "product": "", "vendor_hint": "", "uuid": ""}
    if probe_redfish and 443 in open_ports:
        redfish_info = _probe_redfish(ip, 443, min(timeout + 1.0, 2.5))

    vendor_guess = redfish_info.get("vendor_hint") or _detect_vendor_from_text(ssh_banner)
    device_type = _guess_device_type(open_ports, redfish_info, ssh_banner)
    protocols: list[str] = []
    if device_type in {"storage", "switch", "virtualization"}:
        if 22 in open_ports:
            protocols.append("ssh")
        if redfish_info.get("supported"):
            protocols.append("redfish")
        if ipmi_ok:
            protocols.append("ipmi")
    else:
        if redfish_info.get("supported"):
            protocols.append("redfish")
        if ipmi_ok:
            protocols.append("ipmi")
        if 22 in open_ports:
            protocols.append("ssh")

    return {
        "ip": ip,
        "hostname": _resolve_hostname(ip) if len(open_ports) > 0 else "",
        "open_ports": sorted(open_ports),
        "ipmi_detected": ipmi_ok,
        "redfish_detected": redfish_info["supported"],
        "redfish_product": redfish_info["product"],
        "ssh_banner": ssh_banner,
        "guessed_vendor": vendor_guess,
        "guessed_device_type": device_type,
        "suggested_protocols": protocols or ["ssh"],
    }


def scan_network(
    target: str,
    tcp_ports: list[int] | None = None,
    probe_ipmi: bool = True,
    probe_redfish: bool = True,
    probe_ssh_banner: bool = True,
    timeout: float = 1.0,
    concurrency: int = 64,
) -> dict[str, Any]:
    ips = expand_targets(target)
    ports = tcp_ports or [22, 443, 80, 161]
    workers = max(1, min(concurrency, len(ips), 200))

    found: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [
            pool.submit(
                scan_single_host,
                ip,
                ports,
                probe_ipmi,
                probe_redfish,
                probe_ssh_banner,
                timeout,
            )
            for ip in ips
        ]
        for fut in as_completed(futures):
            try:
                res = fut.result()
                if res:
                    found.append(res)
            except Exception:
                continue

    found.sort(key=lambda x: ipaddress.ip_address(x["ip"]))
    return {
        "target": target,
        "scanned_count": len(ips),
        "found_count": len(found),
        "hosts": found,
    }

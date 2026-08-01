#!/usr/bin/env python3
"""Find webOS TVs on the local network. Prints JSON to stdout.

This runs as a subprocess under the *system* Python, not inside Decky. Decky
executes plugins in a frozen PyInstaller sandbox with a trimmed stdlib -- it has
no `xml`, and other modules are unreliable -- so anything needing more than the
bare essentials belongs out here where the full standard library exists.

Output: {"ok": true, "tvs": [{"ip": ..., "name": ..., "mac": ...}, ...]}
"""

import asyncio
import ipaddress
import json
import re
import socket
import subprocess
import sys
import time
import urllib.request

SSAP_PORT = 3001
SSDP_ADDR = ("239.255.255.250", 1900)


def local_networks():
    """Local IPv4 networks worth sweeping, clamped to /24."""
    nets = []
    try:
        out = subprocess.run(
            ["ip", "-4", "-o", "addr", "show", "scope", "global"],
            capture_output=True, text=True, timeout=5,
        ).stdout
    except Exception:
        return nets

    for match in re.finditer(r"inet\s+(\d+\.\d+\.\d+\.\d+)/(\d+)", out):
        addr, prefix = match.group(1), int(match.group(2))
        # A /16 would mean 65k connections for no practical gain.
        prefix = max(prefix, 24)
        try:
            net = ipaddress.ip_network(f"{addr}/{prefix}", strict=False)
            if net not in nets:
                nets.append(net)
        except ValueError:
            continue
    return nets


async def port_open(ip, port, timeout):
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(ip, port), timeout)
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass
        return True
    except Exception:
        return False


async def sweep():
    targets = []
    for net in local_networks():
        targets.extend(str(h) for h in net.hosts())
    if not targets:
        return []

    sem = asyncio.Semaphore(256)

    async def check(ip):
        async with sem:
            return ip if await port_open(ip, SSAP_PORT, 1.5) else None

    return [ip for ip in await asyncio.gather(*(check(t) for t in targets)) if ip]


def ssdp_probe(timeout=3.0):
    """Blocking SSDP M-SEARCH. Returns {ip: location_url}."""
    found = {}
    targets = [
        "urn:schemas-upnp-org:device:MediaRenderer:1",
        "urn:lge-com:service:webos-second-screen:1",
    ]
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.settimeout(0.5)
    try:
        for st in targets:
            msg = (
                "M-SEARCH * HTTP/1.1\r\n"
                f"HOST: {SSDP_ADDR[0]}:{SSDP_ADDR[1]}\r\n"
                'MAN: "ssdp:discover"\r\n'
                "MX: 2\r\n"
                f"ST: {st}\r\n\r\n"
            )
            try:
                sock.sendto(msg.encode(), SSDP_ADDR)
            except Exception:
                continue

        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                data, addr = sock.recvfrom(2048)
            except socket.timeout:
                continue
            except Exception:
                break
            location = re.search(r"(?im)^LOCATION:\s*(\S+)", data.decode(errors="replace"))
            if location:
                found.setdefault(addr[0], location.group(1))
    finally:
        sock.close()
    return found


def friendly_name(location):
    """friendlyName from a UPnP description. Regex, not a parser -- we want one
    field out of a small document and no dependency on `xml`."""
    try:
        with urllib.request.urlopen(location, timeout=3) as resp:
            body = resp.read().decode(errors="replace")
    except Exception:
        return ""
    match = re.search(r"<friendlyName>\s*(.*?)\s*</friendlyName>", body, re.S | re.I)
    if not match:
        match = re.search(r"<modelName>\s*(.*?)\s*</modelName>", body, re.S | re.I)
    return match.group(1).strip() if match else ""


def mac_for(ip):
    try:
        out = subprocess.run(
            ["ip", "neigh", "show", ip], capture_output=True, text=True, timeout=5
        ).stdout
        match = re.search(r"lladdr\s+([0-9a-fA-F:]{17})", out)
        return match.group(1).lower() if match else ""
    except Exception:
        return ""


async def main():
    loop = asyncio.get_event_loop()
    ssdp, hosts = await asyncio.gather(
        loop.run_in_executor(None, ssdp_probe, 3.0),
        sweep(),
    )

    candidates = set(hosts)
    # An SSDP responder still has to prove it actually speaks SSAP.
    for ip in ssdp:
        if ip not in candidates and await port_open(ip, SSAP_PORT, 1.5):
            candidates.add(ip)

    tvs = []
    for ip in sorted(candidates, key=lambda a: tuple(int(o) for o in a.split("."))):
        name = ""
        if ip in ssdp:
            name = await loop.run_in_executor(None, friendly_name, ssdp[ip])
        # Ensure the neighbour table is populated so the MAC lookup succeeds.
        await port_open(ip, SSAP_PORT, 1.0)
        tvs.append({"ip": ip, "name": name or f"webOS TV at {ip}", "mac": mac_for(ip)})

    return tvs


if __name__ == "__main__":
    try:
        print(json.dumps({"ok": True, "tvs": asyncio.run(main())}))
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc), "tvs": []}))
        sys.exit(1)

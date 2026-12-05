#!/usr/bin/env python3
"""Spectrum campaign.

Set a channel on the secondary BTS, scan the primary from Monitor → Tools →
Spectrum Analyzer, then check a best 20 MHz channel, a best 40 MHz channel,
and a best 80 MHz channel at 50+50 Mbps. Repeat for each secondary channel.
"""

from __future__ import annotations

import argparse
import json
import re
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.channel_connectivity import apply_commands
from traffic.operating_rate_table import uci_htmode_value
from utils.spectrum_campaign_report import write_spectrum_campaign_report

HT20_CHANNELS = [
    36, 40, 44, 48, 52, 56, 60, 64,
    100, 104, 108, 112, 116, 120, 124, 128,
    132, 136, 140, 144, 149, 153, 157, 161, 165,
]
HT40_PRIMARIES = [36, 44, 52, 60, 100, 108, 116, 124, 132, 140, 149, 157]
HT80_PRIMARIES = [36, 52, 100, 116, 132, 149]
LOSS_LIMIT_PCT = 1.0
OFFER_MBPS = 50
# India / UBR lab: DFS centres that need CAC before the link returns.
# UNII-2 / UNII-2e centres (52–144) need CAC before the link returns.
DFS_CHANNELS = set(range(52, 145))
NON_DFS_LINK_S = 45
DFS_LINK_S = 240
LINK_POLL_S = 5


def _log(message: str) -> None:
    print(f"[spectrum] {message}", flush=True)


def is_dfs_channel(channel: int | None) -> bool:
    return channel is not None and int(channel) in DFS_CHANNELS


def link_timeout_s(channel: int | None) -> int:
    return DFS_LINK_S if is_dfs_channel(channel) else NON_DFS_LINK_S


_SSH_OPTS = [
    "-T",
    "-o", "LogLevel=ERROR",
    "-o", "StrictHostKeyChecking=no",
    "-o", "UserKnownHostsFile=/dev/null",
    "-o", "ConnectTimeout=12",
]
_FORWARDS: dict[str, int] = {}
_FORWARD_PROCS: list[subprocess.Popen[str]] = []


def _open_jump(jump: str, jump_password: str, targets: dict[str, int]) -> None:
    """Forward each remote host:port to localhost. targets maps host to remote port."""
    for host, remote_port in targets.items():
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            local_port = int(sock.getsockname()[1])
        proc = subprocess.Popen(
            [
                "sshpass", "-p", jump_password, "ssh", "-N",
                "-o", "StrictHostKeyChecking=no",
                "-o", "UserKnownHostsFile=/dev/null",
                "-o", "ExitOnForwardFailure=yes",
                "-o", "ConnectTimeout=12",
                "-L", f"127.0.0.1:{local_port}:{host}:{remote_port}",
                jump,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        time.sleep(1.2)
        if proc.poll() is not None:
            err = proc.stderr.read()[:200] if proc.stderr else ""
            raise RuntimeError(f"jump to {host} failed: {err}")
        _FORWARDS[host] = local_port
        _FORWARD_PROCS.append(proc)
        _log(f"jump {jump} -> {host} on local port {local_port}")


def _close_jump() -> None:
    for proc in _FORWARD_PROCS:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
    _FORWARD_PROCS.clear()
    _FORWARDS.clear()


def _ssh(ip: str, user: str, password: str, command: str, timeout_s: int = 30) -> str:
    port = _FORWARDS.get(ip)
    target = "127.0.0.1" if port else ip
    cmd = ["sshpass", "-p", password, "ssh", *_SSH_OPTS]
    if port:
        cmd.extend(["-p", str(port)])
    cmd.extend([f"{user}@{target}", command])
    try:
        return subprocess.check_output(cmd, stderr=subprocess.STDOUT, text=True, timeout=timeout_s).strip()
    except subprocess.CalledProcessError as exc:
        output = (exc.output or "").strip()
        raise RuntimeError(f"SSH command failed on {ip}: {output[:300]}") from exc


def _patch_trex_jump(trex_host: str) -> None:
    """Point TRex SSH at the local forward. Jenkins runs do not use this."""
    port = _FORWARDS.get(trex_host)
    if not port:
        return
    import traffic.trex_runner as runner

    original_ssh = runner._build_ssh_command
    original_scp = runner._build_scp_command

    def _retarget(command: list[str], user: str, flag: str) -> list[str]:
        updated = list(command)
        tool = "ssh" if flag == "-p" else "scp"
        index = updated.index(tool)
        updated[index + 1:index + 1] = [flag, str(port)]
        for item_index, item in enumerate(updated):
            if item.startswith(f"{user}@{trex_host}"):
                updated[item_index] = item.replace(f"{user}@{trex_host}", f"{user}@127.0.0.1", 1)
        return updated

    def ssh_command(host: str, user: str, password: str, remote_script: str) -> list[str]:
        command = original_ssh(host, user, password, remote_script)
        if host == trex_host:
            return _retarget(command, user, "-p")
        return command

    def scp_command(host: str, user: str, password: str, local_path: str, remote_path: str) -> list[str]:
        command = original_scp(host, user, password, local_path, remote_path)
        if host == trex_host:
            return _retarget(command, user, "-P")
        return command

    runner._build_ssh_command = ssh_command
    runner._build_scp_command = scp_command


def _number(text: str) -> float | None:
    match = re.search(r"-?\d+(?:\.\d+)?", str(text or ""))
    if not match:
        return None
    try:
        return float(match.group(0))
    except ValueError:
        return None


def _uci(ip: str, user: str, password: str, key: str) -> str:
    raw = _ssh(ip, user, password, f"uci -q get {key}", timeout_s=20)
    lines = [line.strip() for line in raw.splitlines() if line.strip() and "uci " not in line]
    return lines[-1] if lines else ""


def _firmware(ip: str, user: str, password: str) -> str:
    try:
        raw = _ssh(ip, user, password, "cat /etc/version", timeout_s=20)
    except Exception:
        return "—"
    lines = [line.strip() for line in raw.splitlines() if line.strip() and not line.startswith("cat ")]
    return lines[-1] if lines else "—"


def _allowed_channels(ip: str, user: str, password: str) -> dict[str, list[int]] | None:
    from scripts.channel_connectivity import channels_for_bandwidth, parse_channels_json

    try:
        catalog = parse_channels_json(_ssh(ip, user, password, "cat /www/channels.json", timeout_s=20))
        country = _uci(ip, user, password, "wireless.wifi1.country") or "356"
        return {
            width: channels_for_bandwidth(catalog, country, width)
            for width in ("HT20", "HT40", "HT80")
        }
    except Exception as exc:
        _log(f"channel list on {ip} unavailable ({exc.__class__.__name__})")
        return None


def _radio(ip: str, user: str, password: str) -> dict[str, str]:
    return {
        "htmode": _uci(ip, user, password, "advwireless.ath1.htmode"),
        "channel": _uci(ip, user, password, "advwireless.ath1.channel"),
    }


def _operating(ip: str, user: str, password: str) -> dict:
    """Read iwconfig so the on-air channel is separate from the UCI setting."""
    from utils.parsers import parse_iwconfig_active_channel

    raw = _ssh(ip, user, password, "iwconfig ath1 2>/dev/null | head -n 3", timeout_s=20)
    parsed = parse_iwconfig_active_channel(raw)
    channel = None
    frequency = None
    match = re.match(r"(\d+)", parsed)
    if match:
        channel = int(match.group(1))
    freq_match = re.search(r"(\d+)\s*MHz", parsed)
    if freq_match:
        frequency = int(freq_match.group(1))
    text = " ".join(raw.split())
    _log(f"{ip} iwconfig {parsed or text or 'empty'}")
    return {"channel": channel, "frequency_mhz": frequency, "iwconfig": text}


def _apply(ip: str, user: str, password: str, bandwidth: str | None, channel: int) -> dict:
    command = apply_commands(1, bandwidth, channel)
    try:
        _ssh(ip, user, password, command, timeout_s=90)
    except Exception as exc:
        if "Invalid Channel" in str(exc):
            raise RuntimeError(f"{ip} rejected channel {channel}") from exc
        _log(f"{ip} apply closed the session ({exc.__class__.__name__})")
    deadline = time.monotonic() + 150
    last = {"channel": None, "frequency_mhz": None, "iwconfig": ""}
    while time.monotonic() < deadline:
        try:
            current = _uci(ip, user, password, "advwireless.ath1.channel")
            last = _operating(ip, user, password)
        except Exception:
            time.sleep(5)
            continue
        if current == str(int(channel)) and last.get("channel") == int(channel):
            _log(
                f"{ip} on air {channel} ({last.get('frequency_mhz')} MHz) "
                f"htmode {bandwidth or 'unchanged'}"
            )
            return last
        time.sleep(5)
    raise RuntimeError(
        f"{ip} configured {channel} but iwconfig is "
        f"{last.get('channel')} ({last.get('frequency_mhz')} MHz)"
    )


def _station_count(ip: str, user: str, password: str) -> int:
    raw = _ssh(
        ip,
        user,
        password,
        "wlanconfig ath1 list sta 2>/dev/null | awk 'NR>1 && $1 ~ /:/ {c++} END{print c+0}'",
        timeout_s=20,
    )
    numbers = [int(item) for item in re.findall(r"\d+", raw)]
    return numbers[-1] if numbers else 0


def _ping_ok(ip: str, user: str, password: str, peer: str) -> bool:
    """One ICMP from the radio to its peer. Used as the DFS link-ready check."""
    if not peer:
        return False
    try:
        raw = _ssh(
            ip,
            user,
            password,
            f"ping -c 1 -W 2 {peer} 2>/dev/null | tail -n 2",
            timeout_s=12,
        )
    except Exception:
        return False
    return "1 packets received" in raw or "1 received" in raw


def _require_link(ip: str, user: str, password: str, label: str) -> None:
    radio = _radio(ip, user, password)
    stations = _station_count(ip, user, password)
    if stations < 1:
        raise RuntimeError(
            f"{label} {ip} has no associated station "
            f"({radio['htmode'] or 'unknown'} channel {radio['channel'] or 'unknown'})"
        )
    _log(
        f"{label} {ip} link up, {stations} station, "
        f"{radio['htmode']} channel {radio['channel']}"
    )


def _wait_link(
    ip: str,
    user: str,
    password: str,
    *,
    expect: int | None = None,
    peer: str = "",
    timeout_s: int | None = None,
) -> dict:
    """Wait for the RF link after a channel change.

    Non-DFS channels usually come back quickly. DFS keeps polling every 5s for
    up to about 4 minutes. When a peer IP is set, readiness is a successful ping;
    otherwise a station association is enough.
    """
    wait_s = int(timeout_s if timeout_s is not None else link_timeout_s(expect))
    dfs = is_dfs_channel(expect)
    mode = "DFS ping" if dfs and peer else ("ping" if peer else "station")
    _log(f"{ip} link wait {wait_s}s ({mode}) every {LINK_POLL_S}s expect ch {expect}")
    deadline = time.monotonic() + wait_s
    last = {"channel": None, "frequency_mhz": None, "iwconfig": ""}
    while time.monotonic() < deadline:
        try:
            last = _operating(ip, user, password)
            if expect is not None and last.get("channel") not in (None, int(expect)):
                time.sleep(LINK_POLL_S)
                continue
            if peer:
                if _ping_ok(ip, user, password, peer):
                    _log(
                        f"{ip} ping ok to {peer} on {last.get('channel')} "
                        f"({last.get('frequency_mhz')} MHz)"
                    )
                    return last
            elif _station_count(ip, user, password) >= 1:
                if expect is not None and last.get("channel") != int(expect):
                    time.sleep(LINK_POLL_S)
                    continue
                _log(f"{ip} station associated on {last.get('channel')}")
                return last
        except Exception:
            pass
        time.sleep(LINK_POLL_S)
    detail = f"ping {peer}" if peer else "station association"
    raise RuntimeError(f"{ip} link did not return ({detail}, waited {wait_s}s)")


def _restore(ip: str, user: str, password: str, state: dict[str, str]) -> None:
    channel = state.get("channel") or ""
    if not channel.isdigit():
        return
    width = state.get("htmode") or None
    _log(f"restore {ip} to {width or 'current width'} channel {channel}")
    _apply(ip, user, password, width, int(channel))


def _header_index(headers: list[str], *needles: str) -> int | None:
    for index, header in enumerate(headers):
        text = header.lower()
        if all(needle in text for needle in needles):
            return index
    return None


def parse_scan_rows(headers: list[str], rows: list[list[str]]) -> list[dict]:
    """Turn a spectrum table into channel rows ranked later by SINR."""
    channel_idx = _header_index(headers, "channel")
    if channel_idx is None:
        channel_idx = 0
    freq_idx = _header_index(headers, "freq")
    avg_idx = _header_index(headers, "avg")
    rssi_idx = _header_index(headers, "rssi")
    util_idx = _header_index(headers, "util")
    sinr_idx = _header_index(headers, "sinr")
    parsed: list[dict] = []
    seen: set[int] = set()
    for row in rows:
        if channel_idx >= len(row):
            continue
        channel_no = _number(row[channel_idx])
        if channel_no is None:
            continue
        channel = int(channel_no)
        if not 1 <= channel <= 196 or channel in seen:
            continue
        seen.add(channel)
        frequency = _number(row[freq_idx]) if freq_idx is not None and freq_idx < len(row) else None
        power = _number(row[avg_idx]) if avg_idx is not None and avg_idx < len(row) else None
        rssi = _number(row[rssi_idx]) if rssi_idx is not None and rssi_idx < len(row) else None
        utility = _number(row[util_idx]) if util_idx is not None and util_idx < len(row) else None
        sinr = _number(row[sinr_idx]) if sinr_idx is not None and sinr_idx < len(row) else None
        if power is None:
            power = rssi
        parsed.append(
            {
                "channel": channel,
                "frequency": frequency if frequency is not None else 5000 + 5 * channel,
                "power_avg": power if power is not None else 0.0,
                "sinr": sinr if sinr is not None else -(power if power is not None else 0.0),
                "utility": utility if utility is not None else 0.0,
            }
        )
    return parsed


def _members(width: str, primary: int) -> list[int]:
    if width == "HT20":
        return [primary]
    if width == "HT40":
        return [primary, primary + 4]
    return [primary, primary + 4, primary + 8, primary + 12]


def best_channel_lists(
    rows: list[dict],
    *,
    allowed: dict[str, list[int]] | None = None,
    limit: int = 8,
) -> dict[str, list[dict]]:
    """Rank 20/40/80 MHz channels. Device lists win when the radio publishes them."""
    if allowed:
        by_channel = {int(row["channel"]): row for row in rows}
        lists: dict[str, list[dict]] = {}
        for width, channels in allowed.items():
            ranked = []
            for channel in channels:
                row = by_channel.get(int(channel))
                if row is None:
                    continue
                ranked.append(
                    {
                        "channel": int(channel),
                        "frequency": row["frequency"],
                        "sinr": round(float(row["sinr"]), 2),
                        "power_avg": round(float(row["power_avg"]), 2),
                        "utility": round(float(row.get("utility") or 0), 2),
                        "complete": True,
                    }
                )
            ranked.sort(key=lambda item: (item["utility"], item["power_avg"], -item["sinr"]))
            lists[width] = ranked[:limit]
        return lists
    by_channel = {int(row["channel"]): row for row in rows}
    lists: dict[str, list[dict]] = {}
    catalog = {"HT20": HT20_CHANNELS, "HT40": HT40_PRIMARIES, "HT80": HT80_PRIMARIES}
    for width, primaries in catalog.items():
        ranked: list[dict] = []
        for primary in primaries:
            members = _members(width, primary)
            present = [by_channel[item] for item in members if item in by_channel]
            if primary not in by_channel:
                continue
            sinr = min(float(item["sinr"]) for item in present)
            power = max(float(item["power_avg"]) for item in present)
            ranked.append(
                {
                    "channel": primary,
                    "frequency": by_channel[primary]["frequency"],
                    "sinr": round(sinr, 2),
                    "power_avg": round(power, 2),
                    "complete": len(present) == len(members),
                }
            )
        ranked.sort(key=lambda item: (item["complete"], item["sinr"], -item["power_avg"]), reverse=True)
        lists[width] = ranked[:limit]
    return lists


def _read_tables(page) -> dict[str, dict]:
    data = page.evaluate(
        """() => {
            const read = (sel) => {
                const tbl = document.querySelector(sel);
                if (!tbl) return { headers: [], rows: [] };
                const headers = Array.from(tbl.querySelectorAll('tr.cbi-section-table-titles th, tr.cbi-section-table-titles td'))
                    .map(el => (el.innerText || '').trim()).filter(Boolean);
                const rows = [];
                tbl.querySelectorAll('tr.cbi-section-table-row').forEach(tr => {
                    const cells = Array.from(tr.querySelectorAll('td'))
                        .map(td => (td.innerText || '').replace(/\\s+/g, ' ').trim());
                    if (!cells.length) return;
                    const joined = cells.join(' ').toLowerCase();
                    if (joined.includes('collecting data') || joined.includes('no entries')) return;
                    if (cells.length === 1 && !/\\d/.test(cells[0])) return;
                    rows.push(cells);
                });
                return { headers, rows };
            };
            const status = document.querySelector('#msg');
            const canvases = Array.from(document.querySelectorAll('canvas'))
                .map(canvas => {
                    try { return canvas.toDataURL('image/png'); } catch (err) { return ''; }
                })
                .filter(Boolean);
            return {
                status: status ? (status.innerText || '').trim() : '',
                channel: read('#channel-tbl'),
                interference: read('#intf-tbl'),
                survey: read('#advscan-list'),
                canvases: canvases,
            };
        }"""
    )
    return data


def _spectrum_url(current: str) -> str:
    marker = "/cgi-bin/luci/"
    if marker not in current:
        raise RuntimeError("LuCI login did not reach a session URL")
    head, rest = current.split(marker, 1)
    stok = rest.split("/", 1)[0] if rest.startswith(";stok=") else ""
    return f"{head}{marker}{stok}/admin/monitor/tools/spectrum"


class _Luci:
    def __init__(self, ip: str, user: str, password: str) -> None:
        self.ip = ip
        self.user = user
        self.password = password
        self.local_port = 0
        self._tunnel: subprocess.Popen[str] | None = None
        self._playwright = None
        self._browser = None
        self.page = None

    def open(self) -> None:
        _ssh(
            self.ip,
            self.user,
            self.password,
            "uci -q get luci.sauth >/dev/null || uci set luci.sauth=internal; "
            "uci set luci.sauth.sessiontime=1800; uci commit luci",
            timeout_s=30,
        )
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.local_port = int(sock.getsockname()[1])
        device_port = _FORWARDS.get(self.ip)
        device_host = "127.0.0.1" if device_port else self.ip
        tunnel_cmd = [
            "sshpass", "-p", self.password, "ssh", "-N",
            "-o", "StrictHostKeyChecking=no",
            "-o", "UserKnownHostsFile=/dev/null",
            "-o", "ExitOnForwardFailure=yes",
            "-o", "ConnectTimeout=12",
            "-L", f"127.0.0.1:{self.local_port}:127.0.0.1:443",
        ]
        if device_port:
            tunnel_cmd.extend(["-p", str(device_port)])
        tunnel_cmd.append(f"{self.user}@{device_host}")
        self._tunnel = subprocess.Popen(
            tunnel_cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        time.sleep(1.5)
        if self._tunnel.poll() is not None:
            err = self._tunnel.stderr.read()[:200] if self._tunnel.stderr else ""
            raise RuntimeError(f"LuCI tunnel failed: {err}")
        from playwright.sync_api import sync_playwright

        self._playwright = sync_playwright().start()
        self._browser = self._playwright.chromium.launch(headless=True)
        context = self._browser.new_context(ignore_https_errors=True)
        self.page = context.new_page()
        page = self.page
        page.goto(
            f"https://127.0.0.1:{self.local_port}/cgi-bin/luci/",
            wait_until="domcontentloaded",
            timeout=30000,
        )
        user = page.locator("input[name='luci_username']")
        if user.count() and user.first.is_visible():
            user.first.fill(self.user)
            page.fill("input[name='luci_password']", self.password)
            page.press("input[name='luci_password']", "Enter")
            page.wait_for_timeout(4000)
        if "luci_username" in (page.content() or ""):
            raise RuntimeError(f"LuCI login failed on {self.ip}")

    def close(self) -> None:
        if self._browser is not None:
            self._browser.close()
            self._browser = None
        if self._playwright is not None:
            self._playwright.stop()
            self._playwright = None
        if self._tunnel is not None:
            self._tunnel.terminate()
            try:
                self._tunnel.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._tunnel.kill()
            self._tunnel = None


def _save_data_url(data_url: str, path: Path) -> None:
    payload = data_url.split(",", 1)[-1]
    import base64

    path.write_bytes(base64.b64decode(payload))


def _shoot(page, selector: str, path: Path) -> str:
    locator = page.locator(selector)
    if not locator.count():
        return ""
    target = locator.first
    try:
        if not target.is_visible():
            return ""
        target.scroll_into_view_if_needed()
        target.screenshot(path=str(path), timeout=10000)
    except Exception as exc:
        _log(f"screenshot {selector} skipped: {exc.__class__.__name__}")
        return ""
    return str(path) if path.is_file() else ""


def _survey_snapshot(page, secondary_ssid: str = "") -> dict:
    return page.evaluate(
        """(ssid) => {
            const entries = window.advscanPlotEntries || [];
            const want = String(ssid || '').trim().toLowerCase();
            const ssids = entries.map(ap => String(ap.ssid || '').trim()).filter(Boolean);
            const hit = want
                ? entries.some(ap => String(ap.ssid || '').trim().toLowerCase() === want)
                : false;
            const wrap = document.querySelector('#advscan-survey-plot-wrap');
            const snr = document.querySelector('#snr-plot-wrap');
            const maxrssi = document.querySelector('#maxrssi-plot-wrap');
            const visible = (el) => !!(el && el.offsetParent !== null && el.getClientRects().length);
            return {
                entry_count: entries.length,
                has_secondary: hit,
                ssids: ssids.slice(0, 12),
                analyzer_visible: visible(wrap),
                snr_visible: visible(snr),
                maxrssi_visible: visible(maxrssi),
                status: ((document.querySelector('#msg') || {}).innerText || '').trim(),
            };
        }""",
        secondary_ssid,
    )


def _hover_secondary(page, secondary_ssid: str, secondary_channel: int | None = None) -> bool:
    """Redraw the analyzer so the secondary peak is in view, then open its tooltip."""
    found = page.evaluate(
        """({ssid, channel}) => {
            const plot = window.KWN_SURVEY_PLOT;
            const canvas = document.querySelector('#advscan-plot-canvas');
            if (!plot || !canvas) return { ok: false, reason: 'plot missing' };
            const want = String(ssid || '').trim().toLowerCase();
            const wantChan = parseInt(String(channel || ''), 10);
            const entries = (window.advscanPlotEntries || []).slice();
            let match = null;
            if (want) {
                match = entries.find(ap => String(ap.ssid || '').trim().toLowerCase() === want)
                    || entries.find(ap => String(ap.ssid || '').toLowerCase().indexOf(want) >= 0);
            }
            if (!match && isFinite(wantChan)) {
                match = entries.find(ap => parseInt(String(ap.chan || ''), 10) === wantChan);
            }
            if (!match) return { ok: false, reason: 'ssid not in survey', count: entries.length };

            let freq = parseFloat(String(match.freq || '').trim());
            const chan = parseInt(String(match.chan || '').trim(), 10);
            if (!isFinite(freq) && plot.freqFromChan && isFinite(chan)) {
                freq = plot.freqFromChan(chan);
            }
            if (!isFinite(freq)) return { ok: false, reason: 'no frequency' };

            // Keep the secondary peak on screen. The page axis can stay stuck on
            // the low band and clamp this AP to the right edge.
            const half = 120;
            let axis = plot._axisFromEntries ? plot._axisFromEntries(entries) : [];
            if (!axis.length) {
                axis = [
                    { chan: chan - 8, freq: freq - half },
                    { chan: chan, freq: freq },
                    { chan: chan + 8, freq: freq + half },
                ];
            }
            const xMinWant = freq - half;
            const xMaxWant = freq + half;
            axis = axis.filter(item => item.freq >= xMinWant - 40 && item.freq <= xMaxWant + 40);
            if (!axis.some(item => item.freq === freq)) {
                axis.push({ chan: chan, freq: freq });
            }
            axis.sort((a, b) => a.freq - b.freq);

            if (!plot._state) plot._state = {};
            if (!plot._state['advscan-plot-canvas']) {
                plot._state['advscan-plot-canvas'] = { hoverIndex: -1, bound: false };
            }
            const st = plot._state['advscan-plot-canvas'];
            const sortedProbe = entries.slice().sort((a, b) => parseFloat(a.snr) - parseFloat(b.snr));
            let hoverIndex = sortedProbe.findIndex(ap => ap === match);
            if (hoverIndex < 0) {
                hoverIndex = sortedProbe.findIndex(
                    ap => String(ap.ssid || '').trim().toLowerCase() === want
                );
            }
            st.hoverIndex = hoverIndex;
            plot.render('advscan-plot-canvas', entries, axis, { force: true });

            const after = plot._state['advscan-plot-canvas'];
            const rows = after.sorted || [];
            const geoms = after.geoms || [];
            let index = rows.findIndex(ap => String(ap.ssid || '').trim().toLowerCase() === want);
            if (index < 0) index = after.hoverIndex;
            if (index < 0 || !rows[index]) return { ok: false, reason: 'hover index lost' };
            const ap = rows[index];
            const geom = geoms[index] || {};
            const rect = canvas.getBoundingClientRect();
            const pad = after.pad || { left: 52, top: 48 };
            const plotW = after.plotW || Math.max(1, rect.width - 68);
            const xMin = after.xMin;
            const xMax = after.xMax;
            const center = isFinite(geom.centerFreq) ? geom.centerFreq : freq;
            let x = (pad.left || 52) + ((center - xMin) / Math.max(1, (xMax - xMin))) * plotW;
            let y = (pad.top || 48) + 28;
            const label = (after.labels || []).find(item => item.index === index);
            if (label && label.hit) {
                x = label.hit.x + label.hit.w / 2;
                y = label.hit.y + label.hit.h / 2;
            }
            plot._showTooltip(canvas, rect.left + x, rect.top + y, ap, geom);
            return {
                ok: true,
                ssid: ap.ssid || '',
                channel: ap.chan || '',
                frequency: center,
                xMin: xMin,
                xMax: xMax,
            };
        }""",
        {"ssid": secondary_ssid, "channel": secondary_channel},
    )
    page.wait_for_timeout(500)
    if isinstance(found, dict) and found.get("ok"):
        _log(
            f"secondary hover {found.get('ssid')} ch {found.get('channel')} "
            f"{found.get('frequency')} MHz view {found.get('xMin')}-{found.get('xMax')}"
        )
        return True
    reason = found.get("reason") if isinstance(found, dict) else found
    _log(f"secondary hover failed: {reason}")
    return False


def _save_result_views(
    page,
    out_dir: Path,
    stamp: str,
    iteration: int,
    secondary_ssid: str,
    secondary_channel: int | None = None,
) -> dict[str, str]:
    channel_path = out_dir / f"spectrum_{stamp}_iter{iteration}_channel.png"
    hover_path = out_dir / f"spectrum_{stamp}_iter{iteration}_hover.png"
    analyzer_path = out_dir / f"spectrum_{stamp}_iter{iteration}_analyzer.png"
    page.evaluate(
        """() => {
            if (typeof advscan_render_survey_plot === 'function') {
                advscan_render_survey_plot(true);
            }
            if (typeof advscan_set_plot_visible === 'function') {
                advscan_set_plot_visible(true);
            }
        }"""
    )
    page.wait_for_timeout(500)
    channel = _shoot(page, "#snr-plot-wrap", channel_path)
    if not channel:
        channel = _shoot(page, "#maxrssi-plot-wrap", channel_path)
    wrap = page.locator("#advscan-survey-plot-wrap")
    if wrap.count() and wrap.first.is_visible():
        wrap.first.scroll_into_view_if_needed()
        page.wait_for_timeout(200)
    analyzer = _shoot(page, "#advscan-survey-plot-wrap", analyzer_path)
    hovered = _hover_secondary(page, secondary_ssid, secondary_channel)
    hover = _shoot(page, "#advscan-survey-plot-wrap", hover_path) if hovered else ""
    return {
        "channel_graph": channel,
        "hover_graph": hover,
        "analyzer_graph": analyzer,
    }


def capture_spectrum(
    ip: str,
    user: str,
    password: str,
    out_dir: Path,
    stamp: str,
    iteration: int,
    timeout_s: int,
    secondary_ssid: str = "",
    secondary_channel: int | None = None,
    previous_best: str = "",
) -> dict:
    """Start a Radio 1 scan and keep the graph plus the results table."""
    from utils.playwright_env import ensure_playwright_chromium

    ensure_playwright_chromium()
    luci = _Luci(ip, user, password)
    out_dir.mkdir(parents=True, exist_ok=True)
    page_path = out_dir / f"spectrum_{stamp}_iter{iteration}_page.png"
    graph_path = out_dir / f"spectrum_{stamp}_iter{iteration}_graph.png"
    try:
        luci.open()
        page = luci.page
        page.goto(_spectrum_url(page.url), wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(1000)
        page.evaluate(
            """() => {
                const radios = Array.from(document.querySelectorAll('input[name="radio_btns"]'));
                const checked = radios.find(item => item.checked);
                const label = checked && checked.parentElement ? checked.parentElement.innerText || '' : '';
                if (/radio\\s*1/i.test(label)) return;
                if (typeof KWN !== 'undefined' && KWN.stats_radio_button_click) {
                    KWN.stats_radio_button_click(1, 'advscan-list');
                }
            }"""
        )
        page.locator("#start_button input[value='Start'], #start_button .cbi-button").first.click()
        _log(f"spectrum started on {ip}")
        deadline = time.monotonic() + max(timeout_s, 300)
        progress_since = None
        last = _read_tables(page)
        device_best: dict = {}
        files_now: dict[str, str] = {}
        while time.monotonic() < deadline:
            last = _read_tables(page)
            status = str(last.get("status") or "").lower()
            survey = _survey_snapshot(page, secondary_ssid)
            if "progress" in status and progress_since is None:
                progress_since = time.monotonic()
                _log("spectrum scan in progress")
            try:
                stamp_now, files_now = _best_files(ip, user, password)
            except Exception:
                stamp_now, files_now = "0", {}
            best_ready = _best_list_ready(files_now, stamp_now, previous_best)
            progressed = progress_since is not None and (time.monotonic() - progress_since) >= 90
            survey_ok = survey.get("entry_count", 0) >= 8 or survey.get("has_secondary")
            if best_ready and progressed and survey_ok:
                device_best = parse_device_best(files_now)
                _log(
                    f"best list ready after {int(time.monotonic() - progress_since)}s "
                    f"survey={survey.get('entry_count')} "
                    f"secondary={'yes' if survey.get('has_secondary') else 'no'}"
                )
                break
            time.sleep(5)
        if not device_best:
            raise RuntimeError("spectrum finished without a usable Best Channel List")
        for row in device_best.get("rows") or []:
            shown = ", ".join(str(channel) for channel in row.get("channels") or []) or "none"
            _log(f"device best {row['label']}: {shown}")
        try:
            page.locator("#stop_button input[value='Stop'], #stop_button .cbi-button").first.click()
            page.wait_for_timeout(2500)
            last = _read_tables(page)
        except Exception as exc:
            _log(f"stop skipped: {exc}")
        page.evaluate(
            """() => {
                if (typeof advscan_refresh_best_channels === 'function') {
                    advscan_refresh_best_channels(false);
                }
                if (typeof advscan_render_survey_plot === 'function') {
                    advscan_render_survey_plot(true);
                }
            }"""
        )
        page.wait_for_timeout(2000)
        survey = _survey_snapshot(page, secondary_ssid)
        _log(
            f"survey entries={survey.get('entry_count')} "
            f"secondary={'yes' if survey.get('has_secondary') else 'no'} "
            f"ssids={','.join(survey.get('ssids') or [])}"
        )
        page.screenshot(path=str(page_path), full_page=True)
        views = _save_result_views(
            page,
            out_dir,
            stamp,
            iteration,
            secondary_ssid,
            secondary_channel=secondary_channel,
        )
        analyzer = views.get("analyzer_graph") or ""
        if analyzer:
            graph_path = Path(analyzer)
        elif not graph_path.is_file():
            canvases = list(last.get("canvases") or [])
            if canvases:
                _save_data_url(max(canvases, key=len), graph_path)
        table = last.get("interference") or {}
        if not (table.get("rows") or []):
            table = last.get("channel") or {}
        if not (table.get("rows") or []):
            table = last.get("survey") or {}
        parsed = parse_scan_rows(list(table.get("headers") or []), list(table.get("rows") or []))
        return {
            "status": last.get("status") or "",
            "headers": list(table.get("headers") or []),
            "rows": list(table.get("rows") or []),
            "parsed": parsed,
            "device_best": device_best,
            "graph": str(graph_path if graph_path.is_file() else ""),
            "page": str(page_path if page_path.is_file() else ""),
            "channel_graph": views.get("channel_graph") or "",
            "hover_graph": views.get("hover_graph") or "",
        }
    finally:
        luci.close()


def _trex_endpoint(stand: str, primary_ip: str, trex_server: str) -> dict:
    from config.defaults import TRAFFIC_DEFAULTS
    from utils.bench_config import profile_for_stand
    from utils.profile_manager import load_profile_bundle
    from utils.vlan_uci import qinq_tags_from_profile

    bundle = load_profile_bundle(profile_name=profile_for_stand(stand), local_ip=primary_ip)
    trex_cfg = dict((bundle.active.get("traffic") or {}).get("trex") or {})
    defaults = TRAFFIC_DEFAULTS["trex"]
    testbed = dict(bundle.active.get("testbed") or {})
    svlan, cvlan = qinq_tags_from_profile(testbed)
    return {
        "server": trex_server,
        "user": str(trex_cfg.get("user") or defaults["user"]),
        "password": str(trex_cfg.get("password") or defaults["password"]),
        "directory": str(trex_cfg.get("directory") or defaults["directory"]),
        "pythonpath": str(trex_cfg.get("pythonpath") or defaults["pythonpath"]),
        "client_script": str(trex_cfg.get("client_script") or defaults["client_script"]),
        "ports": str(trex_cfg.get("ports") or defaults["ports"]),
        "cores": int(trex_cfg.get("server_cores") or 1),
        "startup_s": int(trex_cfg.get("server_startup_s") or 15),
        "testbed": testbed,
        "svlan": svlan,
        "cvlan": cvlan,
    }


def _side(payload: dict) -> dict:
    return {
        "tx": payload.get("tx_mbps"),
        "rx": payload.get("rx_mbps"),
        "loss": payload.get("loss_pct"),
    }


def run_offer(endpoint: dict, *, seconds: int, deploy: bool) -> dict:
    from traffic.trex_runner import run_trex_stats_check

    result = run_trex_stats_check(
        trex_server=str(endpoint["server"]),
        duration_s=seconds,
        trex_user=str(endpoint["user"]),
        trex_password=str(endpoint["password"]),
        trex_dir=str(endpoint["directory"]),
        trex_pythonpath=str(endpoint["pythonpath"]),
        trex_client_script=str(endpoint["client_script"]),
        trex_ports=str(endpoint["ports"]),
        trex_server_cores=int(endpoint["cores"]),
        trex_server_startup_s=int(endpoint["startup_s"]),
        trex_su_count=1,
        trex_dl_bw=f"{OFFER_MBPS}M",
        trex_ul_bw=f"{OFFER_MBPS}M",
        trex_packet_size=1500,
        trex_direction="bidi",
        trex_protocol="udp",
        trex_svlan=endpoint["svlan"],
        trex_cvlan=endpoint["cvlan"],
        trex_qinq_enabled=endpoint["svlan"] is not None and endpoint["cvlan"] is not None,
        profile_tb=endpoint["testbed"],
        deploy_client_script=deploy,
        restart_only_if_down=True,
        expected_min_mbps=0,
    )
    downlink = _side(dict(result.get("downlink") or {}))
    uplink = _side(dict(result.get("uplink") or {}))
    reason = str((result.get("validation") or {}).get("reason") or "")
    return {"downlink": downlink, "uplink": uplink, "reason": reason}


def _verdict(width: str, downlink: dict, uplink: dict) -> str:
    losses = [value for value in (downlink.get("loss"), uplink.get("loss")) if value is not None]
    received = [float(value) for value in (downlink.get("rx"), uplink.get("rx")) if value is not None]
    if not losses or not received or max(received) <= 0:
        return "Failed"
    if width == "HT80":
        return "Throughput"
    if max(float(value) for value in losses) < LOSS_LIMIT_PCT:
        return "No loss"
    return "Loss"


def _release_trex(endpoint: dict) -> None:
    from traffic.trex_runner import release_kept_trex_servers, stop_remote_trex_servers

    release_kept_trex_servers()
    stop_remote_trex_servers(
        [str(endpoint["server"])],
        trex_user=str(endpoint["user"]),
        trex_password=str(endpoint["password"]),
    )


def _air_label(air: dict | None) -> str:
    if not air or air.get("channel") is None:
        return ""
    frequency = air.get("frequency_mhz")
    if frequency:
        return f"{air['channel']} ({frequency} MHz)"
    return str(air["channel"])


def _traffic_row(
    width: str,
    channel: int | None,
    offer: dict | None,
    note: str = "",
    air: dict | None = None,
) -> dict:
    operating = _air_label(air)
    if offer is None:
        return {
            "bandwidth": width,
            "channel": channel,
            "operating": operating,
            "dl_rx": None,
            "ul_rx": None,
            "dl_loss": None,
            "ul_loss": None,
            "verdict": "Failed",
            "note": note,
        }
    downlink = offer["downlink"]
    uplink = offer["uplink"]
    return {
        "bandwidth": width,
        "channel": channel,
        "operating": operating,
        "dl_rx": downlink.get("rx"),
        "ul_rx": uplink.get("rx"),
        "dl_loss": downlink.get("loss"),
        "ul_loss": uplink.get("loss"),
        "verdict": _verdict(width, downlink, uplink),
        "note": note or offer.get("reason") or "",
    }


_DEVICE_BEST = (
    ("HT20", "20 MHz", 7),
    ("HT40", "40 MHz", 5),
    ("HT80", "80 MHz", 3),
    ("HT160", "160 MHz", 3),
)


def channel_mhz(channel: int) -> int | None:
    """Same centre the radio prints in the Best Channel List."""
    if 36 <= int(channel) <= 196:
        return 5000 + int(channel) * 5
    return None


def parse_device_best(files: dict[str, str]) -> dict:
    """Parse the radio's /tmp/best1_channels_*.txt lists. Rank 1 is first."""

    def numbers(text: str, limit: int) -> list[int]:
        found: list[int] = []
        for part in re.split(r"[\s,]+", text or ""):
            if part.isdigit():
                found.append(int(part))
        return found[:limit]

    oper_digits = re.sub(r"\D", "", files.get("oper_bw") or "")
    rows = []
    for width, label, limit in _DEVICE_BEST:
        rows.append(
            {
                "bandwidth": width,
                "label": label,
                "channels": numbers(files.get(width) or "", limit),
            }
        )
    return {
        "scan_type": (files.get("scan_type") or "").strip(),
        "oper_bw": int(oper_digits) if oper_digits else 0,
        "rows": rows,
    }


def _best_files(ip: str, user: str, password: str) -> tuple[str, dict[str, str]]:
    raw = _ssh(
        ip,
        user,
        password,
        "stat -c %Y /tmp/best1_channels_20.txt 2>/dev/null || echo 0; "
        "echo '---20---'; cat /tmp/best1_channels_20.txt 2>/dev/null || true; "
        "echo '---40---'; cat /tmp/best1_channels_40.txt 2>/dev/null || true; "
        "echo '---80---'; cat /tmp/best1_channels_80.txt 2>/dev/null || true; "
        "echo '---160---'; cat /tmp/best1_channels_160.txt 2>/dev/null || true; "
        "echo '---OPER---'; cat /tmp/best1_oper_bw.txt 2>/dev/null || true; "
        "echo '---TYPE---'; cat /tmp/bestChanscanType1 2>/dev/null || true",
        timeout_s=20,
    )
    stamp = raw.splitlines()[0].strip() if raw else "0"
    chunks = {
        "HT20": "20",
        "HT40": "40",
        "HT80": "80",
        "HT160": "160",
        "oper_bw": "OPER",
        "scan_type": "TYPE",
    }
    files: dict[str, str] = {}
    for key, marker in chunks.items():
        match = re.search(rf"---{marker}---\s*(.*?)(?=\n---|\Z)", raw, re.S)
        files[key] = match.group(1).strip() if match else ""
    return stamp, files


def _best_list_ready(files: dict[str, str], stamp: str, previous_stamp: str) -> bool:
    if stamp == str(previous_stamp or "") or stamp in {"", "0"}:
        return False
    parsed = parse_device_best(files)
    has_20 = any(row["bandwidth"] == "HT20" and row["channels"] for row in parsed["rows"])
    has_80 = any(row["bandwidth"] == "HT80" and row["channels"] for row in parsed["rows"])
    return has_20 and has_80


def read_device_best(ip: str, user: str, password: str, previous_stamp: str) -> dict:
    """Wait until this scan rewrites the radio's Best Channel List."""
    deadline = time.monotonic() + 90
    stamp, files = str(previous_stamp or ""), {}
    while time.monotonic() < deadline:
        stamp, files = _best_files(ip, user, password)
        if _best_list_ready(files, stamp, previous_stamp):
            break
        time.sleep(2)
    if not _best_list_ready(files, stamp, previous_stamp):
        raise RuntimeError("the radio did not publish a new Best Channel List")
    parsed = parse_device_best(files)
    for row in parsed["rows"]:
        shown = ", ".join(str(channel) for channel in row["channels"]) or "none"
        _log(f"device best {row['label']}: {shown}")
    return parsed


def _rank_one(best: dict, width: str) -> int | None:
    for row in best.get("rows") or []:
        if row.get("bandwidth") == width and row.get("channels"):
            return int(row["channels"][0])
    return None


def run_campaign(args: argparse.Namespace) -> int:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = ROOT / "reports" / "artifacts"
    out_dir.mkdir(parents=True, exist_ok=True)
    channels = [int(item) for item in str(args.secondary_channels).split(",") if item.strip()]
    if len(channels) < 1:
        raise RuntimeError("provide at least one secondary channel")
    user = args.user
    password = args.device_password
    _require_link(args.primary, user, password, "primary")
    _require_link(args.secondary, user, password, "secondary")
    primary_state = _radio(args.primary, user, password)
    secondary_state = _radio(args.secondary, user, password)
    width_now = secondary_state.get("htmode") or "HT80"
    width_key = "HT40" if "40" in width_now else "HT80" if "80" in width_now else "HT20"
    secondary_allowed = _allowed_channels(args.secondary, user, password)
    if secondary_allowed:
        legal = set(secondary_allowed[width_key])
        rejected = [channel for channel in channels if channel not in legal]
        if rejected:
            raise RuntimeError(
                f"secondary {width_now} does not allow {rejected}. "
                f"Pick a channel from its {width_key} list."
            )
    _log(
        f"primary {args.primary} {primary_state['htmode']} ch {primary_state['channel']}; "
        f"secondary {args.secondary} {secondary_state['htmode']} ch {secondary_state['channel']}"
    )
    endpoint = _trex_endpoint(args.stand, args.primary, args.trex_server)
    deploy = True
    iterations: list[dict] = []
    exit_code = 0
    try:
        for index, secondary_channel in enumerate(channels, start=1):
            item: dict = {
                "index": index,
                "secondary_channel": secondary_channel,
                "device_best": {},
                "traffic": [],
                "scan": {},
                "graph": "",
                "page": "",
                "error": "",
            }
            iterations.append(item)
            try:
                _log(f"iteration {index}: secondary channel {secondary_channel}")
                _apply(args.secondary, user, password, None, secondary_channel)
                secondary_air = _wait_link(
                    args.secondary,
                    user,
                    password,
                    expect=secondary_channel,
                    peer=args.secondary_cpe,
                )
                item["secondary_operating"] = _air_label(secondary_air)
                previous_best, _files = _best_files(args.primary, user, password)
                secondary_ssid = _uci(
                    args.secondary, user, password, "wireless.@wifi-iface[1].ssid"
                )
                scan = capture_spectrum(
                    args.primary,
                    user,
                    password,
                    out_dir,
                    stamp,
                    index,
                    args.scan_timeout,
                    secondary_ssid=secondary_ssid,
                    secondary_channel=secondary_channel,
                    previous_best=previous_best,
                )
                item["scan"] = {"headers": scan["headers"], "rows": scan["rows"]}
                item["graph"] = scan["graph"]
                item["page"] = scan["page"]
                item["channel_graph"] = scan.get("channel_graph") or ""
                item["hover_graph"] = scan.get("hover_graph") or ""
                device_best = scan.get("device_best") or {}
                if not device_best:
                    device_best = read_device_best(args.primary, user, password, previous_best)
                item["device_best"] = device_best
                selected = {item.strip().upper() for item in str(args.widths).split(",") if item.strip()}
                for width, label in (("HT20", "20 MHz"), ("HT40", "40 MHz"), ("HT80", "80 MHz")):
                    if width not in selected and label.split()[0] not in selected:
                        continue
                    channel = _rank_one(device_best, width)
                    if channel is None:
                        item["traffic"].append(
                            _traffic_row(width, None, None, f"the radio published no {label} best channel")
                        )
                        exit_code = 1
                        continue
                    _log(f"iteration {index}: {width} channel {channel}")
                    air: dict | None = None
                    try:
                        air = _apply(args.primary, user, password, uci_htmode_value(width), channel)
                        air = _wait_link(
                            args.primary,
                            user,
                            password,
                            expect=channel,
                            peer=args.cpe,
                        )
                        offer = run_offer(endpoint, seconds=args.traffic_seconds, deploy=deploy)
                        deploy = False
                        row = _traffic_row(width, channel, offer, air=air)
                    except Exception as exc:
                        row = _traffic_row(width, channel, None, str(exc).splitlines()[0][:180], air=air)
                        exit_code = 1
                        _log(f"{width} ch {channel} failed: {row['note']}")
                    item["traffic"].append(row)
                    _log(
                        f"{width} ch {channel} DL {row['dl_rx']} UL {row['ul_rx']} "
                        f"loss {row['dl_loss']}/{row['ul_loss']} {row['verdict']}"
                    )
                    if width == "HT20" and row["verdict"] != "No loss":
                        exit_code = 1
            except Exception as exc:
                item["error"] = str(exc).splitlines()[0][:240]
                exit_code = 1
                _log(f"iteration {index} failed: {item['error']}")
    finally:
        try:
            _release_trex(endpoint)
        except Exception as exc:
            _log(f"TRex release skipped: {exc.__class__.__name__}")
        for ip, state in ((args.primary, primary_state), (args.secondary, secondary_state)):
            try:
                _restore(ip, user, password, state)
            except Exception as exc:
                _log(f"restore {ip} skipped: {exc.__class__.__name__}")
                exit_code = 1
        payload = {
            "executed_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
            "stand": args.stand,
            "primary": args.primary,
            "secondary": args.secondary,
            "primary_fw": _firmware(args.primary, user, password),
            "iterations": iterations,
        }
        html_path = out_dir / f"Spectrum_Campaign_{stamp}_Grafana.html"
        json_path = out_dir / f"Spectrum_Campaign_{stamp}.json"
        write_spectrum_campaign_report(payload, html_path)
        json_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        _log(f"report {html_path}")
    return exit_code


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Spectrum scan plus 50+50 best-channel checks")
    parser.add_argument("--stand", default="test-qa-lab-01")
    parser.add_argument("--primary", default="192.168.3.20")
    parser.add_argument("--cpe", default="192.168.3.21", help="Primary CPE IP used for DFS link ping")
    parser.add_argument("--secondary", default="192.168.1.111")
    parser.add_argument(
        "--secondary-cpe",
        default="",
        help="Secondary CPE IP for DFS link ping. Empty keeps the station check.",
    )
    parser.add_argument("--secondary-channels", default="36,100,149")
    parser.add_argument("--trex-server", default="192.168.1.2")
    parser.add_argument("--traffic-seconds", type=int, default=30)
    parser.add_argument("--widths", default="HT20,HT40,HT80", help="Widths to test from the device list")
    parser.add_argument("--scan-timeout", type=int, default=240)
    parser.add_argument("--user", default="root")
    parser.add_argument("--device-password", default="Sen@0ubRNwk$")
    parser.add_argument(
        "--jump",
        default="",
        help="user@host used to reach the primary radio and TRex from this PC",
    )
    parser.add_argument("--jump-password", default="")
    parser.add_argument(
        "--secondary-jump",
        default="",
        help="user@host used to reach the secondary radio (e.g. desktop-026@10.0.150.141 / test-harman2)",
    )
    parser.add_argument(
        "--secondary-jump-password",
        default="",
        help="Or set SPECTRUM_SECONDARY_JUMP_PASSWORD",
    )
    parser.add_argument("--self-check", action="store_true")
    return parser


def _self_check() -> int:
    parsed = parse_device_best(
        {
            "HT20": "58, 70, 126, 139, 133, 46, 143",
            "HT40": "135, 126, 48, 58, 94",
            "HT80": "130, 94, 49",
            "HT160": "94, 57, 138",
            "oper_bw": "80",
            "scan_type": "Background",
        }
    )
    if _rank_one(parsed, "HT20") != 58 or channel_mhz(58) != 5290:
        raise SystemExit("20 MHz device list failed")
    if _rank_one(parsed, "HT40") != 135:
        raise SystemExit("40 MHz device list failed")
    if _rank_one(parsed, "HT80") != 130:
        raise SystemExit("80 MHz device list failed")
    if _rank_one(parsed, "HT160") != 94:
        raise SystemExit("160 MHz device list failed")
    if len(parsed["rows"][1]["channels"]) != 5:
        raise SystemExit("40 MHz list was not kept to the radio's 5 ranks")
    print("spectrum campaign self-check ok", flush=True)
    return 0


def main() -> int:
    args = _parser().parse_args()
    if args.self_check:
        return _self_check()
    try:
        if args.jump:
            if not args.jump_password:
                raise RuntimeError("--jump needs --jump-password")
            _open_jump(
                args.jump,
                args.jump_password,
                {args.primary: 22, args.trex_server: 22},
            )
            _patch_trex_jump(args.trex_server)
        if args.secondary_jump:
            if not args.secondary_jump_password:
                import os
                args.secondary_jump_password = os.environ.get("SPECTRUM_SECONDARY_JUMP_PASSWORD", "")
            if not args.secondary_jump_password:
                raise RuntimeError("--secondary-jump needs --secondary-jump-password")
            _open_jump(
                args.secondary_jump,
                args.secondary_jump_password,
                {args.secondary: 22},
            )
        return run_campaign(args)
    finally:
        _close_jump()


if __name__ == "__main__":
    raise SystemExit(main())

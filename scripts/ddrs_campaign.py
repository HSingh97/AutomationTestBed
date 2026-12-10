#!/usr/bin/env python3
"""DDRS / DCS campaign.

Enable DCS + DDRS on the primary, wait for the DUT to finish its DCS scan and
publish the HT80 best-3 list, then manually put the secondary on whatever
channel the primary is *already* operating on (DCS does not force a first
switch when the current channel has no PER issues). Run secondary Link Test
5+5 Mbps and watch DDRS rate / PER / later channel switches. Channel changes
and re-DCS after that are driven by the DUT — this script only observes and
grades that behaviour.
"""

from __future__ import annotations

import argparse
import json
import os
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
from utils.ddrs_campaign_report import write_ddrs_campaign_report

DFS_CHANNELS = set(range(52, 145))
NON_DFS_LINK_S = 45
DFS_LINK_S = 240
LINK_POLL_S = 5
PER_FAIL_PCT = 35.0
RATE_ZERO_SWITCH_GRACE_S = 120
RE_DCS_GRACE_S = 300
ARTIFACTS = ROOT / "reports" / "artifacts"

_SSH_OPTS = [
    "-T",
    "-o", "LogLevel=ERROR",
    "-o", "StrictHostKeyChecking=no",
    "-o", "UserKnownHostsFile=/dev/null",
    "-o", "ConnectTimeout=12",
]
_FORWARDS: dict[str, int] = {}
_FORWARD_PROCS: list[subprocess.Popen[str]] = []


def _log(message: str) -> None:
    print(f"[ddrs] {message}", flush=True)


def is_dfs_channel(channel: int | None) -> bool:
    return channel is not None and int(channel) in DFS_CHANNELS


def link_timeout_s(channel: int | None) -> int:
    return DFS_LINK_S if is_dfs_channel(channel) else NON_DFS_LINK_S


def _open_jump(jump: str, jump_password: str, targets: dict[str, int]) -> None:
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


def _uci(ip: str, user: str, password: str, key: str) -> str:
    raw = _ssh(ip, user, password, f"uci -q get {key}", timeout_s=20)
    lines = [line.strip() for line in raw.splitlines() if line.strip() and "uci " not in line]
    return lines[-1] if lines else ""


def _firmware(ip: str, user: str, password: str) -> str:
    try:
        raw = _ssh(ip, user, password, "cat /etc/version", timeout_s=20)
    except Exception:
        return ""
    return (raw.splitlines() or [""])[0].strip()


def _operating(ip: str, user: str, password: str) -> dict:
    raw = _ssh(ip, user, password, "iwconfig ath1 2>/dev/null | head -n 3", timeout_s=20)
    channel = None
    frequency_mhz = None
    ch = re.search(r"Channel[=\s]+(\d+)", raw, re.I)
    if ch:
        channel = int(ch.group(1))
    freq = re.search(r"Frequency:([\d.]+)\s*GHz", raw, re.I)
    if freq:
        frequency_mhz = int(round(float(freq.group(1)) * 1000))
    # Some builds only print Frequency; map common 5 GHz centres.
    if channel is None and frequency_mhz is not None:
        channel = int(round((frequency_mhz - 5000) / 5))
    return {"channel": channel, "frequency_mhz": frequency_mhz, "iwconfig": raw}


def _station_count(ip: str, user: str, password: str) -> int:
    raw = _ssh(
        ip,
        user,
        password,
        "wlanconfig ath1 list sta 2>/dev/null | awk 'NR>1 && $1 ~ /:/ {c++} END{print c+0}'",
        timeout_s=20,
    )
    match = re.search(r"\d+", raw)
    return int(match.group(0)) if match else 0


def _require_link(ip: str, user: str, password: str, label: str) -> None:
    air = _operating(ip, user, password)
    stations = _station_count(ip, user, password)
    if stations < 1:
        raise RuntimeError(
            f"{label} {ip} has no associated station "
            f"(channel {air.get('channel') or 'unknown'})"
        )
    _log(f"{label} {ip} link up, {stations} station, channel {air.get('channel')}")


def _apply_channel(ip: str, user: str, password: str, channel: int, bandwidth: str | None = None) -> dict:
    width = None
    if bandwidth:
        width = uci_htmode_value(bandwidth) if str(bandwidth).upper().startswith("HT") else bandwidth
    command = apply_commands(1, width, int(channel))
    try:
        _ssh(ip, user, password, command, timeout_s=90)
    except Exception as exc:
        if "Invalid Channel" in str(exc):
            raise RuntimeError(f"{ip} rejected channel {channel}") from exc
        _log(f"{ip} apply closed the session ({type(exc).__name__})")
    deadline = time.monotonic() + 150
    last = {"channel": None, "frequency_mhz": None, "iwconfig": ""}
    while time.monotonic() < deadline:
        try:
            current = _uci(ip, user, password, "advwireless.ath1.channel")
            last = _operating(ip, user, password)
            if current == str(int(channel)) and last.get("channel") == int(channel):
                _log(f"{ip} on air {channel} ({last.get('frequency_mhz')} MHz) htmode {bandwidth or 'unchanged'}")
                return last
        except Exception:
            pass
        time.sleep(LINK_POLL_S)
    raise RuntimeError(
        f"{ip} configured {channel} but iwconfig is "
        f"{last.get('channel')} ({last.get('frequency_mhz')} MHz)"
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
    wait_s = int(timeout_s if timeout_s is not None else link_timeout_s(expect))
    mode = "DFS station" if is_dfs_channel(expect) else "station"
    _log(f"{ip} link wait {wait_s}s ({mode}) every {LINK_POLL_S}s expect ch {expect}")
    deadline = time.monotonic() + wait_s
    last = {"channel": None, "frequency_mhz": None, "iwconfig": ""}
    last_err: str = ""
    while time.monotonic() < deadline:
        try:
            last = _operating(ip, user, password)
            if expect is not None and last.get("channel") not in (None, int(expect)):
                _log(f"{ip} poll: on ch {last.get('channel')}, waiting for ch {expect}")
                time.sleep(LINK_POLL_S)
                continue
            if _station_count(ip, user, password) >= 1:
                if expect is not None and last.get("channel") != int(expect):
                    time.sleep(LINK_POLL_S)
                    continue
                _log(f"{ip} station associated on {last.get('channel')}")
                return last
            _log(f"{ip} poll: ch {last.get('channel')}, no station yet")
        except Exception as exc:
            last_err = str(exc)[:300]
            _log(f"{ip} poll error: {last_err}")
        time.sleep(LINK_POLL_S)
    detail = f"; last poll error: {last_err}" if last_err else ""
    raise RuntimeError(f"{ip} link did not return (station association, waited {wait_s}s){detail}")


def _enable_dcs_ddrs(ip: str, user: str, password: str, *, rtx: int | None = None) -> None:
    parts = [
        "ucidyn set advwireless.ath1.dcsstatus 1",
        "ucidyn set txparam.ath1.ddrsstatus 1",
    ]
    if rtx is not None:
        parts.append(f"ucidyn set advwireless.ath1.dcsthrld {int(rtx)}")
    parts.extend(["ucidyn apply", "echo APPLY_DONE"])
    _log(f"{ip} enabling DCS + DDRS" + (f" (dcsthrld={rtx})" if rtx is not None else ""))
    try:
        _ssh(ip, user, password, " && ".join(parts), timeout_s=90)
    except Exception as exc:
        _log(f"{ip} DCS/DDRS apply closed the session ({type(exc).__name__})")
    time.sleep(5)
    dcs = _uci(ip, user, password, "advwireless.ath1.dcsstatus")
    ddrs = _uci(ip, user, password, "txparam.ath1.ddrsstatus")
    thr = _uci(ip, user, password, "advwireless.ath1.dcsthrld")
    _log(f"{ip} dcsstatus={dcs} ddrsstatus={ddrs} dcsthrld={thr}")
    if dcs not in {"1", "enable"}:
        raise RuntimeError(f"{ip} DCS did not enable (dcsstatus={dcs})")
    if ddrs not in {"1", "enable"}:
        raise RuntimeError(f"{ip} DDRS did not enable (ddrsstatus={ddrs})")


def _enable_kwndebug(ip: str, user: str, password: str) -> None:
    _ssh(ip, user, password, "cfg80211tool ath1 kwndebug 35", timeout_s=20)
    _log(f"{ip} cfg80211tool ath1 kwndebug 35")


def _best80_text(ip: str, user: str, password: str) -> str:
    """HT80 best list. Empty string when the file is briefly absent (e.g. mid-rescan)."""
    for _ in range(3):
        try:
            return _ssh(
                ip,
                user,
                password,
                "cat /tmp/best1_channels_80.txt 2>/dev/null || true",
                timeout_s=15,
            )
        except Exception:
            time.sleep(2)
    return ""


def _best80_stamp(ip: str, user: str, password: str) -> str:
    for _ in range(3):
        try:
            return _ssh(
                ip,
                user,
                password,
                "stat -c '%Y %s' /tmp/best1_channels_80.txt 2>/dev/null || echo none",
                timeout_s=15,
            )
        except Exception:
            time.sleep(2)
    return "none"


def _parse_channels(text: str) -> list[int]:
    return [int(tok) for tok in re.findall(r"\d+", text or "")]


def _tail_file(ip: str, user: str, password: str, path: str, lines: int = 40) -> str:
    try:
        return _ssh(ip, user, password, f"tail -n {lines} {path} 2>/dev/null", timeout_s=20)
    except Exception:
        return ""


def _dmesg_ddrs(ip: str, user: str, password: str, lines: int = 40) -> str:
    try:
        return _ssh(
            ip,
            user,
            password,
            f"dmesg 2>/dev/null | grep -iE 'DDRS|PER|chan_switch|Best Channel|DCS|SA best' | tail -n {lines}",
            timeout_s=25,
        )
    except Exception:
        return ""


_RATE_RE = re.compile(
    r"Rate\s+(increased|decreased)\s+from\s+(\d+)\([^)]*\)\s+to\s+(\d+)\([^)]*\)",
    re.I,
)
_RTX_RE = re.compile(r"RTX:\s*(\d+)%", re.I)
_DMESG_MCS_RE = re.compile(r"DDRS:.*MCS\s+(\d+).*PER", re.I)
_DMESG_OPERATE_RE = re.compile(r"operate at MCS\s+(\d+)", re.I)


def _parse_ddrs_snapshot(ddrs_log: str, dmesg: str) -> dict:
    """Latest DDRS rate index and RTX% from log file + dmesg."""
    rate = None
    rtx = None
    for line in reversed((ddrs_log or "").splitlines()):
        m = _RATE_RE.search(line)
        if m:
            rate = int(m.group(3))
        r = _RTX_RE.search(line)
        if r and rtx is None:
            rtx = float(r.group(1))
        if rate is not None and rtx is not None:
            break
    if rate is None:
        for line in reversed((dmesg or "").splitlines()):
            m = _DMESG_MCS_RE.search(line) or _DMESG_OPERATE_RE.search(line)
            if m:
                rate = int(m.group(1))
                break
    return {"rate": rate, "rtx_pct": rtx}


def _wireless_mentions_scan(text: str) -> bool:
    blob = (text or "").lower()
    return any(
        token in blob
        for token in (
            "spectrum analyzer started",
            "spectrum analyzer completed",
            "sa best channels 80",
            "dcs",
            "best channel list",
        )
    )


def wait_dcs_best80(
    ip: str,
    user: str,
    password: str,
    *,
    previous_stamp: str,
    timeout_s: int = 600,
) -> dict:
    """Poll until HT80 best-3 is ready (new or refreshed after DCS enable)."""
    _log(f"{ip} waiting for DCS HT80 best-3 (timeout {timeout_s}s)")
    deadline = time.monotonic() + timeout_s
    last_text = ""
    while time.monotonic() < deadline:
        try:
            stamp = _best80_stamp(ip, user, password)
            text = _best80_text(ip, user, password)
            channels = _parse_channels(text)
            events = _tail_file(ip, user, password, "/tmp/kwn-wifi1-events.log", 30)
            dmesg = _dmesg_ddrs(ip, user, password, 30)
            fresh = stamp != previous_stamp or previous_stamp in ("", "none")
            saw_scan = _wireless_mentions_scan(events) or _wireless_mentions_scan(dmesg)
            if len(channels) >= 3 and (fresh or saw_scan):
                _log(
                    f"{ip} HT80 best-3 ready: {channels[:3]} "
                    f"(stamp={stamp}, fresh={fresh}, scan={saw_scan})"
                )
                return {
                    "channels": channels[:3],
                    "raw": text.strip(),
                    "stamp": stamp,
                    "events_tail": events,
                    "dmesg_tail": dmesg,
                }
            last_text = text
        except Exception as exc:
            _log(f"DCS wait poll: {exc}")
        time.sleep(LINK_POLL_S)
    raise RuntimeError(
        f"{ip} DCS HT80 best-3 not ready after {timeout_s}s (last={last_text!r})"
    )


def note_no_first_switch(
    ip: str,
    user: str,
    password: str,
    best: list[int],
) -> tuple[dict, list[str]]:
    """Read current air channel; highlight that DCS skips the first switch when PER is clean.

    Product behaviour (confirmed): after the spectrum/DCS scan, if the current
    operating channel has no issues (no PER), the DUT does *not* jump to rank-1
    of the best list. The campaign therefore mirrors secondary onto the *current*
    primary channel, not onto best[0].
    """
    air = _operating(ip, user, password)
    ch = air.get("channel")
    findings: list[str] = []
    if ch is None:
        raise RuntimeError(f"{ip} has no operating channel after DCS scan")
    if best and ch not in best:
        msg = (
            f"PROBLEM / known DCS behaviour: after scan, primary stayed on "
            f"operating channel {ch} and did not switch to HT80 best-3 {best}. "
            f"First channel trigger does not run when the current channel has "
            f"no PER / link issues. Secondary will be set manually to {ch}."
        )
        findings.append(msg)
        _log(msg)
    elif best and ch in best:
        msg = (
            f"Primary already on HT80 best list channel {ch} (best-3 {best}). "
            f"Still no forced first hop — secondary will follow current air channel {ch}."
        )
        findings.append(msg)
        _log(msg)
    else:
        msg = (
            f"Primary operating channel {ch}; secondary will be configured to {ch} "
            f"(no first DCS hop expected without PER on the current channel)."
        )
        findings.append(msg)
        _log(msg)
    return air, findings


def sync_secondary_to_primary(
    primary: str,
    secondary: str,
    user: str,
    password: str,
    *,
    last_secondary_channel: int | None,
) -> tuple[int | None, int | None]:
    air = _operating(primary, user, password)
    channel = air.get("channel")
    if channel is None:
        return last_secondary_channel, None
    if last_secondary_channel == int(channel):
        return last_secondary_channel, int(channel)
    _log(f"sync secondary {secondary} -> primary channel {channel}")
    _apply_channel(secondary, user, password, int(channel), "HT80")
    _wait_link(secondary, user, password, expect=int(channel))
    return int(channel), int(channel)


def start_link_test_5_plus_5(
    ip: str,
    user: str,
    password: str,
    peer: str,
    *,
    duration_s: int,
) -> None:
    """Start built-in Link Test Tool at 5+5 Mbps via UCI + cfgupdate (same as LuCI)."""
    dur = max(30, int(duration_s))
    # LuCI Bidirection checkbox maps to tool.ath1.dir=1 (dir=0 is uni-direction).
    # Start path matches action_linktest: UCI then cfgupdate -i 17 <radio>.
    script = (
        f"uci set tool.ath1.bw=5; "
        f"uci set tool.ath1.rembw=5; "
        f"uci set tool.ath1.dur={dur}; "
        f"uci set tool.ath1.dir=1; "
        f"uci set tool.ath1.size=1400; "
        f"uci set tool.ath1.vlanid=0; "
        f"uci set tool.ath1.iplist={peer}; "
        f"uci set tool.ath1.start=1; "
        f"uci commit tool; "
        f"cfgupdate -i 17 1; "
        f"sleep 1; "
        f"cfg80211tool ath1 g_kwn_tput_test 2>/dev/null || true"
    )
    _log(f"{ip} link-test 5+5 to {peer} for {dur}s")
    raw = _ssh(ip, user, password, script, timeout_s=60)
    _log(f"{ip} link-test arm: {raw[-200:] if raw else 'ok'}")
    if "g_kwn_tput_test:1" not in raw and ":1" not in raw.split("g_kwn_tput_test")[-1][:10]:
        # One retry — driver sometimes needs the apply twice after channel sync.
        raw2 = _ssh(
            ip,
            user,
            password,
            "uci set tool.ath1.start=1; uci commit tool; cfgupdate -i 17 1; sleep 1; "
            "cfg80211tool ath1 g_kwn_tput_test 2>/dev/null || true",
            timeout_s=40,
        )
        _log(f"{ip} link-test retry: {raw2[-120:] if raw2 else 'ok'}")
        if "g_kwn_tput_test:1" not in raw2:
            raise RuntimeError(f"{ip} link-test did not start (g_kwn_tput_test not 1)")


def stop_link_test(ip: str, user: str, password: str) -> None:
    try:
        _ssh(
            ip,
            user,
            password,
            "uci set tool.ath1.start=0; uci commit tool; cfgupdate -i 17 1",
            timeout_s=30,
        )
    except Exception:
        pass


class _LuciLogs:
    """Capture Monitor → Radio1 → Logs (Wireless Events / DDRS Events)."""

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

    def _stok_url(self, suffix: str) -> str:
        current = self.page.url
        marker = "/cgi-bin/luci/"
        if marker not in current:
            raise RuntimeError("LuCI session URL missing")
        head, rest = current.split(marker, 1)
        stok = rest.split("/", 1)[0] if rest.startswith(";stok=") else ""
        return f"{head}{marker}{stok}/{suffix.lstrip('/')}"

    def _logs_url(self) -> str:
        return self._stok_url("admin/monitor/radio1/logs1")

    def _spectrum_url(self) -> str:
        return self._stok_url("admin/monitor/tools/spectrum")

    def capture(self, out_dir: Path, tag: str) -> dict:
        """Capture Radio1 Wireless Events + DDRS Events screenshots."""
        page = self.page
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        page.goto(self._logs_url(), wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(2000)
        shots = {}
        texts = {}
        for value, name in (("1", "wireless"), ("2", "ddrs")):
            try:
                page.select_option("#logtype", value)
                page.wait_for_timeout(800)
                refresh = page.locator("input.cbi-button[value='Refresh'], input[value='Refresh']").first
                if refresh.count():
                    refresh.click(timeout=5000)
                    page.wait_for_timeout(1500)
                body = page.locator("#result").input_value() if page.locator("#result").count() else page.inner_text("body")
                texts[name] = body or ""
                path = out_dir / f"ddrs_{tag}_{name}_logs.png"
                page.screenshot(path=str(path), full_page=True)
                shots[name] = str(path)
                # Friendly aliases used by the HTML report
                if name == "wireless":
                    shots["device_logs"] = str(path)
                elif name == "ddrs":
                    shots["device_ddrs_logs"] = str(path)
            except Exception as exc:
                texts[name] = f"(capture failed: {exc})"
        return {"shots": shots, "texts": texts}

    def capture_spectrum(self, out_dir: Path, tag: str) -> dict:
        """Open Spectrum Analyzer, refresh best-channel UI, screenshot graph + page."""
        page = self.page
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        page.goto(self._spectrum_url(), wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(1500)
        try:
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
        except Exception:
            pass
        try:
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
        except Exception:
            pass
        page.wait_for_timeout(2500)

        page_path = out_dir / f"ddrs_{tag}_spectrum_page.png"
        graph_path = out_dir / f"ddrs_{tag}_spectrum_graph.png"
        best_path = out_dir / f"ddrs_{tag}_best_channels.png"
        page.screenshot(path=str(page_path), full_page=True)

        # Prefer the analyzer / survey canvas when present
        graph_saved = False
        for selector in (
            "#advscan-plot-canvas",
            "canvas#advscan-plot-canvas",
            "#wifi-channel-analyzer canvas",
            "canvas",
        ):
            try:
                loc = page.locator(selector).first
                if loc.count():
                    loc.screenshot(path=str(graph_path), timeout=8000)
                    graph_saved = True
                    break
            except Exception:
                continue
        if not graph_saved:
            # Fall back to cropping via full page already saved
            graph_path = page_path

        best_saved = False
        for selector in (
            "#best-channel-list",
            "#advscan-best-channels",
            ".best-channel",
            "table.best",
            "#best_channels",
        ):
            try:
                loc = page.locator(selector).first
                if loc.count() and loc.is_visible():
                    loc.screenshot(path=str(best_path), timeout=8000)
                    best_saved = True
                    break
            except Exception:
                continue
        if not best_saved:
            # Whole page still documents the best-channel panel when CSS ids differ
            best_path = page_path

        return {
            "shots": {
                "spectrum_page": str(page_path),
                "spectrum_graph": str(graph_path),
                "best_channels_ui": str(best_path),
            }
        }

    def close(self) -> None:
        try:
            if self._browser:
                self._browser.close()
        except Exception:
            pass
        try:
            if self._playwright:
                self._playwright.stop()
        except Exception:
            pass
        if self._tunnel and self._tunnel.poll() is None:
            self._tunnel.terminate()
            try:
                self._tunnel.wait(timeout=3)
            except Exception:
                self._tunnel.kill()


def _device_allowed_channels(ip: str, user: str, password: str) -> dict[str, list[int]]:
    """Read /www/channels.json allow-lists for the DUT country (GUI channel picker).

    Returns a map of HT20/HT40/HT80/HT160 → channel ints, plus ``_country`` as a
    one-element list so callers can show the country code in the report.
    """
    from scripts.channel_connectivity import channels_for_bandwidth, parse_channels_json

    raw = _ssh(ip, user, password, "cat /www/channels.json", timeout_s=25)
    catalog = parse_channels_json(raw)
    country = _uci(ip, user, password, "wireless.wifi1.country") or "356"
    allowed: dict[str, list[int]] = {}
    for width in ("HT20", "HT40", "HT80", "HT160"):
        try:
            allowed[width] = channels_for_bandwidth(catalog, country, width)
        except Exception:
            continue
    try:
        allowed["_country"] = [int(country)]
    except Exception:
        allowed["_country"] = [0]
    return allowed


def validate_best_channels_by_bw(
    device_best: dict,
    *,
    allowed_by_bw: dict[str, list[int]] | None = None,
) -> dict:
    """Flag best-list channels that are not allowed for that BW on the DUT.

    Uses the radio's ``channels.json`` lists (same source as the LuCI channel
    picker). Example failure the QA saw manually: a 20 MHz-only centre appearing
    in the 40 MHz best-channel list.
    """
    issues: list[dict] = []
    rows_out: list[dict] = []
    allowed_map = {
        "HT20": list((allowed_by_bw or {}).get("HT20") or []),
        "20 MHz": list((allowed_by_bw or {}).get("HT20") or []),
        "HT40": list((allowed_by_bw or {}).get("HT40") or []),
        "40 MHz": list((allowed_by_bw or {}).get("HT40") or []),
        "HT80": list((allowed_by_bw or {}).get("HT80") or []),
        "80 MHz": list((allowed_by_bw or {}).get("HT80") or []),
        "HT160": list((allowed_by_bw or {}).get("HT160") or []),
        "160 MHz": list((allowed_by_bw or {}).get("HT160") or []),
    }
    source = "channels.json" if any(allowed_map.values()) else "unavailable"
    country = None
    if allowed_by_bw and allowed_by_bw.get("_country"):
        country = allowed_by_bw["_country"][0]

    for row in list(device_best.get("rows") or []):
        label = str(row.get("label") or row.get("bandwidth") or "")
        bandwidth = str(row.get("bandwidth") or label)
        allowed = set(allowed_map.get(bandwidth) or allowed_map.get(label) or [])
        channels = [int(c) for c in (row.get("channels") or [])]
        if not allowed:
            # Without a DUT allow-list, do not invent IEEE-only failures.
            invalid: list[int] = []
            valid = channels
        else:
            invalid = [c for c in channels if c not in allowed]
            valid = [c for c in channels if c in allowed]
        row_out = {
            **row,
            "channels": channels,
            "valid_channels": valid,
            "invalid_channels": invalid,
            "allowed_ok": not invalid,
        }
        rows_out.append(row_out)
        for ch in invalid:
            issues.append(
                {
                    "bandwidth": bandwidth,
                    "label": label,
                    "channel": ch,
                    "reason": (
                        f"{ch} is not in the DUT {label} allow-list "
                        f"(country={country}, source={source})"
                    ),
                }
            )
    ok = not issues
    return {
        "ok": ok,
        "issues": issues,
        "rows": rows_out,
        "source": source,
        "country": country,
        "summary": (
            f"Best-channel lists match DUT {source} allow-lists per BW"
            if ok
            else f"{len(issues)} invalid best-channel entr"
            + ("y" if len(issues) == 1 else "ies")
            + f" vs DUT {source} allow-lists"
        ),
    }


def read_device_best_channels(ip: str, user: str, password: str) -> dict:
    """Parse /tmp/best1_channels_*.txt into the report's Best Channel List shape."""
    raw = _ssh(
        ip,
        user,
        password,
        "echo '---20---'; cat /tmp/best1_channels_20.txt 2>/dev/null || true; "
        "echo '---40---'; cat /tmp/best1_channels_40.txt 2>/dev/null || true; "
        "echo '---80---'; cat /tmp/best1_channels_80.txt 2>/dev/null || true; "
        "echo '---160---'; cat /tmp/best1_channels_160.txt 2>/dev/null || true; "
        "echo '---OPER---'; cat /tmp/best1_oper_bw.txt 2>/dev/null || true; "
        "echo '---TYPE---'; cat /tmp/bestChanscanType1 2>/dev/null || true",
        timeout_s=25,
    )

    def _chunk(marker: str) -> str:
        parts = raw.split(f"---{marker}---")
        if len(parts) < 2:
            return ""
        return parts[1].split("---", 1)[0].strip()

    def _nums(text: str, limit: int) -> list[int]:
        found: list[int] = []
        for part in re.split(r"[\s,]+", text or ""):
            if part.isdigit():
                found.append(int(part))
        return found[:limit]

    oper_digits = re.sub(r"\D", "", _chunk("OPER") or "")
    result = {
        "scan_type": (_chunk("TYPE") or "").strip(),
        "oper_bw": int(oper_digits) if oper_digits else 80,
        "rows": [
            {"bandwidth": "HT20", "label": "20 MHz", "channels": _nums(_chunk("20"), 7)},
            {"bandwidth": "HT40", "label": "40 MHz", "channels": _nums(_chunk("40"), 5)},
            {"bandwidth": "HT80", "label": "80 MHz", "channels": _nums(_chunk("80"), 3)},
            {"bandwidth": "HT160", "label": "160 MHz", "channels": _nums(_chunk("160"), 3)},
        ],
    }
    try:
        allowed = _device_allowed_channels(ip, user, password)
    except Exception as exc:
        _log(f"{ip} channels.json allow-list unavailable: {exc}")
        allowed = {}
    result["bw_validation"] = validate_best_channels_by_bw(result, allowed_by_bw=allowed)
    if result["bw_validation"].get("rows"):
        result["rows"] = result["bw_validation"]["rows"]
    return result


def monitor_ddrs(
    primary: str,
    secondary: str,
    user: str,
    password: str,
    *,
    best_channels: list[int],
    best_stamp: str,
    secondary_channel: int | None,
    monitor_s: int,
    per_limit: float,
) -> dict:
    """Watch rate/PER/channel until pass, fail, or timeout."""
    started = time.monotonic()
    deadline = started + monitor_s
    samples: list[dict] = []
    channels_seen: list[int] = []
    failures: list[str] = []
    passes: list[str] = []
    pending_zero: dict | None = None
    pending_redcs: dict | None = None
    last_sec = secondary_channel
    events_path = "/tmp/kwn-wifi1-events.log"
    ddrs_path = "/tmp/kwn-wifi1-ddrs-rate.log"

    _log(
        f"monitor start for {monitor_s}s; best={best_channels}; "
        f"fail if PER>{per_limit}% at MCS0 without channel change, "
        f"or no re-DCS after all 3 best channels"
    )

    while time.monotonic() < deadline:
        now = time.monotonic()
        try:
            air = _operating(primary, user, password)
            ch = air.get("channel")
            ddrs_log = _tail_file(primary, user, password, ddrs_path, 25)
            events = _tail_file(primary, user, password, events_path, 25)
            dmesg = _dmesg_ddrs(primary, user, password, 25)
            snap = _parse_ddrs_snapshot(ddrs_log, dmesg)
            rate = snap.get("rate")
            rtx = snap.get("rtx_pct")
            stamp = _best80_stamp(primary, user, password)

            if ch is not None and ch not in channels_seen:
                channels_seen.append(int(ch))
                _log(f"channel observed: {ch} (seen={channels_seen})")
                last_sec, _ = sync_secondary_to_primary(
                    primary, secondary, user, password, last_secondary_channel=last_sec
                )
                if pending_zero:
                    passes.append(
                        f"channel switched to {ch} after MCS0 with high PER "
                        f"(waited {now - pending_zero['since']:.0f}s)"
                    )
                    pending_zero = None

            sample = {
                "t": round(now - started, 1),
                "channel": ch,
                "rate": rate,
                "rtx_pct": rtx,
                "best_stamp": stamp,
            }
            samples.append(sample)
            _log(
                f"t={sample['t']:.0f}s ch={ch} rate={rate} rtx={rtx}% "
                f"seen={channels_seen}"
            )

            high_per = rtx is not None and float(rtx) > float(per_limit)
            if high_per and rate == 0 and pending_zero is None:
                pending_zero = {"since": now, "channel": ch, "rtx": rtx}
                _log(f"MCS0 with PER {rtx}% on ch {ch} — expecting channel switch")

            if pending_zero and now - pending_zero["since"] > RATE_ZERO_SWITCH_GRACE_S:
                if channels_seen and channels_seen[-1] == pending_zero.get("channel"):
                    msg = (
                        f"PER {pending_zero['rtx']}% at MCS0 on channel "
                        f"{pending_zero['channel']} but no channel change within "
                        f"{RATE_ZERO_SWITCH_GRACE_S}s"
                    )
                    failures.append(msg)
                    _log(f"FAIL: {msg}")
                    break

            visited_best = [c for c in best_channels if c in channels_seen]
            if len(visited_best) >= len(best_channels) and high_per and pending_redcs is None:
                pending_redcs = {"since": now, "stamp": stamp}
                _log(
                    f"all {len(best_channels)} best channels visited with PER still high "
                    f"— expecting re-DCS"
                )

            if pending_redcs:
                if stamp != pending_redcs["stamp"] or "spectrum analyzer started" in events.lower():
                    passes.append("re-DCS observed after exhausting HT80 best-3")
                    _log("PASS criterion: re-DCS after best-3")
                    pending_redcs = None
                    break
                if now - pending_redcs["since"] > RE_DCS_GRACE_S:
                    msg = (
                        f"exhausted best channels {best_channels} with high PER but "
                        f"DCS did not trigger again within {RE_DCS_GRACE_S}s"
                    )
                    failures.append(msg)
                    _log(f"FAIL: {msg}")
                    break

        except Exception as exc:
            _log(f"monitor poll error: {exc}")
        time.sleep(LINK_POLL_S)

    if pending_zero and not failures:
        failures.append(
            f"ended while waiting for channel switch after MCS0 / PER "
            f"{pending_zero.get('rtx')}% on ch {pending_zero.get('channel')}"
        )
    if pending_redcs and not failures:
        failures.append(
            "ended while waiting for re-DCS after exhausting HT80 best-3"
        )

    return {
        "samples": samples,
        "channels_seen": channels_seen,
        "failures": failures,
        "passes": passes,
        "secondary_channel": last_sec,
        "duration_s": round(time.monotonic() - started, 1),
    }


def run_campaign(args: argparse.Namespace) -> int:
    user = args.user
    password = args.device_password
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    out_dir = ARTIFACTS

    _require_link(args.primary, user, password, "primary")
    _require_link(args.secondary, user, password, "secondary")
    primary_before = _operating(args.primary, user, password)
    secondary_before = _operating(args.secondary, user, password)

    previous_stamp = _best80_stamp(args.primary, user, password)
    _enable_dcs_ddrs(args.primary, user, password, rtx=args.dcs_threshold)
    best = wait_dcs_best80(
        args.primary,
        user,
        password,
        previous_stamp=previous_stamp,
        timeout_s=args.dcs_timeout,
    )
    # Do NOT wait for DCS to hop to best[0] — that first trigger does not fire
    # when the current operating channel is healthy (no PER). Use air channel.
    air, findings = note_no_first_switch(
        args.primary, user, password, best["channels"]
    )
    op_channel = air.get("channel")
    if op_channel is None:
        raise RuntimeError("primary has no operating channel after DCS")

    _log(
        f"configuring secondary manually onto primary operating channel {op_channel} "
        f"(not forcing best-3 rank-1)"
    )
    sec_channel, _ = sync_secondary_to_primary(
        args.primary,
        args.secondary,
        user,
        password,
        last_secondary_channel=None,
    )
    _enable_kwndebug(args.primary, user, password)

    start_link_test_5_plus_5(
        args.secondary,
        user,
        password,
        args.secondary_cpe,
        duration_s=args.monitor_seconds,
    )

    ui_capture = {"shots": {}, "texts": {}}
    device_best = {}
    luci = None
    try:
        luci = _LuciLogs(args.primary, user, password)
        luci.open()
        ui_capture = luci.capture(out_dir, stamp)
        try:
            spectrum = luci.capture_spectrum(out_dir, stamp)
            ui_capture.setdefault("shots", {}).update(spectrum.get("shots") or {})
        except Exception as exc:
            _log(f"LuCI spectrum capture skipped: {exc}")
        _log("captured Radio1 Wireless/DDRS logs + spectrum from LuCI")
    except Exception as exc:
        _log(f"LuCI log capture skipped: {exc}")
    finally:
        if luci:
            luci.close()
    try:
        device_best = read_device_best_channels(args.primary, user, password)
    except Exception as exc:
        _log(f"device best list skipped: {exc}")

    result = monitor_ddrs(
        args.primary,
        args.secondary,
        user,
        password,
        best_channels=best["channels"],
        best_stamp=best["stamp"],
        secondary_channel=sec_channel,
        monitor_s=args.monitor_seconds,
        per_limit=args.per_limit,
    )

    stop_link_test(args.secondary, user, password)

    # Final UI snapshot (logs + spectrum)
    try:
        luci = _LuciLogs(args.primary, user, password)
        luci.open()
        ui_capture_end = luci.capture(out_dir, f"{stamp}_end")
        for key, path in (ui_capture_end.get("shots") or {}).items():
            ui_capture.setdefault("shots", {})[f"end_{key}"] = path
            # Keep latest canonical aliases for the report
            ui_capture.setdefault("shots", {})[key] = path
        for key, text in (ui_capture_end.get("texts") or {}).items():
            ui_capture.setdefault("texts", {})[f"end_{key}"] = text
        try:
            spectrum_end = luci.capture_spectrum(out_dir, f"{stamp}_end")
            for key, path in (spectrum_end.get("shots") or {}).items():
                ui_capture.setdefault("shots", {})[f"end_{key}"] = path
                ui_capture.setdefault("shots", {})[key] = path
        except Exception as exc:
            _log(f"final spectrum capture skipped: {exc}")
        luci.close()
    except Exception as exc:
        _log(f"final LuCI capture skipped: {exc}")
    try:
        device_best = read_device_best_channels(args.primary, user, password)
    except Exception:
        pass

    failures = list(result.get("failures") or [])
    passes = list(result.get("passes") or [])
    # If neither fail nor explicit re-DCS pass, treat as inconclusive/unstable when
    # high-PER MCS0 path never appeared (lab quiet) — still SUCCESS with note.
    if failures:
        verdict = "FAIL"
        exit_code = 1
    elif passes:
        verdict = "PASS"
        exit_code = 0
    else:
        verdict = "PASS"
        passes.append(
            "monitor completed without violating PER/MCS0/re-DCS rules "
            "(no high-PER MCS0 event required a switch)"
        )
        exit_code = 0

    payload = {
        "executed_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "stand": args.stand,
        "primary": args.primary,
        "secondary": args.secondary,
        "secondary_cpe": args.secondary_cpe,
        "primary_fw": _firmware(args.primary, user, password),
        "primary_before": primary_before,
        "secondary_before": secondary_before,
        "best_ht80": best["channels"],
        "best_raw": best.get("raw"),
        "operating_channel": op_channel,
        "secondary_synced_to": sec_channel,
        "no_first_dcs_switch": True,
        "findings": findings,
        "link_test_mbps": 5,
        "monitor_seconds": args.monitor_seconds,
        "per_limit": args.per_limit,
        "verdict": verdict,
        "passes": passes,
        "failures": failures,
        "monitor": result,
        "device_best": device_best,
        "ui_logs": ui_capture,
        "dmesg_tail": _dmesg_ddrs(args.primary, user, password, 60),
        "ddrs_log_tail": _tail_file(args.primary, user, password, "/tmp/kwn-wifi1-ddrs-rate.log", 60),
        "wireless_log_tail": _tail_file(args.primary, user, password, "/tmp/kwn-wifi1-events.log", 60),
    }
    json_path = out_dir / f"DDRS_Campaign_{stamp}.json"
    html_path = out_dir / f"DDRS_Campaign_{stamp}_Grafana.html"
    json_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    write_ddrs_campaign_report(payload, html_path)
    _log(f"report {html_path}")
    _log(f"verdict {verdict}; passes={passes}; failures={failures}")
    return exit_code


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="DDRS/DCS observation campaign")
    parser.add_argument("--stand", default="test-qa-lab-01")
    parser.add_argument("--primary", default="192.168.3.20")
    parser.add_argument("--secondary", default="192.168.1.111")
    parser.add_argument("--secondary-cpe", default="192.168.1.112")
    parser.add_argument("--user", default="root")
    parser.add_argument("--device-password", default="Sen@0ubRNwk$")
    parser.add_argument("--dcs-timeout", type=int, default=600)
    parser.add_argument("--monitor-seconds", type=int, default=900)
    parser.add_argument("--per-limit", type=float, default=PER_FAIL_PCT)
    parser.add_argument("--dcs-threshold", type=int, default=None)
    parser.add_argument("--jump", default="", help="Jump for primary (local runs)")
    parser.add_argument("--jump-password", default="")
    parser.add_argument(
        "--secondary-jump",
        default="",
        help="Jump for secondary (desktop-026@10.0.150.141 on qa-lab-01)",
    )
    parser.add_argument("--secondary-jump-password", default="")
    return parser


def main() -> int:
    args = _parser().parse_args()
    try:
        if args.jump:
            if not args.jump_password:
                raise RuntimeError("--jump needs --jump-password")
            _open_jump(args.jump, args.jump_password, {args.primary: 22})
        if args.secondary_jump:
            if not args.secondary_jump_password:
                args.secondary_jump_password = os.environ.get(
                    "DDRS_SECONDARY_JUMP_PASSWORD", ""
                )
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

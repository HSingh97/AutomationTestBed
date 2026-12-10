"""CPU and memory regression samples.

Six cases, polled every 5 seconds for a configurable duration.
CPU is the radio's sysInfoCPUUsage (the same value as /tmp/cpu_usage).
Memory is UCD-SNMP real RAM. Station count still uses wlanconfig; this
agent's SNMP tree has no SU table. SNMP, SSH, and the LuCI tunnel run on
this host. The BTS must be reachable here; there is no jump through another PC.

1. No station, web page closed
2. Station associated, web page closed
3. No station, web page open
4. Station associated, web page open
5. Station associated, web page open, throughput running
6. Station associated, web page closed, throughput running

The link is dropped by moving the BTS SSID off the CPE's SSID and restored
afterwards. The radio is not taken down with ``wifi down``. No-link cases
run first, then link cases, so the SSID changes only between those groups.
"""

from __future__ import annotations

import csv
import os
import queue
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from html import escape
from pathlib import Path

from utils.grafana_matrix_report import _REPORT_CSS, _device_chip, _status_pill
from utils.senao_branding import senao_logo_src

NOLINK_SSID = "UBR_CPU_NOLINK"
TREX_DL_MBPS = 80
TREX_UL_MBPS = 80
TREX_READY_S = 40
L2_DL_MBPS = 80
L2_UL_MBPS = 80
L2_FRAME_SIZE = 1518
_L2_RX_RE = re.compile(
    r"^\s*(DL|UL)\s+TX\s+[\d.]+\s+pps\s+[\d.]+\s+Mbps\s+\|\s+RX\s+[\d.]+\s+pps\s+([\d.]+)\s+Mbps"
)
_UCI_SSID_RE = re.compile(r"^(wireless\.\S+?)\.ssid='([^']*)'")
_UCI_KEY_RE = re.compile(r"^wireless\.[A-Za-z0-9_@\[\].-]+$")


@dataclass
class CpuMonitorConfig:
    lab_ssh: str = "qa-lab-01@10.0.150.116"
    lab_password: str = "senao1234#"
    device_password: str = "Sen@0ubRNwk$"
    gui_user: str = "root"
    bts_ip: str = "192.168.3.20"
    cpe_ip: str = "192.168.3.21"
    manage_link: bool = True
    snmp_community: str = "ubr@rw123"
    duration_s: int = 60
    poll_s: int = 5
    settle_s: int = 30
    wlan_iface: str = "ath1"
    restore_ssid: str = ""
    ssid_key: str = ""
    stand: str = "test-qa-lab-01"
    trex_server: str = "192.168.1.2"
    trex_script_deployed: bool = False
    traffic: str = "trex"
    dl_mbps: int = TREX_DL_MBPS
    ul_mbps: int = TREX_UL_MBPS
    l2_bts_iface: str = "enp4s0"
    l2_cpe_iface: str = "enp1s0"
    repo_root: Path = field(default_factory=lambda: Path(__file__).resolve().parent.parent)


@dataclass(frozen=True)
class CpuCase:
    """One condition inside REG_04. The case id stays REG_04 for every row."""

    case_id: str
    scenario: str
    title: str
    link_up: bool
    webpage_open: bool
    throughput: bool


CASES: tuple[CpuCase, ...] = (
    CpuCase("REG_04", "1", "No link, webpage closed", False, False, False),
    CpuCase("REG_04", "2", "Link up, webpage closed", True, False, False),
    CpuCase("REG_04", "3", "No link, webpage open", False, True, False),
    CpuCase("REG_04", "4", "Link up, webpage open", True, True, False),
    CpuCase("REG_04", "5", "Link up, webpage open, throughput", True, True, True),
    CpuCase("REG_04", "6", "Link up, webpage closed, throughput", True, False, True),
)


@dataclass
class CpuSample:
    t_s: int
    cpu_pct: float
    mem_used_pct: float
    mem_used_mb: float
    mem_total_mb: float
    dl_mbps: float | None = None
    ul_mbps: float | None = None
    cpe_cpu_pct: float | None = None
    cpe_mem_used_pct: float | None = None
    cpe_mem_used_mb: float | None = None
    cpe_mem_total_mb: float | None = None


@dataclass
class CpuCaseResult:
    case: CpuCase
    samples: list[CpuSample]
    started_at: str
    iperf_note: str = ""
    error: str = ""
    stations: int | None = None

    @property
    def ok(self) -> bool:
        return not self.error and bool(self.samples)


def run_local(cmd: list[str], *, timeout_s: int = 60) -> str:
    """Run a command on this host. Jenkins uses the TARGET_STAND node."""
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout_s,
        check=False,
    )
    out = proc.stdout or ""
    if proc.returncode != 0 and not out.strip():
        err = (proc.stderr or "").strip()
        raise RuntimeError(f"command failed (rc={proc.returncode}): {err[:240]}")
    return out


def require_bts_reachable(cfg: CpuMonitorConfig) -> None:
    """Fail when this machine cannot reach the BTS. There is no lab-PC hop."""
    host = socket.gethostname()
    if shutil.which("snmpget") is None:
        raise RuntimeError(f"snmpget is not installed on {host}")
    proc = subprocess.run(
        ["ping", "-c", "2", "-W", "2", cfg.bts_ip],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"BTS {cfg.bts_ip} is not reachable from {host}. "
            "CPU sampling runs on this node only."
        )
    print(f"[cpu] BTS {cfg.bts_ip} is reachable from {host}", flush=True)


def ssh_device(
    cfg: CpuMonitorConfig,
    device_ip: str,
    device_cmd: str,
    *,
    timeout_s: int = 45,
) -> str:
    cmd = [
        "sshpass",
        "-p",
        cfg.device_password,
        "ssh",
        "-o",
        "StrictHostKeyChecking=no",
        "-o",
        "UserKnownHostsFile=/dev/null",
        "-o",
        "LogLevel=ERROR",
        "-o",
        "ConnectTimeout=10",
        f"root@{device_ip}",
        device_cmd,
    ]
    return run_local(cmd, timeout_s=timeout_s)


def ssh_device_result(
    cfg: CpuMonitorConfig,
    device_ip: str,
    device_cmd: str,
    *,
    timeout_s: int = 45,
) -> tuple[int, str]:
    """Run one remote command and return its exit code. A dropped session is not hidden."""
    cmd = [
        "sshpass",
        "-p",
        cfg.device_password,
        "ssh",
        "-o",
        "StrictHostKeyChecking=no",
        "-o",
        "UserKnownHostsFile=/dev/null",
        "-o",
        "LogLevel=ERROR",
        "-o",
        "ConnectTimeout=10",
        f"root@{device_ip}",
        device_cmd,
    ]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout_s,
        check=False,
    )
    out = "\n".join(part.strip() for part in (proc.stdout, proc.stderr) if part and part.strip())
    return proc.returncode, out


# sysInfoCPUUsage. The agent returns the first field of /tmp/cpu_usage.
OID_CPU_USAGE = "1.3.6.1.4.1.14125.123.1.2.2.13.0"
# UCD-SNMP-MIB. Memory is real RAM, kB.
OID_MEM_TOTAL = "1.3.6.1.4.1.2021.4.5.0"
OID_MEM_AVAIL = "1.3.6.1.4.1.2021.4.6.0"


def parse_cpu_usage(raw: str) -> float:
    """Busy percent from sysInfoCPUUsage. The value is a DisplayString."""
    text = raw.strip().strip('"').strip("'")
    if "No Such" in text:
        raise ValueError(text)
    match = re.search(r"-?\d+(?:\.\d+)?", text)
    if not match:
        raise ValueError(f"no numeric CPU value in SNMP response: {text!r}")
    value = float(match.group(0))
    if value < 0 or value > 100:
        raise ValueError(f"CPU out of range 0-100: {value}")
    return round(value, 2)


def mem_used_from_kb(total_kb: int, avail_kb: int) -> tuple[float, float, float]:
    """Used percent and megabytes from SNMP total and available RAM."""
    if total_kb <= 0:
        raise ValueError(f"SNMP memory total is {total_kb}")
    used_kb = max(0, total_kb - max(0, avail_kb))
    return (
        round(100.0 * used_kb / total_kb, 1),
        round(used_kb / 1024.0, 1),
        round(total_kb / 1024.0, 1),
    )


def snmp_get(cfg: CpuMonitorConfig, oids: list[str], *, host: str | None = None) -> list[str]:
    """One snmpget from this host. Values only, in request order."""
    target = (host or cfg.bts_ip).strip()
    cmd = [
        "snmpget",
        "-v2c",
        "-c",
        cfg.snmp_community,
        "-Ovq",
        "-t",
        "2",
        "-r",
        "1",
        target,
        *oids,
    ]
    raw = run_local(cmd, timeout_s=20)
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    if len(lines) != len(oids) or any("No Such" in line or line.startswith("Timeout") for line in lines):
        raise RuntimeError(f"SNMP sample failed on {target}: {raw.strip()[:240]}")
    return lines


def read_cpu_mem(cfg: CpuMonitorConfig, *, host: str | None = None) -> tuple[float, float, float, float]:
    """CPU busy percent from sysInfoCPUUsage, and memory used from UCD-SNMP."""
    cpu_s, total_s, avail_s = snmp_get(cfg, [OID_CPU_USAGE, OID_MEM_TOTAL, OID_MEM_AVAIL], host=host)
    try:
        cpu = parse_cpu_usage(cpu_s)
        total_kb = int(float(total_s))
        avail_kb = int(float(avail_s))
    except ValueError as exc:
        raise RuntimeError(f"SNMP CPU/memory was not numeric: {cpu_s!r} {total_s!r} {avail_s!r}") from exc
    used_pct, used_mb, total_mb = mem_used_from_kb(total_kb, avail_kb)
    return cpu, used_pct, used_mb, total_mb


def read_cpe_cpu_mem(
    cfg: CpuMonitorConfig,
) -> tuple[float | None, float | None, float | None, float | None]:
    """Best-effort CPE CPU/memory over SNMP; returns Nones if CPE IP is unset or unreachable."""
    if not (cfg.cpe_ip or "").strip():
        return None, None, None, None
    try:
        return read_cpu_mem(cfg, host=cfg.cpe_ip)
    except Exception:
        return None, None, None, None


def read_station_count(cfg: CpuMonitorConfig) -> int:
    """Associated stations. This firmware does not expose that count over SNMP."""
    iface = cfg.wlan_iface
    raw = ssh_device(
        cfg,
        cfg.bts_ip,
        f"wlanconfig {iface} list sta 2>/dev/null | grep -c -E '^[0-9a-fA-F]{{2}}:' || true",
        timeout_s=20,
    )
    numbers = re.findall(r"\d+", raw)
    if not numbers:
        raise RuntimeError(f"station count was unreadable: {raw.strip()[:180]}")
    return int(numbers[-1])


def _mbps_text(value: float | None) -> str:
    return "—" if value is None else f"{value:.1f}"


def poll_cpu_mem(
    cfg: CpuMonitorConfig,
    *,
    settle_s: int | None = None,
) -> list[CpuSample]:
    """One SNMP sample every poll_s across duration_s, after settle_s is left unrecorded."""
    poll = max(1, int(cfg.poll_s))
    duration = max(poll, int(cfg.duration_s))
    settle = max(0, int(cfg.settle_s if settle_s is None else settle_s))
    if settle:
        print(f"  settle {settle}s before capture", flush=True)
        time.sleep(settle)
    points = max(1, duration // poll)
    samples: list[CpuSample] = []
    t0 = time.monotonic()
    for index in range(points):
        elapsed = time.monotonic() - t0
        cpu, mem_pct, mem_mb, mem_total = read_cpu_mem(cfg)
        cpe_cpu, cpe_mem_pct, cpe_mem_mb, cpe_mem_total = read_cpe_cpu_mem(cfg)
        samples.append(
            CpuSample(
                t_s=max(0, int(round(elapsed))),
                cpu_pct=cpu,
                mem_used_pct=mem_pct,
                mem_used_mb=mem_mb,
                mem_total_mb=mem_total,
                cpe_cpu_pct=cpe_cpu,
                cpe_mem_used_pct=cpe_mem_pct,
                cpe_mem_used_mb=cpe_mem_mb,
                cpe_mem_total_mb=cpe_mem_total,
            )
        )
        cpe_msg = (
            f" cpe_cpu={cpe_cpu}% cpe_mem={cpe_mem_pct}%"
            if cpe_cpu is not None
            else ""
        )
        print(
            f"  t={samples[-1].t_s}s bts_cpu={samples[-1].cpu_pct}% "
            f"bts_mem={samples[-1].mem_used_pct}%{cpe_msg}",
            flush=True,
        )
        if index + 1 < points:
            sleep_for = poll - (time.monotonic() - t0 - elapsed)
            if sleep_for > 0:
                time.sleep(sleep_for)
    return samples


def _essid(cfg: CpuMonitorConfig) -> str:
    raw = ssh_device(cfg, cfg.bts_ip, f"iwconfig {cfg.wlan_iface} 2>/dev/null", timeout_s=25)
    match = re.search(r'ESSID:"([^"]*)"', raw)
    return match.group(1).strip() if match else ""


def _ssid_key_for(cfg: CpuMonitorConfig, essid: str) -> str:
    raw = ssh_device(cfg, cfg.bts_ip, "uci show wireless", timeout_s=25)
    for line in raw.splitlines():
        match = _UCI_SSID_RE.match(line.strip())
        if match and match.group(2) == essid:
            key = match.group(1) + ".ssid"
            if _UCI_KEY_RE.match(key):
                return key
    index = re.search(r"(\d+)$", cfg.wlan_iface)
    device = f"wifi{index.group(1)}" if index else ""
    if device:
        for line in raw.splitlines():
            match = re.match(rf"^(wireless\..+)\.device='{re.escape(device)}'$", line.strip())
            if match:
                key = match.group(1) + ".ssid"
                if _UCI_KEY_RE.match(key):
                    return key
    raise RuntimeError(f"UCI SSID key for {essid!r} was not found")


def _ssid_change_pending(cfg: CpuMonitorConfig) -> bool:
    try:
        raw = ssh_device(cfg, cfg.bts_ip, "uci changes", timeout_s=20)
    except (RuntimeError, subprocess.TimeoutExpired):
        return True
    return ".ssid=" in raw


def _apply_ssid(cfg: CpuMonitorConfig, uci_key: str, ssid: str) -> None:
    if not _UCI_KEY_RE.match(uci_key):
        raise RuntimeError(f"refusing UCI key {uci_key!r}")
    # ucidyn set only stages the value. apply commits it and reloads the radio,
    # which can drop SSH. One shell command hid a failed apply behind echo.
    rc, out = ssh_device_result(
        cfg,
        cfg.bts_ip,
        f"ucidyn set {uci_key} {shlex.quote(ssid)}",
        timeout_s=40,
    )
    if rc != 0:
        raise RuntimeError(f"ucidyn set {ssid!r} failed (rc={rc}): {out[:240]}")
    last = ""
    for _attempt in (1, 2):
        try:
            rc, out = ssh_device_result(cfg, cfg.bts_ip, "ucidyn apply", timeout_s=120)
            last = f"rc={rc} {out[:180]}".strip()
            if rc != 0:
                print(f"[cpu] ucidyn apply connection closed ({last})", flush=True)
        except (RuntimeError, subprocess.TimeoutExpired) as exc:
            last = str(exc)[:180]
            print(f"[cpu] ucidyn apply connection closed ({last})", flush=True)
        if not _ssid_change_pending(cfg):
            return
        print("[cpu] SSID change is still pending, applying again", flush=True)
    raise RuntimeError(f"ucidyn apply left the SSID uncommitted ({last})")


def _wait_link(cfg: CpuMonitorConfig, *, essid: str, up: bool, timeout_s: int) -> None:
    deadline = time.monotonic() + timeout_s
    last = ""
    while time.monotonic() < deadline:
        try:
            seen = _essid(cfg)
            stations = read_station_count(cfg)
            last = f"essid={seen!r} sta={stations}"
            if seen == essid and stations is not None and (stations >= 1 if up else stations == 0):
                return
        except (RuntimeError, subprocess.TimeoutExpired) as exc:
            last = str(exc)[:180]
        time.sleep(5)
    state = "associated" if up else "clear of stations"
    raise RuntimeError(f"link did not become {state} on {essid!r} within {timeout_s}s ({last})")


def drop_link(cfg: CpuMonitorConfig) -> bool:
    """Move the BTS SSID so the CPE cannot associate. ath1 stays up.

    Returns True when the SSID was changed. A later no-link case leaves it.
    """
    current = _essid(cfg)
    if not current:
        raise RuntimeError(f"{cfg.wlan_iface} has no ESSID")
    if current != NOLINK_SSID:
        cfg.restore_ssid = current
        cfg.ssid_key = _ssid_key_for(cfg, current)
    elif cfg.ssid_key:
        stations = read_station_count(cfg)
        if stations == 0:
            print("[cpu] link already down, leaving the SSID unchanged", flush=True)
            return False
    if not cfg.ssid_key:
        raise RuntimeError("SSID UCI key is unknown")
    print(f"[cpu] dropping link: {cfg.restore_ssid or current} -> {NOLINK_SSID}", flush=True)
    _apply_ssid(cfg, cfg.ssid_key, NOLINK_SSID)
    _wait_link(cfg, essid=NOLINK_SSID, up=False, timeout_s=180)
    return True


def ensure_link(cfg: CpuMonitorConfig) -> bool:
    """Put the saved SSID back and wait for the CPE station.

    Returns True when the SSID was changed.
    """
    target = cfg.restore_ssid
    if not target:
        current = _essid(cfg)
        if current and current != NOLINK_SSID:
            cfg.restore_ssid = current
            target = current
        else:
            raise RuntimeError("original SSID was not recorded; refusing to guess")
    current = ""
    try:
        current = _essid(cfg)
    except (RuntimeError, subprocess.TimeoutExpired):
        current = ""
    snap_sta = None
    try:
        snap_sta = read_station_count(cfg)
    except (RuntimeError, subprocess.TimeoutExpired):
        snap_sta = None
    if (
        current == target
        and snap_sta is not None
        and snap_sta >= 1
        and not _ssid_change_pending(cfg)
    ):
        print(f"[cpu] link already up on {target}, leaving the SSID unchanged", flush=True)
        return False
    if not cfg.ssid_key:
        cfg.ssid_key = _ssid_key_for(cfg, current or target)
    print(f"[cpu] restoring link SSID {target}", flush=True)
    _apply_ssid(cfg, cfg.ssid_key, target)
    _wait_link(cfg, essid=target, up=True, timeout_s=150)
    return True


class WebPage:
    """LuCI left open through an SSH tunnel so the device keeps serving the page."""

    def __init__(self, cfg: CpuMonitorConfig) -> None:
        self.cfg = cfg
        self._tunnel: subprocess.Popen[str] | None = None
        self._playwright = None
        self._browser = None
        self._context = None
        self._page = None
        self.local_port = 18443

    def open(self) -> None:
        self._extend_session()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.local_port = int(sock.getsockname()[1])
        self._start_tunnel()
        from playwright.sync_api import sync_playwright

        self._playwright = sync_playwright().start()
        self._browser = self._playwright.chromium.launch(headless=True)
        self._context = self._browser.new_context(ignore_https_errors=True)
        self._page = self._context.new_page()
        self._submit_login()

    def _extend_session(self) -> None:
        """One login has to cover the webpage case. Do not sign in again later."""
        seconds = 1800
        cmd = (
            "uci -q get luci.sauth >/dev/null || uci set luci.sauth=internal; "
            f"uci set luci.sauth.sessiontime={seconds}; "
            "uci commit luci; "
            "uci get luci.sauth.sessiontime"
        )
        raw = ssh_device(self.cfg, self.cfg.bts_ip, cmd, timeout_s=30)
        shown = raw.strip().splitlines()[-1] if raw.strip() else str(seconds)
        print(f"[cpu] LuCI session time set to {shown}s", flush=True)

    def _submit_login(self) -> None:
        page = self._page
        if page is None:
            raise RuntimeError("LuCI page is not open")
        url = f"https://127.0.0.1:{self.local_port}/cgi-bin/luci/"
        page.goto(url, wait_until="domcontentloaded", timeout=30000)
        user = page.locator("input[name='luci_username']")
        if user.count() and user.first.is_visible():
            user.first.fill(self.cfg.gui_user)
            page.fill("input[name='luci_password']", self.cfg.device_password)
            page.press("input[name='luci_password']", "Enter")
            page.wait_for_timeout(4000)
        if "luci_username" in (page.content() or ""):
            shot = self.cfg.repo_root / "reports" / "artifacts" / "regression_cpu_login.png"
            shot.parent.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(shot))
            raise RuntimeError(f"LuCI login did not complete; screenshot {shot}")
        print(f"[cpu] webpage open at {page.url}", flush=True)

    def close(self) -> None:
        self._page = None
        self._context = None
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

    def _start_tunnel(self) -> None:
        cmd = [
            "sshpass",
            "-p",
            self.cfg.device_password,
            "ssh",
            "-N",
            "-o",
            "StrictHostKeyChecking=no",
            "-o",
            "UserKnownHostsFile=/dev/null",
            "-o",
            "ExitOnForwardFailure=yes",
            "-o",
            "ConnectTimeout=12",
            "-L",
            f"127.0.0.1:{self.local_port}:127.0.0.1:443",
            f"root@{self.cfg.bts_ip}",
        ]
        self._tunnel = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        time.sleep(1.5)
        if self._tunnel.poll() is not None:
            err = ""
            if self._tunnel.stderr is not None:
                err = self._tunnel.stderr.read()[:300]
            raise RuntimeError(f"SSH tunnel to LuCI failed: {err}")


def _latest_trex_rates(text: str) -> tuple[float | None, float | None]:
    from traffic.trex_runner import parse_trex_client_output

    parsed = parse_trex_client_output(text or "")
    live = parsed.get("live_samples") or []
    if not live:
        return None, None
    last = live[-1]
    return float(last["downlink"]["rx_mbps"]), float(last["uplink"]["rx_mbps"])


def _trex_endpoint(cfg: CpuMonitorConfig) -> dict[str, object]:
    """Same TRex host and QinQ tags the shaping job uses for this stand."""
    from config.defaults import TRAFFIC_DEFAULTS
    from utils.bench_config import profile_for_stand
    from utils.profile_manager import load_profile_bundle
    from utils.vlan_uci import qinq_tags_from_profile

    bundle = load_profile_bundle(
        profile_name=profile_for_stand(cfg.stand),
        local_ip=cfg.bts_ip,
        remote_ip=cfg.cpe_ip or None,
    )
    trex_cfg = dict((bundle.active.get("traffic") or {}).get("trex") or {})
    defaults = TRAFFIC_DEFAULTS["trex"]
    testbed = dict(bundle.active.get("testbed") or {})
    svlan, cvlan = qinq_tags_from_profile(testbed)
    return {
        "server": cfg.trex_server,
        "user": str(trex_cfg.get("user") or defaults["user"]),
        "password": str(trex_cfg.get("password") or defaults["password"]),
        "directory": str(trex_cfg.get("directory") or defaults["directory"]),
        "pythonpath": str(trex_cfg.get("pythonpath") or defaults["pythonpath"]),
        "client_script": str(trex_cfg.get("client_script") or defaults["client_script"]),
        "ports": str(trex_cfg.get("ports") or defaults["ports"]),
        "cores": int(trex_cfg.get("server_cores") or 1),
        "startup_s": int(trex_cfg.get("server_startup_s") or 25),
        "testbed": testbed,
        "svlan": svlan,
        "cvlan": cvlan,
    }


def capture_with_trex(cfg: CpuMonitorConfig, *, settle_s: int) -> tuple[list[CpuSample], str]:
    """Run one TRex pass at 80 Mbps each way and sample CPU only while it flows.

    Traffic is given 40 seconds to come up. CPU recording starts after that,
    and only once a downlink or uplink rate is present. t=0 is the first
    recorded sample. Both throughput cases use the same rates. The TRex server
    stays up for the next case.
    """
    from traffic.trex_runner import run_trex_stats_check

    endpoint = _trex_endpoint(cfg)
    poll = max(1, int(cfg.poll_s))
    capture_s = max(poll, int(cfg.duration_s))
    settle = max(0, int(settle_s))
    ready_at = float(settle + TREX_READY_S)
    samples: list[CpuSample] = []
    capture_started: float | None = None
    next_due = 0.0
    dl_offer = max(1, int(cfg.dl_mbps))
    ul_offer = max(1, int(cfg.ul_mbps))
    print(
        f"[cpu] TRex {endpoint['server']} DL {dl_offer} Mbps UL {ul_offer} Mbps",
        flush=True,
    )
    print(
        f"[cpu] waiting {TREX_READY_S}s for throughput, then capturing CPU for {capture_s}s",
        flush=True,
    )

    def on_progress(elapsed: float, text: str) -> None:
        nonlocal next_due, capture_started
        if elapsed + 0.2 < ready_at or (
            capture_started is not None and elapsed - capture_started > capture_s + 0.2
        ):
            return
        try:
            dl_mbps, ul_mbps = _latest_trex_rates(text)
        except Exception as exc:
            print(f"[cpu] sample failed: {exc}", flush=True)
            return
        if (dl_mbps or 0) <= 0 and (ul_mbps or 0) <= 0:
            return
        if capture_started is None:
            capture_started = elapsed
            next_due = elapsed
            print(
                f"[cpu] throughput is up after {int(elapsed)}s, CPU capture starts",
                flush=True,
            )
        if elapsed + 0.2 < next_due:
            return
        try:
            cpu, mem_pct, mem_mb, mem_total = read_cpu_mem(cfg)
        except Exception as exc:
            print(f"[cpu] sample failed: {exc}", flush=True)
            return
        cpe_cpu, cpe_mem_pct, cpe_mem_mb, cpe_mem_total = read_cpe_cpu_mem(cfg)
        sample = CpuSample(
            t_s=max(0, int(round(elapsed - capture_started))),
            cpu_pct=cpu,
            mem_used_pct=mem_pct,
            mem_used_mb=mem_mb,
            mem_total_mb=mem_total,
            dl_mbps=dl_mbps,
            ul_mbps=ul_mbps,
            cpe_cpu_pct=cpe_cpu,
            cpe_mem_used_pct=cpe_mem_pct,
            cpe_mem_used_mb=cpe_mem_mb,
            cpe_mem_total_mb=cpe_mem_total,
        )
        samples.append(sample)
        next_due += poll
        cpe_msg = (
            f" cpe_cpu={cpe_cpu}% cpe_mem={cpe_mem_pct}%"
            if cpe_cpu is not None
            else ""
        )
        print(
            f"  t={sample.t_s}s bts_cpu={sample.cpu_pct}% bts_mem={sample.mem_used_pct}%{cpe_msg} "
            f"dl={_mbps_text(dl_mbps)}Mbps ul={_mbps_text(ul_mbps)}Mbps",
            flush=True,
        )

    result = run_trex_stats_check(
        trex_server=str(endpoint["server"]),
        duration_s=settle + TREX_READY_S + capture_s,
        trex_user=str(endpoint["user"]),
        trex_password=str(endpoint["password"]),
        trex_dir=str(endpoint["directory"]),
        trex_pythonpath=str(endpoint["pythonpath"]),
        trex_client_script=str(endpoint["client_script"]),
        trex_ports=str(endpoint["ports"]),
        trex_server_cores=int(endpoint["cores"]),
        trex_server_startup_s=int(endpoint["startup_s"]),
        trex_su_count=1,
        trex_dl_bw=f"{dl_offer}M",
        trex_ul_bw=f"{ul_offer}M",
        trex_packet_size=1500,
        trex_direction="bidi",
        trex_protocol="udp",
        trex_svlan=endpoint["svlan"],
        trex_cvlan=endpoint["cvlan"],
        trex_qinq_enabled=endpoint["svlan"] is not None and endpoint["cvlan"] is not None,
        profile_tb=endpoint["testbed"],
        dut_sample_interval_s=poll,
        deploy_client_script=not cfg.trex_script_deployed,
        restart_only_if_down=True,
        on_progress=on_progress,
    )
    cfg.trex_script_deployed = True
    validation = dict(result.get("validation") or {})
    if not validation.get("passed"):
        raise RuntimeError(str(validation.get("reason") or "TRex throughput failed"))
    if not samples:
        raise RuntimeError("TRex capture recorded no CPU samples")
    if not any(row.dl_mbps is not None or row.ul_mbps is not None for row in samples):
        raise RuntimeError("TRex produced no downlink or uplink samples")
    dl_vals = [row.dl_mbps for row in samples if row.dl_mbps is not None]
    ul_vals = [row.ul_mbps for row in samples if row.ul_mbps is not None]
    note = (
        f"TRex DL {dl_offer}M UL {ul_offer}M"
        f" measured DL {_avg(dl_vals):.1f} UL {_avg(ul_vals):.1f}"
    )
    return samples, note


def release_cpu_trex(cfg: CpuMonitorConfig) -> None:
    """Stop the TRex server kept up across the throughput cases."""
    from traffic.trex_runner import release_kept_trex_servers, stop_remote_trex_servers

    endpoint = _trex_endpoint(cfg)
    release_kept_trex_servers()
    stop_remote_trex_servers(
        [str(endpoint["server"])],
        trex_user=str(endpoint["user"]),
        trex_password=str(endpoint["password"]),
    )


def _l2_rx_mbps(line: str) -> tuple[str, float] | None:
    match = _L2_RX_RE.search(line)
    if not match:
        return None
    return match.group(1), float(match.group(2))


def _stop_process_group(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            return
        proc.wait(timeout=5)


def capture_with_l2(cfg: CpuMonitorConfig, *, settle_s: int) -> tuple[list[CpuSample], str]:
    """Run the local L2 generator at 80 Mbps each way and sample CPU while it flows.

    The Viavi script sends VLAN-tagged Ethernet frames from the agent NICs.
    Traffic is given 40 seconds to come up. CPU recording starts after that,
    and only once a downlink or uplink rate is present. t=0 is the first
    recorded sample. Both throughput cases use the same rate.
    """
    script = cfg.repo_root / "scripts" / "viavi_p2p_traffic_test.py"
    if not script.is_file():
        raise RuntimeError(f"L2 generator is missing: {script}")
    for iface in (cfg.l2_bts_iface, cfg.l2_cpe_iface):
        if not Path(f"/sys/class/net/{iface}").exists():
            raise RuntimeError(f"L2 interface {iface} is not on this host")
    poll = max(1, int(cfg.poll_s))
    capture_s = max(poll, int(cfg.duration_s))
    settle = max(0, int(settle_s))
    ready_at = float(settle + TREX_READY_S)
    duration = settle + TREX_READY_S + capture_s
    dl_offer = max(1, int(cfg.dl_mbps))
    ul_offer = max(1, int(cfg.ul_mbps))
    cmd = [
        sys.executable,
        "-u",
        str(script),
        "--test",
        "fixed",
        "--mode",
        "bidir",
        "--frame-sizes",
        str(L2_FRAME_SIZE),
        "--rate-mbps",
        str(dl_offer),
        "--duration",
        str(duration),
        "--stats-interval",
        str(poll),
        "--bts",
        cfg.l2_bts_iface,
        "--cpe",
        cfg.l2_cpe_iface,
        "--idle-secs",
        "0",
        "--buffer",
        "2",
        "--max-loss-pct",
        "100",
        "--max-lat-ms",
        "100000",
        "--max-jitter-ms",
        "100000",
        "--no-export",
    ]
    if os.geteuid() != 0:
        cmd = ["sudo", "-n", *cmd]
    print(
        f"[cpu] L2 {cfg.l2_bts_iface}->{cfg.l2_cpe_iface} "
        f"DL {dl_offer} Mbps UL {ul_offer} Mbps VLAN 21 {L2_FRAME_SIZE}B",
        flush=True,
    )
    print(
        f"[cpu] waiting {TREX_READY_S}s for throughput, then capturing CPU for {capture_s}s",
        flush=True,
    )
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        start_new_session=True,
    )
    samples: list[CpuSample] = []
    capture_started: float | None = None
    next_due = 0.0
    dl_mbps: float | None = None
    ul_mbps: float | None = None
    tail: list[str] = []
    lines: queue.Queue[str | None] = queue.Queue()

    def _read() -> None:
        assert proc.stdout is not None
        for raw in proc.stdout:
            lines.put(raw.rstrip("\n"))
        lines.put(None)

    threading.Thread(target=_read, daemon=True).start()
    started = time.monotonic()
    deadline = started + duration + 90
    try:
        while True:
            try:
                line = lines.get(timeout=1)
            except queue.Empty:
                if time.monotonic() > deadline:
                    raise RuntimeError("L2 generator produced no output before the deadline")
                if proc.poll() is not None and lines.empty():
                    break
                continue
            if line is None:
                break
            print(line, flush=True)
            tail.append(line)
            del tail[:-30]
            parsed = _l2_rx_mbps(line)
            if parsed is None or parsed[0] != "UL":
                if parsed is not None:
                    dl_mbps = parsed[1]
                continue
            ul_mbps = parsed[1]
            elapsed = time.monotonic() - started
            if elapsed + 0.2 < ready_at or (
                capture_started is not None and elapsed - capture_started > capture_s + 0.2
            ):
                continue
            if (dl_mbps or 0) <= 0 and (ul_mbps or 0) <= 0:
                continue
            if capture_started is None:
                capture_started = elapsed
                next_due = elapsed
                print(
                    f"[cpu] throughput is up after {int(elapsed)}s, CPU capture starts",
                    flush=True,
                )
            if elapsed + 0.2 < next_due:
                continue
            try:
                cpu, mem_pct, mem_mb, mem_total = read_cpu_mem(cfg)
            except Exception as exc:
                print(f"[cpu] sample failed: {exc}", flush=True)
                continue
            sample = CpuSample(
                t_s=max(0, int(round(elapsed - capture_started))),
                cpu_pct=cpu,
                mem_used_pct=mem_pct,
                mem_used_mb=mem_mb,
                mem_total_mb=mem_total,
                dl_mbps=dl_mbps,
                ul_mbps=ul_mbps,
            )
            samples.append(sample)
            next_due += poll
            print(
                f"  t={sample.t_s}s cpu={sample.cpu_pct}% mem={sample.mem_used_pct}% "
                f"dl={_mbps_text(dl_mbps)}Mbps ul={_mbps_text(ul_mbps)}Mbps",
                flush=True,
            )
    finally:
        _stop_process_group(proc)
    if not samples:
        detail = tail[-1] if tail else "no output"
        raise RuntimeError(f"L2 capture recorded no CPU samples ({detail})")
    if not any(row.dl_mbps is not None or row.ul_mbps is not None for row in samples):
        raise RuntimeError("L2 generator produced no downlink or uplink samples")
    dl_vals = [row.dl_mbps for row in samples if row.dl_mbps is not None]
    ul_vals = [row.ul_mbps for row in samples if row.ul_mbps is not None]
    note = (
        f"L2 DL {dl_offer}M UL {ul_offer}M {L2_FRAME_SIZE}B VLAN 21"
        f" measured DL {_avg(dl_vals):.1f} UL {_avg(ul_vals):.1f}"
    )
    return samples, note


def _check_link_state(case: CpuCase, stations: int) -> None:
    if case.link_up and stations < 1:
        raise RuntimeError(
            f"{case.case_id} scenario {case.scenario}: no station was associated (sta={stations})"
        )
    if not case.link_up and stations != 0:
        raise RuntimeError(
            f"{case.case_id} scenario {case.scenario}: a station was associated (sta={stations})"
        )


def order_cases(cases: list[CpuCase]) -> list[CpuCase]:
    """No-link cases first, then link cases. Order inside each group is kept."""
    return [case for case in cases if not case.link_up] + [case for case in cases if case.link_up]


def run_cpu_case(
    cfg: CpuMonitorConfig,
    case: CpuCase,
    *,
    restore_after: bool = True,
) -> CpuCaseResult:
    print(
        f"[cpu] {case.case_id} scenario {case.scenario} {case.title} "
        f"for {cfg.duration_s}s every {cfg.poll_s}s",
        flush=True,
    )
    started = datetime.now().isoformat(timespec="seconds")
    web: WebPage | None = None
    samples: list[CpuSample] = []
    note = ""
    stations: int | None = None
    try:
        changed = False
        if cfg.manage_link:
            if case.link_up:
                changed = ensure_link(cfg)
            else:
                changed = drop_link(cfg)
        else:
            print("[cpu] CPE IP is empty — leaving the SSID unchanged", flush=True)
        if case.webpage_open:
            web = WebPage(cfg)
            web.open()
        # The long wait follows an SSID change. The next case in the same
        # group keeps that SSID and starts recording.
        settle_s = cfg.settle_s if changed or not cfg.manage_link else 0
        if cfg.manage_link and not changed:
            print("[cpu] SSID unchanged, capture starts without another wait", flush=True)
        if case.throughput and cfg.traffic == "l2":
            samples, note = capture_with_l2(cfg, settle_s=settle_s)
        elif case.throughput:
            samples, note = capture_with_trex(cfg, settle_s=settle_s)
        else:
            samples = poll_cpu_mem(cfg, settle_s=settle_s)
        stations = read_station_count(cfg)
        print(f"[cpu] stations {stations}", flush=True)
        if cfg.manage_link:
            _check_link_state(case, stations)
        return CpuCaseResult(
            case=case,
            samples=samples,
            started_at=started,
            iperf_note=note,
            stations=stations,
        )
    except Exception as exc:
        return CpuCaseResult(
            case=case,
            samples=samples,
            started_at=started,
            iperf_note=note,
            error=str(exc),
            stations=stations,
        )
    finally:
        if web is not None:
            web.close()
        if restore_after and cfg.manage_link:
            try:
                ensure_link(cfg)
            except Exception as exc:
                print(f"[cpu] restore link failed: {exc}", flush=True)


def _avg(values: list[float], ndigits: int = 1) -> float:
    return round(sum(values) / len(values), ndigits) if values else 0.0


_CASE_COLORS = ("#2563eb", "#d97706", "#059669", "#db2777", "#7c3aed", "#0891b2")


def _version_text(raw: str) -> str:
    for line in raw.replace("\r", "").splitlines():
        line = line.strip().split("---", 1)[0].strip()
        if line and not line.startswith("cat "):
            return line
    return ""


def _read_fw(cfg: CpuMonitorConfig, ip: str) -> str:
    try:
        raw = ssh_device(cfg, ip, "cat /etc/version 2>/dev/null", timeout_s=20)
    except (RuntimeError, subprocess.TimeoutExpired):
        raw = ""
    found = _version_text(raw)
    if found:
        return found
    if ip == cfg.cpe_ip:
        found = _read_cpe_fw_link_local(cfg)
        if found:
            return found
    return "—"


def _associated_sta_prefixes(cfg: CpuMonitorConfig) -> set[str]:
    """First five MAC octets of stations on the BTS radio."""
    try:
        raw = ssh_device(
            cfg,
            cfg.bts_ip,
            f"wlanconfig {cfg.wlan_iface} list sta 2>/dev/null",
            timeout_s=20,
        )
    except (RuntimeError, subprocess.TimeoutExpired):
        return set()
    prefixes: set[str] = set()
    for line in raw.splitlines():
        mac = line.split()[0].lower() if line.split() else ""
        if re.fullmatch(r"[0-9a-f]{2}(?::[0-9a-f]{2}){5}", mac):
            prefixes.add(":".join(mac.split(":")[:5]))
    return prefixes


def _read_cpe_fw_link_local(cfg: CpuMonitorConfig) -> str:
    """CPE /etc/version when its management IPv4 does not answer.

    The station can stay associated while br-lan is on another address.
    This host may still have the CPE ethernet as an IPv6 link-local neighbor.
    Only a neighbor that shares the associated station's MAC prefix is used,
    so another radio on the same switch is not reported as this CPE.
    """
    prefixes = _associated_sta_prefixes(cfg)
    if not prefixes:
        return ""
    try:
        v6 = run_local(["ip", "-6", "neigh", "show"], timeout_s=15)
    except (RuntimeError, subprocess.TimeoutExpired):
        return ""
    for line in v6.splitlines():
        parts = line.split()
        if not parts or not parts[0].startswith("fe80:") or "lladdr" not in parts or "dev" not in parts:
            continue
        mac = parts[parts.index("lladdr") + 1].lower()
        if ":".join(mac.split(":")[:5]) not in prefixes:
            continue
        dev = parts[parts.index("dev") + 1]
        target = f"{parts[0].split('%', 1)[0]}%{dev}"
        try:
            raw = ssh_device(cfg, target, "cat /etc/version 2>/dev/null", timeout_s=20)
        except (RuntimeError, subprocess.TimeoutExpired):
            continue
        found = _version_text(raw)
        if found:
            return found
    return ""


def _axis_ticks(max_t: int) -> list[int]:
    """A few x labels, far enough apart that a 20-minute axis stays readable."""
    if max_t <= 0:
        return [0]
    raw_step = max_t / 5
    step = next(
        (item for item in (10, 15, 30, 60, 120, 180, 300, 600, 900, 1200, 1800) if item >= raw_step),
        max(int(raw_step), 1),
    )
    ticks = list(range(0, max_t + 1, step))
    if ticks[-1] != max_t:
        if max_t - ticks[-1] < step * 0.75:
            ticks[-1] = max_t
        else:
            ticks.append(max_t)
    return ticks


def _cpu_svg(
    series: list[tuple[str, list[CpuSample], str]],
    *,
    title: str,
    scenario_ids: list[str] | None = None,
) -> str:
    """Inline CPU % line chart. series items are (label, samples, color)."""
    drawn = [(label, rows, color) for label, rows, color in series if rows]
    if not drawn:
        return ""
    width, height = 760, 280
    left, right, top, bottom = 58, 18, 36, 48
    plot_w = width - left - right
    plot_h = height - top - bottom
    max_t = max(row.t_s for _, rows, _ in drawn for row in rows) or 1

    def x_of(t_s: int) -> float:
        return left + (t_s / max_t) * plot_w

    def y_of(cpu: float) -> float:
        return top + (1.0 - (max(0.0, min(100.0, cpu)) / 100.0)) * plot_h

    grid: list[str] = []
    for pct in (0, 25, 50, 75, 100):
        y = y_of(pct)
        grid.append(
            f"<line x1='{left}' y1='{y:.1f}' x2='{width - right}' y2='{y:.1f}' stroke='#e2e8f0'/>"
            f"<text x='{left - 8}' y='{y + 4:.1f}' text-anchor='end' font-size='16' fill='#64748b'>{pct}</text>"
        )
    lines: list[str] = []
    legend: list[str] = []
    for index, (label, rows, color) in enumerate(drawn):
        points = " ".join(f"{x_of(row.t_s):.1f},{y_of(row.cpu_pct):.1f}" for row in rows)
        lines.append(
            f"<polyline fill='none' stroke='{color}' stroke-width='2' points='{points}'/>"
        )
        last = rows[-1]
        lines.append(
            f"<circle cx='{x_of(last.t_s):.1f}' cy='{y_of(last.cpu_pct):.1f}' r='3' fill='{color}'/>"
        )
        scenario = ""
        if scenario_ids and index < len(scenario_ids):
            scenario = scenario_ids[index]
        click = (
            f" type='button' data-scenario='{escape(scenario)}'"
            if scenario
            else " type='button'"
        )
        legend.append(
            f"<button class='legend-item'{click}>"
            f"<span class='swatch' style='background:{color}'></span>"
            f"<span>{escape(label)}</span></button>"
        )
        if index == 0:
            for tick in _axis_ticks(max_t):
                grid.append(
                    f"<text x='{x_of(tick):.1f}' y='{height - 10}' text-anchor='middle' "
                    f"font-size='16' fill='#64748b'>{tick}s</text>"
                )
    title_html = f"<div class='chart-title'>{escape(title)}</div>" if title else ""
    label = escape(title or "CPU %")
    return (
        f"<div class='chart'>{title_html}"
        f"<svg viewBox='0 0 {width} {height}' width='100%' role='img' aria-label='{label}'>"
        + "".join(grid)
        + f"<text x='{left}' y='{top - 8}' font-size='16' fill='#64748b'>CPU %</text>"
        + "".join(lines)
        + "</svg><div class='legend'>"
        + "".join(legend)
        + "</div></div>"
    )


def _tput_svg(samples: list[CpuSample]) -> str:
    """Downlink and uplink Mbps across the same capture as the CPU samples."""
    rows = [row for row in samples if row.dl_mbps is not None or row.ul_mbps is not None]
    if not rows:
        return ""
    width, height = 760, 280
    left, right, top, bottom = 58, 18, 36, 48
    plot_w = width - left - right
    plot_h = height - top - bottom
    max_t = max(row.t_s for row in rows) or 1
    observed = [value for row in rows for value in (row.dl_mbps, row.ul_mbps) if value is not None]
    max_rate = max(float(TREX_DL_MBPS), max(observed) if observed else float(TREX_DL_MBPS))

    def x_of(t_s: int) -> float:
        return left + (t_s / max_t) * plot_w

    def y_of(mbps: float) -> float:
        return top + (1.0 - (max(0.0, mbps) / max_rate)) * plot_h

    grid: list[str] = []
    for mbps in (0, max_rate / 2, max_rate):
        y = y_of(mbps)
        grid.append(
            f"<line x1='{left}' y1='{y:.1f}' x2='{width - right}' y2='{y:.1f}' stroke='#e2e8f0'/>"
            f"<text x='{left - 8}' y='{y + 4:.1f}' text-anchor='end' font-size='16' fill='#64748b'>"
            f"{mbps:.0f}</text>"
        )
    target_y = y_of(float(TREX_DL_MBPS))
    grid.append(
        f"<line x1='{left}' y1='{target_y:.1f}' x2='{width - right}' y2='{target_y:.1f}' "
        "stroke='#94a3b8' stroke-dasharray='4 4'/>"
    )
    lines: list[str] = []
    for label, color, attr in (("DL", "#2563eb", "dl_mbps"), ("UL", "#d97706", "ul_mbps")):
        points = [
            (row.t_s, getattr(row, attr))
            for row in rows
            if getattr(row, attr) is not None
        ]
        if not points:
            continue
        drawn = " ".join(f"{x_of(t_s):.1f},{y_of(mbps):.1f}" for t_s, mbps in points)
        lines.append(f"<polyline fill='none' stroke='{color}' stroke-width='2' points='{drawn}'/>")
    for tick in _axis_ticks(max_t):
        grid.append(
            f"<text x='{x_of(tick):.1f}' y='{height - 10}' text-anchor='middle' "
            f"font-size='16' fill='#64748b'>{tick}s</text>"
        )
    return (
        "<div class='chart'><div class='chart-title'>Throughput Mbps</div>"
        f"<svg viewBox='0 0 {width} {height}' width='100%' role='img' aria-label='Throughput Mbps'>"
        + "".join(grid)
        + f"<text x='{left}' y='{top - 8}' font-size='16' fill='#64748b'>Mbps</text>"
        + "".join(lines)
        + "</svg><div class='legend'>"
        "<span class='legend-item'><span class='swatch' style='background:#2563eb'></span>"
        "<span>Downlink</span></span>"
        "<span class='legend-item'><span class='swatch' style='background:#d97706'></span>"
        "<span>Uplink</span></span>"
        "<span class='legend-item'><span class='swatch' style='background:#94a3b8'></span>"
        f"<span>{TREX_DL_MBPS} Mbps target</span></span>"
        "</div></div>"
    )


_CPU_EXTRA_CSS = """
    .hero-shell {
      background: linear-gradient(135deg, #0f172a 0%, #1e3a8a 60%, #2563eb 100%);
      border: none;
      color: #fff;
    }
    .hero-top {
      background: transparent;
      border-bottom: 1px solid rgba(255,255,255,.18);
    }
    .hero-eyebrow { color: rgba(255,255,255,.78); }
    .hero h1 { color: #fff; }
    .hero-time { color: rgba(255,255,255,.82); }
    .meta-chip {
      background: rgba(255,255,255,.12);
      color: #fff;
      border-color: rgba(255,255,255,.28);
    }
    .overview-strip { background: rgba(255,255,255,.08); }
    .fw-pill {
      display: inline-block;
      padding: 4px 10px;
      border-radius: 999px;
      background: #ecfdf5;
      color: #047857;
      border: 1px solid #a7f3d0;
      font-family: ui-monospace, Consolas, monospace;
      font-size: 12px;
      font-weight: 700;
    }
    .panel h2 {
      font-size: 18px;
      letter-spacing: 0;
      text-transform: none;
      color: var(--ink);
    }
    .panel-desc { font-size: 15px; color: var(--muted); }
    table.data-table { font-size: 15px; }
    table.data-table thead th {
      font-size: 12px;
      letter-spacing: 0.04em;
      text-transform: none;
    }
    table.data-table td.mono { font-size: 14px; }
    .pill { font-size: 12px; padding: 5px 11px; }
    details.scenario {
      background: var(--surface);
      border: 1px solid var(--line);
      border-radius: var(--radius);
      box-shadow: var(--shadow-sm);
      overflow: hidden;
    }
    details.scenario > summary {
      display: flex;
      align-items: center;
      gap: 8px;
      padding: 16px 20px;
      cursor: pointer;
      list-style: none;
      font-size: 16px;
      font-weight: 600;
      color: var(--ink);
    }
    details.scenario > summary::-webkit-details-marker { display: none; }
    details.scenario > summary::before {
      content: "▸";
      color: var(--muted);
      margin-right: 10px;
      font-size: 14px;
    }
    details.scenario[open] > summary::before { content: "▾"; }
    details.scenario[open] > summary { border-bottom: 1px solid var(--line); }
    .scenario-title { display: flex; align-items: center; min-width: 0; flex: 1; }
    .scenario-meta {
      display: flex;
      align-items: center;
      gap: 12px;
      margin-left: auto;
      font-size: 14px;
      font-weight: 500;
      color: var(--muted);
      white-space: nowrap;
    }
    .scenario-body { padding: 8px 20px 18px; }
    details.samples { margin-top: 12px; }
    details.samples > summary {
      cursor: pointer;
      font-size: 14px;
      font-weight: 600;
      color: #1e3a8a;
      padding: 8px 0;
    }
    details.samples .table-scroll { max-height: 320px; }
    .chart {
      margin: 8px auto 0;
    }
    .chart svg {
      display: block;
      width: 100%;
      max-width: 860px;
      height: auto;
      margin: 0 auto;
    }
    .chart svg text {
      font-size: 16px;
      font-family: "Figtree", system-ui, sans-serif;
    }
    .legend {
      display: flex;
      flex-wrap: wrap;
      gap: 8px 22px;
      margin-top: 14px;
      max-width: none;
    }
    .legend-item {
      display: inline-flex;
      align-items: center;
      gap: 8px;
      margin: 0;
      padding: 4px 2px;
      border: 0;
      background: transparent;
      color: var(--ink);
      font: inherit;
      font-size: 15px;
      font-weight: 600;
      line-height: 1.3;
      white-space: nowrap;
      cursor: pointer;
    }
    .legend-item:hover { color: #1e3a8a; }
    tr.scenario-jump { cursor: pointer; }
    tr.scenario-jump:hover td { background: #eff6ff; }
    .swatch { display: inline-block; width: 14px; height: 14px; border-radius: 3px; flex: 0 0 auto; }
    .chart-title { font-size: 16px; font-weight: 600; margin-bottom: 8px; color: var(--ink); }
    .note-fail { color: var(--bad); font-weight: 600; }
"""


def write_cpu_report(cfg: CpuMonitorConfig, results: list[CpuCaseResult]) -> Path:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    when = datetime.now().strftime("%Y-%m-%d %H:%M")
    out_dir = cfg.repo_root / "reports" / "artifacts"
    out_dir.mkdir(parents=True, exist_ok=True)
    html_path = out_dir / f"CPU_Report_{stamp}_Grafana.html"
    csv_path = out_dir / f"CPU_Report_{stamp}.csv"
    bts_fw = _read_fw(cfg, cfg.bts_ip)
    cpe_fw = _read_fw(cfg, cfg.cpe_ip)
    passed = sum(1 for result in results if result.ok)
    failed = len(results) - passed
    pass_cls = "ok" if failed == 0 and results else "bad" if passed == 0 else "warn"
    csv_rows = [[
        "case", "scenario", "title", "t_s", "cpu_pct", "mem_used_pct",
        "mem_used_mb", "mem_total_mb", "cpe_cpu_pct", "cpe_mem_used_pct",
        "cpe_mem_used_mb", "cpe_mem_total_mb", "dl_mbps", "ul_mbps", "stations",
    ]]
    summary_rows: list[str] = []
    detail_blocks: list[str] = []
    # A partial run is numbered from 1 in the order it ran. The catalog
    # numbers (5 and 6 for the throughput cases) stay only when every case ran.
    renumber = len(results) != len(CASES)
    shown_ids = [
        str(index + 1) if renumber else result.case.scenario
        for index, result in enumerate(results)
    ]
    for index, result in enumerate(results):
        shown = shown_ids[index]
        cpu_vals = [row.cpu_pct for row in result.samples]
        mem_vals = [row.mem_used_pct for row in result.samples]
        cpe_cpu_vals = [row.cpe_cpu_pct for row in result.samples if row.cpe_cpu_pct is not None]
        cpe_mem_vals = [row.cpe_mem_used_pct for row in result.samples if row.cpe_mem_used_pct is not None]
        status = "PASS" if result.ok else "FAIL"
        row_cls = "row-pass" if result.ok else "row-fail"
        cpu_txt = (
            f"{min(cpu_vals):.2f} / {_avg(cpu_vals, 2):.2f} / {max(cpu_vals):.2f}"
            if cpu_vals
            else "—"
        )
        mem_txt = f"{_avg(mem_vals):.1f}" if mem_vals else "—"
        cpe_cpu_txt = (
            f"{min(cpe_cpu_vals):.2f} / {_avg(cpe_cpu_vals, 2):.2f} / {max(cpe_cpu_vals):.2f}"
            if cpe_cpu_vals
            else "—"
        )
        cpe_mem_txt = f"{_avg(cpe_mem_vals):.1f}" if cpe_mem_vals else "—"
        link = "Up" if result.case.link_up else "Down"
        page = "Open" if result.case.webpage_open else "Closed"
        traffic = "Yes" if result.case.throughput else "No"
        sta_txt = "—" if result.stations is None else str(result.stations)
        dl_vals = [row.dl_mbps for row in result.samples if row.dl_mbps is not None]
        ul_vals = [row.ul_mbps for row in result.samples if row.ul_mbps is not None]
        dl_txt = f"{_avg(dl_vals):.1f}" if dl_vals else "—"
        ul_txt = f"{_avg(ul_vals):.1f}" if ul_vals else "—"
        summary_rows.append(
            f"<tr class='{row_cls} scenario-jump' data-scenario='{escape(shown)}'>"
            f"<td class='mono'>{escape(shown)}</td>"
            f"<td>{escape(result.case.title)}</td>"
            f"<td>{link}</td><td>{page}</td><td>{traffic}</td>"
            f"<td class='mono'>{cpu_txt}</td>"
            f"<td class='mono'>{mem_txt}</td>"
            f"<td class='mono'>{cpe_cpu_txt}</td>"
            f"<td class='mono'>{cpe_mem_txt}</td>"
            f"<td class='mono'>{dl_txt}</td>"
            f"<td class='mono'>{ul_txt}</td>"
            f"<td class='mono'>{sta_txt}</td>"
            f"<td>{_status_pill(status)}</td>"
            "</tr>"
        )
        show_mem_mb = any(row.mem_total_mb for row in result.samples)
        sample_rows = []
        for row in result.samples:
            csv_rows.append([
                result.case.case_id,
                shown,
                result.case.title,
                row.t_s,
                row.cpu_pct,
                row.mem_used_pct,
                row.mem_used_mb,
                row.mem_total_mb,
                "" if row.cpe_cpu_pct is None else row.cpe_cpu_pct,
                "" if row.cpe_mem_used_pct is None else row.cpe_mem_used_pct,
                "" if row.cpe_mem_used_mb is None else row.cpe_mem_used_mb,
                "" if row.cpe_mem_total_mb is None else row.cpe_mem_total_mb,
                "" if row.dl_mbps is None else row.dl_mbps,
                "" if row.ul_mbps is None else row.ul_mbps,
                "" if result.stations is None else result.stations,
            ])
            mem_cell = f"<td class='mono'>{row.mem_used_mb}</td>" if show_mem_mb else ""
            cpe_cpu_cell = "—" if row.cpe_cpu_pct is None else str(row.cpe_cpu_pct)
            cpe_mem_cell = "—" if row.cpe_mem_used_pct is None else str(row.cpe_mem_used_pct)
            sample_rows.append(
                "<tr>"
                f"<td class='mono'>{row.t_s}</td><td class='mono'>{row.cpu_pct}</td>"
                f"<td class='mono'>{row.mem_used_pct}</td>{mem_cell}"
                f"<td class='mono'>{cpe_cpu_cell}</td><td class='mono'>{cpe_mem_cell}</td>"
                f"<td class='mono'>{_mbps_text(row.dl_mbps)}</td>"
                f"<td class='mono'>{_mbps_text(row.ul_mbps)}</td>"
                "</tr>"
            )
        color = _CASE_COLORS[index % len(_CASE_COLORS)]
        chart = _cpu_svg(
            [(f"{shown}. {result.case.title}", result.samples, color)],
            title="",
            scenario_ids=[shown],
        )
        tput_chart = _tput_svg(result.samples)
        note = f"<p>{escape(result.iperf_note)}</p>" if result.iperf_note else ""
        err = f"<p class='note-fail'>{escape(result.error)}</p>" if result.error else ""
        mem_head = "<th>BTS Mem MB</th>" if show_mem_mb else ""
        tput_meta = ""
        if dl_vals or ul_vals:
            tput_meta = f" · DL {escape(dl_txt)} / UL {escape(ul_txt)} Mbps"
        cpe_meta = f" · CPE CPU {escape(cpe_cpu_txt)}%" if cpe_cpu_vals else ""
        detail_blocks.append(
            f"<details class='scenario span-12' id='scenario-{escape(shown)}'>"
            f"<summary>"
            f"<span class='scenario-title'><span class='swatch' style='background:{color}'></span>"
            f"Scenario {escape(shown)} — {escape(result.case.title)}</span>"
            f"<span class='scenario-meta'>BTS CPU {escape(cpu_txt)}% · mem {escape(mem_txt)}%"
            f"{cpe_meta}{tput_meta} · sta {escape(sta_txt)} {_status_pill(status)}</span>"
            f"</summary>"
            f"<div class='scenario-body'>{note}{err}{chart}{tput_chart}"
            f"<details class='samples'><summary>Samples ({len(result.samples)})</summary>"
            f"<div class='table-scroll'><table class='data-table'>"
            f"<thead><tr><th>t (s)</th><th>BTS CPU %</th><th>BTS Mem %</th>{mem_head}"
            f"<th>CPE CPU %</th><th>CPE Mem %</th><th>DL Mbps</th><th>UL Mbps</th></tr></thead>"
            f"<tbody>{''.join(sample_rows)}</tbody></table></div></details></div></details>"
        )
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        csv.writer(handle).writerows(csv_rows)
    overview = _cpu_svg(
        [
            (
                f"{shown_ids[index]}. {result.case.title}",
                result.samples,
                _CASE_COLORS[index % len(_CASE_COLORS)],
            )
            for index, result in enumerate(results)
        ],
        title="",
        scenario_ids=shown_ids,
    )
    sampled_for = max(
        (row.t_s for result in results for row in result.samples),
        default=cfg.duration_s,
    )
    cpu_avgs = [
        _avg([row.cpu_pct for row in result.samples], 2)
        for result in results
        if result.samples
    ]
    avg_cpu = _avg(cpu_avgs) if cpu_avgs else 0.0
    logo = senao_logo_src()
    page = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width, initial-scale=1"/>
  <title>UBR REG_04 CPU utilization</title>
  <link rel="preconnect" href="https://fonts.googleapis.com"/>
  <link href="https://fonts.googleapis.com/css2?family=Figtree:wght@400;500;600;700&family=Fraunces:opsz,wght@9..144,500;9..144,600&display=swap" rel="stylesheet"/>
  <style>
{_REPORT_CSS}
{_CPU_EXTRA_CSS}
  </style>
</head>
<body>
  <header class="hero">
    <div class="hero-shell">
      <div class="hero-top">
        <div>
          <div class="hero-brand">
            <div class="hero-logo">
              <img src="{logo}" alt="Senao Networks"/>
            </div>
            <div>
              <div class="hero-eyebrow">Senao CPU utilization report</div>
              <h1>REG_04 CPU Utilization</h1>
            </div>
          </div>
          <div class="hero-meta">
            <span class="meta-chip">BTS {escape(cfg.bts_ip)}</span>
            <span class="meta-chip">BTS FW {escape(bts_fw)}</span>
            <span class="meta-chip">CPE {escape(cfg.cpe_ip)}</span>
            <span class="meta-chip">CPE FW {escape(cpe_fw)}</span>
            <span class="meta-chip">{cfg.poll_s}s poll · {sampled_for}s each{f" · {cfg.settle_s}s settle" if cfg.settle_s else ""}</span>
          </div>
        </div>
        <div class="hero-status">
          <div class="hero-badge {pass_cls}">{passed}/{len(results)} passed</div>
          <div class="hero-time">{escape(when)}</div>
        </div>
      </div>
      <div class="overview-strip">
        <article class="ov-card tone-{pass_cls}">
          <div class="ov-label">REG_04</div>
          <div class="ov-value">{passed}<span>/{len(results)}</span></div>
          <div class="ov-sub">{failed} scenario(s) failed</div>
        </article>
        <article class="ov-card">
          <div class="ov-label">CPU average</div>
          <div class="ov-value">{avg_cpu:.2f}<span>%</span></div>
          <div class="ov-sub">mean of scenario averages</div>
        </article>
        <article class="ov-card">
          <div class="ov-label">Firmware</div>
          <div class="ov-value" style="font-size:22px">{escape(bts_fw)}</div>
          <div class="ov-sub">BTS /etc/version · CPE {escape(cpe_fw)}</div>
        </article>
      </div>
    </div>
  </header>
  <main class="grid">
    <section class="panel span-12">
      <div class="panel-head">
        <div>
          <h2>Testbed summary</h2>
        </div>
      </div>
      <div class="table-scroll">
        <table class="data-table testbed-table">
          <thead>
            <tr><th>Unit</th><th>Role</th><th>Mgmt IP</th><th>FW version</th></tr>
          </thead>
          <tbody>
            <tr class="row-bts">
              <td><strong>{_device_chip("BTS", is_bts=True)}</strong></td>
              <td>Access point</td>
              <td class="mono">{escape(cfg.bts_ip)}</td>
              <td><span class="fw-pill">{escape(bts_fw)}</span></td>
            </tr>
            <tr>
              <td><strong>{_device_chip("SU1")}</strong></td>
              <td>Station</td>
              <td class="mono">{escape(cfg.cpe_ip)}</td>
              <td><span class="fw-pill">{escape(cpe_fw)}</span></td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>
    <section class="panel span-12">
      <div class="panel-head">
        <div>
          <h2>CPU % across scenarios</h2>
          <p class="panel-desc">Click a condition to open its samples. Recording starts after a {cfg.settle_s}s settle, so the link change is not in these values.</p>
        </div>
      </div>
      {overview}
    </section>
    <section class="panel span-12">
      <div class="panel-head">
        <div>
          <h2>REG_04 scenarios</h2>
          <p class="panel-desc">CPU min / avg / max, and average memory used. Click a row to open that scenario.</p>
        </div>
      </div>
      <div class="table-scroll">
        <table class="data-table">
          <thead>
            <tr>
              <th>#</th><th>Condition</th><th>Link</th><th>Page</th><th>Throughput</th>
              <th>BTS CPU min / avg / max %</th><th>BTS Mem avg %</th>
              <th>CPE CPU min / avg / max %</th><th>CPE Mem avg %</th>
              <th>DL avg Mbps</th><th>UL avg Mbps</th><th>Stations</th><th>Result</th>
            </tr>
          </thead>
          <tbody>
            {''.join(summary_rows)}
          </tbody>
        </table>
      </div>
    </section>
    {''.join(detail_blocks)}
  </main>
  <script>
    document.querySelectorAll("[data-scenario]").forEach(function (el) {{
      el.addEventListener("click", function () {{
        var node = document.getElementById("scenario-" + el.getAttribute("data-scenario"));
        if (!node) return;
        node.open = true;
        node.scrollIntoView({{ behavior: "smooth", block: "start" }});
      }});
    }});
  </script>
</body>
</html>
"""
    html_path.write_text(page, encoding="utf-8")
    return html_path

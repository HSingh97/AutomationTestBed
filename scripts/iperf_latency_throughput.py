#!/usr/bin/env python3
"""End-to-end iperf3 + latency + BTS PER capture.

Topology (defaults match qa-lab-01 / remote 192.168.3.30):

  Remote host  →  ``iperf3 -s``
  BTS PC       →  ``iperf3 -c`` + parallel ``ping``
  BTS DUT      →  PER (l_rtx / r_rtx) every sample interval

For each protocol (TCP, UDP) the order is fixed:

  1. UL  (``-R``) for ``--duration-s``
  2. DL  (forward) for ``--duration-s``
  3. AGG (``--bidir``) for ``--duration-s``

Each phase records interval throughput, PER, and full-duration average latency.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import statistics
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from utils.iperf_latency_report import write_iperf_latency_report  # noqa: E402

# Reports go to $IPERF_REPORT_DIR, or ./iperf_reports in the current folder.
ARTIFACTS = Path(os.environ.get("IPERF_REPORT_DIR") or (Path.cwd() / "iperf_reports"))

_ON = {"1", "on", "enable", "enabled"}
_OFF = {"0", "off", "disable", "disabled"}


def uci_int(raw: str) -> int | None:
    match = re.search(r"-?\d+", str(raw or ""))
    return int(match.group()) if match else None


def uci_is_on(raw: str) -> bool:
    text = str(raw or "").strip()
    token = text.split()[-1].lower() if text else ""
    return token in _ON

_SSH_OPTS = [
    "-T",
    "-o", "LogLevel=ERROR",
    "-o", "StrictHostKeyChecking=no",
    "-o", "UserKnownHostsFile=/dev/null",
    "-o", "ConnectTimeout=12",
    "-o", "ServerAliveInterval=30",
    "-o", "ServerAliveCountMax=4",
]

RTT_RE = re.compile(r"time[=<]([\d.]+)\s*ms", re.I)
# iperf3 --bidir interval lines (3.7+): roles TX-C (client→server) / TX-S (reverse).
IPERF_BIDIR_RE = re.compile(
    r"\[\s*\d+\]\s*\[\s*(?P<role>TX-C|TX-S|RX-C|RX-S)\s*\]\s*"
    r"(?P<start>[\d.]+)-(?P<end>[\d.]+)\s+sec\s+"
    r"[\d.]+\s+\w+\s+"
    r"(?P<mbps>[\d.]+)\s+Mbits/sec",
    re.I,
)
# Fallback uni-directional interval: "[  5]  0.00-5.00 sec ... 123 Mbits/sec"
IPERF_UNI_RE = re.compile(
    r"\[\s*\d+\]\s+(?P<start>[\d.]+)-(?P<end>[\d.]+)\s+sec\s+"
    r"[\d.]+\s+\w+\s+"
    r"(?P<mbps>[\d.]+)\s+Mbits/sec"
    r"(?P<rev>\s+.*receiver)?",
    re.I,
)
# Final summary receiver line(s) — required for UDP (sender can be the offer).
IPERF_SUM_RX_RE = re.compile(
    r"\[\s*\d+\](?:\s*\[\s*(?P<role>TX-C|TX-S|RX-C|RX-S)\s*\])?\s+"
    r"0\.00-(?P<end>[\d.]+)\s+sec\s+"
    r"[\d.]+\s+\w+\s+"
    r"(?P<mbps>[\d.]+)\s+Mbits/sec"
    r".*?\breceiver\b",
    re.I,
)


def _log(message: str) -> None:
    print(f"[iperf-lat] {message}", flush=True)


def shlex_quote(value: str) -> str:
    import shlex

    return shlex.quote(value)


def _ssh(
    user_host: str,
    password: str,
    command: str,
    *,
    timeout_s: int = 60,
    jump: str = "",
    jump_password: str = "",
) -> str:
    cmd = ["sshpass", "-p", password, "ssh", *_SSH_OPTS]
    if jump:
        # ProxyJump through lab PC (e.g. qa-lab-01 → 192.168.3.30).
        proxy = (
            f"sshpass -p {shlex_quote(jump_password)} ssh {' '.join(_SSH_OPTS)} "
            f"-W %h:%p {shlex_quote(jump)}"
        )
        cmd.extend(["-o", f"ProxyCommand={proxy}"])
    cmd.extend([user_host, command])
    try:
        return subprocess.check_output(
            cmd, stderr=subprocess.STDOUT, text=True, timeout=timeout_s
        ).strip()
    except subprocess.CalledProcessError as exc:
        output = (exc.output or "").strip()
        raise RuntimeError(f"SSH failed on {user_host}: {output[:400]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"SSH timed out on {user_host} after {timeout_s}s") from exc


def _ssh_bg(
    user_host: str,
    password: str,
    command: str,
    *,
    jump: str = "",
    jump_password: str = "",
) -> subprocess.Popen[str]:
    cmd = ["sshpass", "-p", password, "ssh", *_SSH_OPTS]
    if jump:
        proxy = (
            f"sshpass -p {shlex_quote(jump_password)} ssh {' '.join(_SSH_OPTS)} "
            f"-W %h:%p {shlex_quote(jump)}"
        )
        cmd.extend(["-o", f"ProxyCommand={proxy}"])
    cmd.extend([user_host, command])
    return subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


@dataclass
class Sample:
    t_s: float
    mbps: float | None = None
    dl_mbps: float | None = None
    ul_mbps: float | None = None
    agg_mbps: float | None = None
    latency_ms: float | None = None
    per_pct: int | None = None
    l_rtx: int | None = None
    r_rtx: int | None = None
    note: str = ""


@dataclass
class PhaseResult:
    protocol: str
    direction: str  # uplink | downlink | aggregate
    samples: list[Sample] = field(default_factory=list)
    tput_avg_mbps: float | None = None
    dl_avg_mbps: float | None = None
    ul_avg_mbps: float | None = None
    agg_avg_mbps: float | None = None
    latency_avg_ms: float | None = None  # full-duration ping average
    latency_min_ms: float | None = None
    latency_max_ms: float | None = None
    per_avg: float | None = None
    iperf_raw: str = ""
    ping_raw: str = ""
    note: str = ""
    ok: bool = False


@dataclass
class RunResult:
    phases: list[PhaseResult] = field(default_factory=list)
    verdict: str = "FAIL"
    note: str = ""


def start_iperf_server(
    cpe_pc: str,
    password: str,
    *,
    port: int,
    bind_ip: str,
    jump: str = "",
    jump_password: str = "",
) -> None:
    bind = f"-B {bind_ip} " if bind_ip else ""
    # BusyBox/OpenWrt may lack nohup; use background + disown-friendly redirect.
    cmd = (
        "killall iperf3 >/dev/null 2>&1 || true; "
        "command -v iperf3 >/dev/null 2>&1 || { echo NO_IPERF; exit 2; }; "
        f"iperf3 -s {bind}-p {int(port)} >/tmp/iperf3_e2e_server.log 2>&1 & "
        "echo $! >/tmp/iperf3_e2e_server.pid; "
        "sleep 0.8; "
        "if [ -f /tmp/iperf3_e2e_server.pid ] && kill -0 $(cat /tmp/iperf3_e2e_server.pid) 2>/dev/null; "
        "then echo SERVER_OK; else echo SERVER_FAIL; cat /tmp/iperf3_e2e_server.log 2>/dev/null | tail -5; fi"
    )
    out = _ssh(
        cpe_pc,
        password,
        cmd,
        timeout_s=25,
        jump=jump,
        jump_password=jump_password,
    )
    if "NO_IPERF" in out:
        raise RuntimeError(f"iperf3 missing on CPE PC {cpe_pc}")
    if "SERVER_OK" not in out:
        raise RuntimeError(f"iperf3 -s failed on {cpe_pc}: {out[:300]}")
    _log(f"iperf3 -s on {cpe_pc} port {port}" + (f" bind {bind_ip}" if bind_ip else ""))


def stop_iperf_server(
    cpe_pc: str,
    password: str,
    *,
    jump: str = "",
    jump_password: str = "",
) -> None:
    try:
        _ssh(
            cpe_pc,
            password,
            "if [ -f /tmp/iperf3_e2e_server.pid ]; then "
            "kill $(cat /tmp/iperf3_e2e_server.pid) >/dev/null 2>&1 || true; fi; "
            "killall iperf3 >/dev/null 2>&1 || true; echo OK",
            timeout_s=15,
            jump=jump,
            jump_password=jump_password,
        )
    except Exception as exc:
        _log(f"stop iperf server skipped: {exc}")


def read_bts_per(bts_pc: str, bts_pc_password: str, bts_ip: str, device_password: str) -> dict[str, Any]:
    """Read PER counters on BTS via BTS PC hop (ssh to DUT from lab PC)."""
    inner = (
        "echo L_RTX=$(cat /sys/class/kwn/sua1/statistics/l_rtx 2>/dev/null); "
        "echo R_RTX=$(cat /sys/class/kwn/sua1/statistics/r_rtx 2>/dev/null); "
        "echo TX=$(cat /sys/class/kwn/sua1/statistics/tx_tput 2>/dev/null); "
        "echo RX=$(cat /sys/class/kwn/sua1/statistics/rx_tput 2>/dev/null)"
    )
    script = (
        "sshpass -p "
        + shlex_quote(device_password)
        + " ssh "
        + " ".join(_SSH_OPTS)
        + " "
        + shlex_quote(f"root@{bts_ip}")
        + " "
        + shlex_quote(inner)
    )
    raw = _ssh(bts_pc, bts_pc_password, script, timeout_s=25)
    vals: dict[str, Any] = {"raw": raw}
    for key in ("L_RTX", "R_RTX", "TX", "RX"):
        match = re.search(rf"{key}=([-\d.]+)", raw or "")
        if match:
            try:
                vals[key.lower()] = int(float(match.group(1)))
            except ValueError:
                vals[key.lower()] = None
    l_rtx = vals.get("l_rtx")
    r_rtx = vals.get("r_rtx")
    per = None
    if isinstance(l_rtx, int) or isinstance(r_rtx, int):
        per = max(int(l_rtx or 0), int(r_rtx or 0))
    vals["per_pct"] = per
    return vals


def parse_ping_rtts(text: str) -> list[float]:
    return [float(m.group(1)) for m in RTT_RE.finditer(text or "")]


def parse_iperf_intervals(
    text: str,
    sample_s: float,
    *,
    protocol: str = "tcp",
) -> dict[float, dict[str, float]]:
    """Map interval end-time → {dl_mbps, ul_mbps} from iperf3 text."""
    buckets: dict[float, dict[str, float]] = {}
    for match in IPERF_BIDIR_RE.finditer(text or ""):
        start = float(match.group("start"))
        end = float(match.group("end"))
        # Skip full-run summary rows (span >> sample interval).
        if (end - start) > float(sample_s) * 1.5:
            continue
        key = round(end / sample_s) * sample_s
        if key <= 0:
            continue
        role = match.group("role").upper()
        mbps = float(match.group("mbps"))
        slot = buckets.setdefault(key, {})
        if role == "TX-C":
            # Client transmit = BTS PC → remote = downlink.
            # For UDP, TX-C interval lines are usually the offer (sender); keep
            # them only for TCP. UDP DL comes from RX-S / summary.
            if protocol != "udp":
                slot["dl_mbps"] = mbps
        elif role == "RX-S":
            # Server receive = client TX = downlink goodput (UDP bidir / server out).
            slot["dl_mbps"] = mbps
        elif role in {"RX-C", "TX-S"}:
            # Client receive (or server TX) = remote → BTS PC = uplink
            slot["ul_mbps"] = mbps
    if buckets:
        return buckets

    # Prefer server-output section for UDP uni (true receiver rates).
    body = text or ""
    server_section = False
    if protocol == "udp":
        marker = re.search(r"(?i)server output\s*:", body)
        if marker:
            body = body[marker.end() :]
            server_section = True

    for match in IPERF_UNI_RE.finditer(body):
        start = float(match.group("start"))
        end = float(match.group("end"))
        if (end - start) > float(sample_s) * 1.5:
            continue
        key = round(end / sample_s) * sample_s
        if key <= 0:
            continue
        mbps = float(match.group("mbps"))
        slot = buckets.setdefault(key, {})
        if match.group("rev"):
            slot["ul_mbps"] = mbps
        else:
            # UDP client uni without -R prints sender/offer unless we have server output.
            if protocol == "udp" and not server_section:
                continue
            slot["dl_mbps"] = mbps
    return buckets


def _iperf_stream_failed(raw: str) -> bool:
    text = (raw or "").lower()
    return "unable to read from stream socket" in text or "connection refused" in text


def latency_for_window(rtts: list[tuple[float, float]], start_s: float, end_s: float) -> float | None:
    """Average RTT for samples with elapsed time in [start_s, end_s]."""
    vals = [rtt for ts, rtt in rtts if start_s < ts <= end_s]
    if not vals:
        return None
    return round(statistics.fmean(vals), 2)


def _avg(values: list[float | int | None]) -> float | None:
    cleaned = [float(v) for v in values if v is not None]
    if not cleaned:
        return None
    return round(statistics.fmean(cleaned), 2)


def _iperf_client_flags(direction: str, protocol: str, udp_offer_mbps: float) -> str:
    """Build iperf3 client direction/protocol flags (no -c/-t/-i).

    UDP offer is per-direction: uni uses ``-b NM``; bidir uses the same ``-b``
    on each stream (N+N).
    """
    parts: list[str] = []
    if protocol == "udp":
        offer = float(udp_offer_mbps)
        parts.append(f"-u -b {offer:g}M")
        # Pull server-side receiver stats — UDP client intervals are sender/offer.
        parts.append("--get-server-output")
    if direction == "uplink":
        parts.append("-R")
    elif direction == "aggregate":
        parts.append("--bidir")
    return " ".join(parts)


def _device_ssh(
    bts_pc: str,
    bts_pc_password: str,
    device_ip: str,
    device_password: str,
    command: str,
    *,
    timeout_s: int = 180,
) -> str:
    """Run a command on BTS/CPE DUT via the BTS PC hop."""
    script = (
        "sshpass -p "
        + shlex_quote(device_password)
        + " ssh "
        + " ".join(_SSH_OPTS)
        + " "
        + shlex_quote(f"root@{device_ip}")
        + " "
        + shlex_quote(command)
    )
    return _ssh(bts_pc, bts_pc_password, script, timeout_s=timeout_s)


def _read_shaping_state(
    bts_pc: str,
    bts_pc_password: str,
    device_ip: str,
    device_password: str,
    radio_idx: int,
) -> dict[str, Any]:
    keys = (
        f"advwireless.ath{radio_idx}.shaping",
        f"advwireless.ath{radio_idx}.dllmt",
        f"advwireless.ath{radio_idx}.ullmt",
        f"txparam.ath{radio_idx}.ddrsstatus",
    )
    raw = _device_ssh(
        bts_pc,
        bts_pc_password,
        device_ip,
        device_password,
        " && ".join(f"echo {k}=$(uci -q get {k})" for k in keys),
        timeout_s=30,
    )
    vals: dict[str, Any] = {"raw": raw}
    for key, label in zip(
        keys, ("shaping", "dllmt", "ullmt", "ddrs"), strict=True
    ):
        match = re.search(rf"{re.escape(key)}=(\S*)", raw or "")
        token = match.group(1) if match else ""
        if label in {"dllmt", "ullmt"}:
            vals[label] = uci_int(token)
        else:
            vals[label] = token
    return vals


def _shaping_matches(state: dict[str, Any], downlink: int, uplink: int) -> bool:
    # This lab FW stores dllmt/ullmt in Mbps (105 == 105 Mbps), not kbps.
    return (
        uci_is_on(str(state.get("shaping") or ""))
        and state.get("dllmt") == int(downlink)
        and state.get("ullmt") == int(uplink)
        and uci_is_on(str(state.get("ddrs") or ""))
    )


def _format_shaping(state: dict[str, Any] | None) -> str:
    if not state:
        return "unreadable"
    return (
        f"shaping={state.get('shaping') or 'unset'} "
        f"dllmt={state.get('dllmt')} Mbps ullmt={state.get('ullmt')} Mbps "
        f"ddrs={state.get('ddrs') or 'unset'}"
    )


def _shaping_apply_shell_mbps(
    radio_idx: int,
    downlink_mbps: int,
    uplink_mbps: int,
    *,
    detach_apply: bool = False,
) -> str:
    """Enable shaping with Mbps-native dllmt/ullmt (qa-lab UBR FW)."""
    idx = int(radio_idx)
    sets = " && ".join(
        [
            f"ucidyn set advwireless.ath{idx}.shaping 1",
            f"ucidyn set advwireless.ath{idx}.dllmt {int(downlink_mbps)}",
            f"ucidyn set advwireless.ath{idx}.ullmt {int(uplink_mbps)}",
            f"ucidyn set txparam.ath{idx}.ddrsstatus 1",
        ]
    )
    if detach_apply:
        return (
            f"{sets} && (trap '' HUP; ucidyn apply >/tmp/ucidyn-shaping.log 2>&1 </dev/null &)"
            " && echo SHAPING_APPLY_STARTED"
        )
    return f"{sets} && ucidyn apply"


def enable_shaping_both_sides(args: argparse.Namespace) -> dict[str, Any]:
    """Enable shaping at dllmt/ullmt on selected side(s); confirm UCI; return snapshot."""
    downlink = int(args.shape_dl_mbps)
    uplink = int(args.shape_ul_mbps)
    radio_idx = int(args.radio_index)
    sides = str(getattr(args, "shape_sides", "cpe") or "cpe").lower()
    expect = f"{downlink}/{uplink} Mbps"
    snapshot: dict[str, Any] = {
        "enabled": True,
        "dl_mbps": downlink,
        "ul_mbps": uplink,
        "radio_index": radio_idx,
        "units": "Mbps",
        "sides": sides,
        "bts": {},
        "cpe": {},
    }

    targets: list[tuple[str, str, bool, int]] = []
    if sides in {"both", "bts"}:
        targets.append(("BTS", str(args.bts_ip), False, 25))
    if sides in {"both", "cpe"}:
        targets.append(("CPE", str(args.cpe_ip), True, 60))
    if not targets:
        raise ValueError("--shape-sides must be cpe, bts, or both")
    for role, ip, detach, confirm_s in targets:
        try:
            before = _read_shaping_state(
                args.bts_pc,
                args.bts_pc_password,
                ip,
                args.device_password,
                radio_idx,
            )
        except Exception as exc:
            before = None
            _log(f"{role} {ip} shaping unread before apply ({exc})")
        _log(f"{role} {ip} before: {_format_shaping(before)}")
        if before is not None and _shaping_matches(before, downlink, uplink):
            _log(f"{role} {ip} already {expect} with DDRS on")
            snapshot[role.lower()] = before
            continue

        shell = _shaping_apply_shell_mbps(
            radio_idx, downlink, uplink, detach_apply=detach
        )
        _log(f"{role} {ip} apply: {shell}")
        try:
            out = _device_ssh(
                args.bts_pc,
                args.bts_pc_password,
                ip,
                args.device_password,
                shell,
                timeout_s=180,
            )
            if out:
                _log(f"{role} {ip} apply out: {out[-200:]}")
        except Exception as exc:
            _log(f"{role} {ip} apply SSH ended ({exc}); confirming UCI")

        deadline = time.monotonic() + confirm_s
        last: dict[str, Any] | None = None
        while True:
            try:
                last = _read_shaping_state(
                    args.bts_pc,
                    args.bts_pc_password,
                    ip,
                    args.device_password,
                    radio_idx,
                )
            except Exception as exc:
                last = None
                _log(f"{role} {ip} shaping readback: {exc}")
            if last is not None and _shaping_matches(last, downlink, uplink):
                _log(f"{role} {ip} confirmed: {_format_shaping(last)}")
                snapshot[role.lower()] = last
                break
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    f"{role} {ip} shaping did not apply: saw {_format_shaping(last)}, "
                    f"expected dllmt={downlink} ullmt={uplink} Mbps with shaping+DDRS on"
                )
            time.sleep(3)

    # Radio apply can bounce the air link briefly.
    settle = max(0, int(getattr(args, "shape_settle_s", 15)))
    if settle:
        _log(f"settling {settle}s after shaping apply")
        time.sleep(settle)
    return snapshot


def parse_summary_receiver(text: str) -> dict[str, float]:
    """Return {dl_mbps, ul_mbps} from final receiver summary lines."""
    out: dict[str, float] = {}
    plain: list[float] = []
    for match in IPERF_SUM_RX_RE.finditer(text or ""):
        mbps = float(match.group("mbps"))
        role = (match.group("role") or "").upper()
        if role in {"TX-C", "RX-S"}:
            out["dl_mbps"] = mbps
        elif role in {"RX-C", "TX-S"}:
            out["ul_mbps"] = mbps
        else:
            plain.append(mbps)
    if plain and "dl_mbps" not in out and "ul_mbps" not in out:
        out["dl_mbps"] = plain[0]
        if len(plain) > 1:
            out["ul_mbps"] = plain[1]
    return out


def run_phase(
    args: argparse.Namespace,
    *,
    protocol: str,
    direction: str,
    cpe_jump: str,
    cpe_jump_password: str,
) -> PhaseResult:
    """One UL / DL / AGG capture for one protocol."""
    phase = PhaseResult(protocol=protocol, direction=direction)
    duration = max(5, int(args.duration_s))
    sample_s = max(1, int(args.sample_s))
    port = int(args.iperf_port)
    server_ip = str(args.server_ip)
    ping_target = str(args.ping_target or server_ip)
    tag = f"{protocol}_{direction}"
    ping_log = f"/tmp/iperf_e2e_ping_{tag}.log"
    iperf_log = f"/tmp/iperf_e2e_client_{tag}.log"

    _ssh(
        args.bts_pc,
        args.bts_pc_password,
        f"rm -f {ping_log} {iperf_log}; echo OK",
        timeout_s=15,
    )

    ping_interval = max(0.2, float(getattr(args, "ping_interval_s", 0.5) or 0.5))
    ping_cmd = (
        f"ping -n -i {ping_interval:g} -w {duration + 2} {shlex_quote(ping_target)} "
        f"> {ping_log} 2>&1; echo PING_DONE"
    )
    ping_proc = _ssh_bg(args.bts_pc, args.bts_pc_password, ping_cmd)

    flags = _iperf_client_flags(direction, protocol, float(args.udp_offer_mbps))
    # stdbuf -oL keeps interval lines visible during long soaks (avoids full-buffer lose-on-crash).
    iperf_cmd = (
        f"command -v iperf3 >/dev/null 2>&1 || {{ echo NO_IPERF; exit 2; }}; "
        f"stdbuf -oL -eL iperf3 -c {shlex_quote(server_ip)} -p {port} -t {duration} -i {sample_s} "
        f"{flags} -f m > {iperf_log} 2>&1; echo IPERF_EXIT:$?"
    )
    hours = duration / 3600.0
    _log(
        f"=== {protocol.upper()} {direction.upper()} {duration}s "
        f"({hours:.2f}h) sample={sample_s}s ping_i={ping_interval:g}s ==="
    )
    _log(f"iperf3 -c {server_ip} {flags} on {args.bts_pc}")
    iperf_proc = _ssh_bg(args.bts_pc, args.bts_pc_password, iperf_cmd)

    per_series: list[tuple[float, dict[str, Any]]] = []
    t0 = time.monotonic()
    next_sample = float(sample_s)
    iperf_out = ""
    try:
        while True:
            elapsed = time.monotonic() - t0
            if elapsed >= duration + 2:
                break
            if iperf_proc.poll() is not None and elapsed >= duration:
                break
            if elapsed + 0.05 >= next_sample:
                try:
                    per = read_bts_per(
                        args.bts_pc,
                        args.bts_pc_password,
                        args.bts_ip,
                        args.device_password,
                    )
                except Exception as exc:
                    per = {"per_pct": None, "note": str(exc)[:120]}
                    _log(f"PER sample failed @ {elapsed:.0f}s: {exc}")
                per_series.append((elapsed, per))
                _log(
                    f"[{tag}] t={elapsed:.0f}s ({elapsed / 3600.0:.2f}h) "
                    f"PER={per.get('per_pct')} "
                    f"L_RTX={per.get('l_rtx')} R_RTX={per.get('r_rtx')}"
                )
                next_sample += sample_s
            time.sleep(0.5 if duration >= 3600 else 0.25)
    finally:
        # Phase loop already waited ~duration; only allow a short drain.
        drain_s = 120 if duration >= 3600 else duration + 40
        try:
            iperf_out, _ = iperf_proc.communicate(timeout=drain_s)
        except subprocess.TimeoutExpired:
            iperf_proc.kill()
            iperf_out = ""
            _log(f"[{tag}] iperf client SSH timed out")
        try:
            ping_proc.communicate(timeout=60 if duration >= 3600 else 20)
        except subprocess.TimeoutExpired:
            ping_proc.kill()

    try:
        phase.iperf_raw = _ssh(
            args.bts_pc,
            args.bts_pc_password,
            f"cat {iperf_log} 2>/dev/null || true",
            timeout_s=30,
        )
        if not phase.iperf_raw and iperf_out:
            phase.iperf_raw = iperf_out
    except Exception as exc:
        phase.iperf_raw = f"{iperf_out or ''}\nCOLLECT_FAIL:{exc}"
    try:
        phase.ping_raw = _ssh(
            args.bts_pc,
            args.bts_pc_password,
            f"cat {ping_log} 2>/dev/null || true",
            timeout_s=20,
        )
    except Exception as exc:
        phase.ping_raw = f"COLLECT_FAIL:{exc}"

    if "NO_IPERF" in (phase.iperf_raw or ""):
        phase.note = "iperf3 missing on BTS PC"
        return phase

    intervals = parse_iperf_intervals(
        phase.iperf_raw, float(sample_s), protocol=protocol
    )
    rtt_values = parse_ping_rtts(phase.ping_raw)
    # Full-duration latency average (entire phase, all ping replies).
    if rtt_values:
        phase.latency_avg_ms = round(statistics.fmean(rtt_values), 2)
        phase.latency_min_ms = round(min(rtt_values), 2)
        phase.latency_max_ms = round(max(rtt_values), 2)
    rtt_series: list[tuple[float, float]] = []
    if rtt_values:
        step = duration / max(1, len(rtt_values))
        rtt_series = [((i + 1) * step, rtt) for i, rtt in enumerate(rtt_values)]

    ends = sorted(set(intervals) | {float(s) for s in range(sample_s, duration + 1, sample_s)})
    for end in ends:
        if end > duration + sample_s:
            continue
        slot = intervals.get(end, {})
        dl = slot.get("dl_mbps")
        ul = slot.get("ul_mbps")
        # Uni-directional intervals land in dl_mbps from the TX-C / uni parser.
        if direction == "uplink":
            ul = ul if ul is not None else dl
            dl = None
            mbps = ul
            agg = ul
        elif direction == "downlink":
            ul = None
            mbps = dl
            agg = dl
        else:
            if dl is None and ul is None:
                mbps = None
                agg = None
            else:
                agg = round(float(dl or 0) + float(ul or 0), 2)
                mbps = agg
        per_hit = min(per_series, key=lambda item: abs(item[0] - end), default=None)
        per_vals = per_hit[1] if per_hit else {}
        sample = Sample(
            t_s=end,
            mbps=round(mbps, 2) if mbps is not None else None,
            dl_mbps=round(dl, 2) if dl is not None else None,
            ul_mbps=round(ul, 2) if ul is not None else None,
            agg_mbps=agg,
            latency_ms=latency_for_window(rtt_series, end - sample_s, end),
            per_pct=per_vals.get("per_pct"),
            l_rtx=per_vals.get("l_rtx"),
            r_rtx=per_vals.get("r_rtx"),
        )
        phase.samples.append(sample)
        _log(
            f"[{tag}] sample t={end:.0f}s mbps={sample.mbps} "
            f"DL={sample.dl_mbps} UL={sample.ul_mbps} "
            f"lat_win={sample.latency_ms}ms PER={sample.per_pct}"
        )

    if direction == "uplink":
        phase.ul_avg_mbps = _avg([s.ul_mbps for s in phase.samples])
        phase.tput_avg_mbps = phase.ul_avg_mbps
    elif direction == "downlink":
        phase.dl_avg_mbps = _avg([s.dl_mbps for s in phase.samples])
        phase.tput_avg_mbps = phase.dl_avg_mbps
    else:
        phase.dl_avg_mbps = _avg([s.dl_mbps for s in phase.samples])
        phase.ul_avg_mbps = _avg([s.ul_mbps for s in phase.samples])
        phase.agg_avg_mbps = _avg([s.agg_mbps for s in phase.samples])
        phase.tput_avg_mbps = phase.agg_avg_mbps

    # UDP: prefer final receiver summary over sender/offer interval rates.
    if protocol == "udp":
        rx = parse_summary_receiver(phase.iperf_raw)
        if direction == "uplink" and (rx.get("ul_mbps") is not None or rx.get("dl_mbps") is not None):
            # With -R, plain receiver summary is the UL goodput.
            phase.ul_avg_mbps = round(float(rx.get("ul_mbps") or rx["dl_mbps"]), 2)
            phase.tput_avg_mbps = phase.ul_avg_mbps
        elif direction == "downlink" and rx.get("dl_mbps") is not None:
            phase.dl_avg_mbps = round(float(rx["dl_mbps"]), 2)
            phase.tput_avg_mbps = phase.dl_avg_mbps
            for sample in phase.samples:
                if sample.dl_mbps is None:
                    sample.dl_mbps = phase.dl_avg_mbps
                    sample.mbps = phase.dl_avg_mbps
                    sample.agg_mbps = phase.dl_avg_mbps
                    sample.note = "receiver summary (no per-interval RX)"
        elif direction == "aggregate":
            if rx.get("dl_mbps") is not None:
                phase.dl_avg_mbps = round(float(rx["dl_mbps"]), 2)
            if rx.get("ul_mbps") is not None:
                phase.ul_avg_mbps = round(float(rx["ul_mbps"]), 2)
            if phase.dl_avg_mbps is not None or phase.ul_avg_mbps is not None:
                phase.agg_avg_mbps = round(
                    float(phase.dl_avg_mbps or 0) + float(phase.ul_avg_mbps or 0), 2
                )
                phase.tput_avg_mbps = phase.agg_avg_mbps
            for sample in phase.samples:
                if sample.dl_mbps is None and phase.dl_avg_mbps is not None:
                    sample.dl_mbps = phase.dl_avg_mbps
                    sample.note = "DL from RX summary"
                if sample.dl_mbps is not None or sample.ul_mbps is not None:
                    sample.agg_mbps = round(
                        float(sample.dl_mbps or 0) + float(sample.ul_mbps or 0), 2
                    )
                    sample.mbps = sample.agg_mbps

    phase.per_avg = _avg([s.per_pct for s in phase.samples])
    phase.ok = (phase.tput_avg_mbps or 0) > 0 and phase.latency_avg_ms is not None
    if not phase.ok:
        if (phase.tput_avg_mbps or 0) <= 0:
            phase.note = "no throughput"
        elif phase.latency_avg_ms is None:
            phase.note = "no ping replies"
    _log(
        f"[{tag}] done tput_avg={phase.tput_avg_mbps} "
        f"lat_avg={phase.latency_avg_ms}ms "
        f"(min={phase.latency_min_ms} max={phase.latency_max_ms}) "
        f"PER_avg={phase.per_avg} → {'OK' if phase.ok else 'FAIL'}"
    )
    return phase


def run_test(args: argparse.Namespace) -> RunResult:
    result = RunResult()
    protocols = [p.strip().lower() for p in str(args.protocols).split(",") if p.strip()]
    if not protocols:
        protocols = ["tcp", "udp"]
    dir_alias = {
        "ul": "uplink",
        "up": "uplink",
        "uplink": "uplink",
        "dl": "downlink",
        "down": "downlink",
        "downlink": "downlink",
        "agg": "aggregate",
        "bidir": "aggregate",
        "bidi": "aggregate",
        "aggregate": "aggregate",
    }
    raw_dirs = [d.strip().lower() for d in str(args.directions).split(",") if d.strip()]
    directions = []
    for token in raw_dirs or ["uplink", "downlink", "aggregate"]:
        mapped = dir_alias.get(token)
        if not mapped:
            raise ValueError(f"unknown direction '{token}'")
        if mapped not in directions:
            directions.append(mapped)

    cpe_jump = str(args.cpe_jump or "")
    cpe_jump_password = str(args.cpe_jump_password or args.bts_pc_password)

    def _restart_server(*, settle_s: float = 2.0) -> None:
        stop_iperf_server(
            args.cpe_pc,
            args.cpe_pc_password,
            jump=cpe_jump,
            jump_password=cpe_jump_password,
        )
        time.sleep(settle_s)
        start_iperf_server(
            args.cpe_pc,
            args.cpe_pc_password,
            port=int(args.iperf_port),
            bind_ip=str(args.server_bind or ""),
            jump=cpe_jump,
            jump_password=cpe_jump_password,
        )
        time.sleep(1)

    try:
        for protocol in protocols:
            for direction in directions:
                # Fresh -s each phase — UDP/bidir can leave the daemon wedged.
                _restart_server()
                phase = run_phase(
                    args,
                    protocol=protocol,
                    direction=direction,
                    cpe_jump=cpe_jump,
                    cpe_jump_password=cpe_jump_password,
                )
                if (not phase.ok) and _iperf_stream_failed(phase.iperf_raw):
                    _log(
                        f"{protocol}/{direction}: stream socket failed — "
                        "restarting server and retrying once"
                    )
                    _restart_server(settle_s=3.0)
                    phase = run_phase(
                        args,
                        protocol=protocol,
                        direction=direction,
                        cpe_jump=cpe_jump,
                        cpe_jump_password=cpe_jump_password,
                    )
                result.phases.append(phase)
                time.sleep(2)
    finally:
        stop_iperf_server(
            args.cpe_pc,
            args.cpe_pc_password,
            jump=cpe_jump,
            jump_password=cpe_jump_password,
        )

    ok_phases = [p for p in result.phases if p.ok]
    result.verdict = "PASS" if ok_phases and len(ok_phases) == len(result.phases) else (
        "PASS" if ok_phases else "FAIL"
    )
    if len(ok_phases) != len(result.phases):
        result.verdict = "FAIL" if not ok_phases else "PASS"
        # Partial: still PASS only if every phase ok — keep strict.
        result.verdict = "PASS" if len(ok_phases) == len(result.phases) else "FAIL"
        failed = [f"{p.protocol}/{p.direction}" for p in result.phases if not p.ok]
        result.note = f"failed phases: {', '.join(failed)}" if failed else ""
    return result


def run_campaign(args: argparse.Namespace) -> int:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    ARTIFACTS.mkdir(parents=True, exist_ok=True)

    fw = ""
    try:
        fw = _ssh(
            args.bts_pc,
            args.bts_pc_password,
            "sshpass -p "
            + shlex_quote(args.device_password)
            + " ssh "
            + " ".join(_SSH_OPTS)
            + " "
            + shlex_quote(f"root@{args.bts_ip}")
            + " "
            + shlex_quote("cat /etc/version 2>/dev/null | head -1"),
            timeout_s=25,
        ).splitlines()[-1].strip()
    except Exception as exc:
        _log(f"FW read skipped: {exc}")

    shaping_info: dict[str, Any] = {"enabled": False}
    if bool(getattr(args, "enable_shaping", True)):
        shaping_info = enable_shaping_both_sides(args)
    else:
        _log("shaping left unchanged (--no-enable-shaping)")

    result = run_test(args)
    phases_payload = []
    flat_rows = []
    for phase in result.phases:
        samples = [
            {
                "t_s": s.t_s,
                "mbps": s.mbps,
                "dl_mbps": s.dl_mbps,
                "ul_mbps": s.ul_mbps,
                "agg_mbps": s.agg_mbps,
                "latency_ms": s.latency_ms,
                "per_pct": s.per_pct,
                "l_rtx": s.l_rtx,
                "r_rtx": s.r_rtx,
                "note": s.note,
            }
            for s in phase.samples
        ]
        ping_rtts = parse_ping_rtts(phase.ping_raw)
        phases_payload.append(
            {
                "protocol": phase.protocol,
                "direction": phase.direction,
                "ok": phase.ok,
                "note": phase.note,
                "tput_avg_mbps": phase.tput_avg_mbps,
                "dl_avg_mbps": phase.dl_avg_mbps,
                "ul_avg_mbps": phase.ul_avg_mbps,
                "agg_avg_mbps": phase.agg_avg_mbps,
                "latency_avg_ms": phase.latency_avg_ms,
                "latency_min_ms": phase.latency_min_ms,
                "latency_max_ms": phase.latency_max_ms,
                "per_avg": phase.per_avg,
                "ping_rtts": [round(v, 3) for v in ping_rtts],
                "samples": samples,
            }
        )
        for sample in samples:
            flat_rows.append(
                {
                    "protocol": phase.protocol,
                    "direction": phase.direction,
                    **sample,
                }
            )
        (ARTIFACTS / f"Iperf_Latency_{stamp}_{phase.protocol}_{phase.direction}_iperf.txt").write_text(
            phase.iperf_raw or "", encoding="utf-8"
        )
        (ARTIFACTS / f"Iperf_Latency_{stamp}_{phase.protocol}_{phase.direction}_ping.txt").write_text(
            phase.ping_raw or "", encoding="utf-8"
        )

    payload = {
        "executed_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "stand": args.stand,
        "bts_pc": args.bts_pc,
        "cpe_pc": args.cpe_pc,
        "bts_ip": args.bts_ip,
        "server_ip": args.server_ip,
        "ping_target": args.ping_target or args.server_ip,
        "firmware": fw,
        "duration_s": int(args.duration_s),
        "sample_s": int(args.sample_s),
        "ping_interval_s": float(getattr(args, "ping_interval_s", 0.5) or 0.5),
        "protocols": str(args.protocols),
        "udp_offer_mbps": float(args.udp_offer_mbps),
        "udp_offer_note": (
            f"{float(args.udp_offer_mbps):g}M uni / "
            f"{float(args.udp_offer_mbps):g}+{float(args.udp_offer_mbps):g}M bidir"
        ),
        "shaping": shaping_info,
        "shaping_label": (
            f"{shaping_info.get('dl_mbps')}/{shaping_info.get('ul_mbps')} Mbps "
            f"({shaping_info.get('sides') or 'cpe'})"
            if shaping_info.get("enabled")
            else "unchanged (pre-set on DUT)"
        ),
        "order": str(args.directions).replace(",", " → "),
        "verdict": result.verdict,
        "note": result.note,
        "phases": phases_payload,
    }

    csv_path = ARTIFACTS / f"Iperf_Latency_{stamp}.csv"
    json_path = ARTIFACTS / f"Iperf_Latency_{stamp}.json"
    html_path = ARTIFACTS / f"Iperf_Latency_{stamp}_Grafana.html"
    fields = [
        "protocol",
        "direction",
        "t_s",
        "mbps",
        "dl_mbps",
        "ul_mbps",
        "agg_mbps",
        "latency_ms",
        "per_pct",
        "l_rtx",
        "r_rtx",
        "note",
    ]
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for row in flat_rows:
            writer.writerow(row)
    json_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    write_iperf_latency_report(payload, html_path)

    for phase in result.phases:
        _log(
            f"{phase.protocol}/{phase.direction}: "
            f"tput={phase.tput_avg_mbps} lat_avg={phase.latency_avg_ms}ms "
            f"PER={phase.per_avg} ok={phase.ok}"
        )
    _log(f"verdict={result.verdict}")
    _log(f"CSV {csv_path}")
    _log(f"JSON {json_path}")
    _log(f"report {html_path}")
    try:
        subprocess.Popen(
            ["xdg-open", str(html_path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        pass
    return 0 if result.verdict == "PASS" else 1


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="E2E iperf3 UL→DL→AGG (TCP+UDP) + ping latency + BTS PER"
    )
    p.add_argument("--stand", default="test-qa-lab-01")
    p.add_argument("--bts-pc", default="qa-lab-01@10.0.150.116", help="BTS backend PC (iperf client + ping)")
    p.add_argument(
        "--bts-pc-password",
        default=os.environ.get("IPERF_BTS_PC_PASSWORD", ""),
        help="SSH password for the BTS PC (env: IPERF_BTS_PC_PASSWORD)",
    )
    p.add_argument(
        "--cpe-pc",
        default="root@192.168.3.30",
        help="CPE backend / remote host for iperf3 -s",
    )
    p.add_argument(
        "--cpe-pc-password",
        default=os.environ.get("IPERF_CPE_PC_PASSWORD", ""),
        help="SSH password for the remote iperf host (env: IPERF_CPE_PC_PASSWORD)",
    )
    p.add_argument(
        "--cpe-jump",
        default="qa-lab-01@10.0.150.116",
        help="Jump host to reach CPE PC (blank = direct SSH)",
    )
    p.add_argument(
        "--cpe-jump-password",
        default=os.environ.get("IPERF_JUMP_PASSWORD", ""),
        help="Password for the jump host (env: IPERF_JUMP_PASSWORD; defaults to BTS PC password)",
    )
    p.add_argument("--bts-ip", default="192.168.3.20", help="BTS DUT mgmt IP for PER")
    p.add_argument("--cpe-ip", default="192.168.3.21", help="CPE DUT mgmt IP for shaping")
    p.add_argument("--radio-index", type=int, default=1, help="advwireless.athN index")
    p.add_argument(
        "--device-password",
        default=os.environ.get("IPERF_DEVICE_PASSWORD", ""),
        help="BTS/CPE DUT root password (env: IPERF_DEVICE_PASSWORD)",
    )
    p.add_argument(
        "--server-ip",
        default="192.168.3.30",
        help="Iperf server IP (client + ping target by default)",
    )
    p.add_argument(
        "--server-bind",
        default="",
        help="Optional bind address for iperf3 -s on CPE PC",
    )
    p.add_argument("--ping-target", default="", help="Defaults to --server-ip")
    p.add_argument("--iperf-port", type=int, default=5201)
    p.add_argument("--duration-s", type=int, default=30, help="Seconds per phase (UL, DL, AGG)")
    p.add_argument("--sample-s", type=int, default=5, help="iperf -i and PER poll period")
    p.add_argument(
        "--ping-interval-s",
        type=float,
        default=0.5,
        help="Ping interval seconds during each phase (use 1 for long soaks)",
    )
    p.add_argument(
        "--protocols",
        default="tcp,udp",
        help="Comma list: tcp,udp",
    )
    p.add_argument(
        "--directions",
        default="uplink,downlink,aggregate",
        help="Comma list: uplink,downlink,aggregate (aliases: ul,dl,bidir)",
    )
    p.add_argument(
        "--udp-offer-mbps",
        type=float,
        default=100.0,
        help="UDP -b offer Mbps per direction (uni=N, bidir=N+N)",
    )
    p.add_argument(
        "--enable-shaping",
        dest="enable_shaping",
        action="store_true",
        default=True,
        help="Apply dllmt/ullmt before traffic (default on; side via --shape-sides)",
    )
    p.add_argument(
        "--no-enable-shaping",
        dest="enable_shaping",
        action="store_false",
        help="Leave device shaping unchanged",
    )
    p.add_argument("--shape-dl-mbps", type=int, default=110, help="dllmt Mbps")
    p.add_argument("--shape-ul-mbps", type=int, default=110, help="ullmt Mbps")
    p.add_argument(
        "--shape-sides",
        default="cpe",
        choices=["cpe", "bts", "both"],
        help="Where to apply shaping (default: cpe only)",
    )
    p.add_argument(
        "--shape-settle-s",
        type=int,
        default=15,
        help="Seconds to wait after shaping apply before iperf",
    )
    return p


def main() -> int:
    args = _parser().parse_args()
    try:
        return run_campaign(args)
    except Exception as exc:
        _log(f"FATAL: {exc}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

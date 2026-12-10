#!/usr/bin/env python3
"""Co-Channel, Half-BW Overlap & Adjacent-Channel Interference Test (2-PC TRex).

Topology (DCS 2-PC setup):
  - Primary link:   BTS 192.168.3.20 / CPE 192.168.3.21, TRex on 192.168.1.2 (via qa-lab-01)
  - Secondary link: BTS 192.168.1.111 / CPE 192.168.1.112, TRex on secondary PC (local / 127.0.0.1)

Test sequence (for each requested direction — default ``bidi``, optional ``uplink``/``downlink``):
  1. Disable traffic shaping & DCS on Primary/Secondary; set Primary to Ch 167 (20/40/80 MHz).
  2. Baseline: capture Primary max TRex throughput with Secondary idle.
  3. Co-Channel (100% overlap): Secondary on same channel & BW with TRex running.
  4. Half-BW Overlap (50% overlap): Secondary on primary_ch + BW/2 (steps downward with alert
     if upward channel exceeds max supported channel for that BW).
  5. Adjacent Channel (0% overlap): Secondary on primary_ch + BW (or -BW when stepping downward).

Captures Throughput (DL/UL/Total), Latency (min/avg/max), PER, OBSS %, Channel Utilization %,
and Free Air %, then writes a visual HTML report with a Spectrum Overlap Plot + time-series graphs.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import shlex
import socket
import statistics
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.channel_connectivity import (  # noqa: E402
    channels_for_bandwidth,
    parse_channels_json,
)
from scripts.ddrs_campaign import (  # noqa: E402
    _FORWARDS,
    _apply_channel,
    _close_jump,
    _open_jump,
    _operating,
    _ssh,
    _uci,
    _wait_link,
)
from scripts.rssi_impact_testing import (  # noqa: E402
    _patch_trex_jump,
    _release_trex,
    _trex_endpoint,
    disable_primary_shaping,
    read_rf,
)
from utils.cochannel_overlap_report import (  # noqa: E402
    build_sample_payload,
    compute_overlap_mhz,
    write_cochannel_overlap_report,
)

ARTIFACTS = ROOT / "reports" / "artifacts"
RTT_RE = re.compile(r"time[=<]([\d.]+)\s*ms", re.I)
PER_STAT_DIR = "/sys/class/kwn/sua1/statistics"


def _log(msg: str) -> None:
    print(f"[coch-overlap] {msg}", flush=True)


def _avg(vals: list[float | int | None]) -> float | None:
    cleaned = [float(v) for v in vals if v is not None]
    return round(statistics.fmean(cleaned), 2) if cleaned else None


def _parse_bw_mhz(htmode: str) -> int:
    m = re.search(r"(20|40|80)", str(htmode or ""))
    return int(m.group(1)) if m else 80


def _detect_primary_bw(ip: str, user: str, password: str) -> int:
    try:
        htmode = _uci(ip, user, password, "advwireless.ath1.htmode")
    except Exception:
        htmode = ""
    bw = _parse_bw_mhz(htmode)
    _log(f"Primary {ip} htmode={htmode or 'unknown'} -> {bw} MHz")
    return bw


def _disable_dcs(ip: str, user: str, password: str, label: str) -> None:
    try:
        cur = _uci(ip, user, password, "advwireless.ath1.dcsstatus")
    except Exception:
        cur = ""
    if cur == "0":
        _log(f"{label} {ip} DCS already disabled")
        return
    try:
        _ssh(
            ip,
            user,
            password,
            "ucidyn set advwireless.ath1.dcsstatus 0 && ucidyn apply && echo DCS_OFF",
            timeout_s=90,
        )
        _log(f"{label} {ip} DCS disabled")
    except Exception as exc:
        _log(f"{label} {ip} DCS disable warning: {exc}")


def _read_supported_channels(ip: str, user: str, password: str, bw_mhz: int) -> list[int]:
    """Read supported channel list for HT{bw_mhz} from DUT /www/channels.json."""
    try:
        country = _uci(ip, user, password, "wireless.wifi1.country") or "US"
        raw = _ssh(ip, user, password, "cat /www/channels.json", timeout_s=25)
        catalog = parse_channels_json(raw)
        chans = sorted(set(channels_for_bandwidth(catalog, country.strip(), f"HT{bw_mhz}")))
        if chans:
            _log(
                f"{ip} supported HT{bw_mhz} channels ({country.strip()}): "
                f"{len(chans)} channels (min={chans[0]}, max={chans[-1]})"
            )
            return chans
    except Exception as exc:
        _log(f"{ip} could not read /www/channels.json ({exc}); falling back to standard 5 GHz list")
    # Standard fallback covering 5.18–5.885 GHz
    return sorted(
        list(range(36, 65, 4))
        + list(range(100, 145, 4))
        + list(range(149, 178, 2))
    )


def _nearest_supported(target: int, supported: list[int], *, exclude: set[int]) -> int | None:
    candidates = [c for c in supported if c not in exclude]
    if not candidates:
        return None
    if target in candidates:
        return target
    return min(candidates, key=lambda c: (abs(c - target), c))


def plan_secondary_channels(
    primary_ch: int,
    bw_mhz: int,
    supported: list[int],
    guard_mhz: int = 10,
    case6_gap_mhz: int = 40,
) -> tuple[dict[str, int], list[str], str]:
    """Plan Co-Channel, Half-BW Overlap, Adjacent, Adjacent+Guard (10M), and +40M Guard channels.

    Tries stepping upward first (+BW/2, +BW, +BW+guard, +BW+case6_gap). If upward targets exceed the max
    supported channel (or are not supported upward), raises an alert and steps downward
    (-BW/2, -BW, -BW-guard, -BW-case6_gap).
    """
    half_step_ch = max(1, bw_mhz // 10)  # 20MHz->2ch (10MHz), 40MHz->4ch (20MHz), 80MHz->8ch (40MHz)
    full_step_ch = max(2, bw_mhz // 5)   # 20MHz->4ch (20MHz), 40MHz->8ch (40MHz), 80MHz->16ch (80MHz)
    guard_step_ch = max(2, (int(guard_mhz) + 4) // 5)  # 10MHz->2ch
    case6_step_ch = max(guard_step_ch + 2, (int(case6_gap_mhz) + 4) // 5)  # 40MHz->8ch

    max_ch = max(supported) if supported else 177
    min_ch = min(supported) if supported else 36

    up_half = primary_ch + half_step_ch
    up_adj = primary_ch + full_step_ch
    up_guard = primary_ch + full_step_ch + guard_step_ch
    up_bw_gap = primary_ch + full_step_ch + case6_step_ch
    down_half = primary_ch - half_step_ch
    down_adj = primary_ch - full_step_ch
    down_guard = primary_ch - full_step_ch - guard_step_ch
    down_bw_gap = primary_ch - full_step_ch - case6_step_ch

    alerts: list[str] = []
    up_ok = (up_half <= max_ch and up_adj <= max_ch and up_guard <= max_ch and up_bw_gap <= max_ch) and (
        up_half in supported and up_adj in supported
    )

    if up_ok:
        chosen_guard = (
            _nearest_supported(up_guard, [c for c in supported if c >= up_adj + 2], exclude={primary_ch, up_half, up_adj})
            or up_guard
        )
        chosen_bw_gap = (
            _nearest_supported(up_bw_gap, [c for c in supported if c > chosen_guard], exclude={primary_ch, up_half, up_adj, chosen_guard})
            or up_bw_gap
        )
        plan = {
            "cochannel": primary_ch,
            "half_bw": up_half,
            "adjacent": up_adj,
            "adjacent_guard": chosen_guard,
            "full_bw_gap": chosen_bw_gap,
        }
        actual_gap = (chosen_guard - up_adj) * 5
        full_gap = (chosen_bw_gap - up_adj) * 5
        step_note = (
            f"Co-Channel (Ch {primary_ch}) → Half-BW (+{bw_mhz // 2} MHz, Ch {up_half}) "
            f"→ Adjacent (+{bw_mhz} MHz, Ch {up_adj}) → +{actual_gap}M Guard (Ch {chosen_guard}) "
            f"→ +{full_gap}M Gap (Ch {chosen_bw_gap})"
        )
        return plan, alerts, step_note

    # Stepping upward hit max supported channel (or unavailable) → alert & step downward!
    chosen_half = _nearest_supported(down_half, supported, exclude={primary_ch}) or down_half
    chosen_adj = (
        _nearest_supported(down_adj, supported, exclude={primary_ch, chosen_half}) or down_adj
    )
    further_down = [c for c in supported if c <= chosen_adj - 2]
    chosen_guard = (
        _nearest_supported(down_guard, further_down, exclude={primary_ch, chosen_half, chosen_adj})
        or down_guard
    )
    far_down = [c for c in supported if c < chosen_guard]
    chosen_bw_gap = (
        _nearest_supported(down_bw_gap, far_down, exclude={primary_ch, chosen_half, chosen_adj, chosen_guard})
        or down_bw_gap
    )
    actual_gap = abs(chosen_adj - chosen_guard) * 5
    full_gap = abs(chosen_adj - chosen_bw_gap) * 5
    alert_msg = (
        f"No further channel available above Ch {max_ch} for {bw_mhz} MHz "
        f"(supported range Ch {min_ch}–{max_ch}) — secondary stepping downward to "
        f"Ch {chosen_half} (-{bw_mhz // 2} MHz), Ch {chosen_adj} (-{bw_mhz} MHz), "
        f"Ch {chosen_guard} (+{actual_gap} MHz guard), and Ch {chosen_bw_gap} (+{full_gap} MHz gap)."
    )
    _log(f"INFO: {alert_msg}")
    alerts.append(alert_msg)

    plan = {
        "cochannel": primary_ch,
        "half_bw": chosen_half,
        "adjacent": chosen_adj,
        "adjacent_guard": chosen_guard,
        "full_bw_gap": chosen_bw_gap,
    }
    step_note = (
        f"Co-Channel (Ch {primary_ch}) → Half-BW (Ch {chosen_half}) → Adjacent (Ch {chosen_adj}) "
        f"→ +{actual_gap}M Guard (Ch {chosen_guard}) → +{full_gap}M Gap (Ch {chosen_bw_gap})"
    )
    return plan, alerts, step_note


def read_bts_per(ip: str, user: str, password: str) -> float | None:
    """Read BTS PER = max(l_rtx, r_rtx) from /sys/class/kwn/sua1/statistics."""
    try:
        raw = _ssh(
            ip,
            user,
            password,
            f"for f in l_rtx r_rtx; do echo \"$f=$(cat {PER_STAT_DIR}/$f 2>/dev/null)\"; done",
            timeout_s=15,
        )
    except Exception:
        return None
    vals: list[float] = []
    for line in (raw or "").splitlines():
        if "=" in line:
            _, v = line.split("=", 1)
            m = re.search(r"-?\d+(?:\.\d+)?", v)
            if m:
                vals.append(float(m.group(0)))
    return max(vals) if vals else None


def _start_continuous_ping(
    target_ip: str,
    *,
    duration_s: int,
    jump: str = "",
    jump_password: str = "",
) -> subprocess.Popen[str]:
    """Run continuous ping across the entire case so latency is always captured."""
    cmd_str = f"ping -n -i 0.5 -W 2 -w {int(duration_s) + 4} {shlex.quote(target_ip)} 2>&1 || true"
    if jump:
        cmd = [
            "sshpass", "-p", jump_password, "ssh",
            "-T", "-o", "LogLevel=ERROR", "-o", "StrictHostKeyChecking=no",
            "-o", "UserKnownHostsFile=/dev/null", "-o", "ConnectTimeout=10",
            jump, cmd_str,
        ]
    else:
        cmd = ["bash", "-lc", cmd_str]
    return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


def _finish_continuous_ping(proc: subprocess.Popen[str]) -> list[float]:
    try:
        out, _ = proc.communicate(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, _ = proc.communicate(timeout=5)
    return [float(m.group(1)) for m in RTT_RE.finditer(out or "")]


def _log_link_phy_state(ip: str, user: str, password: str, label: str) -> None:
    """Log TX power and station PHY rate before pushing traffic."""
    try:
        raw = _ssh(
            ip,
            user,
            password,
            "iwconfig ath1 2>/dev/null | grep -E 'Frequency|Bit Rate|Tx-Power'; "
            "wlanconfig ath1 list sta 2>/dev/null | awk 'NR==2{print \"STA_TX=\"$4\" STA_RX=\"$5\" RSSI=\"$6}'",
            timeout_s=15,
        )
        one_line = " | ".join(line.strip() for line in (raw or "").splitlines() if line.strip())
        _log(f"{label} {ip} PHY state: {one_line}")
    except Exception as exc:
        _log(f"{label} {ip} PHY state unread: {exc}")


def _prewarm_trex_server(endpoint: dict[str, Any]) -> None:
    """Warm up Secondary TRex server (deploy client + start daemon + verify ports UP)."""
    from traffic.trex_runner import run_trex_stats_check

    _log(f"Pre-warming Secondary TRex server on {endpoint['server']} (ports {endpoint['ports']})")
    run_trex_stats_check(
        trex_server=str(endpoint["server"]),
        duration_s=3,
        trex_user=str(endpoint["user"]),
        trex_password=str(endpoint["password"]),
        trex_dir=str(endpoint["directory"]),
        trex_pythonpath=str(endpoint["pythonpath"]),
        trex_client_script=str(endpoint["client_script"]),
        trex_ports=str(endpoint["ports"]),
        trex_server_cores=int(endpoint["cores"]),
        trex_server_startup_s=int(endpoint["startup_s"]),
        trex_su_count=1,
        trex_dl_bw="10M",
        trex_ul_bw="10M",
        trex_packet_size=1500,
        trex_direction="bidi",
        trex_protocol="udp",
        deploy_client_script=True,
        restart_only_if_down=True,
        expected_min_mbps=0,
        run_mode="max_throughput",
    )
    _log(f"Secondary TRex {endpoint['server']} warmed up and ports UP")


def _trex_direction_arg(direction: str) -> str:
    d = direction.strip().lower()
    if d in ("dl", "downlink"):
        return "dl"
    if d in ("ul", "uplink"):
        return "ul"
    return "bidi"


def _run_secondary_trex_bg(
    *,
    endpoint: dict[str, Any],
    duration_s: int,
    offer_mbps: int,
    direction: str,
    deploy: bool,
    result_box: dict[str, Any],
) -> threading.Thread:
    """Run TRex on the secondary PC in a background thread during an interference case."""
    from traffic.trex_runner import run_trex_stats_check

    def _worker() -> None:
        try:
            res = run_trex_stats_check(
                trex_server=str(endpoint["server"]),
                duration_s=int(duration_s),
                trex_user=str(endpoint["user"]),
                trex_password=str(endpoint["password"]),
                trex_dir=str(endpoint["directory"]),
                trex_pythonpath=str(endpoint["pythonpath"]),
                trex_client_script=str(endpoint["client_script"]),
                trex_ports=str(endpoint["ports"]),
                trex_server_cores=int(endpoint["cores"]),
                trex_server_startup_s=int(endpoint["startup_s"]),
                trex_su_count=1,
                trex_dl_bw=f"{int(offer_mbps)}M",
                trex_ul_bw=f"{int(offer_mbps)}M",
                trex_packet_size=1500,
                trex_direction=_trex_direction_arg(direction),
                trex_protocol="udp",
                trex_svlan=endpoint.get("svlan"),
                trex_cvlan=endpoint.get("cvlan"),
                trex_qinq_enabled=bool(endpoint.get("svlan") and endpoint.get("cvlan")),
                profile_tb=endpoint.get("testbed") or {},
                deploy_client_script=deploy,
                restart_only_if_down=True,
                expected_min_mbps=0,
                run_mode="max_throughput",
            )
            dl = float((res.get("downlink") or {}).get("rx_mbps") or 0.0)
            ul = float((res.get("uplink") or {}).get("rx_mbps") or 0.0)
            result_box["dl_mbps"] = dl
            result_box["ul_mbps"] = ul
            result_box["total_mbps"] = round(dl + ul, 2)
        except Exception as exc:
            _log(f"Secondary TRex warning: {exc}")
            result_box["error"] = str(exc)

    t = threading.Thread(target=_worker, daemon=True)
    t.start()
    return t


def _bw_offer_caps(bw_mhz: int) -> tuple[int, int]:
    """Return (primary_max_mbps, secondary_max_mbps) per direction for the operating BW."""
    if bw_mhz <= 20:
        return 100, 100
    if bw_mhz <= 40:
        return 250, 150
    return 400, 200


def _run_primary_case(
    *,
    case_key: str,
    case_label: str,
    case_subtitle: str,
    primary_ch: int,
    bw_mhz: int,
    secondary_ch: int | None,
    direction: str,
    args: argparse.Namespace,
    primary_ep: dict[str, Any],
    secondary_ep: dict[str, Any] | None,
    deploy_primary: bool,
    deploy_secondary: bool,
) -> dict[str, Any]:
    """Run one case (Baseline / Co-Channel / Half-BW / Adjacent) and collect all metrics."""
    from traffic.trex_runner import parse_trex_client_output, run_trex_stats_check

    sec_thread: threading.Thread | None = None
    sec_box: dict[str, Any] = {}
    pri_cap, sec_cap = _bw_offer_caps(int(bw_mhz))
    primary_offer = min(pri_cap, max(1, int(args.offer_mbps or pri_cap)))
    secondary_offer = min(sec_cap, max(1, int(args.secondary_offer_mbps or sec_cap)))

    if secondary_ch is not None and secondary_ep is not None:
        _log(
            f"[{case_key}] Starting Secondary TRex ({secondary_offer}+{secondary_offer}M max, {direction}) "
            f"on {secondary_ep['server']}"
        )
        sec_thread = _run_secondary_trex_bg(
            endpoint=secondary_ep,
            duration_s=int(args.duration_s) + 14,
            offer_mbps=secondary_offer,
            direction=direction,
            deploy=deploy_secondary,
            result_box=sec_box,
        )
        time.sleep(5)  # allow secondary TRex client to begin transmitting before Primary starts

    # Capture pre-traffic RF (Secondary only, before Primary TRex starts) to measure
    # how much of Primary's channel Secondary alone is occupying.
    pre_obss_list: list[float | int | None] = []
    pre_util_list: list[float | int | None] = []
    pre_free_list: list[float | int | None] = []
    n_pre = max(1, int(args.pre_rf_reads))
    for i in range(n_pre):
        try:
            rf_pre = read_rf(args.primary, args.user, args.device_password)
            pre_obss_list.append(rf_pre.get("obss_pct"))
            pre_util_list.append(rf_pre.get("util_pct"))
            pre_free_list.append(rf_pre.get("free_pct"))
            _log(
                f"[{case_key}] pre-traffic RF read {i + 1}/{n_pre}: "
                f"OBSS={rf_pre.get('obss_pct')}% util={rf_pre.get('util_pct')}% free={rf_pre.get('free_pct')}%"
            )
        except Exception as exc:
            _log(f"[{case_key}] pre-traffic RF read warning: {exc}")
        if i < n_pre - 1:
            time.sleep(float(args.pre_rf_interval_s))
    pre_obss_pct = _avg(pre_obss_list)
    pre_chan_util_pct = _avg(pre_util_list)
    pre_free_air_pct = _avg(pre_free_list)
    _log(
        f"[{case_key}] pre-traffic RF (Secondary only): "
        f"OBSS={pre_obss_pct}% util={pre_chan_util_pct}% free={pre_free_air_pct}%"
    )

    # Continuous background ping across the whole case so latency is always captured
    ping_proc = _start_continuous_ping(
        args.primary_cpe,
        duration_s=int(args.duration_s),
        jump=args.jump,
        jump_password=args.jump_password,
    )

    samples: list[dict[str, Any]] = []
    next_due = float(args.sample_s)

    def on_progress(elapsed: float, text: str) -> None:
        nonlocal next_due
        if elapsed + 0.25 < next_due or elapsed > float(args.duration_s):
            return
        rf = {}
        try:
            rf = read_rf(args.primary, args.user, args.device_password)
        except Exception as exc:
            _log(f"[{case_key}] RF read warning: {exc}")

        parsed = parse_trex_client_output(text or "")
        dl_cur = float((parsed.get("downlink") or {}).get("rx_mbps") or 0.0)
        ul_cur = float((parsed.get("uplink") or {}).get("rx_mbps") or 0.0)
        dl_l = (parsed.get("downlink") or {}).get("loss_pct")
        ul_l = (parsed.get("uplink") or {}).get("loss_pct")
        cur_losses = [float(v) for v in (dl_l, ul_l) if v is not None]
        per = round(max(cur_losses), 2) if cur_losses else None
        if direction == "downlink":
            cur_tput = dl_cur
        elif direction == "uplink":
            cur_tput = ul_cur
        else:
            cur_tput = round(dl_cur + ul_cur, 2)

        sample = {
            "t_s": round(elapsed, 1),
            "primary_tput_mbps": cur_tput if cur_tput > 0 else None,
            "obss_pct": rf.get("obss_pct"),
            "chan_util_pct": rf.get("util_pct"),
            "free_air_pct": rf.get("free_pct"),
            "per_pct": per,
            "latency_ms": None,
        }
        samples.append(sample)
        _log(
            f"[{case_key}] t={int(elapsed)}s tput={cur_tput:.1f}M "
            f"OBSS={rf.get('obss_pct')}% util={rf.get('util_pct')}% PER(loss)={per}%"
        )
        next_due = elapsed + float(args.sample_s)

    _log(
        f"[{case_key}] Running Primary TRex ({primary_offer}+{primary_offer}M max, {direction}, {args.duration_s}s) "
        f"on {primary_ep['server']}"
    )
    res = run_trex_stats_check(
        trex_server=str(primary_ep["server"]),
        duration_s=int(args.duration_s),
        trex_user=str(primary_ep["user"]),
        trex_password=str(primary_ep["password"]),
        trex_dir=str(primary_ep["directory"]),
        trex_pythonpath=str(primary_ep["pythonpath"]),
        trex_client_script=str(primary_ep["client_script"]),
        trex_ports=str(primary_ep["ports"]),
        trex_server_cores=int(primary_ep["cores"]),
        trex_server_startup_s=int(primary_ep["startup_s"]),
        trex_su_count=1,
        trex_dl_bw=f"{primary_offer}M",
        trex_ul_bw=f"{primary_offer}M",
        trex_packet_size=1500,
        trex_direction=_trex_direction_arg(direction),
        trex_protocol="udp",
        trex_svlan=primary_ep.get("svlan"),
        trex_cvlan=primary_ep.get("cvlan"),
        trex_qinq_enabled=bool(primary_ep.get("svlan") and primary_ep.get("cvlan")),
        profile_tb=primary_ep.get("testbed") or {},
        deploy_client_script=deploy_primary,
        restart_only_if_down=True,
        expected_min_mbps=0,
        run_mode="max_throughput",
        on_progress=on_progress,
    )

    all_rtts = _finish_continuous_ping(ping_proc)
    if sec_thread is not None:
        sec_thread.join(timeout=30)

    dl_rx = float((res.get("downlink") or {}).get("rx_mbps") or 0.0)
    ul_rx = float((res.get("uplink") or {}).get("rx_mbps") or 0.0)
    dl_loss = (res.get("downlink") or {}).get("loss_pct")
    ul_loss = (res.get("uplink") or {}).get("loss_pct")
    loss_vals = [float(v) for v in (dl_loss, ul_loss) if v is not None]
    packet_loss_pct = round(max(loss_vals), 2) if loss_vals else None
    if direction == "downlink":
        primary_total = dl_rx
    elif direction == "uplink":
        primary_total = ul_rx
    else:
        primary_total = round(dl_rx + ul_rx, 2)

    # Map continuous ping RTTs onto the sample timestamps so the Latency graph is always populated
    if all_rtts and samples:
        chunk = max(1, len(all_rtts) // len(samples))
        for i, s in enumerate(samples):
            lo = i * chunk
            hi = len(all_rtts) if i == len(samples) - 1 else min(len(all_rtts), (i + 1) * chunk)
            bucket = all_rtts[lo:hi]
            if bucket:
                s["latency_ms"] = round(statistics.fmean(bucket), 2)
    elif all_rtts and not samples:
        step = float(args.duration_s) / max(1, len(all_rtts))
        for i, rtt in enumerate(all_rtts):
            samples.append({"t_s": round((i + 1) * step, 1), "latency_ms": rtt})

    if all_rtts:
        _log(
            f"[{case_key}] latency ({len(all_rtts)} pings): "
            f"min={min(all_rtts):.2f}ms avg={statistics.fmean(all_rtts):.2f}ms max={max(all_rtts):.2f}ms"
        )
    else:
        _log(f"[{case_key}] WARNING: NO ping replies received from {args.primary_cpe}!")

    # Backfill sample throughput & PER(loss) if intermediate progress lacked rate/loss lines
    for s in samples:
        if s.get("primary_tput_mbps") is None and primary_total > 0:
            s["primary_tput_mbps"] = primary_total
        if s.get("per_pct") is None and packet_loss_pct is not None:
            s["per_pct"] = packet_loss_pct

    return {
        "key": case_key,
        "label": case_label,
        "subtitle": case_subtitle,
        "primary_ch": int(primary_ch),
        "primary_bw_mhz": int(bw_mhz),
        "secondary_ch": int(secondary_ch) if secondary_ch is not None else None,
        "secondary_bw_mhz": int(bw_mhz) if secondary_ch is not None else None,
        "primary_tput_mbps": round(primary_total, 2),
        "primary_dl_mbps": round(dl_rx, 2) if direction in ("bidi", "downlink") else None,
        "primary_ul_mbps": round(ul_rx, 2) if direction in ("bidi", "uplink") else None,
        "dl_loss_pct": round(float(dl_loss), 2) if dl_loss is not None else None,
        "ul_loss_pct": round(float(ul_loss), 2) if ul_loss is not None else None,
        "packet_loss_pct": packet_loss_pct,
        "secondary_tput_mbps": sec_box.get("total_mbps"),
        "latency_min_ms": round(min(all_rtts), 2) if all_rtts else None,
        "latency_avg_ms": round(statistics.fmean(all_rtts), 2) if all_rtts else None,
        "latency_max_ms": round(max(all_rtts), 2) if all_rtts else None,
        "per_avg_pct": packet_loss_pct,
        "pre_obss_pct": pre_obss_pct,
        "pre_chan_util_pct": pre_chan_util_pct,
        "pre_free_air_pct": pre_free_air_pct,
        "pre_obss_samples": pre_obss_list,
        "pre_chan_util_samples": pre_util_list,
        "obss_avg_pct": _avg([s.get("obss_pct") for s in samples]),
        "chan_util_avg_pct": _avg([s.get("chan_util_pct") for s in samples]),
        "free_air_avg_pct": _avg([s.get("free_air_pct") for s in samples]),
        "samples": samples,
    }


def _secondary_trex_endpoint(args: argparse.Namespace) -> dict[str, Any]:
    from config.defaults import TRAFFIC_DEFAULTS

    defaults = TRAFFIC_DEFAULTS["trex"]
    return {
        "server": args.secondary_trex_server,
        "user": args.secondary_trex_user or str(defaults["user"]),
        "password": args.secondary_trex_password or str(defaults["password"]),
        "directory": args.secondary_trex_dir or str(defaults["directory"]),
        "pythonpath": str(defaults["pythonpath"]),
        "client_script": str(defaults["client_script"]),
        "ports": args.secondary_trex_ports,
        "cores": 1,
        "startup_s": 15,
        "testbed": {},
        "svlan": None,
        "cvlan": None,
    }


def _find_clean_per_throughput(
    *,
    case_key: str,
    max_result: dict[str, Any],
    secondary_ch: int | None,
    direction: str,
    args: argparse.Namespace,
    primary_ep: dict[str, Any],
    secondary_ep: dict[str, Any] | None,
) -> dict[str, Any]:
    """Binary-search the highest Primary throughput where average BTS PER < target (default 1%)."""
    from traffic.trex_runner import run_trex_stats_check

    per_target = float(args.per_target_pct)
    max_per = max_result.get("per_avg_pct")
    if max_per is not None and float(max_per) < per_target:
        _log(
            f"[{case_key}][PER<{per_target:g}%] Already met at Max Throughput "
            f"({max_result['primary_tput_mbps']}M, PER={max_per}%)"
        )
        return {
            "clean_tput_mbps": max_result["primary_tput_mbps"],
            "clean_dl_mbps": max_result.get("primary_dl_mbps"),
            "clean_ul_mbps": max_result.get("primary_ul_mbps"),
            "clean_per_pct": max_per,
            "clean_offer_mbps": min(400, int(args.offer_mbps)),
        }

    primary_cap = min(400, max(25, int(args.offer_mbps)))
    pri_cap, sec_cap = _bw_offer_caps(int(max_result.get("primary_bw_mhz") or 80))
    secondary_offer = min(sec_cap, max(1, int(args.secondary_offer_mbps or sec_cap)))
    achieved_per_dir = int(
        (float(max_result.get("primary_tput_mbps") or 0.0) / (2.0 if direction == "bidi" else 1.0))
    )
    lo = 25
    hi = min(primary_cap, max(lo + 25, achieved_per_dir))
    step_s = max(10, int(args.clean_step_s))
    steps = max(2, int(args.clean_steps))

    best: dict[str, Any] = {
        "clean_tput_mbps": None,
        "clean_dl_mbps": None,
        "clean_ul_mbps": None,
        "clean_per_pct": None,
        "clean_offer_mbps": None,
    }

    _log(
        f"[{case_key}][PER<{per_target:g}%] Searching clean throughput "
        f"(bounds {lo}..{hi}M/dir, {steps} steps × {step_s}s)"
    )

    for idx in range(steps):
        if lo > hi:
            break
        mid = (lo + hi) // 2
        sec_thread: threading.Thread | None = None
        sec_box: dict[str, Any] = {}
        if secondary_ch is not None and secondary_ep is not None:
            sec_thread = _run_secondary_trex_bg(
                endpoint=secondary_ep,
                duration_s=step_s + 8,
                offer_mbps=secondary_offer,
                direction=direction,
                deploy=False,
                result_box=sec_box,
            )
            time.sleep(3)

        per_samples: list[float] = []
        next_due = 3.0

        def _on_prog(elapsed: float, _text: str) -> None:
            nonlocal next_due
            if elapsed + 0.2 < next_due:
                return
            p = read_bts_per(args.primary, args.user, args.device_password)
            if p is not None:
                per_samples.append(p)
            next_due = elapsed + 3.0

        res = run_trex_stats_check(
            trex_server=str(primary_ep["server"]),
            duration_s=step_s,
            trex_user=str(primary_ep["user"]),
            trex_password=str(primary_ep["password"]),
            trex_dir=str(primary_ep["directory"]),
            trex_pythonpath=str(primary_ep["pythonpath"]),
            trex_client_script=str(primary_ep["client_script"]),
            trex_ports=str(primary_ep["ports"]),
            trex_server_cores=int(primary_ep["cores"]),
            trex_server_startup_s=int(primary_ep["startup_s"]),
            trex_su_count=1,
            trex_dl_bw=f"{mid}M",
            trex_ul_bw=f"{mid}M",
            trex_packet_size=1500,
            trex_direction=_trex_direction_arg(direction),
            trex_protocol="udp",
            trex_svlan=primary_ep.get("svlan"),
            trex_cvlan=primary_ep.get("cvlan"),
            trex_qinq_enabled=bool(primary_ep.get("svlan") and primary_ep.get("cvlan")),
            profile_tb=primary_ep.get("testbed") or {},
            deploy_client_script=False,
            restart_only_if_down=True,
            expected_min_mbps=0,
            run_mode="max_throughput",
            on_progress=_on_prog,
        )
        if sec_thread is not None:
            sec_thread.join(timeout=20)

        dl_rx = float((res.get("downlink") or {}).get("rx_mbps") or 0.0)
        ul_rx = float((res.get("uplink") or {}).get("rx_mbps") or 0.0)
        dl_l = (res.get("downlink") or {}).get("loss_pct")
        ul_l = (res.get("uplink") or {}).get("loss_pct")
        losses = [float(v) for v in (dl_l, ul_l) if v is not None]
        avg_per = round(max(losses), 2) if losses else None
        total = dl_rx if direction == "downlink" else (ul_rx if direction == "uplink" else round(dl_rx + ul_rx, 2))
        ok = (avg_per is not None) and (avg_per < per_target)
        _log(
            f"[{case_key}][PER<{per_target:g}%] step {idx + 1}/{steps}: "
            f"offer={mid}+{mid}M -> tput={total:.1f}M PER={avg_per}% -> {'PASS' if ok else 'HIGH'}"
        )
        if ok:
            best = {
                "clean_tput_mbps": round(total, 2),
                "clean_dl_mbps": round(dl_rx, 2) if direction in ("bidi", "downlink") else None,
                "clean_ul_mbps": round(ul_rx, 2) if direction in ("bidi", "uplink") else None,
                "clean_per_pct": avg_per,
                "clean_offer_mbps": mid,
            }
            lo = mid + 1
        else:
            hi = mid - 1

    return best


def _write_csv(cases: list[dict[str, Any]], path: Path) -> None:
    fields = [
        "case", "primary_ch", "primary_bw_mhz", "secondary_ch", "secondary_bw_mhz",
        "overlap_mhz", "overlap_pct", "primary_tput_mbps", "primary_dl_mbps",
        "primary_ul_mbps", "packet_loss_pct", "dl_loss_pct", "ul_loss_pct",
        "secondary_tput_mbps", "latency_min_ms", "latency_avg_ms", "latency_max_ms",
        "per_avg_pct", "pre_obss_pct", "pre_chan_util_pct", "pre_free_air_pct",
        "obss_avg_pct", "chan_util_avg_pct", "free_air_avg_pct",
    ]
    with path.open("w", newline="", encoding="utf-8") as fp:
        w = csv.DictWriter(fp, fieldnames=fields)
        w.writeheader()
        for c in cases:
            ov_mhz, ov_pct = compute_overlap_mhz(
                c["primary_ch"], c["primary_bw_mhz"], c.get("secondary_ch"), c.get("secondary_bw_mhz")
            )
            w.writerow({
                "case": c["key"],
                "primary_ch": c["primary_ch"],
                "primary_bw_mhz": c["primary_bw_mhz"],
                "secondary_ch": c.get("secondary_ch") or "",
                "secondary_bw_mhz": c.get("secondary_bw_mhz") or "",
                "overlap_mhz": round(ov_mhz, 1),
                "overlap_pct": round(ov_pct, 1),
                "primary_tput_mbps": c.get("primary_tput_mbps"),
                "primary_dl_mbps": c.get("primary_dl_mbps"),
                "primary_ul_mbps": c.get("primary_ul_mbps"),
                "packet_loss_pct": c.get("packet_loss_pct"),
                "dl_loss_pct": c.get("dl_loss_pct"),
                "ul_loss_pct": c.get("ul_loss_pct"),
                "secondary_tput_mbps": c.get("secondary_tput_mbps"),
                "latency_min_ms": c.get("latency_min_ms"),
                "latency_avg_ms": c.get("latency_avg_ms"),
                "latency_max_ms": c.get("latency_max_ms"),
                "per_avg_pct": c.get("per_avg_pct"),
                "pre_obss_pct": c.get("pre_obss_pct"),
                "pre_chan_util_pct": c.get("pre_chan_util_pct"),
                "pre_free_air_pct": c.get("pre_free_air_pct"),
                "obss_avg_pct": c.get("obss_avg_pct"),
                "chan_util_avg_pct": c.get("chan_util_avg_pct"),
                "free_air_avg_pct": c.get("free_air_avg_pct"),
            })


def run_campaign(args: argparse.Namespace) -> int:
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    if args.sample_only:
        out_html = ARTIFACTS / "CoChannel_Overlap_Sample_Report.html"
        write_cochannel_overlap_report(build_sample_payload(), out_html)
        _log(f"Sample report written: {out_html}")
        try:
            subprocess.Popen(["xdg-open", str(out_html)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            pass
        return 0

    user = args.user
    pw = args.device_password
    bw_mhz = int(args.bw) if args.bw else _detect_primary_bw(args.primary, user, pw)
    htmode = f"HT{bw_mhz}"
    primary_ch = int(args.primary_ch)

    # 1. Disable traffic shaping (CPE-only on this FW) & DCS on both links
    try:
        disable_primary_shaping(args.primary_cpe, user, pw)
    except Exception as exc:
        _log(f"Primary CPE {args.primary_cpe} shaping disable warning: {exc}")
    try:
        disable_primary_shaping(args.secondary_cpe, user, pw)
    except Exception as exc:
        _log(f"Secondary CPE {args.secondary_cpe} shaping disable warning: {exc}")
    _disable_dcs(args.primary, user, pw, "Primary")
    _disable_dcs(args.secondary, user, pw, "Secondary")

    # 2. Put Primary on primary_ch / bw_mhz
    _log(f"Setting Primary {args.primary} to Ch {primary_ch} ({htmode})")
    _apply_channel(args.primary, user, pw, primary_ch, bandwidth=htmode)
    _wait_link(args.primary, user, pw, expect=primary_ch)

    # 3. Plan secondary channels (upward first; alert + downward fallback if max exceeded)
    supported = _read_supported_channels(args.secondary, user, pw, bw_mhz)
    ch_plan, alerts, step_note = plan_secondary_channels(
        primary_ch,
        bw_mhz,
        supported,
        guard_mhz=int(args.guard_mhz),
        case6_gap_mhz=int(args.case6_gap_mhz),
    )
    _log(f"Secondary channel plan ({htmode}): {ch_plan}")
    _log_link_phy_state(args.primary, user, pw, "Primary")
    _log_link_phy_state(args.secondary, user, pw, "Secondary")

    only_cases = {k.strip() for k in str(args.only_case or "").split(",") if k.strip()}
    run_baseline = (not only_cases) or ("baseline" in only_cases)

    # Move Secondary to lowest supported channel during Baseline so there is zero RF overlap
    baseline_sec_ch = min(supported) if supported else 38
    if run_baseline and abs(baseline_sec_ch - primary_ch) >= 20:
        _log(f"[baseline] Shifting Secondary {args.secondary} far away to Ch {baseline_sec_ch} ({htmode}) for clean Baseline")
        _apply_channel(args.secondary, user, pw, baseline_sec_ch, bandwidth=htmode)
        _wait_link(args.secondary, user, pw, expect=baseline_sec_ch)

    primary_ep = _trex_endpoint(args.stand, args.primary, args.primary_cpe, args.trex_server)
    secondary_ep = _secondary_trex_endpoint(args)

    try:
        fw = _ssh(args.primary, user, pw, "cat /etc/version 2>/dev/null || uname -r", timeout_s=15)
    except Exception:
        fw = "unknown"

    directions = [d.strip().lower() for d in args.directions.split(",") if d.strip()]
    if not directions:
        directions = ["bidi"]

    deploy_p = True
    deploy_s = True
    try:
        for direction in directions:
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            cases: list[dict[str, Any]] = []

            if run_baseline:
                # Case 1: Baseline (Primary only, shaping OFF)
                base_res = _run_primary_case(
                    case_key="baseline",
                    case_label="1. Baseline (No Interference)",
                    case_subtitle=f"Primary Ch {primary_ch} ({bw_mhz} MHz) · Shaping OFF",
                    primary_ch=primary_ch,
                    bw_mhz=bw_mhz,
                    secondary_ch=None,
                    direction=direction,
                    args=args,
                    primary_ep=primary_ep,
                    secondary_ep=None,
                    deploy_primary=deploy_p,
                    deploy_secondary=False,
                )
                deploy_p = False
                if args.run_clean_per:
                    base_res.update(
                        _find_clean_per_throughput(
                            case_key="baseline",
                            max_result=base_res,
                            secondary_ch=None,
                            direction=direction,
                            args=args,
                            primary_ep=primary_ep,
                            secondary_ep=None,
                        )
                    )
                cases.append(base_res)

            # Pre-warm Secondary TRex before Case 2 so Co-Channel gets full overlap from t=0
            try:
                _prewarm_trex_server(secondary_ep)
                deploy_s = False
            except Exception as exc:
                _log(f"Secondary TRex pre-warm warning: {exc}")

            # Cases 2–6: Co-Channel, Half-BW Overlap, Adjacent, Adjacent + Guard, Adjacent + Full-BW Gap
            gap_mhz = abs(ch_plan["adjacent"] - ch_plan["adjacent_guard"]) * 5
            full_gap_mhz = abs(ch_plan["adjacent"] - ch_plan["full_bw_gap"]) * 5
            interference_specs = [
                ("cochannel", "2. Co-Channel (Same Ch)", ch_plan["cochannel"]),
                ("half_bw", f"3. Half-BW Overlap (50% spectral, {htmode} Sec)", ch_plan["half_bw"]),
                ("adjacent", "4. Adjacent Channel (0%)", ch_plan["adjacent"]),
                ("adjacent_guard", f"5. Adjacent + {gap_mhz} MHz Guard", ch_plan["adjacent_guard"]),
                ("full_bw_gap", f"6. Adjacent + {full_gap_mhz} MHz Guard", ch_plan["full_bw_gap"]),
            ]
            if only_cases:
                interference_specs = [s for s in interference_specs if s[0] in only_cases]
            for key, label, sec_ch in interference_specs:
                _log(f"[{key}] Moving Secondary {args.secondary} to Ch {sec_ch} ({htmode})")
                _apply_channel(args.secondary, user, pw, sec_ch, bandwidth=htmode)
                _wait_link(args.secondary, user, pw, expect=sec_ch)
                _log_link_phy_state(args.secondary, user, pw, f"Secondary[{key}]")
                time.sleep(float(args.settle_s))

                ov_mhz, ov_pct = compute_overlap_mhz(primary_ch, bw_mhz, sec_ch, bw_mhz)
                if key == "adjacent_guard":
                    subtitle = f"Ch {primary_ch} vs Ch {sec_ch} (+{gap_mhz}M guard)"
                elif key == "full_bw_gap":
                    subtitle = f"Ch {primary_ch} vs Ch {sec_ch} (+{full_gap_mhz}M gap)"
                elif ov_mhz == 0:
                    subtitle = f"Ch {primary_ch} vs Ch {sec_ch} (edge)"
                else:
                    subtitle = f"Ch {primary_ch} vs Ch {sec_ch} ({int(round(ov_pct))}%)"
                case_res = _run_primary_case(
                    case_key=key,
                    case_label=label,
                    case_subtitle=subtitle,
                    primary_ch=primary_ch,
                    bw_mhz=bw_mhz,
                    secondary_ch=sec_ch,
                    direction=direction,
                    args=args,
                    primary_ep=primary_ep,
                    secondary_ep=secondary_ep,
                    deploy_primary=False,
                    deploy_secondary=deploy_s,
                )
                deploy_s = False
                if args.run_clean_per:
                    case_res.update(
                        _find_clean_per_throughput(
                            case_key=key,
                            max_result=case_res,
                            secondary_ch=sec_ch,
                            direction=direction,
                            args=args,
                            primary_ep=primary_ep,
                            secondary_ep=secondary_ep,
                        )
                    )
                cases.append(case_res)

            payload = {
                "is_sample": False,
                "title": f"Co-Channel, Half-BW Overlap & Adjacent-Channel Report ({direction.upper()})",
                "stand": args.stand,
                "fw_version": fw,
                "protocol": "TRex",
                "direction": direction.upper(),
                "duration_s": int(args.duration_s),
                "shaping_note": "Disabled (Max Throughput)",
                "alerts": alerts,
                "step_direction_note": step_note,
                "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
                "cases": cases,
            }

            stem = f"CoChannel_Overlap_{direction}_{stamp}"
            json_path = ARTIFACTS / f"{stem}.json"
            csv_path = ARTIFACTS / f"{stem}.csv"
            html_path = ARTIFACTS / f"{stem}.html"
            json_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            _write_csv(cases, csv_path)
            write_cochannel_overlap_report(payload, html_path)
            _log(f"JSON   {json_path}")
            _log(f"CSV    {csv_path}")
            _log(f"REPORT {html_path}")
            try:
                subprocess.Popen(["xdg-open", str(html_path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except Exception:
                pass
    finally:
        _release_trex(primary_ep)
        try:
            _release_trex(secondary_ep)
        except Exception:
            pass

    return 0


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Co-Channel / Half-BW Overlap / Adjacent-Channel interference test (2-PC TRex)"
    )
    p.add_argument("--stand", default="test-qa-lab-01")
    p.add_argument("--primary", default="192.168.3.20", help="Primary BTS IP")
    p.add_argument("--primary-cpe", default="192.168.3.21", help="Primary CPE IP")
    p.add_argument("--secondary", default="192.168.1.111", help="Secondary BTS IP")
    p.add_argument("--secondary-cpe", default="192.168.1.112", help="Secondary CPE IP")
    p.add_argument("--user", default="root")
    p.add_argument("--device-password", default=os.environ.get("COCH_DEVICE_PASSWORD", "Sen@0ubRNwk$"))
    p.add_argument("--primary-ch", type=int, default=167, help="Primary channel (default: 167)")
    p.add_argument(
        "--guard-mhz",
        type=int,
        default=10,
        help="Extra guard-band spacing in MHz beyond adjacent channel for Case 5 (default: 10)",
    )
    p.add_argument(
        "--case6-gap-mhz",
        type=int,
        default=40,
        help="Extra guard-band spacing in MHz beyond adjacent channel for Case 6 (default: 40)",
    )
    p.add_argument(
        "--bw",
        type=int,
        choices=[20, 40, 80],
        default=0,
        help="Operating bandwidth MHz (20, 40, or 80; omit to auto-detect from Primary DUT)",
    )
    p.add_argument(
        "--directions",
        default="bidi",
        help="Comma list of directions: bidi (default), downlink, uplink",
    )
    p.add_argument("--duration-s", type=int, default=60, help="TRex duration per case (seconds)")
    p.add_argument("--sample-s", type=int, default=5, help="RF / PER / latency poll interval (seconds)")
    p.add_argument("--settle-s", type=float, default=8.0, help="Settle time after secondary channel switch")
    p.add_argument("--offer-mbps", type=int, default=0, help="Primary TRex offer Mbps/dir (0=auto by BW: HT20=100, HT40=250, HT80=400)")
    p.add_argument("--secondary-offer-mbps", type=int, default=0, help="Secondary TRex offer Mbps/dir (0=auto by BW: HT20=100, HT40=150, HT80=200)")
    p.add_argument("--per-target-pct", type=float, default=1.0, help="Customer acceptance PER threshold %% (default: 1.0)")
    p.add_argument("--clean-steps", type=int, default=4, help="Binary-search steps for PER < target throughput (default: 4)")
    p.add_argument("--clean-step-s", type=int, default=15, help="Duration per PER < target probe step in seconds (default: 15)")
    p.add_argument("--run-clean-per", action="store_true", help="Also run the PER < target search (off by default)")
    p.add_argument("--trex-server", default="192.168.1.2", help="Primary TRex server IP")
    p.add_argument("--secondary-trex-server", default="192.168.3.3", help="Secondary TRex server IP")
    p.add_argument("--secondary-trex-user", default="")
    p.add_argument("--secondary-trex-password", default=os.environ.get("COCH_SEC_TREX_PASSWORD", ""))
    p.add_argument("--secondary-trex-dir", default="/opt/v3.06")
    p.add_argument("--secondary-trex-ports", default="0,1")
    p.add_argument("--jump", default="qa-lab-01@10.0.150.116", help="Jump host for Primary DUT & Primary TRex")
    p.add_argument("--jump-password", default=os.environ.get("COCH_JUMP_PASSWORD", "senao1234#"))
    p.add_argument("--secondary-jump", default="", help="Optional jump host for Secondary DUT")
    p.add_argument("--secondary-jump-password", default="")
    p.add_argument("--sample-only", action="store_true", help="Generate & open the sample report without running traffic")
    p.add_argument(
        "--only-case",
        default="",
        help="Comma-separated case keys to run, e.g. half_bw (baseline, cochannel, half_bw, adjacent, adjacent_guard, full_bw_gap). Empty = all.",
    )
    p.add_argument("--pre-rf-reads", type=int, default=5, help="Secondary-only RF reads before Primary traffic (default: 5)")
    p.add_argument("--pre-rf-interval-s", type=float, default=2.0, help="Gap between pre-traffic RF reads (default: 2s)")
    return p


def main() -> int:
    args = _parser().parse_args()
    if args.sample_only:
        return run_campaign(args)
    try:
        if args.jump:
            targets = {args.primary: 22, args.primary_cpe: 22, args.trex_server: 22}
            _open_jump(args.jump, args.jump_password, targets)
            _patch_trex_jump(args.trex_server)
        if args.secondary_jump:
            _open_jump(args.secondary_jump, args.secondary_jump_password, {args.secondary: 22})
        return run_campaign(args)
    finally:
        _close_jump()


if __name__ == "__main__":
    raise SystemExit(main())

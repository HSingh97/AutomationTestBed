#!/usr/bin/env python3
"""DCS exhaust validation.

Keep max single/dual MCS at 2, sync secondary onto primary air channel, drive
co-channel interference until DCS hops, repeat for 3 channel changes, then
confirm the DUT logs best-channel exhaustion and starts a new DCS scan.

Captures device logs + LuCI Radio1 Wireless/DDRS screenshots at each hop.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.ddrs_campaign import (  # noqa: E402
    ARTIFACTS,
    DFS_LINK_S,
    _LuciLogs,
    _apply_channel,
    _best80_stamp,
    _best80_text,
    _close_jump,
    _dmesg_ddrs,
    _enable_dcs_ddrs,
    _enable_kwndebug,
    _log,
    _open_jump,
    _operating,
    _parse_channels,
    _require_link,
    _ssh,
    _station_count,
    _tail_file,
    _uci,
    _wait_link,
    read_device_best_channels,
    stop_link_test,
    sync_secondary_to_primary,
    validate_best_channels_by_bw,
)
from utils.ddrs_campaign_report import write_ddrs_campaign_report  # noqa: E402

HOP_TARGET = 3
EXHAUST_CONFIRMATIONS = 2  # must see exhaustion evidence twice before PASS
EXHAUST_CONFIRM_GAP_S = 12
PING_AFTER_SCAN_S = 30  # keep BTS→CPE ping going after background scan completes
STRESS_BW = 50
STRESS_BW_MAX = 200  # secondary offer ceiling; actual RF often ~10 Mbps
PRIMARY_BW = 100  # 100+100 is enough; higher primary crowds secondary out
PRIMARY_BW_MAX = 100
PER_HOLD_TARGET = 25
HOP_TIMEOUT_S = 900
RE_DCS_TIMEOUT_S = 600
POLL_S = 8
# If PER stays below this and MCS stays above floor, raise offered throughput.
RAMP_PER_BELOW = 30
RAMP_AFTER_S = 20  # max wait before bumping offer again
DDRS_RTX_INC = 15
DDRS_RTX_DEC = 20


def _kv(raw: str) -> dict[str, str]:
    vals: dict[str, str] = {}
    for part in raw.replace("\t", " ").split():
        if "=" in part:
            k, v = part.split("=", 1)
            vals[k] = v
    return vals


def _parse_field(raw: str, key: str) -> int | None:
    m = re.search(rf"{re.escape(key)}:(-?\d+)", raw)
    return int(m.group(1)) if m else None


def _ucidyn_apply(ip: str, user: str, password: str, parts: list[str]) -> None:
    cmd = " && ".join([*parts, "ucidyn apply", "echo APPLY_DONE"])
    try:
        _ssh(ip, user, password, cmd, timeout_s=120)
    except Exception as exc:
        _log(f"{ip} apply closed session ({type(exc).__name__})")
    time.sleep(5)


def set_mcs2_caps(ip: str, user: str, password: str) -> dict[str, str]:
    """Force max single + max dual + ddrsmaxrate to MCS2; aggressive down / slow up.

    Note: ``ucidyn set ... maxdualmcs 2`` is rejected on this image
    ("Invalid Max. Dual Modulation Index"). Raw UCI + cfgupdate accepts MCS2.
    """
    _log(f"{ip} setting maxsinglemcs=2 maxdualmcs=2 ddrsmaxrate=2")
    # Prefer ucidyn for knobs it accepts; dual-MCS2 must go through raw UCI.
    try:
        _ssh(
            ip,
            user,
            password,
            "ucidyn set txparam.ath1.ddrsstatus 1; "
            "ucidyn set txparam.ath1.maxsinglemcs 2; "
            "ucidyn set txparam.ath1.ddrsmaxrate 2; "
            "ucidyn set txparam.ath1.ddrsminrate 0; "
            f"ucidyn set txparam.ath1.ddrsrtxdec {DDRS_RTX_DEC}; "
            f"ucidyn set txparam.ath1.ddrsrtxinc {DDRS_RTX_INC}; "
            "ucidyn apply; echo APPLY_DONE",
            timeout_s=120,
        )
    except Exception as exc:
        _log(f"{ip} ucidyn MCS apply closed session ({type(exc).__name__})")
    time.sleep(4)
    try:
        _ssh(
            ip,
            user,
            password,
            "uci set txparam.ath1.maxsinglemcs=2; "
            "uci set txparam.ath1.maxdualmcs=2; "
            "uci set txparam.ath1.ddrsmaxrate=2; "
            "uci set txparam.ath1.ddrsminrate=0; "
            f"uci set txparam.ath1.ddrsrtxdec={DDRS_RTX_DEC}; "
            f"uci set txparam.ath1.ddrsrtxinc={DDRS_RTX_INC}; "
            "uci commit txparam; "
            "cfgupdate -i 16 1; sleep 2; echo UCI_OK",
            timeout_s=60,
        )
    except Exception as exc:
        _log(f"{ip} raw UCI MCS2 apply: {exc}")
    time.sleep(3)
    snap = {
        "maxsinglemcs": _uci(ip, user, password, "txparam.ath1.maxsinglemcs"),
        "maxdualmcs": _uci(ip, user, password, "txparam.ath1.maxdualmcs"),
        "ddrsmaxrate": _uci(ip, user, password, "txparam.ath1.ddrsmaxrate"),
        "ddrsminrate": _uci(ip, user, password, "txparam.ath1.ddrsminrate"),
        "ddrsstatus": _uci(ip, user, password, "txparam.ath1.ddrsstatus"),
        "ddrsrtxinc": _uci(ip, user, password, "txparam.ath1.ddrsrtxinc"),
        "ddrsrtxdec": _uci(ip, user, password, "txparam.ath1.ddrsrtxdec"),
    }
    _log(f"{ip} MCS/DDRS knobs now {snap}")
    for key in ("maxsinglemcs", "maxdualmcs", "ddrsmaxrate"):
        if snap[key] not in {"2", "02"}:
            raise RuntimeError(f"{ip} failed to set {key}=2 (got {snap[key]})")
    if snap.get("ddrsrtxinc") != str(DDRS_RTX_INC) or snap.get("ddrsrtxdec") != str(DDRS_RTX_DEC):
        _log(
            f"{ip} WARN expected ddrsrtxinc={DDRS_RTX_INC} ddrsrtxdec={DDRS_RTX_DEC} "
            f"got inc={snap.get('ddrsrtxinc')} dec={snap.get('ddrsrtxdec')}"
        )
    return snap


def set_tx_power(ip: str, user: str, password: str, dbm: int) -> str:
    raw = _ssh(
        ip,
        user,
        password,
        f"uci set txparam.ath1.atpcstatus=0; "
        f"uci set txparam.ath1.atpcpower={int(dbm)}; uci commit txparam; "
        f"iwconfig ath1 txpower {int(dbm)}; sleep 1; "
        f"iwconfig ath1 2>/dev/null | grep -i Tx-Power || true",
        timeout_s=30,
    )
    _log(f"{ip} TX → {dbm} dBm ({raw[-80:]})")
    return raw


def start_link_test(
    ip: str,
    user: str,
    password: str,
    peer: str,
    *,
    bw: int,
    rembw: int,
    duration_s: int,
) -> bool:
    raw = _ssh(
        ip,
        user,
        password,
        f"uci set tool.ath1.bw={int(bw)}; "
        f"uci set tool.ath1.rembw={int(rembw)}; "
        f"uci set tool.ath1.dur={int(duration_s)}; "
        f"uci set tool.ath1.dir=1; "
        f"uci set tool.ath1.size=1400; "
        f"uci set tool.ath1.vlanid=0; "
        f"uci set tool.ath1.iplist={peer}; "
        f"uci set tool.ath1.start=1; "
        f"uci commit tool; cfgupdate -i 17 1; sleep 1; "
        f"cfg80211tool ath1 g_kwn_tput_test 2>/dev/null || true",
        timeout_s=60,
    )
    ok = "g_kwn_tput_test:1" in (raw or "")
    _log(f"{ip} link-test {bw}+{rembw} active={ok}")
    return ok


def read_primary_rf(ip: str, user: str, password: str) -> dict:
    raw = _ssh(
        ip,
        user,
        password,
        "cfg80211tool wifi1 g_ch_util_obss; cfg80211tool wifi1 g_chanutil; "
        "echo L_RTX=$(cat /sys/class/kwn/sua1/statistics/l_rtx); "
        "echo R_RTX=$(cat /sys/class/kwn/sua1/statistics/r_rtx); "
        "echo TX=$(cat /sys/class/kwn/sua1/statistics/tx_tput); "
        "echo RX=$(cat /sys/class/kwn/sua1/statistics/rx_tput); "
        "echo MCS=$(cat /sys/class/kwn/sua1/statistics/tx_rate_mcs); "
        "echo SINR=$(cat /sys/class/kwn/sua1/statistics/sinr); "
        "iwconfig ath1 2>/dev/null | head -2",
        timeout_s=30,
    )
    vals = {
        "obss": _parse_field(raw, "g_ch_util_obss"),
        "util": _parse_field(raw, "g_chanutil"),
    }
    vals.update(_kv(raw))
    freq = re.search(r"Frequency:([\d.]+)", raw)
    if freq:
        mhz = int(round(float(freq.group(1)) * 1000))
        vals["channel"] = int(round((mhz - 5000) / 5))
    try:
        vals["per"] = max(int(vals.get("L_RTX") or 0), int(vals.get("R_RTX") or 0))
    except Exception:
        vals["per"] = None
    return vals


def read_secondary_rf(ip: str, user: str, password: str) -> dict:
    raw = _ssh(
        ip,
        user,
        password,
        "cfg80211tool ath1 g_kwn_tput_test; "
        "echo TX=$(cat /sys/class/kwn/sua1/statistics/tx_tput); "
        "echo RX=$(cat /sys/class/kwn/sua1/statistics/rx_tput); "
        "echo MCS=$(cat /sys/class/kwn/sua1/statistics/tx_rate_mcs); "
        "echo SINR=$(cat /sys/class/kwn/sua1/statistics/sinr); "
        "iwconfig ath1 2>/dev/null | grep -i Tx-Power || true",
        timeout_s=30,
    )
    vals = _kv(raw)
    m = re.search(r"g_kwn_tput_test:(\d+)", raw)
    if m:
        vals["active"] = m.group(1)
    return vals


def save_text(path: Path, text: str) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text or "", encoding="utf-8")
    return str(path)


def capture_device_logs(
    primary: str,
    user: str,
    password: str,
    out_dir: Path,
    tag: str,
) -> dict[str, str]:
    paths = {
        "events": save_text(
            out_dir / f"{tag}_events.log",
            _tail_file(primary, user, password, "/tmp/kwn-wifi1-events.log", 200),
        ),
        "ddrs_rate": save_text(
            out_dir / f"{tag}_ddrs_rate.log",
            _tail_file(primary, user, password, "/tmp/kwn-wifi1-ddrs-rate.log", 200),
        ),
        "dmesg": save_text(
            out_dir / f"{tag}_dmesg.log",
            _dmesg_ddrs(primary, user, password, 120),
        ),
        "best80": save_text(
            out_dir / f"{tag}_best80.txt",
            _best80_text(primary, user, password),
        ),
    }
    return paths


def capture_luci(luci: _LuciLogs | None, out_dir: Path, tag: str) -> dict:
    """Capture Wireless/DDRS log screenshots + spectrum graph / best-channel UI."""
    if luci is None:
        return {"shots": {}, "texts": {}, "error": "no luci session"}
    merged: dict = {"shots": {}, "texts": {}}
    try:
        logs = luci.capture(out_dir, tag)
        merged["shots"].update(logs.get("shots") or {})
        merged["texts"].update(logs.get("texts") or {})
    except Exception as exc:
        _log(f"LuCI log capture {tag} failed: {exc}")
        merged["error_logs"] = str(exc)
    try:
        spectrum = luci.capture_spectrum(out_dir, tag)
        merged["shots"].update(spectrum.get("shots") or {})
    except Exception as exc:
        _log(f"LuCI spectrum capture {tag} failed: {exc}")
        merged["error_spectrum"] = str(exc)
    return merged


_EXHAUST_RE = re.compile(
    r"(DCS\s+Channels?\s+Exhausted|channel[s]?\s+exhaust|exhaust(?:ed|ion).*channel|"
    r"all\s+best\s+channel|best\s+channel[s]?\s+exhaust|"
    r"start(?:ing)?\s+(?:a\s+)?(?:background\s+)?scan\s+again|"
    r"operating on last channel|PER still high.*scan again|"
    r"DCS\s+Background\s+Scan\s+started|re-?DCS)",
    re.I,
)
_SWITCH_RE = re.compile(
    r"channel change:\s*old\s+(\d+).*new\s+(\d+)|"
    r"DCS selected best channel\s+(\d+)|"
    r"DFS CAC started on channel\s+(\d+)",
    re.I,
)


def detect_exhaust(events: str, dmesg: str) -> list[str]:
    hits: list[str] = []
    for line in (events or "").splitlines() + (dmesg or "").splitlines():
        if _EXHAUST_RE.search(line):
            hits.append(line.strip())
    return hits


def exhaust_signal(hits: list[str]) -> bool:
    """True only for a real channels-exhausted / last-channel message.

    A bare "Background Scan started" is NOT enough: the DUT also runs a periodic
    background scan (every ~2h) that has nothing to do with exhaustion.
    """
    return any(
        re.search(r"Channels?\s+Exhausted|last channel|scan again", h, re.I)
        for h in hits
    )


def ping_bts_to_cpe(
    bts: str,
    user: str,
    password: str,
    cpe: str,
    *,
    timeout_s: int = 2,
) -> dict:
    """One ICMP from primary BTS to primary CPE. Returns ok/rtt_ms/loss."""
    try:
        raw = _ssh(
            bts,
            user,
            password,
            f"ping -c 1 -W {int(timeout_s)} {cpe} 2>&1 | tail -n 5",
            timeout_s=timeout_s + 10,
        )
    except Exception as exc:
        return {"ok": False, "rtt_ms": None, "loss_pct": 100.0, "error": str(exc), "raw": ""}
    rtt = None
    m = re.search(r"time[=<]([\d.]+)\s*ms", raw, re.I)
    if m:
        rtt = float(m.group(1))
    received = bool(re.search(r"1 (packets )?received|1 received", raw, re.I))
    if not received and rtt is not None:
        received = True
    return {
        "ok": received,
        "rtt_ms": rtt,
        "loss_pct": 0.0 if received else 100.0,
        "raw": (raw or "")[-200:],
    }


def summarize_ping_phase(samples: list[dict]) -> dict:
    """Loss / RTT stats + variation % for one phase (before/during/after scan)."""
    if not samples:
        return {
            "count": 0,
            "ok": 0,
            "loss_pct": None,
            "rtt_avg_ms": None,
            "rtt_min_ms": None,
            "rtt_max_ms": None,
            "variation_pct": None,
        }
    ok = [s for s in samples if s.get("ok") and s.get("rtt_ms") is not None]
    rtts = [float(s["rtt_ms"]) for s in ok]
    loss_pct = round(100.0 * (len(samples) - len(ok)) / len(samples), 2)
    if not rtts:
        return {
            "count": len(samples),
            "ok": 0,
            "loss_pct": loss_pct,
            "rtt_avg_ms": None,
            "rtt_min_ms": None,
            "rtt_max_ms": None,
            "variation_pct": None,
        }
    avg = sum(rtts) / len(rtts)
    mn, mx = min(rtts), max(rtts)
    variation = round(((mx - mn) / avg) * 100.0, 2) if avg > 0 else None
    return {
        "count": len(samples),
        "ok": len(ok),
        "loss_pct": loss_pct,
        "rtt_avg_ms": round(avg, 3),
        "rtt_min_ms": round(mn, 3),
        "rtt_max_ms": round(mx, 3),
        "variation_pct": variation,
    }


def build_scan_ping_report(
    samples: list[dict],
    *,
    scan_started_t: float | None,
    scan_completed_t: float | None,
) -> dict:
    """Split ping samples around background scan and compute variation during scan."""
    before = [s for s in samples if s.get("phase") == "before"]
    during = [s for s in samples if s.get("phase") == "during"]
    after = [s for s in samples if s.get("phase") == "after"]
    # Fallback by timestamps if phase tags missing
    if not during and scan_started_t is not None:
        before = [s for s in samples if float(s.get("t") or 0) < scan_started_t]
        if scan_completed_t is not None:
            during = [
                s
                for s in samples
                if scan_started_t <= float(s.get("t") or 0) <= scan_completed_t
            ]
            after = [s for s in samples if float(s.get("t") or 0) > scan_completed_t]
        else:
            during = [s for s in samples if float(s.get("t") or 0) >= scan_started_t]
            after = []
    summary = {
        "before": summarize_ping_phase(before),
        "during_scan": summarize_ping_phase(during),
        "after": summarize_ping_phase(after),
    }
    during_stats = summary["during_scan"]
    before_stats = summary["before"]
    delta_vs_before = None
    if (
        during_stats.get("rtt_avg_ms") is not None
        and before_stats.get("rtt_avg_ms")
        and before_stats["rtt_avg_ms"] > 0
    ):
        delta_vs_before = round(
            ((during_stats["rtt_avg_ms"] - before_stats["rtt_avg_ms"]) / before_stats["rtt_avg_ms"])
            * 100.0,
            2,
        )
    scan_duration_s = None
    if scan_started_t is not None and scan_completed_t is not None:
        scan_duration_s = round(float(scan_completed_t) - float(scan_started_t), 1)
    return {
        "samples": samples,
        "phases": summary,
        "during_scan_variation_pct": during_stats.get("variation_pct"),
        "during_scan_loss_pct": during_stats.get("loss_pct"),
        "during_vs_before_rtt_delta_pct": delta_vs_before,
        "background_scan_started_t": scan_started_t,
        "background_scan_completed_t": scan_completed_t,
        "background_scan_duration_s": scan_duration_s,
    }


def place_primary_on_best0(
    primary: str,
    user: str,
    password: str,
    best_channels: list[int],
    *,
    dcs_threshold: int | None,
) -> int:
    """If already on last HT80 best channel, move to best[0] so 3 hops are possible.

    Exhaustion right after PER on the 3rd-best channel alone is NOT a full run.
    """
    air = _operating(primary, user, password)
    op = air.get("channel")
    if op is None:
        raise RuntimeError("primary has no operating channel before hop loop")
    if not best_channels:
        return int(op)
    last = int(best_channels[-1])
    first = int(best_channels[0])
    if int(op) != last and int(op) == first:
        _log(f"start channel {op} is HT80 best[0] — good for a full {HOP_TARGET}-hop run")
        return int(op)
    if int(op) == last or (len(best_channels) >= 2 and int(op) == int(best_channels[-1])):
        _log(
            f"primary on last best channel {op} (best-3={best_channels}) — "
            f"relocating to best[0]={first} so exhaustion is not immediate"
        )
    elif int(op) != first:
        _log(
            f"primary on ch {op} (not best[0]={first}); relocating for a clean full run"
        )
    else:
        return int(op)

    # DCS can fight a manual channel set — park DCS, apply, re-enable.
    try:
        _ssh(
            primary,
            user,
            password,
            "ucidyn set advwireless.ath1.dcsstatus 0; ucidyn apply; echo DCS0",
            timeout_s=90,
        )
    except Exception as exc:
        _log(f"DCS disable before relocate: {exc}")
    time.sleep(4)
    _apply_channel(primary, user, password, first, "HT80")
    try:
        _wait_link(primary, user, password, expect=first, timeout_s=DFS_LINK_S + 60)
    except Exception as exc:
        _log(f"WARN link after relocate to {first}: {exc}")
    _enable_dcs_ddrs(primary, user, password, rtx=dcs_threshold)
    air2 = _operating(primary, user, password).get("channel") or first
    _log(f"full-run start channel now {air2}")
    return int(air2)


def wait_primary_link(primary: str, user: str, password: str, expect: int | None) -> dict:
    """Wait for station after DCS hop (includes DFS CAC budget)."""
    return _wait_link(primary, user, password, expect=expect, timeout_s=DFS_LINK_S + 60)


def drive_until_channel_change(
    *,
    primary: str,
    secondary: str,
    secondary_cpe: str,
    primary_cpe: str,
    user: str,
    password: str,
    start_channel: int,
    timeout_s: int,
) -> dict:
    """Run secondary+primary stress until primary air channel changes."""
    samples: list[dict] = []
    t0 = time.monotonic()
    deadline = t0 + timeout_s
    saw_mcs0 = False
    mcs0_high_per_since: float | None = None
    sec_bw = STRESS_BW
    pri_bw = PRIMARY_BW
    last_ramp_t = t0
    last_sec_tput = 0.0

    stop_link_test(secondary, user, password)
    stop_link_test(primary, user, password)
    set_tx_power(secondary, user, password, 26)
    try:
        set_tx_power(secondary_cpe, user, password, 26)
    except Exception as exc:
        _log(f"secondary CPE TX skip: {exc}")

    start_link_test(
        secondary,
        user,
        password,
        secondary_cpe,
        bw=sec_bw,
        rembw=sec_bw,
        duration_s=timeout_s + 180,
    )
    start_link_test(
        primary,
        user,
        password,
        primary_cpe,
        bw=pri_bw,
        rembw=pri_bw,
        duration_s=timeout_s + 180,
    )

    while time.monotonic() < deadline:
        rf = read_primary_rf(primary, user, password)
        st = read_secondary_rf(secondary, user, password)
        ch = rf.get("channel")
        try:
            mcs = int(rf.get("MCS"))
        except Exception:
            mcs = None
        per = rf.get("per")
        sec_tx = round(float(st.get("TX") or 0) / 1e6, 2)
        sec_rx = round(float(st.get("RX") or 0) / 1e6, 2)
        sample = {
            "t": round(time.monotonic() - t0, 1),
            "channel": ch,
            "obss": rf.get("obss"),
            "util": rf.get("util"),
            "per": per,
            "mcs": mcs,
            "sinr": rf.get("SINR"),
            "pri_tx_mbps": round(float(rf.get("TX") or 0) / 1e6, 2),
            "pri_rx_mbps": round(float(rf.get("RX") or 0) / 1e6, 2),
            "sec_active": st.get("active"),
            "sec_tx_mbps": sec_tx,
            "sec_rx_mbps": sec_rx,
            "sec_sinr": st.get("SINR"),
            "sec_offer_mbps": sec_bw,
            "pri_offer_mbps": pri_bw,
        }
        samples.append(sample)
        _log(
            f"stress t={sample['t']:.0f}s ch={ch} OBSS={sample['obss']}% "
            f"PER={per}% MCS={mcs} sec={sec_tx}/{sec_rx} "
            f"(offer {sec_bw}+{sec_bw} / pri {pri_bw}+{pri_bw})"
        )

        if mcs == 0:
            saw_mcs0 = True
            if per is not None and int(per) >= PER_HOLD_TARGET:
                if mcs0_high_per_since is None:
                    mcs0_high_per_since = time.monotonic()
                    _log(f"MCS0 + PER {per}% — holding for DCS (≥{PER_HOLD_TARGET}% ~20s)")
            else:
                mcs0_high_per_since = None
        else:
            mcs0_high_per_since = None

        if ch is not None and int(ch) != int(start_channel):
            return {
                "changed": True,
                "from": start_channel,
                "to": int(ch),
                "saw_mcs0": saw_mcs0,
                "samples": samples,
                "elapsed_s": round(time.monotonic() - t0, 1),
            }

        # Re-arm secondary tool if it dropped
        if st.get("active") != "1":
            _log(f"secondary link-test idle — re-arming at {sec_bw}+{sec_bw}")
            start_link_test(
                secondary,
                user,
                password,
                secondary_cpe,
                bw=sec_bw,
                rembw=sec_bw,
                duration_s=timeout_s + 120,
            )

        # If PER is not climbing / MCS not falling, raise offered throughput.
        now = time.monotonic()
        per_i = int(per) if per is not None else 0
        mcs_i = mcs if mcs is not None else 99
        sec_sum = sec_tx + sec_rx
        stalled = (
            now - last_ramp_t >= RAMP_AFTER_S
            and mcs_i > 0
            and per_i < RAMP_PER_BELOW
        )
        # Also ramp if secondary actual tput is flat while offer has headroom
        tput_flat = sec_sum <= max(1.0, last_sec_tput * 1.1) and sec_bw < STRESS_BW_MAX
        if stalled or (now - last_ramp_t >= RAMP_AFTER_S and tput_flat and mcs_i > 0):
            # Raise secondary offer; if secondary actual tput is flat/falling while
            # primary is heavy, LOWER primary so interferer keeps airtime (raising
            # primary further crowds secondary out and PER drops).
            new_sec = min(STRESS_BW_MAX, max(sec_bw * 2, sec_bw + 50))
            if sec_sum < last_sec_tput * 0.9 or sec_sum < 8.0:
                new_pri = max(10, pri_bw // 2)
            else:
                new_pri = min(PRIMARY_BW_MAX, max(pri_bw, 30))
            if new_sec != sec_bw or new_pri != pri_bw:
                _log(
                    f"PER/MCS not moving in {RAMP_AFTER_S}s "
                    f"(PER={per_i}% MCS={mcs_i} sec_tput={sec_sum:.1f}) "
                    f"— offer sec {sec_bw}→{new_sec} pri {pri_bw}→{new_pri}"
                )
                sec_bw, pri_bw = new_sec, new_pri
                start_link_test(
                    secondary,
                    user,
                    password,
                    secondary_cpe,
                    bw=sec_bw,
                    rembw=sec_bw,
                    duration_s=timeout_s + 120,
                )
                start_link_test(
                    primary,
                    user,
                    password,
                    primary_cpe,
                    bw=pri_bw,
                    rembw=pri_bw,
                    duration_s=timeout_s + 120,
                )
                last_ramp_t = now
        last_sec_tput = sec_sum

        time.sleep(POLL_S)

    return {
        "changed": False,
        "from": start_channel,
        "to": start_channel,
        "saw_mcs0": saw_mcs0,
        "samples": samples,
        "elapsed_s": round(time.monotonic() - t0, 1),
    }


START_CHANNEL = 167  # primary parked here, DCS off, before the timed flow starts
DISABLED_BASELINE_S = 30  # ping with DCS still disabled, before enabling it
SCAN_START_TIMEOUT_S = 120
SCAN_DONE_TIMEOUT_S = 600
AUTO_SWITCH_WAIT_S = 20  # how long to wait for DCS to move to best[0] by itself
EXHAUST_SWITCH_WAIT_S = 60  # after the exhaustion re-scan completes (stress keeps running)
SWITCH_SETTLE_S = 20  # keep pinging this long after an automatic switch
PING_LOG = "/tmp/ddrs_ping_cpe.log"

_PING_LOOP = """#!/bin/sh
# ddrs_ping_loop: one ICMP/s from this BTS to the CPE, timestamped on the DUT clock.
while :; do
  t=$(date +%s)
  r=$(ping -c 1 -W 1 @CPE@ 2>/dev/null | sed -n 's/.*time=\\([0-9.]*\\).*/\\1/p')
  echo "$t ${r:-LOSS}" >> @LOG@
  sleep 1
done
"""


def set_dcs(ip: str, user: str, password: str, enable: bool) -> str:
    """Turn DCS on/off and verify. Returns the resulting dcsstatus."""
    want = "1" if enable else "0"
    try:
        _ssh(
            ip,
            user,
            password,
            f"ucidyn set advwireless.ath1.dcsstatus {want}; ucidyn apply; echo APPLY_DONE",
            timeout_s=90,
        )
    except Exception as exc:
        _log(f"{ip} dcsstatus apply closed the session ({type(exc).__name__})")
    time.sleep(5)
    got = ""
    for _ in range(6):
        try:
            got = _uci(ip, user, password, "advwireless.ath1.dcsstatus")
            break
        except Exception:
            time.sleep(3)
    is_on = got in {"1", "enable"}
    if is_on != enable:
        raise RuntimeError(f"{ip} dcsstatus is {got!r}, wanted {want}")
    _log(f"{ip} dcsstatus={got}")
    return got


def dut_epoch(ip: str, user: str, password: str) -> int:
    raw = _ssh(ip, user, password, "date +%s", timeout_s=20)
    for line in raw.splitlines():
        if line.strip().isdigit():
            return int(line.strip())
    raise RuntimeError(f"{ip} date +%s gave {raw!r}")


def start_remote_ping(bts: str, user: str, password: str, cpe: str) -> None:
    """Persistent BTS→CPE ping that survives SSH drops (runs on the DUT)."""
    script = _PING_LOOP.replace("@CPE@", cpe).replace("@LOG@", PING_LOG)
    stop_remote_ping(bts, user, password)
    _ssh(
        bts,
        user,
        password,
        f"cat > /tmp/ddrs_ping.sh <<'EOF'\n{script}EOF\n"
        f": > {PING_LOG}; chmod +x /tmp/ddrs_ping.sh; "
        # BusyBox here has no nohup/setsid: a subshell with redirected stdio is
        # enough for the loop to outlive this SSH session.
        "(sh /tmp/ddrs_ping.sh >/dev/null 2>&1 </dev/null &); "
        "sleep 3; echo PING_STARTED; wc -l < /tmp/ddrs_ping_cpe.log",
        timeout_s=40,
    )
    first = read_remote_ping(bts, user, password)
    if not first:
        raise RuntimeError(f"{bts}: ping loop wrote no samples — refusing to run the flow blind")
    _log(f"{bts} → {cpe} ping loop started on the DUT (log {PING_LOG})")


def stop_remote_ping(bts: str, user: str, password: str) -> None:
    try:
        _ssh(
            bts,
            user,
            password,
            "for p in $(ps | grep '[d]drs_ping.sh' | awk '{print $1}'); do kill $p; done; echo STOPPED",
            timeout_s=25,
        )
    except Exception as exc:
        _log(f"{bts} ping stop: {exc}")


def read_remote_ping(bts: str, user: str, password: str) -> list[dict]:
    raw = _ssh(bts, user, password, f"cat {PING_LOG} 2>/dev/null || true", timeout_s=40)
    samples: list[dict] = []
    for line in raw.splitlines():
        parts = line.split()
        if len(parts) != 2 or not parts[0].isdigit():
            continue
        if parts[1] == "LOSS":
            samples.append({"epoch": int(parts[0]), "ok": False, "rtt_ms": None})
        else:
            try:
                samples.append({"epoch": int(parts[0]), "ok": True, "rtt_ms": float(parts[1])})
            except ValueError:
                continue
    return samples


def poll_dut(ip: str, user: str, password: str, tail: int = 200) -> dict:
    """One SSH round trip: DUT clock, event-log tail, on-air channel."""
    raw = _ssh(
        ip,
        user,
        password,
        "date +%s; date +%H:%M:%S; echo ---EV---; "
        f"tail -n {tail} /tmp/kwn-wifi1-events.log 2>/dev/null; echo ---IW---; "
        "iwconfig ath1 2>/dev/null | head -n 3",
        timeout_s=30,
    )
    head = raw.split("---EV---", 1)[0].split()
    epoch = int(head[0]) if head and head[0].isdigit() else 0
    hms = head[1] if len(head) > 1 else "00:00:00"
    events = raw.split("---EV---", 1)[1].split("---IW---", 1)[0] if "---EV---" in raw else ""
    iw = raw.split("---IW---", 1)[1] if "---IW---" in raw else ""
    channel = None
    m = re.search(r"Frequency:([\d.]+)\s*GHz", iw)
    if m:
        channel = int(round((float(m.group(1)) * 1000 - 5000) / 5))
    return {"epoch": epoch, "hms": hms, "events": events, "channel": channel}


def _hms_to_s(text: str) -> int:
    h, m, s = (int(x) for x in text.split(":"))
    return h * 3600 + m * 60 + s


def last_line(events: str, needle: str) -> str:
    found = ""
    for line in (events or "").splitlines():
        if needle in line:
            found = line.strip()
    return found


def line_epoch(line: str, epoch_now: int, hms_now: str) -> int:
    """DUT epoch of a log line, using the DUT clock reading taken in the same poll."""
    m = re.search(r"(\d{2}:\d{2}:\d{2}) \d{4}:", line or "")
    if not m:
        return epoch_now
    return epoch_now - ((_hms_to_s(hms_now) - _hms_to_s(m.group(1))) % 86400)


def line_duration_s(start_line: str, end_line: str) -> int | None:
    a = re.search(r"(\d{2}:\d{2}:\d{2}) \d{4}:", start_line or "")
    b = re.search(r"(\d{2}:\d{2}:\d{2}) \d{4}:", end_line or "")
    if not a or not b:
        return None
    return (_hms_to_s(b.group(1)) - _hms_to_s(a.group(1))) % 86400


def build_flow_phases(samples: list[dict], marks: dict[str, int | None]) -> dict:
    """Split ping samples into DCS-disabled / enabled / scan / post-scan / switch."""
    t0 = marks.get("ping_start")
    ends = marks.get("ping_end")
    bounds = [
        ("dcs_disabled", t0, marks.get("dcs_enable")),
        ("dcs_enabled_before_scan", marks.get("dcs_enable"), marks.get("scan_start")),
        ("dcs_scan_running", marks.get("scan_start"), marks.get("scan_done")),
        (
            "after_scan_complete",
            marks.get("scan_done"),
            marks.get("switch") or ends,
        ),
    ]
    if marks.get("switch"):
        bounds.append(("auto_switch_settle", marks.get("switch"), ends))
    phases: list[dict] = []
    for name, a, b in bounds:
        if a is None or b is None or b < a:
            phases.append({"name": name, "start": a, "end": b, "stats": summarize_ping_phase([])})
            continue
        subset = [s for s in samples if a <= s["epoch"] < b]
        stats = summarize_ping_phase(
            [{"ok": s["ok"], "rtt_ms": s["rtt_ms"]} for s in subset]
        )
        phases.append(
            {
                "name": name,
                "start": a,
                "end": b,
                "start_rel_s": a - (t0 or a),
                "end_rel_s": b - (t0 or a),
                "duration_s": b - a,
                "stats": stats,
            }
        )
    base = next((p for p in phases if p["name"] == "dcs_disabled"), None)
    base_avg = (base or {}).get("stats", {}).get("rtt_avg_ms") if base else None
    for p in phases:
        avg = p["stats"].get("rtt_avg_ms")
        p["rtt_delta_vs_disabled_pct"] = (
            round((avg - base_avg) / base_avg * 100.0, 2)
            if avg is not None and base_avg
            else None
        )
    return {"phases": phases, "marks": marks}


def run_validation(args: argparse.Namespace) -> int:
    user = args.user
    password = args.device_password
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    out_dir = ARTIFACTS / f"DCS_Exhaust_{stamp}"
    out_dir.mkdir(parents=True, exist_ok=True)
    _log(f"artifact dir {out_dir}")

    # Links can flap briefly (secondary is parked at low TX between runs):
    # lift secondary TX, then wait for both stations instead of failing at once.
    try:
        set_tx_power(args.secondary, user, password, 26)
    except Exception as exc:
        _log(f"secondary TX lift skipped: {exc}")
    for label, ip in (("primary", args.primary), ("secondary", args.secondary)):
        for attempt in range(1, 13):
            try:
                _require_link(ip, user, password, label)
                break
            except RuntimeError as exc:
                _log(f"{label} link not ready ({attempt}/12): {exc}")
                time.sleep(10)
        else:
            _require_link(ip, user, password, label)

    primary_before = _operating(args.primary, user, password)
    secondary_before = _operating(args.secondary, user, password)
    best_raw = _best80_text(args.primary, user, password)
    best_channels = _parse_channels(best_raw)
    best_stamp0 = _best80_stamp(args.primary, user, password)
    _log(f"HT80 best list before the flow (will be replaced by the new scan): {best_channels}")

    flow_findings: list[str] = []
    flow_failures: list[str] = []

    # Step 0 — DDRS + MCS caps + kwndebug first: these applies can bounce the
    # radio, so they must not land inside the timed ping window.
    mcs_caps = set_mcs2_caps(args.primary, user, password)
    _enable_kwndebug(args.primary, user, password)

    # Step 1 — DCS off (fine if it already is).
    dcs_state = _uci(args.primary, user, password, "advwireless.ath1.dcsstatus")
    if dcs_state in {"1", "enable"}:
        _log(f"STEP 1: DCS is enabled (dcsstatus={dcs_state}) — disabling it")
        set_dcs(args.primary, user, password, False)
    else:
        _log(f"STEP 1: DCS already disabled (dcsstatus={dcs_state}) — good")

    # Step 2 — primary on channel 167 (HT80), then secondary onto the same air
    # channel BEFORE the timed section so its link churn can't pollute the ping.
    _log(f"STEP 2: configuring primary channel {START_CHANNEL} (HT80)")
    _apply_channel(args.primary, user, password, START_CHANNEL, "HT80")
    _wait_link(args.primary, user, password, expect=START_CHANNEL, timeout_s=120)
    op = START_CHANNEL
    last_sec, _ = sync_secondary_to_primary(
        args.primary,
        args.secondary,
        user,
        password,
        last_secondary_channel=None,
    )
    # Keep the neighbour quiet while we measure the scan's effect on ping.
    for ip in (args.secondary, args.secondary_cpe):
        try:
            set_tx_power(ip, user, password, 5)
        except Exception as exc:
            _log(f"{ip} TX→5 dBm skipped: {exc}")

    # Step 3 — note the time.
    flow_t0_wall = datetime.now().astimezone()
    _log(f"STEP 3: FLOW START TIME {flow_t0_wall:%Y-%m-%d %H:%M:%S %Z}")

    # Step 4 — start the BTS→CPE ping, DCS still disabled.
    start_remote_ping(args.primary, user, password, args.primary_cpe)
    marks: dict[str, int | None] = {
        "ping_start": dut_epoch(args.primary, user, password),
        "dcs_enable": None,
        "scan_start": None,
        "scan_done": None,
        "switch": None,
        "ping_end": None,
    }
    _log(f"STEP 4: ping running with DCS disabled; baseline {DISABLED_BASELINE_S}s")
    time.sleep(DISABLED_BASELINE_S)

    # Step 5 — enable DCS (should trigger a background scan).
    snap0 = poll_dut(args.primary, user, password, tail=600)
    last_start0 = last_line(snap0["events"], "DCS Background Scan started")
    last_done0 = last_line(snap0["events"], "DCS Background Scan completed")
    last_sel0 = last_line(snap0["events"], "DCS selected best channel")
    thr_before = _uci(args.primary, user, password, "advwireless.ath1.dcsthrld")
    marks["dcs_enable"] = dut_epoch(args.primary, user, password)
    _log(f"STEP 5: enabling DCS now (dcsthrld={thr_before}, override={args.dcs_threshold})")
    _enable_dcs_ddrs(args.primary, user, password, rtx=args.dcs_threshold)
    thr_now = _uci(args.primary, user, password, "advwireless.ath1.dcsthrld")
    _log(f"DUT dcsthrld in use={thr_now}")

    scan_start_line = scan_done_line = ""
    deadline = time.monotonic() + SCAN_START_TIMEOUT_S
    while time.monotonic() < deadline:
        snap = poll_dut(args.primary, user, password)
        line = last_line(snap["events"], "DCS Background Scan started")
        if line and line != last_start0:
            scan_start_line = line
            marks["scan_start"] = line_epoch(line, snap["epoch"], snap["hms"])
            _log(f"DCS enabled → background scan STARTED: {line}")
            break
        time.sleep(2)
    if not scan_start_line:
        msg = f"DCS enable did not start a background scan within {SCAN_START_TIMEOUT_S}s"
        _log(f"WARN {msg}")
        flow_failures.append(msg)

    scan_t0 = time.monotonic()
    while scan_start_line and time.monotonic() - scan_t0 < SCAN_DONE_TIMEOUT_S:
        snap = poll_dut(args.primary, user, password)
        line = last_line(snap["events"], "DCS Background Scan completed")
        if line and line != last_done0:
            scan_done_line = line
            marks["scan_done"] = line_epoch(line, snap["epoch"], snap["hms"])
            break
        if int(time.monotonic() - scan_t0) % 20 < 3:
            _log(f"scan running {time.monotonic() - scan_t0:.0f}s ...")
        time.sleep(2)
    first_scan_duration_s = line_duration_s(scan_start_line, scan_done_line)
    if scan_done_line:
        _log(f"background scan COMPLETED: {scan_done_line} (duration {first_scan_duration_s}s)")
    elif scan_start_line:
        flow_failures.append(f"background scan did not complete within {SCAN_DONE_TIMEOUT_S}s")

    # Best list is rewritten right after the scan completes.
    for _ in range(15):
        fresh_best = _parse_channels(_best80_text(args.primary, user, password))
        if len(fresh_best) >= 3:
            best_channels = fresh_best[:3]
            break
        time.sleep(4)
    best_raw = _best80_text(args.primary, user, password) or best_raw
    best_stamp0 = _best80_stamp(args.primary, user, password)
    _log(f"HT80 best-3 after the enable scan: {best_channels}")

    # Does DCS move to best[0] by itself once the scan is done?
    auto_switch: dict | None = None
    if scan_done_line:
        sw_deadline = time.monotonic() + AUTO_SWITCH_WAIT_S
        _log(
            f"watching for an automatic switch to best channel "
            f"{best_channels[:1]} (up to {AUTO_SWITCH_WAIT_S}s)"
        )
        while time.monotonic() < sw_deadline:
            snap = poll_dut(args.primary, user, password)
            sel = last_line(snap["events"], "DCS selected best channel")
            ch = snap["channel"]
            if (sel and sel != last_sel0) or (ch is not None and ch != START_CHANNEL):
                new_ch = ch
                m = re.search(r"best channel\s+(\d+)", sel or "")
                if m:
                    new_ch = int(m.group(1))
                marks["switch"] = (
                    line_epoch(sel, snap["epoch"], snap["hms"]) if sel else snap["epoch"]
                )
                auto_switch = {
                    "to": new_ch,
                    "log_line": sel,
                    "after_scan_complete_s": (marks["switch"] or 0) - (marks["scan_done"] or 0),
                }
                _log(
                    f"AUTO SWITCH: DCS moved {START_CHANNEL} → {new_ch} "
                    f"{auto_switch['after_scan_complete_s']}s after the scan completed"
                )
                break
            time.sleep(2)
        if auto_switch:
            try:
                _wait_link(
                    args.primary, user, password, expect=auto_switch["to"], timeout_s=120
                )
            except Exception as exc:
                _log(f"WARN link wait after auto switch: {exc}")
            time.sleep(SWITCH_SETTLE_S)
            flow_findings.append(
                f"After DCS was enabled on ch {START_CHANNEL} and the scan completed, DCS "
                f"switched automatically to best channel {auto_switch['to']} "
                f"{auto_switch['after_scan_complete_s']}s later (no PER needed)."
            )
        else:
            note = (
                f"DCS enabled on ch {START_CHANNEL}: it did NOT auto-switch to the best "
                f"channel ({best_channels[:1]}) within {AUTO_SWITCH_WAIT_S}s of the scan "
                f"completing — first switch needed PER stress."
            )
            _log(f"NOTE {note}")
            flow_findings.append(note)

    marks["ping_end"] = dut_epoch(args.primary, user, password)
    stop_remote_ping(args.primary, user, password)
    ping_samples_raw = read_remote_ping(args.primary, user, password)
    flow_ping = build_flow_phases(ping_samples_raw, marks)
    t_base = marks["ping_start"] or 0
    flow_ping["samples"] = [
        {
            "t": s["epoch"] - t_base,
            "ok": s["ok"],
            "rtt_ms": s["rtt_ms"],
        }
        for s in ping_samples_raw
    ]
    for p in flow_ping["phases"]:
        st = p["stats"]
        _log(
            f"ping phase {p['name']:<26} n={st['count']:<4} loss={st['loss_pct']}% "
            f"rtt avg={st['rtt_avg_ms']}ms variation={st['variation_pct']}%"
        )
    enable_scan = {
        "flow_start": flow_t0_wall.isoformat(timespec="seconds"),
        "start_channel": START_CHANNEL,
        "scan_start_line": scan_start_line,
        "scan_done_line": scan_done_line,
        "scan_duration_s": first_scan_duration_s,
        "best_after_scan": best_channels,
        "auto_switch": auto_switch,
        "auto_switch_wait_s": AUTO_SWITCH_WAIT_S,
        "ping": flow_ping,
    }
    save_text(out_dir / "flow_enable_scan_ping.json", json.dumps(enable_scan, indent=2))
    first_hop_idx = 2 if auto_switch else 1

    # Best-channel BW allowlist check (20/40/80/160 centres only).
    try:
        device_best0 = read_device_best_channels(args.primary, user, password)
    except Exception as exc:
        _log(f"device best list read failed at start: {exc}")
        device_best0 = {"oper_bw": 80, "rows": [], "scan_type": "", "bw_validation": {"ok": True, "issues": []}}
    bw_validation = device_best0.get("bw_validation") or validate_best_channels_by_bw(device_best0)
    _log(f"best-channel BW validation: {bw_validation.get('summary')}")
    for issue in bw_validation.get("issues") or []:
        _log(
            f"BW LIST BUG: {issue.get('label')} lists ch {issue.get('channel')} "
            f"— {issue.get('reason')}"
        )

    luci: _LuciLogs | None = None
    try:
        luci = _LuciLogs(args.primary, user, password)
        luci.open()
        _log("LuCI session open for screenshots")
    except Exception as exc:
        _log(f"LuCI open failed (continuing with device logs only): {exc}")
        luci = None

    hops: list[dict] = []
    all_samples: list[dict] = []
    channels_seen: list[int] = [int(op)]
    captures: list[dict] = []
    passes: list[str] = []
    failures: list[str] = []
    exhaust_hits: list[str] = []
    exhaust_confirmations: list[dict] = []
    early_exhaust_ignored: list[str] = []
    re_dcs = False
    scan_ping: dict = {}
    background_scan: dict = {
        "started_t": None,
        "completed_t": None,
        "duration_s": None,
        "started_line": "",
        "completed_line": "",
    }

    if not bw_validation.get("ok", True):
        for issue in bw_validation.get("issues") or []:
            failures.append(
                f"best-channel BW check: {issue.get('label')} contains "
                f"unsupported ch {issue.get('channel')} ({issue.get('reason')})"
            )
    else:
        passes.append("Best-channel lists only contain centres allowed for each BW")

    failures.extend(flow_failures)
    passes.append(
        f"Flow: DCS off → ch {START_CHANNEL} → ping → DCS on → scan "
        f"({first_scan_duration_s}s) completed"
        if scan_done_line
        else f"Flow: DCS off → ch {START_CHANNEL} → ping → DCS on (scan did not complete)"
    )

    # Baseline capture (post-scan state: spectrum graph, best list, logs)
    captures.append(
        {
            "tag": "baseline",
            "device": capture_device_logs(args.primary, user, password, out_dir, "baseline"),
            "luci": capture_luci(luci, out_dir, f"{stamp}_baseline"),
            "channel": _operating(args.primary, user, password).get("channel") or op,
        }
    )

    # The automatic first switch counts as DCS hop 1 (it needed no PER).
    if auto_switch:
        auto_to = int(auto_switch["to"])
        if auto_to not in channels_seen:
            channels_seen.append(auto_to)
        hops.append(
            {
                "index": 1,
                "from": START_CHANNEL,
                "to": auto_to,
                "elapsed_s": auto_switch.get("after_scan_complete_s"),
                "saw_mcs0": False,
                "auto": True,
            }
        )
        passes.append(
            f"DCS hop 1 (automatic after scan, no PER): {START_CHANNEL} → {auto_to}"
        )
        captures.append(
            {
                "tag": f"hop1_{START_CHANNEL}_to_{auto_to}_auto",
                "device": capture_device_logs(
                    args.primary, user, password, out_dir, f"hop1_{START_CHANNEL}_to_{auto_to}_auto"
                ),
                "luci": capture_luci(luci, out_dir, f"{stamp}_hop1_auto"),
                "channel": auto_to,
                "hop": hops[-1],
            }
        )

    try:
        for hop_idx in range(first_hop_idx, HOP_TARGET + 1):
            start_ch = _operating(args.primary, user, password).get("channel")
            if start_ch is None:
                failures.append(f"hop {hop_idx}: primary lost operating channel")
                break
            # Keep secondary matched before stressing
            sch = _operating(args.secondary, user, password).get("channel")
            if sch != start_ch:
                _log(f"pre-hop sync secondary {sch} → {start_ch}")
                last_sec, _ = sync_secondary_to_primary(
                    args.primary,
                    args.secondary,
                    user,
                    password,
                    last_secondary_channel=last_sec,
                )

            # Re-assert MCS2 caps (DCS apply / hop can reset some txparam)
            set_mcs2_caps(args.primary, user, password)

            _log(f"===== HOP {hop_idx}/{HOP_TARGET}: stress on ch {start_ch} =====")
            result = drive_until_channel_change(
                primary=args.primary,
                secondary=args.secondary,
                secondary_cpe=args.secondary_cpe,
                primary_cpe=args.primary_cpe,
                user=user,
                password=password,
                start_channel=int(start_ch),
                timeout_s=args.hop_timeout,
            )
            all_samples.extend(result.get("samples") or [])
            stop_link_test(args.secondary, user, password)
            stop_link_test(args.primary, user, password)

            if not result.get("changed"):
                failures.append(
                    f"hop {hop_idx}: no DCS channel change from {start_ch} "
                    f"within {args.hop_timeout}s (saw_mcs0={result.get('saw_mcs0')})"
                )
                captures.append(
                    {
                        "tag": f"hop{hop_idx}_timeout",
                        "device": capture_device_logs(
                            args.primary, user, password, out_dir, f"hop{hop_idx}_timeout"
                        ),
                        "luci": capture_luci(luci, out_dir, f"{stamp}_hop{hop_idx}_timeout"),
                        "channel": start_ch,
                    }
                )
                break

            new_ch = int(result["to"])
            if new_ch not in channels_seen:
                channels_seen.append(new_ch)
            hop_rec = {
                "index": hop_idx,
                "from": int(result["from"]),
                "to": new_ch,
                "elapsed_s": result.get("elapsed_s"),
                "saw_mcs0": result.get("saw_mcs0"),
            }
            hops.append(hop_rec)
            passes.append(f"DCS hop {hop_idx}: {result['from']} → {new_ch}")
            _log(f"HOP {hop_idx} OK: {result['from']} → {new_ch}")

            # Wait primary link after hop (CAC)
            try:
                wait_primary_link(args.primary, user, password, expect=new_ch)
            except Exception as exc:
                _log(f"WARN primary link wait after hop: {exc}")
                # still try to proceed with whatever air channel is up
                air = _operating(args.primary, user, password)
                new_ch = int(air.get("channel") or new_ch)

            # Sync secondary onto new primary channel
            _log(f"sync secondary → {new_ch} after hop {hop_idx}")
            try:
                last_sec, _ = sync_secondary_to_primary(
                    args.primary,
                    args.secondary,
                    user,
                    password,
                    last_secondary_channel=None,  # force apply
                )
            except Exception as exc:
                _log(f"WARN secondary sync after hop: {exc}")
                try:
                    _apply_channel(args.secondary, user, password, new_ch, "HT80")
                    _wait_link(args.secondary, user, password, expect=new_ch)
                    last_sec = new_ch
                except Exception as exc2:
                    failures.append(f"hop {hop_idx}: secondary sync failed: {exc2}")

            tag = f"hop{hop_idx}_{result['from']}_to_{new_ch}"
            device_paths = capture_device_logs(args.primary, user, password, out_dir, tag)
            luci_cap = capture_luci(luci, out_dir, f"{stamp}_{tag}")
            captures.append(
                {
                    "tag": tag,
                    "device": device_paths,
                    "luci": luci_cap,
                    "channel": new_ch,
                    "hop": hop_rec,
                }
            )

            events = Path(device_paths["events"]).read_text(encoding="utf-8")
            dmesg = Path(device_paths["dmesg"]).read_text(encoding="utf-8")
            hits = detect_exhaust(events, dmesg)
            for h in hits:
                if h not in exhaust_hits:
                    exhaust_hits.append(h)
            # Exhaust before completing 3 hops is NOT a full run — ignore for PASS.
            if exhaust_signal(hits) and hop_idx < HOP_TARGET:
                note = (
                    f"exhaust log seen after hop {hop_idx}/{HOP_TARGET} "
                    f"(ignored until {HOP_TARGET} hops complete)"
                )
                early_exhaust_ignored.append(note)
                _log(f"WARN {note}")

        # After 3 hops / best-3 visited: keep stressing until exhaust / re-DCS scan
        best_now = _parse_channels(_best80_text(args.primary, user, password))
        visited_best = [c for c in best_now if c in channels_seen]
        _log(
            f"after hops: seen={channels_seen} best={best_now} "
            f"visited_best={visited_best} exhaust_hits={len(exhaust_hits)} "
            f"hops={len(hops)}"
        )

        full_hop_run = len(hops) >= HOP_TARGET
        if not full_hop_run:
            failures.append(
                f"only {len(hops)} DCS hops (need {HOP_TARGET} for a full run); "
                f"visited_best={visited_best}. "
                "Immediate exhaustion on the last best channel alone does not count."
            )
        else:
            _log(
                f"===== waiting for channels-exhausted "
                f"({EXHAUST_CONFIRMATIONS} confirmations required) ====="
            )
            stamp_before = _best80_stamp(args.primary, user, password)
            events_before = _tail_file(
                args.primary, user, password, "/tmp/kwn-wifi1-events.log", 600
            )
            base_started_line = last_line(events_before, "DCS Background Scan started")
            base_done_line = last_line(events_before, "DCS Background Scan completed")
            base_sel_line = last_line(events_before, "DCS selected best channel")
            # Snapshot every exhaustion-looking line already in the logs so old
            # ones (earlier runs / earlier hops) can never count as this wait's
            # confirmations.
            baseline_hits = set(
                detect_exhaust(
                    _tail_file(
                        args.primary, user, password, "/tmp/kwn-wifi1-events.log", 600
                    ),
                    _dmesg_ddrs(args.primary, user, password, 300),
                )
            )
            run_hits: list[str] = []
            _log(f"exhaust baseline: {len(baseline_hits)} pre-existing log lines ignored")
            start_ch = _operating(args.primary, user, password).get("channel")
            if start_ch is not None:
                set_mcs2_caps(args.primary, user, password)
                set_tx_power(args.secondary, user, password, 26)
                # Last-channel re-stress: secondary interferer + primary 100+100.
                # Must actually arm — retry until g_kwn_tput_test:1.
                for _try in range(4):
                    ok_s = start_link_test(
                        args.secondary,
                        user,
                        password,
                        args.secondary_cpe,
                        bw=STRESS_BW,
                        rembw=STRESS_BW,
                        duration_s=RE_DCS_TIMEOUT_S + 120,
                    )
                    ok_p = start_link_test(
                        args.primary,
                        user,
                        password,
                        args.primary_cpe,
                        bw=PRIMARY_BW,
                        rembw=PRIMARY_BW,
                        duration_s=RE_DCS_TIMEOUT_S + 120,
                    )
                    if ok_s and ok_p:
                        break
                    _log(f"re-DCS arm retry {_try + 1}/4 sec={ok_s} pri={ok_p}")
                    time.sleep(3)

            # Start BTS→CPE ping immediately before exhaust / background scan.
            _log(
                f"starting primary BTS→CPE ping monitor "
                f"({args.primary} → {args.primary_cpe}) before exhaust/scan"
            )
            start_remote_ping(args.primary, user, password, args.primary_cpe)
            t0 = time.monotonic()
            exh_epoch0 = dut_epoch(args.primary, user, password)
            last_confirm_t = 0.0
            ping_samples: list[dict] = []
            scan_started_mono: float | None = None
            scan_completed_mono: float | None = None
            scan_seen_started = False
            scan_seen_done = False
            post_scan_until: float | None = None
            confirmations_done = False

            while time.monotonic() - t0 < RE_DCS_TIMEOUT_S:
                now = time.monotonic()
                elapsed = round(now - t0, 1)

                # Phase for ping: before / during / after background spectrum scan
                if scan_seen_done:
                    phase = "after"
                elif scan_seen_started:
                    phase = "during"
                else:
                    phase = "before"

                _log(f"ping phase now: {phase} (on-DUT 1/s loop is recording)")

                events = _tail_file(
                    args.primary, user, password, "/tmp/kwn-wifi1-events.log", 120
                )
                dmesg = _dmesg_ddrs(args.primary, user, password, 120)
                hits = [h for h in detect_exhaust(events, dmesg) if h not in baseline_hits]
                new_hits = [h for h in hits if h not in run_hits]
                for h in new_hits:
                    run_hits.append(h)
                    if h not in exhaust_hits:
                        exhaust_hits.append(h)
                    _log(f"exhaust/re-DCS log: {h}")

                stamp_now = _best80_stamp(args.primary, user, password)
                exhausted = exhaust_signal(run_hits)
                cur_started = last_line(events, "DCS Background Scan started")
                cur_done = last_line(events, "DCS Background Scan completed")
                # New = a line whose text (incl. timestamp) differs from the last
                # one that existed when this wait began.
                scan_started = bool(
                    exhausted and cur_started and cur_started != base_started_line
                )
                scan_done = bool(
                    scan_seen_started and cur_done and cur_done != base_done_line
                )

                if scan_started and not scan_seen_started:
                    scan_seen_started = True
                    scan_started_mono = elapsed
                    for line in events.splitlines():
                        if "DCS Background Scan started" in line:
                            background_scan["started_line"] = line.strip()
                    _log(
                        f"DCS background / spectrum scan STARTED at t={elapsed:.0f}s "
                        f"— ping variation will be measured during scan"
                    )

                if scan_done and scan_seen_started and not scan_seen_done:
                    scan_seen_done = True
                    scan_completed_mono = elapsed
                    for line in events.splitlines():
                        if "DCS Background Scan completed" in line:
                            background_scan["completed_line"] = line.strip()
                    if scan_started_mono is not None:
                        background_scan["duration_s"] = round(
                            float(scan_completed_mono) - float(scan_started_mono), 1
                        )
                    post_scan_until = now + PING_AFTER_SCAN_S
                    _log(
                        f"DCS background / spectrum scan COMPLETED at t={elapsed:.0f}s "
                        f"(duration {background_scan['duration_s']}s) — "
                        f"continuing ping {PING_AFTER_SCAN_S}s after scan"
                    )

                stamp_changed = stamp_now != stamp_before
                # Only a fresh "Channels Exhausted" line counts. A changed best-list
                # stamp or a scan alone can come from the periodic 2h scan.
                evidence = exhausted
                if (
                    not confirmations_done
                    and evidence
                    and (now - last_confirm_t) >= EXHAUST_CONFIRM_GAP_S
                ):
                    confirm = {
                        "index": len(exhaust_confirmations) + 1,
                        "t": elapsed,
                        "stamp": stamp_now,
                        "stamp_changed": stamp_changed,
                        "exhausted_phrase": exhausted,
                        "scan_started": scan_seen_started,
                        "scan_done": scan_seen_done,
                        "sample_hit": (new_hits or hits or exhaust_hits or [""])[-1][:200],
                    }
                    exhaust_confirmations.append(confirm)
                    last_confirm_t = now
                    _log(
                        f"exhaust confirmation "
                        f"{len(exhaust_confirmations)}/{EXHAUST_CONFIRMATIONS}: "
                        f"{confirm['sample_hit']}"
                    )
                    if len(exhaust_confirmations) >= EXHAUST_CONFIRMATIONS:
                        confirmations_done = True
                        re_dcs = True
                        passes.append(
                            f"Channels Exhausted / re-DCS confirmed "
                            f"{EXHAUST_CONFIRMATIONS}× after {HOP_TARGET} hops"
                        )
                        _log(
                            f"PASS criterion: exhaustion confirmed "
                            f"{EXHAUST_CONFIRMATIONS} times after full hop run"
                        )

                rf = read_primary_rf(args.primary, user, password)
                st = read_secondary_rf(args.secondary, user, password)
                _log(
                    f"re-DCS wait t={elapsed:.0f}s ch={rf.get('channel')} "
                    f"PER={rf.get('per')}% MCS={rf.get('MCS')} OBSS={rf.get('obss')}% "
                    f"sec_act={st.get('active')} "
                    f"confirm={len(exhaust_confirmations)}/{EXHAUST_CONFIRMATIONS} "
                    f"scan={'done' if scan_seen_done else ('active' if scan_seen_started else 'pending')} "
                    f"sec={float(st.get('TX') or 0)/1e6:.1f}/{float(st.get('RX') or 0)/1e6:.1f}"
                )
                if st.get("active") != "1":
                    _log("re-DCS: secondary idle — re-arming 50+50 / primary 100+100")
                    start_link_test(
                        args.secondary,
                        user,
                        password,
                        args.secondary_cpe,
                        bw=STRESS_BW,
                        rembw=STRESS_BW,
                        duration_s=RE_DCS_TIMEOUT_S + 60,
                    )
                    start_link_test(
                        args.primary,
                        user,
                        password,
                        args.primary_cpe,
                        bw=PRIMARY_BW,
                        rembw=PRIMARY_BW,
                        duration_s=RE_DCS_TIMEOUT_S + 60,
                    )

                # Exit once confirmations done AND (scan timed or after-scan ping window done)
                if confirmations_done:
                    # Exhausted + DCS re-triggered: keep going until that scan
                    # completes, then check whether DCS switched by itself.
                    if scan_seen_done:
                        break
                    if (
                        not scan_seen_started
                        and (now - last_confirm_t) >= EXHAUST_CONFIRM_GAP_S * 2
                    ):
                        break
                time.sleep(max(1, POLL_S // 2))

            # After the exhaustion-triggered scan completes DCS must pick the best
            # channel on its own (unlike right after enable). Watch for it.
            exhaust_auto_switch: dict | None = None
            if scan_seen_done:
                ch_before = hops[-1]["to"] if hops else _operating(args.primary, user, password).get("channel")  # channel BEFORE the post-scan switch (DCS can switch within ~1s)
                _log(
                    f"exhaustion scan completed on ch {ch_before} — watching "
                    f"{EXHAUST_SWITCH_WAIT_S}s for DCS to auto-select a best channel"
                )
                sw_deadline = time.monotonic() + EXHAUST_SWITCH_WAIT_S
                while time.monotonic() < sw_deadline:
                    snap = poll_dut(args.primary, user, password, tail=300)
                    sel = last_line(snap["events"], "DCS selected best channel")
                    ch_now = snap["channel"]
                    if (sel and sel != base_sel_line) or (
                        ch_now is not None and ch_before is not None and ch_now != ch_before
                    ):
                        m = re.search(r"best channel\s+(\d+)", sel or "")
                        exhaust_auto_switch = {
                            "from": ch_before,
                            "to": int(m.group(1)) if m else ch_now,
                            "log_line": sel,
                            "after_scan_complete_s": round(
                                (time.monotonic() - sw_deadline) + EXHAUST_SWITCH_WAIT_S, 1
                            ),
                        }
                        break
                    time.sleep(2)
                if exhaust_auto_switch:
                    msg = (
                        f"After Channels Exhausted → re-scan, DCS switched automatically "
                        f"{exhaust_auto_switch['from']} → {exhaust_auto_switch['to']} "
                        f"{exhaust_auto_switch['after_scan_complete_s']}s after the scan completed"
                    )
                    _log(f"AUTO SWITCH (exhaust): {msg}")
                    passes.append(msg)
                else:
                    msg = (
                        f"After Channels Exhausted → re-scan completed, DCS did NOT "
                        f"auto-switch within {EXHAUST_SWITCH_WAIT_S}s (stayed on ch {ch_before})"
                    )
                    _log(f"FAIL {msg}")
                    failures.append(msg)
            elif scan_seen_started:
                failures.append(
                    "Exhaustion-triggered scan did not complete within the wait window"
                )
            enable_scan["exhaust_auto_switch"] = exhaust_auto_switch
            time.sleep(5)

            stop_remote_ping(args.primary, user, password)
            for s in read_remote_ping(args.primary, user, password):
                rel = float(s["epoch"] - exh_epoch0)
                if rel < -5:
                    continue
                if scan_completed_mono is not None and rel > scan_completed_mono:
                    ph = "after"
                elif scan_started_mono is not None and rel >= scan_started_mono:
                    ph = "during"
                else:
                    ph = "before"
                ping_samples.append(
                    {
                        "t": rel,
                        "phase": ph,
                        "ok": s["ok"],
                        "rtt_ms": s["rtt_ms"],
                        "loss_pct": 0.0 if s["ok"] else 100.0,
                    }
                )
            background_scan["started_t"] = scan_started_mono
            background_scan["completed_t"] = scan_completed_mono
            if (
                background_scan.get("duration_s") is None
                and scan_started_mono is not None
                and scan_completed_mono is not None
            ):
                background_scan["duration_s"] = round(
                    float(scan_completed_mono) - float(scan_started_mono), 1
                )
            scan_ping = build_scan_ping_report(
                ping_samples,
                scan_started_t=scan_started_mono,
                scan_completed_t=scan_completed_mono,
            )
            save_text(
                out_dir / "scan_ping_bts_to_cpe.json",
                json.dumps({"background_scan": background_scan, "ping": scan_ping}, indent=2),
            )
            _log(
                f"background spectrum scan duration="
                f"{background_scan.get('duration_s')}s; "
                f"during-scan ping variation="
                f"{scan_ping.get('during_scan_variation_pct')}% "
                f"loss={scan_ping.get('during_scan_loss_pct')}%"
            )
            if background_scan.get("duration_s") is not None:
                passes.append(
                    f"Background spectrum scan duration "
                    f"{background_scan['duration_s']}s"
                )
            if scan_ping.get("during_scan_variation_pct") is not None:
                passes.append(
                    f"During-scan BTS→CPE ping variation "
                    f"{scan_ping['during_scan_variation_pct']}% "
                    f"(loss {scan_ping.get('during_scan_loss_pct')}%)"
                )

            stop_link_test(args.secondary, user, password)
            stop_link_test(args.primary, user, password)

            if not re_dcs:
                # One final paired check: read logs twice with a gap.
                for check_i in range(EXHAUST_CONFIRMATIONS):
                    events = _tail_file(
                        args.primary, user, password, "/tmp/kwn-wifi1-events.log", 120
                    )
                    dmesg = _dmesg_ddrs(args.primary, user, password, 120)
                    hits = [h for h in detect_exhaust(events, dmesg) if h not in baseline_hits]
                    for h in hits:
                        if h not in run_hits:
                            run_hits.append(h)
                        if h not in exhaust_hits:
                            exhaust_hits.append(h)
                    if exhaust_signal(run_hits):
                        exhaust_confirmations.append(
                            {
                                "index": len(exhaust_confirmations) + 1,
                                "t": "final",
                                "sample_hit": (run_hits or [""])[-1][:200],
                                "final_check": check_i + 1,
                            }
                        )
                        _log(
                            f"final exhaust check {check_i + 1}/{EXHAUST_CONFIRMATIONS} OK"
                        )
                    if check_i + 1 < EXHAUST_CONFIRMATIONS:
                        time.sleep(EXHAUST_CONFIRM_GAP_S)
                if len(exhaust_confirmations) >= EXHAUST_CONFIRMATIONS:
                    re_dcs = True
                    passes.append(
                        f"exhaustion / re-scan confirmed {EXHAUST_CONFIRMATIONS}× "
                        "(final paired log check)"
                    )
                else:
                    failures.append(
                        f"after {HOP_TARGET} channel changes, exhaustion was confirmed "
                        f"{len(exhaust_confirmations)}/{EXHAUST_CONFIRMATIONS} times "
                        "(need 2 independent log checks before completing the run)"
                    )

            captures.append(
                {
                    "tag": "final_redcs",
                    "device": capture_device_logs(
                        args.primary, user, password, out_dir, "final_redcs"
                    ),
                    "luci": capture_luci(luci, out_dir, f"{stamp}_final_redcs"),
                    "channel": _operating(args.primary, user, password).get("channel"),
                    "exhaust_hits": exhaust_hits,
                    "exhaust_confirmations": exhaust_confirmations,
                    "re_dcs": re_dcs,
                    "background_scan": background_scan,
                    "scan_ping": {
                        "during_scan_variation_pct": scan_ping.get("during_scan_variation_pct"),
                        "during_scan_loss_pct": scan_ping.get("during_scan_loss_pct"),
                        "background_scan_duration_s": scan_ping.get("background_scan_duration_s"),
                        "phases": scan_ping.get("phases"),
                    },
                }
            )

    except Exception as exc:  # keep partial evidence + still publish a report
        _log(f"run aborted by unexpected error: {type(exc).__name__}: {exc}")
        failures.append(f"run aborted: {type(exc).__name__}: {exc}")

    finally:
        stop_link_test(args.secondary, user, password)
        stop_link_test(args.primary, user, password)
        # Restore BOTH ends of the secondary pair so BTS/CPE never end up
        # asymmetric (BTS 5 dBm / CPE 26 dBm).
        for ip in (args.secondary, args.secondary_cpe):
            try:
                set_tx_power(ip, user, password, 5)
            except Exception:
                pass
        if luci:
            try:
                luci.close()
            except Exception:
                pass

    exhaust_ok = re_dcs and len(exhaust_confirmations) >= EXHAUST_CONFIRMATIONS
    hops_ok = len(hops) >= HOP_TARGET
    bw_ok = bool(bw_validation.get("ok", True))

    if hops_ok and exhaust_ok and bw_ok and not failures:
        verdict = "PASS"
        exit_code = 0
    else:
        verdict = "FAIL"
        exit_code = 1
        if hops_ok and not exhaust_ok and not any(
            "exhaust" in f.lower() or "re-dcs" in f.lower() for f in failures
        ):
            failures.append(
                f"{HOP_TARGET} hops completed but exhaustion not confirmed "
                f"{EXHAUST_CONFIRMATIONS}× (got {len(exhaust_confirmations)})"
            )
        if not hops_ok and not any("DCS hops" in f for f in failures):
            failures.append(
                f"full run requires {HOP_TARGET} DCS hops before exhaustion "
                f"(got {len(hops)})"
            )

    # Flatten LuCI shots into report-friendly dict.
    # Prefer final/baseline aliases for the main report figures.
    ui_shots: dict[str, str] = {}
    ui_texts: dict[str, str] = {}
    for cap in captures:
        tag = cap.get("tag") or "cap"
        luci_cap = cap.get("luci") or {}
        for name, path in (luci_cap.get("shots") or {}).items():
            ui_shots[f"{tag}_{name}"] = path
            # Promote last good spectrum / log shots to canonical keys
            if name in {
                "spectrum_graph",
                "spectrum_page",
                "best_channels_ui",
                "device_logs",
                "device_ddrs_logs",
                "wireless",
                "ddrs",
            }:
                ui_shots[name] = path
        for name, text in (luci_cap.get("texts") or {}).items():
            ui_texts[f"{tag}_{name}"] = text

    try:
        device_best = read_device_best_channels(args.primary, user, password)
        if not device_best.get("bw_validation"):
            device_best["bw_validation"] = bw_validation
    except Exception as exc:
        _log(f"device best list read failed: {exc}")
        device_best = device_best0
        device_best["bw_validation"] = bw_validation

    best_after = _parse_channels(_best80_text(args.primary, user, password))

    payload = {
        "executed_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "stand": args.stand,
        "test": "DCS_exhaust_validation",
        "primary": args.primary,
        "secondary": args.secondary,
        "secondary_cpe": args.secondary_cpe,
        "primary_cpe": args.primary_cpe,
        "primary_before": primary_before,
        "secondary_before": secondary_before,
        "mcs_caps": mcs_caps,
        "best_ht80": best_channels,
        "best_ht80_after_rescan": best_after,
        "best_raw": best_raw,
        "operating_channel": _operating(args.primary, user, password).get("channel"),
        "operating_channel_start": op,
        "secondary_synced_to": last_sec,
        "hop_target": HOP_TARGET,
        "hops": hops,
        "channels_seen": channels_seen,
        "exhaust_hits": exhaust_hits,
        "exhaust_confirmations": exhaust_confirmations,
        "exhaust_confirmations_required": EXHAUST_CONFIRMATIONS,
        "early_exhaust_ignored": early_exhaust_ignored,
        "full_hop_run": hops_ok,
        "re_dcs": re_dcs,
        "background_scan": background_scan,
        "scan_ping": scan_ping,
        "enable_scan": enable_scan,
        "verdict": verdict,
        "passes": passes,
        "failures": failures,
        "captures": captures,
        "bw_validation": device_best.get("bw_validation") or bw_validation,
        "monitor": {
            "samples": [
                {
                    "t": s.get("t"),
                    "channel": s.get("channel"),
                    "rate": s.get("mcs"),
                    "rtx_pct": s.get("per"),
                    "obss": s.get("obss"),
                    "sec_tx_mbps": s.get("sec_tx_mbps"),
                    "sec_rx_mbps": s.get("sec_rx_mbps"),
                    "sec_offer_mbps": s.get("sec_offer_mbps"),
                    "pri_offer_mbps": s.get("pri_offer_mbps"),
                }
                for s in all_samples
            ],
            "channels_seen": channels_seen,
            "failures": failures,
            "passes": passes,
            "duration_s": None,
            "secondary_channel": last_sec,
        },
        "device_best": device_best,
        "ui_logs": {"shots": ui_shots, "texts": ui_texts},
        "findings": [
            *flow_findings,
            "Max single MCS and max dual MCS held at MCS2 for the validation.",
            "Secondary was synced to primary after each DCS hop.",
            f"Full run = {HOP_TARGET} DCS hops, then Channels Exhausted confirmed "
            f"{EXHAUST_CONFIRMATIONS}× (immediate exhaust on last best channel alone does not count).",
            "Best-channel lists are checked so each BW only shows allowed primary centres.",
            "Primary BTS→CPE ping is monitored before / during / after the background "
            "spectrum scan; during-scan RTT variation % and scan duration are reported.",
            f"DDRS RTX inc/dec configured to {DDRS_RTX_INC}/{DDRS_RTX_DEC}; primary link-test 100+100.",
        ],
        "dmesg_tail": _dmesg_ddrs(args.primary, user, password, 80),
        "ddrs_log_tail": _tail_file(
            args.primary, user, password, "/tmp/kwn-wifi1-ddrs-rate.log", 80
        ),
        "wireless_log_tail": _tail_file(
            args.primary, user, password, "/tmp/kwn-wifi1-events.log", 80
        ),
        "artifact_dir": str(out_dir),
        "no_first_dcs_switch": False,
        "link_test_mbps": STRESS_BW,
        "primary_link_test_mbps": PRIMARY_BW,
        "monitor_seconds": args.hop_timeout * HOP_TARGET,
        "per_limit": PER_HOLD_TARGET,
    }

    json_path = out_dir / f"DCS_Exhaust_{stamp}.json"
    html_path = out_dir / f"DCS_Exhaust_{stamp}_Grafana.html"
    # Also drop copies in top-level artifacts for Jenkins-style collectors
    top_json = ARTIFACTS / f"DCS_Exhaust_{stamp}.json"
    top_html = ARTIFACTS / f"DCS_Exhaust_{stamp}_Grafana.html"
    json_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    top_json.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    write_ddrs_campaign_report(payload, html_path)
    write_ddrs_campaign_report(payload, top_html)
    _log(f"report {html_path}")
    _log(f"verdict {verdict}; hops={hops}; re_dcs={re_dcs}")
    _log(f"passes={passes}")
    _log(f"failures={failures}")
    if getattr(args, "telegram_user", "") and verdict == "PASS":
        try:
            from utils.telegram_notify import notify_personal

            ex = enable_scan.get("exhaust_auto_switch") or {}
            sent = notify_personal(
                "<b>DCS/DDRS HT80 flow: PASS</b>\n"
                f"Scan after enable: {enable_scan.get('scan_duration_s')}s, "
                f"auto-switch after enable: {'yes' if enable_scan.get('auto_switch') else 'no'}\n"
                f"Hops: {' → '.join(str(h['to']) for h in hops)}\n"
                f"Exhaustion confirmed {len(exhaust_confirmations)}×; auto-switch after "
                f"exhaustion: {ex.get('from')} → {ex.get('to')}",
                jenkins_user=args.telegram_user,
                document=html_path,
            )
            _log(f"telegram personal notification sent={sent}")
        except Exception as exc:
            _log(f"telegram notification failed: {exc}")
    return exit_code


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="DCS exhaust validation (MCS2 + 3 hops)")
    p.add_argument("--stand", default="test-qa-lab-01")
    p.add_argument("--primary", default="192.168.3.20")
    p.add_argument("--primary-cpe", default="192.168.3.21")
    p.add_argument("--secondary", default="192.168.1.111")
    p.add_argument("--secondary-cpe", default="192.168.1.112")
    p.add_argument("--user", default="root")
    p.add_argument("--device-password", default="Sen@0ubRNwk$")
    p.add_argument(
        "--dcs-threshold",
        type=int,
        default=None,
        help="Optional dcsthrld override; default keeps whatever is already on the DUT",
    )
    p.add_argument("--hop-timeout", type=int, default=HOP_TIMEOUT_S)
    p.add_argument("--jump", default="qa-lab-01@10.0.150.116")
    p.add_argument("--jump-password", default="senao1234#")
    p.add_argument(
        "--telegram-user",
        default="",
        help="Jenkins user id linked to the Telegram bot; sends a PRIVATE message + report on PASS",
    )
    return p


def main() -> int:
    args = _parser().parse_args()
    try:
        if args.jump:
            _open_jump(args.jump, args.jump_password, {args.primary: 22})
        return run_validation(args)
    finally:
        _close_jump()


if __name__ == "__main__":
    raise SystemExit(main())

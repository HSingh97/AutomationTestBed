#!/usr/bin/env python3
"""RSSI impact testing.

Put primary and secondary on the same channel, read secondary RSSI from the
primary via ``wlanconfig ath1 list ap``, tune secondary TX power so the heard
RSSI lands near −55 / −65 / −75 dBm, then measure primary max throughput with
TRex while capturing OBSS / channel util / free_chan.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.ddrs_campaign import (  # noqa: E402
    ARTIFACTS,
    _FORWARDS,
    _close_jump,
    _open_jump,
    _operating,
    _require_link,
    _ssh,
    _uci,
    sync_secondary_to_primary,
)
from utils.rssi_impact_report import write_rssi_impact_report  # noqa: E402

RSSI_TARGETS_DBM = (-55, -65, -75)
RSSI_TOLERANCE_DB = 3
TX_MIN_DBM = 1
TX_MAX_DBM = 26
TX_SEED = {-55: 22, -65: 12, -75: 4}
TPSCALE_MIN = 0  # 0 = default / full relative power
TPSCALE_MAX = 4  # higher = more attenuation on secondary
SETTLE_S = 12
TUNE_STEPS = 18
DEFAULT_OFFER_MBPS = 800
RF_SAMPLE_S = 5
RADIO_IDX = 1

RSSI_ROW_RE = re.compile(
    r"(?P<ssid>.{1,36}?)\s+"
    r"(?P<bssid>(?:[0-9a-f]{2}:){5}[0-9a-f]{2})\s+"
    r"(?P<chan>\d+)\s+(?P<freq>\d+)\s+(?P<rssi>-?\d+)"
    r"(?:\s+\d+\s+(?P<bw>\d+))?",
    re.I,
)


def _log(message: str) -> None:
    print(f"[rssi-impact] {message}", flush=True)


def _patch_trex_jump(trex_host: str) -> None:
    """Point TRex SSH/SCP at the local forward opened by ddrs_campaign._open_jump."""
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
        updated[index + 1 : index + 1] = [flag, str(port)]
        for item_index, item in enumerate(updated):
            if item.startswith(f"{user}@{trex_host}"):
                updated[item_index] = item.replace(
                    f"{user}@{trex_host}", f"{user}@127.0.0.1", 1
                )
        return updated

    def ssh_command(host: str, user: str, password: str, remote_script: str) -> list[str]:
        command = original_ssh(host, user, password, remote_script)
        if host == trex_host:
            return _retarget(command, user, "-p")
        return command

    def scp_command(
        host: str, user: str, password: str, local_path: str, remote_path: str
    ) -> list[str]:
        command = original_scp(host, user, password, local_path, remote_path)
        if host == trex_host:
            return _retarget(command, user, "-P")
        return command

    runner._build_ssh_command = ssh_command
    runner._build_scp_command = scp_command


def _parse_pct(raw: str, key: str) -> int | None:
    match = re.search(rf"{re.escape(key)}\s*[:=]\s*(\d+)", raw or "", re.I)
    if not match:
        return None
    try:
        return int(match.group(1))
    except ValueError:
        return None


def _free_pct(util: int | None) -> int | None:
    if util is None:
        return None
    return max(0, min(100, 100 - int(util)))


def _avg(values: list[float | int | None]) -> float | None:
    cleaned = [float(v) for v in values if v is not None]
    if not cleaned:
        return None
    return round(statistics.fmean(cleaned), 1)


def read_identity(ip: str, user: str, password: str) -> dict[str, str]:
    raw = _ssh(
        ip,
        user,
        password,
        "iwconfig ath1 2>/dev/null | head -n 4",
        timeout_s=20,
    )
    essid = re.search(r'ESSID:"([^"]*)"', raw or "")
    bssid = re.search(r"Access Point:\s*([0-9A-Fa-f:]{17})", raw or "")
    return {
        "ssid": (essid.group(1) if essid else "").strip(),
        "bssid": (bssid.group(1) if bssid else "").lower(),
        "raw": raw or "",
    }


def set_tx_power(ip: str, user: str, password: str, dbm: int) -> int:
    dbm = max(TX_MIN_DBM, min(TX_MAX_DBM, int(dbm)))
    raw = _ssh(
        ip,
        user,
        password,
        "uci set txparam.ath1.atpcstatus=0; "
        f"uci set txparam.ath1.atpcpower={dbm}; uci commit txparam; "
        f"iwconfig ath1 txpower {dbm}; sleep 1; "
        "iwconfig ath1 2>/dev/null | grep -i Tx-Power || true",
        timeout_s=30,
    )
    _log(f"{ip} TX → {dbm} dBm ({(raw or '')[-80:]})")
    return dbm


def set_tpscale(ip: str, user: str, password: str, scale: int) -> int:
    """cfg80211tool wifi1 tpscale N — 0 default, 4 max attenuation."""
    scale = max(TPSCALE_MIN, min(TPSCALE_MAX, int(scale)))
    raw = _ssh(
        ip,
        user,
        password,
        f"cfg80211tool wifi1 tpscale {scale}; "
        "cfg80211tool wifi1 get_tpscale 2>/dev/null || "
        "cfg80211tool wifi1 tpscale 2>/dev/null || true",
        timeout_s=25,
    )
    _log(f"{ip} tpscale → {scale} ({(raw or '')[-100:]})")
    return scale


def disable_primary_shaping(ip: str, user: str, password: str, *, radio_idx: int = RADIO_IDX) -> str:
    """Force advwireless.athN.shaping=0 on primary before max-throughput TRex."""
    from traffic.shaping_limits import shaping_disable_shell, uci_is_on

    key = f"advwireless.ath{int(radio_idx)}.shaping"
    try:
        current = _uci(ip, user, password, key)
    except Exception as exc:
        current = ""
        _log(f"primary shaping unread ({exc})")
    if current and not uci_is_on(current):
        _log(f"primary {key} already off ({current or 'unset'})")
        return current or "0"

    shell = shaping_disable_shell(int(radio_idx), detach_apply=False)
    _log(f"primary disable shaping: {shell}")
    try:
        _ssh(ip, user, password, shell, timeout_s=120)
    except Exception as exc:
        _log(f"primary shaping apply SSH ended ({exc}); reading UCI back")

    deadline = time.monotonic() + 45
    last = current or ""
    while time.monotonic() < deadline:
        try:
            last = _uci(ip, user, password, key) or "unset"
        except Exception as exc:
            last = str(exc)
        _log(f"primary {key}={last}")
        if not uci_is_on(last):
            return last
        time.sleep(3)
    raise RuntimeError(f"primary {ip} shaping stayed {last} after disable")


def read_list_ap(ip: str, user: str, password: str) -> str:
    return _ssh(
        ip,
        user,
        password,
        "wlanconfig ath1 list ap 2>/dev/null",
        timeout_s=30,
    )


def match_heard_ap(ap_text: str, *, ssid: str, bssid: str) -> dict[str, Any] | None:
    want_bssid = (bssid or "").lower()
    want_ssid = (ssid or "").strip().lower()
    ssid_hit: dict[str, Any] | None = None
    for line in str(ap_text or "").splitlines():
        match = RSSI_ROW_RE.search(line)
        if not match:
            continue
        row = {
            "ssid": match.group("ssid").strip(),
            "bssid": match.group("bssid").lower(),
            "channel": match.group("chan").strip(),
            "frequency_mhz": match.group("freq").strip(),
            "bandwidth": match.group("bw") or "",
            "rssi_dbm": int(match.group("rssi")),
        }
        if want_bssid and row["bssid"] == want_bssid:
            return row
        if want_ssid and row["ssid"].lower() == want_ssid:
            ssid_hit = row
    return ssid_hit


def read_rf(ip: str, user: str, password: str) -> dict[str, Any]:
    raw = _ssh(
        ip,
        user,
        password,
        "cfg80211tool wifi1 g_ch_util_obss; "
        "cfg80211tool wifi1 g_chanutil; "
        "echo L_RTX=$(cat /sys/class/kwn/sua1/statistics/l_rtx 2>/dev/null); "
        "echo R_RTX=$(cat /sys/class/kwn/sua1/statistics/r_rtx 2>/dev/null); "
        "echo TX=$(cat /sys/class/kwn/sua1/statistics/tx_tput 2>/dev/null); "
        "echo RX=$(cat /sys/class/kwn/sua1/statistics/rx_tput 2>/dev/null); "
        "echo MCS=$(cat /sys/class/kwn/sua1/statistics/tx_rate_mcs 2>/dev/null); "
        "echo SINR=$(cat /sys/class/kwn/sua1/statistics/sinr 2>/dev/null); "
        "iwconfig ath1 2>/dev/null | head -n 3",
        timeout_s=35,
    )
    util = _parse_pct(raw, "g_chanutil")
    return {
        "obss_pct": _parse_pct(raw, "g_ch_util_obss"),
        "util_pct": util,
        "free_pct": _free_pct(util),
        "raw": raw,
    }


def read_heard(
    primary: str,
    user: str,
    password: str,
    *,
    ssid: str,
    bssid: str,
) -> tuple[dict[str, Any] | None, str]:
    ap_raw = read_list_ap(primary, user, password)
    heard = match_heard_ap(ap_raw, ssid=ssid, bssid=bssid)
    return heard, ap_raw


def tune_secondary_rssi(
    *,
    primary: str,
    secondary: str,
    user: str,
    password: str,
    ssid: str,
    bssid: str,
    target_dbm: int,
    tolerance_db: int,
    seed_tx: int,
    settle_s: float,
    max_steps: int,
) -> dict[str, Any]:
    """Tune heard RSSI via TX power, then wifi1 tpscale (0–4) for extra attenuation."""
    scale = set_tpscale(secondary, user, password, TPSCALE_MIN)
    tx = set_tx_power(secondary, user, password, seed_tx)
    time.sleep(settle_s)
    heard, ap_raw = read_heard(primary, user, password, ssid=ssid, bssid=bssid)
    rssi = None if not heard else heard.get("rssi_dbm")
    _log(f"target {target_dbm} dBm: initial heard={rssi} tx={tx} tpscale={scale}")

    for step in range(1, max_steps + 1):
        if rssi is None:
            break
        if abs(int(rssi) - int(target_dbm)) <= int(tolerance_db):
            break

        changed = False
        if int(rssi) < int(target_dbm):
            # Too weak → restore tpscale toward 0, then raise TX.
            if scale > TPSCALE_MIN:
                scale = set_tpscale(secondary, user, password, scale - 1)
                changed = True
            else:
                nxt = min(TX_MAX_DBM, tx + 2)
                if nxt != tx:
                    tx = set_tx_power(secondary, user, password, nxt)
                    changed = True
        else:
            # Too strong → lower TX first; at floor, raise tpscale for more attenuation.
            if tx > TX_MIN_DBM:
                nxt = max(TX_MIN_DBM, tx - 2)
                if nxt != tx:
                    tx = set_tx_power(secondary, user, password, nxt)
                    changed = True
            elif scale < TPSCALE_MAX:
                scale = set_tpscale(secondary, user, password, scale + 1)
                changed = True

        if not changed:
            break
        time.sleep(settle_s)
        heard, ap_raw = read_heard(primary, user, password, ssid=ssid, bssid=bssid)
        rssi = None if not heard else heard.get("rssi_dbm")
        _log(
            f"target {target_dbm} dBm tune step {step}: "
            f"heard={rssi} tx={tx} tpscale={scale}"
        )

    rf = read_rf(primary, user, password)
    ok = rssi is not None and abs(int(rssi) - int(target_dbm)) <= int(tolerance_db)
    return {
        "target_rssi_dbm": int(target_dbm),
        "heard_rssi_dbm": rssi,
        "secondary_tx_dbm": tx,
        "tpscale": scale,
        "tune_ok": ok,
        "ssid": (heard or {}).get("ssid") or ssid,
        "bssid": (heard or {}).get("bssid") or bssid,
        "ap_table": ap_raw,
        "obss_pct": rf.get("obss_pct"),
        "util_pct": rf.get("util_pct"),
        "free_pct": rf.get("free_pct"),
    }


def _trex_endpoint(stand: str, primary_ip: str, cpe_ip: str, trex_server: str) -> dict[str, Any]:
    from config.defaults import TRAFFIC_DEFAULTS
    from utils.bench_config import profile_for_stand
    from utils.profile_manager import load_profile_bundle
    from utils.vlan_uci import qinq_tags_from_profile

    bundle = load_profile_bundle(
        profile_name=profile_for_stand(stand),
        local_ip=primary_ip,
        remote_ip=cpe_ip or None,
    )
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


def _side(payload: dict[str, Any] | None) -> dict[str, Any]:
    payload = dict(payload or {})
    return {
        "tx": payload.get("tx_mbps"),
        "rx": payload.get("rx_mbps"),
        "loss": payload.get("loss_pct"),
    }


def run_primary_max_trex(
    *,
    endpoint: dict[str, Any],
    primary: str,
    user: str,
    password: str,
    duration_s: int,
    offer_mbps: int,
    deploy: bool,
) -> dict[str, Any]:
    from traffic.trex_runner import run_trex_stats_check

    obss_samples: list[int | None] = []
    util_samples: list[int | None] = []
    free_samples: list[int | None] = []
    next_due = 0.0

    def on_progress(elapsed: float, _text: str) -> None:
        nonlocal next_due
        if elapsed + 0.2 < next_due:
            return
        try:
            rf = read_rf(primary, user, password)
        except Exception as exc:
            _log(f"RF sample failed: {exc}")
            next_due = elapsed + RF_SAMPLE_S
            return
        obss_samples.append(rf.get("obss_pct"))
        util_samples.append(rf.get("util_pct"))
        free_samples.append(rf.get("free_pct"))
        next_due = elapsed + RF_SAMPLE_S
        _log(
            f"t={int(elapsed)}s OBSS={rf.get('obss_pct')}% "
            f"util={rf.get('util_pct')}% free={rf.get('free_pct')}%"
        )

    _log(
        f"TRex max throughput offer {offer_mbps}+{offer_mbps} Mbps "
        f"for {duration_s}s on {endpoint['server']}"
    )
    result = run_trex_stats_check(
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
        trex_direction="bidi",
        trex_protocol="udp",
        trex_svlan=endpoint["svlan"],
        trex_cvlan=endpoint["cvlan"],
        trex_qinq_enabled=endpoint["svlan"] is not None and endpoint["cvlan"] is not None,
        profile_tb=endpoint["testbed"],
        deploy_client_script=deploy,
        restart_only_if_down=True,
        expected_min_mbps=0,
        run_mode="max_throughput",
        on_progress=on_progress,
    )
    downlink = _side(dict(result.get("downlink") or {}))
    uplink = _side(dict(result.get("uplink") or {}))
    reason = str((result.get("validation") or {}).get("reason") or "")
    passed = bool((result.get("validation") or {}).get("passed"))
    rx_ok = any(float(v) > 0 for v in (downlink.get("rx"), uplink.get("rx")) if v is not None)
    return {
        "passed": passed and rx_ok,
        "reason": reason,
        "downlink": downlink,
        "uplink": uplink,
        "avg_obss_pct": _avg(obss_samples),
        "avg_util_pct": _avg(util_samples),
        "avg_free_pct": _avg(free_samples),
        "obss_samples": obss_samples,
        "util_samples": util_samples,
        "free_samples": free_samples,
    }


def _release_trex(endpoint: dict[str, Any]) -> None:
    from traffic.trex_runner import release_kept_trex_servers, stop_remote_trex_servers

    release_kept_trex_servers()
    stop_remote_trex_servers(
        [str(endpoint["server"])],
        trex_user=str(endpoint["user"]),
        trex_password=str(endpoint["password"]),
    )


def run_campaign(args: argparse.Namespace) -> int:
    user = args.user
    password = args.device_password
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = ARTIFACTS
    out_dir.mkdir(parents=True, exist_ok=True)

    targets = tuple(int(x) for x in str(args.rssi_targets).split(",") if str(x).strip())
    if not targets:
        targets = RSSI_TARGETS_DBM

    _require_link(args.primary, user, password, "primary")
    _require_link(args.secondary, user, password, "secondary")

    air = _operating(args.primary, user, password)
    channel = air.get("channel")
    if channel is None:
        raise RuntimeError(f"primary {args.primary} has no operating channel")
    htmode = _uci(args.primary, user, password, "advwireless.ath1.htmode") or "—"
    _log(f"primary on channel {channel} htmode {htmode}")

    shaping_state = disable_primary_shaping(args.primary, user, password, radio_idx=RADIO_IDX)
    _log(f"primary traffic shaping disabled ({shaping_state})")

    sync_secondary_to_primary(
        args.primary,
        args.secondary,
        user,
        password,
        last_secondary_channel=None,
    )
    _require_link(args.secondary, user, password, "secondary")

    identity = read_identity(args.secondary, user, password)
    if not identity.get("bssid") and not identity.get("ssid"):
        raise RuntimeError(f"secondary {args.secondary} has no SSID/BSSID from iwconfig")
    _log(
        f"secondary identity ssid={identity.get('ssid')!r} "
        f"bssid={identity.get('bssid') or '—'}"
    )

    endpoint = _trex_endpoint(
        args.stand,
        args.primary,
        args.primary_cpe,
        args.trex_server,
    )
    deploy = True
    rows: list[dict[str, Any]] = []
    exit_code = 0

    try:
        for target in targets:
            label = f"RSSI {target} dBm"
            _log(f"=== {label} ===")
            seed = int(TX_SEED.get(int(target), 12))
            try:
                tuned = tune_secondary_rssi(
                    primary=args.primary,
                    secondary=args.secondary,
                    user=user,
                    password=password,
                    ssid=str(identity.get("ssid") or ""),
                    bssid=str(identity.get("bssid") or ""),
                    target_dbm=int(target),
                    tolerance_db=int(args.rssi_tolerance),
                    seed_tx=seed,
                    settle_s=float(args.settle_s),
                    max_steps=int(args.tune_steps),
                )
            except Exception as exc:
                exit_code = 1
                rows.append(
                    {
                        "label": label,
                        "target_rssi_dbm": int(target),
                        "heard_rssi_dbm": None,
                        "secondary_tx_dbm": None,
                        "tpscale": None,
                        "obss_pct": None,
                        "util_pct": None,
                        "free_pct": None,
                        "dl_rx_mbps": None,
                        "ul_rx_mbps": None,
                        "dl_loss_pct": None,
                        "ul_loss_pct": None,
                        "avg_obss_pct": None,
                        "avg_util_pct": None,
                        "avg_free_pct": None,
                        "verdict": "FAIL",
                        "note": str(exc).splitlines()[0][:240],
                        "ap_table": "",
                    }
                )
                _log(f"{label} tune failed: {exc}")
                continue

            traffic: dict[str, Any] = {}
            traffic_error = ""
            try:
                traffic = run_primary_max_trex(
                    endpoint=endpoint,
                    primary=args.primary,
                    user=user,
                    password=password,
                    duration_s=int(args.duration_s),
                    offer_mbps=int(args.offer_mbps),
                    deploy=deploy,
                )
                deploy = False
            except Exception as exc:
                traffic_error = str(exc).splitlines()[0][:240]
                _log(f"{label} TRex failed: {exc}")

            # Post-traffic RF snapshot (stable numbers if sampling was thin).
            try:
                post = read_rf(args.primary, user, password)
                heard_post, ap_post = read_heard(
                    args.primary,
                    user,
                    password,
                    ssid=str(identity.get("ssid") or ""),
                    bssid=str(identity.get("bssid") or ""),
                )
            except Exception:
                post = {}
                heard_post = None
                ap_post = tuned.get("ap_table") or ""

            if heard_post and heard_post.get("rssi_dbm") is not None:
                tuned["heard_rssi_dbm"] = heard_post.get("rssi_dbm")
                tuned["ap_table"] = ap_post or tuned.get("ap_table")
            if post.get("obss_pct") is not None:
                tuned["obss_pct"] = post.get("obss_pct")
                tuned["util_pct"] = post.get("util_pct")
                tuned["free_pct"] = post.get("free_pct")

            dl = dict(traffic.get("downlink") or {})
            ul = dict(traffic.get("uplink") or {})
            tune_ok = bool(tuned.get("tune_ok"))
            tput_ok = bool(traffic.get("passed"))
            verdict = "PASS" if tune_ok and tput_ok and not traffic_error else "FAIL"
            if verdict == "FAIL":
                exit_code = 1
            note_parts = []
            if not tune_ok:
                note_parts.append(
                    f"heard RSSI {tuned.get('heard_rssi_dbm')} outside "
                    f"{target}±{args.rssi_tolerance}"
                )
            if traffic_error:
                note_parts.append(traffic_error)
            elif not tput_ok:
                note_parts.append(str(traffic.get("reason") or "TRex no throughput"))

            row = {
                "label": label,
                "target_rssi_dbm": tuned.get("target_rssi_dbm"),
                "heard_rssi_dbm": tuned.get("heard_rssi_dbm"),
                "secondary_tx_dbm": tuned.get("secondary_tx_dbm"),
                "tpscale": tuned.get("tpscale"),
                "obss_pct": tuned.get("obss_pct"),
                "util_pct": tuned.get("util_pct"),
                "free_pct": tuned.get("free_pct"),
                "dl_rx_mbps": dl.get("rx"),
                "ul_rx_mbps": ul.get("rx"),
                "dl_loss_pct": dl.get("loss"),
                "ul_loss_pct": ul.get("loss"),
                "avg_obss_pct": traffic.get("avg_obss_pct"),
                "avg_util_pct": traffic.get("avg_util_pct"),
                "avg_free_pct": traffic.get("avg_free_pct"),
                "verdict": verdict,
                "note": "; ".join(note_parts),
                "ap_table": tuned.get("ap_table") or "",
            }
            rows.append(row)
            _log(
                f"{label}: heard={row['heard_rssi_dbm']} tx={row['secondary_tx_dbm']} "
                f"tpscale={row['tpscale']} OBSS={row['obss_pct']} util={row['util_pct']} "
                f"free={row['free_pct']} DL/UL={row['dl_rx_mbps']}/{row['ul_rx_mbps']} → {verdict}"
            )
    finally:
        try:
            set_tpscale(args.secondary, user, password, TPSCALE_MIN)
            set_tx_power(args.secondary, user, password, TX_MIN_DBM)
        except Exception as exc:
            _log(f"restore secondary TX/tpscale skipped: {exc}")
        try:
            _release_trex(endpoint)
        except Exception as exc:
            _log(f"TRex release skipped: {exc}")

    verdict = "PASS" if exit_code == 0 and rows else "FAIL"
    payload = {
        "executed_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "stand": args.stand,
        "primary": args.primary,
        "primary_cpe": args.primary_cpe,
        "secondary": args.secondary,
        "secondary_cpe": args.secondary_cpe,
        "trex_server": args.trex_server,
        "channel": channel,
        "htmode": htmode,
        "primary_shaping": shaping_state,
        "rssi_tolerance_db": int(args.rssi_tolerance),
        "duration_s": int(args.duration_s),
        "offer_mbps": int(args.offer_mbps),
        "verdict": verdict,
        "rows": rows,
    }

    csv_path = out_dir / f"RSSI_Impact_{stamp}.csv"
    json_path = out_dir / f"RSSI_Impact_{stamp}.json"
    html_path = out_dir / f"RSSI_Impact_{stamp}_Grafana.html"

    fields = [
        "label",
        "target_rssi_dbm",
        "heard_rssi_dbm",
        "secondary_tx_dbm",
        "tpscale",
        "obss_pct",
        "util_pct",
        "free_pct",
        "dl_rx_mbps",
        "ul_rx_mbps",
        "dl_loss_pct",
        "ul_loss_pct",
        "avg_obss_pct",
        "avg_util_pct",
        "avg_free_pct",
        "verdict",
        "note",
    ]
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    json_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    write_rssi_impact_report(payload, html_path)
    _log(f"CSV {csv_path}")
    _log(f"JSON {json_path}")
    _log(f"report {html_path}")

    if args.telegram_user and verdict == "PASS":
        try:
            from utils.telegram_notify import notify_personal

            sent = notify_personal(
                (
                    "<b>RSSI Impact Testing PASS</b>\n"
                    f"channel {channel} htmode {htmode}\n"
                    f"targets {', '.join(str(t) for t in targets)} dBm\n"
                    f"{len(rows)}/{len(rows)} rows PASS"
                ),
                jenkins_user=args.telegram_user,
                document=html_path,
            )
            _log(f"telegram personal notification sent={sent}")
        except Exception as exc:
            _log(f"telegram notification failed: {exc}")

    try:
        import subprocess

        subprocess.Popen(
            ["xdg-open", str(html_path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        pass
    return exit_code


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="RSSI impact testing (same-channel secondary TX vs primary TRex)")
    p.add_argument("--stand", default="test-qa-lab-01")
    p.add_argument("--primary", default="192.168.3.20")
    p.add_argument("--primary-cpe", default="192.168.3.21")
    p.add_argument("--secondary", default="192.168.1.111")
    p.add_argument("--secondary-cpe", default="192.168.1.112")
    p.add_argument("--user", default="root")
    p.add_argument("--device-password", default="Sen@0ubRNwk$")
    p.add_argument("--trex-server", default="192.168.1.2")
    p.add_argument("--duration-s", type=int, default=60, help="TRex duration per RSSI target")
    p.add_argument("--offer-mbps", type=int, default=DEFAULT_OFFER_MBPS)
    p.add_argument(
        "--rssi-targets",
        default=",".join(str(v) for v in RSSI_TARGETS_DBM),
        help="Comma-separated heard-RSSI targets in dBm",
    )
    p.add_argument("--rssi-tolerance", type=int, default=RSSI_TOLERANCE_DB)
    p.add_argument("--settle-s", type=float, default=SETTLE_S)
    p.add_argument("--tune-steps", type=int, default=TUNE_STEPS)
    p.add_argument("--jump", default="qa-lab-01@10.0.150.116")
    p.add_argument("--jump-password", default="senao1234#")
    p.add_argument(
        "--secondary-jump",
        default="desktop-026@10.0.150.141",
        help="Jump for secondary (default: desktop-026@10.0.150.141)",
    )
    p.add_argument("--secondary-jump-password", default="senao1234#")
    p.add_argument(
        "--telegram-user",
        default="",
        help="Jenkins user id; sends a PRIVATE Telegram message + report on PASS",
    )
    return p


def main() -> int:
    args = _parser().parse_args()
    try:
        if args.jump:
            if not args.jump_password:
                raise RuntimeError("--jump needs --jump-password")
            targets = {args.primary: 22, args.trex_server: 22}
            if not args.secondary_jump:
                targets[args.secondary] = 22
            _open_jump(args.jump, args.jump_password, targets)
            _patch_trex_jump(args.trex_server)
        if args.secondary_jump:
            if not args.secondary_jump_password:
                args.secondary_jump_password = os.environ.get(
                    "RSSI_IMPACT_SECONDARY_JUMP_PASSWORD", ""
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

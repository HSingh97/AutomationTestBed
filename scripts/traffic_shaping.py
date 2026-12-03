#!/usr/bin/env python3
"""Sweep advwireless.athN.dllmt / ullmt and check the throughput that gets through.

DDRS stays enabled. TRex offers several times the cap in both directions.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from utils.flush_stdio import enable_flush

enable_flush()

from config.defaults import TRAFFIC_DEFAULTS
from traffic.dut_radio_config import configure_bandwidth_profile, run_ssh_command, wait_for_dfs_cac
from traffic.shaping_cases import (
    REBOOT_BOOT_S,
    REBOOT_LINK_S,
    STABILITY_S,
    format_eta,
    live_phase_s,
    ordered_cases,
    phase_means,
    resolve_cases,
    suite_seconds,
    window_means,
)
from traffic.shaping_report import live_series, write_shaping_report
from traffic.shaping_limits import (
    judge_limit,
    judge_rate,
    judge_released,
    mbps_to_kbps,
    offer_token,
    parse_limits,
    shaping_apply_shell,
    shaping_disable_shell,
    uci_int,
    uci_is_on,
)
from traffic.su_link_ping import wait_for_su_links
from traffic.trex_runner import (
    release_kept_trex_servers,
    run_trex_stats_check,
    stop_remote_trex_servers,
)
from utils.bench_config import profile_for_stand, recovery_profile_for_stand
from utils.console_output import enable_live_console_output
from utils.profile_manager import load_profile_bundle
from utils.vlan_uci import qinq_tags_from_profile

ALLOWED_BANDWIDTHS = ("HT20", "HT40+", "HT80", "HT160")


def _parse_bandwidths(raw: str) -> list[str]:
    picked: list[str] = []
    for item in str(raw or "").split(","):
        text = item.strip().upper().replace(" ", "")
        if not text:
            continue
        if text in {"HT40", "HT40+"}:
            text = "HT40+"
        if text not in ALLOWED_BANDWIDTHS:
            raise ValueError(f"Unknown bandwidth '{item.strip()}'")
        if text not in picked:
            picked.append(text)
    if not picked:
        raise ValueError("Select at least one bandwidth")
    return picked


def _read_uci(ip: str, user: str, password: str, key: str) -> str:
    return run_ssh_command(ip, user, password, f"uci get {key}", timeout_s=25)


def _read_limit_state(ip: str, user: str, password: str, radio_idx: int) -> dict:
    return {
        "shaping": _read_uci(ip, user, password, f"advwireless.ath{radio_idx}.shaping").strip(),
        "dllmt": uci_int(_read_uci(ip, user, password, f"advwireless.ath{radio_idx}.dllmt")),
        "ullmt": uci_int(_read_uci(ip, user, password, f"advwireless.ath{radio_idx}.ullmt")),
        "ddrs": _read_uci(ip, user, password, f"txparam.ath{radio_idx}.ddrsstatus").strip(),
    }


def _state_matches(state: dict, downlink: int, uplink: int) -> bool:
    return (
        uci_is_on(str(state.get("shaping") or ""))
        and state.get("dllmt") == mbps_to_kbps(downlink)
        and state.get("ullmt") == mbps_to_kbps(uplink)
        and uci_is_on(str(state.get("ddrs") or ""))
    )


def _format_state(state: dict | None) -> str:
    if not state:
        return "unreadable"
    return (
        f"shaping={state.get('shaping') or 'unset'} "
        f"dllmt={state.get('dllmt')} kbps ullmt={state.get('ullmt')} kbps "
        f"ddrs={state.get('ddrs') or 'unset'}"
    )


def _confirm_limits(
    ip: str,
    user: str,
    password: str,
    radio_idx: int,
    downlink: int,
    uplink: int,
    *,
    role: str,
    timeout_s: float,
) -> None:
    expect_dl = mbps_to_kbps(downlink)
    expect_ul = mbps_to_kbps(uplink)
    deadline = time.monotonic() + timeout_s
    last: dict | None = None
    last_error = ""
    while True:
        try:
            last = _read_limit_state(ip, user, password, radio_idx)
            last_error = ""
        except Exception as exc:
            last = None
            last_error = str(exc)
        print(
            f"[SHAPING] {role} {ip} {_format_state(last)} "
            f"(target {expect_dl}/{expect_ul} kbps, DDRS on)"
        )
        if last is not None and _state_matches(last, downlink, uplink):
            return
        if time.monotonic() >= deadline:
            seen = _format_state(last) if last is not None else last_error or "unreadable"
            raise RuntimeError(
                f"{role} {ip} limits did not apply: saw {seen}, "
                f"expected dllmt={expect_dl} ullmt={expect_ul} with shaping and DDRS on. "
                "Throughput was not started."
            )
        time.sleep(3)


def _apply_on_radio(
    ip: str,
    user: str,
    password: str,
    radio_idx: int,
    downlink: int,
    uplink: int,
    *,
    role: str,
    detach_apply: bool,
) -> None:
    try:
        current = _read_limit_state(ip, user, password, radio_idx)
    except Exception as exc:
        current = None
        print(f"[SHAPING] {role} {ip} limits unread ({exc})")
    print(f"[SHAPING] {role} {ip} before apply: {_format_state(current)}")
    if current is not None and _state_matches(current, downlink, uplink):
        print(f"[SHAPING] {role} {ip} already {downlink}/{uplink} Mbps with DDRS on")
        return
    shell = shaping_apply_shell(radio_idx, downlink, uplink, detach_apply=detach_apply)
    print(f"[SHAPING] {role} {ip} direct ucidyn: {shell}")
    try:
        run_ssh_command(ip, user, password, shell, timeout_s=180)
    except Exception as exc:
        print(f"[SHAPING] {role} {ip} apply SSH ended ({exc}); reading UCI back")
    _confirm_limits(
        ip,
        user,
        password,
        radio_idx,
        downlink,
        uplink,
        role=role,
        timeout_s=20 if not detach_apply else 60,
    )


def _apply_limits(
    bts_ip: str,
    cpe_hosts: list[str],
    user: str,
    password: str,
    radio_idx: int,
    downlink: int,
    uplink: int,
) -> None:
    """Set dllmt/ullmt with ucidyn on each radio, then refuse traffic until UCI matches."""
    _apply_on_radio(
        bts_ip,
        user,
        password,
        radio_idx,
        downlink,
        uplink,
        role="BTS",
        detach_apply=False,
    )
    for host in cpe_hosts:
        _apply_on_radio(
            host,
            user,
            password,
            radio_idx,
            downlink,
            uplink,
            role="CPE",
            detach_apply=True,
        )


def _disable_on_radio(
    ip: str,
    user: str,
    password: str,
    radio_idx: int,
    *,
    role: str,
    detach_apply: bool,
) -> None:
    try:
        current = _read_limit_state(ip, user, password, radio_idx)
    except Exception as exc:
        current = None
        print(f"[SHAPING] {role} {ip} shaping unread ({exc})")
    if current is not None and not uci_is_on(str(current.get("shaping") or "")):
        print(f"[SHAPING] {role} {ip} shaping already off")
        return
    shell = shaping_disable_shell(radio_idx, detach_apply=detach_apply)
    print(f"[SHAPING] {role} {ip} direct ucidyn: {shell}")
    try:
        run_ssh_command(ip, user, password, shell, timeout_s=180)
    except Exception as exc:
        print(f"[SHAPING] {role} {ip} apply SSH ended ({exc}); reading UCI back")
    deadline = time.monotonic() + (20 if not detach_apply else 60)
    last = ""
    while True:
        try:
            raw = _read_uci(ip, user, password, f"advwireless.ath{radio_idx}.shaping")
            last = raw.strip() or "unset"
        except Exception as exc:
            last = str(exc)
            raw = "1"
        print(f"[SHAPING] {role} {ip} shaping={last}")
        if not uci_is_on(raw):
            return
        if time.monotonic() >= deadline:
            raise RuntimeError(
                f"{role} {ip} shaping stayed {last} after ucidyn apply. Throughput was not started."
            )
        time.sleep(3)


def _configure_case_radios(
    case,
    bts_ip: str,
    cpe_ip: str,
    user: str,
    password: str,
    radio_idx: int,
    downlink: int,
    uplink: int,
    enabled: bool,
) -> None:
    bts_on = enabled and case.target in {"bts", "both"}
    cpe_on = enabled and case.target in {"cpe", "both"}
    if bts_on:
        _apply_on_radio(
            bts_ip, user, password, radio_idx, downlink, uplink, role="BTS", detach_apply=False
        )
    else:
        _disable_on_radio(bts_ip, user, password, radio_idx, role="BTS", detach_apply=False)
    if not cpe_ip:
        if cpe_on:
            raise RuntimeError(f"{case.case_id} needs a CPE IP")
        return
    if cpe_on:
        _apply_on_radio(
            cpe_ip, user, password, radio_idx, downlink, uplink, role="CPE", detach_apply=True
        )
    else:
        _disable_on_radio(cpe_ip, user, password, radio_idx, role="CPE", detach_apply=True)


def _case_offers(case, downlink: int, uplink: int) -> tuple[str, str]:
    peak_dl = max([downlink] + [phase[0] for phase in case.phases])
    peak_ul = max([uplink] + [phase[1] for phase in case.phases])
    if case.direction == "downlink":
        return offer_token(peak_dl), "1M"
    if case.direction == "uplink":
        return "1M", offer_token(peak_ul)
    return offer_token(peak_dl), offer_token(peak_ul)


def _judge_caps(case, downlink: int, uplink: int, measured_dl: float, measured_ul: float, enabled: bool) -> tuple[bool, str]:
    checks: list[tuple[str, int, float]] = []
    if case.direction in {"downlink", "bidi"}:
        checks.append(("DL", downlink, measured_dl))
    if case.direction in {"uplink", "bidi"}:
        checks.append(("UL", uplink, measured_ul))
    details = []
    passed = True
    for name, cap, measured in checks:
        if enabled:
            ok, detail = judge_limit(cap, measured)
        else:
            ok, detail = judge_released(cap, measured)
        passed = passed and ok
        details.append(f"{name} {detail}")
    return passed, "; ".join(details)


def _reboot_radio(ip: str, user: str, password: str, role: str) -> None:
    print(f"[SHAPING] {role} {ip} reboot — waiting up to {REBOOT_BOOT_S}s for it to boot")
    try:
        run_ssh_command(ip, user, password, "reboot >/dev/null 2>&1 &", timeout_s=20)
    except Exception as exc:
        print(f"[SHAPING] {role} {ip} reboot SSH ended ({exc})")
    time.sleep(15)
    deadline = time.monotonic() + REBOOT_BOOT_S
    while time.monotonic() < deadline:
        try:
            run_ssh_command(ip, user, password, "echo up", timeout_s=15)
            print(f"[SHAPING] {role} {ip} is back")
            return
        except Exception as exc:
            print(f"[SHAPING] {role} {ip} still booting ({exc})")
            time.sleep(10)
    raise RuntimeError(f"{role} {ip} did not boot within {REBOOT_BOOT_S}s after reboot")


def _wait_for_link_after_reboot(ctx: dict) -> None:
    """Boot is not the link. CAC runs next, then the station associates."""
    wait_for_dfs_cac(ctx["bts_ip"], ctx["user"], ctx["password"], ctx["radio_idx"])
    print(
        f"[SHAPING] Waiting up to {REBOOT_LINK_S}s for the link after reboot "
        "(CAC and link formation)"
    )
    result = wait_for_su_links(
        cpe_hosts=ctx["cpe_hosts"],
        profile_tb=ctx["testbed"],
        bts_ip=ctx["bts_ip"],
        bts_user=ctx["user"],
        bts_password=ctx["password"],
        dut=ctx["dut"],
        timeout_s=REBOOT_LINK_S,
        min_responding=1,
        phase="after reboot",
        strict=True,
        radio_idx=ctx["radio_idx"],
    )
    if not result.get("ok"):
        raise RuntimeError(
            f"Link did not form within {REBOOT_LINK_S}s after reboot "
            "(boot, CAC, and link formation)"
        )


def _case_row(case, downlink: int, uplink: int, offer_dl: str, offer_ul: str) -> dict:
    return {
        "case_id": case.case_id,
        "title": case.title,
        "bandwidth": case.bandwidth,
        "dllmt_mbps": downlink,
        "ullmt_mbps": uplink,
        "uci_dllmt_kbps": mbps_to_kbps(downlink),
        "uci_ullmt_kbps": mbps_to_kbps(uplink),
        "offer_dl": offer_dl,
        "offer_ul": offer_ul,
        "measured_dl_mbps": "",
        "measured_ul_mbps": "",
        "samples": [],
        "group": case.group,
        "result": "FAIL",
        "detail": "",
    }


_FW_RE = re.compile(r"(\d+\.\d+\.\d+(?:\.\d+)?)")


def _read_model(ip: str, user: str, password: str) -> str:
    if not ip:
        return ""
    try:
        from utils.regression_device_info import _parse_ademodel

        raw = run_ssh_command(ip, user, password, "cat /etc/ademodel", timeout_s=20)
    except Exception as exc:
        print(f"[SHAPING] Model unread on {ip} ({exc})")
        return ""
    model = _parse_ademodel(raw)
    print(f"[SHAPING] Model {ip} {model}")
    return "" if model == "—" else model


def _read_vlan(ip: str) -> str:
    if not ip:
        return ""
    try:
        from utils.regression_device_info import fetch_vlan_label

        label = fetch_vlan_label(ip)
    except Exception as exc:
        print(f"[SHAPING] VLAN unread on {ip} ({exc})")
        return ""
    print(f"[SHAPING] VLAN {ip} {label or 'unknown'}")
    return "" if label == "—" else label


def _read_firmware(ip: str, user: str, password: str) -> str:
    if not ip:
        return ""
    try:
        raw = run_ssh_command(ip, user, password, "cat /etc/version", timeout_s=20)
    except Exception as exc:
        print(f"[SHAPING] Firmware unread on {ip} ({exc})")
        return ""
    match = _FW_RE.search(raw or "")
    version = match.group(1) if match else ""
    print(f"[SHAPING] Firmware {ip} {version or 'unknown'}")
    return version


def _release_trex(host: str, user: str, password: str) -> None:
    if not host:
        return
    release_kept_trex_servers()
    stop_remote_trex_servers([host], trex_user=user, trex_password=password)


def _mbps(section: dict | None, key: str) -> float:
    try:
        return float((section or {}).get(key) or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _run_traffic(
    ctx: dict,
    duration_s: int,
    offer_dl: str,
    offer_ul: str,
    direction: str,
    on_elapsed=None,
    packet_size: str = "1500",
    protocol: str = "udp",
):
    wait_for_su_links(
        cpe_hosts=ctx["cpe_hosts"],
        profile_tb=ctx["testbed"],
        bts_ip=ctx["bts_ip"],
        bts_user=ctx["user"],
        bts_password=ctx["password"],
        dut=ctx["dut"],
        timeout_s=float(ctx["args"].su_link_wait_s),
        min_responding=1,
        phase="before shaping traffic",
        strict=False,
        radio_idx=ctx["radio_idx"],
    )
    deploy_script = bool(ctx["args"].deploy_client_script) and not ctx.get("trex_script_deployed")
    ctx["trex_script_deployed"] = True
    return run_trex_stats_check(
        trex_server=ctx["trex_server"],
        duration_s=int(duration_s),
        trex_user=ctx["trex_user"],
        trex_password=ctx["trex_password"],
        trex_dir=ctx["trex_dir"],
        trex_pythonpath=ctx["trex_pythonpath"],
        trex_client_script=ctx["trex_client_script"],
        trex_ports=ctx["trex_ports"],
        trex_server_cores=ctx["trex_server_cores"],
        trex_server_startup_s=ctx["trex_server_startup_s"],
        trex_su_count=int(ctx["args"].su_count),
        trex_dl_bw=offer_dl,
        trex_ul_bw=offer_ul,
        trex_packet_size=packet_size if str(packet_size).lower() == "imix" else int(packet_size),
        trex_direction=direction,
        trex_protocol=protocol,
        trex_svlan=ctx["svlan"],
        trex_cvlan=ctx["cvlan"],
        trex_qinq_enabled=ctx["qinq"],
        profile_tb=ctx["testbed"],
        dut_host=ctx["bts_ip"],
        dut_user=ctx["user"],
        dut_password=ctx["password"],
        dut_radio_idx=ctx["radio_idx"],
        deploy_client_script=deploy_script,
        restart_only_if_down=True,
        on_elapsed=on_elapsed,
    )


def _run_catalog(ctx: dict, cases: list) -> list[dict]:
    rows: list[dict] = []
    current_bandwidth = ""
    each = int(ctx["args"].time)
    for case in ordered_cases(cases):
        print(f"\n>>> {case.case_id} {case.title} ({case.bandwidth}, {case.direction}, {case.target})")
        offer_dl, offer_ul = _case_offers(case, case.dllmt, case.ullmt)
        final_dl, final_ul = case.dllmt, case.ullmt
        if case.phases:
            final_dl, final_ul = case.phases[-1][0], case.phases[-1][1]
        row = _case_row(case, final_dl, final_ul, offer_dl, offer_ul)
        try:
            if case.bandwidth != current_bandwidth:
                configure_bandwidth_profile(
                    ctx["bts_ip"],
                    ctx["user"],
                    ctx["password"],
                    ctx["radio_idx"],
                    case.bandwidth,
                    "50:50",
                    cpe_hosts=ctx["cpe_hosts"],
                    su_count=int(ctx["args"].su_count),
                    profile_tb=ctx["testbed"],
                    dut_cfg=ctx["dut"],
                    bandwidth_apply_wait_s=float(ctx["args"].bandwidth_apply_wait_s),
                    su_link_wait_s=float(ctx["args"].su_link_wait_s),
                    bandwidth_running_wait_s=float(ctx["args"].bandwidth_running_wait_s),
                    require_all_su_for_bandwidth=False,
                    skip_if_unchanged=True,
                )
                current_bandwidth = case.bandwidth
            if case.mode == "live":
                _run_live_case(ctx, case, row, each)
            elif case.mode == "release":
                _run_release_case(ctx, case, row, each)
            elif case.mode == "idle":
                _run_idle_case(ctx, case, row, each)
            elif case.mode == "reboot":
                _run_reboot_case(ctx, case, row, each)
            elif case.mode == "stability":
                _run_stability_case(ctx, case, row)
            else:
                _run_hold_case(ctx, case, row, each)
        except Exception as exc:
            row["detail"] = str(exc)
            row["result"] = "FAIL"
            print(f"[SHAPING] {case.case_id} FAIL — {exc}")
        rows.append(row)
    return rows


def _store_measurement(row: dict, result: dict) -> tuple[float, float]:
    measured_dl = _mbps(result.get("downlink"), "rx_mbps")
    measured_ul = _mbps(result.get("uplink"), "rx_mbps")
    row["measured_dl_mbps"] = f"{measured_dl:.2f}"
    row["measured_ul_mbps"] = f"{measured_ul:.2f}"
    row["samples"] = live_series(result.get("live_samples") or [])
    return measured_dl, measured_ul


def _run_hold_case(ctx: dict, case, row: dict, each: int) -> None:
    _configure_case_radios(
        case, ctx["bts_ip"], ctx["cpe_ip"], ctx["user"], ctx["password"], ctx["radio_idx"],
        case.dllmt, case.ullmt, True,
    )
    result = _run_traffic(
        ctx, each, row["offer_dl"], row["offer_ul"], case.direction,
        packet_size=str(ctx["args"].packet_size),
    )
    measured_dl, measured_ul = _store_measurement(row, result)
    passed, detail = _judge_caps(case, case.dllmt, case.ullmt, measured_dl, measured_ul, True)
    row["result"] = "PASS" if passed else "FAIL"
    row["detail"] = detail
    print(f"[SHAPING] {case.case_id} {row['result']} — {detail}")


def _run_release_case(ctx: dict, case, row: dict, each: int) -> None:
    _configure_case_radios(
        case, ctx["bts_ip"], ctx["cpe_ip"], ctx["user"], ctx["password"], ctx["radio_idx"],
        case.dllmt, case.ullmt, True,
    )
    limited = _run_traffic(
        ctx, each, row["offer_dl"], row["offer_ul"], case.direction,
        packet_size=str(ctx["args"].packet_size),
    )
    limited_dl, limited_ul = _store_measurement(row, limited)
    on_ok, on_detail = _judge_caps(case, case.dllmt, case.ullmt, limited_dl, limited_ul, True)
    _configure_case_radios(
        case, ctx["bts_ip"], ctx["cpe_ip"], ctx["user"], ctx["password"], ctx["radio_idx"],
        case.dllmt, case.ullmt, False,
    )
    released = _run_traffic(
        ctx, each, row["offer_dl"], row["offer_ul"], case.direction,
        packet_size=str(ctx["args"].packet_size),
    )
    released_dl = _mbps(released.get("downlink"), "rx_mbps")
    released_ul = _mbps(released.get("uplink"), "rx_mbps")
    off_ok, off_detail = _judge_caps(case, case.dllmt, case.ullmt, released_dl, released_ul, False)
    row["result"] = "PASS" if on_ok and off_ok else "FAIL"
    row["detail"] = f"enabled: {on_detail}; disabled: {off_detail}"
    print(f"[SHAPING] {case.case_id} {row['result']} — {row['detail']}")


def _run_idle_case(ctx: dict, case, row: dict, each: int) -> None:
    for downlink, uplink, enabled in case.phases:
        _configure_case_radios(
            case, ctx["bts_ip"], ctx["cpe_ip"], ctx["user"], ctx["password"], ctx["radio_idx"],
            downlink, uplink, enabled,
        )
    result = _run_traffic(
        ctx, each, row["offer_dl"], row["offer_ul"], case.direction,
        packet_size=str(ctx["args"].packet_size),
    )
    measured_dl, measured_ul = _store_measurement(row, result)
    passed, detail = _judge_caps(case, case.phases[-1][0], case.phases[-1][1], measured_dl, measured_ul, True)
    row["result"] = "PASS" if passed else "FAIL"
    row["detail"] = detail
    print(f"[SHAPING] {case.case_id} {row['result']} — {detail}")


def _run_live_case(ctx: dict, case, row: dict, each: int) -> None:
    phase_s = live_phase_s(each)
    first_dl, first_ul, first_on = case.phases[0]
    _configure_case_radios(
        case, ctx["bts_ip"], ctx["cpe_ip"], ctx["user"], ctx["password"], ctx["radio_idx"],
        first_dl, first_ul, first_on,
    )

    class _Switcher:
        def __init__(self):
            self.next_index = 1

        def __call__(self, elapsed: float) -> None:
            while self.next_index < len(case.phases) and elapsed >= self.next_index * phase_s:
                downlink, uplink, enabled = case.phases[self.next_index]
                print(
                    f"[SHAPING] {case.case_id} phase {self.next_index + 1} at {elapsed:.0f}s: "
                    f"{downlink}/{uplink} Mbps shaping {'on' if enabled else 'off'}"
                )
                _configure_case_radios(
                    case, ctx["bts_ip"], ctx["cpe_ip"], ctx["user"], ctx["password"], ctx["radio_idx"],
                    downlink, uplink, enabled,
                )
                self.next_index += 1

    result = _run_traffic(
        ctx,
        phase_s * len(case.phases),
        row["offer_dl"],
        row["offer_ul"],
        case.direction,
        on_elapsed=_Switcher(),
        packet_size=str(ctx["args"].packet_size),
    )
    _store_measurement(row, result)
    means = phase_means(row["samples"], phase_s, len(case.phases))
    details = []
    passed = True
    for index, (phase, mean) in enumerate(zip(case.phases, means)):
        if mean["n"] < 1:
            passed = False
            details.append(f"phase {index + 1} had no samples after the change")
            continue
        ok, detail = _judge_caps(case, phase[0], phase[1], mean["dl"], mean["ul"], phase[2])
        passed = passed and ok
        details.append(f"phase {index + 1} {detail}")
    last = means[-1]
    row["measured_dl_mbps"] = f"{last['dl']:.2f}"
    row["measured_ul_mbps"] = f"{last['ul']:.2f}"
    row["result"] = "PASS" if passed else "FAIL"
    row["detail"] = "; ".join(details)
    print(f"[SHAPING] {case.case_id} {row['result']} — {row['detail']}")


def _run_reboot_case(ctx: dict, case, row: dict, each: int) -> None:
    _configure_case_radios(
        case, ctx["bts_ip"], ctx["cpe_ip"], ctx["user"], ctx["password"], ctx["radio_idx"],
        case.dllmt, case.ullmt, True,
    )
    if ctx["cpe_ip"]:
        _reboot_radio(ctx["cpe_ip"], ctx["user"], ctx["password"], "CPE")
    _reboot_radio(ctx["bts_ip"], ctx["user"], ctx["password"], "BTS")
    _wait_for_link_after_reboot(ctx)
    _confirm_limits(
        ctx["bts_ip"], ctx["user"], ctx["password"], ctx["radio_idx"],
        case.dllmt, case.ullmt, role="BTS", timeout_s=30,
    )
    if ctx["cpe_ip"]:
        _confirm_limits(
            ctx["cpe_ip"], ctx["user"], ctx["password"], ctx["radio_idx"],
            case.dllmt, case.ullmt, role="CPE", timeout_s=60,
        )
    result = _run_traffic(
        ctx, each, row["offer_dl"], row["offer_ul"], case.direction,
        packet_size=str(ctx["args"].packet_size),
    )
    measured_dl, measured_ul = _store_measurement(row, result)
    passed, detail = _judge_caps(case, case.dllmt, case.ullmt, measured_dl, measured_ul, True)
    row["result"] = "PASS" if passed else "FAIL"
    row["detail"] = f"values persisted; {detail}"
    print(f"[SHAPING] {case.case_id} {row['result']} — {row['detail']}")


def _run_stability_case(ctx: dict, case, row: dict) -> None:
    _configure_case_radios(
        case, ctx["bts_ip"], ctx["cpe_ip"], ctx["user"], ctx["password"], ctx["radio_idx"],
        case.dllmt, case.ullmt, True,
    )
    duration = max(int(ctx["args"].stability_time), 1)
    result = _run_traffic(
        ctx, duration, row["offer_dl"], row["offer_ul"], case.direction,
        packet_size=case.packet_size, protocol=case.protocol,
    )
    measured_dl, measured_ul = _store_measurement(row, result)
    window_s = 60 if duration >= 90 else max(duration, 1)
    skip_s = 15 if duration > 40 else 0
    windows = window_means(row["samples"], window_s, skip_s=skip_s)
    details = []
    passed = True
    if not windows:
        passed = False
        details.append("no throughput samples")
    for index, window in enumerate(windows):
        if window["n"] < 1:
            passed = False
            details.append(f"window {index + 1} had no traffic")
            continue
        ok, detail = _judge_caps(case, case.dllmt, case.ullmt, window["dl"], window["ul"], True)
        if not ok:
            passed = False
            details.append(f"window {index + 1} {detail}")
    if passed:
        details.append(f"held across {len(windows)} windows; DL {measured_dl:.1f} UL {measured_ul:.1f}")
    row["result"] = "PASS" if passed else "FAIL"
    row["detail"] = "; ".join(details)
    print(f"[SHAPING] {case.case_id} {row['result']} — {row['detail']}")


def run(args: argparse.Namespace) -> int:
    cases = resolve_cases(args.cases) if str(args.cases or "").strip() else []
    bandwidths = [] if cases else _parse_bandwidths(args.bandwidths)
    limits = [] if cases else parse_limits(args.limits)
    stand = str(args.stand or "test-qa-lab-01").strip()
    profile_name = profile_for_stand(stand)
    recovery_name = recovery_profile_for_stand(stand)
    bundle = load_profile_bundle(
        profile_name=profile_name,
        recovery_profile_name=recovery_name,
        local_ip=args.bts_ip or None,
        remote_ip=args.cpe_ip or None,
    )
    dut = bundle.active["dut"]
    user = dut["username"]
    password = dut["password"]
    bts_ip = str(args.bts_ip or dut.get("ssh_host") or dut.get("local_ip") or "").strip()
    cpe_ip = str(args.cpe_ip or "").strip()
    if not bts_ip:
        raise RuntimeError("BTS IP is required")
    trex_cfg = dict((bundle.active.get("traffic") or {}).get("trex") or {})
    trex_defaults = TRAFFIC_DEFAULTS["trex"]
    trex_server = str(args.trex_server or trex_cfg.get("host") or trex_defaults["host"])
    trex_user = str(trex_cfg.get("user") or trex_defaults["user"])
    trex_password = str(trex_cfg.get("password") or trex_defaults["password"])
    trex_ports = str(trex_cfg.get("ports") or trex_defaults["ports"])
    testbed = dict(bundle.active.get("testbed") or {})
    svlan, cvlan = qinq_tags_from_profile(testbed)
    radio_idx = int(args.radio_index)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    report_path = Path(args.output) if args.output else (
        REPO_ROOT / "reports" / "artifacts" / f"Traffic_Shaping_{stamp}_Grafana.html"
    )

    bts_fw = _read_firmware(bts_ip, user, password)
    cpe_fw = _read_firmware(cpe_ip, user, password)
    bts_model = _read_model(bts_ip, user, password)
    cpe_model = _read_model(cpe_ip, user, password)
    bts_vlan = _read_vlan(bts_ip)
    cpe_vlan = _read_vlan(cpe_ip)
    report_meta = {
        "bts_ip": bts_ip,
        "cpe_ip": cpe_ip,
        "bts_fw": bts_fw,
        "cpe_fw": cpe_fw,
        "bts_model": bts_model,
        "cpe_model": cpe_model,
        "bts_vlan": bts_vlan,
        "cpe_vlan": cpe_vlan,
        "target": bts_ip,
        "build_number": os.environ.get("BUILD_NUMBER", ""),
        "duration_s": args.time,
    }
    print("=" * 72)
    print("UBR TRAFFIC SHAPING")
    print(f"Stand:       {stand}")
    print(f"BTS:         {bts_ip}  firmware {bts_fw or 'unknown'}")
    print(f"CPE:         {cpe_ip or '(discovered from the BTS)'}  firmware {cpe_fw or 'unknown'}")
    if cases:
        eta = suite_seconds(cases, int(args.time), int(args.stability_time))
        print(f"Cases:       {len(cases)}  {format_eta(eta)}")
        print(f"Duration:    {args.time}s each, stability {args.stability_time}s, live steps {live_phase_s(int(args.time))}s")
    else:
        print(f"Bandwidths:  {', '.join(bandwidths)}")
        print(f"Limits:      {', '.join(f'{dl}/{ul}' for dl, ul in limits)} Mbps")
        print(f"Duration:    {args.time}s")
    print("DDRS:        enabled")
    print(f"TRex:        {trex_server}")
    print(f"Packet:      {args.packet_size}")
    print("=" * 72)

    rows: list[dict] = []
    cpe_hosts = [cpe_ip] if cpe_ip else []
    if cases:
        ctx = {
            "args": args,
            "bts_ip": bts_ip,
            "cpe_ip": cpe_ip,
            "cpe_hosts": cpe_hosts,
            "user": user,
            "password": password,
            "dut": dut,
            "testbed": testbed,
            "radio_idx": radio_idx,
            "trex_server": trex_server,
            "trex_user": trex_user,
            "trex_password": trex_password,
            "trex_dir": str(trex_cfg.get("directory") or TRAFFIC_DEFAULTS["trex"]["directory"]),
            "trex_pythonpath": str(trex_cfg.get("pythonpath") or TRAFFIC_DEFAULTS["trex"]["pythonpath"]),
            "trex_client_script": str(trex_cfg.get("client_script") or TRAFFIC_DEFAULTS["trex"]["client_script"]),
            "trex_ports": trex_ports,
            "trex_server_cores": int(trex_cfg.get("server_cores") or 1),
            "trex_server_startup_s": int(trex_cfg.get("server_startup_s") or 25),
            "svlan": svlan,
            "cvlan": cvlan,
            "qinq": svlan is not None and cvlan is not None,
        }
        rows = _run_catalog(ctx, cases)
        write_shaping_report(report_path, rows, report_meta)
        failed = sum(1 for row in rows if row.get("result") != "PASS")
        print(f"[SHAPING] {len(rows) - failed}/{len(rows)} passed")
        _release_trex(trex_server, trex_user, trex_password)
        return 1 if failed else 0

    trex_script_deployed = [False]
    for bandwidth in bandwidths:
        print(f"\n>>> Bandwidth {bandwidth}")
        try:
            configure_bandwidth_profile(
                bts_ip,
                user,
                password,
                radio_idx,
                bandwidth,
                "50:50",
                cpe_hosts=cpe_hosts,
                su_count=int(args.su_count),
                profile_tb=testbed,
                dut_cfg=dut,
                bandwidth_apply_wait_s=float(args.bandwidth_apply_wait_s),
                su_link_wait_s=float(args.su_link_wait_s),
                bandwidth_running_wait_s=float(args.bandwidth_running_wait_s),
                require_all_su_for_bandwidth=False,
                skip_if_unchanged=True,
            )
        except Exception as exc:
            for downlink, uplink in limits:
                rows.append({
                    "bandwidth": bandwidth,
                    "dllmt_mbps": downlink,
                    "ullmt_mbps": uplink,
                    "uci_dllmt_kbps": mbps_to_kbps(downlink),
                    "uci_ullmt_kbps": mbps_to_kbps(uplink),
                    "offer_dl": offer_token(downlink),
                    "offer_ul": offer_token(uplink),
                    "measured_dl_mbps": "",
                    "measured_ul_mbps": "",
                    "samples": [],
                    "result": "FAIL",
                    "detail": f"Bandwidth apply failed: {exc}",
                })
            print(f"[SHAPING] Bandwidth {bandwidth} failed: {exc}")
            continue

        for downlink, uplink in limits:
            label = f"{bandwidth} {downlink}/{uplink}"
            print(f"\n>>> {label}")
            row = {
                "bandwidth": bandwidth,
                "dllmt_mbps": downlink,
                "ullmt_mbps": uplink,
                "uci_dllmt_kbps": mbps_to_kbps(downlink),
                "uci_ullmt_kbps": mbps_to_kbps(uplink),
                "offer_dl": offer_token(downlink),
                "offer_ul": offer_token(uplink),
                "measured_dl_mbps": "",
                "measured_ul_mbps": "",
                "samples": [],
                "result": "FAIL",
                "detail": "",
            }
            try:
                _apply_limits(
                    bts_ip, cpe_hosts, user, password, radio_idx, downlink, uplink
                )
                wait_for_su_links(
                    cpe_hosts=cpe_hosts,
                    profile_tb=testbed,
                    bts_ip=bts_ip,
                    bts_user=user,
                    bts_password=password,
                    dut=dut,
                    timeout_s=float(args.su_link_wait_s),
                    min_responding=1,
                    phase=f"after shaping {downlink}/{uplink}",
                    strict=False,
                    radio_idx=radio_idx,
                )
                result = run_trex_stats_check(
                    trex_server=trex_server,
                    duration_s=int(args.time),
                    trex_user=trex_user,
                    trex_password=trex_password,
                    trex_dir=str(trex_cfg.get("directory") or TRAFFIC_DEFAULTS["trex"]["directory"]),
                    trex_pythonpath=str(
                        trex_cfg.get("pythonpath") or TRAFFIC_DEFAULTS["trex"]["pythonpath"]
                    ),
                    trex_client_script=str(
                        trex_cfg.get("client_script") or TRAFFIC_DEFAULTS["trex"]["client_script"]
                    ),
                    trex_ports=trex_ports,
                    trex_server_cores=int(trex_cfg.get("server_cores") or 1),
                    trex_server_startup_s=int(trex_cfg.get("server_startup_s") or 25),
                    trex_su_count=int(args.su_count),
                    trex_dl_bw=offer_token(downlink),
                    trex_ul_bw=offer_token(uplink),
                    trex_packet_size=int(args.packet_size),
                    trex_direction="bidi",
                    trex_protocol="udp",
                    trex_svlan=svlan,
                    trex_cvlan=cvlan,
                    trex_qinq_enabled=svlan is not None and cvlan is not None,
                    profile_tb=testbed,
                    dut_host=bts_ip,
                    dut_user=user,
                    dut_password=password,
                    dut_radio_idx=radio_idx,
                    deploy_client_script=bool(args.deploy_client_script) and not trex_script_deployed[0],
                    restart_only_if_down=True,
                )
                trex_script_deployed[0] = True
                measured_dl = _mbps(result.get("downlink"), "rx_mbps")
                measured_ul = _mbps(result.get("uplink"), "rx_mbps")
                row["measured_dl_mbps"] = f"{measured_dl:.2f}"
                row["measured_ul_mbps"] = f"{measured_ul:.2f}"
                row["samples"] = live_series(result.get("live_samples") or [])
                dl_ok, dl_detail = judge_rate(downlink, measured_dl)
                ul_ok, ul_detail = judge_rate(uplink, measured_ul)
                row["result"] = "PASS" if dl_ok and ul_ok else "FAIL"
                row["detail"] = f"DL {dl_detail}; UL {ul_detail}"
                print(f"[SHAPING] {label} {row['result']} — {row['detail']}")
            except Exception as exc:
                row["detail"] = str(exc)
                print(f"[SHAPING] {label} FAIL — {exc}")
            rows.append(row)

    write_shaping_report(report_path, rows, report_meta)
    failed = sum(1 for row in rows if row.get("result") != "PASS")
    print(f"[SHAPING] {len(rows) - failed}/{len(rows)} passed")
    _release_trex(trex_server, trex_user, trex_password)
    return 1 if failed else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Traffic shaping throughput sweep")
    parser.add_argument("--stand", default="test-qa-lab-01")
    parser.add_argument("--bts-ip", default="192.168.3.20")
    parser.add_argument("--cpe-ip", default="192.168.3.21")
    parser.add_argument("--bandwidths", default="HT20,HT40+,HT80")
    parser.add_argument("--limits", default="10/10")
    parser.add_argument("--cases", default="", help="TS_05,TS_06 or lab or all")
    parser.add_argument("--time", type=int, default=10)
    parser.add_argument("--stability-time", type=int, default=STABILITY_S)
    parser.add_argument("--packet-size", type=int, default=1500)
    parser.add_argument("--su-count", type=int, default=1)
    parser.add_argument("--radio-index", type=int, default=1)
    parser.add_argument("--trex-server", default="192.168.1.2")
    parser.add_argument("--bandwidth-apply-wait-s", type=float, default=60.0)
    parser.add_argument("--su-link-wait-s", type=float, default=120.0)
    parser.add_argument("--bandwidth-running-wait-s", type=float, default=20.0)
    parser.add_argument("--deploy-client-script", action="store_true")
    parser.add_argument("--output", default="")
    return parser


def main(argv: list[str] | None = None) -> int:
    enable_live_console_output()
    args = build_parser().parse_args(argv)
    return run(args)


if __name__ == "__main__":
    sys.exit(main())

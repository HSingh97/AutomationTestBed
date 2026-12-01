#!/usr/bin/env python3
"""Sweep advwireless.athN.dllmt / ullmt and check the throughput that gets through.

DDRS stays enabled. TRex offers several times the cap in both directions.
"""

from __future__ import annotations

import argparse
import re
import sys
import time
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from config.defaults import PERFORMANCE_DEFAULTS, TRAFFIC_DEFAULTS
from traffic.dut_radio_config import configure_bandwidth_profile, run_ssh_command
from traffic.shaping_report import live_series, write_shaping_report
from traffic.shaping_limits import (
    judge_rate,
    mbps_to_kbps,
    offer_token,
    parse_limits,
    shaping_apply_shell,
    uci_int,
    uci_is_on,
)
from traffic.su_link_ping import wait_for_su_links
from traffic.trex_runner import run_trex_stats_check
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


_FW_RE = re.compile(r"(\d+\.\d+\.\d+(?:\.\d+)?)")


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


def _mbps(section: dict | None, key: str) -> float:
    try:
        return float((section or {}).get(key) or 0.0)
    except (TypeError, ValueError):
        return 0.0


def run(args: argparse.Namespace) -> int:
    bandwidths = _parse_bandwidths(args.bandwidths)
    limits = parse_limits(args.limits)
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
    print("=" * 72)
    print("UBR TRAFFIC SHAPING")
    print(f"Stand:       {stand}")
    print(f"BTS:         {bts_ip}  firmware {bts_fw or 'unknown'}")
    print(f"CPE:         {cpe_ip or '(discovered from the BTS)'}  firmware {cpe_fw or 'unknown'}")
    print(f"Bandwidths:  {', '.join(bandwidths)}")
    print(f"Limits:      {', '.join(f'{dl}/{ul}' for dl, ul in limits)} Mbps")
    print(f"DDRS:        enabled")
    print(f"TRex:        {trex_server}")
    print(f"Duration:    {args.time}s")
    print(f"Packet:      {args.packet_size}")
    print("=" * 72)

    rows: list[dict] = []
    cpe_hosts = [cpe_ip] if cpe_ip else []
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
                    deploy_client_script=bool(args.deploy_client_script),
                    keep_server_running=False,
                )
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

    write_shaping_report(
        report_path,
        rows,
        {
            "bandwidths": ", ".join(bandwidths),
            "bts_ip": bts_ip,
            "cpe_ip": cpe_ip,
            "bts_fw": bts_fw,
            "cpe_fw": cpe_fw,
            "duration_s": args.time,
        },
    )
    failed = sum(1 for row in rows if row.get("result") != "PASS")
    print(f"[SHAPING] {len(rows) - failed}/{len(rows)} passed")
    return 1 if failed else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Traffic shaping throughput sweep")
    parser.add_argument("--stand", default="test-qa-lab-01")
    parser.add_argument("--bts-ip", default="192.168.3.20")
    parser.add_argument("--cpe-ip", default="192.168.3.21")
    parser.add_argument("--bandwidths", default="HT20,HT40+,HT80")
    parser.add_argument("--limits", default="10/10")
    parser.add_argument("--time", type=int, default=PERFORMANCE_DEFAULTS["duration_s"])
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

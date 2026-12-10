#!/usr/bin/env python3
"""Poll BTS CPU and memory over SNMP every 5 seconds for REG_04.

REG_04 runs every no-link case before any link case:
  1  no link, webpage closed
  3  no link, webpage open
  2  link up, webpage closed
  4  link up, webpage open
  5  link up, webpage open, throughput passing
  6  link up, webpage closed, throughput passing

Example:
  python3 scripts/regression_cpu_monitor.py --duration 60
  python3 scripts/regression_cpu_monitor.py --case 1 --duration 30
"""

from __future__ import annotations

import argparse
import signal
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from utils.flush_stdio import enable_flush

enable_flush()

from utils.regression_cpu_flows import (
    CASES,
    CpuMonitorConfig,
    ensure_link,
    order_cases,
    release_cpu_trex,
    require_bts_reachable,
    run_cpu_case,
    write_cpu_report,
)


def _select(names: list[str]) -> list:
    if not names or any(name.strip().upper() in {"REG_04", "ALL"} for name in names):
        return list(CASES)
    chosen = []
    known = ", ".join(f"{case.scenario} ({case.title})" for case in CASES)
    for name in names:
        key = name.strip().lower()
        match = [
            case
            for case in CASES
            if key in {case.scenario, case.title.lower()}
        ]
        if not match:
            raise SystemExit(f"Unknown REG_04 scenario {name!r}. Known: {known}")
        for case in match:
            if case not in chosen:
                chosen.append(case)
    return chosen


def main() -> int:
    parser = argparse.ArgumentParser(description="BTS CPU/memory regression (6 cases)")
    parser.add_argument("--duration", type=int, default=60, help="Seconds to sample each case")
    parser.add_argument("--poll", type=int, default=5, help="Seconds between SNMP samples")
    parser.add_argument(
        "--settle",
        type=int,
        default=30,
        help="Seconds to wait after setup before the first recorded sample",
    )
    parser.add_argument("--snmp-community", default="ubr@rw123")
    parser.add_argument(
        "--case",
        action="append",
        default=[],
        help="REG_04 scenario 1..6 (repeatable). Default: all six",
    )
    parser.add_argument("--bts", default="192.168.3.20")
    parser.add_argument("--cpe", default="192.168.3.21")
    parser.add_argument("--stand", default="test-qa-lab-01")
    parser.add_argument("--trex-server", default="192.168.1.2")
    parser.add_argument(
        "--traffic",
        choices=("trex", "l2"),
        default="trex",
        help="Throughput generator. trex is the existing job; l2 is the local Viavi script.",
    )
    parser.add_argument("--l2-bts-iface", default="enp4s0", help="NIC facing the BTS data port")
    parser.add_argument("--l2-cpe-iface", default="enp1s0", help="NIC facing the CPE data port")
    parser.add_argument("--dl-mbps", type=int, default=80, help="Downlink throughput in Mbps for cases 5 & 6")
    parser.add_argument("--ul-mbps", type=int, default=80, help="Uplink throughput in Mbps for cases 5 & 6")
    parser.add_argument("--lab", default="qa-lab-01@10.0.150.116")
    parser.add_argument("--lab-password", default="senao1234#")
    parser.add_argument("--device-password", default="Sen@0ubRNwk$")
    parser.add_argument("--gui-user", default="root")
    args = parser.parse_args()
    if args.duration < args.poll:
        raise SystemExit("--duration must be at least one poll interval")

    cpe_ip = args.cpe.strip()
    cases = _select(args.case)
    if not cpe_ip:
        skipped = [case for case in cases if case.link_up]
        cases = [case for case in cases if not case.link_up]
        if skipped:
            names = ", ".join(f"{case.scenario} {case.title}" for case in skipped)
            print(f"[cpu] CPE IP is empty — skipping link-up cases: {names}", flush=True)
        if not cases:
            raise SystemExit("CPE IP is empty, so only the no-link cases can run")
        print("[cpu] CPE IP is empty — no-link cases will not change or restore the SSID", flush=True)

    cfg = CpuMonitorConfig(
        lab_ssh=args.lab,
        lab_password=args.lab_password,
        device_password=args.device_password,
        gui_user=args.gui_user,
        bts_ip=args.bts,
        cpe_ip=cpe_ip,
        manage_link=bool(cpe_ip),
        snmp_community=args.snmp_community,
        duration_s=args.duration,
        poll_s=args.poll,
        settle_s=args.settle,
        stand=args.stand,
        trex_server=args.trex_server,
        traffic=args.traffic,
        dl_mbps=args.dl_mbps,
        ul_mbps=args.ul_mbps,
        l2_bts_iface=args.l2_bts_iface,
        l2_cpe_iface=args.l2_cpe_iface,
    )
    try:
        require_bts_reachable(cfg)
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from exc
    cases = order_cases(cases)
    print(
        "[cpu] order: "
        + ", ".join(f"{case.scenario} {case.title}" for case in cases),
        flush=True,
    )

    def _restore_on_signal(signum, _frame):
        print("[cpu] interrupted, restoring the link", flush=True)
        if cfg.manage_link:
            try:
                ensure_link(cfg)
            except Exception as exc:
                print(f"[cpu] restore link failed: {exc}", flush=True)
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, _restore_on_signal)
    results = []
    try:
        for index, case in enumerate(cases):
            last = index == len(cases) - 1
            results.append(run_cpu_case(cfg, case, restore_after=last))
    finally:
        if cfg.traffic != "l2" and any(case.throughput for case in cases):
            try:
                release_cpu_trex(cfg)
            except Exception as exc:
                print(f"[cpu] stop TRex failed: {exc}", flush=True)
        if cfg.manage_link:
            try:
                ensure_link(cfg)
            except Exception as exc:
                print(f"[cpu] restore link failed: {exc}", flush=True)
    report = write_cpu_report(cfg, results)
    print(f"[cpu] report {report}")
    failed = [result.case.case_id for result in results if not result.ok]
    if failed:
        for result in results:
            if result.error:
                print(f"[cpu] {result.case.case_id} FAIL: {result.error}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

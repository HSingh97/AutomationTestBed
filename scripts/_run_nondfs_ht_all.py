#!/usr/bin/env python3
"""All non-DFS channels for HT20/HT40/HT80 on qa-lab-01 via jump."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.ddrs_campaign import _FORWARDS, _close_jump, _open_jump, _ssh
from scripts import channel_connectivity as cc
from traffic import dut_radio_config as radio
from scripts.dcs_exhaust_validation import set_dcs

JUMP = "qa-lab-01@10.0.150.116"
JUMP_PW = "senao1234#"
BTS = "192.168.3.20"
CPE = "192.168.3.21"
USER = "root"
PW = "Sen@0ubRNwk$"


def _ssh_via_forward(ip: str, user: str, password: str, command: str, *, timeout_s: int = 30) -> str:
    port = _FORWARDS.get(ip)
    if not port:
        raise RuntimeError(f"no jump forward for {ip}")
    cmd = [
        "sshpass", "-p", password, "ssh",
        "-T", "-o", "LogLevel=ERROR",
        "-o", "StrictHostKeyChecking=no",
        "-o", "UserKnownHostsFile=/dev/null",
        "-o", "ConnectTimeout=12",
        "-p", str(port),
        f"{user}@127.0.0.1",
        command,
    ]
    try:
        return subprocess.check_output(cmd, stderr=subprocess.STDOUT, text=True, timeout=timeout_s).strip()
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"SSH timed out on {ip} after {timeout_s}s") from exc
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(f"SSH command failed on {ip}: {(exc.output or '')[:300]}") from exc


def _ping_via_bts(host: str, *, count: int, wait_s: int):
    port = _FORWARDS.get(BTS)
    cmd = [
        "sshpass", "-p", PW, "ssh",
        "-T", "-o", "LogLevel=ERROR",
        "-o", "StrictHostKeyChecking=no",
        "-o", "UserKnownHostsFile=/dev/null",
        "-o", "ConnectTimeout=12",
        "-p", str(port),
        f"{USER}@127.0.0.1",
        f"ping -c {int(count)} -W {int(wait_s)} {host}",
    ]
    try:
        raw = subprocess.check_output(
            cmd, stderr=subprocess.STDOUT, text=True, timeout=count * (wait_s + 2) + 10
        ).strip()
    except subprocess.CalledProcessError as exc:
        raw = (exc.output or "").strip()
    except subprocess.TimeoutExpired:
        return False, "ping timed out"
    ok = (", 0% packet loss" in raw or " 0% packet loss" in raw) and "100% packet loss" not in raw
    summary = ""
    for line in raw.splitlines():
        if "packet loss" in line or "min/avg/max" in line or "round-trip" in line:
            summary = line.strip()
            break
    return ok, summary or (raw.splitlines()[-1] if raw else "ping failed")


radio.run_ssh_command = _ssh_via_forward  # type: ignore
cc.run_ssh_command = _ssh_via_forward  # type: ignore
cc._ping_once = _ping_via_bts  # type: ignore


def main() -> int:
    try:
        _open_jump(JUMP, JUMP_PW, {BTS: 22, CPE: 22})
        dcs = _ssh(BTS, USER, PW, "uci -q get advwireless.ath1.dcsstatus", timeout_s=20)
        print(f"dcsstatus before={dcs}")
        if dcs in {"1", "enable"}:
            set_dcs(BTS, USER, PW, False)
        print("=== non-DFS only HT20,HT40,HT80 ===")
        return cc.main(
            [
                "--stand", "test-qa-lab-01",
                "--bts-ip", BTS,
                "--cpe-ip", CPE,
                "--password", PW,
                "--bandwidths", "HT20,HT40,HT80",
                "--channels", "all",
                "--non-dfs-only",
                "--link-wait-s", "180",
                "--link-stats-wait-s", "90",
                "--output-dir", "reports/artifacts",
            ]
        )
    finally:
        _close_jump()


if __name__ == "__main__":
    raise SystemExit(main())

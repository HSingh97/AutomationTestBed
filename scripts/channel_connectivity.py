#!/usr/bin/env python3
"""Ping the CPE once for every channel of each bandwidth.

Order is bandwidth, then channel. The HT mode is applied with the first
channel of that bandwidth. Each later channel is only a channel change,
then an end-to-end ping from this host to the CPE.

Channel numbers come from the BTS ``/www/channels.json`` list for its country.
HT mode is ``advwireless.athN.htmode``. The live channel is
``advwireless.athN.channel``.

Example:
  python3 scripts/channel_connectivity.py \\
    --bts-ip 192.168.3.20 --cpe-ip 192.168.3.21 \\
    --password '***' --bandwidths HT20,HT40,HT80
"""

from __future__ import annotations

import argparse
import csv
import json
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from utils.flush_stdio import enable_flush

enable_flush()

from pages.commands import RootCommands
from traffic.dut_radio_config import cac_log_state, parse_running_htmode, run_ssh_command
from traffic.operating_rate_table import normalize_bandwidth, uci_htmode_matches, uci_htmode_value
from utils.bench_config import profile_for_stand
from utils.profile_manager import load_profile_bundle
from utils.channel_connectivity_report import (
    RF_VARIATION_LIMIT_DB,
    link_rate_check,
    rf_variation_report,
    write_channel_connectivity_report,
)
from utils.parsers import format_assoc_uptime, parse_iwconfig_active_channel

# UNII DFS centres (same window as DDRS campaign). Non-DFS = below 52 or >= 145.
DFS_CHANNELS = set(range(52, 145))


def next_channels(channels: list[int], current: int, count: int) -> list[int]:
    """Channels that follow ``current`` in the bandwidth list."""
    if count < 1:
        raise ValueError("channel count must be at least 1")
    try:
        index = channels.index(int(current))
    except ValueError as exc:
        raise ValueError(f"channel {current} is not in this bandwidth list") from exc
    selected = channels[index + 1 : index + 1 + count]
    if len(selected) < count:
        raise ValueError(
            f"only {len(selected)} channel(s) remain after {current}; asked for {count}"
        )
    return selected


def parse_channel_selection(raw: str, available: list[int]) -> list[int]:
    """Return the requested channels, or the full list when ``raw`` is blank or ``all``."""
    text = str(raw or "").strip()
    if not text or text.lower() == "all":
        return list(available)
    selected: list[int] = []
    for part in text.split(","):
        item = part.strip()
        if not item:
            continue
        if not item.isdigit():
            raise ValueError(f"channel must be a number, got {item}")
        number = int(item)
        if number not in selected:
            selected.append(number)
    if not selected:
        raise ValueError("channel list is empty")
    return selected


def filter_non_dfs_channels(channels: list[int]) -> list[int]:
    """Keep only non-DFS centres (skip 52–144)."""
    return [int(channel) for channel in channels if int(channel) not in DFS_CHANNELS]


def channels_for_bandwidth(catalog: dict, country: str, bandwidth: str) -> list[int]:
    """Return the GUI channel list for one country and bandwidth."""
    countries = catalog.get("val") if isinstance(catalog, dict) else None
    if not isinstance(countries, dict):
        raise ValueError("channels.json has no 'val' country map")
    table = countries.get(str(country))
    if not isinstance(table, dict):
        known = ", ".join(sorted(countries))
        raise ValueError(f"country {country} is not in channels.json (have {known})")
    key = uci_htmode_value(bandwidth)
    raw = table.get(key)
    if not isinstance(raw, list) or not raw:
        raise ValueError(f"no channels for {key} in country {country}")
    channels: list[int] = []
    for item in raw:
        number = int(str(item).strip())
        if number not in channels:
            channels.append(number)
    return channels


def parse_channels_json(raw: str) -> dict:
    text = str(raw or "")
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("channels.json payload was not valid JSON")
    return json.loads(text[start : end + 1])


def active_channel_number(iwconfig_text: str) -> int | None:
    text = str(iwconfig_text or "")
    if "Not-Associated" in text or "No such device" in text:
        return None
    parsed = parse_iwconfig_active_channel(text)
    if not parsed:
        return None
    head = str(parsed).split("(", 1)[0].strip()
    try:
        return int(head)
    except ValueError:
        return None


def ath_interface_state(iwconfig_text: str) -> dict[str, str]:
    """Whether ``iwconfig athN`` shows a live 802.11 interface (vs crash/disabled)."""
    text = str(iwconfig_text or "").strip()
    lower = text.lower()
    if not text:
        return {
            "ath_up": "no",
            "ath_state": "missing",
            "ath_detail": "empty iwconfig output",
        }
    if (
        "no such device" in lower
        or "no device" in lower
        or "device not found" in lower
        or "doesn't exist" in lower
        or "does not exist" in lower
    ):
        return {
            "ath_up": "no",
            "ath_state": "missing",
            "ath_detail": "No such device — ath interface disabled/crashed",
        }
    if "ieee 802.11" in lower:
        return {"ath_up": "yes", "ath_state": "up", "ath_detail": ""}
    first = text.splitlines()[0].strip()[:160]
    return {
        "ath_up": "no",
        "ath_state": "down",
        "ath_detail": first or "ath interface not up",
    }


def apply_commands(radio_idx: int, bandwidth: str | None, channel: int) -> str:
    """One ucidyn apply. Bandwidth is included only when the width changes."""
    commands: list[str] = []
    if bandwidth is not None:
        commands.append(
            f"ucidyn set advwireless.ath{radio_idx}.htmode {uci_htmode_value(bandwidth)}"
        )
    commands.append(f"ucidyn set advwireless.ath{radio_idx}.channel {int(channel)}")
    commands.append("ucidyn apply")
    commands.append("echo APPLY_DONE")
    return " && ".join(commands)


def _firmware(args: argparse.Namespace, ip: str) -> str:
    try:
        raw = run_ssh_command(ip, args.user, args.password, "cat /etc/version", timeout_s=20)
    except RuntimeError:
        return "—"
    lines = [line.strip() for line in raw.splitlines() if line.strip() and not line.strip().startswith("cat ")]
    return lines[-1] if lines else "—"


def _last_event_line(args: argparse.Namespace) -> str:
    try:
        text = run_ssh_command(
            args.bts_ip,
            args.user,
            args.password,
            "tail -n 1 /tmp/kwn-wifi1-events.log 2>/dev/null",
            timeout_s=20,
        )
    except RuntimeError:
        return ""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1] if lines else ""


def _link_since(args: argparse.Namespace, marker: str, *, width_change: bool) -> tuple[str, str, str]:
    """Return link_drop, note, and dfs flag from the wifi event log after marker."""
    try:
        text = run_ssh_command(
            args.bts_ip,
            args.user,
            args.password,
            "tail -n 40 /tmp/kwn-wifi1-events.log 2>/dev/null",
            timeout_s=20,
        )
    except RuntimeError:
        return "unknown", "", "no"
    if marker and marker in text:
        text = text.split(marker, 1)[-1]
    dfs = "yes" if "DFS CAC started" in text else "no"
    if dfs == "yes":
        return "expected", "DFS CAC", dfs
    if "terminated link" in text:
        if width_change:
            return "expected", "width change", dfs
        reason = ""
        for line in text.splitlines():
            if "terminated link" in line and "Reason:" in line:
                reason = line.rsplit("Reason:", 1)[-1].strip()
        return "dropped", reason or "link terminated", dfs
    return "seamless", "", dfs


def _ping_once(host: str, *, count: int, wait_s: int) -> tuple[bool, str]:
    command = ["ping", "-c", str(count), "-W", str(wait_s), host]
    try:
        completed = subprocess.run(
            command,
            check=False,
            capture_output=True,
            text=True,
            timeout=count * (wait_s + 2) + 5,
        )
    except subprocess.TimeoutExpired:
        return False, "ping timed out"
    text = (completed.stdout or "") + (completed.stderr or "")
    # Avoid matching the trailing "0% packet loss" inside "100% packet loss".
    ok = completed.returncode == 0 and (
        ", 0% packet loss" in text or " 0% packet loss" in text
    ) and "100% packet loss" not in text
    summary = ""
    for line in text.splitlines():
        if "packet loss" in line or "min/avg/max" in line:
            summary = line.strip()
            break
    if summary:
        return ok, summary
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return ok, lines[-1] if lines else "ping failed"


def _radio_matches(radio: dict[str, str], bandwidth: str, channel: int) -> bool:
    """Configured GUI htmode and the live channel. cfg80211tool follows a different key."""
    return (
        uci_htmode_matches(bandwidth, radio["htmode"])
        and radio["channel"] == str(channel)
        and radio["active"] == str(channel)
    )


# CAC on this radio is about a minute (the log shows ~62s). The link timer
# starts only after that ends, so a DFS channel gets the full link wait.
CAC_LIMIT_S = 90.0
CAC_DISCOVER_S = 15.0


def link_wait_phase(log_after_apply: str, channel: int, elapsed_s: float) -> str:
    """``cac`` while DFS CAC is still part of this channel change, else ``link``.

    The link timer must not run during CAC. A channel with no CAC line after
    ``CAC_DISCOVER_S`` is not DFS, and its link timer starts then.
    """
    state = cac_log_state(log_after_apply, channel)
    if state == "done":
        return "link"
    if state == "running":
        return "link" if elapsed_s >= CAC_LIMIT_S else "cac"
    if elapsed_s >= CAC_DISCOVER_S:
        return "link"
    return "cac"


def _events_after(args: argparse.Namespace, marker: str) -> str:
    try:
        text = run_ssh_command(
            args.bts_ip,
            args.user,
            args.password,
            "tail -n 80 /tmp/kwn-wifi1-events.log 2>/dev/null",
            timeout_s=20,
        )
    except RuntimeError:
        return ""
    if marker and marker in text:
        text = text.split(marker, 1)[-1]
    return text


def _wait_for_cac(args: argparse.Namespace, *, bandwidth: str, channel: int, marker: str) -> None:
    """Hold the link timer until DFS CAC ends. Non-DFS channels return after a short look."""
    started = time.monotonic()
    announced = False
    last_print = 0.0
    while True:
        elapsed = time.monotonic() - started
        log = _events_after(args, marker)
        state = cac_log_state(log, channel)
        if link_wait_phase(log, channel, elapsed) == "link":
            if state == "done":
                print(
                    f"[{bandwidth} ch {channel}] DFS CAC finished after {elapsed:.0f}s. "
                    f"Link wait {args.link_wait_s:.0f}s starts now"
                )
            elif state == "running":
                print(
                    f"[{bandwidth} ch {channel}] DFS CAC still running after {CAC_LIMIT_S:.0f}s. "
                    f"Link wait {args.link_wait_s:.0f}s starts now"
                )
            else:
                print(
                    f"[{bandwidth} ch {channel}] no DFS CAC. "
                    f"Link wait {args.link_wait_s:.0f}s starts now"
                )
            return
        now = time.monotonic()
        if state == "running" and (not announced or now - last_print >= 30):
            print(
                f"[{bandwidth} ch {channel}] DFS CAC in progress ({elapsed:.0f}s). "
                f"Link wait of {args.link_wait_s:.0f}s starts after CAC"
            )
            announced = True
            last_print = now
        time.sleep(5)


def _wait_for_link(
    args: argparse.Namespace,
    *,
    bandwidth: str,
    channel: int,
    marker: str,
) -> tuple[dict[str, str], bool, str, bool, dict[str, str]]:
    """Wait out DFS CAC, then CPE ping, then real sua1 SNR/noise before finishing.

    Returns ``(radio, ping_ok, ping_detail, config_ok, link)``.
    ``link`` is only marked ready when SNR/noise are non-zero (never report 0 as PASS).
    """
    _wait_for_cac(args, bandwidth=bandwidth, channel=channel, marker=marker)
    deadline = time.monotonic() + args.link_wait_s
    radio = {
        "htmode": "",
        "channel": "",
        "running": "",
        "active": "",
        "mode_raw": "",
        "iwconfig": "",
        "ath_up": "no",
        "ath_state": "missing",
        "ath_detail": "",
    }
    ping_detail = "no reply"
    ping_ok = False
    config_ok = False
    link: dict[str, str] = {}
    last_note = ""
    last_print = 0.0
    while time.monotonic() < deadline:
        radio = read_radio(args.bts_ip, args.user, args.password, args.radio_index)
        if radio.get("ath_up") != "yes":
            detail = radio.get("ath_detail") or radio.get("ath_state") or "ath down"
            print(
                f"[{bandwidth} ch {channel}] PROBLEM ath{args.radio_index} "
                f"{radio.get('ath_state') or 'down'}: {detail}"
            )
            return radio, False, f"ath{args.radio_index} {detail}", False, {}
        config_ok = _radio_matches(radio, bandwidth, channel)
        note = (
            f"uci={radio['htmode'] or '-'}/{radio['channel'] or '-'} "
            f"active={radio['active'] or '-'} "
            f"ath={radio.get('ath_state') or '-'} "
            f"config={'yes' if config_ok else 'no'}"
        )
        now = time.monotonic()
        if note != last_note or now - last_print >= 30:
            remaining = max(0, int(deadline - now))
            print(f"[{bandwidth} ch {channel}] waiting  {note}  {remaining}s left")
            last_note = note
            last_print = now
        if not config_ok:
            time.sleep(5)
            continue
        try:
            ping_ok, ping_detail = _ping_once(args.cpe_ip, count=args.ping_count, wait_s=2)
        except Exception as exc:  # noqa: BLE001 — keep sweep alive if ping helper fails
            ping_ok, ping_detail = False, f"ping error: {exc}"
        if not ping_ok:
            print(f"[{bandwidth} ch {channel}] config is up, ping still down  {ping_detail}")
            time.sleep(5)
            continue
        # Ping is up — do not finish until sua1 SNR/noise are real.
        try:
            link = read_link_detail(args.bts_ip, args.user, args.password, args.radio_index)
        except (RuntimeError, subprocess.TimeoutExpired):
            link = {}
        if link_detail_ready(link):
            print(
                f"[{bandwidth} ch {channel}] link up + stats ready  "
                f"snr L {link.get('local_snr_a1') or '-'}/{link.get('local_snr_a2') or '-'} "
                f"rssi L {link.get('local_rssi_a1') or '-'}/{link.get('local_rssi_a2') or '-'}"
            )
            return radio, True, ping_detail, True, link
        remaining = max(0, int(deadline - time.monotonic()))
        print(
            f"[{bandwidth} ch {channel}] ping up, waiting for SNR/noise "
            f"(not capturing zeros)  {remaining}s left"
        )
        time.sleep(3)
    if not config_ok:
        radio = read_radio(args.bts_ip, args.user, args.password, args.radio_index)
        config_ok = _radio_matches(radio, bandwidth, channel)
    try:
        ping_ok, ping_detail = _ping_once(args.cpe_ip, count=args.ping_count, wait_s=2)
    except Exception as exc:  # noqa: BLE001
        ping_ok, ping_detail = False, f"ping error: {exc}"
    # One last stats poll after deadline; still never invent zeros as success.
    extra = float(getattr(args, "link_stats_wait_s", 90.0) or 90.0)
    if ping_ok and config_ok:
        link, stats_ok = wait_for_link_detail(
            args, bandwidth=bandwidth, channel=channel, wait_s=extra
        )
        if not stats_ok:
            print(
                f"[{bandwidth} ch {channel}] ping up but link stats never populated "
                f"— not marking PASS with empty/zero SNR"
            )
            return radio, True, ping_detail, True, link
        return radio, True, ping_detail, True, link
    return radio, ping_ok, ping_detail, config_ok, link


def _uci(ip: str, user: str, password: str, key: str) -> str:
    try:
        raw = run_ssh_command(ip, user, password, f"uci -q get {key}", timeout_s=20)
    except RuntimeError:
        return ""
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    return lines[-1] if lines else ""


_LINK_FIELDS = (
    "l_snra1",
    "l_snra2",
    "r_snra1",
    "r_snra2",
    "l_noise",
    "r_noise",
    "tx_rate",
    "rx_rate",
    "ip",
    "ipv6",
    "assoc_time",
    "opmode",
    "r_opmode",
    "r_channel",
    "channel",
)


def _mode_token(raw: str) -> str:
    text = (raw or "").replace("\t", " ").strip()
    if ":" in text:
        text = text.split(":")[-1].strip()
    token = text.split()[-1] if text else ""
    if token.lower() in {"", "-", "none"}:
        return ""
    return token


def _clock(seconds: str) -> str:
    try:
        total = int(float(str(seconds).strip()))
    except (TypeError, ValueError):
        return ""
    hours, rem = divmod(max(0, total), 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}h {minutes}m {secs}s"
    if minutes:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


def _clean_field(value: str) -> str:
    text = (value or "").strip()
    if text.lower() in {"", "-", "—", "none"}:
        return ""
    return text


def _zero_as_empty(value: str) -> str:
    """Sysfs often returns 0 before the SU is associated — treat that as missing."""
    text = _clean_field(value)
    if text in {"0", "0.0"}:
        return ""
    return text


def _noise_sysfs_to_dbm(raw: str) -> str:
    """Match LuCI: raw sysfs noise > 50 becomes noise - 200 (e.g. 107 → -93).

    Returns the numeric dBm only; the report header carries the unit.
    """
    text = _zero_as_empty(raw)
    if not text:
        return ""
    try:
        value = int(float(text))
    except ValueError:
        return ""
    dbm = value - 200 if value > 50 else value
    return str(dbm)


def _rssi_from_snr_noise(snr: str, noise_dbm: str) -> str:
    """Same as GUI: RSSI_dBm = SNR_dB + noise_dBm. Numeric only; unit is in the header."""
    snr_text = _zero_as_empty(snr)
    noise_text = _zero_as_empty(noise_dbm).replace("dBm", "").strip()
    if not snr_text or not noise_text:
        return ""
    try:
        return str(int(float(snr_text)) + int(float(noise_text)))
    except ValueError:
        return ""


def link_detail_ready(link: dict[str, str]) -> bool:
    """True when sua1 has real RF stats (not pre-assoc zeros)."""
    snr_ok = any(
        _zero_as_empty(link.get(key, ""))
        for key in ("local_snr_a1", "local_snr_a2", "remote_snr_a1", "remote_snr_a2")
    )
    noise_ok = any(
        _zero_as_empty(link.get(key, "")) for key in ("noise_local", "noise_remote")
    )
    return bool(snr_ok and noise_ok)


def read_link_detail(ip: str, user: str, password: str, radio_idx: int) -> dict[str, str]:
    """SNR, noise (dBm), derived RSSI, rate, and uptime from BTS sua1 link statistics."""
    names = " ".join(_LINK_FIELDS)
    # qa-lab / current DUT layout: /sys/class/kwn/sua1/statistics/<field>
    # (not wifi{N}/statistics/sua{N}/…). Always use sua1 for this lab CPE.
    command = (
        "base=/sys/class/kwn/sua1/statistics; "
        "echo UPTIME=$(cut -d. -f1 /proc/uptime 2>/dev/null); "
        f"echo MODE=$(cfg80211tool ath{int(radio_idx)} get_mode 2>/dev/null); "
        "echo SLOT=1; "
        f"for f in {names}; do "
        'echo "$f=$(cat $base/$f 2>/dev/null || echo -)"; '
        "done"
    )
    try:
        raw = run_ssh_command(ip, user, password, command, timeout_s=20)
    except (RuntimeError, subprocess.TimeoutExpired):
        return {}
    found: dict[str, str] = {}
    for line in raw.splitlines():
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        found[key.strip()] = _clean_field(value)
    remote_ip = found.get("ip") or ""
    if not remote_ip or remote_ip == "0.0.0.0":
        remote_ip = found.get("ipv6") or ""
    local_snr_a1 = _zero_as_empty(found.get("l_snra1", ""))
    local_snr_a2 = _zero_as_empty(found.get("l_snra2", ""))
    remote_snr_a1 = _zero_as_empty(found.get("r_snra1", ""))
    remote_snr_a2 = _zero_as_empty(found.get("r_snra2", ""))
    noise_local = _noise_sysfs_to_dbm(found.get("l_noise", ""))
    noise_remote = _noise_sysfs_to_dbm(found.get("r_noise", ""))
    return {
        "local_snr_a1": local_snr_a1,
        "local_snr_a2": local_snr_a2,
        "remote_snr_a1": remote_snr_a1,
        "remote_snr_a2": remote_snr_a2,
        "noise_local": noise_local,
        "noise_remote": noise_remote,
        "local_rssi_a1": _rssi_from_snr_noise(local_snr_a1, noise_local),
        "local_rssi_a2": _rssi_from_snr_noise(local_snr_a2, noise_local),
        "remote_rssi_a1": _rssi_from_snr_noise(remote_snr_a1, noise_remote),
        "remote_rssi_a2": _rssi_from_snr_noise(remote_snr_a2, noise_remote),
        "tx_rate": _zero_as_empty(found.get("tx_rate", "")),
        "rx_rate": _zero_as_empty(found.get("rx_rate", "")),
        "remote_ip": remote_ip if remote_ip != "::" else "",
        "link_uptime": format_assoc_uptime(found.get("assoc_time", "")),
        "device_uptime": _clock(found.get("UPTIME", "")),
        "active_remote": found.get("r_channel") or found.get("channel") or "",
        "ht_active_local": _mode_token(found.get("MODE", "")),
        "ht_active_remote": _mode_token(found.get("r_opmode", "")),
    }


def wait_for_link_detail(
    args: argparse.Namespace,
    *,
    bandwidth: str,
    channel: int,
    wait_s: float | None = None,
) -> tuple[dict[str, str], bool]:
    """Poll sua1 until SNR/noise are real, or the wait budget expires."""
    budget = float(wait_s if wait_s is not None else getattr(args, "link_stats_wait_s", 90.0))
    deadline = time.monotonic() + max(5.0, budget)
    link: dict[str, str] = {}
    last_print = 0.0
    while time.monotonic() < deadline:
        try:
            link = read_link_detail(args.bts_ip, args.user, args.password, args.radio_index)
        except (RuntimeError, subprocess.TimeoutExpired):
            link = {}
        if link_detail_ready(link):
            print(
                f"[{bandwidth} ch {channel}] link stats ready  "
                f"snr L {link.get('local_snr_a1') or '-'}/{link.get('local_snr_a2') or '-'} "
                f"R {link.get('remote_snr_a1') or '-'}/{link.get('remote_snr_a2') or '-'} "
                f"rssi L {link.get('local_rssi_a1') or '-'}/{link.get('local_rssi_a2') or '-'}"
            )
            return link, True
        now = time.monotonic()
        if now - last_print >= 15:
            remaining = max(0, int(deadline - now))
            print(
                f"[{bandwidth} ch {channel}] waiting for link stats "
                f"(snr/noise still empty)  {remaining}s left"
            )
            last_print = now
        time.sleep(3)
    return link, False


def read_remote_air(ip: str, user: str, password: str, radio_idx: int) -> dict[str, str]:
    """Active channel and HT mode as the CPE itself is running them."""
    command = (
        f"echo MODE=$(cfg80211tool ath{int(radio_idx)} get_mode 2>/dev/null); "
        f"iwconfig ath{int(radio_idx)} 2>/dev/null"
    )
    try:
        raw = run_ssh_command(ip, user, password, command, timeout_s=15)
    except RuntimeError:
        return {}
    mode = ""
    for line in raw.splitlines():
        if line.startswith("MODE="):
            mode = _mode_token(line.split("=", 1)[1])
            break
    active = active_channel_number(raw)
    return {
        "ht_active_remote": mode,
        "active_remote": "" if active is None else str(active),
    }


def read_radio(ip: str, user: str, password: str, radio_idx: int) -> dict[str, str]:
    htmode = _uci(ip, user, password, f"advwireless.ath{radio_idx}.htmode")
    channel = _uci(ip, user, password, f"advwireless.ath{radio_idx}.channel")
    try:
        mode = run_ssh_command(ip, user, password, RootCommands.get_bandwidth(radio_idx), timeout_s=20)
    except (RuntimeError, subprocess.TimeoutExpired) as exc:
        mode = str(exc)
    try:
        iwconfig = run_ssh_command(ip, user, password, f"iwconfig ath{radio_idx} 2>&1", timeout_s=20)
    except (RuntimeError, subprocess.TimeoutExpired) as exc:
        iwconfig = str(exc)
    running = parse_running_htmode(mode) or ""
    active = active_channel_number(iwconfig)
    ath = ath_interface_state(iwconfig)
    return {
        "htmode": htmode,
        "channel": channel,
        "running": running,
        "active": "" if active is None else str(active),
        "mode_raw": mode.replace("\n", " ").strip(),
        "iwconfig": iwconfig.strip(),
        "ath_up": ath["ath_up"],
        "ath_state": ath["ath_state"],
        "ath_detail": ath["ath_detail"],
    }


def _resolve_lab_endpoints(args: argparse.Namespace) -> None:
    """Fill password and IPs from the stand profile. Explicit CLI values stay."""
    profile_name = str(args.profile or "").strip()
    if not profile_name and str(args.stand or "").strip():
        profile_name = profile_for_stand(args.stand)
    if not profile_name:
        missing = [
            name
            for name, value in (
                ("--password", args.password),
                ("--bts-ip", args.bts_ip),
                ("--cpe-ip", args.cpe_ip),
            )
            if not str(value or "").strip()
        ]
        if missing:
            raise RuntimeError(f"required when --stand is not set: {', '.join(missing)}")
        return
    bundle = load_profile_bundle(profile_name=profile_name)
    dut = bundle.active.get("dut") or {}
    if not str(args.password or "").strip():
        args.password = str(dut.get("password") or "")
    if not str(args.user or "").strip():
        args.user = str(dut.get("username") or "root")
    if not str(args.bts_ip or "").strip():
        args.bts_ip = str(dut.get("local_ip") or dut.get("ssh_host") or dut.get("local_ipv6") or "")
    if not str(args.cpe_ip or "").strip():
        remotes = dut.get("remote_ips") or dut.get("remote_ipv6s") or []
        args.cpe_ip = str(remotes[0]) if remotes else ""
    if not str(args.password or "").strip() or not str(args.bts_ip or "").strip() or not str(args.cpe_ip or "").strip():
        raise RuntimeError(f"profile {profile_name} is missing the DUT password or a BTS/CPE IP")


def run_sweep(args: argparse.Namespace) -> int:
    _resolve_lab_endpoints(args)
    catalog = parse_channels_json(
        run_ssh_command(
            args.bts_ip,
            args.user,
            args.password,
            "cat /www/channels.json",
            timeout_s=30,
        )
    )
    country = _uci(args.bts_ip, args.user, args.password, f"wireless.wifi{args.radio_index}.country")
    if args.country:
        country = args.country
    bandwidths = [normalize_bandwidth(item) for item in args.bandwidths.split(",") if item.strip()]
    start_after: int | None = None
    if args.next_channels:
        live_ht = _uci(
            args.bts_ip, args.user, args.password, f"advwireless.ath{args.radio_index}.htmode"
        )
        live_ch = _uci(
            args.bts_ip, args.user, args.password, f"advwireless.ath{args.radio_index}.channel"
        )
        if not live_ht or not live_ch:
            raise RuntimeError("could not read the current advwireless htmode and channel")
        bandwidths = [normalize_bandwidth(live_ht)]
        start_after = int(live_ch)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / f"channel_connectivity_{stamp}.csv"
    iwconfig_path = out_dir / f"channel_connectivity_{stamp}_iwconfig.log"
    fields = [
        "bandwidth",
        "channel",
        "htmode_uci",
        "channel_uci",
        "running_htmode",
        "active_channel",
        "ping_ok",
        "ping_detail",
        "config_ok",
        "link_drop",
        "link_note",
        "dfs",
        "note",
        "ath_up",
        "ath_state",
        "ath_detail",
        "local_rssi_a1",
        "local_rssi_a2",
        "remote_rssi_a1",
        "remote_rssi_a2",
        "noise_local",
        "noise_remote",
        "local_snr_a1",
        "local_snr_a2",
        "remote_snr_a1",
        "remote_snr_a2",
        "tx_rate",
        "rx_rate",
        "active_remote",
        "device_uptime",
        "remote_ip",
        "link_uptime",
        "ht_active_local",
        "ht_active_remote",
    ]
    rows: list[dict[str, str]] = []
    channels_by_bw: dict[str, list[int]] = {}
    print(
        f"BTS {args.bts_ip}  CPE {args.cpe_ip}  country {country}  "
        f"bandwidths {', '.join(bandwidths)}"
    )
    if getattr(args, "non_dfs_only", False):
        print("Channel filter: non-DFS only (skip 52–144)")
    print(f"Ping source is this host, destination {args.cpe_ip}")
    print(f"CSV {csv_path}")
    print(f"iwconfig log {iwconfig_path}")

    with csv_path.open("w", newline="") as handle, iwconfig_path.open("w") as iw_handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for bandwidth in bandwidths:
            planned = channels_for_bandwidth(catalog, country, bandwidth)
            channels_by_bw[bandwidth] = list(planned)
            if start_after is not None:
                channels = next_channels(planned, start_after, args.next_channels)
            else:
                channels = parse_channel_selection(args.channels, planned)
                for channel in channels:
                    if channel not in channels_by_bw[bandwidth]:
                        channels_by_bw[bandwidth].append(channel)
            if getattr(args, "non_dfs_only", False):
                before = len(channels)
                channels = filter_non_dfs_channels(channels)
                channels_by_bw[bandwidth] = filter_non_dfs_channels(channels_by_bw[bandwidth])
                print(
                    f"\n=== {bandwidth}  {len(channels)} non-DFS channels "
                    f"(skipped {before - len(channels)} DFS) ==="
                )
            else:
                print(f"\n=== {bandwidth}  {len(channels)} channels ===")
            if not channels:
                print(f"[{bandwidth}] no channels left after filter — skipping")
                continue
            for index, channel in enumerate(channels):
                set_bandwidth = bandwidth if index == 0 else None
                passed_n = sum(
                    1 for row in rows if row["config_ok"] == "yes" and row["ping_ok"] == "yes"
                )
                failed_n = len(rows) - passed_n
                print(
                    f"[{bandwidth} {index + 1}/{len(channels)}] ch {channel} starting  "
                    f"done {len(rows)}  passed {passed_n}  failed {failed_n}"
                )
                command = apply_commands(args.radio_index, set_bandwidth, channel)
                link_marker = _last_event_line(args)
                note = ""
                try:
                    run_ssh_command(
                        args.bts_ip,
                        args.user,
                        args.password,
                        command,
                        timeout_s=args.apply_timeout_s,
                    )
                except (RuntimeError, subprocess.TimeoutExpired) as exc:
                    note = f"apply failed: {exc}"
                    print(f"[{bandwidth} ch {channel}] {note}")
                # Immediate ath1 health check after apply (crash often shows here).
                link: dict[str, str] = {}
                post_apply = read_radio(args.bts_ip, args.user, args.password, args.radio_index)
                if post_apply.get("ath_up") != "yes":
                    radio = post_apply
                    ping_ok, ping_detail, config_ok = (
                        False,
                        f"ath{args.radio_index} {post_apply.get('ath_detail') or 'down'}",
                        False,
                    )
                    print(
                        f"[{bandwidth} ch {channel}] PROBLEM ath{args.radio_index} "
                        f"{post_apply.get('ath_state') or 'down'}: "
                        f"{post_apply.get('ath_detail') or 'interface missing'}"
                    )
                else:
                    radio, ping_ok, ping_detail, config_ok, link = _wait_for_link(
                        args,
                        bandwidth=bandwidth,
                        channel=channel,
                        marker=link_marker,
                    )
                # Final iwconfig athN snapshot for the report / crash highlight.
                final_ath = ath_interface_state(radio.get("iwconfig") or "")
                if not radio.get("ath_up"):
                    radio["ath_up"] = final_ath["ath_up"]
                    radio["ath_state"] = final_ath["ath_state"]
                    radio["ath_detail"] = final_ath["ath_detail"]
                if radio.get("ath_up") != "yes":
                    ping_ok = False
                    config_ok = False
                    if not ping_detail.startswith("ath"):
                        ping_detail = (
                            f"ath{args.radio_index} "
                            f"{radio.get('ath_detail') or radio.get('ath_state') or 'down'}"
                        )
                # Always ensure we attempted a final stats capture before finishing.
                if not link_detail_ready(link) and radio.get("ath_up") == "yes":
                    link, _ = wait_for_link_detail(
                        args,
                        bandwidth=bandwidth,
                        channel=channel,
                        wait_s=float(getattr(args, "link_stats_wait_s", 90.0) or 90.0),
                    )
                stats_ok = link_detail_ready(link)
                if ping_ok and not stats_ok:
                    note = (
                        (note + "; " if note else "")
                        + "ping up but SNR/noise never populated — not treating as PASS"
                    )
                link_drop, link_note, dfs = _link_since(
                    args, link_marker, width_change=set_bandwidth is not None
                )
                passed = (
                    config_ok
                    and ping_ok
                    and stats_ok
                    and radio.get("ath_up") == "yes"
                )
                if ping_ok and stats_ok:
                    try:
                        remote_air = read_remote_air(
                            args.cpe_ip, args.user, args.password, args.radio_index
                        )
                    except (RuntimeError, subprocess.TimeoutExpired):
                        remote_air = {}
                    if remote_air.get("active_remote"):
                        link["active_remote"] = remote_air["active_remote"]
                    if remote_air.get("ht_active_remote"):
                        link["ht_active_remote"] = remote_air["ht_active_remote"]
                if not link.get("ht_active_local"):
                    link["ht_active_local"] = _mode_token(radio.get("mode_raw") or "")
                if not link.get("remote_ip") and ping_ok:
                    link["remote_ip"] = args.cpe_ip
                row = {
                    "bandwidth": bandwidth,
                    "channel": str(channel),
                    "htmode_uci": radio["htmode"],
                    "channel_uci": radio["channel"],
                    "running_htmode": radio["running"],
                    "active_channel": radio["active"],
                    "ping_ok": "yes" if ping_ok else "no",
                    "ping_detail": ping_detail,
                    "config_ok": "yes" if config_ok else "no",
                    "link_drop": link_drop,
                    "link_note": link_note,
                    "dfs": dfs,
                    "note": note,
                    "ath_up": radio.get("ath_up") or final_ath["ath_up"],
                    "ath_state": radio.get("ath_state") or final_ath["ath_state"],
                    "ath_detail": radio.get("ath_detail") or final_ath["ath_detail"],
                    "local_rssi_a1": link.get("local_rssi_a1", ""),
                    "local_rssi_a2": link.get("local_rssi_a2", ""),
                    "remote_rssi_a1": link.get("remote_rssi_a1", ""),
                    "remote_rssi_a2": link.get("remote_rssi_a2", ""),
                    "noise_local": link.get("noise_local", ""),
                    "noise_remote": link.get("noise_remote", ""),
                    "local_snr_a1": link.get("local_snr_a1", ""),
                    "local_snr_a2": link.get("local_snr_a2", ""),
                    "remote_snr_a1": link.get("remote_snr_a1", ""),
                    "remote_snr_a2": link.get("remote_snr_a2", ""),
                    "tx_rate": link.get("tx_rate", ""),
                    "rx_rate": link.get("rx_rate", ""),
                    "active_remote": link.get("active_remote", ""),
                    "device_uptime": link.get("device_uptime", ""),
                    "remote_ip": link.get("remote_ip", ""),
                    "link_uptime": link.get("link_uptime", ""),
                    "ht_active_local": link.get("ht_active_local", ""),
                    "ht_active_remote": link.get("ht_active_remote", ""),
                }
                writer.writerow(row)
                row["iwconfig"] = (radio.get("iwconfig") or "").strip()
                rows.append(row)
                handle.flush()
                iw_handle.write(f"===== {bandwidth} channel {channel} =====\n")
                iw_handle.write(radio.get("iwconfig") or "(no iwconfig output)")
                iw_handle.write("\n\n")
                iw_handle.flush()
                rate = link_rate_check(row)
                if row["ath_up"] != "yes":
                    state = "ATH-DOWN"
                elif passed and rate["status"] == "mismatch":
                    state = "RATE"
                elif passed:
                    state = "PASS"
                elif ping_ok and not stats_ok:
                    state = "NO-STATS"
                else:
                    state = "FAIL"
                passed_n = sum(
                    1 for row in rows if row["config_ok"] == "yes" and row["ping_ok"] == "yes"
                )
                failed_n = len(rows) - passed_n
                print(
                    f"[{bandwidth} {index + 1}/{len(channels)}] ch {channel} {state} "
                    f"uci={radio['htmode']}/{radio['channel']} "
                    f"running={radio['running'] or radio['mode_raw']} "
                    f"active={radio['active'] or '-'}/{row['active_remote'] or '-'} "
                    f"ath={row['ath_state'] or '-'} "
                    f"ping={'up' if ping_ok else 'down'} "
                    f"rssi L {row['local_rssi_a1'] or '-'}/{row['local_rssi_a2'] or '-'} "
                    f"R {row['remote_rssi_a1'] or '-'}/{row['remote_rssi_a2'] or '-'} "
                    f"noise {row['noise_local'] or '-'}/{row['noise_remote'] or '-'} "
                    f"snr L {row['local_snr_a1'] or '-'}/{row['local_snr_a2'] or '-'} "
                    f"R {row['remote_snr_a1'] or '-'}/{row['remote_snr_a2'] or '-'} "
                    f"tx={row['tx_rate'] or rate['label']} rx={row['rx_rate'] or '-'} "
                    f"{rate['note']}  "
                    f"running total {passed_n} passed, {failed_n} failed"
                )

    passed_rows = [
        row for row in rows if row["config_ok"] == "yes" and row["ping_ok"] == "yes"
    ]
    _, rf_notes = rf_variation_report(rows)
    if rf_notes:
        print(
            f"\nRF VARIATION > {RF_VARIATION_LIMIT_DB:.0f} dB "
            "(unexpected in a conducted path when only channel changes):"
        )
        for note in rf_notes:
            print(f"  - {note}")
    else:
        print(
            f"\nRF variation within {RF_VARIATION_LIMIT_DB:.0f} dB across tested channels."
        )
    html_path = write_channel_connectivity_report(
        rows,
        out_dir / f"Channel_Connectivity_{stamp}_Grafana.html",
        bts_ip=args.bts_ip,
        cpe_ip=args.cpe_ip,
        country=country,
        channels_by_bw=channels_by_bw,
        executed_at=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        report_id=stamp,
        bts_fw=_firmware(args, args.bts_ip),
        cpe_fw=_firmware(args, args.cpe_ip),
    )
    print(
        f"\nDone {len(passed_rows)}/{len(rows)} passed  CSV {csv_path}\n"
        f"iwconfig log {iwconfig_path}\n"
        f"Grafana report {html_path}"
    )
    return 0 if rows and len(passed_rows) == len(rows) else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Bandwidth and channel ping sweep")
    parser.add_argument("--stand", default="", help="Lab bench id; supplies the DUT password and default IPs")
    parser.add_argument("--profile", default="", help="Profile name when --stand is not set")
    parser.add_argument("--bts-ip", default="", help="BTS management IP (overrides the stand profile)")
    parser.add_argument("--cpe-ip", default="", help="CPE management IP (overrides the stand profile)")
    parser.add_argument("--user", default="root")
    parser.add_argument("--password", default="", help="DUT password (overrides the stand profile)")
    parser.add_argument("--radio-index", type=int, default=1)
    parser.add_argument("--bandwidths", default="HT20,HT40,HT80")
    parser.add_argument(
        "--channels",
        default="all",
        help="Comma-separated channel numbers, or all",
    )
    parser.add_argument(
        "--non-dfs-only",
        action="store_true",
        help="Skip DFS centres 52–144 (faster sweep on non-DFS only)",
    )
    parser.add_argument(
        "--next-channels",
        type=int,
        default=0,
        help="Stay on the current advwireless bandwidth and test this many following channels",
    )
    parser.add_argument("--country", default="", help="Override wireless.wifiN.country")
    parser.add_argument(
        "--link-wait-s",
        type=float,
        default=180.0,
        help="Seconds to wait for the link after DFS CAC ends. Non-DFS channels use the same wait",
    )
    parser.add_argument(
        "--link-stats-wait-s",
        type=float,
        default=90.0,
        help="Extra seconds to wait for real sua1 SNR/noise after ping is up (never capture zeros)",
    )
    parser.add_argument("--apply-timeout-s", type=int, default=120)
    parser.add_argument("--ping-count", type=int, default=3)
    parser.add_argument(
        "--output-dir",
        default="reports/artifacts",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return run_sweep(args)
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

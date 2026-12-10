"""Channel-connectivity HTML report, using the throughput matrix theme."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from html import escape
from pathlib import Path

from traffic.operating_rate_table import lookup_spec, normalize_bandwidth
from utils.grafana_matrix_report import (
    _REPORT_CSS,
    _bw_chip,
    _bw_tone,
    _device_chip,
    _status_pill,
)
from utils.senao_branding import senao_logo_src

DFS_CHANNELS = set(range(100, 145))
_LOSS_RE = re.compile(r"(\d+(?:\.\d+)?)%\s+packet loss")
# Conducted lab: channel change alone should not move SNR/RSSI by more than this.
RF_VARIATION_LIMIT_DB = 6.0
_RF_METRIC_KEYS = (
    ("local_rssi_a1", "l_rssi_a1", "Local RSSI A1"),
    ("local_rssi_a2", "l_rssi_a2", "Local RSSI A2"),
    ("remote_rssi_a1", "r_rssi_a1", "Remote RSSI A1"),
    ("remote_rssi_a2", "r_rssi_a2", "Remote RSSI A2"),
    ("local_snr_a1", "l_snr_a1", "Local SNR A1"),
    ("local_snr_a2", "l_snr_a2", "Local SNR A2"),
    ("remote_snr_a1", "r_snr_a1", "Remote SNR A1"),
    ("remote_snr_a2", "r_snr_a2", "Remote SNR A2"),
)

_KEY_RE = re.compile(r"(Encryption key:)(\S+)", re.IGNORECASE)
_NUM_RE = re.compile(r"-?\d+(?:\.\d+)?")

_EXTRA_CSS = """
    .ov-card.tone-ok::before { background: #5fad87; }
    th.heat-mcs.dfs { color: var(--warn); }
    pre.iw-log {
      margin: 0;
      padding: 14px 16px;
      border-radius: 12px;
      border: 1px solid var(--line);
      background: #f7f9fc;
      color: #334155;
      font-family: ui-monospace, "Cascadia Code", "SF Mono", monospace;
      font-size: 12px;
      line-height: 1.5;
      white-space: pre-wrap;
      overflow: auto;
    }
    details.iw-entry {
      margin-top: 10px;
      border: 1px solid var(--line);
      border-radius: 12px;
      background: #fff;
    }
    details.iw-entry summary {
      cursor: pointer;
      padding: 12px 14px;
      font-size: 13px;
      font-weight: 600;
      color: var(--ink);
    }
    details.iw-entry pre.iw-log {
      margin: 0 12px 12px;
    }
    .cell-rate-note { margin-top: 8px; font-size: 13px; color: var(--warn); }
    .heat-warn { background: var(--warn-soft); border-color: var(--warn-line); color: var(--warn); }
    .heat-partial { background: #fff1f2; border-color: #fecdd3; color: #be123c; }
    .pill.partial { color: #be123c; background: #fff1f2; border: 1px solid #fecdd3; }
    .pill.ath-down {
      color: #7f1d1d;
      background: #fee2e2;
      border: 1px solid #f87171;
      font-weight: 700;
    }
    i.lg.partial { background: #be123c; }
    i.lg.ath-down { background: #b91c1c; }
    .heat-ath {
      background: #fee2e2;
      border-color: #f87171;
      color: #7f1d1d;
      font-weight: 700;
    }
    tr.row-ath-down > td {
      background: #fef2f2 !important;
    }
    .ath-down-banner {
      margin: 0 0 12px;
      padding: 12px 14px;
      border-radius: 12px;
      border: 1px solid #f87171;
      background: #fef2f2;
      color: #7f1d1d;
      font-size: 14px;
      line-height: 1.45;
    }
    .ath-down-banner strong { color: #450a0a; }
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
      font-size: 13px;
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
    table.data-table td.mono { font-size: 13px; }
    .pill { font-size: 12px; padding: 5px 11px; }
    table.link-grid {
      border-collapse: separate;
      border-spacing: 0;
      min-width: 1680px;
      width: max-content;
    }
    table.link-grid thead th {
      background: #16324f;
      color: #f8fafc;
      text-align: center;
      font-size: 11px;
      letter-spacing: 0.02em;
      text-transform: none;
      padding: 7px 6px;
      border: 1px solid #0f2744;
    }
    table.link-grid thead th.sub { background: #1e4468; font-weight: 600; }
    /* Override shared data-table td.mono { white-space: normal } so RF cells stay one line. */
    table.link-grid td,
    table.link-grid td.mono {
      text-align: center;
      white-space: nowrap !important;
      padding: 7px 6px;
      vertical-align: middle;
    }
    table.link-grid td.ch-cell {
      text-align: left;
      font-variant-numeric: tabular-nums;
    }
    table.link-grid td.ch-cell .ch-num { font-weight: 700; }
    table.link-grid td.ch-cell .ch-freq {
      margin-left: 6px;
      color: var(--muted);
      font-weight: 500;
      font-size: 12px;
    }
    table.link-grid td.rf-vary {
      background: #fff7ed;
      color: #c2410c;
      font-weight: 700;
      box-shadow: inset 0 0 0 1px #fdba74;
    }
    .rf-vary-banner {
      margin: 0 0 12px;
      padding: 12px 14px;
      border-radius: 12px;
      border: 1px solid #fdba74;
      background: #fff7ed;
      color: #9a3412;
      font-size: 14px;
      line-height: 1.45;
    }
    .rf-vary-banner strong { color: #7c2d12; }
    tr.bw-banner td {
      background: #f8fafc;
      text-align: left;
      font-weight: 650;
      color: #0f172a;
      padding: 10px 14px;
    }
    .banner-pass { color: #047857; }
    .banner-fail { color: #be123c; }
    .banner-warn { color: #b45309; }
"""


_BITRATE_RE = re.compile(
    r"Bit\s*Rate[:=]\s*([0-9]+(?:\.[0-9]+)?)\s*([GMK])?b/s",
    re.IGNORECASE,
)
# Dual MCS23 sheet rates. HT160 is the air rate iwconfig shows as about 2.402 Gb/s.
_MAX_LINK_MBPS = {
    "HT20": 286.0,
    "HT40": 573.0,
    "HT80": 1201.0,
    "HT160": 2402.0,
}


def iwconfig_bitrate_mbps(text: str) -> float | None:
    match = _BITRATE_RE.search(text or "")
    if not match:
        return None
    value = float(match.group(1))
    unit = (match.group(2) or "M").upper()
    if unit == "G":
        return value * 1000.0
    if unit == "K":
        return value / 1000.0
    return value


def max_link_rate_mbps(bandwidth: str) -> float | None:
    try:
        bw = normalize_bandwidth(bandwidth)
    except ValueError:
        return _MAX_LINK_MBPS.get(str(bandwidth or "").upper().replace("+", ""))
    return float(lookup_spec("MCS23", bw, spatial_streams=2)["operating_rate_mbps"])


def _rate_close(observed: float, expected: float) -> bool:
    return abs(observed - expected) <= max(25.0, expected * 0.08)


def inferred_link_bandwidth(mbps: float) -> str | None:
    best_bw = ""
    best_delta: float | None = None
    for bandwidth, expected in _MAX_LINK_MBPS.items():
        delta = abs(mbps - expected)
        if best_delta is None or delta < best_delta:
            best_bw = bandwidth
            best_delta = delta
    if best_bw and _rate_close(mbps, _MAX_LINK_MBPS[best_bw]):
        return best_bw
    return None


def link_rate_check(row: dict[str, str]) -> dict[str, str]:
    """Compare iwconfig Bit Rate with the max dual-stream rate for this bandwidth."""
    expected = max_link_rate_mbps(row.get("bandwidth") or "")
    observed = iwconfig_bitrate_mbps(row.get("iwconfig") or "")
    if expected is None or observed is None:
        return {"status": "unknown", "label": "—", "note": ""}
    expected_label = f"{expected:.0f} Mbps"
    observed_label = f"{observed:.0f} Mbps"
    if _rate_close(observed, expected):
        return {"status": "match", "label": observed_label, "note": f"max {expected_label}"}
    try:
        requested = normalize_bandwidth(row.get("bandwidth") or "")
    except ValueError:
        requested = ""
    wider = inferred_link_bandwidth(observed)
    note = f"iwconfig {observed_label}, {row.get('bandwidth')} max is {expected_label}"
    if wider and wider != requested:
        note += f". Rate matches {wider}"
    return {"status": "mismatch", "label": observed_label, "note": note}


def _passed(row: dict[str, str]) -> bool:
    return row.get("config_ok") == "yes" and row.get("ping_ok") == "yes"


_EVENT_TS = re.compile(r"^([A-Z][a-z]{2} [A-Z][a-z]{2} +\d+ \d{2}:\d{2}:\d{2} \d{4})")


def _event_stamp(line: str) -> datetime | None:
    match = _EVENT_TS.match(line)
    if not match:
        return None
    return datetime.strptime(re.sub(r"\s+", " ", match.group(1)), "%a %b %d %H:%M:%S %Y")


def _parse_link_events(text: str) -> list[dict]:
    """CAC and association lines from the BTS wifi event log."""
    events: list[dict] = []
    for line in text.splitlines():
        when = _event_stamp(line)
        if when is None:
            continue
        if "DFS CAC started on channel" in line:
            channel = int(re.search(r"channel (\d+)", line).group(1))
            events.append({"t": when, "kind": "cac-start", "channel": channel})
        elif "DFS CAC end on channel" in line:
            channel = int(re.search(r"channel (\d+)", line).group(1))
            events.append({"t": when, "kind": "cac-end", "channel": channel})
        elif "terminated link" in line:
            reason = line.rsplit("Reason:", 1)[-1].strip() if "Reason:" in line else ""
            events.append({"t": when, "kind": "down", "channel": None, "reason": reason})
        elif "established link" in line:
            events.append({"t": when, "kind": "up", "channel": None, "reason": ""})
    return events


def _link_label(kind: str) -> str:
    return {
        "expected": "Expected drop",
        "dropped": "Dropped",
        "seamless": "Seamless",
    }.get(kind, "—")


def annotate_link_drops(rows: list[dict[str, str]], event_text: str) -> set[int]:
    """Mark each tested row from the radio event log.

    A DFS channel runs CAC, so the link drop is expected. The first channel of a
    bandwidth applies the width, so that drop is expected too. Any other drop is
    an unexpected break on a channel that should have stayed up.
    """
    events = _parse_link_events(event_text)
    cac = [event for event in events if event["kind"] == "cac-start"]
    dfs_channels = {event["channel"] for event in cac}
    by_bw: dict[str, list[dict[str, str]]] = {}
    for row in rows:
        by_bw.setdefault(row["bandwidth"], []).append(row)
        row["dfs"] = "yes" if int(row["channel"]) in dfs_channels else "no"
        row["link_drop"] = "seamless"
        row["link_note"] = ""

    cursor = 0
    bandwidths = list(by_bw)
    passes: list[tuple[str, list[tuple[dict[str, str], dict]]]] = []
    for bandwidth in bandwidths:
        group = by_bw[bandwidth]
        matched: list[tuple[dict[str, str], dict]] = []
        for row in group:
            channel = int(row["channel"])
            if channel not in dfs_channels or cursor >= len(cac) or cac[cursor]["channel"] != channel:
                continue
            matched.append((row, cac[cursor]))
            row["link_drop"] = "expected"
            row["link_note"] = "DFS CAC"
            cursor += 1
        passes.append((bandwidth, matched))

    for index, (bandwidth, matched) in enumerate(passes):
        if not matched:
            continue
        group = by_bw[bandwidth]
        head = [row for row in group if int(row["channel"]) < int(matched[0][0]["channel"])]
        tail = [row for row in group if int(row["channel"]) > int(matched[-1][0]["channel"])]
        next_matched = passes[index + 1][1] if index + 1 < len(passes) else []
        next_start = next_matched[0][1]["t"] if next_matched else None
        if index == 0:
            opening = next(
                (event for event in events if event["kind"] == "down" and event["t"] < matched[0][1]["t"]),
                None,
            )
            if head:
                head[0]["link_drop"] = "expected"
                head[0]["link_note"] = "width change"
            if opening is not None:
                _mark_gap(head[1:], events, opening["t"], matched[0][1]["t"], width_change=False)
        else:
            previous_tail = [
                row
                for row in by_bw[passes[index - 1][0]]
                if int(row["channel"]) > int(passes[index - 1][1][-1][0]["channel"])
            ]
            gap_start = passes[index - 1][1][-1][1]["t"]
            gap_end = matched[0][1]["t"]
            boundary = _width_change_time(events, gap_start, gap_end)
            if boundary is None and previous_tail and head and gap_end > gap_start:
                share = len(previous_tail) / (len(previous_tail) + len(head))
                boundary = gap_start + (gap_end - gap_start) * share
            if boundary is not None:
                _mark_gap(previous_tail, events, gap_start, boundary, width_change=False)
                if head:
                    head[0]["link_drop"] = "expected"
                    head[0]["link_note"] = "width change"
                _mark_gap(head[1:], events, boundary, gap_end, width_change=False)
        for left, right in zip(matched, matched[1:]):
            if int(right[0]["channel"]) - int(left[0]["channel"]) <= 1:
                continue
            between = [
                row
                for row in group
                if int(left[0]["channel"]) < int(row["channel"]) < int(right[0]["channel"])
            ]
            _mark_gap(between, events, left[1]["t"], right[1]["t"], width_change=False)
        if next_start is None and tail:
            last_event = events[-1]["t"] if events else None
            _mark_gap(tail, events, matched[-1][1]["t"], last_event, width_change=False)
    return dfs_channels


def _width_change_time(events: list[dict], start: datetime, end: datetime) -> datetime | None:
    """The non-CAC link drop between two bandwidths is the width apply."""
    drops = [
        event
        for event in events
        if event["kind"] == "down"
        and start < event["t"] < end
        and event.get("reason") == "None"
        and not any(
            other["kind"] == "cac-start" and abs((other["t"] - event["t"]).total_seconds()) <= 2
            for other in events
        )
    ]
    if not drops:
        return None
    return drops[-1]["t"]


def _mark_gap(
    gap_rows: list[dict[str, str]],
    events: list[dict],
    start: datetime | None,
    end: datetime | None,
    *,
    width_change: bool,
) -> None:
    if not gap_rows or start is None or end is None or end <= start:
        return
    drops = [
        event
        for event in events
        if event["kind"] == "down" and start < event["t"] < end
        and not any(
            other["kind"] == "cac-start" and abs((other["t"] - event["t"]).total_seconds()) <= 2
            for other in events
        )
    ]
    span = (end - start).total_seconds()
    step = span / len(gap_rows)
    claimed: set[int] = set()
    for event in drops:
        slot = min(len(gap_rows) - 1, int((event["t"] - start).total_seconds() / step))
        # A drop a fraction before the boundary still belongs to the channel in progress.
        while slot in claimed and slot + 1 < len(gap_rows):
            slot += 1
        claimed.add(slot)
        row = gap_rows[slot]
        if width_change and slot == 0:
            row["link_drop"] = "expected"
            row["link_note"] = "width change"
        else:
            row["link_drop"] = "dropped"
            row["link_note"] = event.get("reason") or "link terminated"


def _row_status(row: dict[str, str]) -> str:
    """ath_down, fail, partial, rate, or pass.

    ``ath_down`` means ``iwconfig athN`` showed No such device / interface gone
    (driver crash or radio disabled) — treated as a hard problem.
    """
    if (row.get("ath_up") or "").strip().lower() in {"no", "0", "false"}:
        return "ath_down"
    if not _passed(row):
        return "fail"
    if row.get("link_drop") == "dropped":
        return "partial"
    if link_rate_check(row)["status"] == "mismatch":
        return "rate"
    return "pass"


def _frequency_ghz(channel: int) -> str:
    mhz = 5000 + int(channel) * 5
    return f"{mhz / 1000:.3f}".rstrip("0").rstrip(".")


def _loss_value(detail: str) -> float | None:
    match = _LOSS_RE.search(detail or "")
    if not match:
        return None
    return float(match.group(1))


def _loss_label(detail: str) -> str:
    value = _loss_value(detail)
    if value is None:
        return "—"
    if value == int(value):
        return f"{int(value)}%"
    return f"{value:.1f}%"


def _cell_key(bandwidth: str, channel: int) -> str:
    return f"{bandwidth}|{channel}"


def _raw(row: dict[str, str], key: str) -> str:
    value = (row.get(key) or "").strip()
    return "" if value in {"", "-", "—"} else value


def _or(*values: str, fallback: str = "—") -> str:
    for value in values:
        if value:
            return value
    return fallback


def _rf_number(raw: str) -> float | None:
    """Parse SNR / RSSI / noise display text into a float (ignores unit suffix).

    Bare ``0`` is treated as missing (stats often read zero during CAC / before assoc).
    """
    text = (raw or "").strip()
    if not text or text in {"-", "—", "0", "0.0"}:
        return None
    match = _NUM_RE.search(text.replace("dBm", " ").replace("dB", " "))
    if not match:
        return None
    try:
        value = float(match.group(0))
    except ValueError:
        return None
    if value == 0:
        return None
    return value


def rf_variation_report(
    rows: list[dict[str, str]],
    *,
    limit_db: float = RF_VARIATION_LIMIT_DB,
) -> tuple[dict[tuple[str, str], set[str]], list[str]]:
    """Flag RF cells that span more than ``limit_db`` across channels in one BW.

    Returns:
      flags: (bandwidth, channel) -> set of view keys to highlight (e.g. l_rssi_a1)
      notes: human-readable span warnings for the HTML callout
    """
    flags: dict[tuple[str, str], set[str]] = {}
    notes: list[str] = []
    by_bw: dict[str, list[dict[str, str]]] = {}
    for row in rows:
        by_bw.setdefault(str(row.get("bandwidth") or ""), []).append(row)

    for bandwidth, group in by_bw.items():
        if len(group) < 2:
            continue
        for row_key, view_key, label in _RF_METRIC_KEYS:
            samples: list[tuple[str, float]] = []
            for row in group:
                channel = str(row.get("channel") or "")
                value = _rf_number(row.get(row_key) or "")
                if value is None or not channel:
                    continue
                samples.append((channel, value))
            if len(samples) < 2:
                continue
            values = [item[1] for item in samples]
            span = max(values) - min(values)
            if span <= limit_db:
                continue
            notes.append(
                f"{bandwidth} {label}: span {span:.0f} dB across ch "
                f"{', '.join(ch for ch, _ in samples)} (limit {limit_db:.0f} dB)"
            )
            lo, hi = min(values), max(values)
            for channel, value in samples:
                # Highlight extremes that create the >limit spread.
                if value in {lo, hi} or abs(value - (lo + hi) / 2) > (limit_db / 2):
                    flags.setdefault((bandwidth, channel), set()).add(view_key)
    return flags, notes


def _rf_td(view_key: str, text: str, flagged: set[str]) -> str:
    cls = "mono rf-vary" if view_key in flagged else "mono"
    return f"<td class='{cls}'>{escape(text)}</td>"


def link_view(row: dict[str, str]) -> dict[str, str]:
    """Fields shown for one channel, in the radio link-statistics layout."""
    rate = link_rate_check(row)
    status = _row_status(row)
    result = {
        "ath_down": "ATH DOWN",
        "fail": "FAIL",
        "partial": "Partial",
        "rate": "Rate",
        "pass": "PASS",
    }[status]
    tx = _raw(row, "tx_rate")
    if not tx:
        tx = rate["label"] if rate["label"] != "—" else ""
    return {
        "bandwidth": row.get("bandwidth") or "—",
        "channel": str(row.get("channel") or "—"),
        "frequency": (
            f"{_frequency_ghz(int(row['channel']))} GHz" if str(row.get("channel") or "").isdigit() else "—"
        ),
        "result": result,
        "ath_up": _or(_raw(row, "ath_up")),
        "ath_state": _or(_raw(row, "ath_state")),
        "ath_detail": _or(_raw(row, "ath_detail")),
        "active_local": _or(_raw(row, "active_channel")),
        "active_remote": _or(_raw(row, "active_remote")),
        "device_uptime": _or(_raw(row, "device_uptime")),
        "remote_ip": _or(_raw(row, "remote_ip")),
        "link_uptime": _or(_raw(row, "link_uptime")),
        "l_rssi_a1": _or(_raw(row, "local_rssi_a1")),
        "l_rssi_a2": _or(_raw(row, "local_rssi_a2")),
        "r_rssi_a1": _or(_raw(row, "remote_rssi_a1")),
        "r_rssi_a2": _or(_raw(row, "remote_rssi_a2")),
        "noise_local": _or(_raw(row, "noise_local")),
        "noise_remote": _or(_raw(row, "noise_remote")),
        "l_snr_a1": _or(_raw(row, "local_snr_a1")),
        "l_snr_a2": _or(_raw(row, "local_snr_a2")),
        "r_snr_a1": _or(_raw(row, "remote_snr_a1")),
        "r_snr_a2": _or(_raw(row, "remote_snr_a2")),
        "tx": _or(tx),
        "rx": _or(_raw(row, "rx_rate")),
        "rate_note": rate["note"] if rate["status"] == "mismatch" else "",
        "ht_configured": _or(_raw(row, "htmode_uci")),
        "ht_active_local": _or(_raw(row, "ht_active_local"), _raw(row, "running_htmode")),
        "ht_active_remote": _or(_raw(row, "ht_active_remote")),
        "iwconfig": _public_iwconfig(row.get("iwconfig") or "") or "(no iwconfig output)",
    }


_LINK_COLSPAN = 23

_LINK_HEAD = """
            <tr>
              <th rowspan="2">Channel</th>
              <th rowspan="2">Status</th>
              <th rowspan="2">ath1</th>
              <th colspan="2">Active Channel</th>
              <th rowspan="2">Device Uptime</th>
              <th rowspan="2">Remote IP</th>
              <th rowspan="2">Link Uptime</th>
              <th colspan="2">Local RSSI (dBm)</th>
              <th colspan="2">Remote RSSI (dBm)</th>
              <th colspan="2">Noise Floor (dBm)</th>
              <th colspan="2">Local SNR (dB)</th>
              <th colspan="2">Remote SNR (dB)</th>
              <th colspan="2">Rate</th>
              <th colspan="3">HT Mode</th>
            </tr>
            <tr>
              <th class="sub">Local</th><th class="sub">Remote</th>
              <th class="sub">A1</th><th class="sub">A2</th>
              <th class="sub">A1</th><th class="sub">A2</th>
              <th class="sub">Local</th><th class="sub">Remote</th>
              <th class="sub">A1</th><th class="sub">A2</th>
              <th class="sub">A1</th><th class="sub">A2</th>
              <th class="sub">Tx</th><th class="sub">Rx</th>
              <th class="sub">Configured Local</th>
              <th class="sub">Active Local</th>
              <th class="sub">Active Remote</th>
            </tr>
"""


def _public_iwconfig(text: str) -> str:
    """Keep the iwconfig text and hide a configured encryption key."""
    raw = (text or "").strip()
    if not raw:
        return ""

    def _hide(match: re.Match[str]) -> str:
        value = match.group(2)
        if value.lower() in {"off", "on"}:
            return match.group(0)
        return f"{match.group(1)}[redacted]"

    return _KEY_RE.sub(_hide, raw)


def write_channel_connectivity_report(
    rows: list[dict[str, str]],
    path: Path,
    *,
    bts_ip: str,
    cpe_ip: str,
    country: str,
    channels_by_bw: dict[str, list[int]],
    executed_at: str | None = None,
    report_id: str | None = None,
    dfs_channels: set[int] | None = None,
    bts_fw: str = "",
    cpe_fw: str = "",
) -> Path:
    """Write a throughput-style HTML report. Untested channels stay empty."""
    when = executed_at or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    stamp = report_id or Path(path).stem
    bts_fw = (bts_fw or "—").strip() or "—"
    cpe_fw = (cpe_fw or "—").strip() or "—"
    logo = senao_logo_src()
    tested = len(rows)
    statuses = [_row_status(row) for row in rows]
    passed = sum(1 for status in statuses if status in {"pass", "rate"})
    failed = sum(1 for status in statuses if status in {"fail", "ath_down"})
    partial = sum(1 for status in statuses if status == "partial")
    rate_warn = sum(1 for status in statuses if status == "rate")
    ath_down_n = sum(1 for status in statuses if status == "ath_down")
    planned = sum(len(items) for items in channels_by_bw.values())
    rate_sub = (
        f"{rate_warn} linked at the wrong iwconfig rate"
        if rate_warn
        else "iwconfig rate matches the bandwidth"
    )
    if tested and failed == 0 and partial == 0 and rate_warn == 0:
        pass_cls = "ok"
    elif passed == 0 and partial == 0:
        pass_cls = "bad"
    else:
        pass_cls = "warn"
    dfs = set(DFS_CHANNELS if dfs_channels is None else dfs_channels)
    for row in rows:
        if row.get("dfs") == "yes":
            dfs.add(int(row["channel"]))
    by_key = {(row["bandwidth"], str(row["channel"])): row for row in rows}

    header_channels: list[int] = []
    seen: set[int] = set()
    for channels in channels_by_bw.values():
        for channel in channels:
            if channel not in seen:
                seen.add(channel)
                header_channels.append(channel)

    header_html = "".join(
        f"<th class='heat-mcs{' dfs' if channel in dfs else ''}' "
        f"title='{'DFS ' if channel in DFS_CHANNELS else ''}{_frequency_ghz(channel)} GHz'>"
        f"{channel}</th>"
        for channel in header_channels
    )

    rf_flags, rf_notes = rf_variation_report(rows)
    rf_banner = ""
    if rf_notes:
        rf_banner = (
            "<div class='rf-vary-banner'><strong>RF variation &gt; "
            f"{RF_VARIATION_LIMIT_DB:.0f} dB across channels</strong> "
            "(conducted path should stay stable when only the centre channel changes). "
            + "<br>".join(escape(note) for note in rf_notes)
            + "</div>"
        )
    ath_down_rows = [
        row for row in rows
        if (row.get("ath_up") or "").strip().lower() in {"no", "0", "false"}
    ]
    ath_banner = ""
    if ath_down_rows:
        bits = []
        for row in ath_down_rows[:12]:
            bits.append(
                f"{escape(row.get('bandwidth') or '')} ch {escape(str(row.get('channel') or ''))}: "
                f"{escape(row.get('ath_detail') or row.get('ath_state') or 'ath1 down')}"
            )
        extra = "" if len(ath_down_rows) <= 12 else f"<br>…and {len(ath_down_rows) - 12} more"
        ath_banner = (
            "<div class='ath-down-banner'><strong>ath1 interface missing/disabled</strong> "
            f"on {len(ath_down_rows)} channel(s) — likely radio crash or vap disabled. "
            "Checked each iteration with <code>iwconfig ath1</code>.<br>"
            + "<br>".join(bits)
            + extra
            + "</div>"
        )

    heat_rows: list[str] = []
    catalog: dict[str, dict] = {}
    for bandwidth, channels in channels_by_bw.items():
        present = set(channels)
        cells: list[str] = []
        for channel in header_channels:
            if channel not in present:
                cells.append("<td><span class='heat-cell heat-empty'>—</span></td>")
                continue
            row = by_key.get((bandwidth, str(channel)))
            if row is None:
                cells.append("<td><span class='heat-cell heat-empty'>—</span></td>")
                continue
            rate = link_rate_check(row)
            status = _row_status(row)
            result = {
                "ath_down": "ATH DOWN",
                "fail": "Fail",
                "partial": "Partial",
                "rate": "Rate",
                "pass": "Pass",
            }[status]
            heat = {
                "ath_down": "ath",
                "fail": "fail",
                "partial": "partial",
                "rate": "warn",
                "pass": "pass",
            }[status]
            key = _cell_key(bandwidth, channel)
            loss = _loss_label(row.get("ping_detail") or "")
            cell_text = {
                "warn": "✓",
                "partial": "Drop",
                "ath": "ath↓",
            }.get(heat, loss)
            title = (
                f"{bandwidth} {channel} · {_frequency_ghz(channel)} GHz · "
                f"{result} · {_link_label(row.get('link_drop') or '')} · "
                f"{row.get('ping_detail') or '—'}"
            )
            if row.get("ath_up") == "no":
                title += f" · ath1 {row.get('ath_detail') or row.get('ath_state') or 'down'}"
            if rate["note"]:
                title += f" · {rate['note']}"
            cells.append(
                f"<td><button type='button' class='heat-cell heat-{heat}' "
                f"data-key='{escape(key)}' title='{escape(title)}'>"
                f"<span class='heat-rx'>{escape(cell_text)}</span>"
                f"</button></td>"
            )
            view = link_view(row)
            catalog[key] = {
                "bandwidth": view["bandwidth"],
                "channel": view["channel"],
                "frequency": view["frequency"],
                "result": view["result"],
                "ath_up": view["ath_up"],
                "ath_state": view["ath_state"],
                "ath_detail": view["ath_detail"],
                "active_local": view["active_local"],
                "active_remote": view["active_remote"],
                "device_uptime": view["device_uptime"],
                "remote_ip": view["remote_ip"],
                "link_uptime": view["link_uptime"],
                "l_rssi_a1": view["l_rssi_a1"],
                "l_rssi_a2": view["l_rssi_a2"],
                "r_rssi_a1": view["r_rssi_a1"],
                "r_rssi_a2": view["r_rssi_a2"],
                "noise_local": view["noise_local"],
                "noise_remote": view["noise_remote"],
                "l_snr_a1": view["l_snr_a1"],
                "l_snr_a2": view["l_snr_a2"],
                "r_snr_a1": view["r_snr_a1"],
                "r_snr_a2": view["r_snr_a2"],
                "tx": view["tx"],
                "rx": view["rx"],
                "rate_note": view["rate_note"],
                "ht_configured": view["ht_configured"],
                "ht_active_local": view["ht_active_local"],
                "ht_active_remote": view["ht_active_remote"],
                "detail": row.get("ping_detail") or "—",
                "iwconfig": view["iwconfig"],
                "rf_flags": sorted(rf_flags.get((bandwidth, str(channel)), set())),
            }
        heat_rows.append(f"<tr><th class='heat-bw'>{escape(bandwidth)}</th>{''.join(cells)}</tr>")

    log_rows: list[str] = []
    previous = None
    for row in rows:
        bandwidth = row["bandwidth"]
        if bandwidth != previous:
            group = [item for item in rows if item["bandwidth"] == bandwidth]
            group_status = [_row_status(item) for item in group]
            if group_status and all(item == "pass" for item in group_status):
                banner, banner_cls = "PASS", "banner-pass"
            elif any(item == "ath_down" for item in group_status):
                banner, banner_cls = "ATH DOWN", "banner-fail"
            elif any(item == "fail" for item in group_status):
                banner, banner_cls = "FAIL", "banner-fail"
            else:
                banner, banner_cls = "CHECK", "banner-warn"
            log_rows.append(
                f"<tr class='bw-banner'><td colspan='{_LINK_COLSPAN}'>"
                f"Country: 5 GHz | Bandwidth: {escape(bandwidth)} | "
                f"Status: <span class='{banner_cls}'>{banner}</span>"
                f"</td></tr>"
            )
            previous = bandwidth
        channel = int(row["channel"])
        tone = _bw_tone(bandwidth)
        status = _row_status(row)
        if status == "ath_down":
            row_cls = "row-ath-down"
            pill = "<span class='pill ath-down'>ATH DOWN</span>"
        elif status == "fail":
            row_cls = "row-fail"
            pill = _status_pill("FAIL")
        elif status == "partial":
            row_cls = "row-skip"
            pill = "<span class='pill partial'>Partial</span>"
        elif status == "rate":
            row_cls = "row-skip"
            pill = "<span class='pill skip'>Rate</span>"
        else:
            row_cls = "row-pass"
            pill = _status_pill("PASS")
        view = link_view(row)
        flagged = rf_flags.get((bandwidth, str(channel)), set())
        note = f"<div class='cell-rate-note'>{escape(view['rate_note'])}</div>" if view["rate_note"] else ""
        ath_cls = "mono rf-vary" if status == "ath_down" else "mono"
        ath_text = view["ath_state"] if view["ath_state"] != "—" else ("up" if view["ath_up"] == "yes" else "down")
        freq = _frequency_ghz(channel)
        log_rows.append(
            f"<tr class='{row_cls} bw-tone-{tone}'>"
            f"<td class='mono ch-cell' title='{escape(freq)} GHz'>"
            f"<span class='ch-num'>{channel}</span>"
            f"<span class='ch-freq'>{escape(freq)}&nbsp;GHz</span></td>"
            f"<td>{pill}</td>"
            f"<td class='{ath_cls}' title='{escape(view['ath_detail'])}'>{escape(ath_text)}</td>"
            f"<td class='mono'>{escape(view['active_local'])}</td>"
            f"<td class='mono'>{escape(view['active_remote'])}</td>"
            f"<td>{escape(view['device_uptime'])}</td>"
            f"<td class='mono'>{escape(view['remote_ip'])}</td>"
            f"<td class='mono'>{escape(view['link_uptime'])}</td>"
            f"{_rf_td('l_rssi_a1', view['l_rssi_a1'], flagged)}"
            f"{_rf_td('l_rssi_a2', view['l_rssi_a2'], flagged)}"
            f"{_rf_td('r_rssi_a1', view['r_rssi_a1'], flagged)}"
            f"{_rf_td('r_rssi_a2', view['r_rssi_a2'], flagged)}"
            f"<td class='mono'>{escape(view['noise_local'])}</td>"
            f"<td class='mono'>{escape(view['noise_remote'])}</td>"
            f"{_rf_td('l_snr_a1', view['l_snr_a1'], flagged)}"
            f"{_rf_td('l_snr_a2', view['l_snr_a2'], flagged)}"
            f"{_rf_td('r_snr_a1', view['r_snr_a1'], flagged)}"
            f"{_rf_td('r_snr_a2', view['r_snr_a2'], flagged)}"
            f"<td class='mono'>{escape(view['tx'])}{note}</td>"
            f"<td class='mono'>{escape(view['rx'])}</td>"
            f"<td>{escape(view['ht_configured'])}</td>"
            f"<td class='mono'>{escape(view['ht_active_local'])}</td>"
            f"<td class='mono'>{escape(view['ht_active_remote'])}</td>"
            "</tr>"
        )

    default_key = next(iter(catalog), "")
    first = catalog.get(default_key, {})

    page = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width, initial-scale=1"/>
  <title>UBR Channel Connectivity #{escape(stamp)}</title>
  <link rel="preconnect" href="https://fonts.googleapis.com"/>
  <link href="https://fonts.googleapis.com/css2?family=Figtree:wght@400;500;600;700&family=Fraunces:opsz,wght@9..144,500;9..144,600&display=swap" rel="stylesheet"/>
  <style>
"""
    page += _REPORT_CSS
    page += _EXTRA_CSS
    page += f"""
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
              <div class="hero-eyebrow">Channel connectivity report</div>
              <h1>Channel Connectivity</h1>
            </div>
          </div>
          <div class="hero-meta">
            <span class="meta-chip">country {escape(country)}</span>
            <span class="meta-chip">BTS {escape(bts_ip)}</span>
            <span class="meta-chip">BTS FW {escape(bts_fw)}</span>
            <span class="meta-chip">SU {escape(cpe_ip)}</span>
            <span class="meta-chip">SU FW {escape(cpe_fw)}</span>
          </div>
        </div>
        <div class="hero-status">
          <div class="hero-badge {pass_cls}">{passed}/{tested} passed</div>
          <div class="hero-time">{escape(when)}</div>
        </div>
      </div>
      <div class="overview-strip">
        <article class="ov-card tone-{pass_cls}">
          <div class="ov-label">Result</div>
          <div class="ov-value">{passed}<span>/{tested}</span></div>
          <div class="ov-sub">{partial} unexpected link drop{'s' if partial != 1 else ''} · {rate_sub}</div>
        </article>
        <article class="ov-card">
          <div class="ov-label">Failed</div>
          <div class="ov-value">{failed}<span>ch</span></div>
          <div class="ov-sub">{ath_down_n} ath1 down · rest ping/config fail</div>
        </article>
        <article class="ov-card">
          <div class="ov-label">Plan</div>
          <div class="ov-value">{planned}<span>ch</span></div>
          <div class="ov-sub">{tested} tested · {planned - tested} not run</div>
        </article>
      </div>
    </div>
  </header>

  <main class="grid">
    <section class="panel span-12">
      <div class="panel-head">
        <div>
          <h2>Testbed summary</h2>
          <p class="panel-desc">Firmware is the live /etc/version on each radio.</p>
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
              <td class="mono">{escape(bts_ip)}</td>
              <td><span class="fw-pill">{escape(bts_fw)}</span></td>
            </tr>
            <tr>
              <td><strong>{_device_chip("SU1")}</strong></td>
              <td>Station</td>
              <td class="mono">{escape(cpe_ip)}</td>
              <td><span class="fw-pill">{escape(cpe_fw)}</span></td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <section class="panel span-12">
      <div class="panel-head">
        <div>
          <h2>Coverage matrix</h2>
          <p class="panel-desc">Amber column headers are DFS, where a link drop is expected. A rose cell is partial: the ping returned, but the link dropped on a channel that should have stayed up. Yellow is a link-rate mismatch.</p>
        </div>
      </div>
      <div class="table-scroll heat-scroll" id="coverageMatrix">
        <table class="heat-table">
          <thead>
            <tr><th class="heat-corner">BW \\ Channel</th>{header_html}</tr>
          </thead>
          <tbody>
            {''.join(heat_rows)}
          </tbody>
        </table>
      </div>
      <div class="cov-legend">
        <span><i class="lg pass"></i> Pass</span>
        <span><i class="lg skip"></i> Link rate</span>
        <span><i class="lg fail"></i> Fail</span>
        <span><i class="lg ath-down"></i> ath1 down</span>
        <span><i class="lg partial"></i> Link drop</span>
        <span><i class="lg empty"></i> Not tested</span>
        <span class="legend-note">ath↓ = iwconfig ath1 missing/disabled · Rose Drop = link broke on a non-DFS channel · DFS CAC drop is expected · click a cell for the link result</span>
      </div>
    </section>

    <section class="panel span-12" id="chartSection">
      <div class="panel-head">
        <div>
          <h2>Selected channel</h2>
          <p class="panel-desc" id="seriesMeta">{escape(first.get("bandwidth", "—"))} {escape(first.get("channel", ""))} · {escape(first.get("detail", "Click a heatmap cell."))}</p>
        </div>
      </div>
      <div class="table-scroll">
        <table class="data-table link-grid">
          <thead>
{_LINK_HEAD}
          </thead>
          <tbody id="cellDetail">
            <tr>
              <td id="dCh" class="mono ch-cell"><span class="ch-num">{escape(first.get("channel", "—"))}</span><span class="ch-freq">{escape(first.get("frequency", "—"))}</span></td>
              <td id="dResult">{escape(first.get("result", "—"))}</td>
              <td id="dAth" class="mono">{escape(first.get("ath_state", "—"))}</td>
              <td id="dActL" class="mono">{escape(first.get("active_local", "—"))}</td>
              <td id="dActR" class="mono">{escape(first.get("active_remote", "—"))}</td>
              <td id="dUp">{escape(first.get("device_uptime", "—"))}</td>
              <td id="dIp" class="mono">{escape(first.get("remote_ip", "—"))}</td>
              <td id="dLinkUp" class="mono">{escape(first.get("link_uptime", "—"))}</td>
              <td id="dRssiLa1" class="mono">{escape(first.get("l_rssi_a1", "—"))}</td>
              <td id="dRssiLa2" class="mono">{escape(first.get("l_rssi_a2", "—"))}</td>
              <td id="dRssiRa1" class="mono">{escape(first.get("r_rssi_a1", "—"))}</td>
              <td id="dRssiRa2" class="mono">{escape(first.get("r_rssi_a2", "—"))}</td>
              <td id="dNfL" class="mono">{escape(first.get("noise_local", "—"))}</td>
              <td id="dNfR" class="mono">{escape(first.get("noise_remote", "—"))}</td>
              <td id="dLa1" class="mono">{escape(first.get("l_snr_a1", "—"))}</td>
              <td id="dLa2" class="mono">{escape(first.get("l_snr_a2", "—"))}</td>
              <td id="dRa1" class="mono">{escape(first.get("r_snr_a1", "—"))}</td>
              <td id="dRa2" class="mono">{escape(first.get("r_snr_a2", "—"))}</td>
              <td id="dTx" class="mono">{escape(first.get("tx", "—"))}</td>
              <td id="dRx" class="mono">{escape(first.get("rx", "—"))}</td>
              <td id="dHtC">{escape(first.get("ht_configured", "—"))}</td>
              <td id="dHtL" class="mono">{escape(first.get("ht_active_local", "—"))}</td>
              <td id="dHtR" class="mono">{escape(first.get("ht_active_remote", "—"))}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p class="cell-rate-note" id="dRateNote">{escape(first.get("rate_note", ""))}</p>
      <details class="iw-entry">
        <summary id="iwconfigSummary">iwconfig ath1 · {escape(first.get("bandwidth", ""))} {escape(first.get("channel", ""))}</summary>
        <pre class="iw-log" id="iwconfigLog">{escape(first.get("iwconfig", "(no iwconfig output)"))}</pre>
      </details>
    </section>

    <section class="panel span-12">
      <div class="panel-head">
        <div>
          <h2>Link RF</h2>
          <p class="panel-desc">RSSI (SNR + noise), noise floor in dBm, and SNR captured on the BTS link when the channel is up. Orange cells mark &gt;{RF_VARIATION_LIMIT_DB:.0f} dB spread across channels.</p>
        </div>
      </div>
      {ath_banner}
      {rf_banner}
      <div class="table-scroll">
        <table class="data-table link-grid" id="iterLog">
          <thead>
{_LINK_HEAD}
          </thead>
          <tbody>{''.join(log_rows)}</tbody>
        </table>
      </div>
    </section>
  </main>
  <script>
    const cells = {json.dumps(catalog)};
    const meta = document.getElementById("seriesMeta");
    const iwconfigLog = document.getElementById("iwconfigLog");
    function show(key) {{
      const cell = cells[key];
      if (!cell) return;
      meta.textContent = cell.bandwidth + " ch " + cell.channel
        + " · RSSI L " + cell.l_rssi_a1 + "/" + cell.l_rssi_a2
        + " R " + cell.r_rssi_a1 + "/" + cell.r_rssi_a2
        + " · noise " + cell.noise_local + "/" + cell.noise_remote
        + " · SNR L " + cell.l_snr_a1 + "/" + cell.l_snr_a2
        + " R " + cell.r_snr_a1 + "/" + cell.r_snr_a2;
      document.getElementById("dCh").innerHTML =
        "<span class='ch-num'>" + cell.channel + "</span>"
        + "<span class='ch-freq'>" + cell.frequency + "</span>";
      document.getElementById("dResult").textContent = cell.result;
      const athNode = document.getElementById("dAth");
      athNode.textContent = cell.ath_state || "—";
      athNode.title = cell.ath_detail || "";
      athNode.className = (cell.ath_up === "no") ? "mono rf-vary" : "mono";
      document.getElementById("dActL").textContent = cell.active_local;
      document.getElementById("dActR").textContent = cell.active_remote;
      document.getElementById("dUp").textContent = cell.device_uptime;
      document.getElementById("dIp").textContent = cell.remote_ip;
      document.getElementById("dLinkUp").textContent = cell.link_uptime;
      const flags = new Set(cell.rf_flags || []);
      function setRf(id, key, value) {{
        const node = document.getElementById(id);
        node.textContent = value;
        node.className = flags.has(key) ? "mono rf-vary" : "mono";
      }}
      setRf("dRssiLa1", "l_rssi_a1", cell.l_rssi_a1);
      setRf("dRssiLa2", "l_rssi_a2", cell.l_rssi_a2);
      setRf("dRssiRa1", "r_rssi_a1", cell.r_rssi_a1);
      setRf("dRssiRa2", "r_rssi_a2", cell.r_rssi_a2);
      document.getElementById("dNfL").textContent = cell.noise_local;
      document.getElementById("dNfR").textContent = cell.noise_remote;
      setRf("dLa1", "l_snr_a1", cell.l_snr_a1);
      setRf("dLa2", "l_snr_a2", cell.l_snr_a2);
      setRf("dRa1", "r_snr_a1", cell.r_snr_a1);
      setRf("dRa2", "r_snr_a2", cell.r_snr_a2);
      document.getElementById("dTx").textContent = cell.tx;
      document.getElementById("dRx").textContent = cell.rx;
      document.getElementById("dHtC").textContent = cell.ht_configured;
      document.getElementById("dHtL").textContent = cell.ht_active_local;
      document.getElementById("dHtR").textContent = cell.ht_active_remote;
      document.getElementById("dRateNote").textContent = cell.rate_note || "";
      if (cell.rate_note) meta.textContent += " · " + cell.rate_note;
      iwconfigLog.textContent = cell.iwconfig;
      document.getElementById("iwconfigSummary").textContent = "iwconfig ath1 · " + cell.bandwidth + " " + cell.channel;
      document.querySelectorAll(".heat-cell.selected").forEach((node) => node.classList.remove("selected"));
      const button = document.querySelector(".heat-cell[data-key='" + key + "']");
      if (button) button.classList.add("selected");
    }}
    document.querySelectorAll(".heat-cell[data-key]").forEach((button) => {{
      button.addEventListener("click", () => show(button.dataset.key));
    }});
  </script>
</body>
</html>
"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(page, encoding="utf-8")
    return path

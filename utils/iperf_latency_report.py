"""Simple HTML report for e2e iperf + latency + PER runs.

One card per protocol (TCP / UDP). Upload, download, and both-ways share the
same speed and latency graphs — missing directions are simply omitted.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from typing import Any

from utils.grafana_matrix_report import _REPORT_CSS
from utils.senao_branding import senao_logo_src

RTT_RE = re.compile(r"time[=<]([\d.]+)\s*ms", re.I)

# Plot / table order and labels: (key, table label, chart legend, color)
_DIRS = (
    ("uplink", "Throughput (uplink)", "uplink", "#0ea5e9"),
    ("downlink", "Throughput (downlink)", "downlink", "#f59e0b"),
    ("aggregate", "Throughput (bidirectional)", "bidirectional", "#10b981"),
)

_EXTRA_CSS = """
    .overview-strip { grid-template-columns: repeat(4, minmax(0, 1fr)); }
    @media (max-width: 900px) {
      .overview-strip { grid-template-columns: 1fr 1fr; }
    }
    .ov-card.tone-ok { border-left: 4px solid #16a34a; }
    .ov-card.tone-bad { border-left: 4px solid #dc2626; }

    .lead {
      margin: 0 0 16px;
      color: var(--muted);
      font-size: 15px;
      line-height: 1.5;
      max-width: 62rem;
    }

    table.simple {
      width: 100%;
      border-collapse: separate;
      border-spacing: 0;
      border: 1px solid var(--line);
      border-radius: 14px;
      overflow: hidden;
      background: #fff;
    }
    table.simple th, table.simple td {
      padding: 14px 16px;
      text-align: center;
      font-variant-numeric: tabular-nums;
      border-bottom: 1px solid var(--line);
      font-size: 15px;
    }
    table.simple th {
      background: #f1f5f9;
      color: #475569;
      font-size: 12px;
      letter-spacing: 0.04em;
      text-transform: uppercase;
      font-weight: 700;
    }
    table.simple th:first-child,
    table.simple td.label {
      text-align: left;
      font-weight: 700;
      color: #0f2744;
    }
    table.simple tbody tr:last-child td { border-bottom: none; }
    table.simple tr.fail td { background: #fef2f2; }
    table.simple td.big {
      font-size: 18px;
      font-weight: 700;
      color: #0f2744;
    }
    table.simple td.lat {
      font-size: 16px;
      font-weight: 700;
      color: #1d4ed8;
    }
    .ok-pill, .bad-pill {
      display: inline-block;
      padding: 4px 10px;
      border-radius: 999px;
      font-size: 12px;
      font-weight: 700;
    }
    .ok-pill { color: #166534; background: #dcfce7; }
    .bad-pill { color: #991b1b; background: #fee2e2; }

    .chart-card {
      border: 1px solid var(--line);
      border-radius: 14px;
      background: #fff;
      padding: 14px;
      margin: 0;
    }
    .chart-title {
      margin: 0 0 10px;
      font-size: 15px;
      font-weight: 700;
      color: #0f2744;
    }
    .chart-note {
      margin: 8px 0 0;
      color: var(--muted);
      font-size: 13px;
    }
    .chart-legend {
      margin-top: 8px;
      display: flex;
      flex-wrap: wrap;
      gap: 8px 14px;
      font-size: 12px;
      color: #334155;
    }
    .chart-legend i {
      display: inline-block;
      width: 10px;
      height: 10px;
      border-radius: 999px;
      margin-right: 6px;
      vertical-align: -1px;
    }
    .two-col {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 16px;
    }
    @media (max-width: 900px) {
      .two-col { grid-template-columns: 1fr; }
    }

    .proto-card {
      border: 1px solid var(--line);
      border-radius: 16px;
      background: #fff;
      padding: 18px;
      margin: 0 0 18px;
    }
    .proto-card h3 {
      margin: 0 0 4px;
      font-size: 20px;
      color: #0f2744;
    }
    .proto-meta {
      margin: 0 0 14px;
      color: var(--muted);
      font-size: 14px;
    }
    .dir-table { margin: 0 0 16px; }

    details.more {
      border-top: 1px solid var(--line);
      padding-top: 10px;
      margin-top: 14px;
    }
    details.more summary {
      cursor: pointer;
      font-weight: 700;
      color: #334155;
      font-size: 13px;
    }
    details.more table.simple { margin-top: 10px; }
    details.more table.simple th, details.more table.simple td {
      padding: 9px 10px;
      font-size: 13px;
    }
"""


def _num(value: object, digits: int = 1) -> str:
    try:
        return f"{float(value):.{digits}f}"
    except (TypeError, ValueError):
        return "—"


def _f(value: object) -> float | None:
    try:
        if value is None or value == "":
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _tone(verdict: str) -> str:
    text = (verdict or "").upper()
    if text == "PASS":
        return "ok"
    if text == "FAIL":
        return "bad"
    return "warn"


def _group_by_protocol(phases: list[dict[str, Any]]) -> list[tuple[str, list[dict[str, Any]]]]:
    """Preserve first-seen protocol order; within each, keep uplink→downlink→aggregate."""
    order: list[str] = []
    buckets: dict[str, dict[str, dict[str, Any]]] = {}
    for phase in phases:
        proto = str(phase.get("protocol") or "tcp").lower()
        direction = str(phase.get("direction") or "").lower()
        if proto not in buckets:
            buckets[proto] = {}
            order.append(proto)
        buckets[proto][direction] = phase
    grouped: list[tuple[str, list[dict[str, Any]]]] = []
    for proto in order:
        by_dir = buckets[proto]
        ordered = [by_dir[key] for key, *_rest in _DIRS if key in by_dir]
        # Include any unexpected directions at the end.
        for key, phase in by_dir.items():
            if key not in {d[0] for d in _DIRS}:
                ordered.append(phase)
        if ordered:
            grouped.append((proto, ordered))
    return grouped


def _dir_meta(direction: object) -> tuple[str, str, str]:
    """Return (table_label, chart_label, color)."""
    key = str(direction or "").lower()
    for dkey, table_label, chart_label, color in _DIRS:
        if dkey == key:
            return table_label, chart_label, color
    text = str(direction or "—")
    return text, text, "#64748b"


def _tput_value(phase: dict[str, Any]) -> float | None:
    direction = str(phase.get("direction") or "")
    if direction == "aggregate":
        return _f(phase.get("agg_avg_mbps") or phase.get("tput_avg_mbps"))
    if direction == "uplink":
        return _f(phase.get("ul_avg_mbps") or phase.get("tput_avg_mbps"))
    return _f(phase.get("dl_avg_mbps") or phase.get("tput_avg_mbps"))


def _tput_display(phase: dict[str, Any]) -> str:
    direction = str(phase.get("direction") or "")
    if direction == "aggregate":
        # Bidirectional is its own iperf --bidir run; show total, with DL/UL legs.
        return (
            f"{_num(phase.get('agg_avg_mbps'))} "
            f"(DL {_num(phase.get('dl_avg_mbps'))} · UL {_num(phase.get('ul_avg_mbps'))})"
        )
    return _num(_tput_value(phase))


def _svg_lines(
    series: list[dict[str, Any]],
    *,
    y_unit: str,
    width: int = 860,
    height: int = 220,
    y_floor: float = 1.0,
) -> str:
    usable = [s for s in series if s.get("points")]
    if not usable:
        return f"<p class='chart-note'>No {escape(y_unit)} data for the directions that ran.</p>"

    pad_l, pad_r, pad_t, pad_b = 46, 14, 18, 28
    xs = [p[0] for s in usable for p in s["points"]]
    ys = [p[1] for s in usable for p in s["points"]]
    x0, x1 = min(xs), max(xs)
    if x1 <= x0:
        x1 = x0 + 1.0
    y_max = max(max(ys), y_floor) * 1.15

    def xp(v: float) -> float:
        return pad_l + (width - pad_l - pad_r) * ((v - x0) / (x1 - x0))

    def yp(v: float) -> float:
        return pad_t + (height - pad_t - pad_b) * (1 - min(max(v, 0), y_max) / y_max)

    grid = []
    for frac in (0.0, 0.5, 1.0):
        gy = pad_t + (height - pad_t - pad_b) * (1 - frac)
        grid.append(
            f"<line x1='{pad_l}' x2='{width - pad_r}' y1='{gy:.1f}' y2='{gy:.1f}' "
            "stroke='#e2e8f0'/>"
            f"<text x='{pad_l - 6}' y='{gy + 3.5:.1f}' font-size='11' text-anchor='end' "
            f"fill='#64748b'>{y_max * frac:.0f}</text>"
        )

    lines = []
    legend = []
    for s in usable:
        poly = " ".join(f"{xp(a):.1f},{yp(b):.1f}" for a, b in s["points"])
        lines.append(
            f"<polyline points='{poly}' fill='none' stroke='{s['color']}' "
            f"stroke-width='{s.get('width', 2.4)}' stroke-linejoin='round' "
            "stroke-linecap='round'/>"
        )
        for a, b in s["points"]:
            lines.append(
                f"<circle cx='{xp(a):.1f}' cy='{yp(b):.1f}' r='2.8' fill='#fff' "
                f"stroke='{s['color']}' stroke-width='1.5'/>"
            )
        legend.append(
            f"<span><i style='background:{s['color']}'></i>"
            f"{escape(str(s.get('label') or ''))}</span>"
        )

    return f"""
    <svg viewBox="0 0 {width} {height}" width="100%" role="img"
         style="display:block;background:#fff">
      {''.join(grid)}
      {''.join(lines)}
      <text x="{pad_l}" y="{height - 6}" font-size="11" fill="#64748b">0s</text>
      <text x="{width - pad_r}" y="{height - 6}" font-size="11" text-anchor="end"
            fill="#64748b">{x1:.0f}s</text>
    </svg>
    <div class="chart-legend">{''.join(legend)}</div>
    """


def _latency_points(phase: dict[str, Any], duration_s: float) -> list[tuple[float, float]]:
    """Normalize each direction onto 0…duration so they overlay on one graph."""
    rtts = list(phase.get("ping_rtts") or [])
    if rtts:
        step = float(duration_s) / max(1, len(rtts))
        return [((i + 1) * step, float(v)) for i, v in enumerate(rtts)]
    pts = []
    for sample in phase.get("samples") or []:
        t = _f(sample.get("t_s"))
        lat = _f(sample.get("latency_ms"))
        if t is not None and lat is not None:
            pts.append((t, lat))
    return pts


def _speed_points(phase: dict[str, Any]) -> list[tuple[float, float]]:
    direction = str(phase.get("direction") or "")
    samples = list(phase.get("samples") or [])
    pts: list[tuple[float, float]] = []
    for s in samples:
        t = _f(s.get("t_s"))
        if t is None:
            continue
        if direction == "aggregate":
            v = _f(s.get("agg_mbps") or s.get("mbps"))
            if v is None:
                dl = _f(s.get("dl_mbps")) or 0.0
                ul = _f(s.get("ul_mbps")) or 0.0
                if s.get("dl_mbps") is not None or s.get("ul_mbps") is not None:
                    v = dl + ul
        elif direction == "uplink":
            v = _f(s.get("ul_mbps") or s.get("mbps"))
        else:
            v = _f(s.get("dl_mbps") or s.get("mbps"))
        if v is not None:
            pts.append((t, v))
    return pts


def _proto_speed_series(phases: list[dict[str, Any]]) -> list[dict[str, Any]]:
    series = []
    for phase in phases:
        _table, chart_label, color = _dir_meta(phase.get("direction"))
        pts = _speed_points(phase)
        if pts:
            series.append({"label": chart_label, "color": color, "points": pts})
    return series


def _proto_latency_series(
    phases: list[dict[str, Any]], duration_s: float
) -> list[dict[str, Any]]:
    series = []
    for phase in phases:
        _table, chart_label, color = _dir_meta(phase.get("direction"))
        pts = _latency_points(phase, duration_s)
        if pts:
            # Dense ping overlays get a thinner stroke so the chart stays readable.
            series.append(
                {
                    "label": chart_label,
                    "color": color,
                    "points": pts,
                    "width": 1.5 if len(pts) > 40 else 2.4,
                }
            )
    return series


def _glance_table(groups: list[tuple[str, list[dict[str, Any]]]]) -> str:
    """One row per protocol; columns for each direction that exists anywhere."""
    used_dirs = []
    for key, label, _chart, _color in _DIRS:
        if any(str(p.get("direction") or "").lower() == key for _, phases in groups for p in phases):
            used_dirs.append((key, label))
    if not used_dirs:
        return "<p class='lead'>No tests ran.</p>"

    head = "".join(
        f"<th>{escape(label)}</th><th>Latency avg</th>" for _, label in used_dirs
    )
    rows = []
    for proto, phases in groups:
        by_dir = {str(p.get("direction") or "").lower(): p for p in phases}
        ok = all(bool(p.get("ok")) for p in phases)
        cells = [f"<td class='label'>{escape(proto.upper())}</td>"]
        for key, _label in used_dirs:
            phase = by_dir.get(key)
            if not phase:
                cells.append("<td>—</td><td>—</td>")
                continue
            cells.append(
                f"<td class='big'>{escape(_tput_display(phase))}"
                f"<div style='font-size:11px;color:#64748b;font-weight:600'>Mbps</div></td>"
            )
            cells.append(
                f"<td class='lat'>{_num(phase.get('latency_avg_ms'), 1)}"
                f"<div style='font-size:11px;color:#64748b;font-weight:600'>"
                f"min {_num(phase.get('latency_min_ms'), 1)} · "
                f"max {_num(phase.get('latency_max_ms'), 1)} ms</div></td>"
            )
        cells.append(
            f"<td><span class='{'ok-pill' if ok else 'bad-pill'}'>"
            f"{'OK' if ok else 'FAIL'}</span></td>"
        )
        rows.append(
            f"<tr class='{'fail' if not ok else ''}'>{''.join(cells)}</tr>"
        )

    return (
        "<table class='simple'><thead><tr>"
        "<th>Test</th>"
        + head
        + "<th></th></tr></thead><tbody>"
        + "".join(rows)
        + "</tbody></table>"
    )


def _dir_detail_table(phases: list[dict[str, Any]]) -> str:
    rows = []
    for phase in phases:
        label, _chart, _color = _dir_meta(phase.get("direction"))
        ok = bool(phase.get("ok"))
        rows.append(
            "<tr>"
            f"<td class='label'>{escape(label)}</td>"
            f"<td class='big'>{escape(_tput_display(phase))}</td>"
            f"<td>{_num(phase.get('latency_min_ms'), 1)}</td>"
            f"<td class='lat'>{_num(phase.get('latency_avg_ms'), 1)}</td>"
            f"<td>{_num(phase.get('latency_max_ms'), 1)}</td>"
            f"<td>{_num(phase.get('per_avg'), 0)}</td>"
            f"<td><span class='{'ok-pill' if ok else 'bad-pill'}'>"
            f"{'OK' if ok else 'FAIL'}</span></td>"
            "</tr>"
        )
    return (
        "<table class='simple dir-table'><thead><tr>"
        "<th>Direction</th><th>Throughput Mbps</th>"
        "<th>Lat min</th><th>Lat avg</th><th>Lat max</th>"
        "<th>PER %</th><th></th>"
        "</tr></thead><tbody>"
        + "".join(rows)
        + "</tbody></table>"
    )


def _samples_fold(phases: list[dict[str, Any]]) -> str:
    blocks = []
    for phase in phases:
        label, _chart, _color = _dir_meta(phase.get("direction"))
        direction = str(phase.get("direction") or "")
        body = []
        for row in phase.get("samples") or []:
            if direction == "aggregate":
                speed = (
                    f"{_num(row.get('agg_mbps') or row.get('mbps'))} "
                    f"(DL {_num(row.get('dl_mbps'))} · UL {_num(row.get('ul_mbps'))})"
                )
            else:
                speed = _num(row.get("mbps") or row.get("ul_mbps") or row.get("dl_mbps"))
            body.append(
                "<tr>"
                f"<td class='label'>{_num(row.get('t_s'), 0)}s</td>"
                f"<td>{speed}</td>"
                f"<td>{_num(row.get('latency_ms'), 1)}</td>"
                f"<td>{_num(row.get('per_pct'), 0)}</td>"
                "</tr>"
            )
        if not body:
            body.append("<tr><td colspan='4'>No samples</td></tr>")
        blocks.append(
            f"<p class='chart-note' style='margin:12px 0 6px'><b>{escape(label)}</b></p>"
            "<table class='simple'><thead><tr>"
            "<th>Time</th><th>Throughput Mbps</th><th>Latency ms</th><th>PER %</th>"
            "</tr></thead><tbody>"
            + "".join(body)
            + "</tbody></table>"
        )
    return (
        "<details class='more'><summary>Show 5-second samples</summary>"
        + "".join(blocks)
        + "</details>"
    )


def _proto_card(proto: str, phases: list[dict[str, Any]], duration_s: float) -> str:
    ran = ", ".join(_dir_meta(p.get("direction"))[1] for p in phases)
    ok = all(bool(p.get("ok")) for p in phases)
    speed = _svg_lines(_proto_speed_series(phases), y_unit="Mbps")
    latency = _svg_lines(
        _proto_latency_series(phases, duration_s), y_unit="ms", y_floor=5.0
    )
    return f"""
    <article class="proto-card">
      <h3>{escape(proto.upper())}
        <span class="{'ok-pill' if ok else 'bad-pill'}" style="margin-left:8px">
          {'OK' if ok else 'FAIL'}
        </span>
      </h3>
      <p class="proto-meta">
        One test · ran: <b>{escape(ran)}</b>
        · each direction {escape(str(int(duration_s)))}s
        · bidirectional is a real <code>iperf3 --bidir</code> capture (not uplink+downlink added)
      </p>
      {_dir_detail_table(phases)}
      <div class="two-col">
        <div class="chart-card">
          <div class="chart-title">Throughput (uplink / downlink / bidirectional)</div>
          {speed}
          <p class="chart-note">Only directions that actually ran are drawn.</p>
        </div>
        <div class="chart-card">
          <div class="chart-title">Latency (uplink / downlink / bidirectional)</div>
          {latency}
          <p class="chart-note">Same colors as throughput. Lower is better.</p>
        </div>
      </div>
      {_samples_fold(phases)}
    </article>
    """


def write_iperf_latency_report(payload: dict[str, Any], path: Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    when = payload.get("executed_at") or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    phases = list(payload.get("phases") or [])
    groups = _group_by_protocol(phases)
    verdict = str(payload.get("verdict") or "—")
    tone = _tone(verdict)
    ok_n = sum(1 for p in phases if p.get("ok"))
    duration_s = float(payload.get("duration_s") or 30)

    lat_avgs = [v for v in (_f(p.get("latency_avg_ms")) for p in phases) if v is not None]
    lat_mins = [v for v in (_f(p.get("latency_min_ms")) for p in phases) if v is not None]
    lat_maxs = [v for v in (_f(p.get("latency_max_ms")) for p in phases) if v is not None]
    overall_avg = round(sum(lat_avgs) / len(lat_avgs), 1) if lat_avgs else None
    overall_min = min(lat_mins) if lat_mins else None
    overall_max = max(lat_maxs) if lat_maxs else None

    shaping = payload.get("shaping") or {}
    logo = senao_logo_src()
    cards = "".join(_proto_card(proto, plist, duration_s) for proto, plist in groups)

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width, initial-scale=1"/>
  <title>Speed &amp; Latency Report</title>
  <link rel="preconnect" href="https://fonts.googleapis.com"/>
  <link href="https://fonts.googleapis.com/css2?family=Figtree:wght@400;500;600;700&family=Fraunces:opsz,wght@9..144,500;9..144,600&display=swap" rel="stylesheet"/>
  <style>
{_REPORT_CSS}
{_EXTRA_CSS}
  </style>
</head>
<body>
  <header class="hero">
    <div class="hero-shell">
      <div class="hero-top">
        <div>
          <div class="hero-brand">
            <div class="hero-logo"><img src="{logo}" alt="Senao Networks"/></div>
            <div>
              <div class="hero-eyebrow">End-to-end link check</div>
              <h1>Speed &amp; Latency</h1>
            </div>
          </div>
          <div class="hero-meta">
            <span class="meta-chip">BTS {escape(str(payload.get('bts_ip') or '—'))}</span>
            <span class="meta-chip">Remote {escape(str(payload.get('server_ip') or '—'))}</span>
            <span class="meta-chip">FW {escape(str(payload.get('firmware') or '—'))}</span>
            <span class="meta-chip">Cap {escape(str(shaping.get('dl_mbps') or '—'))}+{escape(str(shaping.get('ul_mbps') or '—'))} Mbps</span>
            <span class="meta-chip">{escape(str(int(duration_s)))}s / direction</span>
          </div>
        </div>
        <div class="hero-status">
          <div class="hero-badge {tone}">{escape(verdict)} · {ok_n}/{len(phases)}</div>
          <div class="hero-time">{escape(str(when))}</div>
        </div>
      </div>
      <div class="overview-strip">
        <article class="ov-card tone-{tone}">
          <div class="ov-label">Result</div>
          <div class="ov-value">{ok_n}<span>/{len(phases)} ok</span></div>
          <div class="ov-sub">{escape(str(len(groups)))} test(s) · directions overlaid on one graph</div>
        </article>
        <article class="ov-card">
          <div class="ov-label">Best latency</div>
          <div class="ov-value">{_num(overall_min, 1)}<span>ms</span></div>
          <div class="ov-sub">lowest ping in the run</div>
        </article>
        <article class="ov-card">
          <div class="ov-label">Average latency</div>
          <div class="ov-value">{_num(overall_avg, 1)}<span>ms</span></div>
          <div class="ov-sub">across all directions</div>
        </article>
        <article class="ov-card">
          <div class="ov-label">Worst latency</div>
          <div class="ov-value">{_num(overall_max, 1)}<span>ms</span></div>
          <div class="ov-sub">highest ping in the run</div>
        </article>
      </div>
    </div>
  </header>

  <main class="grid">
    <section class="panel span-12">
      <div class="panel-head"><h2>At a glance</h2></div>
      <p class="lead">
        Each row is one protocol test. Columns are throughput (uplink), throughput (downlink),
        and throughput (bidirectional) — empty if that direction was not run.
        Latency shows average with min · max under it.
      </p>
      {_glance_table(groups)}
    </section>

    <section class="panel span-12">
      <div class="panel-head"><h2>Tests</h2></div>
      <p class="lead">
        One card per protocol. Uplink / downlink / bidirectional share the
        <b>same</b> throughput graph and the <b>same</b> latency graph.
        Bidirectional is measured live with <code>iperf3 --bidir</code>, not summed from the uni runs.
      </p>
      {cards}
    </section>
  </main>
</body>
</html>
"""
    path.write_text(html, encoding="utf-8")
    return path


def enrich_phases_with_ping_files(payload: dict[str, Any], stamp: str, artifacts: Path) -> None:
    for phase in payload.get("phases") or []:
        proto = str(phase.get("protocol") or "")
        direction = str(phase.get("direction") or "")
        ping_path = artifacts / f"Iperf_Latency_{stamp}_{proto}_{direction}_ping.txt"
        if not ping_path.is_file():
            continue
        text = ping_path.read_text(encoding="utf-8", errors="replace")
        rtts = [float(m.group(1)) for m in RTT_RE.finditer(text)]
        if rtts:
            phase["ping_rtts"] = rtts
            phase["latency_min_ms"] = round(min(rtts), 2)
            phase["latency_max_ms"] = round(max(rtts), 2)
            phase["latency_avg_ms"] = round(sum(rtts) / len(rtts), 2)


def regenerate_from_json(json_path: Path, html_path: Path | None = None) -> Path:
    json_path = Path(json_path)
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    stamp = json_path.stem.replace("Iperf_Latency_", "")
    enrich_phases_with_ping_files(payload, stamp, json_path.parent)
    out = Path(html_path) if html_path else json_path.with_name(f"{json_path.stem}_Grafana.html")
    return write_iperf_latency_report(payload, out)

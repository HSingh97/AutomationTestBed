"""HTML report for the DDRS / DCS campaign."""

from __future__ import annotations

import base64
from datetime import datetime, timezone
from html import escape
from pathlib import Path

from utils.grafana_matrix_report import _REPORT_CSS
from utils.senao_branding import senao_logo_src

_EXTRA_CSS = """
    .ov-card.tone-ok { border-left: 4px solid #16a34a; }
    .ov-card.tone-bad { border-left: 4px solid #dc2626; }
    .ov-card.tone-warn { border-left: 4px solid #d97706; }
    pre.log-block {
      max-height: 320px;
      overflow: auto;
      background: #0f172a;
      color: #e2e8f0;
      padding: 14px 16px;
      border-radius: 12px;
      font-size: 12px;
      line-height: 1.45;
    }
    table.sample-table, table.best-ch-table, table.criteria-table {
      width: 100%;
      border-collapse: collapse;
    }
    table.sample-table th, table.sample-table td,
    table.best-ch-table th, table.best-ch-table td,
    table.criteria-table th, table.criteria-table td {
      padding: 8px 10px;
      border-bottom: 1px solid var(--line);
      font-size: 14px;
      text-align: left;
    }
    table.best-ch-table td.bw { font-weight: 600; white-space: nowrap; }
    table.best-ch-table tr.oper { background: #f0fdf4; }
    table.best-ch-table tr.bad-row { background: #fef2f2; }
    .best-num { font-weight: 600; font-variant-numeric: tabular-nums; }
    .best-num.bad {
      color: #b91c1c;
      text-decoration: underline wavy #ef4444;
    }
    .best-mhz { margin-left: 6px; color: var(--muted); font-size: 12px; }
    .best-meta { color: var(--muted); font-size: 13px; margin: 0 0 10px; }
    .best-title, .figure-title, .section-sub {
      margin: 18px 0 10px;
      font-size: 15px;
      font-weight: 600;
    }
    .shot {
      width: 100%;
      border-radius: 12px;
      border: 1px solid var(--line);
      background: #fff;
      margin: 0 0 16px;
    }
    .figure-stack { display: grid; gap: 8px; }
    .two-col {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 16px;
    }
    @media (max-width: 900px) {
      .two-col { grid-template-columns: 1fr; }
    }
    .finding-box, .rule-box, .ok-box, .bad-box {
      margin: 0 0 18px;
      padding: 14px 16px;
      border-radius: 12px;
      border: 1px solid #f0c36a;
      background: #fff8eb;
      color: #7a4b00;
      font-size: 14px;
      line-height: 1.45;
    }
    .rule-box {
      border-color: #93c5fd;
      background: #eff6ff;
      color: #1e3a5f;
    }
    .ok-box {
      border-color: #86efac;
      background: #f0fdf4;
      color: #14532d;
    }
    .bad-box {
      border-color: #fca5a5;
      background: #fef2f2;
      color: #7f1d1d;
    }
    .finding-box strong, .rule-box strong, .ok-box strong, .bad-box strong {
      display: block;
      margin-bottom: 6px;
      font-size: 13px;
      letter-spacing: 0.04em;
      text-transform: uppercase;
    }
    .finding-box li, .rule-box li, .ok-box li, .bad-box li { margin: 6px 0; }
    .pill {
      display: inline-block;
      padding: 2px 8px;
      border-radius: 999px;
      font-size: 12px;
      font-weight: 600;
      border: 1px solid var(--line);
    }
    .pill.ok { background: #dcfce7; color: #166534; border-color: #86efac; }
    .pill.bad { background: #fee2e2; color: #991b1b; border-color: #fca5a5; }
    .pill.warn { background: #ffedd5; color: #9a3412; border-color: #fdba74; }
    .timeline {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      margin: 8px 0 16px;
    }
    .timeline .step {
      flex: 1 1 140px;
      min-width: 120px;
      padding: 10px 12px;
      border-radius: 12px;
      border: 1px solid var(--line);
      background: #fff;
    }
    .timeline .step .k {
      font-size: 11px;
      text-transform: uppercase;
      letter-spacing: 0.04em;
      color: var(--muted);
    }
    .timeline .step .v {
      font-size: 18px;
      font-weight: 700;
      margin-top: 4px;
    }
    .muted { color: var(--muted); font-size: 13px; }
    .story { display: grid; gap: 14px; margin: 0 0 24px; }
    .story-card {
      border: 1px solid var(--line);
      border-radius: 14px;
      background: #fff;
      overflow: hidden;
    }
    .story-card > summary {
      list-style: none;
      cursor: pointer;
      display: grid;
      grid-template-columns: auto 1fr auto;
      gap: 14px;
      align-items: center;
      padding: 16px 18px;
      user-select: none;
    }
    .story-card > summary::-webkit-details-marker { display: none; }
    .story-card > summary:hover { background: #f8fafc; }
    .story-card[open] > summary { border-bottom: 1px solid var(--line); }
    .story-num {
      width: 34px; height: 34px; border-radius: 999px;
      display: grid; place-items: center;
      font-weight: 700; font-size: 14px;
      background: #e2e8f0; color: #0f172a;
    }
    .story-card.ok .story-num { background: #dcfce7; color: #166534; }
    .story-card.bad .story-num { background: #fee2e2; color: #991b1b; }
    .story-card.warn .story-num { background: #ffedd5; color: #9a3412; }
    .story-title { font-size: 16px; font-weight: 700; margin: 0 0 2px; }
    .story-blurb { margin: 0; color: var(--muted); font-size: 13px; line-height: 1.4; }
    .story-body { padding: 16px 18px 18px; display: grid; gap: 14px; }
    .story-kicker {
      font-size: 11px; letter-spacing: 0.06em; text-transform: uppercase;
      color: var(--muted); font-weight: 700;
    }
    .proof {
      border: 1px dashed #cbd5e1;
      border-radius: 12px;
      background: #f8fafc;
    }
    .proof > summary {
      cursor: pointer;
      padding: 10px 12px;
      font-size: 13px;
      font-weight: 600;
      color: #334155;
      list-style: none;
    }
    .proof > summary::-webkit-details-marker { display: none; }
    .proof > summary::before { content: "▸ "; color: #64748b; }
    .proof[open] > summary::before { content: "▾ "; }
    .proof-body { padding: 0 12px 12px; display: grid; gap: 10px; }
    .metric-row {
      display: flex; flex-wrap: wrap; gap: 8px;
    }
    .metric {
      min-width: 110px;
      padding: 10px 12px;
      border-radius: 10px;
      border: 1px solid var(--line);
      background: #fff;
    }
    .metric .k { font-size: 11px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.04em; }
    .metric .v { font-size: 18px; font-weight: 700; margin-top: 2px; }
    .one-liner { font-size: 15px; line-height: 1.5; margin: 0; }
"""


def _image_src(path: str) -> str:
    if not path:
        return ""
    file = Path(path)
    if not file.is_file():
        return ""
    raw = file.read_bytes()
    encoded = base64.b64encode(raw).decode("ascii")
    suffix = file.suffix.lower().lstrip(".") or "png"
    mime = "image/jpeg" if suffix in {"jpg", "jpeg"} else f"image/{suffix}"
    return f"data:{mime};base64,{encoded}"


def _shot_html(path: str, title: str) -> str:
    src = _image_src(path)
    if not src:
        return ""
    return (
        f"<h3 class='figure-title'>{escape(title)}</h3>"
        f"<img class='shot' alt='{escape(title)}' src='{src}'/>"
    )


def _best_cell(channel: int | None, *, invalid: bool = False) -> str:
    if not channel:
        return "—"
    ch = int(channel)
    mhz = 5000 + ch * 5 if 1 <= ch <= 196 else None
    frequency = f"<span class='best-mhz'>({mhz} MHz)</span>" if mhz else ""
    cls = "best-num bad" if invalid else "best-num"
    mark = " ✕" if invalid else ""
    return f"<span class='{cls}'>{ch}{mark}</span>{frequency}"


def _device_best_table(best: dict) -> str:
    rows = list(best.get("rows") or [])
    if not rows:
        return "<p>No Best Channel List published on the radio.</p>"
    meta_parts = []
    if best.get("scan_type"):
        meta_parts.append(f"Scan: {best['scan_type']}")
    if best.get("oper_bw"):
        meta_parts.append(f"Operating BW: {best['oper_bw']} MHz")
    bw_val = best.get("bw_validation") or {}
    if bw_val:
        meta_parts.append(
            "BW centres OK" if bw_val.get("ok") else f"BW centres FAIL ({len(bw_val.get('issues') or [])})"
        )
    head = "<th>Bandwidth</th>" + "".join(f"<th>{rank}</th>" for rank in range(1, 8)) + "<th>Check</th>"
    body = []
    oper = int(best.get("oper_bw") or 0)
    for row in rows:
        channels = list(row.get("channels") or [])
        invalid = set(int(c) for c in (row.get("invalid_channels") or []))
        limit = {"20 MHz": 7, "40 MHz": 5, "80 MHz": 3, "160 MHz": 3}.get(
            str(row.get("label") or ""), 7
        )
        cells = []
        for rank in range(7):
            if rank >= limit or rank >= len(channels):
                cells.append("<td>—</td>")
            else:
                ch = int(channels[rank])
                cells.append(f"<td>{_best_cell(ch, invalid=ch in invalid)}</td>")
        row_bad = bool(invalid)
        row_cls = " class='bad-row'" if row_bad else (
            " class='oper'" if oper and str(oper) in str(row.get("label") or "") else ""
        )
        status = (
            "<span class='pill bad'>invalid centres</span>"
            if row_bad
            else "<span class='pill ok'>allowed</span>"
        )
        body.append(
            f"<tr{row_cls}><td class='bw'>{escape(str(row.get('label') or ''))}</td>"
            f"{''.join(cells)}<td>{status}</td></tr>"
        )
    meta = f"<p class='best-meta'>{escape(' · '.join(meta_parts))}</p>" if meta_parts else ""
    return (
        "<h3 class='best-title'>Best Channel List (selected)</h3>"
        + meta
        + "<table class='best-ch-table'><thead><tr>"
        + head
        + "</tr></thead><tbody>"
        + "".join(body)
        + "</tbody></table>"
    )


def _pill(ok: bool | None, *, warn: bool = False, label: str | None = None) -> str:
    if warn:
        return f"<span class='pill warn'>{escape(label or 'NOTE')}</span>"
    if ok is True:
        return f"<span class='pill ok'>{escape(label or 'WORKING')}</span>"
    if ok is False:
        return f"<span class='pill bad'>{escape(label or 'FAILED')}</span>"
    return f"<span class='pill'>{escape(label or '—')}</span>"


def _story_card(
    num: int,
    title: str,
    blurb: str,
    *,
    ok: bool | None,
    body: str,
    warn: bool = False,
    open_: bool = False,
) -> str:
    tone = "warn" if warn else ("ok" if ok else ("bad" if ok is False else ""))
    status = _pill(ok, warn=warn)
    opened = " open" if open_ else ""
    return f"""
    <details class="story-card {tone}"{opened}>
      <summary>
        <div class="story-num">{int(num)}</div>
        <div>
          <p class="story-title">{escape(title)}</p>
          <p class="story-blurb">{escape(blurb)}</p>
        </div>
        {status}
      </summary>
      <div class="story-body">{body}</div>
    </details>
    """


def _proof(label: str, inner: str, *, open_: bool = False) -> str:
    if not (inner or "").strip():
        return ""
    opened = " open" if open_ else ""
    return f"<details class='proof'{opened}><summary>{escape(label)}</summary><div class='proof-body'>{inner}</div></details>"


def _metric(k: str, v) -> str:
    return (
        f"<div class='metric'><div class='k'>{escape(k)}</div>"
        f"<div class='v'>{escape(str(v if v is not None else '—'))}</div></div>"
    )


def _hop_segments(samples: list[dict], hops: list[dict]) -> list[dict]:
    """Split monitor samples into one segment per hop (t resets each hop)."""
    if not hops:
        return []
    by_from: dict[int, list[dict]] = {}
    for hop in hops:
        fr = int(hop.get("from"))
        to = int(hop.get("to"))
        seg: list[dict] = []
        collecting = False
        for s in samples:
            ch = s.get("channel")
            if ch == fr:
                collecting = True
                seg.append(s)
            elif collecting and ch == to:
                seg.append(s)
                break
            elif collecting and ch not in (fr, to):
                break
        by_from[fr] = seg
    out = []
    for hop in hops:
        fr = int(hop.get("from"))
        seg = by_from.get(fr) or []
        pers = [int(s["rtx_pct"]) for s in seg if s.get("rtx_pct") is not None and s.get("channel") == fr]
        mcss = [int(s["rate"]) for s in seg if s.get("rate") is not None and s.get("channel") == fr]
        out.append(
            {
                "hop": hop,
                "samples": seg,
                "peak_per": max(pers) if pers else None,
                "min_mcs": min(mcss) if mcss else None,
                "start_mcs": mcss[0] if mcss else None,
                "end_mcs": mcss[-1] if mcss else None,
                "per_at_switch": pers[-1] if pers else None,
            }
        )
    return out


def _per_mcs_svg(samples: list[dict], *, title: str = "") -> str:
    """Dual-axis SVG: PER % and MCS over hop-local time, with channel-change marker."""
    pts = [s for s in samples if s.get("t") is not None]
    if len(pts) < 2:
        return "<p class='muted'>Not enough PER/MCS samples for a graph.</p>"
    width, height, pad_l, pad_r, pad_t, pad_b = 920, 220, 48, 48, 28, 32
    t0 = float(pts[0]["t"])
    # re-base if t jumped backward (shouldn't inside one hop segment)
    times = []
    base = 0.0
    last_t = float(pts[0]["t"])
    for s in pts:
        t = float(s["t"])
        if t + 1 < last_t:
            base += last_t
        times.append(base + t - t0 if base else t - t0)
        last_t = t
    t_max = max(times) or 1.0
    pers = [float(s.get("rtx_pct") or 0) for s in pts]
    mcss = [float(s.get("rate") or 0) for s in pts]
    per_max = max(100.0, max(pers) * 1.1)
    mcs_max = max(23.0, max(mcss) * 1.15)

    def x(i: int) -> float:
        return pad_l + (width - pad_l - pad_r) * (times[i] / t_max)

    def y_per(v: float) -> float:
        return pad_t + (height - pad_t - pad_b) * (1 - min(v, per_max) / per_max)

    def y_mcs(v: float) -> float:
        return pad_t + (height - pad_t - pad_b) * (1 - min(v, mcs_max) / mcs_max)

    per_poly = " ".join(f"{x(i):.1f},{y_per(pers[i]):.1f}" for i in range(len(pts)))
    mcs_poly = " ".join(f"{x(i):.1f},{y_mcs(mcss[i]):.1f}" for i in range(len(pts)))
    # mark channel change
    marks = []
    prev = pts[0].get("channel")
    for i, s in enumerate(pts):
        if s.get("channel") != prev:
            marks.append(
                f"<line x1='{x(i):.1f}' x2='{x(i):.1f}' y1='{pad_t}' y2='{height - pad_b}' "
                "stroke='#16a34a' stroke-width='2' stroke-dasharray='4 3'/>"
                f"<text x='{x(i) + 4:.1f}' y='{pad_t + 12}' font-size='11' fill='#166534'>"
                f"switch → {escape(str(s.get('channel')))}</text>"
            )
            prev = s.get("channel")
    title_svg = (
        f"<text x='{pad_l}' y='16' font-size='12' fill='#334155'>{escape(title)}</text>"
        if title
        else ""
    )
    return f"""
    <svg viewBox="0 0 {width} {height}" width="100%" role="img"
         aria-label="PER and MCS during channel hop"
         style="background:#fff;border:1px solid var(--line);border-radius:12px">
      {title_svg}
      <line x1="{pad_l}" x2="{width - pad_r}" y1="{y_per(25)}" y2="{y_per(25)}"
            stroke="#fca5a5" stroke-dasharray="3 3"/>
      <text x="{pad_l + 4}" y="{y_per(25) - 4}" font-size="10" fill="#b91c1c">PER 25%</text>
      <polyline points="{per_poly}" fill="none" stroke="#dc2626" stroke-width="2"/>
      <polyline points="{mcs_poly}" fill="none" stroke="#2563eb" stroke-width="2"/>
      {''.join(marks)}
      <text x="{pad_l}" y="{height - 8}" font-size="10" fill="#64748b">0 s</text>
      <text x="{width - pad_r}" y="{height - 8}" font-size="10" text-anchor="end" fill="#64748b">{t_max:.0f} s</text>
      <text x="{pad_l - 6}" y="{pad_t + 4}" font-size="10" text-anchor="end" fill="#dc2626">PER</text>
      <text x="{width - pad_r + 6}" y="{pad_t + 4}" font-size="10" fill="#2563eb">MCS</text>
      <text x="{pad_l - 6}" y="{height - pad_b}" font-size="10" text-anchor="end" fill="#dc2626">0</text>
      <text x="{width - pad_r + 6}" y="{height - pad_b}" font-size="10" fill="#2563eb">0</text>
    </svg>
    <p class="muted">Red = PER % · Blue = MCS (rate) · Green dashed = channel switch · Red dotted = 25% PER hold</p>
    """


_PHASE_LABELS = {
    # short label for chart bands, full label for legend / tables
    "dcs_disabled": ("Off", "DCS off", "#e0f2fe"),
    "dcs_enabled_before_scan": ("Armed", "DCS on, before scan", "#fef9c3"),
    "dcs_scan_running": ("Scan", "Background scan", "#fee2e2"),
    "after_scan_complete": ("After", "After scan", "#dcfce7"),
    "auto_switch_settle": ("Switch", "After auto switch", "#ede9fe"),
}


def _ping_svg(ping: dict) -> str:
    samples = list(ping.get("samples") or [])
    phases = list(ping.get("phases") or [])
    if not samples:
        return "<p>No ping samples were recorded.</p>"
    width, height, pad_l, pad_r, pad_t, pad_b = 1000, 240, 52, 14, 18, 28
    t_max = max(float(s.get("t") or 0) for s in samples) or 1.0
    rtts = [float(s["rtt_ms"]) for s in samples if s.get("ok") and s.get("rtt_ms") is not None]
    y_max = max(rtts + [5.0])
    y_max = min(y_max, max(20.0, sorted(rtts)[int(len(rtts) * 0.97) - 1] * 1.4)) if rtts else y_max

    def x(t: float) -> float:
        return pad_l + (width - pad_l - pad_r) * (t / t_max)

    def y(v: float) -> float:
        v = min(v, y_max)
        return pad_t + (height - pad_t - pad_b) * (1 - v / y_max)

    parts = [
        f"<svg viewBox='0 0 {width} {height}' width='100%' role='img' "
        "aria-label='BTS to CPE ping around the DCS scan' "
        "style='background:#fff;border:1px solid var(--line);border-radius:12px'>"
    ]
    legend_items: list[tuple[str, str, str]] = []
    for p in phases:
        a, b = p.get("start_rel_s"), p.get("end_rel_s")
        if a is None or b is None or b <= a:
            continue
        short, full, color = _PHASE_LABELS.get(
            p.get("name"), (str(p.get("name")), str(p.get("name")), "#f1f5f9")
        )
        legend_items.append((short, full, color))
        bx = x(a)
        bw = max(1.0, x(b) - x(a))
        parts.append(
            f"<rect x='{bx:.1f}' y='{pad_t}' width='{bw:.1f}' "
            f"height='{height - pad_t - pad_b}' fill='{color}' opacity='0.9'/>"
        )
        # Only label a band when it is wide enough — no overlapping text.
        if bw >= 56:
            parts.append(
                f"<text x='{bx + bw / 2:.1f}' y='{pad_t + 14}' font-size='11' "
                f"font-weight='600' text-anchor='middle' fill='#334155'>{escape(short)}</text>"
            )
    for frac in (0, 0.5, 1.0):
        gy = pad_t + (height - pad_t - pad_b) * (1 - frac)
        parts.append(
            f"<line x1='{pad_l}' x2='{width - pad_r}' y1='{gy:.1f}' y2='{gy:.1f}' "
            "stroke='#cbd5e1' stroke-width='0.6'/>"
        )
        parts.append(
            f"<text x='{pad_l - 6}' y='{gy + 4:.1f}' font-size='10' text-anchor='end' "
            f"fill='#64748b'>{y_max * frac:.0f}</text>"
        )
    pts = " ".join(
        f"{x(float(s['t'])):.1f},{y(float(s['rtt_ms'])):.1f}"
        for s in samples
        if s.get("ok") and s.get("rtt_ms") is not None
    )
    if pts:
        parts.append(f"<polyline points='{pts}' fill='none' stroke='#2563eb' stroke-width='1.6'/>")
    for s in samples:
        if not s.get("ok"):
            parts.append(
                f"<line x1='{x(float(s['t'])):.1f}' x2='{x(float(s['t'])):.1f}' "
                f"y1='{height - pad_b - 10}' y2='{height - pad_b}' stroke='#dc2626' "
                "stroke-width='1.4'/>"
            )
    parts.append(
        f"<text x='{pad_l}' y='{height - 8}' font-size='10' fill='#64748b'>0 s</text>"
        f"<text x='{width - pad_r}' y='{height - 8}' font-size='10' text-anchor='end' "
        f"fill='#64748b'>{t_max:.0f} s · RTT ms · red = loss</text>"
    )
    parts.append("</svg>")
    # Legend outside the SVG so labels never collide.
    seen = set()
    legend_html = []
    for short, full, color in legend_items:
        if short in seen:
            continue
        seen.add(short)
        legend_html.append(
            f"<span style='display:inline-flex;align-items:center;gap:6px;"
            f"margin:0 12px 0 0;font-size:12px;color:#334155'>"
            f"<span style='width:12px;height:12px;border-radius:3px;background:{color};"
            f"border:1px solid #cbd5e1'></span>"
            f"<b>{escape(short)}</b>&nbsp;{escape(full)}</span>"
        )
    legend = (
        f"<div style='display:flex;flex-wrap:wrap;gap:6px 4px;margin:8px 0 0'>"
        f"{''.join(legend_html)}</div>"
        if legend_html
        else ""
    )
    return "".join(parts) + legend


def _enable_scan_block(payload: dict) -> str:
    flow = payload.get("enable_scan") or {}
    ping = flow.get("ping") or {}
    if not flow:
        return ""
    phases = list(ping.get("phases") or [])
    auto = flow.get("auto_switch")
    start_ch = flow.get("start_channel")
    best = flow.get("best_after_scan") or []
    dur = flow.get("scan_duration_s")
    if auto:
        verdict_box = (
            "<div class='ok-box'><strong>First switch after DCS enable</strong>"
            f"<p>DCS moved <b>{escape(str(start_ch))} → {escape(str(auto.get('to')))}</b> "
            f"by itself <b>{escape(str(auto.get('after_scan_complete_s')))}s</b> after the "
            "background scan completed (no PER needed).</p></div>"
        )
    else:
        verdict_box = (
            "<div class='bad-box'><strong>First switch after DCS enable</strong>"
            f"<p>DCS was enabled on ch <b>{escape(str(start_ch))}</b> and did <b>not</b> "
            f"auto-switch to the best channel ({escape(', '.join(str(c) for c in best[:1]) or '—')}) "
            f"within {escape(str(flow.get('auto_switch_wait_s')))}s of the scan completing. "
            "The first switch needed PER stress.</p></div>"
        )

    ex = flow.get("exhaust_auto_switch")
    if flow.get("exhaust_auto_switch") is not None or "exhaust_auto_switch" in flow:
        if ex:
            verdict_box += (
                "<div class='ok-box'><strong>Switch after Channels Exhausted → re-scan</strong>"
                f"<p>DCS moved <b>{escape(str(ex.get('from')))} → {escape(str(ex.get('to')))}</b> "
                f"automatically {escape(str(ex.get('after_scan_complete_s')))}s after the "
                "re-triggered scan completed.</p></div>"
            )
        else:
            verdict_box += (
                "<div class='bad-box'><strong>Switch after Channels Exhausted → re-scan</strong>"
                "<p>The re-triggered scan did not result in an automatic channel switch.</p></div>"
            )

    def _cell(v) -> str:
        return escape(str(v if v is not None else "—"))

    rows = []
    for p in phases:
        st = p.get("stats") or {}
        label = _PHASE_LABELS.get(p.get("name"), (str(p.get("name")), str(p.get("name")), ""))[1]
        window = (
            f"{p.get('start_rel_s')}–{p.get('end_rel_s')} s"
            if p.get("start_rel_s") is not None
            else "—"
        )
        rows.append(
            "<tr>"
            f"<td>{escape(label)}</td><td>{escape(window)}</td>"
            f"<td>{_cell(p.get('duration_s'))}</td><td>{_cell(st.get('count'))}</td>"
            f"<td>{_cell(st.get('loss_pct'))}</td><td>{_cell(st.get('rtt_avg_ms'))}</td>"
            f"<td>{_cell(st.get('rtt_min_ms'))}</td><td>{_cell(st.get('rtt_max_ms'))}</td>"
            f"<td>{_cell(st.get('variation_pct'))}</td>"
            f"<td>{_cell(p.get('rtt_delta_vs_disabled_pct'))}</td>"
            "</tr>"
        )
    phase_table = (
        "<table class='sample-table'><thead><tr>"
        "<th>Phase</th><th>Window</th><th>Secs</th><th>Pings</th><th>Loss %</th>"
        "<th>RTT avg ms</th><th>min</th><th>max</th><th>Variation %</th>"
        "<th>Avg RTT vs DCS-off %</th></tr></thead>"
        f"<tbody>{''.join(rows) or '<tr><td colspan=10>No phases</td></tr>'}</tbody></table>"
    )
    scan_phase = next((p for p in phases if p.get("name") == "dcs_scan_running"), {})
    scan_stats = scan_phase.get("stats") or {}
    cards = f"""
      <div class="timeline">
        <div class="step"><div class="k">Flow start</div>
          <div class="v" style="font-size:14px">{escape(str(flow.get('flow_start') or '—'))}</div>
          <div class="muted">primary parked on ch {escape(str(start_ch))}</div></div>
        <div class="step"><div class="k">Scan duration</div>
          <div class="v">{escape(str(dur if dur is not None else '—'))}s</div>
          <div class="muted">started → completed (DUT log)</div></div>
        <div class="step"><div class="k">Ping loss during scan</div>
          <div class="v">{escape(str(scan_stats.get('loss_pct') if scan_stats.get('loss_pct') is not None else '—'))}%</div>
          <div class="muted">BTS → CPE, 1 ping/s</div></div>
        <div class="step"><div class="k">RTT variation during scan</div>
          <div class="v">{escape(str(scan_stats.get('variation_pct') if scan_stats.get('variation_pct') is not None else '—'))}%</div>
          <div class="muted">(max−min)/avg</div></div>
        <div class="step"><div class="k">Best-3 after scan</div>
          <div class="v" style="font-size:15px">{escape(', '.join(str(c) for c in best) or '—')}</div>
          <div class="muted">HT80</div></div>
      </div>"""
    return f"""
    <section class="panel span-12">
      <div class="panel-head"><h2>DCS enable → scan: primary BTS→CPE ping</h2></div>
      <p class="muted">Sequence: DCS disabled → primary set to ch {escape(str(start_ch))} → time noted →
      ping started → DCS enabled (triggers a scan) → scan → scan completed → automatic switch check.</p>
      {cards}
      {verdict_box}
      <div class="figure-stack">{_ping_svg(ping)}</div>
      <h3 class="section-sub">Ping by phase</h3>
      {phase_table}
      <p class="muted">Scan start: <code>{escape(str(flow.get('scan_start_line') or '—'))}</code><br/>
      Scan done: <code>{escape(str(flow.get('scan_done_line') or '—'))}</code></p>
    </section>
    """


def write_ddrs_campaign_report(payload: dict, path: Path) -> Path:
    when = payload.get("executed_at") or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    verdict = str(payload.get("verdict") or "—")
    tone = "ok" if verdict == "PASS" else "bad"
    best = list(payload.get("best_ht80") or [])
    monitor = payload.get("monitor") or {}
    samples = list(monitor.get("samples") or [])
    seen = monitor.get("channels_seen") or payload.get("channels_seen") or []
    failures = list(payload.get("failures") or [])
    ui = payload.get("ui_logs") or {}
    shots = dict(ui.get("shots") or {})
    bw_val = payload.get("bw_validation") or (payload.get("device_best") or {}).get("bw_validation") or {}
    confirms = list(payload.get("exhaust_confirmations") or [])
    need_conf = int(payload.get("exhaust_confirmations_required") or 2)
    hops = list(payload.get("hops") or [])
    hop_target = int(payload.get("hop_target") or 3)
    flow = payload.get("enable_scan") or {}
    bg = payload.get("background_scan") or {}
    scan_ping = payload.get("scan_ping") or {}
    segments = _hop_segments(samples, hops)

    # ---- story 1: DCS trigger on enable ----
    scan_ok = bool(flow.get("scan_done_line") or flow.get("scan_duration_s"))
    auto_en = flow.get("auto_switch")
    ping = flow.get("ping") or {}
    scan_phase = next(
        (p for p in (ping.get("phases") or []) if p.get("name") == "dcs_scan_running"),
        {},
    )
    scan_stats = scan_phase.get("stats") or {}
    trigger_blurb = (
        f"Enable DCS on ch {flow.get('start_channel', '—')} → background scan "
        f"{flow.get('scan_duration_s', '—')}s"
        + (
            f" · during-scan ping loss {scan_stats.get('loss_pct')}%"
            if scan_stats.get("loss_pct") is not None
            else ""
        )
    )
    scan_log_pre = (
        "<pre class='log-block'>"
        + escape(str(flow.get("scan_start_line") or ""))
        + "\n"
        + escape(str(flow.get("scan_done_line") or ""))
        + "</pre>"
    )
    ping_proof = _enable_scan_block(payload).replace(
        '<section class="panel span-12">', "<div>"
    ).replace("</section>", "</div>")
    trigger_body = f"""
      <p class="one-liner">DCS was <b>enabled</b>; the radio started a background scan
      and finished it in <b>{escape(str(flow.get('scan_duration_s') or '—'))}s</b>.
      Best-3 after the scan: <b>{escape(', '.join(str(c) for c in (flow.get('best_after_scan') or best) or []) or '—')}</b>.</p>
      <div class="metric-row">
        {_metric("Start channel", flow.get("start_channel"))}
        {_metric("Scan duration", f"{flow.get('scan_duration_s') or '—'}s")}
        {_metric("Ping loss in scan", f"{scan_stats.get('loss_pct') if scan_stats.get('loss_pct') is not None else '—'}%")}
        {_metric("RTT variation", f"{scan_stats.get('variation_pct') if scan_stats.get('variation_pct') is not None else '—'}%")}
        {_metric("Auto-switch after enable", "yes" if auto_en else "no (needed PER)")}
      </div>
      {_proof("Ping chart & phases", ping_proof)}
      {_proof("Scan log lines", scan_log_pre)}
    """

    # ---- exhaustion ----
    exh_ok = len(confirms) >= need_conf and bool(payload.get("re_dcs"))
    exh_auto = flow.get("exhaust_auto_switch")
    dur = bg.get("duration_s")
    if dur is None:
        dur = scan_ping.get("background_scan_duration_s")
    confirm_rows = "".join(
        "<tr>"
        f"<td>{escape(str(c.get('index')))}</td>"
        f"<td>{escape(str(c.get('t')))}s</td>"
        f"<td><code>{escape(str(c.get('sample_hit') or ''))}</code></td>"
        "</tr>"
        for c in confirms
    ) or "<tr><td colspan='3'>None</td></tr>"
    exh_body = f"""
      <p class="one-liner">After {hop_target} hops, PER on the last best channel triggered
      <b>Channels Exhausted</b> and DCS started a new background scan
      ({escape(str(dur if dur is not None else '—'))}s).</p>
      <div class="metric-row">
        {_metric("Confirmations", f"{len(confirms)} / {need_conf}")}
        {_metric("Re-scan duration", f"{dur if dur is not None else '—'}s")}
        {_metric("Best-3 after rescan", ", ".join(str(c) for c in (payload.get("best_ht80_after_rescan") or []) or ["—"]))}
      </div>
      {_proof("Confirmation log lines", f"<table class='sample-table'><thead><tr><th>#</th><th>t</th><th>Log</th></tr></thead><tbody>{confirm_rows}</tbody></table>")}
    """
    if exh_auto:
        exh_body += f"""
          <div class="ok-box"><strong>Auto-switch after exhaustion re-scan</strong>
          <p>DCS moved <b>{escape(str(exh_auto.get('from')))} → {escape(str(exh_auto.get('to')))}</b>
          automatically {escape(str(exh_auto.get('after_scan_complete_s')))}s after the re-scan
          completed.</p>
          <p class="muted"><code>{escape(str(exh_auto.get('log_line') or ''))}</code></p></div>
        """
    elif "exhaust_auto_switch" in flow:
        exh_body += (
            "<div class='bad-box'><strong>Auto-switch after exhaustion re-scan</strong>"
            "<p>Re-scan completed but DCS did not auto-switch within the watch window.</p></div>"
        )

    # ---- BW check ----
    bw_ok = bool(bw_val.get("ok", True))
    device_best = payload.get("device_best") or {}
    if not device_best.get("rows") and best:
        device_best = {
            "oper_bw": 80,
            "scan_type": "DCS",
            "bw_validation": bw_val,
            "rows": [
                {"label": "20 MHz", "bandwidth": "HT20", "channels": []},
                {"label": "40 MHz", "bandwidth": "HT40", "channels": []},
                {"label": "80 MHz", "bandwidth": "HT80", "channels": list(best)},
                {"label": "160 MHz", "bandwidth": "HT160", "channels": []},
            ],
        }
    if bw_val and "bw_validation" not in device_best:
        device_best = {**device_best, "bw_validation": bw_val}
    bw_body = (
        "<p class='one-liner'>Each BW best list only contains centres allowed for that BW "
        "(no 20 MHz-only centres in 40/80/160).</p>"
        if bw_ok
        else "<p class='one-liner'>Invalid centres found in the best-channel lists.</p>"
    )
    bw_body += _proof("Best-channel table", _device_best_table(device_best))
    best_ui = _shot_html(
        str(shots.get("best_channels_ui") or shots.get("spectrum_page") or ""),
        "Best Channel List (LuCI)",
    )
    if best_ui:
        bw_body += _proof("LuCI screenshot", best_ui)

    # ---- assemble story ----
    story: list[str] = []
    step = 1
    story.append(
        _story_card(
            step,
            "DCS trigger (enable)",
            trigger_blurb,
            ok=scan_ok,
            warn=scan_ok and not auto_en,
            body=trigger_body,
            open_=True,
        )
    )
    step += 1

    hop_source = segments or [
        {
            "hop": h,
            "samples": [],
            "peak_per": None,
            "min_mcs": None,
            "start_mcs": None,
            "per_at_switch": None,
        }
        for h in hops
    ]
    for i, seg in enumerate(hop_source):
        hop = seg["hop"]
        fr, to = hop.get("from"), hop.get("to")
        peak = seg.get("peak_per")
        min_mcs = seg.get("min_mcs")
        start_mcs = seg.get("start_mcs")
        blurb = (
            f"{fr} → {to} in {hop.get('elapsed_s') or '—'}s"
            f" · PER peaked {peak if peak is not None else '—'}%"
            f" · MCS {start_mcs if start_mcs is not None else '—'} → {min_mcs if min_mcs is not None else '—'}"
        )
        body = f"""
          <p class="one-liner">Under stress, PER climbed
          (peak <b>{escape(str(peak if peak is not None else '—'))}%</b>) and MCS dropped
          from <b>{escape(str(start_mcs if start_mcs is not None else '—'))}</b>
          to <b>{escape(str(min_mcs if min_mcs is not None else '—'))}</b>,
          then DCS switched <b>{escape(str(fr))} → {escape(str(to))}</b>.</p>
          <div class="metric-row">
            {_metric("From → To", f"{fr} → {to}")}
            {_metric("Elapsed", f"{hop.get('elapsed_s') or '—'}s")}
            {_metric("Peak PER", f"{peak if peak is not None else '—'}%")}
            {_metric("PER near switch", f"{seg.get('per_at_switch') if seg.get('per_at_switch') is not None else '—'}%")}
            {_metric("MCS path", f"{start_mcs} → {min_mcs}")}
            {_metric("Saw MCS0", "yes" if hop.get("saw_mcs0") else "no")}
          </div>
          {_per_mcs_svg(list(seg.get("samples") or []), title=f"Hop {hop.get('index')}: PER & MCS before switch")}
        """
        hop_shots = ""
        for k, v in shots.items():
            if f"hop{hop.get('index')}" in k.lower() or f"{fr}_to_{to}" in str(k):
                hop_shots += _shot_html(str(v), k.replace("_", " "))
        if hop_shots:
            body += _proof("Screenshots for this hop", hop_shots)
        story.append(
            _story_card(
                step,
                f"DCS channel switch #{hop.get('index')}",
                blurb,
                ok=True,
                body=body,
                open_=(i == 0),
            )
        )
        step += 1

    story.append(
        _story_card(
            step,
            "DCS exhaustion → re-trigger",
            f"{len(confirms)}/{need_conf} confirmations · re-scan {dur if dur is not None else '—'}s"
            + (
                f" · then auto {exh_auto.get('from')}→{exh_auto.get('to')}"
                if exh_auto
                else ""
            ),
            ok=exh_ok and (bool(exh_auto) if "exhaust_auto_switch" in flow else exh_ok),
            body=exh_body,
            open_=True,
        )
    )
    step += 1
    story.append(
        _story_card(
            step,
            "Best-channel BW check",
            "allowed centres only" if bw_ok else f"{len(bw_val.get('issues') or [])} invalid centres",
            ok=bw_ok,
            body=bw_body,
        )
    )

    # ---- appendix (collapsed) ----
    spectrum_graph = (
        _shot_html(str(shots.get("spectrum_graph") or ""), "Spectrum graph")
        or _shot_html(str(shots.get("spectrum_page") or ""), "Spectrum page")
    )
    wireless_shot = (
        shots.get("device_logs")
        or shots.get("wireless")
        or next((v for k, v in shots.items() if "wireless" in k.lower()), "")
    )
    ddrs_shot = (
        shots.get("device_ddrs_logs")
        or shots.get("ddrs")
        or next(
            (v for k, v in shots.items() if "ddrs" in k.lower() and "wireless" not in k.lower()),
            "",
        )
    )
    appendix_inner = ""
    if spectrum_graph:
        appendix_inner += spectrum_graph
    appendix_inner += _shot_html(str(wireless_shot), "Wireless events")
    appendix_inner += _shot_html(str(ddrs_shot), "DDRS events")
    other = []
    used = {
        str(shots.get("spectrum_graph") or ""),
        str(shots.get("spectrum_page") or ""),
        str(shots.get("best_channels_ui") or ""),
        str(wireless_shot or ""),
        str(ddrs_shot or ""),
    }
    for key, shot_path in shots.items():
        if not shot_path or str(shot_path) in used:
            continue
        if any(tok in key for tok in ("hop", "final", "baseline", "redcs")):
            block = _shot_html(str(shot_path), key.replace("_", " "))
            if block:
                other.append(block)
    if other:
        appendix_inner += "".join(other)
    appendix_inner += (
        f"<h3 class='section-sub'>Device log tails</h3>"
        f"<pre class='log-block'>{escape(str(payload.get('wireless_log_tail') or ''))}</pre>"
        f"<pre class='log-block'>{escape(str(payload.get('ddrs_log_tail') or ''))}</pre>"
        f"<pre class='log-block'>{escape(str(payload.get('dmesg_tail') or ''))}</pre>"
    )
    if failures:
        fail_box = (
            "<div class='bad-box'><strong>Failures</strong><ul>"
            + "".join(f"<li>{escape(str(x))}</li>" for x in failures)
            + "</ul></div>"
        )
    else:
        fail_box = ""

    hop_path = " → ".join(
        [str(hops[0]["from"])] + [str(h["to"]) for h in hops] if hops else []
    ) or "—"
    summary_line = (
        f"{verdict}: DCS trigger ✓ · hops {hop_path} · "
        f"exhaustion {len(confirms)}/{need_conf}"
        + (
            f" · post-exhaust auto {exh_auto.get('from')}→{exh_auto.get('to')}"
            if exh_auto
            else ""
        )
    )

    logo = senao_logo_src()
    page = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width, initial-scale=1"/>
  <title>UBR DDRS / DCS Exhaust Validation</title>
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
              <h1>DDRS/DCS</h1>
            </div>
          </div>
          <div class="hero-meta">
            <span class="meta-chip">primary {escape(str(payload.get('primary') or ''))}</span>
            <span class="meta-chip">secondary {escape(str(payload.get('secondary') or ''))}</span>
            <span class="meta-chip">{escape(str(payload.get('stand') or ''))}</span>
          </div>
        </div>
        <div class="hero-status">
          <div class="hero-badge {tone}">{escape(verdict)}</div>
          <div class="hero-time">{escape(str(when))}</div>
        </div>
      </div>
    </div>
  </header>
  <main class="grid">
    <section class="panel span-12">
      {fail_box}
      <div class="story">
        {''.join(story)}
      </div>
    </section>
    <section class="panel span-12">
      {_proof("Screenshots & logs", appendix_inner)}
    </section>
  </main>
</body>
</html>
"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(page, encoding="utf-8")
    return path

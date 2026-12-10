"""HTML report for Co-Channel / Half-BW Overlap / Adjacent-Channel Interference.

Self-contained offline HTML + inline SVG report (no Grafana server required):
  1. Clean header card with Senao branding, run metadata chips, and channel alerts.
  2. 5-card KPI strip (Baseline, Co-Channel, Half-BW Overlap, Adjacent, Adjacent + Guard).
  3. Visual Spectrum Plot (SVG) with Primary, Secondary, hatched Overlap band,
     green Guard Band indicator, and right-side Throughput + Overlap cards.
  4. At-a-glance summary table + Throughput comparison bar chart.
  5. Compact overlaid time-series graphs (Throughput, OBSS, Chan Util, PER, Latency).
"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from typing import Any

from utils.grafana_matrix_report import _REPORT_CSS
from utils.senao_branding import senao_logo_src

CASE_COLORS = {
    "baseline": "#0ea5e9",       # sky blue
    "cochannel": "#ef4444",      # red
    "half_bw": "#f59e0b",        # amber
    "adjacent": "#10b981",       # emerald
    "adjacent_guard": "#8b5cf6", # violet
    "full_bw_gap": "#06b6d4",    # cyan
}

_EXTRA_CSS = """
    body {
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
    }
    .page {
      max-width: 1220px;
      margin: 0 auto;
      padding: 22px 24px 48px;
    }

    /* Clean modern header */
    .hero {
      background: linear-gradient(135deg, #0f172a 0%, #1e293b 62%, #0c4a6e 100%);
      color: #f8fafc;
      border-radius: 16px;
      padding: 22px 26px 20px;
      margin-bottom: 18px;
      box-shadow: 0 8px 24px rgba(15, 23, 42, 0.14);
    }
    .hero-top {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 16px;
      margin-bottom: 12px;
    }
    .brand-pill {
      display: inline-flex;
      align-items: center;
      background: #ffffff;
      padding: 5px 12px;
      border-radius: 10px;
      box-shadow: 0 2px 6px rgba(0, 0, 0, 0.15);
    }
    .brand-logo {
      height: 24px;
      width: auto;
      display: block;
    }
    .hero h1 {
      margin: 0 0 12px;
      font-size: 23px;
      font-weight: 700;
      letter-spacing: -0.015em;
      color: #ffffff;
      line-height: 1.25;
    }
    .meta-row {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
    }
    .meta-chip {
      display: inline-flex;
      align-items: center;
      padding: 4px 11px;
      border-radius: 999px;
      font-size: 12px;
      font-weight: 600;
      background: rgba(255, 255, 255, 0.12);
      border: 1px solid rgba(255, 255, 255, 0.20);
      color: #e2e8f0;
    }
    .badge {
      display: inline-flex;
      align-items: center;
      padding: 5px 13px;
      border-radius: 999px;
      font-size: 12px;
      font-weight: 700;
      letter-spacing: 0.04em;
      text-transform: uppercase;
    }
    .badge-pass {
      background: #dcfce7;
      border: 1px solid #86efac;
      color: #166534;
    }

    .overview-strip {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
      gap: 12px;
      margin-bottom: 18px;
    }
    .ov-card {
      background: #fff;
      border: 1px solid var(--line);
      border-radius: 12px;
      padding: 14px 16px;
    }
    .ov-label {
      font-size: 11.5px;
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: 0.04em;
      color: var(--muted);
      margin-bottom: 6px;
    }
    .ov-val {
      font-size: 24px;
      font-weight: 800;
      color: var(--ink);
      font-variant-numeric: tabular-nums;
      line-height: 1.15;
    }
    .ov-sub {
      margin-top: 5px;
      font-size: 12px;
      color: var(--muted);
    }
    .ov-card.tone-ok     { border-left: 4px solid #10b981; }
    .ov-card.tone-guard  { border-left: 4px solid #8b5cf6; }
    .ov-card.tone-gap    { border-left: 4px solid #06b6d4; }
    .ov-card.tone-warn   { border-left: 4px solid #f59e0b; }
    .ov-card.tone-bad    { border-left: 4px solid #ef4444; }
    .ov-card.tone-info   { border-left: 4px solid #0ea5e9; }

    .sample-banner {
      margin: 0 0 14px;
      padding: 11px 16px;
      border-radius: 12px;
      background: #fef3c7;
      border: 1px solid #f59e0b;
      color: #92400e;
      font-size: 13.5px;
      font-weight: 600;
    }
    .alert-banner {
      margin: 0 0 14px;
      padding: 11px 16px;
      border-radius: 12px;
      background: #fff7ed;
      border: 1px solid #fb923c;
      border-left: 5px solid #ea580c;
      color: #9a3412;
      font-size: 13.5px;
      font-weight: 600;
    }

    table.simple {
      width: 100%;
      border-collapse: separate;
      border-spacing: 0;
      border: 1px solid var(--line);
      border-radius: 12px;
      overflow: hidden;
      background: #fff;
    }
    table.simple th, table.simple td {
      padding: 13px 12px;
      text-align: center;
      vertical-align: middle;
      font-variant-numeric: tabular-nums;
      border-bottom: 1px solid var(--line);
      font-size: 13px;
      white-space: nowrap;
    }
    table.simple tbody tr:nth-child(even) {
      background: #fafbfd;
    }
    table.simple th {
      background: #f1f5f9;
      color: #475569;
      font-size: 11px;
      text-transform: uppercase;
      letter-spacing: .05em;
      font-weight: 700;
    }
    table.simple tr:last-child td { border-bottom: 0; }
    table.simple td.left, table.simple th.left {
      text-align: left;
      padding-left: 16px;
      white-space: normal;
      min-width: 175px;
    }

    .dot {
      display: inline-block;
      width: 9px;
      height: 9px;
      border-radius: 50%;
      margin-right: 7px;
      vertical-align: middle;
    }
    .pill {
      display: inline-block;
      padding: 2px 9px;
      border-radius: 999px;
      font-size: 11.5px;
      font-weight: 700;
    }
    .pill-ok    { background: #dcfce7; color: #166534; }
    .pill-guard { background: #ede9fe; color: #5b21b6; }
    .pill-warn  { background: #fef3c7; color: #92400e; }
    .pill-bad   { background: #fee2e2; color: #991b1b; }
    .pill-info  { background: #e0f2fe; color: #075985; }
    .lat-missing {
      background: #fee2e2 !important;
      color: #991b1b !important;
      font-weight: 700;
    }

    .grid-2 {
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 16px;
    }
    @media (max-width: 960px) {
      .grid-2 { grid-template-columns: 1fr; }
    }
    .chart-card {
      background: #fff;
      border: 1px solid var(--line);
      border-radius: 14px;
      padding: 16px 18px;
      margin-bottom: 16px;
    }
    .grid-2 .chart-card { margin-bottom: 0; }
    .grid-2 { margin-bottom: 16px; }
    .chart-title {
      margin: 0 0 4px;
      font-size: 15px;
      font-weight: 700;
      color: var(--ink);
    }
    .chart-sub {
      margin: 0 0 12px;
      font-size: 12.5px;
      color: var(--muted);
    }
    .legend {
      display: flex;
      flex-wrap: wrap;
      gap: 12px;
      margin-bottom: 8px;
      font-size: 12px;
      color: var(--muted);
    }
    .legend-item {
      display: inline-flex;
      align-items: center;
      gap: 6px;
    }
    .swatch {
      display: inline-block;
      width: 12px;
      height: 9px;
      border-radius: 3px;
    }
    .sub-val {
      display: block;
      font-size: 11px;
      color: var(--muted);
      margin-top: 2px;
    }
"""


def ch_to_freq_mhz(ch: int) -> float:
    """5 GHz channel number to center frequency in MHz (5000 + 5 * ch)."""
    return 5000.0 + 5.0 * int(ch)


def channel_band(ch: int, bw_mhz: float) -> tuple[float, float, float]:
    """Return (low_mhz, center_mhz, high_mhz) for a channel and operating BW."""
    center = ch_to_freq_mhz(ch)
    half = float(bw_mhz) / 2.0
    return (center - half, center, center + half)


def compute_overlap_mhz(
    p_ch: int, p_bw: float, s_ch: int | None, s_bw: float | None
) -> tuple[float, float]:
    """Return (overlap_mhz, overlap_pct_of_primary)."""
    if s_ch is None or not s_bw:
        return (0.0, 0.0)
    p_lo, _, p_hi = channel_band(p_ch, p_bw)
    s_lo, _, s_hi = channel_band(s_ch, s_bw)
    ov = max(0.0, min(p_hi, s_hi) - max(p_lo, s_lo))
    pct = (ov / float(p_bw)) * 100.0 if p_bw > 0 else 0.0
    return (ov, pct)


def compute_guard_mhz(
    p_ch: int, p_bw: float, s_ch: int | None, s_bw: float | None
) -> float:
    """Return positive guard-band gap in MHz between non-overlapping channels (0 if overlapping/touching)."""
    if s_ch is None or not s_bw:
        return 0.0
    p_lo, _, p_hi = channel_band(p_ch, p_bw)
    s_lo, _, s_hi = channel_band(s_ch, s_bw)
    return max(0.0, max(p_lo, s_lo) - min(p_hi, s_hi))


def _fmt(v: Any, digits: int = 1, suffix: str = "") -> str:
    if v is None:
        return "—"
    try:
        return f"{float(v):.{digits}f}{suffix}"
    except (TypeError, ValueError):
        return str(v)


def _svg_spectrum_plot(cases: list[dict[str, Any]], baseline_mbps: float) -> str:
    """Visual spectrum diagram with clean non-overlapping labels + right-side throughput cards."""
    freqs: list[float] = []
    for c in cases:
        p_lo, _, p_hi = channel_band(c["primary_ch"], c["primary_bw_mhz"])
        freqs.extend([p_lo, p_hi])
        if c.get("secondary_ch") is not None and c.get("secondary_bw_mhz"):
            s_lo, _, s_hi = channel_band(c["secondary_ch"], c["secondary_bw_mhz"])
            freqs.extend([s_lo, s_hi])
    bw_ref = float(cases[0].get("primary_bw_mhz") or 80)
    pad_mhz = 10.0 if bw_ref <= 40 else 15.0
    f_min = math.floor((min(freqs) - pad_mhz) / 10.0) * 10.0
    f_max = math.ceil((max(freqs) + pad_mhz) / 10.0) * 10.0

    W = 1180
    left_pad = 242     # plenty of room so text never touches the first grid line
    right_pad = 258    # room for Overlap/Guard badge + Throughput card
    top_pad = 24
    row_h = 84
    bottom_pad = 46
    plot_w = W - left_pad - right_pad
    H = top_pad + len(cases) * row_h + bottom_pad

    def _band_label(prefix: str, ch: int, bw: float, lo: float, hi: float, box_w: float) -> tuple[str, float]:
        if box_w >= 190:
            return f"{prefix} Ch {ch} ({int(bw)}M · {int(lo)}–{int(hi)})", 11.0
        if box_w >= 135:
            return f"{prefix} Ch {ch} ({int(lo)}–{int(hi)})", 10.5
        if box_w >= 88:
            return f"{prefix} Ch {ch} ({int(bw)}M)", 10.0
        return f"{prefix} {ch}", 9.5

    def x_of(freq: float) -> float:
        return left_pad + ((freq - f_min) / max(1.0, (f_max - f_min))) * plot_w

    parts: list[str] = [
        f'<svg viewBox="0 0 {W} {H}" width="100%" style="display:block;max-height:{H}px" '
        f'xmlns="http://www.w3.org/2000/svg">',
        "<defs>",
        '  <pattern id="ovHatch" width="8" height="8" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">',
        '    <rect width="8" height="8" fill="#ef4444" fill-opacity="0.24"/>',
        '    <line x1="0" y1="0" x2="0" y2="8" stroke="#dc2626" stroke-width="2.5" stroke-opacity="0.65"/>',
        "  </pattern>",
        f'  <clipPath id="leftLabelClip"><rect x="0" y="0" width="{left_pad - 14}" height="{H}"/></clipPath>',
        "</defs>",
    ]

    # Plot area background so grid lines stay strictly inside the spectrum plot
    parts.append(
        f'<rect x="{left_pad}" y="{top_pad - 6}" width="{plot_w}" height="{len(cases) * row_h + 6}" '
        f'rx="8" fill="#fafcff" stroke="#e2e7ee" stroke-width="1"/>'
    )

    # Frequency grid lines every 20 MHz (strictly inside plot area)
    f = f_min
    while f <= f_max + 0.1:
        x = x_of(f)
        if x > left_pad + 1 and x < left_pad + plot_w - 1:
            major = (int(round(f)) % 40) == 0
            stroke = "#cbd5e1" if major else "#eef2f7"
            parts.append(
                f'<line x1="{x:.1f}" y1="{top_pad - 6}" x2="{x:.1f}" y2="{H - bottom_pad}" '
                f'stroke="{stroke}" stroke-width="1"/>'
            )
            if major:
                parts.append(
                    f'<text x="{x:.1f}" y="{H - bottom_pad + 18}" text-anchor="middle" '
                    f'font-size="11" fill="#64748b">{int(round(f))} MHz</text>'
                )
                ch_num = int(round((f - 5000.0) / 5.0))
                parts.append(
                    f'<text x="{x:.1f}" y="{H - bottom_pad + 32}" text-anchor="middle" '
                    f'font-size="10" fill="#94a3b8">ch {ch_num}</text>'
                )
        f += 20.0

    # Rows per case
    for idx, c in enumerate(cases):
        y0 = top_pad + idx * row_h
        mid_y = y0 + row_h / 2
        if idx > 0:
            parts.append(
                f'<line x1="8" y1="{y0}" x2="{W - 8}" y2="{y0}" stroke="#e2e7ee" stroke-dasharray="4 4"/>'
            )

        color = CASE_COLORS.get(c["key"], "#64748b")
        # Left case label (clipped cleanly before left_pad)
        parts.append(
            f'<g clip-path="url(#leftLabelClip)">'
            f'<circle cx="14" cy="{mid_y - 8:.1f}" r="5" fill="{color}"/>'
            f'<text x="26" y="{mid_y - 4:.1f}" font-size="12.5" font-weight="700" fill="#1e293b">'
            f'{escape(c["label"])}</text>'
            f'<text x="26" y="{mid_y + 13:.1f}" font-size="11" fill="#64748b">'
            f'{escape(c.get("subtitle", ""))}</text>'
            f"</g>"
        )

        # Primary channel block (upper half)
        p_ch = int(c["primary_ch"])
        p_bw = float(c["primary_bw_mhz"])
        p_lo, _, p_hi = channel_band(p_ch, p_bw)
        px1, px2 = x_of(p_lo), x_of(p_hi)
        pw = max(2.0, px2 - px1)
        py, ph = y0 + 12, 26
        p_txt, p_fs = _band_label("Pri", int(p_ch), p_bw, p_lo, p_hi, pw)
        parts.append(
            f'<rect x="{px1:.1f}" y="{py:.1f}" width="{pw:.1f}" height="{ph}" '
            f'rx="5" fill="#0ea5e9" fill-opacity="0.22" stroke="#0284c7" stroke-width="1.8"/>'
            f'<text x="{(px1 + px2) / 2:.1f}" y="{py + 17:.1f}" text-anchor="middle" '
            f'font-size="{p_fs}" font-weight="700" fill="#0369a1">'
            f'{p_txt}</text>'
        )

        # Secondary channel block (lower half)
        s_ch = c.get("secondary_ch")
        s_bw = c.get("secondary_bw_mhz")
        ov_mhz, ov_pct = compute_overlap_mhz(p_ch, p_bw, s_ch, s_bw)
        guard_mhz = compute_guard_mhz(p_ch, p_bw, s_ch, s_bw)

        if s_ch is not None and s_bw:
            s_lo, _, s_hi = channel_band(int(s_ch), float(s_bw))
            sx1, sx2 = x_of(s_lo), x_of(s_hi)
            sw = max(2.0, sx2 - sx1)
            sy, sh = y0 + 44, 26
            s_txt, s_fs = _band_label("Sec", int(s_ch), float(s_bw), s_lo, s_hi, sw)
            parts.append(
                f'<rect x="{sx1:.1f}" y="{sy:.1f}" width="{sw:.1f}" height="{sh}" '
                f'rx="5" fill="#f59e0b" fill-opacity="0.24" stroke="#d97706" stroke-width="1.8"/>'
                f'<text x="{(sx1 + sx2) / 2:.1f}" y="{sy + 17:.1f}" text-anchor="middle" '
                f'font-size="{s_fs}" font-weight="700" fill="#92400e">'
                f'{s_txt}</text>'
            )

            # Shaded overlap zone
            if ov_mhz > 0:
                ov_lo = max(p_lo, s_lo)
                ov_hi = min(p_hi, s_hi)
                ox1, ox2 = x_of(ov_lo), x_of(ov_hi)
                parts.append(
                    f'<rect x="{ox1:.1f}" y="{py - 2:.1f}" width="{max(2.0, ox2 - ox1):.1f}" '
                    f'height="{(sy + sh) - py + 4:.1f}" rx="4" '
                    f'fill="url(#ovHatch)" stroke="#dc2626" stroke-width="1.5" stroke-dasharray="4 2"/>'
                )
            elif guard_mhz > 0:
                # Subtle violet guard-band highlight between the two blocks
                g_lo = min(p_hi, s_hi)
                g_hi = max(p_lo, s_lo)
                gx1, gx2 = x_of(g_lo), x_of(g_hi)
                parts.append(
                    f'<rect x="{gx1:.1f}" y="{py:.1f}" width="{max(2.0, gx2 - gx1):.1f}" '
                    f'height="{(sy + sh) - py:.1f}" rx="3" '
                    f'fill="#8b5cf6" fill-opacity="0.14" stroke="#7c3aed" stroke-width="1.2" stroke-dasharray="3 2"/>'
                    f'<text x="{(gx1 + gx2) / 2:.1f}" y="{mid_y + 4:.1f}" text-anchor="middle" '
                    f'font-size="10" font-weight="700" fill="#5b21b6">+{int(round(guard_mhz))}M</text>'
                )
        else:
            parts.append(
                f'<text x="{(px1 + px2) / 2:.1f}" y="{y0 + 61:.1f}" text-anchor="middle" '
                f'font-size="11" font-style="italic" fill="#94a3b8">Secondary link OFF (baseline)</text>'
            )

        # Right-side 1: Overlap / Guard badge
        rx1 = W - right_pad + 12
        if s_ch is None:
            badge_bg, badge_fg, b_txt, b_sub = "#e0f2fe", "#075985", "Baseline", "No interferer"
        elif ov_pct >= 99.0:
            badge_bg, badge_fg, b_txt, b_sub = "#fee2e2", "#991b1b", f"{int(ov_mhz)}M (100%)", "Co-Channel"
        elif ov_pct > 0.0:
            badge_bg, badge_fg, b_txt, b_sub = "#fef3c7", "#92400e", f"{int(ov_mhz)}M ({int(round(ov_pct))}%)", "Partial Overlap"
        elif guard_mhz > 0:
            badge_bg, badge_fg, b_txt, b_sub = "#ede9fe", "#5b21b6", f"+{int(round(guard_mhz))} MHz gap", "Adj + Guard"
        else:
            badge_bg, badge_fg, b_txt, b_sub = "#dcfce7", "#166534", "0 MHz (0%)", "Adjacent"

        parts.append(
            f'<rect x="{rx1:.1f}" y="{mid_y - 22:.1f}" width="114" height="44" rx="8" fill="{badge_bg}"/>'
            f'<text x="{rx1 + 57:.1f}" y="{mid_y - 4:.1f}" text-anchor="middle" '
            f'font-size="11.5" font-weight="700" fill="{badge_fg}">{escape(b_txt)}</text>'
            f'<text x="{rx1 + 57:.1f}" y="{mid_y + 13:.1f}" text-anchor="middle" '
            f'font-size="10" fill="{badge_fg}">{escape(b_sub)}</text>'
        )

        # Right-side 2: Throughput card
        rx2 = rx1 + 122
        tput = float(c.get("primary_tput_mbps") or 0.0)
        pct = (tput / baseline_mbps * 100.0) if baseline_mbps > 0 else 100.0
        parts.append(
            f'<rect x="{rx2:.1f}" y="{mid_y - 22:.1f}" width="124" height="44" rx="8" '
            f'fill="#ffffff" stroke="{color}" stroke-width="1.6"/>'
            f'<text x="{rx2 + 62:.1f}" y="{mid_y - 3:.1f}" text-anchor="middle" '
            f'font-size="13" font-weight="800" fill="#0f172a">{tput:.1f} Mbps</text>'
            f'<text x="{rx2 + 62:.1f}" y="{mid_y + 13:.1f}" text-anchor="middle" '
            f'font-size="10.5" font-weight="600" fill="{color}">{pct:.0f}% of baseline</text>'
        )

    parts.append("</svg>")
    return "\n".join(parts)


def _svg_bar_comparison(cases: list[dict[str, Any]], baseline_mbps: float) -> str:
    """Horizontal bar chart comparing primary throughput across all cases."""
    W = 960
    left_pad = 225
    right_pad = 155
    top_pad = 14
    row_h = 42
    bottom_pad = 18
    H = top_pad + len(cases) * row_h + bottom_pad
    plot_w = W - left_pad - right_pad

    vals = [float(c.get("primary_tput_mbps") or 0.0) for c in cases]
    max_v = max(vals + [baseline_mbps, 100.0]) * 1.12

    parts = [
        f'<svg viewBox="0 0 {W} {H}" width="100%" style="display:block;max-height:{H}px" '
        f'xmlns="http://www.w3.org/2000/svg">'
    ]

    if baseline_mbps > 0:
        bx = left_pad + (baseline_mbps / max_v) * plot_w
        parts.append(
            f'<line x1="{bx:.1f}" y1="{top_pad - 6}" x2="{bx:.1f}" y2="{H - bottom_pad}" '
            f'stroke="#94a3b8" stroke-width="1.2" stroke-dasharray="4 3"/>'
        )

    for idx, c in enumerate(cases):
        y = top_pad + idx * row_h + 7
        val = float(c.get("primary_tput_mbps") or 0.0)
        bw = (val / max_v) * plot_w
        color = CASE_COLORS.get(c["key"], "#0ea5e9")
        pct = (val / baseline_mbps * 100.0) if baseline_mbps > 0 else 0.0
        parts.append(
            f'<text x="{left_pad - 12}" y="{y + 17}" text-anchor="end" '
            f'font-size="12.5" font-weight="700" fill="#1e293b">{escape(c["label"])}</text>'
            f'<rect x="{left_pad}" y="{y}" width="{plot_w:.1f}" height="24" rx="6" fill="#f1f5f9"/>'
            f'<rect x="{left_pad}" y="{y}" width="{max(3.0, bw):.1f}" height="24" rx="6" fill="{color}"/>'
            f'<text x="{left_pad + bw + 10:.1f}" y="{y + 17}" font-size="12.5" font-weight="700" fill="#1e293b">'
            f'{val:.1f} Mbps <tspan font-weight="500" fill="#64748b">({pct:.0f}%)</tspan></text>'
        )

    parts.append("</svg>")
    return "\n".join(parts)


def _svg_multi_line(
    series: list[tuple[str, str, list[tuple[float, float]]]],
    *,
    y_unit: str,
    y_min: float = 0.0,
    y_floor_max: float = 10.0,
    wide: bool = False,
) -> str:
    """Clean overlaid SVG line chart (compact height even when full-width)."""
    W = 940 if wide else 460
    H = 210 if wide else 215
    pad_l, pad_r, pad_t, pad_b = 58, 18, 14, 30
    pw, ph = W - pad_l - pad_r, H - pad_t - pad_b

    all_x = [x for _, _, pts in series for x, _ in pts]
    all_y = [y for _, _, pts in series for _, y in pts]
    if not all_x or not all_y:
        return '<div class="chart-sub">No samples recorded.</div>'

    x_min, x_max = min(all_x), max(all_x)
    if x_max <= x_min:
        x_max = x_min + 1.0
    y_max = max(max(all_y) * 1.15, y_floor_max)

    def sx(x: float) -> float:
        return pad_l + ((x - x_min) / (x_max - x_min)) * pw

    def sy(y: float) -> float:
        return pad_t + ph - ((y - y_min) / max(1e-6, (y_max - y_min))) * ph

    parts = [
        f'<svg viewBox="0 0 {W} {H}" width="100%" style="display:block;max-height:{H}px" '
        f'xmlns="http://www.w3.org/2000/svg">'
    ]

    for i in range(5):
        frac = i / 4.0
        yv = y_min + frac * (y_max - y_min)
        yy = sy(yv)
        parts.append(
            f'<line x1="{pad_l}" y1="{yy:.1f}" x2="{W - pad_r}" y2="{yy:.1f}" '
            f'stroke="#eef2f7" stroke-width="1"/>'
            f'<text x="{pad_l - 8}" y="{yy + 4:.1f}" text-anchor="end" '
            f'font-size="11" fill="#64748b">{yv:.0f}{escape(y_unit)}</text>'
        )

    for i in range(5):
        xv = x_min + (i / 4.0) * (x_max - x_min)
        xx = sx(xv)
        parts.append(
            f'<text x="{xx:.1f}" y="{H - 8}" text-anchor="middle" '
            f'font-size="11" fill="#64748b">{int(round(xv))}s</text>'
        )

    for _, color, pts in series:
        if not pts:
            continue
        d = " ".join(
            f"{'M' if i == 0 else 'L'}{sx(x):.1f},{sy(y):.1f}"
            for i, (x, y) in enumerate(pts)
        )
        parts.append(
            f'<path d="{d}" fill="none" stroke="{color}" stroke-width="2.2" '
            f'stroke-linejoin="round" stroke-linecap="round"/>'
        )
        for x, y in pts:
            parts.append(f'<circle cx="{sx(x):.1f}" cy="{sy(y):.1f}" r="2.8" fill="{color}"/>')

    parts.append("</svg>")
    return "\n".join(parts)


def write_cochannel_overlap_report(payload: dict[str, Any], path: Path | str) -> Path:
    """Write the Co-Channel / Half-BW / Adjacent / Adjacent+Guard HTML report."""
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)

    cases: list[dict[str, Any]] = list(payload.get("cases") or [])
    is_sample = bool(payload.get("is_sample"))
    title = str(payload.get("title") or "Co-Channel & Adjacent-Channel Interference Report")
    stand = str(payload.get("stand") or "DCS / Co-Channel 2-PC Setup")
    fw = str(payload.get("fw_version") or "—")
    protocol = str(payload.get("protocol") or "TRex").upper()
    direction = str(payload.get("direction") or "BIDI")
    duration_s = int(payload.get("duration_s") or 60)
    shaping = str(payload.get("shaping_note") or "Disabled (Max Throughput)")
    generated = str(
        payload.get("generated_at")
        or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    )

    by_key = {c["key"]: c for c in cases}
    base_mbps = float((by_key.get("baseline") or {}).get("primary_tput_mbps") or 0.0)

    def _kpi_card(label: str, c: dict[str, Any] | None, tone: str) -> str:
        if not c:
            return ""
        val = float(c.get("primary_tput_mbps") or 0.0)
        if c["key"] == "baseline" or base_mbps <= 0:
            sub = f'Ch {c["primary_ch"]} ({int(c["primary_bw_mhz"])} MHz) · Shaping OFF'
        else:
            pct = (val / base_mbps) * 100.0
            drop = pct - 100.0
            sub = f'{pct:.0f}% of baseline ({drop:+.0f}%) · OBSS {_fmt(c.get("obss_avg_pct"), 0, "%")}'
        return (
            f'<div class="ov-card tone-{tone}">'
            f'<div class="ov-label">{escape(label)}</div>'
            f'<div class="ov-val">{val:.1f} <span style="font-size:14px;font-weight:600;color:var(--muted)">Mbps</span></div>'
            f'<div class="ov-sub">{escape(sub)}</div>'
            f"</div>"
        )

    kpi_html = (
        _kpi_card("1. Baseline", by_key.get("baseline"), "info")
        + _kpi_card("2. Co-Channel (100%)", by_key.get("cochannel"), "bad")
        + _kpi_card("3. Half-BW (50%)", by_key.get("half_bw"), "warn")
        + _kpi_card("4. Adjacent (0%)", by_key.get("adjacent"), "ok")
        + _kpi_card("5. Adj + Guard", by_key.get("adjacent_guard"), "guard")
        + _kpi_card("6. Full-BW Gap", by_key.get("full_bw_gap"), "gap")
    )

    rows_html: list[str] = []
    for c in cases:
        color = CASE_COLORS.get(c["key"], "#64748b")
        p_ch, p_bw = int(c["primary_ch"]), int(c["primary_bw_mhz"])
        s_ch, s_bw = c.get("secondary_ch"), c.get("secondary_bw_mhz")
        ov_mhz, ov_pct = compute_overlap_mhz(p_ch, p_bw, s_ch, s_bw)
        guard_mhz = compute_guard_mhz(p_ch, p_bw, s_ch, s_bw)
        p_tput = float(c.get("primary_tput_mbps") or 0.0)
        ret_pct = (p_tput / base_mbps * 100.0) if base_mbps > 0 else 100.0
        dl_v = c.get("primary_dl_mbps")
        ul_v = c.get("primary_ul_mbps")
        tput_sub = f"{ret_pct:.0f}% of baseline"
        if dl_v is not None and ul_v is not None:
            tput_sub = f"DL {float(dl_v):.0f} / UL {float(ul_v):.0f} · {ret_pct:.0f}%"

        if s_ch is None:
            ch_cell = f'<strong>Ch {p_ch}</strong><span class="sub-val">{p_bw} MHz · Sec OFF</span>'
            ov_cell = '<span class="pill pill-info">Baseline</span>'
        else:
            ch_cell = f'<strong>Ch {p_ch} / Ch {int(s_ch)}</strong><span class="sub-val">{p_bw} MHz</span>'
            if ov_pct >= 99:
                ov_cell = f'<span class="pill pill-bad">{int(ov_mhz)}M (100%)</span>'
            elif ov_pct > 0:
                ov_cell = f'<span class="pill pill-warn">{int(ov_mhz)}M ({int(round(ov_pct))}%)</span>'
            elif guard_mhz > 0:
                ov_cell = f'<span class="pill pill-guard">+{int(round(guard_mhz))}M gap</span>'
            else:
                ov_cell = '<span class="pill pill-ok">0M (Adjacent)</span>'

        lat_val = c.get("latency_avg_ms")
        if lat_val is None:
            lat_cell = '<td class="lat-missing"><span class="pill pill-bad">MISSING</span><span class="sub-val" style="color:#991b1b">no ping replies</span></td>'
        else:
            lat_avg = _fmt(lat_val, 1, " ms")
            lat_range = f'{_fmt(c.get("latency_min_ms"), 1)}–{_fmt(c.get("latency_max_ms"), 0)} ms'
            lat_cell = f'<td><strong>{lat_avg}</strong><span class="sub-val">{lat_range}</span></td>'

        loss_v = c.get("packet_loss_pct")
        dl_loss = c.get("dl_loss_pct")
        ul_loss = c.get("ul_loss_pct")
        if loss_v is not None:
            loss_sub = (
                f"DL {float(dl_loss):.1f}% / UL {float(ul_loss):.1f}%"
                if dl_loss is not None and ul_loss is not None
                else ""
            )
            loss_cell = f'<td><strong>{float(loss_v):.2f}%</strong>' + (
                f'<span class="sub-val">{escape(loss_sub)}</span>' if loss_sub else ""
            ) + "</td>"
        else:
            loss_cell = "<td>—</td>"

        pre_obss = c.get("pre_obss_pct")
        pre_util = c.get("pre_chan_util_pct")
        if pre_obss is not None:
            obss_cell = (
                f'<td><strong>{_fmt(pre_obss, 1, "%")}</strong>'
                f'<span class="sub-val">run {_fmt(c.get("obss_avg_pct"), 1, "%")}</span></td>'
            )
        else:
            obss_cell = f'<td>{_fmt(c.get("obss_avg_pct"), 1, "%")}</td>'

        if pre_util is not None:
            util_cell = (
                f'<td><strong>{_fmt(pre_util, 1, "%")}</strong>'
                f'<span class="sub-val">run {_fmt(c.get("chan_util_avg_pct"), 1, "%")} · free {_fmt(c.get("pre_free_air_pct"), 0, "%")}</span></td>'
            )
        else:
            util_cell = (
                f'<td>{_fmt(c.get("chan_util_avg_pct"), 1, "%")}'
                f'<span class="sub-val">free {_fmt(c.get("free_air_avg_pct"), 0, "%")}</span></td>'
            )

        rows_html.append(
            "<tr>"
            f'<td class="left"><span class="dot" style="background:{color}"></span>'
            f'<strong>{escape(c["label"])}</strong></td>'
            f"<td>{ch_cell}</td>"
            f"<td>{ov_cell}</td>"
            f'<td><strong>{p_tput:.1f} Mbps</strong><span class="sub-val">{escape(tput_sub)}</span></td>'
            f'<td>{_fmt(c.get("secondary_tput_mbps"), 1, " Mbps")}</td>'
            f"{lat_cell}"
            f"{loss_cell}"
            f"{obss_cell}"
            f"{util_cell}"
            "</tr>"
        )

    def _build_series(field: str) -> list[tuple[str, str, list[tuple[float, float]]]]:
        out_s = []
        for c in cases:
            pts = [
                (float(s["t_s"]), float(s[field]))
                for s in (c.get("samples") or [])
                if s.get(field) is not None
            ]
            out_s.append((c["label"], CASE_COLORS.get(c["key"], "#64748b"), pts))
        return out_s

    legend_html = "".join(
        f'<span class="legend-item"><span class="swatch" style="background:{CASE_COLORS.get(c["key"], "#64748b")}"></span>'
        f'{escape(c["label"])}</span>'
        for c in cases
    )

    sample_banner = (
        '<div class="sample-banner">SAMPLE REPORT PREVIEW — Showing realistic mock data '
        'for layout &amp; graph approval before running live traffic.</div>'
        if is_sample
        else ""
    )
    alerts = [str(a) for a in (payload.get("alerts") or []) if str(a).strip()]
    alerts_html = "".join(
        f'<div class="alert-banner">ALERT: {escape(a)}</div>' for a in alerts
    )

    first_case = cases[0] if cases else {}
    p_ch_hdr = int(first_case.get("primary_ch") or 167)
    p_bw_hdr = int(first_case.get("primary_bw_mhz") or 80)
    p_lo_h, _, p_hi_h = channel_band(p_ch_hdr, p_bw_hdr)
    step_dir_note = str(
        payload.get("step_direction_note")
        or "Co-Channel (100%) → Half-BW Overlap (50%) → Adjacent (0%) → Adjacent + Guard Band"
    )

    html_doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{escape(title)}</title>
  <style>{_REPORT_CSS}
{_EXTRA_CSS}
  </style>
</head>
<body>
  <div class="page">
    <div class="hero">
      <div class="hero-top">
        <span class="brand-pill">
          <img class="brand-logo" src="{senao_logo_src()}" alt="Senao Networks" />
        </span>
        <span class="badge badge-pass">{'SAMPLE PREVIEW' if is_sample else 'COMPLETED'}</span>
      </div>
      <h1>{escape(title)}</h1>
      <div class="meta-row">
        <span class="meta-chip">Setup: {escape(stand)}</span>
        <span class="meta-chip">FW: {escape(fw)}</span>
        <span class="meta-chip">Traffic: {escape(protocol)} · {escape(direction)}</span>
        <span class="meta-chip">Shaping: {escape(shaping)}</span>
        <span class="meta-chip">{duration_s}s / case</span>
        <span class="meta-chip">{escape(generated)}</span>
      </div>
    </div>

    {sample_banner}

    <div class="overview-strip">
      {kpi_html}
    </div>

    <div class="chart-card">
      <h2 class="chart-title">Channel Spectrum &amp; Overlap Visualization</h2>
      <p class="chart-sub">
        Primary link fixed on Ch {p_ch_hdr} ({p_bw_hdr} MHz: {int(p_lo_h)}–{int(p_hi_h)} MHz).
        Secondary link steps through {escape(step_dir_note)}.
      </p>
      <div class="legend">
        <span class="legend-item"><span class="swatch" style="background:rgba(14,165,233,0.35);border:1.5px solid #0284c7"></span>Primary Link</span>
        <span class="legend-item"><span class="swatch" style="background:rgba(245,158,11,0.35);border:1.5px solid #d97706"></span>Secondary Link</span>
        <span class="legend-item"><span class="swatch" style="background:rgba(239,68,68,0.35);border:1.5px dashed #dc2626"></span>Overlapping Band</span>
        <span class="legend-item"><span class="swatch" style="background:rgba(139,92,246,0.22);border:1.5px dashed #7c3aed"></span>Guard Band Spacing</span>
      </div>
      {_svg_spectrum_plot(cases, base_mbps)}
    </div>

    <div class="chart-card">
      <h2 class="chart-title">At-a-Glance Summary</h2>
      <p class="chart-sub">Primary &amp; secondary throughput, end-to-end latency, BTS PER, OBSS, and channel utilization per case.</p>
      <table class="simple">
        <thead>
          <tr>
            <th class="left">Test Case</th>
            <th>Channels (Pri / Sec)</th>
            <th>Overlap / Gap</th>
            <th>Primary Tput</th>
            <th>Secondary Tput</th>
            <th>Latency</th>
            <th>PER (Loss)</th>
            <th>OBSS</th>
            <th>Chan Util</th>
          </tr>
        </thead>
        <tbody>
          {"".join(rows_html)}
        </tbody>
      </table>
    </div>

    <div class="chart-card">
      <h2 class="chart-title">Primary Throughput vs Baseline</h2>
      <p class="chart-sub">Comparison of primary link throughput across interference geometries (dashed line = Baseline max).</p>
      {_svg_bar_comparison(cases, base_mbps)}
    </div>

    <div class="grid-2">
      <div class="chart-card">
        <h2 class="chart-title">Primary Throughput Over Time</h2>
        <div class="legend">{legend_html}</div>
        {_svg_multi_line(_build_series("primary_tput_mbps"), y_unit=" M", y_floor_max=100.0)}
      </div>
      <div class="chart-card">
        <h2 class="chart-title">OBSS Interference Over Time</h2>
        <div class="legend">{legend_html}</div>
        {_svg_multi_line(_build_series("obss_pct"), y_unit="%", y_floor_max=50.0)}
      </div>
      <div class="chart-card">
        <h2 class="chart-title">Channel Utilization Over Time</h2>
        <div class="legend">{legend_html}</div>
        {_svg_multi_line(_build_series("chan_util_pct"), y_unit="%", y_floor_max=100.0)}
      </div>
      <div class="chart-card">
        <h2 class="chart-title">PER (Frame Loss %) Over Time</h2>
        <div class="legend">{legend_html}</div>
        {_svg_multi_line(_build_series("per_pct"), y_unit="%", y_floor_max=30.0)}
      </div>
    </div>

    <div class="chart-card">
      <h2 class="chart-title">Primary End-to-End Latency Over Time</h2>
      <div class="legend">{legend_html}</div>
      {_svg_multi_line(_build_series("latency_ms"), y_unit=" ms", y_floor_max=20.0, wide=True)}
    </div>
  </div>
</body>
</html>
"""
    out.write_text(html_doc, encoding="utf-8")
    return out


def build_sample_payload() -> dict[str, Any]:
    """Realistic mock data for the 5-case Co-Channel / Half-BW / Adjacent / Adj+Guard report."""
    times = [5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55, 60]

    def _mk_samples(
        tput: list[float],
        obss: list[float],
        util: list[float],
        per: list[float],
        lat: list[float],
    ) -> list[dict[str, float]]:
        return [
            {
                "t_s": float(t),
                "primary_tput_mbps": tput[i],
                "obss_pct": obss[i],
                "chan_util_pct": util[i],
                "per_pct": per[i],
                "latency_ms": lat[i],
            }
            for i, t in enumerate(times)
        ]

    return {
        "is_sample": True,
        "title": "Co-Channel, Half-BW Overlap & Adjacent-Channel Report (BIDI)",
        "stand": "test-qa-lab-01 (2-PC TRex)",
        "fw_version": "1.0.0.217",
        "protocol": "TRex",
        "direction": "BIDI",
        "duration_s": 60,
        "shaping_note": "Disabled (Max Throughput)",
        "alerts": [
            "No further channel available above Ch 167 for 80 MHz (supported range Ch 38–167) "
            "— secondary stepping downward to Ch 159 (-40 MHz), Ch 151 (-80 MHz), and Ch 148 (+15 MHz guard)."
        ],
        "step_direction_note": "Co-Channel (Ch 167) → Half-BW (Ch 159) → Adjacent (Ch 151) → Adj + 15 MHz Guard (Ch 148)",
        "cases": [
            {
                "key": "baseline",
                "label": "1. Baseline (No Interference)",
                "subtitle": "Ch 167 (80 MHz) · Shaping OFF",
                "primary_ch": 167,
                "primary_bw_mhz": 80,
                "secondary_ch": None,
                "secondary_bw_mhz": None,
                "primary_tput_mbps": 572.4,
                "primary_dl_mbps": 286.2,
                "primary_ul_mbps": 286.2,
                "secondary_tput_mbps": None,
                "latency_min_ms": 4.8,
                "latency_avg_ms": 7.2,
                "latency_max_ms": 11.4,
                "per_avg_pct": 1.5,
                "obss_avg_pct": 0.0,
                "chan_util_avg_pct": 53.0,
                "free_air_avg_pct": 47.0,
                "samples": _mk_samples(
                    [568, 574, 576, 570, 573, 575, 569, 572, 574, 571, 573, 573],
                    [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
                    [52, 53, 54, 53, 52, 54, 53, 53, 54, 52, 53, 53],
                    [1, 2, 1, 2, 1, 2, 1, 2, 2, 1, 2, 1],
                    [6.9, 7.1, 7.4, 7.0, 7.2, 7.6, 6.8, 7.3, 7.5, 7.1, 7.2, 7.3],
                ),
            },
            {
                "key": "cochannel",
                "label": "2. Co-Channel (Same Ch)",
                "subtitle": "Ch 167 vs Ch 167 (100%)",
                "primary_ch": 167,
                "primary_bw_mhz": 80,
                "secondary_ch": 167,
                "secondary_bw_mhz": 80,
                "primary_tput_mbps": 419.5,
                "primary_dl_mbps": 209.7,
                "primary_ul_mbps": 209.8,
                "secondary_tput_mbps": 20.3,
                "latency_min_ms": 12.4,
                "latency_avg_ms": 24.6,
                "latency_max_ms": 48.2,
                "per_avg_pct": 15.7,
                "obss_avg_pct": 34.0,
                "chan_util_avg_pct": 74.7,
                "free_air_avg_pct": 25.3,
                "samples": _mk_samples(
                    [410, 422, 418, 425, 415, 421, 419, 416, 423, 420, 422, 423],
                    [30, 34, 37, 35, 36, 35, 33, 36, 34, 35, 34, 33],
                    [72, 75, 78, 74, 76, 75, 73, 75, 74, 75, 75, 74],
                    [14, 16, 19, 15, 17, 16, 14, 17, 15, 16, 15, 15],
                    [21.5, 24.8, 28.4, 22.1, 26.5, 24.0, 23.2, 27.1, 24.9, 25.0, 23.8, 24.1],
                ),
            },
            {
                "key": "half_bw",
                "label": "3. Half-BW Overlap (40 MHz)",
                "subtitle": "Ch 167 vs Ch 159 (50%)",
                "primary_ch": 167,
                "primary_bw_mhz": 80,
                "secondary_ch": 159,
                "secondary_bw_mhz": 80,
                "primary_tput_mbps": 500.2,
                "primary_dl_mbps": 250.3,
                "primary_ul_mbps": 250.0,
                "secondary_tput_mbps": 18.9,
                "latency_min_ms": 8.1,
                "latency_avg_ms": 14.3,
                "latency_max_ms": 26.5,
                "per_avg_pct": 3.5,
                "obss_avg_pct": 0.0,
                "chan_util_avg_pct": 39.8,
                "free_air_avg_pct": 60.2,
                "samples": _mk_samples(
                    [496, 504, 501, 499, 502, 500, 498, 503, 501, 500, 499, 500],
                    [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
                    [40, 42, 39, 40, 41, 39, 38, 40, 40, 39, 40, 39],
                    [3, 4, 5, 3, 4, 3, 3, 4, 3, 4, 3, 3],
                    [13.2, 14.5, 15.8, 13.9, 14.8, 14.1, 13.6, 15.1, 14.2, 14.4, 14.0, 14.0],
                ),
            },
            {
                "key": "adjacent",
                "label": "4. Adjacent Channel (0%)",
                "subtitle": "Ch 167 vs Ch 151 (edge)",
                "primary_ch": 167,
                "primary_bw_mhz": 80,
                "secondary_ch": 151,
                "secondary_bw_mhz": 80,
                "primary_tput_mbps": 507.8,
                "primary_dl_mbps": 253.7,
                "primary_ul_mbps": 254.0,
                "secondary_tput_mbps": 21.9,
                "latency_min_ms": 6.2,
                "latency_avg_ms": 9.4,
                "latency_max_ms": 15.2,
                "per_avg_pct": 3.0,
                "obss_avg_pct": 0.0,
                "chan_util_avg_pct": 34.7,
                "free_air_avg_pct": 65.3,
                "samples": _mk_samples(
                    [505, 511, 508, 506, 509, 510, 507, 508, 509, 506, 507, 508],
                    [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
                    [34, 36, 35, 34, 35, 35, 34, 35, 35, 34, 35, 34],
                    [3, 3, 4, 3, 3, 3, 2, 3, 3, 3, 3, 3],
                    [9.1, 9.4, 9.8, 9.2, 9.5, 9.6, 9.0, 9.5, 9.7, 9.3, 9.4, 9.3],
                ),
            },
            {
                "key": "adjacent_guard",
                "label": "5. Adjacent + 15 MHz Guard",
                "subtitle": "Ch 167 vs Ch 148 (+15M gap)",
                "primary_ch": 167,
                "primary_bw_mhz": 80,
                "secondary_ch": 148,
                "secondary_bw_mhz": 80,
                "primary_tput_mbps": 566.5,
                "primary_dl_mbps": 283.2,
                "primary_ul_mbps": 283.3,
                "secondary_tput_mbps": 24.1,
                "latency_min_ms": 5.0,
                "latency_avg_ms": 7.5,
                "latency_max_ms": 11.9,
                "per_avg_pct": 1.7,
                "obss_avg_pct": 0.0,
                "chan_util_avg_pct": 51.2,
                "free_air_avg_pct": 48.8,
                "samples": _mk_samples(
                    [562, 568, 570, 564, 567, 569, 565, 566, 568, 565, 567, 567],
                    [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
                    [50, 52, 51, 51, 52, 51, 50, 51, 52, 51, 51, 51],
                    [1, 2, 2, 1, 2, 2, 1, 2, 2, 1, 2, 2],
                    [7.1, 7.4, 7.7, 7.3, 7.5, 7.8, 7.2, 7.6, 7.7, 7.4, 7.5, 7.6],
                ),
            },
        ],
    }


if __name__ == "__main__":
    out_file = (
        Path(__file__).resolve().parents[1]
        / "reports"
        / "artifacts"
        / "CoChannel_Overlap_Sample_Report.html"
    )
    write_cochannel_overlap_report(build_sample_payload(), out_file)
    print(f"Wrote sample report: {out_file}")

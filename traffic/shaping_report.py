"""Grafana-style HTML for a traffic-shaping sweep."""

from __future__ import annotations

import csv
from datetime import datetime
from html import escape
from pathlib import Path

from utils.grafana_matrix_report import SENAO_LOGO_URL

_CSV_FIELDS = [
    "case_id",
    "title",
    "bandwidth",
    "dllmt_mbps",
    "ullmt_mbps",
    "uci_dllmt_kbps",
    "uci_ullmt_kbps",
    "offer_dl",
    "offer_ul",
    "measured_dl_mbps",
    "measured_ul_mbps",
    "result",
    "detail",
]


def live_series(samples: list[dict] | None) -> list[dict]:
    """Downlink and uplink received Mbps across the TRex live samples."""
    rows: list[dict] = []
    stamps: list[str] = []
    for sample in samples or []:
        downlink = sample.get("downlink") or {}
        uplink = sample.get("uplink") or {}
        rows.append(
            {
                "dl": _num(downlink.get("rx_mbps")),
                "ul": _num(uplink.get("rx_mbps")),
            }
        )
        stamps.append(str(sample.get("timestamp") or ""))
    for row, elapsed in zip(rows, _elapsed_seconds(stamps)):
        row["t"] = elapsed
    return rows


def write_shaping_report(path: Path, rows: list[dict], meta: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    csv_path = path.with_suffix(".csv")
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=_CSV_FIELDS, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: row.get(key, "") for key in _CSV_FIELDS})

    passed = sum(1 for row in rows if row.get("result") == "PASS")
    bts_fw = str(meta.get("bts_fw") or "—")
    cpe_fw = str(meta.get("cpe_fw") or "—")
    tone = "tone-ok" if rows and passed == len(rows) else "tone-bad"
    charts = "".join(_chart_panel(row) for row in rows)
    document = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width, initial-scale=1"/>
  <title>Traffic shaping · {escape(bts_fw)}</title>
  <link rel="preconnect" href="https://fonts.googleapis.com"/>
  <link href="https://fonts.googleapis.com/css2?family=Figtree:wght@400;500;600;700&family=Fraunces:opsz,wght@9..144,500;9..144,600&display=swap" rel="stylesheet"/>
  <style>
    :root {{
      --bg: #f3f5f8; --surface: #ffffff; --line: #e2e7ee; --ink: #1e293b;
      --muted: #64748b; --faint: #94a3b8; --ok: #1f7a55; --ok-soft: #eaf6f0; --ok-line: #bfe0cf;
      --bad: #b42318; --bad-soft: #fef3f2; --bad-line: #f5c2c0;
      --shadow: 0 1px 2px rgba(30, 41, 59, 0.04), 0 10px 28px rgba(30, 41, 59, 0.06);
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0; color: var(--ink);
      font-family: "Figtree", "Source Sans 3", system-ui, sans-serif;
      background:
        radial-gradient(900px 420px at 12% -8%, rgba(47, 111, 237, 0.08), transparent 60%),
        linear-gradient(180deg, #f7f9fc 0%, var(--bg) 38%, #eef2f7 100%);
    }}
    .hero {{ padding: 28px 20px 8px; }}
    .hero-shell {{
      max-width: 1680px; margin: 0 auto; background: var(--surface);
      border: 1px solid var(--line); border-radius: 22px; box-shadow: var(--shadow); overflow: hidden;
    }}
    .hero-top {{
      display: flex; justify-content: space-between; gap: 20px; align-items: flex-start;
      padding: 26px 28px 20px; border-bottom: 1px solid var(--line);
    }}
    .hero-brand {{ display: flex; align-items: center; gap: 18px; }}
    .hero-logo {{
      background: #fff; border: 1px solid var(--line); border-radius: 14px; padding: 12px 16px;
    }}
    .hero-logo img {{ display: block; height: 36px; width: auto; }}
    .hero-eyebrow {{
      font-size: 11px; text-transform: uppercase; letter-spacing: 0.16em; color: var(--faint); font-weight: 700;
    }}
    .hero h1 {{
      margin: 6px 0 0; font-family: "Fraunces", Georgia, serif;
      font-size: clamp(28px, 3.6vw, 40px); font-weight: 600; letter-spacing: -0.03em; line-height: 1.05;
    }}
    .overview-strip {{
      display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 14px;
      padding: 18px 20px 20px; background: linear-gradient(180deg, #f7f9fc, #f3f6fa);
    }}
    .ov-card {{
      background: var(--surface); border: 1px solid var(--line); border-radius: 14px;
      padding: 16px 18px; position: relative; overflow: hidden;
    }}
    .ov-card::before {{ content: ""; position: absolute; left: 0; top: 0; bottom: 0; width: 3px; background: #cbd5e1; }}
    .ov-card.tone-ok::before {{ background: #5fad87; }}
    .ov-card.tone-bad::before {{ background: #d57979; }}
    .ov-label {{ font-size: 11px; text-transform: uppercase; letter-spacing: 0.12em; color: var(--faint); font-weight: 700; }}
    .ov-value {{ margin-top: 8px; font-size: 28px; font-weight: 700; letter-spacing: -0.03em; line-height: 1; }}
    .ov-sub {{ margin-top: 8px; font-size: 12px; color: var(--muted); }}
    .grid {{
      display: grid; grid-template-columns: repeat(12, 1fr); gap: 18px;
      padding: 18px 20px 48px; max-width: 1680px; margin: 0 auto;
    }}
    .panel {{
      background: var(--surface); border: 1px solid var(--line); border-radius: 16px; padding: 20px 22px;
    }}
    .span-12 {{ grid-column: span 12; }}
    .span-6 {{ grid-column: span 6; }}
    .panel h2 {{
      margin: 0 0 14px; font-size: 12px; font-weight: 700; letter-spacing: 0.14em;
      text-transform: uppercase; color: var(--muted);
    }}
    .chart-panel {{ padding: 0; overflow: hidden; }}
    .chart-head {{ padding: 18px 22px 0; }}
    .series-title {{
      font-family: "Fraunces", Georgia, serif; font-size: 20px; font-weight: 600; letter-spacing: -0.02em;
    }}
    .legend {{ display: flex; gap: 14px; margin-top: 8px; flex-wrap: wrap; }}
    .legend-item {{ display: inline-flex; align-items: center; gap: 8px; font-size: 13px; font-weight: 600; }}
    .swatch {{ width: 14px; height: 14px; border-radius: 3px; }}
    .table-scroll {{ overflow: auto; border-radius: 12px; border: 1px solid var(--line); }}
    table.data-table {{ width: 100%; border-collapse: collapse; font-size: 13px; background: var(--surface); }}
    table.data-table th, table.data-table td {{
      padding: 11px 14px; border-bottom: 1px solid #eef2f6; text-align: center; white-space: nowrap;
    }}
    table.data-table thead th {{
      background: #f7f9fc; font-size: 10px; text-transform: uppercase; letter-spacing: 0.1em; color: var(--muted);
    }}
    table.data-table td.left, table.data-table th.left {{ text-align: left; }}
    .pill {{
      display: inline-block; padding: 3px 8px; border-radius: 999px; font-size: 12px; font-weight: 700;
      background: #f4f7fb; border: 1px solid var(--line);
    }}
    .pill.ok {{ color: var(--ok); background: var(--ok-soft); border-color: var(--ok-line); }}
    .pill.bad {{ color: var(--bad); background: var(--bad-soft); border-color: var(--bad-line); }}
    @media (max-width: 1100px) {{
      .span-6 {{ grid-column: span 12; }}
      .overview-strip {{ grid-template-columns: 1fr 1fr; }}
    }}
  </style>
</head>
<body>
  <header class="hero">
    <div class="hero-shell">
      <div class="hero-top">
        <div class="hero-brand">
          <div class="hero-logo"><img src="{SENAO_LOGO_URL}" alt="Senao Networks"/></div>
          <div>
            <div class="hero-eyebrow">Senao traffic shaping report</div>
            <h1>Traffic shaping</h1>
          </div>
        </div>
      </div>
      <div class="overview-strip">
        <article class="ov-card"><div class="ov-label">BTS firmware</div><div class="ov-value">{escape(bts_fw)}</div><div class="ov-sub">{escape(str(meta.get('bts_ip') or ''))}</div></article>
        <article class="ov-card"><div class="ov-label">CPE firmware</div><div class="ov-value">{escape(cpe_fw)}</div><div class="ov-sub">{escape(str(meta.get('cpe_ip') or ''))}</div></article>
        <article class="ov-card {tone}"><div class="ov-label">Result</div><div class="ov-value">{passed}/{len(rows)}</div><div class="ov-sub">DDRS enabled</div></article>
        <article class="ov-card"><div class="ov-label">Bandwidth</div><div class="ov-value">{escape(str(meta.get('bandwidths') or '—'))}</div><div class="ov-sub">{escape(str(meta.get('duration_s') or ''))}s traffic each</div></article>
      </div>
    </div>
  </header>
  <main class="grid">
    <section class="panel span-12">
      <h2>Shaping results</h2>
      <div class="table-scroll">
        <table class="data-table">
          <thead>
            <tr>
              <th class="left">Case</th>
              <th class="left">Bandwidth</th>
              <th>DL cap</th><th>UL cap</th>
              <th>dllmt</th><th>ullmt</th>
              <th>Offered DL</th><th>Offered UL</th>
              <th>Measured DL</th><th>Measured UL</th>
              <th>Result</th>
            </tr>
          </thead>
          <tbody>{''.join(_result_row(row) for row in rows)}</tbody>
        </table>
      </div>
    </section>
    {charts}
  </main>
</body>
</html>
"""
    path.write_text(document, encoding="utf-8")
    print(f"[REPORT] {path}")
    print(f"[REPORT] {csv_path}")


def _result_row(row: dict) -> str:
    result = str(row.get("result") or "")
    pill = "ok" if result == "PASS" else "bad"
    return (
        "<tr>"
        f"<td class='left'>{escape(str(row.get('case_id') or ''))}</td>"
        f"<td class='left'>{escape(str(row.get('bandwidth') or ''))}</td>"
        f"<td>{escape(str(row.get('dllmt_mbps') or ''))} Mbps</td>"
        f"<td>{escape(str(row.get('ullmt_mbps') or ''))} Mbps</td>"
        f"<td>{escape(str(row.get('uci_dllmt_kbps') or ''))}</td>"
        f"<td>{escape(str(row.get('uci_ullmt_kbps') or ''))}</td>"
        f"<td>{escape(str(row.get('offer_dl') or ''))}</td>"
        f"<td>{escape(str(row.get('offer_ul') or ''))}</td>"
        f"<td>{escape(str(row.get('measured_dl_mbps') or ''))}</td>"
        f"<td>{escape(str(row.get('measured_ul_mbps') or ''))}</td>"
        f"<td><span class='pill {pill}'>{escape(result)}</span></td>"
        "</tr>"
    )


def _chart_panel(row: dict) -> str:
    case_id = str(row.get("case_id") or "")
    title = f"{case_id} {row.get('bandwidth') or ''} {row.get('dllmt_mbps')}/{row.get('ullmt_mbps')}".strip()
    points = list(row.get("samples") or [])
    svg = _svg(points, _num(row.get("dllmt_mbps")), _num(row.get("ullmt_mbps")))
    return (
        "<section class='panel span-6 chart-panel'>"
        f"<div class='chart-head'><div class='series-title'>{escape(title)}</div>"
        "<div class='legend'>"
        "<span class='legend-item'><span class='swatch' style='background:#2563eb'></span>Downlink</span>"
        "<span class='legend-item'><span class='swatch' style='background:#059669'></span>Uplink</span>"
        "<span class='legend-item'><span class='swatch' style='background:#db2777'></span>Cap</span>"
        "</div></div>"
        f"<div style='padding:8px 12px 12px'>{svg}</div></section>"
    )


def _svg(points: list[dict], dl_cap: float, ul_cap: float) -> str:
    if not points:
        return "<p style='color:#64748b;padding:12px 8px'>No live throughput samples.</p>"
    peak = max(
        [dl_cap, ul_cap]
        + [float(point["dl"]) for point in points]
        + [float(point["ul"]) for point in points]
    )
    ymax = _nice_max(peak)
    width_start, width_end = 48.0, 844.0
    y_top, y_bottom = 18.0, 216.0

    def y_of(value: float) -> float:
        return y_bottom - (value / ymax) * (y_bottom - y_top) if ymax else y_bottom

    def x_of(index: int) -> float:
        span = max(len(points) - 1, 1)
        return width_start + (index / span) * (width_end - width_start)

    grid = []
    for fraction, label in ((0, "0"), (0.25, None), (0.5, None), (0.75, None), (1, None)):
        value = ymax * fraction
        y = y_of(value)
        text = f"{value:.0f}" if fraction in (0, 0.5, 1) else ""
        grid.append(f"<line x1='48' y1='{y:.1f}' x2='844' y2='{y:.1f}' stroke='#e2e8f0'/>")
        if text:
            grid.append(
                f"<text x='40' y='{y + 4:.1f}' text-anchor='end' font-size='12' fill='#64748b'>{text}</text>"
            )
    last_t = float(points[-1]["t"])
    for fraction in (0, 0.5, 1):
        index = 0 if fraction == 0 else (len(points) - 1 if fraction == 1 else (len(points) - 1) / 2)
        x = x_of(int(round(index)))
        label = f"{last_t * fraction:.0f}s"
        grid.append(
            f"<text x='{x:.1f}' y='240' text-anchor='middle' font-size='12' fill='#64748b'>{label}</text>"
        )
    for cap in {dl_cap, ul_cap}:
        if cap <= 0:
            continue
        y = y_of(cap)
        grid.append(
            f"<line x1='48' y1='{y:.1f}' x2='844' y2='{y:.1f}' stroke='#db2777' stroke-dasharray='5 4' stroke-width='1.4'/>"
        )

    def poly(key: str, color: str) -> str:
        coords = " ".join(f"{x_of(i):.1f},{y_of(float(point[key])):.1f}" for i, point in enumerate(points))
        return f"<polyline fill='none' stroke='{color}' stroke-width='1.8' points='{coords}'/>"

    return (
        "<svg viewBox='0 0 860 250' width='100%' role='img' aria-label='Throughput Mbps'>"
        + "".join(grid)
        + poly("dl", "#2563eb")
        + poly("ul", "#059669")
        + "</svg>"
    )


def _elapsed_seconds(stamps: list[str]) -> list[float]:
    parsed = [_parse_stamp(stamp) for stamp in stamps]
    if parsed and all(item is not None for item in parsed):
        start = parsed[0]
        return [round((item - start).total_seconds(), 1) for item in parsed]
    return [float(index) for index in range(len(stamps))]


def _parse_stamp(stamp: str) -> datetime | None:
    text = stamp.strip()
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%H:%M:%S.%f", "%H:%M:%S"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def _num(value: object) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _nice_max(peak: float) -> float:
    if peak <= 10:
        return 10
    if peak <= 25:
        return 25
    if peak <= 50:
        return 50
    if peak <= 100:
        return 100
    if peak <= 200:
        return 200
    return float(int((peak + 49) // 50 * 50))

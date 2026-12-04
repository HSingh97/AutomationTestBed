"""HTML report for the spectrum campaign."""

from __future__ import annotations

import base64
from datetime import datetime, timezone
from html import escape
from pathlib import Path

from utils.grafana_matrix_report import _REPORT_CSS
from utils.senao_branding import senao_logo_src

_EXTRA_CSS = """
    .spectrum-shot {
      width: 100%;
      border-radius: 12px;
      border: 1px solid var(--line);
      background: #fff;
    }
    .best-title {
      margin: 18px 0 4px;
      font-size: 18px;
      font-weight: 700;
    }
    .best-meta {
      margin: 0 0 12px;
      color: var(--muted);
      font-size: 13px;
    }
    table.best-ch-table { width: 100%; border-collapse: collapse; }
    table.best-ch-table th,
    table.best-ch-table td {
      white-space: nowrap;
      text-align: center;
      padding: 10px 12px;
    }
    table.best-ch-table th:first-child,
    table.best-ch-table td.bw { text-align: left; font-weight: 700; }
    table.best-ch-table tr.oper td { background: #e8f1fb; }
    .best-num { font-weight: 700; }
    .best-mhz { margin-left: 4px; color: #64748b; font-size: 12px; }
    h3.section-title { margin: 22px 0 10px; font-size: 22px; }
    table.tput-table {
      width: 100%;
      border: 1px solid var(--line);
      border-radius: 12px;
      overflow: hidden;
      background: #f8fbff;
    }
    table.tput-table th, table.tput-table td {
      padding: 16px 18px;
      font-size: 18px;
      line-height: 1.35;
    }
    table.tput-table th {
      font-size: 13px;
      letter-spacing: 0.04em;
      text-transform: uppercase;
      color: var(--muted);
      background: #eef4fb;
    }
    table.tput-table td.tput-main {
      font-size: 24px;
      font-weight: 700;
      color: #0f2744;
      font-variant-numeric: tabular-nums;
    }
    table.tput-table td.tput-loss {
      font-size: 20px;
      font-weight: 600;
      font-variant-numeric: tabular-nums;
    }
    table.tput-table .pill { font-size: 13px; padding: 6px 12px; }
    .figure-title { margin: 22px 0 8px; font-size: 16px; font-weight: 700; }
    .figure-stack { display: grid; gap: 14px; }
    .spectrum-table-wrap {
      margin-top: 8px;
      overflow: auto;
      border: 1px solid var(--line);
      border-radius: 12px;
      background: #fff;
    }
    details.spectrum-table {
      margin-top: 8px;
      border: 1px solid var(--line);
      border-radius: 12px;
      background: #fff;
      padding: 0 14px 14px;
    }
    details.spectrum-table > summary {
      cursor: pointer;
      list-style: none;
      padding: 14px 4px 10px;
      font-size: 16px;
      font-weight: 700;
      color: #0f2744;
    }
    details.spectrum-table > summary::-webkit-details-marker { display: none; }
    details.spectrum-table > summary::after {
      content: "show";
      float: right;
      font-size: 12px;
      font-weight: 600;
      color: var(--muted);
      text-transform: uppercase;
      letter-spacing: 0.04em;
    }
    details.spectrum-table[open] > summary::after { content: "hide"; }
"""


def _image_src(path: str) -> str:
    if not path:
        return ""
    file_path = Path(path)
    if not file_path.is_file():
        file_path = Path.cwd() / path
    if not file_path.is_file():
        return ""
    encoded = base64.b64encode(file_path.read_bytes()).decode("ascii")
    return f"data:image/png;base64,{encoded}"


def _num(value: object, digits: int = 1) -> str:
    try:
        return f"{float(value):.{digits}f}"
    except (TypeError, ValueError):
        return "—"


def _table(headers: list[str], rows: list[list[object]]) -> str:
    head = "".join(f"<th>{escape(str(cell))}</th>" for cell in headers)
    body = []
    for row in rows:
        cells = "".join(f"<td class='mono'>{escape(str(cell))}</td>" for cell in row)
        body.append(f"<tr>{cells}</tr>")
    if not body:
        body.append(f"<tr><td colspan='{max(1, len(headers))}'>No rows</td></tr>")
    return (
        "<table><thead><tr>"
        + head
        + "</tr></thead><tbody>"
        + "".join(body)
        + "</tbody></table>"
    )


def _best_cell(channel: int | None) -> str:
    if not channel:
        return "—"
    mhz = 5000 + int(channel) * 5 if 36 <= int(channel) <= 196 else None
    frequency = f"<span class='best-mhz'>({mhz} MHz)</span>" if mhz else ""
    return f"<span class='best-num'>{int(channel)}</span>{frequency}"


def _device_best_table(best: dict) -> str:
    rows = list(best.get("rows") or [])
    if not rows:
        return "<p>The radio did not publish a Best Channel List.</p>"
    meta_parts = []
    if best.get("scan_type"):
        meta_parts.append(f"Scan: {best['scan_type']}")
    if best.get("oper_bw"):
        meta_parts.append(f"Operating BW: {best['oper_bw']} MHz")
    head = "<th>Bandwidth</th>" + "".join(f"<th>{rank}</th>" for rank in range(1, 8))
    body = []
    oper = int(best.get("oper_bw") or 0)
    for row in rows:
        channels = list(row.get("channels") or [])
        limit = {"20 MHz": 7, "40 MHz": 5, "80 MHz": 3, "160 MHz": 3}.get(row.get("label"), 7)
        cells = []
        for rank in range(7):
            if rank >= limit or rank >= len(channels):
                cells.append("<td>—</td>")
            else:
                cells.append(f"<td>{_best_cell(channels[rank])}</td>")
        row_cls = " class='oper'" if oper and str(oper) in str(row.get("label") or "") else ""
        body.append(
            f"<tr{row_cls}><td class='bw'>{escape(str(row.get('label') or ''))}</td>{''.join(cells)}</tr>"
        )
    meta = f"<p class='best-meta'>{escape(' · '.join(meta_parts))}</p>" if meta_parts else ""
    return (
        "<h3 class='best-title'>Best Channel List</h3>"
        + meta
        + "<table class='best-ch-table'><thead><tr>"
        + head
        + "</tr></thead><tbody>"
        + "".join(body)
        + "</tbody></table>"
    )


def _verdict_pill(verdict: str) -> str:
    text = verdict or "—"
    lowered = text.lower()
    if "no loss" in lowered or text == "Throughput":
        cls = "pass"
    elif "loss" in lowered or "fail" in lowered:
        cls = "fail"
    else:
        cls = "skip"
    return f"<span class='pill {cls}'>{escape(text)}</span>"


def write_spectrum_campaign_report(payload: dict, path: Path) -> Path:
    """Write one standalone HTML report. Screenshots are embedded."""
    when = payload.get("executed_at") or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    iterations = list(payload.get("iterations") or [])
    def _run_no_loss(run: dict) -> bool:
        """True when 50+50 completed with DL/UL loss under 1% (HT80 uses 'Throughput')."""
        if run.get("verdict") in (None, "", "Failed", "Loss"):
            return False
        losses = [run.get("dl_loss"), run.get("ul_loss")]
        if any(value is None for value in losses):
            return run.get("verdict") == "No loss"
        return max(float(losses[0]), float(losses[1])) < 1.0

    def _clean_count(width: str) -> int:
        return sum(
            1
            for item in iterations
            for run in item.get("traffic") or []
            if run.get("bandwidth") == width and _run_no_loss(run)
        )

    clean_20 = _clean_count("HT20")
    clean_40 = _clean_count("HT40")
    clean_80 = _clean_count("HT80")
    failures = sum(1 for item in iterations if item.get("error"))
    tone = "ok" if iterations and failures == 0 and clean_20 == len(iterations) else "warn"
    if iterations and clean_20 == 0:
        tone = "bad"

    blocks: list[str] = []
    for item in iterations:
        def _shot(path: str, alt: str) -> str:
            src = _image_src(path)
            if not src:
                return ""
            return f"<img class='spectrum-shot' alt='{escape(alt)}' src='{src}'/>"

        graph = _shot(str(item.get("graph") or ""), "Wi-Fi channel analyzer")
        if not graph:
            graph = _shot(str(item.get("page") or ""), "Spectrum page")
        channel_graph = _shot(str(item.get("channel_graph") or ""), "Channel scan results")
        hover_graph = _shot(str(item.get("hover_graph") or ""), "Secondary link hovered")
        best = _device_best_table(item.get("device_best") or {})
        traffic_rows = []
        for run in item.get("traffic") or []:
            traffic_rows.append(
                "<tr>"
                f"<td>{escape(str(run.get('bandwidth') or ''))}</td>"
                f"<td class='mono'>{escape(str(run.get('channel') or '—'))}</td>"
                f"<td class='mono'>{escape(str(run.get('operating') or '—'))}</td>"
                f"<td class='mono tput-main'>{_num(run.get('dl_rx'))} / {_num(run.get('ul_rx'))}</td>"
                f"<td class='mono tput-loss'>{_num(run.get('dl_loss'), 2)} / {_num(run.get('ul_loss'), 2)}</td>"
                f"<td>{_verdict_pill(str(run.get('verdict') or ''))}</td>"
                f"<td>{escape(str(run.get('note') or ''))}</td>"
                "</tr>"
            )
        if not traffic_rows:
            traffic_rows.append("<tr><td colspan='7'>No throughput runs</td></tr>")
        scan = item.get("scan") or {}
        scan_headers = list(scan.get("headers") or [])
        scan_table = (
            "<details class='spectrum-table'>"
            "<summary>Spectrum table</summary>"
            f"<div class='spectrum-table-wrap'>{_table(scan_headers, scan.get('rows') or [])}</div>"
            "</details>"
            if scan_headers
            else "<details class='spectrum-table'><summary>Spectrum table</summary>"
            "<p>No tabular scan data.</p></details>"
        )
        figures = []
        if channel_graph:
            figures.append("<h3 class='figure-title'>Channel scan results</h3>" + channel_graph)
        figures.append(
            "<h3 class='figure-title'>Wi-Fi channel analyzer</h3>"
            + (graph or "<p>Spectrum graph was not captured.</p>")
        )
        if hover_graph:
            figures.append(
                "<h3 class='figure-title'>Secondary link hovered</h3>" + hover_graph
            )
        figures.append(scan_table)
        error = (
            f"<p><span class='pill bad'>Error</span> {escape(str(item.get('error')))}</p>"
            if item.get("error")
            else ""
        )
        blocks.append(
            f"""
            <section class="panel span-12">
              <div class="panel-head">
                <h2>Iteration {escape(str(item.get('index')))}</h2>
                <span class="meta-chip">secondary channel {escape(str(item.get('secondary_channel')))}</span>
                <span class="meta-chip">secondary on air {escape(str(item.get('secondary_operating') or '—'))}</span>
              </div>
              {error}
              <h3 class="section-title">50+50 checks</h3>
              <table class="tput-table">
                <thead>
                  <tr>
                    <th>Width</th><th>Set</th><th>On air</th><th>DL / UL Mbps</th>
                    <th>DL / UL loss %</th><th>Result</th><th>Note</th>
                  </tr>
                </thead>
                <tbody>{''.join(traffic_rows)}</tbody>
              </table>
              {best}
              <div class="figure-stack">
                {''.join(figures)}
              </div>
            </section>
            """
        )

    logo = senao_logo_src()
    page = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width, initial-scale=1"/>
  <title>UBR Spectrum Campaign</title>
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
              <div class="hero-eyebrow">Spectrum campaign</div>
              <h1>Spectrum and best channel</h1>
            </div>
          </div>
          <div class="hero-meta">
            <span class="meta-chip">primary {escape(str(payload.get('primary') or ''))}</span>
            <span class="meta-chip">BTS FW {escape(str(payload.get('primary_fw') or '—'))}</span>
            <span class="meta-chip">secondary {escape(str(payload.get('secondary') or ''))}</span>
            <span class="meta-chip">offer 50+50</span>
            <span class="meta-chip">{escape(str(payload.get('stand') or ''))}</span>
          </div>
        </div>
        <div class="hero-status">
          <div class="hero-badge {tone}">{clean_20}/{len(iterations)} clean</div>
          <div class="hero-time">{escape(str(when))}</div>
        </div>
      </div>
      <div class="overview-strip">
        <article class="ov-card tone-{tone}">
          <div class="ov-label">20 MHz, no loss</div>
          <div class="ov-value">{clean_20}<span>/{len(iterations)}</span></div>
          <div class="ov-sub">50+50 on a best 20 MHz channel</div>
        </article>
        <article class="ov-card">
          <div class="ov-label">40 MHz, no loss</div>
          <div class="ov-value">{clean_40}<span>/{len(iterations)}</span></div>
          <div class="ov-sub">50+50 on a best 40 MHz channel</div>
        </article>
        <article class="ov-card">
          <div class="ov-label">80 MHz, no loss</div>
          <div class="ov-value">{clean_80}<span>/{len(iterations)}</span></div>
          <div class="ov-sub">50+50 on a best 80 MHz channel</div>
        </article>
      </div>
    </div>
  </header>
  <main class="grid">
    {''.join(blocks) or '<section class="panel"><p>No iterations were recorded.</p></section>'}
  </main>
</body>
</html>
"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(page, encoding="utf-8")
    return path

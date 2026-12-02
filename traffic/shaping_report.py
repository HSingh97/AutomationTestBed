"""Traffic-shaping HTML in the shared throughput-matrix Grafana theme."""

from __future__ import annotations

import csv
import json
from datetime import datetime
from html import escape
from pathlib import Path

from utils.grafana_matrix_report import (
    _REPORT_CSS,
    _bw_chip,
    _bw_tone,
    _device_chip,
    _status_pill,
)
from utils.senao_branding import senao_logo_src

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

_EXTRA_CSS = """
    #timeSeriesChart { width: 100% !important; height: 320px !important; }
    #iterLog tbody tr.case-row { cursor: pointer; }
    #iterLog tbody tr.case-row.selected > td { box-shadow: inset 0 0 0 1px var(--accent); }
    #iterLog td.title {
      white-space: nowrap;
      word-break: normal;
      text-align: left;
      max-width: none;
    }
    #iterLog td.detail { white-space: normal; text-align: left; min-width: 220px; }
    .series-title { white-space: normal; overflow: visible; }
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
"""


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

    ordered = _ordered_rows(rows)
    passed = sum(1 for row in ordered if str(row.get("result") or "") == "PASS")
    failed = sum(1 for row in ordered if str(row.get("result") or "") == "FAIL")
    total = len(ordered)
    pass_cls = "ok" if total and passed == total else "warn" if passed >= total / 2 else "bad"
    bts_fw = str(meta.get("bts_fw") or "—")
    cpe_fw = str(meta.get("cpe_fw") or "—")
    bts_ip = str(meta.get("bts_ip") or "—")
    cpe_ip = str(meta.get("cpe_ip") or "—")
    generated = datetime.now().strftime("%Y-%m-%d %H:%M")
    series, default_key = _series_payload(ordered)
    log_rows = _log_rows(ordered)

    document = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width, initial-scale=1"/>
  <title>UBR Traffic Shaping</title>
  <link rel="preconnect" href="https://fonts.googleapis.com"/>
  <link href="https://fonts.googleapis.com/css2?family=Figtree:wght@400;500;600;700&family=Fraunces:opsz,wght@9..144,500;9..144,600&display=swap" rel="stylesheet"/>
  <script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.min.js"></script>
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
            <div class="hero-logo">
              <img src="{senao_logo_src()}" alt="Senao Networks"/>
            </div>
            <div>
              <div class="hero-eyebrow">Traffic shaping report</div>
              <h1>Traffic Shaping</h1>
            </div>
          </div>
          <div class="hero-meta">
            <span class="meta-chip">BTS {escape(bts_ip)}</span>
            <span class="meta-chip">BTS FW {escape(bts_fw)}</span>
            <span class="meta-chip">SU {escape(cpe_ip)}</span>
            <span class="meta-chip">SU FW {escape(cpe_fw)}</span>
          </div>
        </div>
        <div class="hero-status">
          <div class="hero-badge {pass_cls}">{passed}/{total} passed</div>
          <div class="hero-time">{escape(generated)}</div>
        </div>
      </div>
      <div class="overview-strip">
        <article class="ov-card tone-{pass_cls}">
          <div class="ov-label">Result</div>
          <div class="ov-value">{passed}<span>/{total}</span></div>
          <div class="ov-sub">DDRS enabled</div>
        </article>
        <article class="ov-card">
          <div class="ov-label">Failed</div>
          <div class="ov-value">{failed}<span>cases</span></div>
          <div class="ov-sub">cap not reached or above the limit</div>
        </article>
        <article class="ov-card">
          <div class="ov-label">Plan</div>
          <div class="ov-value">{total}<span>cases</span></div>
          <div class="ov-sub">{escape(str(meta.get('duration_s') or '—'))}s traffic, stability uses the form</div>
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

    <section class="panel span-12 chart-panel" id="chartSection">
      <div class="chart-head">
        <h2>Throughput over the run</h2>
        <div class="series-title" id="seriesTitle">Select a case</div>
        <div class="series-meta" id="seriesMeta">Click a row to plot downlink and uplink against the cap.</div>
      </div>
      <div class="chart-wrap">
        <canvas id="timeSeriesChart"></canvas>
      </div>
    </section>

    <section class="panel span-12">
      <div class="panel-head">
        <div>
          <h2>Results</h2>
          <p class="panel-desc">20 MHz cases, then 40 MHz. Click a row for the live chart.</p>
        </div>
      </div>
      <div class="table-scroll">
        <table class="data-table" id="iterLog">
          <thead>
            <tr>
              <th>Case</th><th>Title</th><th>BW</th>
              <th>DL cap</th><th>UL cap</th>
              <th>Measured DL</th><th>Measured UL</th>
              <th>Result</th><th>Detail</th>
            </tr>
          </thead>
          <tbody>
            {''.join(log_rows)}
          </tbody>
        </table>
      </div>
    </section>
  </main>
  <script>
    const seriesData = {json.dumps(series)};
    let activeKey = {json.dumps(default_key)};
    const gridColor = 'rgba(148,163,184,0.25)';
    const chartEl = document.getElementById('timeSeriesChart');
    const chart = new Chart(chartEl, {{
      type: 'line',
      data: {{ labels: [], datasets: [] }},
      options: {{
        responsive: true,
        maintainAspectRatio: false,
        interaction: {{ mode: 'index', intersect: false }},
        plugins: {{
          legend: {{
            labels: {{ color: '#64748b', font: {{ family: 'Figtree', size: 12, weight: '600' }} }}
          }},
          tooltip: {{
            backgroundColor: '#ffffff',
            borderColor: '#e2e7ee',
            borderWidth: 1,
            titleColor: '#1e293b',
            bodyColor: '#64748b',
            titleFont: {{ family: 'Figtree', weight: '700' }},
            bodyFont: {{ family: 'Figtree' }},
            padding: 12,
            cornerRadius: 10
          }}
        }},
        scales: {{
          x: {{
            title: {{ display: true, text: 'Seconds', color: '#64748b', font: {{ weight: '600' }} }},
            ticks: {{ color: '#64748b', font: {{ family: 'Figtree' }} }},
            grid: {{ color: gridColor }}
          }},
          y: {{
            title: {{ display: true, text: 'Throughput (Mbps)', color: '#64748b', font: {{ weight: '600' }} }},
            ticks: {{ color: '#64748b' }},
            grid: {{ color: gridColor }},
            suggestedMin: 0
          }}
        }}
      }}
    }});

    function selectCase(key) {{
      activeKey = String(key);
      document.querySelectorAll('#iterLog tr.case-row').forEach(el => {{
        el.classList.toggle('selected', el.dataset.key === activeKey);
      }});
      const series = seriesData[activeKey] || {{ labels: [], dl: [], ul: [] }};
      document.getElementById('seriesTitle').textContent = series.title || 'Select a case';
      document.getElementById('seriesMeta').textContent = series.detail || 'No detail';
      const capDl = Number(series.dl_cap || 0);
      const capUl = Number(series.ul_cap || 0);
      const labels = series.labels || [];
      const peak = Math.max(capDl, capUl, 1, ...(series.dl || []), ...(series.ul || []));
      chart.options.scales.y.min = 0;
      chart.options.scales.y.max = labels.length ? undefined : peak;
      chart.data.labels = labels;
      chart.data.datasets = [
        {{
          label: 'Downlink RX',
          data: series.dl || [],
          borderColor: '#2563eb',
          backgroundColor: 'rgba(37,99,235,0.12)',
          fill: true,
          tension: 0.2,
          pointRadius: 2,
          borderWidth: 2
        }},
        {{
          label: 'Uplink RX',
          data: series.ul || [],
          borderColor: '#059669',
          backgroundColor: 'rgba(5,150,105,0.08)',
          fill: false,
          tension: 0.2,
          pointRadius: 2,
          borderWidth: 2
        }},
        {{
          label: 'DL cap',
          data: labels.map(() => capDl),
          borderColor: '#db2777',
          borderDash: [6, 4],
          pointRadius: 0,
          borderWidth: 1.5,
          fill: false
        }},
        {{
          label: 'UL cap',
          data: labels.map(() => capUl),
          borderColor: '#9a6b2f',
          borderDash: [2, 4],
          pointRadius: 0,
          borderWidth: 1.5,
          fill: false
        }}
      ];
      chart.update();
    }}

    document.querySelectorAll('#iterLog tr.case-row').forEach(el => {{
      el.addEventListener('click', () => selectCase(el.dataset.key));
    }});
    if (activeKey) selectCase(activeKey);
  </script>
</body>
</html>
"""
    path.write_text(document, encoding="utf-8")
    print(f"[REPORT] {path}")
    print(f"[REPORT] {csv_path}")


def _ordered_rows(rows: list[dict]) -> list[dict]:
    ranked = list(enumerate(rows))
    ranked.sort(key=lambda item: (_bw_rank(str(item[1].get("bandwidth") or "")), item[0]))
    return [row for _, row in ranked]


def _bw_rank(bandwidth: str) -> int:
    digits = "".join(ch for ch in bandwidth if ch.isdigit())
    return {"20": 0, "40": 1, "80": 2, "160": 3}.get(digits, 9)


def _series_payload(rows: list[dict]) -> tuple[dict, str]:
    payload: dict[str, dict] = {}
    default_key = "0" if rows else ""
    for index, row in enumerate(rows):
        samples = list(row.get("samples") or [])
        if samples and default_key == "0" and not (rows[0].get("samples")):
            default_key = str(index)
        payload[str(index)] = {
            "title": f"{row.get('case_id') or ''} {row.get('title') or ''} {row.get('bandwidth') or ''}".strip(),
            "detail": str(row.get("detail") or "No live samples for this case."),
            "labels": [str(point.get("t")) for point in samples],
            "dl": [point.get("dl") for point in samples],
            "ul": [point.get("ul") for point in samples],
            "dl_cap": _num(row.get("dllmt_mbps")),
            "ul_cap": _num(row.get("ullmt_mbps")),
        }
    return payload, default_key


def _log_rows(rows: list[dict]) -> list[str]:
    counts: dict[str, int] = {}
    for row in rows:
        bandwidth = str(row.get("bandwidth") or "—")
        counts[bandwidth] = counts.get(bandwidth, 0) + 1
    html: list[str] = []
    previous = ""
    for index, row in enumerate(rows):
        bandwidth = str(row.get("bandwidth") or "—")
        if bandwidth != previous:
            tone = _bw_tone(bandwidth)
            count = counts[bandwidth]
            html.append(
                f"<tr class='bw-group-sep bw-tone-{tone}'>"
                f"<td colspan='9'>{_bw_chip(bandwidth)}"
                f"<span class='bw-group-meta'>{count} case{'s' if count != 1 else ''}</span></td></tr>"
            )
            previous = bandwidth
        result = str(row.get("result") or "")
        row_cls = "row-pass" if result == "PASS" else "row-fail" if result == "FAIL" else "row-skip"
        tone = _bw_tone(bandwidth)
        html.append(
            f"<tr class='case-row {row_cls} bw-tone-{tone}' data-key='{index}'>"
            f"<td class='mono'>{escape(str(row.get('case_id') or ''))}</td>"
            f"<td class='title'>{escape(str(row.get('title') or ''))}</td>"
            f"<td>{_bw_chip(bandwidth)}</td>"
            f"<td class='mono'>{escape(_mbps(row.get('dllmt_mbps')))}</td>"
            f"<td class='mono'>{escape(_mbps(row.get('ullmt_mbps')))}</td>"
            f"<td class='mono'>{escape(_mbps(row.get('measured_dl_mbps')))}</td>"
            f"<td class='mono'>{escape(_mbps(row.get('measured_ul_mbps')))}</td>"
            f"<td>{_status_pill(result) if result in {'PASS', 'FAIL', 'SKIP'} else escape(result or '—')}</td>"
            f"<td class='detail'>{escape(str(row.get('detail') or ''))}</td>"
            "</tr>"
        )
    return html


def _mbps(value: object) -> str:
    text = str(value or "").strip()
    if not text:
        return "—"
    if text.endswith("Mbps"):
        return text
    return f"{text} Mbps"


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

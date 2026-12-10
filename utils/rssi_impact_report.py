"""HTML report for RSSI impact testing — Grafana matrix theme."""

from __future__ import annotations

from datetime import datetime, timezone
from html import escape
from pathlib import Path
from typing import Any

from utils.grafana_matrix_report import _REPORT_CSS, _status_pill
from utils.senao_branding import senao_logo_src

_EXTRA_CSS = """
    .overview-strip {
      grid-template-columns: repeat(4, minmax(0, 1fr));
    }
    table.tput-table {
      width: 100%;
      border-collapse: separate;
      border-spacing: 0;
      border: 1px solid var(--line);
      border-radius: 12px;
      overflow: hidden;
      background: #f8fbff;
    }
    table.tput-table th,
    table.tput-table td {
      padding: 14px 16px;
      text-align: center;
      font-variant-numeric: tabular-nums;
      border-bottom: 1px solid var(--line);
      white-space: nowrap;
    }
    table.tput-table th {
      font-size: 12px;
      letter-spacing: 0.04em;
      text-transform: uppercase;
      color: var(--muted);
      background: #eef4fb;
      font-weight: 700;
    }
    table.tput-table th:first-child,
    table.tput-table td.label {
      text-align: left;
      font-weight: 700;
    }
    table.tput-table tbody tr:last-child td { border-bottom: none; }
    table.tput-table td.tput-main {
      font-size: 20px;
      font-weight: 700;
      color: #0f2744;
    }
    table.tput-table td.tput-loss {
      font-size: 16px;
      font-weight: 600;
    }
    table.tput-table .pill { font-size: 12px; padding: 5px 11px; }
    tr.row-fail > td { background: #fff7f7; }
    tr.row-pass > td { background: #f7fbf8; }
    h3.section-title {
      margin: 8px 0 12px;
      font-size: 18px;
      font-weight: 700;
      color: var(--ink);
    }
    pre.ap-log {
      margin: 0 12px 12px;
      padding: 14px 16px;
      border-radius: 12px;
      border: 1px solid var(--line);
      background: #f7f9fc;
      color: #334155;
      font-family: ui-monospace, "Cascadia Code", "SF Mono", monospace;
      font-size: 12px;
      line-height: 1.45;
      white-space: pre-wrap;
      overflow: auto;
      max-height: 260px;
    }
    details.ap-entry {
      margin-top: 10px;
      border: 1px solid var(--line);
      border-radius: 12px;
      background: #fff;
    }
    details.ap-entry summary {
      cursor: pointer;
      padding: 12px 14px;
      font-size: 13px;
      font-weight: 600;
      color: var(--ink);
      list-style: none;
    }
    details.ap-entry summary::-webkit-details-marker { display: none; }
    .panel-desc {
      margin: 0 0 14px;
      color: var(--muted);
      font-size: 14px;
      line-height: 1.45;
    }
    .note-cell {
      max-width: 280px;
      white-space: normal !important;
      text-align: left !important;
      font-size: 12px;
      color: var(--muted);
    }
"""


def _num(value: object, digits: int = 1) -> str:
    try:
        return f"{float(value):.{digits}f}"
    except (TypeError, ValueError):
        return "—"


def _int(value: object) -> str:
    try:
        return str(int(value))
    except (TypeError, ValueError):
        return "—"


def _verdict_tone(verdict: str) -> str:
    text = (verdict or "").upper()
    if text == "PASS":
        return "ok"
    if text == "FAIL":
        return "bad"
    return "warn"


def write_rssi_impact_report(payload: dict[str, Any], path: Path) -> Path:
    """Write a standalone Grafana-themed HTML report for RSSI impact runs."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    when = payload.get("executed_at") or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    rows = list(payload.get("rows") or [])
    passed = sum(1 for row in rows if str(row.get("verdict") or "").upper() == "PASS")
    failed = sum(1 for row in rows if str(row.get("verdict") or "").upper() == "FAIL")
    overall = str(payload.get("verdict") or ("PASS" if rows and failed == 0 else "FAIL"))
    tone = _verdict_tone(overall)

    body_rows: list[str] = []
    ap_blocks: list[str] = []
    for row in rows:
        verdict = str(row.get("verdict") or "—").upper()
        row_cls = "row-pass" if verdict == "PASS" else ("row-fail" if verdict == "FAIL" else "")
        body_rows.append(
            f"<tr class='{row_cls}'>"
            f"<td class='label'>{escape(str(row.get('label') or ''))}</td>"
            f"<td>{_int(row.get('target_rssi_dbm'))}</td>"
            f"<td>{_int(row.get('heard_rssi_dbm'))}</td>"
            f"<td>{_int(row.get('secondary_tx_dbm'))}</td>"
            f"<td>{_int(row.get('tpscale'))}</td>"
            f"<td>{_int(row.get('obss_pct'))}</td>"
            f"<td>{_int(row.get('util_pct'))}</td>"
            f"<td>{_int(row.get('free_pct'))}</td>"
            f"<td class='tput-main'>{_num(row.get('dl_rx_mbps'))} / {_num(row.get('ul_rx_mbps'))}</td>"
            f"<td class='tput-loss'>{_num(row.get('dl_loss_pct'), 2)} / {_num(row.get('ul_loss_pct'), 2)}</td>"
            f"<td>{_num(row.get('avg_obss_pct'))} / {_num(row.get('avg_util_pct'))} / {_num(row.get('avg_free_pct'))}</td>"
            f"<td>{_status_pill(verdict if verdict in {'PASS', 'FAIL', 'SKIP'} else 'SKIP')}</td>"
            f"<td class='note-cell'>{escape(str(row.get('note') or '') or '—')}</td>"
            "</tr>"
        )
        ap_raw = str(row.get("ap_table") or "").strip()
        if ap_raw:
            ap_blocks.append(
                "<details class='ap-entry'>"
                f"<summary>{escape(str(row.get('label') or 'AP table'))} — "
                f"wlanconfig ath1 list ap · heard {_int(row.get('heard_rssi_dbm'))} dBm · "
                f"TX {_int(row.get('secondary_tx_dbm'))} · tpscale {_int(row.get('tpscale'))}</summary>"
                f"<pre class='ap-log'>{escape(ap_raw)}</pre>"
                "</details>"
            )
    if not body_rows:
        body_rows.append("<tr><td colspan='13'>No RSSI impact rows</td></tr>")

    logo = senao_logo_src()
    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width, initial-scale=1"/>
  <title>UBR RSSI Impact Testing</title>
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
              <div class="hero-eyebrow">RSSI impact testing</div>
              <h1>Co-channel RSSI vs primary throughput</h1>
            </div>
          </div>
          <div class="hero-meta">
            <span class="meta-chip">primary {escape(str(payload.get('primary') or '—'))}</span>
            <span class="meta-chip">CPE {escape(str(payload.get('primary_cpe') or '—'))}</span>
            <span class="meta-chip">secondary {escape(str(payload.get('secondary') or '—'))}</span>
            <span class="meta-chip">TRex {escape(str(payload.get('trex_server') or '—'))}</span>
            <span class="meta-chip">ch {escape(str(payload.get('channel') or '—'))} · {escape(str(payload.get('htmode') or '—'))}</span>
            <span class="meta-chip">shaping {escape(str(payload.get('primary_shaping') or 'off'))}</span>
            <span class="meta-chip">{escape(str(payload.get('stand') or ''))}</span>
          </div>
        </div>
        <div class="hero-status">
          <div class="hero-badge {tone}">{escape(overall)} · {passed}/{len(rows)}</div>
          <div class="hero-time">{escape(str(when))}</div>
        </div>
      </div>
      <div class="overview-strip">
        <article class="ov-card tone-{tone}">
          <div class="ov-label">Overall</div>
          <div class="ov-value">{escape(overall)}</div>
          <div class="ov-sub">{passed} passed · {failed} failed</div>
        </article>
        <article class="ov-card">
          <div class="ov-label">Channel</div>
          <div class="ov-value">{escape(str(payload.get('channel') or '—'))}</div>
          <div class="ov-sub">{escape(str(payload.get('htmode') or '—'))}</div>
        </article>
        <article class="ov-card">
          <div class="ov-label">TRex offer</div>
          <div class="ov-value">{escape(str(payload.get('offer_mbps') or '—'))}<span>Mbps</span></div>
          <div class="ov-sub">{escape(str(payload.get('duration_s') or '—'))}s per target · bidi</div>
        </article>
        <article class="ov-card">
          <div class="ov-label">RSSI window</div>
          <div class="ov-value">±{escape(str(payload.get('rssi_tolerance_db') or '3'))}<span>dB</span></div>
          <div class="ov-sub">TX + tpscale 0–4 on secondary</div>
        </article>
      </div>
    </div>
  </header>

  <main class="grid">
    <section class="panel span-12">
      <div class="panel-head"><h2>Results</h2></div>
      <p class="panel-desc">
        Secondary is parked on the primary channel. Heard RSSI comes from
        <code>wlanconfig ath1 list ap</code> on primary. Secondary TX power and
        <code>cfg80211tool wifi1 tpscale</code> (0–4) are tuned to each target,
        then primary max throughput is measured with TRex while OBSS / util / free
        are sampled. Primary traffic shaping is forced off before traffic.
      </p>
      <table class="tput-table">
        <thead>
          <tr>
            <th>Step</th>
            <th>Target</th>
            <th>Heard</th>
            <th>Sec TX</th>
            <th>tpscale</th>
            <th>OBSS %</th>
            <th>Util %</th>
            <th>Free %</th>
            <th>DL / UL Rx</th>
            <th>DL / UL Loss %</th>
            <th>Avg OBSS / Util / Free</th>
            <th>Result</th>
            <th>Note</th>
          </tr>
        </thead>
        <tbody>
          {"".join(body_rows)}
        </tbody>
      </table>
    </section>

    <section class="panel span-12">
      <div class="panel-head"><h2>AP tables</h2></div>
      <h3 class="section-title">Primary wlanconfig ath1 list ap</h3>
      {"".join(ap_blocks) or "<p>No AP table captures.</p>"}
    </section>
  </main>
</body>
</html>
"""
    path.write_text(html, encoding="utf-8")
    return path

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
    table.sample-table { width: 100%; border-collapse: collapse; }
    table.sample-table th, table.sample-table td {
      padding: 8px 10px;
      border-bottom: 1px solid var(--line);
      font-size: 14px;
      text-align: left;
    }
    .shot {
      width: 100%;
      border-radius: 12px;
      border: 1px solid var(--line);
      background: #fff;
    }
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


def write_ddrs_campaign_report(payload: dict, path: Path) -> Path:
    when = payload.get("executed_at") or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    verdict = str(payload.get("verdict") or "—")
    tone = "ok" if verdict == "PASS" else "bad"
    best = payload.get("best_ht80") or []
    monitor = payload.get("monitor") or {}
    samples = list(monitor.get("samples") or [])
    seen = monitor.get("channels_seen") or []
    passes = payload.get("passes") or []
    failures = payload.get("failures") or []
    ui = payload.get("ui_logs") or {}
    shots = ui.get("shots") or {}

    sample_rows = []
    for row in samples[-40:]:
        sample_rows.append(
            "<tr>"
            f"<td>{escape(str(row.get('t')))}</td>"
            f"<td>{escape(str(row.get('channel')))}</td>"
            f"<td>{escape(str(row.get('rate')))}</td>"
            f"<td>{escape(str(row.get('rtx_pct')))}</td>"
            "</tr>"
        )
    if not sample_rows:
        sample_rows.append("<tr><td colspan='4'>No monitor samples</td></tr>")

    pass_html = "".join(f"<li>{escape(str(item))}</li>" for item in passes) or "<li>None</li>"
    fail_html = "".join(f"<li>{escape(str(item))}</li>" for item in failures) or "<li>None</li>"

    shot_blocks = []
    for key, shot_path in shots.items():
        src = _image_src(str(shot_path))
        if not src:
            continue
        shot_blocks.append(
            f"<h3 class='figure-title'>{escape(key)} logs</h3>"
            f"<img class='shot' alt='{escape(key)}' src='{src}'/>"
        )

    logo = senao_logo_src()
    page = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width, initial-scale=1"/>
  <title>UBR DDRS Campaign</title>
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
              <div class="hero-eyebrow">DDRS campaign</div>
              <h1>DCS and DDRS observation</h1>
            </div>
          </div>
          <div class="hero-meta">
            <span class="meta-chip">primary {escape(str(payload.get('primary') or ''))}</span>
            <span class="meta-chip">BTS FW {escape(str(payload.get('primary_fw') or '—'))}</span>
            <span class="meta-chip">secondary {escape(str(payload.get('secondary') or ''))}</span>
            <span class="meta-chip">link-test 5+5</span>
            <span class="meta-chip">{escape(str(payload.get('stand') or ''))}</span>
          </div>
        </div>
        <div class="hero-status">
          <div class="hero-badge {tone}">{escape(verdict)}</div>
          <div class="hero-time">{escape(str(when))}</div>
        </div>
      </div>
      <div class="overview-strip">
        <article class="ov-card tone-{tone}">
          <div class="ov-label">Verdict</div>
          <div class="ov-value">{escape(verdict)}</div>
          <div class="ov-sub">PER limit {escape(str(payload.get('per_limit')))}%</div>
        </article>
        <article class="ov-card">
          <div class="ov-label">HT80 best-3</div>
          <div class="ov-value">{escape(', '.join(str(c) for c in best) or '—')}</div>
          <div class="ov-sub">DCS selected list</div>
        </article>
        <article class="ov-card">
          <div class="ov-label">Channels seen</div>
          <div class="ov-value">{escape(', '.join(str(c) for c in seen) or '—')}</div>
          <div class="ov-sub">via iwconfig during monitor</div>
        </article>
      </div>
    </div>
  </header>
  <main class="grid">
    <section class="panel span-12">
      <div class="panel-head">
        <h2>Result</h2>
        <span class="meta-chip">operating ch {escape(str(payload.get('operating_channel')))}</span>
        <span class="meta-chip">monitor {escape(str(monitor.get('duration_s')))}s</span>
      </div>
      <h3>Passes</h3>
      <ul>{pass_html}</ul>
      <h3>Failures</h3>
      <ul>{fail_html}</ul>
    </section>
    <section class="panel span-12">
      <div class="panel-head"><h2>Monitor samples</h2></div>
      <table class="sample-table">
        <thead><tr><th>t (s)</th><th>Channel</th><th>DDRS rate</th><th>RTX %</th></tr></thead>
        <tbody>{''.join(sample_rows)}</tbody>
      </table>
    </section>
    <section class="panel span-12">
      <div class="panel-head"><h2>LuCI log captures</h2></div>
      {''.join(shot_blocks) or '<p>No LuCI screenshots.</p>'}
    </section>
    <section class="panel span-12">
      <div class="panel-head"><h2>DDRS events (device file)</h2></div>
      <pre class="log-block">{escape(str(payload.get('ddrs_log_tail') or ''))}</pre>
    </section>
    <section class="panel span-12">
      <div class="panel-head"><h2>Wireless events (device file)</h2></div>
      <pre class="log-block">{escape(str(payload.get('wireless_log_tail') or ''))}</pre>
    </section>
    <section class="panel span-12">
      <div class="panel-head"><h2>dmesg (DDRS / PER / channel)</h2></div>
      <pre class="log-block">{escape(str(payload.get('dmesg_tail') or ''))}</pre>
    </section>
  </main>
</body>
</html>
"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(page, encoding="utf-8")
    return path

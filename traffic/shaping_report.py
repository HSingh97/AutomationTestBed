"""Traffic-shaping HTML in the Senao validation execution report."""

from __future__ import annotations

import csv
import os
from datetime import datetime
from html import escape
from pathlib import Path

from traffic.shaping_cases import CASES
from utils.regression_report import _render_testbed_summary_table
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

_GROUP_ORDER = (
    "Bandwidth Profile Validation",
    "Enable/Disable Functionality",
    "Bandwidth change on running link",
    "Negative Tests",
    "Stability",
    "Custom sweep",
)

_CASE_GROUP = {case.case_id: case.group for case in CASES}

_CRITICAL = (
    "no route",
    "ssh",
    "did not boot",
    "did not return",
    "did not form",
    "no samples",
    "no throughput",
    "not started",
    "did not apply",
    "limits did not",
    "bandwidth apply failed",
    "connect to host",
)

_STATUS_STYLE = {
    "PASSED": ("#10b981", "#ecfdf5", "Outcome:"),
    "PARTIAL": ("#d97706", "#fffbeb", "Test Partial:"),
    "FAILED": ("#ef4444", "#fef2f2", "Critical Execution Error:"),
}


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

    grouped = _grouped_rows(rows)
    stats = {"total": len(rows), "passed": 0, "partial": 0, "failed": 0}
    for records in grouped.values():
        for row in records:
            status = _display_status(row)
            if status == "PASSED":
                stats["passed"] += 1
            elif status == "PARTIAL":
                stats["partial"] += 1
            else:
                stats["failed"] += 1

    group_options = "".join(
        f'<option value="{escape(name)}">{escape(name)}</option>\n' for name in grouped
    )
    body = _result_rows(grouped)
    testbed_table = _render_testbed_summary_table(_testbed_summary(meta))
    build_no = str(meta.get("build_number") or os.environ.get("BUILD_NUMBER") or "").strip() or "—"
    target = str(meta.get("target") or meta.get("bts_ip") or "—")
    report_timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    document = f"""<!DOCTYPE html>
<html lang="en">
<head>
    <title>Senao Quality Assurance Report</title>
    <style>
        @import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap');
        body {{ font-family: 'Inter', sans-serif; background-color: #eef2f7; color: #334155; margin: 0; padding: 28px 18px; }}
        .wrap {{ max-width: min(1600px, 96vw); margin: 0 auto; }}
        .hero {{
          background: linear-gradient(135deg, #0f172a 0%, #1e3a8a 60%, #2563eb 100%);
          color: #fff; border-radius: 14px; padding: 22px 26px; margin-bottom: 18px;
          display: flex; justify-content: space-between; align-items: center; gap: 20px;
        }}
        .hero-main {{ flex: 1; min-width: 0; }}
        .hero h1 {{ margin: 0 0 8px; font-size: 24px; }}
        .hero-date {{ margin: 0; font-size: 14px; opacity: 0.92; font-weight: 500; }}
        .hero-logo {{
          flex-shrink: 0; background: #fff; border-radius: 10px; padding: 10px 14px;
          box-shadow: 0 2px 8px rgba(15,23,42,0.15);
        }}
        .hero-logo img {{ display: block; height: 42px; width: auto; }}
        .container {{ background: #ffffff; border-radius: 12px; box-shadow: 0 4px 6px -1px rgba(0,0,0,0.05), 0 2px 4px -1px rgba(0,0,0,0.03); overflow: hidden; border: 1px solid #cbd5e1; }}
        .panel-top {{ padding: 20px 40px; border-bottom: 1px solid #e2e8f0; background: #fff; }}
        .panel-top h2 {{ margin: 0 0 12px; font-size: 17px; color: #0f172a; }}
        .run-meta {{ display: flex; gap: 24px; flex-wrap: wrap; font-size: 13px; color: #475569; margin-top: 14px; }}
        .run-meta strong {{ color: #0f172a; }}
        .panel-top h3 {{ margin: 18px 0 12px; font-size: 15px; color: #0f172a; }}
        table.data-table {{
          width: 100%; max-width: 100%; border-collapse: collapse; background: #fff;
          border: 2px solid #cbd5e1; border-radius: 8px; overflow: hidden;
          box-shadow: 0 1px 3px rgba(15,23,42,0.06);
        }}
        table.data-table th, table.data-table td {{
          border: 1px solid #cbd5e1; padding: 12px 16px; text-align: center;
        }}
        table.data-table thead th {{
          background: #f8fafc; color: #1e3a8a; font-size: 13px; font-weight: 700;
          text-transform: uppercase; letter-spacing: 0.5px;
        }}
        table.data-table th.corner {{ background: #f1f5f9; width: 100px; }}
        table.data-table th.row-label {{
          text-align: left; background: #f8fafc; color: #0f172a;
          font-size: 13px; font-weight: 600; padding-left: 14px;
          text-transform: uppercase;
        }}
        table.data-table td {{ background: #fff; }}
        .ip-cell {{ white-space: nowrap; font-family: Consolas, Monaco, monospace; font-size: 12px; }}
        .summary-cards {{ display: flex; flex-wrap: wrap; padding: 30px 40px; gap: 16px; background-color: #f8fafc; border-bottom: 1px solid #e2e8f0; }}
        .card {{ flex: 1 1 140px; min-width: 120px; padding: 18px 12px; border-radius: 10px; text-align: center; border: 1px solid #e2e8f0; background: #ffffff; box-shadow: 0 1px 3px rgba(0,0,0,0.02); cursor: pointer; transition: all 0.2s ease; }}
        .card:hover {{ transform: translateY(-3px); box-shadow: 0 4px 6px -1px rgba(0,0,0,0.1); }}
        .card.active {{ border-width: 2px; box-shadow: inset 0 0 0 1px rgba(0,0,0,0.05); transform: scale(0.98); }}
        .card h3 {{ margin: 0; font-size: 32px; font-weight: 700; color: #0f172a; pointer-events: none; }}
        .card p {{ margin: 8px 0 0 0; font-size: 12px; color: #64748b; text-transform: uppercase; font-weight: 600; letter-spacing: 0.5px; pointer-events: none; }}
        .content {{ padding: 0 40px 40px 40px; }}
        .controls {{ display: flex; justify-content: space-between; align-items: center; margin: 25px 0 15px 0; }}
        .filter-group select {{ padding: 8px 12px; border-radius: 6px; border: 1px solid #cbd5e1; font-family: 'Inter', sans-serif; font-size: 13px; color: #334155; outline: none; cursor: pointer; }}
        .filter-group label {{ font-weight: 600; font-size: 13px; color: #475569; margin-right: 10px; }}
        table.results-table {{ width: 100%; border-collapse: collapse; }}
        .results-table th, .results-table td {{ padding: 16px 20px; text-align: left; border-bottom: 1px solid #e2e8f0; vertical-align: top; }}
        .results-table th {{ background-color: #ffffff; color: #64748b; font-weight: 600; text-transform: uppercase; font-size: 12px; letter-spacing: 0.5px; border-bottom: 2px solid #e2e8f0; }}
        .results-table tr:hover {{ background-color: #f8fafc; transition: background-color 0.2s ease; }}
        .group-header {{ background-color: #f1f5f9 !important; color: #334155; font-weight: 700; font-size: 13px; text-transform: uppercase; letter-spacing: 1px; padding-top: 24px; border-bottom: 2px solid #cbd5e1; }}
        .badge {{ padding: 6px 12px; border-radius: 6px; font-size: 11px; font-weight: 700; text-align: center; display: inline-block; letter-spacing: 0.5px; text-transform: uppercase; box-shadow: 0 1px 2px rgba(0,0,0,0.05); }}
        .reason-cell {{ font-size: 13px; color: #475569; line-height: 1.6; word-break: break-word; }}
        .reason-title {{ font-weight: 600; color: #0f172a; margin-bottom: 10px; }}
        .failure-list {{ margin-top: 6px; }}
        .failure-item {{ position: relative; padding-left: 14px; margin-bottom: 8px; }}
        .failure-item::before {{ content: "•"; position: absolute; left: 0; color: #ef4444; font-weight: bold; }}
        .module-name-cell {{ max-width: 280px; }}
        .module-name-short {{ font-weight: 500; color: #334155; line-height: 1.45; white-space: nowrap; }}
    </style>
    <script>
        let currentStatus = 'ALL';
        let currentGroup = 'ALL';

        function setStatusFilter(status, element) {{
            currentStatus = status;
            document.querySelectorAll('.card').forEach(c => c.classList.remove('active'));
            element.classList.add('active');
            applyFilters();
        }}

        function setGroupFilter(group) {{
            currentGroup = group;
            applyFilters();
        }}

        function applyFilters() {{
            const testRows = document.querySelectorAll('.test-row');
            const groupHeaders = document.querySelectorAll('.group-header-row');
            let groupVisibility = {{}};
            groupHeaders.forEach(h => groupVisibility[h.dataset.group] = 0);
            testRows.forEach(row => {{
                const statusMatch = currentStatus === 'ALL' || row.dataset.status === currentStatus;
                const groupMatch = currentGroup === 'ALL' || row.dataset.group === currentGroup;
                if (statusMatch && groupMatch) {{
                    row.style.display = '';
                    groupVisibility[row.dataset.group]++;
                }} else {{
                    row.style.display = 'none';
                }}
            }});
            groupHeaders.forEach(header => {{
                header.style.display = groupVisibility[header.dataset.group] > 0 ? '' : 'none';
            }});
        }}
    </script>
</head>
<body>
    <div class="wrap">
        <header class="hero">
            <div class="hero-main">
                <h1>Senao UBR Validation Execution Report</h1>
                <p class="hero-date">{escape(report_timestamp)}</p>
            </div>
            <div class="hero-logo">
                <img src="{senao_logo_src()}" alt="Senao Networks"/>
            </div>
        </header>
        <div class="container">
        <section class="panel-top">
            <h2>Testbed Summary</h2>
            {testbed_table}
            <h3>Run Summary</h3>
            <div class="run-meta">
                <span><strong>Build release:</strong> #{escape(str(build_no))}</span>
                <span><strong>Target device:</strong> {escape(target)}</span>
            </div>
        </section>
        <div class="summary-cards">
            <div class="card active" style="border-bottom: 4px solid #64748b;" onclick="setStatusFilter('ALL', this)">
                <h3>{stats['total']}</h3><p>Total Executed</p>
            </div>
            <div class="card" style="border-bottom: 4px solid #10b981;" onclick="setStatusFilter('PASSED', this)">
                <h3>{stats['passed']}</h3><p style="color: #10b981;">Fully Passed</p>
            </div>
            <div class="card" style="border-bottom: 4px solid #f59e0b;" onclick="setStatusFilter('PARTIAL', this)">
                <h3>{stats['partial']}</h3><p style="color: #f59e0b;">Partial (Mismatches)</p>
            </div>
            <div class="card" style="border-bottom: 4px solid #ef4444;" onclick="setStatusFilter('FAILED', this)">
                <h3>{stats['failed']}</h3><p style="color: #ef4444;">Critical Failures</p>
            </div>
        </div>
        <div class="content">
            <div class="controls">
                <div class="filter-group">
                    <label for="groupFilter">Filter by Test Group:</label>
                    <select id="groupFilter" onchange="setGroupFilter(this.value)">
                        <option value="ALL">All Groups</option>
                        {group_options}
                    </select>
                </div>
            </div>
            <table class="results-table">
                <thead>
                    <tr>
                        <th style="width:12%">Module ID</th>
                        <th style="width:22%">Module Name</th>
                        <th style="width:12%">Status</th>
                        <th style="width:54%">Execution Details</th>
                    </tr>
                </thead>
                <tbody>
{body}
                </tbody>
            </table>
        </div>
        </div>
    </div>
</body>
</html>
"""
    path.write_text(document, encoding="utf-8")
    print(f"[REPORT] {path}")
    print(f"[REPORT] {csv_path}")


def _testbed_summary(meta: dict) -> dict:
    def side(prefix: str, ip_key: str) -> dict:
        return {
            "model": str(meta.get(f"{prefix}_model") or "—"),
            "fw_version": str(meta.get(f"{prefix}_fw") or "—"),
            "ip": str(meta.get(ip_key) or "—"),
            "vlan": str(meta.get(f"{prefix}_vlan") or "—"),
        }

    return {"bts": side("bts", "bts_ip"), "cpe": side("cpe", "cpe_ip")}


def _grouped_rows(rows: list[dict]) -> dict[str, list[dict]]:
    buckets: dict[str, list[dict]] = {}
    for row in rows:
        name = str(row.get("group") or _CASE_GROUP.get(str(row.get("case_id") or ""), "") or "Custom sweep")
        buckets.setdefault(name, []).append(row)
    ordered: dict[str, list[dict]] = {}
    for name in _GROUP_ORDER:
        if name in buckets:
            ordered[name] = sorted(buckets.pop(name), key=_case_sort)
    for name in sorted(buckets):
        ordered[name] = sorted(buckets[name], key=_case_sort)
    return ordered


def _case_sort(row: dict) -> tuple:
    case_id = str(row.get("case_id") or "")
    digits = "".join(ch for ch in case_id if ch.isdigit())
    return (int(digits) if digits else 10_000, case_id, str(row.get("bandwidth") or ""))


def _display_status(row: dict) -> str:
    result = str(row.get("result") or "").upper()
    if result == "PASS":
        return "PASSED"
    detail = str(row.get("detail") or "").lower()
    measured = str(row.get("measured_dl_mbps") or "").strip() or str(row.get("measured_ul_mbps") or "").strip()
    if any(token in detail for token in _CRITICAL) or not measured:
        return "FAILED"
    return "PARTIAL"


def _result_rows(grouped: dict[str, list[dict]]) -> str:
    html: list[str] = []
    for group_name, records in grouped.items():
        html.append(
            f"""
                    <tr class="group-header-row" data-group="{escape(group_name)}">
                        <td colspan="4" class="group-header">↳ Test Group: {escape(group_name)}</td>
                    </tr>
            """
        )
        for row in records:
            status = _display_status(row)
            color, bg, title = _STATUS_STYLE[status]
            title_color = "#0f172a" if status == "PASSED" else color
            name = str(row.get("title") or row.get("bandwidth") or "").strip() or "—"
            case_id = str(row.get("case_id") or "—")
            bullets = "".join(
                f"<div class='failure-item'>{escape(item)}</div>" for item in _detail_lines(row)
            )
            html.append(
                f"""
                    <tr class="test-row" data-group="{escape(group_name)}" data-status="{status}">
                        <td style="font-weight: 600; color: #0f172a; white-space: nowrap;">{escape(case_id)}</td>
                        <td class="module-name-cell"><div class="module-name-short">{escape(name)}</div></td>
                        <td><span class="badge" style="background-color: {bg}; color: {color}; border: 1px solid {color}40;">{status}</span></td>
                        <td class="reason-cell"><div class='reason-title' style='color:{title_color};'>{title}</div><div class='failure-list'>{bullets}</div></td>
                    </tr>
                """
            )
    return "".join(html)


def _detail_lines(row: dict) -> list[str]:
    lines: list[str] = []
    bandwidth = str(row.get("bandwidth") or "").strip()
    if bandwidth:
        lines.append(
            f"{bandwidth} cap DL {_plain(row.get('dllmt_mbps'))} Mbps, UL {_plain(row.get('ullmt_mbps'))} Mbps"
        )
    measured_dl = str(row.get("measured_dl_mbps") or "").strip()
    measured_ul = str(row.get("measured_ul_mbps") or "").strip()
    if measured_dl or measured_ul:
        lines.append(f"Measured DL {_plain(measured_dl)} Mbps, UL {_plain(measured_ul)} Mbps")
    detail = str(row.get("detail") or "").strip()
    if detail:
        lines.extend(part.strip() for part in detail.split(";") if part.strip())
    return lines or ["No execution detail recorded."]


def _plain(value: object) -> str:
    text = str(value or "").strip()
    return text or "—"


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

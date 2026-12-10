#!/usr/bin/env python3
"""Standalone E2E iperf3 + ping latency + BTS PER capture with HTML report.

Runs from any machine that can SSH to the lab hosts. Standard library only
(plus the system tools ``ssh`` and ``sshpass``).

Flow per protocol (TCP, UDP):
  uplink (-R) -> downlink -> bidirectional (--bidir), each --duration-s seconds.
  Samples every --sample-s seconds; ping runs in parallel for latency.

Environment variables (optional overrides for the USER CONFIG block below):
  IPERF_CPE_PC_PASSWORD   SSH password for the remote iperf host (root)
  IPERF_DEVICE_PASSWORD   Root password for the BTS / CPE DUTs
  IPERF_BTS_PC_PASSWORD   Optional, only if running via a remote BTS PC
  IPERF_REPORT_DIR        Output folder (default: ./iperf_reports)

Example:
  export IPERF_BTS_PC_PASSWORD='...' IPERF_CPE_PC_PASSWORD='...' IPERF_DEVICE_PASSWORD='...'
  python3 iperf_latency_standalone.py --protocols tcp,udp --directions uplink,downlink,bidir

Outputs (in the report folder):
  Iperf_Latency_<stamp>.html   visual report (open in a browser)
  Iperf_Latency_<stamp>.json   raw results
  Iperf_Latency_<stamp>.csv    per-sample rows
  *_iperf.txt / *_ping.txt     raw iperf3 and ping logs per phase
"""

from __future__ import annotations

import argparse
import base64
import csv
import json
import os
import re
import statistics
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from typing import Any


# ===========================================================================
# USER CONFIG — edit these values directly for standalone use
# By default the script runs locally on this machine (no BTS PC SSH needed).
# Just set REMOTE_PC_IP and REMOTE_PC_PASSWORD (plus DEVICE_PASSWORD for PER/shaping).
# ===========================================================================
REMOTE_PC_IP = "192.168.3.30" # Remote iperf3 server + ping target IP
REMOTE_PC_USER = "root"       # Default SSH username for remote PC
REMOTE_PC_PASSWORD = ""       # SSH password for remote PC (e.g. "admin")

BTS_IP = "192.168.3.20"       # BTS DUT management IP (for PER)
CPE_IP = "192.168.3.21"       # CPE DUT management IP (for shaping)
DEVICE_PASSWORD = ""          # BTS/CPE DUT root password

# Optional: leave blank ("") to run iperf3 client + ping directly on THIS machine.
BTS_PC = ""
BTS_PC_PASSWORD = ""


# ---------------------------------------------------------------------------
# Report theme CSS (from the shared Grafana-style report theme)
# ---------------------------------------------------------------------------
_REPORT_CSS = """
    :root {
      --bg: #f3f5f8;
      --bg-accent: #e8eef5;
      --surface: #ffffff;
      --line: #e2e7ee;
      --line-strong: #d3dae4;
      --ink: #1e293b;
      --muted: #64748b;
      --faint: #94a3b8;
      --accent: #2f6fed;
      --accent-soft: #edf3ff;
      --ok: #1f7a55;
      --ok-soft: #eaf6f0;
      --ok-line: #bfe0cf;
      --warn: #9a6b2f;
      --warn-soft: #f8f1e6;
      --warn-line: #e6d4b5;
      --bad: #b42318;
      --bad-soft: #fef3f2;
      --bad-line: #f5c2c0;
      --bts-soft: #f7f3ee;
      --bts: #7a6448;
      --su-soft: #eef3fa;
      --su: #3f5f8a;
      --ht20: #4f6f8f;
      --ht20-soft: #eef3f7;
      --ht20-line: #c5d3e0;
      --ht40: #56648a;
      --ht40-soft: #eff1f7;
      --ht40-line: #c7cde0;
      --ht80: #8a6b4a;
      --ht80-soft: #f6f1eb;
      --ht80-line: #dfd0be;
      --ht160: #4d7460;
      --ht160-soft: #eef5f1;
      --ht160-line: #c5dbce;
      --shadow-sm: 0 1px 2px rgba(30, 41, 59, 0.04);
      --shadow: 0 1px 2px rgba(30, 41, 59, 0.04), 0 10px 28px rgba(30, 41, 59, 0.06);
      --radius: 16px;
      --radius-sm: 10px;
    }
    * { box-sizing: border-box; }
    html { scroll-behavior: smooth; }
    body {
      margin: 0;
      font-family: "Figtree", "Source Sans 3", system-ui, sans-serif;
      color: var(--ink);
      min-height: 100vh;
      background:
        radial-gradient(900px 420px at 12% -8%, rgba(47, 111, 237, 0.08), transparent 60%),
        radial-gradient(700px 380px at 92% 0%, rgba(138, 107, 74, 0.07), transparent 55%),
        linear-gradient(180deg, #f7f9fc 0%, var(--bg) 38%, #eef2f7 100%);
    }

    .hero {
      padding: 28px 20px 8px;
    }
    .hero-shell {
      max-width: 1680px;
      margin: 0 auto;
      background: var(--surface);
      border: 1px solid var(--line);
      border-radius: 22px;
      box-shadow: var(--shadow);
      overflow: hidden;
    }
    .hero-top {
      display: flex;
      justify-content: space-between;
      gap: 20px;
      align-items: center;
      padding: 24px 28px;
      background: linear-gradient(135deg, #0f172a 0%, #1e293b 62%, #1d3557 100%);
      color: #f8fafc;
      border-bottom: 1px solid #0f172a;
    }
    .hero-brand {
      display: flex;
      align-items: center;
      gap: 18px;
    }
    .hero-logo {
      background: #fff;
      border: 1px solid rgba(255,255,255,0.16);
      border-radius: 12px;
      padding: 10px 14px;
      box-shadow: 0 4px 12px rgba(0,0,0,0.18);
      display: flex;
      align-items: center;
    }
    .hero-logo img {
      display: block;
      height: 32px;
      width: auto;
    }
    .hero-eyebrow {
      font-size: 11px;
      text-transform: uppercase;
      letter-spacing: 0.16em;
      color: #93c5fd;
      font-weight: 700;
    }
    .hero h1 {
      margin: 4px 0 0;
      font-family: "Figtree", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      font-size: clamp(24px, 2.8vw, 32px);
      font-weight: 800;
      letter-spacing: -0.025em;
      line-height: 1.1;
      color: #ffffff;
    }
    .hero-meta {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      margin-top: 12px;
    }
    .meta-chip {
      padding: 5px 11px;
      border-radius: 999px;
      font-size: 12px;
      font-weight: 600;
      color: #e2e8f0;
      background: rgba(255, 255, 255, 0.10);
      border: 1px solid rgba(255, 255, 255, 0.18);
    }
    .hero-status {
      display: flex;
      flex-direction: column;
      align-items: flex-end;
      gap: 6px;
    }
    .hero-badge {
      padding: 8px 16px;
      border-radius: 999px;
      font-size: 12.5px;
      font-weight: 800;
      letter-spacing: 0.05em;
      border: 1px solid rgba(255,255,255,0.22);
      background: rgba(255,255,255,0.12);
      color: #ffffff;
    }
    .hero-badge.ok { color: #d1fae5; background: rgba(16, 185, 129, 0.22); border-color: rgba(52, 211, 153, 0.45); }
    .hero-badge.warn { color: #fef3c7; background: rgba(245, 158, 11, 0.22); border-color: rgba(251, 191, 36, 0.45); }
    .hero-badge.bad { color: #fee2e2; background: rgba(239, 68, 68, 0.22); border-color: rgba(248, 113, 113, 0.45); }
    .hero-time {
      font-size: 12px;
      color: #cbd5e1;
      font-variant-numeric: tabular-nums;
    }
      font-size: 12px;
      color: var(--faint);
      font-variant-numeric: tabular-nums;
    }

    .overview-strip {
      display: grid;
      grid-template-columns: repeat(3, minmax(0, 1fr));
      gap: 14px;
      padding: 18px 20px 20px;
      background: linear-gradient(180deg, #f7f9fc, #f3f6fa);
    }
    .ov-card {
      background: var(--surface);
      border: 1px solid var(--line);
      border-radius: 14px;
      padding: 16px 18px;
      box-shadow: var(--shadow-sm);
      position: relative;
      overflow: hidden;
    }
    .ov-card::before {
      content: "";
      position: absolute;
      left: 0; top: 0; bottom: 0;
      width: 3px;
      background: #cbd5e1;
    }
    .ov-card.tone-ok::before { background: #5fad87; }
    .ov-card.tone-warn::before { background: #c49a5a; }
    .ov-card.tone-bad::before { background: #d57979; }
    .ov-label {
      font-size: 11px;
      text-transform: uppercase;
      letter-spacing: 0.12em;
      color: var(--faint);
      font-weight: 700;
    }
    .ov-value {
      margin-top: 8px;
      font-size: 30px;
      font-weight: 700;
      letter-spacing: -0.035em;
      color: var(--ink);
      font-variant-numeric: tabular-nums;
      line-height: 1;
    }
    .ov-value span {
      font-size: 14px;
      font-weight: 600;
      color: var(--muted);
      margin-left: 5px;
    }
    .ov-sub {
      margin-top: 8px;
      font-size: 12px;
      color: var(--muted);
    }

    .grid {
      display: grid;
      grid-template-columns: repeat(12, 1fr);
      gap: 18px;
      padding: 18px 20px 48px;
      max-width: 1680px;
      margin: 0 auto;
    }
    .panel {
      background: var(--surface);
      border: 1px solid var(--line);
      border-radius: var(--radius);
      padding: 20px 22px;
      box-shadow: var(--shadow-sm);
    }
    .panel-head {
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
      gap: 12px;
      margin-bottom: 14px;
    }
    .panel h2 {
      margin: 0;
      font-size: 12px;
      font-weight: 700;
      letter-spacing: 0.14em;
      text-transform: uppercase;
      color: var(--muted);
    }
    .panel-desc {
      margin: 6px 0 0;
      font-size: 13px;
      line-height: 1.5;
      color: var(--faint);
      max-width: 72ch;
    }
    .span-12 { grid-column: span 12; }

    .device-chip {
      display: inline-flex;
      align-items: center;
      gap: 7px;
      padding: 4px 10px;
      border-radius: 999px;
      font-size: 11px;
      font-weight: 700;
      letter-spacing: 0.05em;
      text-transform: uppercase;
    }
    .device-chip .chip-dot {
      width: 7px;
      height: 7px;
      border-radius: 50%;
      background: currentColor;
      opacity: 0.75;
    }
    .device-chip.bts { color: var(--bts); background: var(--bts-soft); border: 1px solid #e6dccf; }
    .device-chip.su { color: var(--su); background: var(--su-soft); border: 1px solid #d5e0ee; }

    .heat-scroll {
      overflow: auto;
      border-radius: 12px;
      border: 1px solid var(--line);
      background: #fafbfd;
      padding: 6px;
    }
    table.heat-table {
      width: 100%;
      border-collapse: separate;
      border-spacing: 6px;
      font-size: 12px;
      background: transparent;
      min-width: max-content;
    }
    table.heat-table th, table.heat-table td {
      padding: 0;
      text-align: center;
      vertical-align: middle;
    }
    .heat-corner, .heat-bw {
      position: sticky;
      left: 0;
      z-index: 2;
      background: #fafbfd;
      font-size: 11px;
      font-weight: 700;
      letter-spacing: 0.06em;
      text-transform: uppercase;
      color: var(--muted);
      padding: 8px 10px !important;
      white-space: nowrap;
    }
    .heat-mcs {
      font-size: 10px;
      font-weight: 700;
      color: var(--faint);
      padding: 6px 4px !important;
      min-width: 48px;
    }
    .heat-cell {
      appearance: none;
      display: grid;
      place-items: center;
      width: 100%;
      min-width: 48px;
      height: 44px;
      border-radius: 10px;
      border: 1px solid var(--line);
      background: #f1f4f8;
      color: var(--ink);
      cursor: pointer;
      font-weight: 700;
      font-size: 12px;
      padding: 0;
      transition: transform .14s ease, box-shadow .14s ease, border-color .14s ease;
    }
    .heat-cell:hover, .heat-cell.selected {
      transform: translateY(-1px);
      border-color: #93b4f5;
      box-shadow: 0 8px 18px rgba(47, 111, 237, 0.12);
    }
    td.heat-cell.heat-empty, .heat-empty {
      display: grid;
      place-items: center;
      min-width: 48px;
      height: 44px;
      border-radius: 10px;
      color: var(--faint);
      background: #eef2f6;
      border: 1px dashed #c9d3e0;
      cursor: default;
    }
    .heat-pass { background: var(--ok-soft); border-color: var(--ok-line); color: var(--ok); }
    .heat-fail { background: var(--bad-soft); border-color: var(--bad-line); color: var(--bad); }
    .heat-skip { background: var(--warn-soft); border-color: var(--warn-line); color: var(--warn); }
    .heat-rx { line-height: 1; }

    .cov-legend {
      display: flex;
      flex-wrap: wrap;
      gap: 14px;
      align-items: center;
      margin-top: 12px;
      font-size: 12px;
      color: var(--muted);
    }
    .cov-legend i.lg {
      display: inline-block;
      width: 9px;
      height: 9px;
      border-radius: 3px;
      margin-right: 6px;
      vertical-align: -1px;
    }
    .legend-note { margin-left: auto; font-size: 11px; color: var(--faint); }
    i.lg.pass { background: var(--ok); }
    i.lg.fail { background: var(--bad); }
    i.lg.skip { background: var(--warn); }
    i.lg.empty { background: #9aa6b5; }

    .chart-panel { padding: 0; overflow: hidden; }
    .chart-head { padding: 18px 22px 0; }
    .series-title {
      font-family: "Fraunces", "Figtree", Georgia, serif;
      font-size: 20px;
      font-weight: 600;
      letter-spacing: -0.02em;
      color: var(--ink);
    }
    .series-meta { font-size: 13px; color: var(--muted); margin-top: 5px; }
    .chart-wrap {
      padding: 8px 16px 14px;
      min-height: 280px;
      background: linear-gradient(180deg, #fafbfd, #f4f7fb);
      border-top: 1px solid #eef2f6;
      border-bottom: 1px solid #eef2f6;
    }
    .cell-rf { padding: 0 18px 18px; }
    .cell-rf h3 {
      margin: 14px 0 10px;
      font-size: 11px;
      font-weight: 700;
      letter-spacing: 0.1em;
      text-transform: uppercase;
      color: var(--muted);
    }

    .table-scroll {
      overflow: auto;
      border-radius: 12px;
      border: 1px solid var(--line);
    }
    table.data-table {
      width: 100%;
      border-collapse: collapse;
      font-size: 13px;
      background: var(--surface);
    }
    table.data-table th, table.data-table td {
      padding: 11px 14px;
      border-bottom: 1px solid #eef2f6;
      text-align: left;
      vertical-align: middle;
    }
    table.data-table td.mono {
      font-family: ui-monospace, "Cascadia Code", "SF Mono", monospace;
      font-size: 12px;
      color: #334155;
      word-break: break-all;
      white-space: normal;
      max-width: 280px;
    }
    table.data-table thead th {
      position: sticky;
      top: 0;
      z-index: 1;
      background: #f7f9fc;
      font-size: 10px;
      text-transform: uppercase;
      letter-spacing: 0.1em;
      color: var(--muted);
      border-bottom: 1px solid var(--line);
      white-space: nowrap;
    }
    table.data-table tbody tr:hover { background: #f8fafc; }
    table.data-table tbody tr.row-bts { background: var(--bts-soft); }
    table.data-table tbody tr.row-bts:hover { background: #efe8df; }
    table.data-table tbody tr.row-pass { box-shadow: inset 3px 0 0 #7db89a; }
    table.data-table tbody tr.row-fail { box-shadow: inset 3px 0 0 #e0a0a0; }
    table.data-table tbody tr.row-skip { box-shadow: inset 3px 0 0 #d4b88a; }

    #iterLog tbody tr.bw-tone-ht20 > td { background: var(--ht20-soft); }
    #iterLog tbody tr.bw-tone-ht40 > td { background: var(--ht40-soft); }
    #iterLog tbody tr.bw-tone-ht80 > td { background: var(--ht80-soft); }
    #iterLog tbody tr.bw-tone-ht160 > td { background: var(--ht160-soft); }
    #iterLog tbody tr.bw-tone-other > td { background: #f5f7fa; }
    #iterLog tbody tr.bw-tone-ht20 > td:first-child { box-shadow: inset 4px 0 0 var(--ht20); }
    #iterLog tbody tr.bw-tone-ht40 > td:first-child { box-shadow: inset 4px 0 0 var(--ht40); }
    #iterLog tbody tr.bw-tone-ht80 > td:first-child { box-shadow: inset 4px 0 0 var(--ht80); }
    #iterLog tbody tr.bw-tone-ht160 > td:first-child { box-shadow: inset 4px 0 0 var(--ht160); }
    #iterLog tbody tr.bw-tone-other > td:first-child { box-shadow: inset 4px 0 0 #7b8798; }
    #iterLog tbody tr.bw-tone-ht20:hover > td { background: #e4ebf2; }
    #iterLog tbody tr.bw-tone-ht40:hover > td { background: #e6e9f2; }
    #iterLog tbody tr.bw-tone-ht80:hover > td { background: #efe7dd; }
    #iterLog tbody tr.bw-tone-ht160:hover > td { background: #e3eee8; }
    #iterLog tbody tr.bw-group-sep td {
      padding: 10px 14px;
      border-bottom: 1px solid var(--line);
      background: #f7f9fc;
      font-weight: 700;
    }
    #iterLog tbody tr.bw-group-sep.bw-tone-ht20 td { background: #e7eef4; }
    #iterLog tbody tr.bw-group-sep.bw-tone-ht40 td { background: #e8ebf3; }
    #iterLog tbody tr.bw-group-sep.bw-tone-ht80 td { background: #f1ebe4; }
    #iterLog tbody tr.bw-group-sep.bw-tone-ht160 td { background: #e7f0eb; }
    #iterLog tbody tr.bw-group-sep.bw-tone-other td { background: #eef1f5; }
    .bw-chip {
      display: inline-flex;
      align-items: center;
      padding: 3px 9px;
      border-radius: 999px;
      font-size: 10px;
      font-weight: 700;
      letter-spacing: 0.06em;
      text-transform: uppercase;
      border: 1px solid transparent;
      white-space: nowrap;
    }
    .bw-chip.bw-ht20 { color: var(--ht20); background: #dfe8f0; border-color: var(--ht20-line); }
    .bw-chip.bw-ht40 { color: var(--ht40); background: #e0e4f0; border-color: var(--ht40-line); }
    .bw-chip.bw-ht80 { color: var(--ht80); background: #ebe2d7; border-color: var(--ht80-line); }
    .bw-chip.bw-ht160 { color: var(--ht160); background: #dfebe4; border-color: var(--ht160-line); }
    .bw-chip.bw-other { color: #556274; background: #e5e9ef; border-color: #c9d1dc; }
    .bw-group-meta {
      margin-left: 10px;
      font-size: 12px;
      font-weight: 600;
      color: var(--muted);
    }

    .pill {
      display: inline-flex;
      align-items: center;
      padding: 4px 10px;
      border-radius: 999px;
      font-size: 10px;
      font-weight: 700;
      letter-spacing: 0.06em;
      text-transform: uppercase;
    }
    .pill.pass { color: var(--ok); background: var(--ok-soft); border: 1px solid var(--ok-line); }
    .pill.fail { color: var(--bad); background: var(--bad-soft); border: 1px solid var(--bad-line); }
    .pill.skip { color: var(--warn); background: var(--warn-soft); border: 1px solid var(--warn-line); }
    .pill.neutral { color: var(--muted); background: #f1f5f9; border: 1px solid var(--line); }

    .empty-note {
      margin: 0;
      padding: 16px;
      border-radius: var(--radius-sm);
      border: 1px dashed #c9d3e0;
      color: var(--muted);
      background: #f7f9fc;
      font-size: 13px;
    }

    @media (max-width: 860px) {
      .hero-top { flex-direction: column; }
      .hero-status { align-items: flex-start; }
      .overview-strip { grid-template-columns: 1fr; }
    }
"""


# ---------------------------------------------------------------------------
# Report logo (text fallback, so this file needs no extra assets)
# ---------------------------------------------------------------------------
def senao_logo_src() -> str:
    svg = (
        b'<svg xmlns="http://www.w3.org/2000/svg" width="180" height="40" '
        b'viewBox="0 0 180 40">'
        b'<text x="8" y="28" font-family="Arial,Helvetica,sans-serif" '
        b'font-size="18" font-weight="700" fill="#0071be">Senao Networks</text>'
        b"</svg>"
    )
    return "data:image/svg+xml;base64," + base64.b64encode(svg).decode("ascii")


# ---------------------------------------------------------------------------
# HTML report
# ---------------------------------------------------------------------------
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
    .banner {
      max-width: 1440px;
      margin: 20px auto 16px;
      padding: 20px 26px;
      border-radius: 14px;
      background: linear-gradient(90deg, #0b1437 0%, #162a68 55%, #2347a8 100%);
      color: #ffffff;
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 16px;
      box-shadow: 0 8px 24px rgba(15, 23, 42, 0.16);
    }
    .banner-left h1 {
      margin: 0;
      font-family: "Figtree", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      font-size: 22px;
      font-weight: 800;
      letter-spacing: -0.015em;
      color: #ffffff;
    }
    .banner-sub {
      margin-top: 4px;
      font-size: 12.5px;
      color: rgba(255, 255, 255, 0.78);
      font-variant-numeric: tabular-nums;
      display: flex;
      align-items: center;
      gap: 10px;
    }
    .banner-badge {
      padding: 3px 10px;
      border-radius: 999px;
      font-size: 11px;
      font-weight: 800;
      letter-spacing: 0.05em;
      text-transform: uppercase;
    }
    .banner-badge.ok { background: rgba(16, 185, 129, 0.25); color: #a7f3d0; border: 1px solid rgba(52, 211, 153, 0.5); }
    .banner-badge.warn { background: rgba(245, 158, 11, 0.25); color: #fde68a; border: 1px solid rgba(251, 191, 36, 0.5); }
    .banner-badge.bad { background: rgba(239, 68, 68, 0.25); color: #fecaca; border: 1px solid rgba(248, 113, 113, 0.5); }
    .banner-logo {
      background: #ffffff;
      border-radius: 10px;
      padding: 8px 14px;
      box-shadow: 0 3px 10px rgba(0, 0, 0, 0.16);
      display: flex;
      align-items: center;
    }
    .banner-logo img {
      display: block;
      height: 28px;
      width: auto;
    }
    .grid {
      max-width: 1440px !important;
      margin: 0 auto 36px !important;
      padding: 0 !important;
    }
    .tb-summary {
      width: 100%;
      border-collapse: collapse;
      font-size: 14.5px;
    }
    .tb-summary th {
      text-align: left;
      padding: 10px 14px;
      font-size: 12px;
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: 0.08em;
      color: #64748b;
      border-bottom: 1px solid #e2e8f0;
    }
    .tb-summary td {
      padding: 11px 14px;
      border-bottom: 1px solid #f1f5f9;
      color: #0f172a;
      font-weight: 600;
      font-size: 14.5px;
    }
    .tb-summary tr:last-child td {
      border-bottom: none;
    }
    .tb-summary td.tb-key {
      width: 220px;
      font-size: 12.5px;
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: 0.06em;
      color: #64748b;
    }
    .tb-summary td.tb-val {
      font-variant-numeric: tabular-nums;
      font-size: 14.5px;
    }
    table.simple td.big,
    table.simple td.lat {
      font-size: 15.5px !important;
      font-weight: 700;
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
    """One row per protocol; color-coded columns for Uplink, Downlink, and Bidirectional."""
    dir_styles = {
        "uplink":    {"fg": "#1d4ed8", "bg": "#eff6ff", "bd": "#bfdbfe"},
        "downlink":  {"fg": "#047857", "bg": "#ecfdf5", "bd": "#a7f3d0"},
        "aggregate": {"fg": "#6d28d9", "bg": "#f5f3ff", "bd": "#ddd6fe"},
    }
    used_dirs = []
    for key, label, _chart, _color in _DIRS:
        if any(str(p.get("direction") or "").lower() == key for _, phases in groups for p in phases):
            used_dirs.append((key, label))
    if not used_dirs:
        return "<p class='lead'>No tests ran.</p>"

    head = "".join(
        f"<th style='color:{dir_styles[k]['fg']};background:{dir_styles[k]['bg']};border-left:2px solid {dir_styles[k]['bd']}'>{escape(label)}</th>"
        f"<th style='color:{dir_styles[k]['fg']};background:{dir_styles[k]['bg']}'>Latency avg</th>"
        for k, label in used_dirs
    )
    rows = []
    for proto, phases in groups:
        by_dir = {str(p.get("direction") or "").lower(): p for p in phases}
        ok = all(bool(p.get("ok")) for p in phases)
        cells = [f"<td class='label'>{escape(proto.upper())}</td>"]
        for key, _label in used_dirs:
            st = dir_styles.get(key, {"fg": "#0f172a", "bg": "#f8fafc", "bd": "#e2e8f0"})
            phase = by_dir.get(key)
            if not phase:
                cells.append(
                    f"<td style='background:{st['bg']}44;border-left:2px solid {st['bd']}'>—</td>"
                    f"<td style='background:{st['bg']}44'>—</td>"
                )
                continue
            if key == "aggregate" and phase.get("dl_avg_mbps") is not None and phase.get("ul_avg_mbps") is not None:
                main_tput = f"{_num(phase.get('tput_avg_mbps'), 1)} Mbps"
                sub_tput = f"DL {_num(phase.get('dl_avg_mbps'), 1)} · UL {_num(phase.get('ul_avg_mbps'), 1)}"
            else:
                main_tput = f"{_num(phase.get('tput_avg_mbps'), 1)} Mbps"
                sub_tput = ""
            cells.append(
                f"<td class='big' style='color:{st['fg']};background:{st['bg']}66;border-left:2px solid {st['bd']}'>"
                f"{escape(main_tput)}"
                + (
                    f"<div style='font-size:11.5px;color:#64748b;font-weight:600;margin-top:2px'>{escape(sub_tput)}</div>"
                    if sub_tput
                    else ""
                )
                + "</td>"
            )
            cells.append(
                f"<td class='lat' style='color:{st['fg']};background:{st['bg']}66'>"
                f"{_num(phase.get('latency_avg_ms'), 1)}"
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
            f"<td>{_num(phase.get('per_avg'), 2)}</td>"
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
                f"<td>{_num(row.get('per_pct'), 2)}</td>"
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

    bts_ch_str = (
        f"Ch {payload.get('channel')} ({payload.get('freq_mhz')} MHz)"
        if payload.get("channel") and payload.get("freq_mhz")
        else (f"Ch {payload.get('channel')}" if payload.get("channel") else "—")
    )
    cpe_ch_str = (
        f"Ch {payload.get('cpe_channel')} ({payload.get('cpe_freq_mhz')} MHz)"
        if payload.get("cpe_channel") and payload.get("cpe_freq_mhz")
        else (f"Ch {payload.get('cpe_channel')}" if payload.get("cpe_channel") else "—")
    )
    bts_bw_str = (
        f"{payload.get('bw_mhz')} MHz ({payload.get('phy_mode')})"
        if payload.get("bw_mhz") and payload.get("phy_mode")
        else (f"{payload.get('bw_mhz')} MHz" if payload.get("bw_mhz") else "—")
    )
    cpe_bw_str = (
        f"{payload.get('cpe_bw_mhz')} MHz ({payload.get('cpe_phy_mode')})"
        if payload.get("cpe_bw_mhz") and payload.get("cpe_phy_mode")
        else (f"{payload.get('cpe_bw_mhz')} MHz" if payload.get("cpe_bw_mhz") else "—")
    )
    shaping_str = (
        f"{shaping.get('dl_mbps')} + {shaping.get('ul_mbps')} Mbps"
        if shaping.get("dl_mbps") or shaping.get("ul_mbps")
        else ("Disabled" if not shaping.get("enabled") else "Enabled")
    )

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width, initial-scale=1"/>
  <title>SENAO THROUGHPUT LATENCY REPORT — {escape(str(when))}</title>
  <style>
{_REPORT_CSS}
{_EXTRA_CSS}
  </style>
</head>
<body>
  <header class="banner">
    <div class="banner-left">
      <h1>SENAO THROUGHPUT LATENCY REPORT</h1>
      <div class="banner-sub">
        <span>{escape(str(when))}</span>
        <span class="banner-badge {tone}">{escape(verdict)} · {ok_n}/{len(phases)}</span>
        <span>{escape(str(int(duration_s)))}s / direction · {escape(str(payload.get('sample_s') or 5))}s sample</span>
      </div>
    </div>
    <div class="banner-logo"><img src="{logo}" alt="Senao Networks"/></div>
  </header>

  <main class="grid">
    <section class="panel span-12">
      <div class="panel-head"><h2>Testbed Summary</h2></div>
      <table class="tb-summary">
        <thead>
          <tr>
            <th></th>
            <th>BTS</th>
            <th>CPE</th>
          </tr>
        </thead>
        <tbody>
          <tr>
            <td class="tb-key">FW Version</td>
            <td class="tb-val">{escape(str(payload.get('firmware') or '—'))}</td>
            <td class="tb-val">{escape(str(payload.get('cpe_firmware') or '—'))}</td>
          </tr>
          <tr>
            <td class="tb-key">IP</td>
            <td class="tb-val">{escape(str(payload.get('bts_ip') or '—'))}</td>
            <td class="tb-val">{escape(str(payload.get('cpe_ip') or '—'))}</td>
          </tr>
          <tr>
            <td class="tb-key">Channel</td>
            <td class="tb-val">{escape(bts_ch_str)}</td>
            <td class="tb-val">{escape(cpe_ch_str)}</td>
          </tr>
          <tr>
            <td class="tb-key">Bandwidth</td>
            <td class="tb-val">{escape(bts_bw_str)}</td>
            <td class="tb-val">{escape(cpe_bw_str)}</td>
          </tr>
          <tr>
            <td class="tb-key">Traffic Shaping</td>
            <td class="tb-val">—</td>
            <td class="tb-val">{escape(shaping_str)}</td>
          </tr>
        </tbody>
      </table>
    </section>

    <section class="panel span-12">
      <div class="panel-head"><h2>At a glance</h2></div>
      {_glance_table(groups)}
    </section>

    <section class="panel span-12">
      <div class="panel-head"><h2>Tests</h2></div>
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


# ---------------------------------------------------------------------------
# Test runner
# ---------------------------------------------------------------------------
# Reports go to $IPERF_REPORT_DIR, or ./iperf_reports in the current folder.
ARTIFACTS = Path(os.environ.get("IPERF_REPORT_DIR") or (Path.cwd() / "iperf_reports"))

_ON = {"1", "on", "enable", "enabled"}
_OFF = {"0", "off", "disable", "disabled"}


def uci_int(raw: str) -> int | None:
    match = re.search(r"-?\d+", str(raw or ""))
    return int(match.group()) if match else None


def uci_is_on(raw: str) -> bool:
    text = str(raw or "").strip()
    token = text.split()[-1].lower() if text else ""
    return token in _ON

_SSH_OPTS = [
    "-T",
    "-o", "LogLevel=ERROR",
    "-o", "StrictHostKeyChecking=no",
    "-o", "UserKnownHostsFile=/dev/null",
    "-o", "ConnectTimeout=12",
    "-o", "ServerAliveInterval=30",
    "-o", "ServerAliveCountMax=4",
]

RTT_RE = re.compile(r"time[=<]([\d.]+)\s*ms", re.I)
# iperf3 --bidir interval lines (3.7+): roles TX-C (client→server) / TX-S (reverse).
IPERF_BIDIR_RE = re.compile(
    r"\[\s*\d+\]\s*\[\s*(?P<role>TX-C|TX-S|RX-C|RX-S)\s*\]\s*"
    r"(?P<start>[\d.]+)-(?P<end>[\d.]+)\s+sec\s+"
    r"[\d.]+\s+\w+\s+"
    r"(?P<mbps>[\d.]+)\s+Mbits/sec",
    re.I,
)
# Fallback uni-directional interval: "[  5]  0.00-5.00 sec ... 123 Mbits/sec"
IPERF_UNI_RE = re.compile(
    r"\[\s*\d+\]\s+(?P<start>[\d.]+)-(?P<end>[\d.]+)\s+sec\s+"
    r"[\d.]+\s+\w+\s+"
    r"(?P<mbps>[\d.]+)\s+Mbits/sec"
    r"(?P<rev>\s+.*receiver)?",
    re.I,
)
# Final summary receiver line(s) — required for UDP (sender can be the offer).
IPERF_SUM_RX_RE = re.compile(
    r"\[\s*\d+\](?:\s*\[\s*(?P<role>TX-C|TX-S|RX-C|RX-S)\s*\])?\s+"
    r"0\.00-(?P<end>[\d.]+)\s+sec\s+"
    r"[\d.]+\s+\w+\s+"
    r"(?P<mbps>[\d.]+)\s+Mbits/sec"
    r".*?\breceiver\b",
    re.I,
)


def _log(message: str) -> None:
    print(f"[iperf-lat] {message}", flush=True)


def shlex_quote(value: str) -> str:
    import shlex

    return shlex.quote(value)


def _ssh(
    user_host: str,
    password: str,
    command: str,
    *,
    timeout_s: int = 60,
) -> str:
    if not user_host or user_host == "local":
        cmd = ["bash", "-lc", command]
        label = "local"
    else:
        cmd = ["sshpass", "-p", password, "ssh", *_SSH_OPTS, user_host, command]
        label = user_host
    try:
        return subprocess.check_output(
            cmd, stderr=subprocess.STDOUT, text=True, timeout=timeout_s
        ).strip()
    except subprocess.CalledProcessError as exc:
        output = (exc.output or "").strip()
        raise RuntimeError(f"Command failed on {label}: {output[:400]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"Command timed out on {label} after {timeout_s}s") from exc


def _ssh_bg(
    user_host: str,
    password: str,
    command: str,
) -> subprocess.Popen[str]:
    if not user_host or user_host == "local":
        cmd = ["bash", "-lc", command]
    else:
        cmd = ["sshpass", "-p", password, "ssh", *_SSH_OPTS, user_host, command]
    return subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


@dataclass
class Sample:
    t_s: float
    mbps: float | None = None
    dl_mbps: float | None = None
    ul_mbps: float | None = None
    agg_mbps: float | None = None
    latency_ms: float | None = None
    per_pct: float | None = None
    l_rtx: int | None = None
    r_rtx: int | None = None
    note: str = ""


@dataclass
class PhaseResult:
    protocol: str
    direction: str  # uplink | downlink | aggregate
    samples: list[Sample] = field(default_factory=list)
    tput_avg_mbps: float | None = None
    dl_avg_mbps: float | None = None
    ul_avg_mbps: float | None = None
    agg_avg_mbps: float | None = None
    latency_avg_ms: float | None = None  # full-duration ping average
    latency_min_ms: float | None = None
    latency_max_ms: float | None = None
    per_avg: float | None = None
    iperf_raw: str = ""
    ping_raw: str = ""
    note: str = ""
    ok: bool = False


@dataclass
class RunResult:
    phases: list[PhaseResult] = field(default_factory=list)
    verdict: str = "FAIL"
    note: str = ""


def start_iperf_server(
    cpe_pc: str,
    password: str,
    *,
    port: int,
    bind_ip: str,
) -> None:
    bind = f"-B {bind_ip} " if bind_ip else ""
    # BusyBox/OpenWrt may lack nohup; use background + disown-friendly redirect.
    cmd = (
        "killall iperf3 >/dev/null 2>&1 || true; "
        "command -v iperf3 >/dev/null 2>&1 || { echo NO_IPERF; exit 2; }; "
        f"iperf3 -s {bind}-p {int(port)} >/tmp/iperf3_e2e_server.log 2>&1 & "
        "echo $! >/tmp/iperf3_e2e_server.pid; "
        "sleep 0.8; "
        "if [ -f /tmp/iperf3_e2e_server.pid ] && kill -0 $(cat /tmp/iperf3_e2e_server.pid) 2>/dev/null; "
        "then echo SERVER_OK; else echo SERVER_FAIL; cat /tmp/iperf3_e2e_server.log 2>/dev/null | tail -5; fi"
    )
    out = _ssh(
        cpe_pc,
        password,
        cmd,
        timeout_s=25,
    )
    if "NO_IPERF" in out:
        raise RuntimeError(f"iperf3 missing on CPE PC {cpe_pc}")
    if "SERVER_OK" not in out:
        raise RuntimeError(f"iperf3 -s failed on {cpe_pc}: {out[:300]}")
    _log(f"iperf3 -s on {cpe_pc} port {port}" + (f" bind {bind_ip}" if bind_ip else ""))


def stop_iperf_server(
    cpe_pc: str,
    password: str,
) -> None:
    try:
        _ssh(
            cpe_pc,
            password,
            "if [ -f /tmp/iperf3_e2e_server.pid ]; then "
            "kill $(cat /tmp/iperf3_e2e_server.pid) >/dev/null 2>&1 || true; fi; "
            "killall iperf3 >/dev/null 2>&1 || true; echo OK",
            timeout_s=15,
        )
    except Exception as exc:
        _log(f"stop iperf server skipped: {exc}")


def read_bts_per(bts_pc: str, bts_pc_password: str, bts_ip: str, device_password: str) -> dict[str, Any]:
    """Read PER counters on BTS via BTS PC hop (ssh to DUT from lab PC)."""
    inner = (
        "echo L_RTX=$(cat /sys/class/kwn/sua1/statistics/l_rtx 2>/dev/null); "
        "echo R_RTX=$(cat /sys/class/kwn/sua1/statistics/r_rtx 2>/dev/null); "
        "echo TX=$(cat /sys/class/kwn/sua1/statistics/tx_tput 2>/dev/null); "
        "echo RX=$(cat /sys/class/kwn/sua1/statistics/rx_tput 2>/dev/null)"
    )
    script = (
        "sshpass -p "
        + shlex_quote(device_password)
        + " ssh "
        + " ".join(_SSH_OPTS)
        + " "
        + shlex_quote(f"root@{bts_ip}")
        + " "
        + shlex_quote(inner)
    )
    raw = _ssh(bts_pc, bts_pc_password, script, timeout_s=25)
    vals: dict[str, Any] = {"raw": raw}
    for key in ("L_RTX", "R_RTX", "TX", "RX"):
        match = re.search(rf"{key}=([-\d.]+)", raw or "")
        if match:
            try:
                vals[key.lower()] = int(float(match.group(1)))
            except ValueError:
                vals[key.lower()] = None
    l_rtx = vals.get("l_rtx")
    r_rtx = vals.get("r_rtx")
    per = None
    if isinstance(l_rtx, int) or isinstance(r_rtx, int):
        per = max(int(l_rtx or 0), int(r_rtx or 0))
    vals["per_pct"] = per
    return vals


def parse_ping_rtts(text: str) -> list[float]:
    return [float(m.group(1)) for m in RTT_RE.finditer(text or "")]


def parse_iperf_intervals(
    text: str,
    sample_s: float,
    *,
    protocol: str = "tcp",
) -> dict[float, dict[str, float]]:
    """Map interval end-time → {dl_mbps, ul_mbps} from iperf3 text."""
    buckets: dict[float, dict[str, float]] = {}
    for match in IPERF_BIDIR_RE.finditer(text or ""):
        start = float(match.group("start"))
        end = float(match.group("end"))
        # Skip full-run summary rows (span >> sample interval).
        if (end - start) > float(sample_s) * 1.5:
            continue
        key = round(end / sample_s) * sample_s
        if key <= 0:
            continue
        role = match.group("role").upper()
        mbps = float(match.group("mbps"))
        slot = buckets.setdefault(key, {})
        if role == "TX-C":
            # Client transmit = BTS PC → remote = downlink.
            # For UDP, TX-C interval lines are usually the offer (sender); keep
            # them only for TCP. UDP DL comes from RX-S / summary.
            if protocol != "udp":
                slot["dl_mbps"] = mbps
        elif role == "RX-S":
            # Server receive = client TX = downlink goodput (UDP bidir / server out).
            slot["dl_mbps"] = mbps
        elif role in {"RX-C", "TX-S"}:
            # Client receive (or server TX) = remote → BTS PC = uplink
            slot["ul_mbps"] = mbps
    if buckets:
        return buckets

    # Prefer server-output section for UDP uni (true receiver rates).
    body = text or ""
    server_section = False
    if protocol == "udp":
        marker = re.search(r"(?i)server output\s*:", body)
        if marker:
            body = body[marker.end() :]
            server_section = True

    for match in IPERF_UNI_RE.finditer(body):
        start = float(match.group("start"))
        end = float(match.group("end"))
        if (end - start) > float(sample_s) * 1.5:
            continue
        key = round(end / sample_s) * sample_s
        if key <= 0:
            continue
        mbps = float(match.group("mbps"))
        slot = buckets.setdefault(key, {})
        if match.group("rev"):
            slot["ul_mbps"] = mbps
        else:
            # UDP client uni without -R prints sender/offer unless we have server output.
            if protocol == "udp" and not server_section:
                continue
            slot["dl_mbps"] = mbps
    return buckets


UDP_LOSS_LINE_RE = re.compile(
    r"(?P<start>\d+(?:\.\d+)?)-(?P<end>\d+(?:\.\d+)?)\s+sec\b.*?"
    r"(?P<lost>\d+)\s*/\s*(?P<total>\d+)\s*\((?P<pct>\d+(?:\.\d+)?)%\)"
)
TCP_RETR_LINE_RE = re.compile(
    r"(?P<start>\d+(?:\.\d+)?)-(?P<end>\d+(?:\.\d+)?)\s+sec\s+"
    r"(?P<xfer>\d+(?:\.\d+)?)\s+(?P<xunit>[KMG]?Bytes)\s+"
    r"\d+(?:\.\d+)?\s+[KMG]?bits/sec\s+(?P<retr>\d+)\b"
)


def _bytes_from_xfer(val: float, unit: str) -> float:
    u = unit.lower()
    if u.startswith("g"):
        return val * 1e9
    if u.startswith("m"):
        return val * 1e6
    if u.startswith("k"):
        return val * 1e3
    return val


def parse_iperf_packet_loss(
    text: str, sample_s: float, *, protocol: str = "tcp"
) -> tuple[dict[float, float], float | None]:
    """Extract packet/frame loss % (PER) from iperf3 output.

    Returns ``(per_interval_pct_map, summary_loss_pct)``:
      - UDP: uses exact ``lost/total`` datagram counts from receiver lines.
      - TCP: estimates frame loss % from ``Retr / (Transfer_bytes / 1448)``.
    """
    interval_acc: dict[float, list[float]] = {}
    summary_lost = 0.0
    summary_total = 0.0

    if protocol == "udp":
        for m in UDP_LOSS_LINE_RE.finditer(text or ""):
            start = float(m.group("start"))
            end = float(m.group("end"))
            lost = float(m.group("lost"))
            total = float(m.group("total"))
            if total <= 0:
                continue
            pct = round(100.0 * lost / total, 4)
            if (end - start) > float(sample_s) * 1.5:
                summary_lost += lost
                summary_total += total
            else:
                key = round(end / sample_s) * sample_s
                if key > 0:
                    interval_acc.setdefault(key, []).append(pct)
    else:
        for m in TCP_RETR_LINE_RE.finditer(text or ""):
            start = float(m.group("start"))
            end = float(m.group("end"))
            xfer_bytes = _bytes_from_xfer(float(m.group("xfer")), m.group("xunit"))
            retr = float(m.group("retr"))
            est_pkts = max(1.0, xfer_bytes / 1448.0)
            pct = round(100.0 * retr / est_pkts, 4)
            if (end - start) > float(sample_s) * 1.5:
                summary_lost += retr
                summary_total += est_pkts
            else:
                key = round(end / sample_s) * sample_s
                if key > 0:
                    interval_acc.setdefault(key, []).append(pct)

    interval_map = {k: round(statistics.fmean(v), 3) for k, v in interval_acc.items() if v}
    summary_pct = (
        round(100.0 * summary_lost / summary_total, 3)
        if summary_total > 0
        else (_avg(list(interval_map.values())) if interval_map else None)
    )
    return interval_map, summary_pct


def _iperf_stream_failed(raw: str) -> bool:
    text = (raw or "").lower()
    return "unable to read from stream socket" in text or "connection refused" in text


def latency_for_window(rtts: list[tuple[float, float]], start_s: float, end_s: float) -> float | None:
    """Average RTT for samples with elapsed time in [start_s, end_s]."""
    vals = [rtt for ts, rtt in rtts if start_s < ts <= end_s]
    if not vals:
        return None
    return round(statistics.fmean(vals), 2)


def _avg(values: list[float | int | None]) -> float | None:
    cleaned = [float(v) for v in values if v is not None]
    if not cleaned:
        return None
    return round(statistics.fmean(cleaned), 2)


def _iperf_client_flags(direction: str, protocol: str, udp_offer_mbps: float) -> str:
    """Build iperf3 client direction/protocol flags (no -c/-t/-i).

    UDP offer is per-direction: uni uses ``-b NM``; bidir uses the same ``-b``
    on each stream (N+N).
    """
    parts: list[str] = []
    if protocol == "udp":
        offer = float(udp_offer_mbps)
        parts.append(f"-u -b {offer:g}M")
        # Pull server-side receiver stats — UDP client intervals are sender/offer.
        parts.append("--get-server-output")
    if direction == "uplink":
        parts.append("-R")
    elif direction == "aggregate":
        parts.append("--bidir")
    return " ".join(parts)


def _device_ssh(
    bts_pc: str,
    bts_pc_password: str,
    device_ip: str,
    device_password: str,
    command: str,
    *,
    timeout_s: int = 180,
) -> str:
    """Run a command on BTS/CPE DUT via the BTS PC hop."""
    script = (
        "sshpass -p "
        + shlex_quote(device_password)
        + " ssh "
        + " ".join(_SSH_OPTS)
        + " "
        + shlex_quote(f"root@{device_ip}")
        + " "
        + shlex_quote(command)
    )
    return _ssh(bts_pc, bts_pc_password, script, timeout_s=timeout_s)


def _read_shaping_state(
    bts_pc: str,
    bts_pc_password: str,
    device_ip: str,
    device_password: str,
    radio_idx: int,
) -> dict[str, Any]:
    keys = (
        f"advwireless.ath{radio_idx}.shaping",
        f"advwireless.ath{radio_idx}.dllmt",
        f"advwireless.ath{radio_idx}.ullmt",
        f"txparam.ath{radio_idx}.ddrsstatus",
    )
    raw = _device_ssh(
        bts_pc,
        bts_pc_password,
        device_ip,
        device_password,
        " && ".join(f"echo {k}=$(uci -q get {k})" for k in keys),
        timeout_s=30,
    )
    vals: dict[str, Any] = {"raw": raw}
    for key, label in zip(
        keys, ("shaping", "dllmt", "ullmt", "ddrs"), strict=True
    ):
        match = re.search(rf"{re.escape(key)}=(\S*)", raw or "")
        token = match.group(1) if match else ""
        if label in {"dllmt", "ullmt"}:
            vals[label] = uci_int(token)
        else:
            vals[label] = token
    return vals


def _shaping_matches(state: dict[str, Any], downlink: int, uplink: int) -> bool:
    # This lab FW stores dllmt/ullmt in Mbps (105 == 105 Mbps), not kbps.
    return (
        uci_is_on(str(state.get("shaping") or ""))
        and state.get("dllmt") == int(downlink)
        and state.get("ullmt") == int(uplink)
        and uci_is_on(str(state.get("ddrs") or ""))
    )


def _format_shaping(state: dict[str, Any] | None) -> str:
    if not state:
        return "unreadable"
    return (
        f"shaping={state.get('shaping') or 'unset'} "
        f"dllmt={state.get('dllmt')} Mbps ullmt={state.get('ullmt')} Mbps "
        f"ddrs={state.get('ddrs') or 'unset'}"
    )


def _shaping_apply_shell_mbps(
    radio_idx: int,
    downlink_mbps: int,
    uplink_mbps: int,
    *,
    detach_apply: bool = False,
) -> str:
    """Enable shaping with Mbps-native dllmt/ullmt (qa-lab UBR FW)."""
    idx = int(radio_idx)
    sets = " && ".join(
        [
            f"ucidyn set advwireless.ath{idx}.shaping 1",
            f"ucidyn set advwireless.ath{idx}.dllmt {int(downlink_mbps)}",
            f"ucidyn set advwireless.ath{idx}.ullmt {int(uplink_mbps)}",
            f"ucidyn set txparam.ath{idx}.ddrsstatus 1",
        ]
    )
    if detach_apply:
        return (
            f"{sets} && (trap '' HUP; ucidyn apply >/tmp/ucidyn-shaping.log 2>&1 </dev/null &)"
            " && echo SHAPING_APPLY_STARTED"
        )
    return f"{sets} && ucidyn apply"


def enable_shaping_both_sides(args: argparse.Namespace) -> dict[str, Any]:
    """Enable shaping at dllmt/ullmt on selected side(s); confirm UCI; return snapshot."""
    downlink = int(args.shape_dl_mbps)
    uplink = int(args.shape_ul_mbps)
    radio_idx = int(args.radio_index)
    sides = str(getattr(args, "shape_sides", "cpe") or "cpe").lower()
    expect = f"{downlink}/{uplink} Mbps"
    snapshot: dict[str, Any] = {
        "enabled": True,
        "dl_mbps": downlink,
        "ul_mbps": uplink,
        "radio_index": radio_idx,
        "units": "Mbps",
        "sides": sides,
        "bts": {},
        "cpe": {},
    }

    targets: list[tuple[str, str, bool, int]] = []
    if sides in {"both", "bts"}:
        targets.append(("BTS", str(args.bts_ip), False, 25))
    if sides in {"both", "cpe"}:
        targets.append(("CPE", str(args.cpe_ip), True, 60))
    if not targets:
        raise ValueError("--shape-sides must be cpe, bts, or both")
    for role, ip, detach, confirm_s in targets:
        try:
            before = _read_shaping_state(
                args.bts_pc,
                args.bts_pc_password,
                ip,
                args.device_password,
                radio_idx,
            )
        except Exception as exc:
            before = None
            _log(f"{role} {ip} shaping unread before apply ({exc})")
        _log(f"{role} {ip} before: {_format_shaping(before)}")
        if before is not None and _shaping_matches(before, downlink, uplink):
            _log(f"{role} {ip} already {expect} with DDRS on")
            snapshot[role.lower()] = before
            continue

        shell = _shaping_apply_shell_mbps(
            radio_idx, downlink, uplink, detach_apply=detach
        )
        _log(f"{role} {ip} apply: {shell}")
        try:
            out = _device_ssh(
                args.bts_pc,
                args.bts_pc_password,
                ip,
                args.device_password,
                shell,
                timeout_s=180,
            )
            if out:
                _log(f"{role} {ip} apply out: {out[-200:]}")
        except Exception as exc:
            _log(f"{role} {ip} apply SSH ended ({exc}); confirming UCI")

        deadline = time.monotonic() + confirm_s
        last: dict[str, Any] | None = None
        while True:
            try:
                last = _read_shaping_state(
                    args.bts_pc,
                    args.bts_pc_password,
                    ip,
                    args.device_password,
                    radio_idx,
                )
            except Exception as exc:
                last = None
                _log(f"{role} {ip} shaping readback: {exc}")
            if last is not None and _shaping_matches(last, downlink, uplink):
                _log(f"{role} {ip} confirmed: {_format_shaping(last)}")
                snapshot[role.lower()] = last
                break
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    f"{role} {ip} shaping did not apply: saw {_format_shaping(last)}, "
                    f"expected dllmt={downlink} ullmt={uplink} Mbps with shaping+DDRS on"
                )
            time.sleep(3)

    # Radio apply can bounce the air link briefly.
    settle = max(0, int(getattr(args, "shape_settle_s", 15)))
    if settle:
        _log(f"settling {settle}s after shaping apply")
        time.sleep(settle)
    return snapshot


def parse_summary_receiver(text: str) -> dict[str, float]:
    """Return {dl_mbps, ul_mbps} from final receiver summary lines."""
    out: dict[str, float] = {}
    plain: list[float] = []
    for match in IPERF_SUM_RX_RE.finditer(text or ""):
        mbps = float(match.group("mbps"))
        role = (match.group("role") or "").upper()
        if role in {"TX-C", "RX-S"}:
            out["dl_mbps"] = mbps
        elif role in {"RX-C", "TX-S"}:
            out["ul_mbps"] = mbps
        else:
            plain.append(mbps)
    if plain and "dl_mbps" not in out and "ul_mbps" not in out:
        out["dl_mbps"] = plain[0]
        if len(plain) > 1:
            out["ul_mbps"] = plain[1]
    return out


def run_phase(
    args: argparse.Namespace,
    *,
    protocol: str,
    direction: str,
) -> PhaseResult:
    """One UL / DL / AGG capture for one protocol."""
    phase = PhaseResult(protocol=protocol, direction=direction)
    duration = max(5, int(args.duration_s))
    sample_s = max(1, int(args.sample_s))
    port = int(args.iperf_port)
    server_ip = str(args.server_ip)
    ping_target = str(args.ping_target or server_ip)
    tag = f"{protocol}_{direction}"
    ping_log = f"/tmp/iperf_e2e_ping_{tag}.log"
    iperf_log = f"/tmp/iperf_e2e_client_{tag}.log"

    _ssh(
        args.bts_pc,
        args.bts_pc_password,
        f"rm -f {ping_log} {iperf_log}; echo OK",
        timeout_s=15,
    )

    ping_interval = max(0.2, float(getattr(args, "ping_interval_s", 0.5) or 0.5))
    ping_cmd = (
        f"ping -n -i {ping_interval:g} -w {duration + 2} {shlex_quote(ping_target)} "
        f"> {ping_log} 2>&1; echo PING_DONE"
    )
    ping_proc = _ssh_bg(args.bts_pc, args.bts_pc_password, ping_cmd)

    flags = _iperf_client_flags(direction, protocol, float(args.udp_offer_mbps))
    # stdbuf -oL keeps interval lines visible during long soaks (avoids full-buffer lose-on-crash).
    iperf_cmd = (
        f"command -v iperf3 >/dev/null 2>&1 || {{ echo NO_IPERF; exit 2; }}; "
        f"stdbuf -oL -eL iperf3 -c {shlex_quote(server_ip)} -p {port} -t {duration} -i {sample_s} "
        f"{flags} -f m > {iperf_log} 2>&1; echo IPERF_EXIT:$?"
    )
    hours = duration / 3600.0
    _log(
        f"=== {protocol.upper()} {direction.upper()} {duration}s "
        f"({hours:.2f}h) sample={sample_s}s ping_i={ping_interval:g}s ==="
    )
    _log(f"iperf3 -c {server_ip} {flags} on {args.bts_pc or 'local'}")
    iperf_proc = _ssh_bg(args.bts_pc, args.bts_pc_password, iperf_cmd)

    per_series: list[tuple[float, dict[str, Any]]] = []
    t0 = time.monotonic()
    next_sample = float(sample_s)
    iperf_out = ""
    try:
        while True:
            elapsed = time.monotonic() - t0
            if elapsed >= duration + 2:
                break
            if iperf_proc.poll() is not None and elapsed >= duration:
                break
            if elapsed + 0.05 >= next_sample:
                try:
                    per = read_bts_per(
                        args.bts_pc,
                        args.bts_pc_password,
                        args.bts_ip,
                        args.device_password,
                    )
                except Exception as exc:
                    per = {"per_pct": None, "note": str(exc)[:120]}
                    _log(f"PER sample failed @ {elapsed:.0f}s: {exc}")
                per_series.append((elapsed, per))
                _log(
                    f"[{tag}] t={elapsed:.0f}s ({elapsed / 3600.0:.2f}h) "
                    f"BTS_RTX: L_RTX={per.get('l_rtx')} R_RTX={per.get('r_rtx')}"
                )
                next_sample += sample_s
            time.sleep(0.5 if duration >= 3600 else 0.25)
    finally:
        # Phase loop already waited ~duration; only allow a short drain.
        drain_s = 120 if duration >= 3600 else duration + 40
        try:
            iperf_out, _ = iperf_proc.communicate(timeout=drain_s)
        except subprocess.TimeoutExpired:
            iperf_proc.kill()
            iperf_out = ""
            _log(f"[{tag}] iperf client SSH timed out")
        try:
            ping_proc.communicate(timeout=60 if duration >= 3600 else 20)
        except subprocess.TimeoutExpired:
            ping_proc.kill()

    try:
        phase.iperf_raw = _ssh(
            args.bts_pc,
            args.bts_pc_password,
            f"cat {iperf_log} 2>/dev/null || true",
            timeout_s=30,
        )
        if not phase.iperf_raw and iperf_out:
            phase.iperf_raw = iperf_out
    except Exception as exc:
        phase.iperf_raw = f"{iperf_out or ''}\nCOLLECT_FAIL:{exc}"
    try:
        phase.ping_raw = _ssh(
            args.bts_pc,
            args.bts_pc_password,
            f"cat {ping_log} 2>/dev/null || true",
            timeout_s=20,
        )
    except Exception as exc:
        phase.ping_raw = f"COLLECT_FAIL:{exc}"

    if "NO_IPERF" in (phase.iperf_raw or ""):
        phase.note = "iperf3 missing on BTS PC"
        return phase

    intervals = parse_iperf_intervals(
        phase.iperf_raw, float(sample_s), protocol=protocol
    )
    loss_buckets, summary_loss_pct = parse_iperf_packet_loss(
        phase.iperf_raw, float(sample_s), protocol=protocol
    )
    rtt_values = parse_ping_rtts(phase.ping_raw)
    # Full-duration latency average (entire phase, all ping replies).
    if rtt_values:
        phase.latency_avg_ms = round(statistics.fmean(rtt_values), 2)
        phase.latency_min_ms = round(min(rtt_values), 2)
        phase.latency_max_ms = round(max(rtt_values), 2)
    rtt_series: list[tuple[float, float]] = []
    if rtt_values:
        step = duration / max(1, len(rtt_values))
        rtt_series = [((i + 1) * step, rtt) for i, rtt in enumerate(rtt_values)]

    ends = sorted(set(intervals) | {float(s) for s in range(sample_s, duration + 1, sample_s)})
    for end in ends:
        if end > duration + sample_s:
            continue
        slot = intervals.get(end, {})
        dl = slot.get("dl_mbps")
        ul = slot.get("ul_mbps")
        # Uni-directional intervals land in dl_mbps from the TX-C / uni parser.
        if direction == "uplink":
            ul = ul if ul is not None else dl
            dl = None
            mbps = ul
            agg = ul
        elif direction == "downlink":
            ul = None
            mbps = dl
            agg = dl
        else:
            if dl is None and ul is None:
                mbps = None
                agg = None
            else:
                agg = round(float(dl or 0) + float(ul or 0), 2)
                mbps = agg
        per_hit = min(per_series, key=lambda item: abs(item[0] - end), default=None)
        per_vals = per_hit[1] if per_hit else {}
        pkt_loss_pct = loss_buckets.get(end, summary_loss_pct)
        sample = Sample(
            t_s=end,
            mbps=round(mbps, 2) if mbps is not None else None,
            dl_mbps=round(dl, 2) if dl is not None else None,
            ul_mbps=round(ul, 2) if ul is not None else None,
            agg_mbps=agg,
            latency_ms=latency_for_window(rtt_series, end - sample_s, end),
            per_pct=round(pkt_loss_pct, 3) if pkt_loss_pct is not None else None,
            l_rtx=per_vals.get("l_rtx"),
            r_rtx=per_vals.get("r_rtx"),
        )
        phase.samples.append(sample)
        _log(
            f"[{tag}] sample t={end:.0f}s mbps={sample.mbps} "
            f"DL={sample.dl_mbps} UL={sample.ul_mbps} "
            f"lat_win={sample.latency_ms}ms PER={sample.per_pct}"
        )

    if direction == "uplink":
        phase.ul_avg_mbps = _avg([s.ul_mbps for s in phase.samples])
        phase.tput_avg_mbps = phase.ul_avg_mbps
    elif direction == "downlink":
        phase.dl_avg_mbps = _avg([s.dl_mbps for s in phase.samples])
        phase.tput_avg_mbps = phase.dl_avg_mbps
    else:
        phase.dl_avg_mbps = _avg([s.dl_mbps for s in phase.samples])
        phase.ul_avg_mbps = _avg([s.ul_mbps for s in phase.samples])
        phase.agg_avg_mbps = _avg([s.agg_mbps for s in phase.samples])
        phase.tput_avg_mbps = phase.agg_avg_mbps

    # UDP: prefer final receiver summary over sender/offer interval rates.
    if protocol == "udp":
        rx = parse_summary_receiver(phase.iperf_raw)
        if direction == "uplink" and (rx.get("ul_mbps") is not None or rx.get("dl_mbps") is not None):
            # With -R, plain receiver summary is the UL goodput.
            phase.ul_avg_mbps = round(float(rx.get("ul_mbps") or rx["dl_mbps"]), 2)
            phase.tput_avg_mbps = phase.ul_avg_mbps
        elif direction == "downlink" and rx.get("dl_mbps") is not None:
            phase.dl_avg_mbps = round(float(rx["dl_mbps"]), 2)
            phase.tput_avg_mbps = phase.dl_avg_mbps
            for sample in phase.samples:
                if sample.dl_mbps is None:
                    sample.dl_mbps = phase.dl_avg_mbps
                    sample.mbps = phase.dl_avg_mbps
                    sample.agg_mbps = phase.dl_avg_mbps
                    sample.note = "receiver summary (no per-interval RX)"
        elif direction == "aggregate":
            if rx.get("dl_mbps") is not None:
                phase.dl_avg_mbps = round(float(rx["dl_mbps"]), 2)
            if rx.get("ul_mbps") is not None:
                phase.ul_avg_mbps = round(float(rx["ul_mbps"]), 2)
            if phase.dl_avg_mbps is not None or phase.ul_avg_mbps is not None:
                phase.agg_avg_mbps = round(
                    float(phase.dl_avg_mbps or 0) + float(phase.ul_avg_mbps or 0), 2
                )
                phase.tput_avg_mbps = phase.agg_avg_mbps
            for sample in phase.samples:
                if sample.dl_mbps is None and phase.dl_avg_mbps is not None:
                    sample.dl_mbps = phase.dl_avg_mbps
                    sample.note = "DL from RX summary"
                if sample.dl_mbps is not None or sample.ul_mbps is not None:
                    sample.agg_mbps = round(
                        float(sample.dl_mbps or 0) + float(sample.ul_mbps or 0), 2
                    )
                    sample.mbps = sample.agg_mbps

    phase.per_avg = (
        round(summary_loss_pct, 3)
        if summary_loss_pct is not None
        else _avg([s.per_pct for s in phase.samples])
    )
    phase.ok = (phase.tput_avg_mbps or 0) > 0 and phase.latency_avg_ms is not None
    if not phase.ok:
        if (phase.tput_avg_mbps or 0) <= 0:
            phase.note = "no throughput"
        elif phase.latency_avg_ms is None:
            phase.note = "no ping replies"
    _log(
        f"[{tag}] done tput_avg={phase.tput_avg_mbps} "
        f"lat_avg={phase.latency_avg_ms}ms "
        f"(min={phase.latency_min_ms} max={phase.latency_max_ms}) "
        f"PER_avg={phase.per_avg} → {'OK' if phase.ok else 'FAIL'}"
    )
    return phase


def run_test(args: argparse.Namespace) -> RunResult:
    result = RunResult()
    protocols = [p.strip().lower() for p in str(args.protocols).split(",") if p.strip()]
    if not protocols:
        protocols = ["tcp", "udp"]
    dir_alias = {
        "ul": "uplink",
        "up": "uplink",
        "uplink": "uplink",
        "dl": "downlink",
        "down": "downlink",
        "downlink": "downlink",
        "agg": "aggregate",
        "bidir": "aggregate",
        "bidi": "aggregate",
        "aggregate": "aggregate",
    }
    raw_dirs = [d.strip().lower() for d in str(args.directions).split(",") if d.strip()]
    directions = []
    for token in raw_dirs or ["uplink", "downlink", "aggregate"]:
        mapped = dir_alias.get(token)
        if not mapped:
            raise ValueError(f"unknown direction '{token}'")
        if mapped not in directions:
            directions.append(mapped)

    def _restart_server(*, settle_s: float = 2.0) -> None:
        stop_iperf_server(args.cpe_pc, args.cpe_pc_password)
        time.sleep(settle_s)
        start_iperf_server(
            args.cpe_pc,
            args.cpe_pc_password,
            port=int(args.iperf_port),
            bind_ip=str(args.server_bind or ""),
        )
        time.sleep(1)

    try:
        for protocol in protocols:
            for direction in directions:
                # Fresh -s each phase — UDP/bidir can leave the daemon wedged.
                _restart_server()
                phase = run_phase(args, protocol=protocol, direction=direction)
                if (not phase.ok) and _iperf_stream_failed(phase.iperf_raw):
                    _log(
                        f"{protocol}/{direction}: stream socket failed — "
                        "restarting server and retrying once"
                    )
                    _restart_server(settle_s=3.0)
                    phase = run_phase(args, protocol=protocol, direction=direction)
                result.phases.append(phase)
                time.sleep(2)
    finally:
        stop_iperf_server(args.cpe_pc, args.cpe_pc_password)

    ok_phases = [p for p in result.phases if p.ok]
    result.verdict = "PASS" if ok_phases and len(ok_phases) == len(result.phases) else (
        "PASS" if ok_phases else "FAIL"
    )
    if len(ok_phases) != len(result.phases):
        result.verdict = "FAIL" if not ok_phases else "PASS"
        # Partial: still PASS only if every phase ok — keep strict.
        result.verdict = "PASS" if len(ok_phases) == len(result.phases) else "FAIL"
        failed = [f"{p.protocol}/{p.direction}" for p in result.phases if not p.ok]
        result.note = f"failed phases: {', '.join(failed)}" if failed else ""
    return result


def run_campaign(args: argparse.Namespace) -> int:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    ARTIFACTS.mkdir(parents=True, exist_ok=True)

    def _read_device_info(dev_ip: str, label: str) -> dict[str, str]:
        info = {"fw": "", "ch": "", "freq": "", "bw": "", "mode": ""}
        if not dev_ip:
            return info
        try:
            out = _ssh(
                args.bts_pc,
                args.bts_pc_password,
                "sshpass -p "
                + shlex_quote(args.device_password)
                + " ssh "
                + " ".join(_SSH_OPTS)
                + " "
                + shlex_quote(f"root@{dev_ip}")
                + " "
                + shlex_quote(
                    "echo FW=$(cat /etc/version 2>/dev/null | head -1); "
                    "echo '---IWCONFIG---'; iwconfig ath1 2>/dev/null; "
                    "echo '---GETMODE---'; cfg80211tool ath1 get_mode 2>/dev/null"
                ),
                timeout_s=25,
            )
            m_fw = re.search(r"^FW=(.+)$", out, re.M)
            if m_fw:
                info["fw"] = m_fw.group(1).strip()
            m_freq = re.search(r"Frequency[:=]\s*(\d+(?:\.\d+)?)\s*GHz", out, re.I)
            if m_freq:
                freq_mhz = int(round(float(m_freq.group(1)) * 1000))
                info["freq"] = str(freq_mhz)
                if 5000 <= freq_mhz <= 5950:
                    info["ch"] = str(round((freq_mhz - 5000) / 5))
                elif 2412 <= freq_mhz <= 2472:
                    info["ch"] = str(round((freq_mhz - 2407) / 5))
                elif freq_mhz == 2484:
                    info["ch"] = "14"
            else:
                m_ch = re.search(r"Channel[:=]\s*(\d+)", out, re.I)
                if m_ch:
                    info["ch"] = m_ch.group(1).strip()
            m_mode = re.search(r"get_mode[:\s]+([A-Za-z0-9_+-]+)", out, re.I)
            if m_mode:
                info["mode"] = m_mode.group(1).strip()
                m_bw = re.search(r"(160|80|40|20)", info["mode"])
                if m_bw:
                    info["bw"] = m_bw.group(1)
        except Exception as exc:
            _log(f"{label} info read skipped: {exc}")
        return info

    bts_info = _read_device_info(str(args.bts_ip or ""), "BTS")
    cpe_info = _read_device_info(str(args.cpe_ip or ""), "CPE")
    fw = bts_info["fw"]
    bts_channel = bts_info["ch"]
    bts_freq_mhz = bts_info["freq"]
    bts_bw_mhz = bts_info["bw"]
    bts_phy_mode = bts_info["mode"]

    shaping_info: dict[str, Any] = {"enabled": False}
    if bool(getattr(args, "enable_shaping", True)):
        shaping_info = enable_shaping_both_sides(args)
    else:
        _log("shaping left unchanged (--no-enable-shaping)")

    result = run_test(args)
    phases_payload = []
    flat_rows = []
    for phase in result.phases:
        samples = [
            {
                "t_s": s.t_s,
                "mbps": s.mbps,
                "dl_mbps": s.dl_mbps,
                "ul_mbps": s.ul_mbps,
                "agg_mbps": s.agg_mbps,
                "latency_ms": s.latency_ms,
                "per_pct": s.per_pct,
                "l_rtx": s.l_rtx,
                "r_rtx": s.r_rtx,
                "note": s.note,
            }
            for s in phase.samples
        ]
        ping_rtts = parse_ping_rtts(phase.ping_raw)
        phases_payload.append(
            {
                "protocol": phase.protocol,
                "direction": phase.direction,
                "ok": phase.ok,
                "note": phase.note,
                "tput_avg_mbps": phase.tput_avg_mbps,
                "dl_avg_mbps": phase.dl_avg_mbps,
                "ul_avg_mbps": phase.ul_avg_mbps,
                "agg_avg_mbps": phase.agg_avg_mbps,
                "latency_avg_ms": phase.latency_avg_ms,
                "latency_min_ms": phase.latency_min_ms,
                "latency_max_ms": phase.latency_max_ms,
                "per_avg": phase.per_avg,
                "ping_rtts": [round(v, 3) for v in ping_rtts],
                "samples": samples,
            }
        )
        for sample in samples:
            flat_rows.append(
                {
                    "protocol": phase.protocol,
                    "direction": phase.direction,
                    **sample,
                }
            )
        (ARTIFACTS / f"Iperf_Latency_{stamp}_{phase.protocol}_{phase.direction}_iperf.txt").write_text(
            phase.iperf_raw or "", encoding="utf-8"
        )
        (ARTIFACTS / f"Iperf_Latency_{stamp}_{phase.protocol}_{phase.direction}_ping.txt").write_text(
            phase.ping_raw or "", encoding="utf-8"
        )

    payload = {
        "executed_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "stand": args.stand,
        "bts_pc": args.bts_pc,
        "cpe_pc": args.cpe_pc,
        "bts_ip": args.bts_ip,
        "cpe_ip": args.cpe_ip,
        "server_ip": args.server_ip,
        "ping_target": args.ping_target or args.server_ip,
        "channel": bts_channel,
        "freq_mhz": bts_freq_mhz,
        "bw_mhz": bts_bw_mhz,
        "phy_mode": bts_phy_mode,
        "firmware": fw,
        "cpe_firmware": cpe_info["fw"],
        "cpe_channel": cpe_info["ch"],
        "cpe_freq_mhz": cpe_info["freq"],
        "cpe_bw_mhz": cpe_info["bw"],
        "cpe_phy_mode": cpe_info["mode"],
        "duration_s": int(args.duration_s),
        "sample_s": int(args.sample_s),
        "ping_interval_s": float(getattr(args, "ping_interval_s", 0.5) or 0.5),
        "protocols": str(args.protocols),
        "udp_offer_mbps": float(args.udp_offer_mbps),
        "udp_offer_note": (
            f"{float(args.udp_offer_mbps):g}M uni / "
            f"{float(args.udp_offer_mbps):g}+{float(args.udp_offer_mbps):g}M bidir"
        ),
        "shaping": shaping_info,
        "shaping_label": (
            f"{shaping_info.get('dl_mbps')}/{shaping_info.get('ul_mbps')} Mbps "
            f"({shaping_info.get('sides') or 'cpe'})"
            if shaping_info.get("enabled")
            else "unchanged (pre-set on DUT)"
        ),
        "order": str(args.directions).replace(",", " → "),
        "verdict": result.verdict,
        "note": result.note,
        "phases": phases_payload,
    }

    csv_path = ARTIFACTS / f"Iperf_Latency_{stamp}.csv"
    json_path = ARTIFACTS / f"Iperf_Latency_{stamp}.json"
    html_path = ARTIFACTS / f"Iperf_Latency_{stamp}_Grafana.html"
    fields = [
        "protocol",
        "direction",
        "t_s",
        "mbps",
        "dl_mbps",
        "ul_mbps",
        "agg_mbps",
        "latency_ms",
        "per_pct",
        "l_rtx",
        "r_rtx",
        "note",
    ]
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for row in flat_rows:
            writer.writerow(row)
    json_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    write_iperf_latency_report(payload, html_path)

    for phase in result.phases:
        _log(
            f"{phase.protocol}/{phase.direction}: "
            f"tput={phase.tput_avg_mbps} lat_avg={phase.latency_avg_ms}ms "
            f"PER={phase.per_avg} ok={phase.ok}"
        )
    _log(f"verdict={result.verdict}")
    _log(f"CSV {csv_path}")
    _log(f"JSON {json_path}")
    _log(f"report {html_path}")
    try:
        subprocess.Popen(
            ["xdg-open", str(html_path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        pass
    return 0 if result.verdict == "PASS" else 1


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="E2E iperf3 UL→DL→AGG (TCP+UDP) + ping latency + BTS PER"
    )
    p.add_argument("--stand", default="test-qa-lab-01")
    p.add_argument("--bts-pc", default=BTS_PC, help="BTS backend PC (iperf client + ping)")
    p.add_argument(
        "--bts-pc-password",
        default=os.environ.get("IPERF_BTS_PC_PASSWORD", BTS_PC_PASSWORD),
        help="SSH password for the BTS PC (env: IPERF_BTS_PC_PASSWORD)",
    )
    p.add_argument(
        "--cpe-pc",
        default=f"{REMOTE_PC_USER}@{REMOTE_PC_IP}",
        help="CPE backend / remote host for iperf3 -s (user@ip)",
    )
    p.add_argument(
        "--cpe-pc-password",
        default=os.environ.get("IPERF_CPE_PC_PASSWORD", REMOTE_PC_PASSWORD),
        help="SSH password for the remote iperf host (env: IPERF_CPE_PC_PASSWORD)",
    )
    p.add_argument("--bts-ip", default=BTS_IP, help="BTS DUT mgmt IP for PER")
    p.add_argument("--cpe-ip", default=CPE_IP, help="CPE DUT mgmt IP for shaping")
    p.add_argument("--radio-index", type=int, default=1, help="advwireless.athN index")
    p.add_argument(
        "--device-password",
        default=os.environ.get("IPERF_DEVICE_PASSWORD", DEVICE_PASSWORD),
        help="BTS/CPE DUT root password (env: IPERF_DEVICE_PASSWORD)",
    )
    p.add_argument(
        "--server-ip",
        default=REMOTE_PC_IP,
        help="Iperf server IP (client + ping target by default)",
    )
    p.add_argument(
        "--server-bind",
        default="",
        help="Optional bind address for iperf3 -s on CPE PC",
    )
    p.add_argument("--ping-target", default="", help="Defaults to --server-ip")
    p.add_argument("--iperf-port", type=int, default=5201)
    p.add_argument("--duration-s", type=int, default=30, help="Seconds per phase (UL, DL, AGG)")
    p.add_argument("--sample-s", type=int, default=5, help="iperf -i and PER poll period")
    p.add_argument(
        "--ping-interval-s",
        type=float,
        default=0.5,
        help="Ping interval seconds during each phase (use 1 for long soaks)",
    )
    p.add_argument(
        "--protocols",
        default="tcp,udp",
        help="Comma list: tcp,udp",
    )
    p.add_argument(
        "--directions",
        default="uplink,downlink,aggregate",
        help="Comma list: uplink,downlink,aggregate (aliases: ul,dl,bidir)",
    )
    p.add_argument(
        "--udp-offer-mbps",
        type=float,
        default=100.0,
        help="UDP -b offer Mbps per direction (uni=N, bidir=N+N)",
    )
    p.add_argument(
        "--enable-shaping",
        dest="enable_shaping",
        action="store_true",
        default=True,
        help="Apply dllmt/ullmt before traffic (default on; side via --shape-sides)",
    )
    p.add_argument(
        "--no-enable-shaping",
        dest="enable_shaping",
        action="store_false",
        help="Leave device shaping unchanged",
    )
    p.add_argument("--shape-dl-mbps", type=int, default=110, help="dllmt Mbps")
    p.add_argument("--shape-ul-mbps", type=int, default=110, help="ullmt Mbps")
    p.add_argument(
        "--shape-sides",
        default="cpe",
        choices=["cpe", "bts", "both"],
        help="Where to apply shaping (default: cpe only)",
    )
    p.add_argument(
        "--shape-settle-s",
        type=int,
        default=15,
        help="Seconds to wait after shaping apply before iperf",
    )
    return p


def main() -> int:
    args = _parser().parse_args()
    try:
        return run_campaign(args)
    except Exception as exc:
        _log(f"FATAL: {exc}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""
viavi_p2p_traffic_test.py
=========================
VIAVI CSC-ETHTR-P3P-618151 — compatible MAC/VLAN P2P link test
================================================================
Replicates the test profiles and verdict logic used by the
VIAVI CSC-ETHTR-P3P-618151 Carrier Ethernet traffic module, using
the same MAC/VLAN flow table and raw-socket send/receive engine as
mac_vlan_traffic_test_mf.py.

Test modes  (--test):
  rfc2544   RFC 2544 suite — per frame size:
              1. Throughput binary search (max lossless rate)
              2. [idle gap]
              3. Latency measurement at found rate
              4. [idle gap]
              5. Frame loss rate at 10 / 50 / 100 % load
              6. [idle gap]
              7. Back-to-back (burst) at wire rate
  y1564     ITU-T Y.1564 — service activation test:
              1. CIR step  (run at CIR, check loss / latency)
              2. [idle gap]
              3. Performance step (run at CIR for full duration,
                 measure FD / FDV / FLR)
  fixed     Single-phase constant bit rate at the specified
              --frame-sizes and --rate-mbps, with idle gap and
              SLA verdict.
  imix      IMIX constant bit rate (same as base script default).

Key parameters added vs the base script
----------------------------------------
  --frame-sizes   Comma-separated frame sizes for sweep / fixed mode
                  [64,128,256,512,1024,1280,1518]
  --idle-secs     Silence between each test phase (s)  [5]
  --max-lat-ms    SLA: max one-way latency (ms) — FAIL if exceeded  [50]
  --max-loss-pct  SLA: max frame loss % — FAIL if exceeded  [0.0]
  --max-jitter-ms SLA: max jitter (ms) — FAIL if exceeded  [10.0]
  --cir-mbps      Y.1564: committed information rate (Mbps)  [50]
  --eir-mbps      Y.1564: excess information rate (Mbps)  [0]
  --burst-count   RFC 2544 back-to-back: frames per burst  [1000]
  --tp-res-mbps   RFC 2544 binary search resolution (Mbps)  [1.0]
  --tp-trial-secs RFC 2544 throughput trial duration per step (s)  [60]

All base-script parameters are still accepted:
  --bts, --cpe, --rate-mbps, --rate-pps, --duration, --buffer,
  --prio, --mode, --no-warmup, --warmup-rounds,
  --sta-count, --mac-refresh

Requirements:  pip install scapy
Usage:
  sudo python3 viavi_p2p_traffic_test.py --test rfc2544 --idle-secs 5 --max-lat-ms 20
  sudo python3 viavi_p2p_traffic_test.py --test y1564 --cir-mbps 80 --max-loss-pct 0.001
  sudo python3 viavi_p2p_traffic_test.py --test fixed --frame-sizes 512,1518 --rate-mbps 100
  sudo python3 viavi_p2p_traffic_test.py --test imix  --rate-mbps 200 --max-lat-ms 30
"""

import argparse
import ctypes
import ctypes.util
import errno
import multiprocessing
import os
import signal
import socket
import struct
import sys
import time
import threading
from collections import defaultdict
from functools import reduce
from math import gcd, sqrt

try:
    from scapy.all import Ether, Dot1Q, Raw, get_if_list
except ImportError:
    sys.exit("Scapy is not installed.  Run:  pip install scapy")

try:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment
    from openpyxl.utils import get_column_letter
    HAVE_OPENPYXL = True
except ImportError:
    HAVE_OPENPYXL = False   # .xlsx export is skipped with a warning; .txt export still works


# ============================================================
#  USER-EDITABLE CONFIG
# ============================================================

BTS_IFACE = "enp4s0"
CPE_IFACE = "enp1s0"

MAC_VLAN_TABLE = [
    # ── BTS → CPE (downlink) ─────────────────────────────────────────
    ("BTS", "00:AA:BB:CC:DD:01", "00:11:22:33:44:01", 21),
#    ("BTS", "00:AA:BB:CC:DD:02", "00:11:22:33:44:02", 22),
#    ("BTS", "00:AA:BB:CC:DD:03", "00:11:22:33:44:03", 23),
#    ("BTS", "00:AA:BB:CC:DD:04", "00:11:22:33:44:04", 24),
#    ("BTS", "00:AA:BB:CC:DD:05", "00:11:22:33:44:05", 25),
#    ("BTS", "00:AA:BB:CC:DD:06", "00:11:22:33:44:06", 26),
#    ("BTS", "00:AA:BB:CC:DD:07", "00:11:22:33:44:07", 27),
#    ("BTS", "00:AA:BB:CC:DD:10", "00:11:22:33:44:10", 28),
#    ("BTS", "00:AA:BB:CC:DD:11", "00:11:22:33:44:11", 29),
#    ("BTS", "00:AA:BB:CC:DD:12", "00:11:22:33:44:12", 30),
#    ("BTS", "00:AA:BB:CC:DD:13", "00:11:22:33:44:13", 31),
#    ("BTS", "00:AA:BB:CC:DD:14", "00:11:22:33:44:14", 32),
#    ("BTS", "00:AA:BB:CC:DD:15", "00:11:22:33:44:15", 33),
#    ("BTS", "00:AA:BB:CC:DD:16", "00:11:22:33:44:16", 34),
#    ("BTS", "00:AA:BB:CC:DD:17", "00:11:22:33:44:17", 35),
#    ("BTS", "00:AA:BB:CC:DD:20", "00:11:22:33:44:20", 36),
    # ── CPE → BTS (uplink) ───────────────────────────────────────────
    ("CPE", "00:11:22:33:44:01", "00:AA:BB:CC:DD:01", 21),
#    ("CPE", "00:11:22:33:44:02", "00:AA:BB:CC:DD:02", 22),
#    ("CPE", "00:11:22:33:44:03", "00:AA:BB:CC:DD:03", 23),
#    ("CPE", "00:11:22:33:44:04", "00:AA:BB:CC:DD:04", 24),
#    ("CPE", "00:11:22:33:44:05", "00:AA:BB:CC:DD:05", 25),
#    ("CPE", "00:11:22:33:44:06", "00:AA:BB:CC:DD:06", 26),
#    ("CPE", "00:11:22:33:44:07", "00:AA:BB:CC:DD:07", 27),
#    ("CPE", "00:11:22:33:44:10", "00:AA:BB:CC:DD:10", 28),
#    ("CPE", "00:11:22:33:44:11", "00:AA:BB:CC:DD:11", 29),
#    ("CPE", "00:11:22:33:44:12", "00:AA:BB:CC:DD:12", 30),
#    ("CPE", "00:11:22:33:44:13", "00:AA:BB:CC:DD:13", 31),
#    ("CPE", "00:11:22:33:44:14", "00:AA:BB:CC:DD:14", 32),
#    ("CPE", "00:11:22:33:44:15", "00:AA:BB:CC:DD:15", 33),
#    ("CPE", "00:11:22:33:44:16", "00:AA:BB:CC:DD:16", 34),
#    ("CPE", "00:11:22:33:44:17", "00:AA:BB:CC:DD:17", 35),
#    ("CPE", "00:11:22:33:44:20", "00:AA:BB:CC:DD:20", 36),
]

# Default IMIX (used in --test imix mode and as the base for avg-frame-size
# calculations when mode is NOT rfc2544/fixed — both can override this).
DEFAULT_IMIX = [
    (64, 1),   # 10 %
    (512, 2),   # 20 %
    (1518, 7),  # 70 %
]

# RFC 2544 standard frame sizes (VIAVI default sweep)
RFC2544_FRAME_SIZES = [64, 128, 256, 512, 1024, 1280, 1518]


# ============================================================
#  Constants  (shared with base script conventions)
# ============================================================

BTS_MARKER  = b"VLAN_DL_TST"
CPE_MARKER  = b"VLAN_UL_TST"
MARKER_LEN  = 11
TS_LEN      = 8
IDX_LEN     = 2
SEQ_LEN     = 4
OVERHEAD    = MARKER_LEN + TS_LEN + IDX_LEN + SEQ_LEN   # 25 bytes
HDR_BYTES   = 18                 # Ethernet(14) + Dot1Q(4)
MIN_FRAME   = 64
TS_OFFSET   = HDR_BYTES + MARKER_LEN            # 29
SEQ_OFFSET  = HDR_BYTES + MARKER_LEN + TS_LEN + IDX_LEN   # 39

BUSYWAIT_LIMIT_S        = 0.001
SEND_BATCH_SIZE         = 32
MAX_LAT_SAMPLES_PER_FLOW = 100_000

PROBE_MARKER     = b"WUP_PROBE"
PROBE_MARKER_LEN = len(PROBE_MARKER)
PROBE_SEQ_OFFSET = HDR_BYTES + PROBE_MARKER_LEN + IDX_LEN
WARMUP_PROBES    = 20
WARMUP_RX_TIME   = 3.0


# ============================================================
#  Wire-rate helpers
# ============================================================

def wire_rate_mbps(frame_size, line_mbps=1000.0):
    """
    Maximum achievable throughput (Mbps) at line_mbps for frame_size.
    Ethernet adds 8B preamble + 12B minimum IFG = 20B per frame on wire.
    """
    frame_on_wire = frame_size + 20   # bytes physically on wire
    max_pps       = (line_mbps * 1e6 / 8.0) / frame_on_wire
    return max_pps * frame_size * 8.0 / 1e6


def rate_mbps_to_pps(mbps, frame_size):
    if frame_size <= 0 or mbps <= 0:
        return 0.0
    return (mbps * 1e6) / (frame_size * 8.0)


def avg_frame_size(imix_profile):
    total_w = sum(w for _, w in imix_profile)
    return sum(s * w for s, w in imix_profile) / total_w


def _gcd_list(values):
    return reduce(gcd, values)


# ============================================================
#  SLA / verdict logic   ← KEY VIAVI FEATURE
# ============================================================

class SLA:
    """
    Threshold set for a PASS/FAIL verdict — mirrors the VIAVI
    CSC-ETHTR threshold configuration page.
    """
    def __init__(self, max_lat_ms=100.0, max_loss_pct=0.0, max_jitter_ms=10.0,
                 max_blackout_secs=0.0):
        self.max_lat_ms       = max_lat_ms
        self.max_loss_pct     = max_loss_pct
        self.max_jitter_ms    = max_jitter_ms
        self.max_blackout_secs = max_blackout_secs   # 0 = disabled

    def check(self, stats):
        """
        Returns (passed: bool, failures: list[str]).
        stats must contain keys: loss_pct, lat_max_ms, lat_jitter_ms,
        blackout_max_secs, blackout_count.
        """
        failures = []
        if stats.get('loss_pct', 0.0) > self.max_loss_pct:
            failures.append(
                f"loss {stats['loss_pct']:.3f}% > threshold {self.max_loss_pct:.3f}%")
        if stats.get('lat_max_ms', 0.0) > self.max_lat_ms:
            failures.append(
                f"max-lat {stats['lat_max_ms']:.3f} ms > threshold {self.max_lat_ms:.1f} ms")
        if stats.get('lat_jitter_ms', 0.0) > self.max_jitter_ms:
            failures.append(
                f"jitter {stats['lat_jitter_ms']:.3f} ms > threshold {self.max_jitter_ms:.1f} ms")
        if (self.max_blackout_secs > 0 and
                stats.get('blackout_max_secs', 0.0) >= self.max_blackout_secs):
            failures.append(
                f"blackout {stats['blackout_max_secs']:.2f}s "
                f"≥ threshold {self.max_blackout_secs:.1f}s "
                f"({stats.get('blackout_count', 0)} event(s))")
        return (len(failures) == 0), failures


# ============================================================
#  Idle gap   ← KEY VIAVI FEATURE
# ============================================================

def idle_gap(secs, reason=""):
    """
    Print a countdown and sleep — replicates VIAVI's inter-test gap.
    During idle: no traffic on the link.  Allows DUT queues to drain
    and timestamps to re-sync before the next phase.
    """
    if secs <= 0:
        return
    label = f" ({reason})" if reason else ""
    print(f"\n  ── IDLE GAP{label}: {secs}s silence ──────────────────────")
    remaining = secs
    while remaining > 0:
        print(f"\r  Idle: {int(remaining):3d}s remaining …", end='', flush=True)
        time.sleep(min(1, remaining))
        remaining -= 1
    print(f"\r  Idle gap done.                      ")


# ============================================================
#  Raw socket helpers (same as base script)
# ============================================================

def _set_promisc(sock, iface):
    PACKET_ADD_MEMBERSHIP = 1
    PACKET_MR_PROMISC     = 1
    SOL_PACKET = getattr(socket, 'SOL_PACKET', 263)
    try:
        mreq = struct.pack("IHH8s",
                           socket.if_nametoindex(iface),
                           PACKET_MR_PROMISC, 0, b'\x00' * 8)
        sock.setsockopt(SOL_PACKET, PACKET_ADD_MEMBERSHIP, mreq)
    except Exception as exc:
        print(f"[WARN] Cannot set promisc on {iface}: {exc}")


def _latency_stats(samples):
    n = len(samples)
    if n == 0:
        return dict(n=0, mean=0.0, min=0.0, max=0.0, jitter=0.0, p95=0.0, p99=0.0)
    mean = sum(samples) / n
    var  = sum((x - mean) ** 2 for x in samples) / n
    s    = sorted(samples)
    return dict(
        n=n, mean=mean, min=s[0], max=s[-1], jitter=sqrt(var),
        p95=s[int(n * 0.95)], p99=s[int(n * 0.99)],
    )


# ============================================================
#  MAC warm-up (same as base script)
# ============================================================

def _send_gratuitous(rx_iface, flows):
    pay_size = MIN_FRAME - HDR_BYTES
    payload  = (b"GRATUITOUS_WUP" + bytes(pay_size - len(b"GRATUITOUS_WUP")))
    sock = None
    try:
        sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW)
        sock.bind((rx_iface, 0))
        for _, dst, vlan in flows:
            frame = bytearray(bytes(
                Ether(src=dst, dst="ff:ff:ff:ff:ff:ff") /
                Dot1Q(vlan=vlan) /
                Raw(load=payload[:pay_size])
            ))
            sock.send(frame)
    except OSError as exc:
        print(f"[WARN] _send_gratuitous on {rx_iface}: {exc}")
    finally:
        if sock: sock.close()


def pre_test_mac_warmup(bts_iface, cpe_iface, bts_flows, cpe_flows,
                        do_bts_to_cpe=True, max_rounds=3):
    """Light warm-up — sends gratuitous frames to seed switch MAC tables."""
    print(f"\n  MAC WARM-UP …", end='', flush=True)
    _send_gratuitous(bts_iface, cpe_flows)
    if do_bts_to_cpe:
        _send_gratuitous(cpe_iface, bts_flows)
    time.sleep(0.5)
    print(" done")


# ============================================================
#  Frame template builder
# ============================================================

def prepare_traffic(flows, frame_sizes_profile, prio=0, marker=BTS_MARKER):
    """
    Build frame templates for one direction.

    frame_sizes_profile: list of (frame_size_bytes, weight)
      e.g. [(1518, 1)]  for fixed 1518 B
       or  [(64,1),(570,3),(1400,7)]  for IMIX

    Returns (raw_cache, size_sequence, sizes_list).
    raw_cache key: (frame_size, flow_idx) → bytearray
    """
    weights      = [w for _, w in frame_sizes_profile]
    g            = _gcd_list(weights) if weights else 1
    size_sequence = []
    for fs, w in frame_sizes_profile:
        if fs < MIN_FRAME:
            sys.exit(f"Error: frame size {fs}B < Ethernet minimum {MIN_FRAME}B.")
        if fs - HDR_BYTES < OVERHEAD:
            sys.exit(f"Error: frame size {fs}B too small for {OVERHEAD}B payload header.")
        size_sequence.extend([fs] * (w // g))

    raw_cache = {}
    for fs in set(size_sequence):
        pay_size = fs - HDR_BYTES
        pad_len  = pay_size - OVERHEAD
        for fi, (src, dst, vlan) in enumerate(flows):
            payload = (marker
                       + bytes(TS_LEN)
                       + struct.pack('>H', fi)
                       + bytes(SEQ_LEN)
                       + bytes(max(0, pad_len)))[:pay_size]
            raw_cache[(fs, fi)] = bytearray(bytes(
                Ether(src=src, dst=dst) /
                Dot1Q(vlan=vlan, prio=prio) /
                Raw(load=payload)
            ))

    sizes = [s for s, _ in frame_sizes_profile]
    return raw_cache, size_sequence, sizes


# ============================================================
#  sendmmsg helper (same as base script)
# ============================================================

def _build_sendmmsg_ctx():
    try:
        libc = ctypes.CDLL(ctypes.util.find_library('c'), use_errno=True)
        class Iovec(ctypes.Structure):
            _fields_ = [('iov_base', ctypes.c_void_p), ('iov_len', ctypes.c_size_t)]
        class _Msghdr(ctypes.Structure):
            _fields_ = [('msg_name', ctypes.c_void_p), ('msg_namelen', ctypes.c_uint),
                        ('msg_iov', ctypes.POINTER(Iovec)), ('msg_iovlen', ctypes.c_size_t),
                        ('msg_control', ctypes.c_void_p), ('msg_controllen', ctypes.c_size_t),
                        ('msg_flags', ctypes.c_int)]
        class Mmsghdr(ctypes.Structure):
            _fields_ = [('msg_hdr', _Msghdr), ('msg_len', ctypes.c_uint)]
        fn = libc.sendmmsg
        fn.restype  = ctypes.c_int
        fn.argtypes = [ctypes.c_int, ctypes.POINTER(Mmsghdr), ctypes.c_uint, ctypes.c_int]
        return fn, Iovec, Mmsghdr
    except Exception:
        return None


# ============================================================
#  Sender process
# ============================================================

def _sender_proc(iface, frames_by_fi_fs, size_seq, flow_idxs,
                 duration, rate_pps_per_flow, stop_ev, result_q, live_cntrs):
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    n_local = len(flow_idxs)
    sents   = [0] * n_local
    seqs    = [0] * n_local
    imix_is = [0] * n_local
    sent_szs= [defaultdict(int) for _ in range(n_local)]
    t_start = t_end = 0.0
    sock    = None
    _TRANS  = (errno.ENOBUFS, errno.EAGAIN, errno.EWOULDBLOCK)

    try:
        sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW)
        sock.bind((iface, 0))
        n_sz     = len(size_seq)
        interval = (1.0 / rate_pps_per_flow) if rate_pps_per_flow > 0 else 0.0
        use_busy = 0 < interval < BUSYWAIT_LIMIT_S
        perf_ns  = time.perf_counter_ns
        perf     = time.perf_counter
        pack_into= struct.pack_into

        t_start  = perf()
        deadline = t_start + duration
        t_nexts  = [t_start] * n_local
        _ctx     = _build_sendmmsg_ctx()

        if _ctx is not None:
            fn, Iovec, Mmsghdr = _ctx
            B = SEND_BATCH_SIZE
            _ba    = {}
            _cbuf  = {}
            sz_set = set(size_seq)
            for lf, fi in enumerate(flow_idxs):
                for k in range(B):
                    for fs in sz_set:
                        ba = bytearray(frames_by_fi_fs[(fi, fs)])
                        _ba[(lf,fs,k)]   = ba
                        _cbuf[(lf,fs,k)] = (ctypes.c_char * fs).from_buffer(ba)
            _iovs  = (Iovec   * B)()
            _batch = (Mmsghdr * B)()
            for k in range(B):
                _batch[k].msg_hdr.msg_iov    = ctypes.cast(
                    ctypes.addressof(_iovs[k]), ctypes.POINTER(Iovec))
                _batch[k].msg_hdr.msg_iovlen = 1
            fd = sock.fileno()

            while not stop_ev.is_set() and perf() < deadline:
                for lf in range(n_local):
                    if stop_ev.is_set(): break
                    fi = flow_idxs[lf]
                    for k in range(B):
                        fs = size_seq[(imix_is[lf]+k) % n_sz]
                        ba = _ba[(lf,fs,k)]
                        pack_into('>I', ba, SEQ_OFFSET, seqs[lf]+k)
                        pack_into('>Q', ba, TS_OFFSET, perf_ns())
                        cb = _cbuf[(lf,fs,k)]
                        _iovs[k].iov_base = ctypes.c_void_p(ctypes.addressof(cb))
                        _iovs[k].iov_len  = fs
                    n_sent = 0
                    while not stop_ev.is_set():
                        r = fn(fd, _batch, B, 0)
                        if r > 0: n_sent = r; break
                        err = ctypes.get_errno()
                        if err not in _TRANS: raise OSError(err, os.strerror(err))
                        time.sleep(1e-5)
                    if not n_sent: break
                    for k in range(n_sent):
                        sent_szs[lf][size_seq[(imix_is[lf]+k) % n_sz]] += 1
                    seqs[lf]   += n_sent; sents[lf] += n_sent
                    imix_is[lf] = (imix_is[lf]+n_sent) % n_sz
                    live_cntrs[lf].value = sents[lf]
                    if interval > 0: t_nexts[lf] += interval * n_sent

                if interval > 0 and not stop_ev.is_set():
                    nearest = min(t_nexts)
                    rem = nearest - perf()
                    if rem > 0:
                        if use_busy:
                            while perf() < nearest and not stop_ev.is_set(): pass
                        else:
                            time.sleep(rem)
        else:
            while not stop_ev.is_set() and perf() < deadline:
                for lf in range(n_local):
                    if stop_ev.is_set(): break
                    fi = flow_idxs[lf]
                    fs = size_seq[imix_is[lf]]
                    ba = frames_by_fi_fs[(fi, fs)]
                    pack_into('>I', ba, SEQ_OFFSET, seqs[lf])
                    while True:
                        try:
                            pack_into('>Q', ba, TS_OFFSET, perf_ns())
                            sock.send(ba); break
                        except OSError as e:
                            if e.errno not in _TRANS: raise
                            if stop_ev.is_set(): break
                            time.sleep(1e-5)
                    sent_szs[lf][fs] += 1
                    seqs[lf] += 1; sents[lf] += 1
                    imix_is[lf] = (imix_is[lf]+1) % n_sz
                    live_cntrs[lf].value = sents[lf]
                    if interval > 0: t_nexts[lf] += interval
                if interval > 0 and not stop_ev.is_set():
                    nearest = min(t_nexts)
                    rem = nearest - perf()
                    if rem > 0:
                        if use_busy:
                            while perf() < nearest and not stop_ev.is_set(): pass
                        else:
                            time.sleep(rem)

    except OSError as exc:
        print(f"\n[TX ERR:{iface}] {exc}")
    finally:
        t_end = time.perf_counter()
        if sock: sock.close()

    result_q.put([
        {'sent': sents[lf], 'sent_by_size': dict(sent_szs[lf]),
         'flow_idx': flow_idxs[lf], 'start_time': t_start, 'end_time': t_end}
        for lf in range(n_local)
    ])
    result_q.close(); result_q.join_thread()


class Sender:
    def __init__(self, iface, raw_cache, size_seq, n_flows, duration, rate_pps, rate_mbps):
        self.iface     = iface
        self.n_flows   = n_flows
        self.rate_pps  = rate_pps
        self.rate_mbps = rate_mbps
        self.duration  = duration
        pfp = rate_pps / n_flows if rate_pps > 0 else 0.0
        self._pfp      = pfp
        self._interval = (1.0 / pfp) if pfp > 0 else 0.0
        n_procs        = min(n_flows, os.cpu_count() or n_flows)
        proc_flows     = [[] for _ in range(n_procs)]
        for fi in range(n_flows):
            proc_flows[fi % n_procs].append(fi)
        self._proc_flows   = proc_flows
        self._live_cntrs   = [multiprocessing.Value('Q', 0, lock=False) for _ in range(n_flows)]
        self._result_qs    = [multiprocessing.Queue() for _ in range(n_procs)]
        self._stop_ev      = multiprocessing.Event()
        self._results      = [None] * n_flows
        sz_set = set(size_seq)
        self._procs = [
            multiprocessing.Process(
                target=_sender_proc,
                args=(iface,
                      {(fi, fs): raw_cache[(fs, fi)] for fi in proc_flows[p] for fs in sz_set},
                      size_seq, proc_flows[p], duration, pfp,
                      self._stop_ev, self._result_qs[p],
                      [self._live_cntrs[fi] for fi in proc_flows[p]]),
                daemon=True, name=f"Sender-{iface}-p{p}"
            )
            for p in range(n_procs)
        ]

    @property
    def sent(self):
        if all(r is not None for r in self._results):
            return sum(r['sent'] for r in self._results)
        return sum(c.value for c in self._live_cntrs)

    @property
    def start_time(self):
        ts = [r['start_time'] for r in self._results if r]
        return min(ts) if ts else 0.0

    @property
    def end_time(self):
        ts = [r['end_time'] for r in self._results if r]
        return max(ts) if ts else 0.0

    def start(self):
        for p in self._procs: p.start()

    def join(self, timeout=None):
        dl = time.perf_counter() + (timeout or 1e9)
        for p in self._procs:
            p.join(timeout=max(0, dl - time.perf_counter()))
        for pi, q in enumerate(self._result_qs):
            try:
                for r in q.get_nowait():
                    self._results[r['flow_idx']] = r
            except Exception:
                pass

    def stop(self): self._stop_ev.set()
    def is_alive(self): return any(p.is_alive() for p in self._procs)


# ============================================================
#  Receiver process
# ============================================================

def _rx_proc(iface, known_sizes, n_flows, ready_q, stop_ev, result_q, marker,
             blackout_secs=0.0,
             live_rx_n=None, live_lat_n=None,
             live_lat_sum=None, live_lat_max=None):
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    ETH_P_ALL = 0x0003
    known      = sorted(known_sizes)
    unpack_Q   = struct.Struct('>Q').unpack_from
    unpack_H   = struct.Struct('>H').unpack_from
    unpack_I   = struct.Struct('>I').unpack_from
    perf_ns    = time.perf_counter_ns
    received   = 0
    recv_by_sz = defaultdict(int)
    recv_by_mac= defaultdict(int)
    lat_n      = defaultdict(int)
    lat_sum    = defaultdict(float)
    lat_sq     = defaultdict(float)
    lat_min    = {}
    lat_max    = {}
    lat_samp   = defaultdict(list)
    run_n = run_sum = run_ssq = 0; run_min = float('inf'); run_max = float('-inf')
    seq_exp = {}; seq_gaps = defaultdict(int); seq_ooo = defaultdict(int)
    seen_seq = {}
    first_rx = last_rx = 0.0
    sock = None

    def _first_copy(flow_idx, seq_num):
        """True the first time this sequence number is seen on the flow.

        The raw socket also receives extra copies of the same frame. Those
        copies must not raise the receive rate above the frames that were sent.
        """
        bits = seen_seq.get(flow_idx)
        if bits is None:
            bits = bytearray()
            seen_seq[flow_idx] = bits
        byte_i, bit = divmod(seq_num, 8)
        if byte_i >= 8_000_000:
            return True
        if byte_i >= len(bits):
            bits.extend(b"\x00" * (byte_i + 1 - len(bits)))
        mask = 1 << bit
        if bits[byte_i] & mask:
            return False
        bits[byte_i] |= mask
        return True

    # ── Blackout tracking ──────────────────────────────────────────────────
    # A "blackout" = no packet received for >= blackout_secs consecutive seconds
    # (counted only after the first packet has been seen, so initial warm-up
    #  silence before TX starts doesn't count).
    blackout_thresh_ns  = int(blackout_secs * 1e9) if blackout_secs > 0 else 0
    blackout_events     = []   # list of durations (seconds) of each blackout
    in_blackout         = False
    blackout_start_ns   = 0
    last_rx_ns          = 0    # 0 = no packet received yet

    try:
        sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(ETH_P_ALL))
        try: sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 32*1024*1024)
        except Exception: pass
        sock.bind((iface, 0))
        _set_promisc(sock, iface)
        sock.settimeout(0.05)
        ready_q.put(True)

        while not stop_ev.is_set():
            try:
                data = sock.recv(65535)
            except socket.timeout:
                # Check for ongoing blackout on every timeout tick
                if blackout_thresh_ns > 0 and last_rx_ns > 0:
                    gap_ns = perf_ns() - last_rx_ns
                    if gap_ns >= blackout_thresh_ns and not in_blackout:
                        in_blackout     = True
                        blackout_start_ns = last_rx_ns   # blackout started at last RX
                        print(f"\n  [BLACKOUT detected on {iface}:"
                              f" no traffic for {gap_ns/1e9:.1f}s]", flush=True)
                continue
            rx_ns = perf_ns()

            # If we were in a blackout, close it now
            if in_blackout:
                duration_s = (rx_ns - blackout_start_ns) / 1e9
                blackout_events.append(duration_s)
                print(f"\n  [BLACKOUT ended on {iface}: "
                      f"duration {duration_s:.2f}s, traffic resumed]", flush=True)
                in_blackout = False

            last_rx_ns = rx_ns
            mp = data.find(marker)
            if mp < 0: continue
            tp = mp + MARKER_LEN; ip = tp + TS_LEN; sp = ip + IDX_LEN
            if len(data) < sp + SEQ_LEN: continue
            tx_ns    = unpack_Q(data, tp)[0]
            flow_idx = unpack_H(data, ip)[0]
            seq_num  = unpack_I(data, sp)[0]
            if flow_idx >= n_flows: continue
            if not _first_copy(flow_idx, seq_num):
                seq_ooo[flow_idx] += 1
                continue
            if received == 0: first_rx = rx_ns / 1e9
            last_rx  = rx_ns / 1e9
            received += 1
            if live_rx_n is not None: live_rx_n.value += 1
            flen = len(data)
            bsz  = min(known, key=lambda s: abs(s - flen))
            recv_by_sz[bsz] += 1; recv_by_mac[flow_idx] += 1
            exp = seq_exp.get(flow_idx)
            if exp is None:     seq_exp[flow_idx] = seq_num + 1
            elif seq_num == exp: seq_exp[flow_idx] = exp + 1
            elif seq_num > exp:  seq_gaps[flow_idx] += seq_num - exp; seq_exp[flow_idx] = seq_num+1
            else:                seq_ooo[flow_idx]  += 1
            lat_us = (rx_ns - tx_ns) / 1000.0
            if 0 < lat_us < 1_000_000:
                fi = flow_idx
                lat_n[fi]   += 1; lat_sum[fi] += lat_us; lat_sq[fi] += lat_us*lat_us
                if fi not in lat_min or lat_us < lat_min[fi]: lat_min[fi] = lat_us
                if fi not in lat_max or lat_us > lat_max[fi]: lat_max[fi] = lat_us
                if len(lat_samp[fi]) < MAX_LAT_SAMPLES_PER_FLOW: lat_samp[fi].append(lat_us)
                run_n += 1; run_sum += lat_us; run_ssq += lat_us*lat_us
                if lat_us < run_min: run_min = lat_us
                if lat_us > run_max: run_max = lat_us
                # Update live-stats shared counters (lock=False: monitor reads
                # approximate/torn values — acceptable for display)
                if live_lat_n is not None:
                    live_lat_n.value  += 1
                    live_lat_sum.value += lat_us
                    if lat_us > live_lat_max.value:
                        live_lat_max.value = lat_us

    except Exception as exc:
        print(f"[RX ERR:{iface}] {exc}")
        try: ready_q.put_nowait(False)
        except Exception: pass
    finally:
        if sock: sock.close()

    # Close any blackout still open when stop_ev fired
    if in_blackout and last_rx_ns > 0:
        duration_s = (perf_ns() - blackout_start_ns) / 1e9
        blackout_events.append(duration_s)

    # Build overall latency stats
    if run_n > 0:
        mean   = run_sum / run_n
        var    = max(0.0, run_ssq / run_n - mean*mean)
        all_s  = sorted(s for lst in lat_samp.values() for s in lst)
        n_all  = len(all_s)
        ov_lat = dict(n=run_n, mean=mean, min=run_min, max=run_max,
                      jitter=sqrt(var),
                      p95=all_s[int(n_all*0.95)] if n_all else 0.0,
                      p99=all_s[int(n_all*0.99)] if n_all else 0.0)
    else:
        ov_lat = _latency_stats([])

    result_q.put({
        'received':          received,
        'recv_by_sz':        dict(recv_by_sz),
        'recv_by_mac':       dict(recv_by_mac),
        'lat_overall':       ov_lat,
        'first_rx':          first_rx,
        'last_rx':           last_rx,
        'seq_gaps':          dict(seq_gaps),
        'seq_ooo':           dict(seq_ooo),
        'blackout_count':    len(blackout_events),
        'blackout_max_secs': max(blackout_events) if blackout_events else 0.0,
        'blackout_total_secs': sum(blackout_events),
    })
    result_q.close(); result_q.join_thread()


class Receiver:
    def __init__(self, iface, known_sizes, n_flows, marker=BTS_MARKER,
                 blackout_secs=0.0):
        self.iface    = iface; self.n_flows = n_flows
        self.received = 0; self.lat_overall = _latency_stats([])
        self.first_rx = self.last_rx = 0.0
        self.recv_by_sz = {}; self.recv_by_mac = {}
        self.seq_gaps = {}; self.seq_ooo = {}
        self.blackout_count     = 0
        self.blackout_max_secs  = 0.0
        self.blackout_total_secs= 0.0
        # Live shared counters for --stats-interval (lock=False: monitor reads
        # approximate values — perfectly fine for display purposes)
        self._live_rx_n   = multiprocessing.Value('Q', 0, lock=False)
        self._live_lat_n  = multiprocessing.Value('Q', 0, lock=False)
        self._live_lat_sum= multiprocessing.Value('d', 0.0, lock=False)
        self._live_lat_max= multiprocessing.Value('d', 0.0, lock=False)
        self._stop  = multiprocessing.Event()
        self._rdy   = multiprocessing.Queue()
        self._res   = multiprocessing.Queue()
        self._proc  = multiprocessing.Process(
            target=_rx_proc,
            args=(iface, list(known_sizes), n_flows,
                  self._rdy, self._stop, self._res, marker, blackout_secs,
                  self._live_rx_n, self._live_lat_n,
                  self._live_lat_sum, self._live_lat_max),
            daemon=True, name=f"Recv-{iface}")

    def start(self): self._proc.start()
    def wait_ready(self, timeout=5):
        try: return bool(self._rdy.get(timeout=timeout))
        except Exception: return False
    def stop(self): self._stop.set()
    def join(self, timeout=None):
        self._proc.join(timeout=timeout)
        try:
            r = self._res.get_nowait()
            self.received         = r['received']
            self.recv_by_sz       = r['recv_by_sz']
            self.recv_by_mac      = r['recv_by_mac']
            self.lat_overall      = r['lat_overall']
            self.first_rx         = r['first_rx']
            self.last_rx          = r['last_rx']
            self.seq_gaps         = r.get('seq_gaps', {})
            self.seq_ooo          = r.get('seq_ooo', {})
            self.blackout_count      = r.get('blackout_count', 0)
            self.blackout_max_secs   = r.get('blackout_max_secs', 0.0)
            self.blackout_total_secs = r.get('blackout_total_secs', 0.0)
        except Exception:
            print(f"[WARN] Receiver({self.iface}) returned no stats.")


# ============================================================
#  Live stats printer  (called by the polling loop in run_phase)
# ============================================================

def _print_live_line(elapsed, bts_sender, bts_recv, cpe_sender, cpe_recv,
                     w_avg_bytes, prev_snap, now):
    """
    Print one timestamped stats block covering the interval since the last call,
    and return the same values as a dict so callers can log every interval
    sample (used for the .xlsx / .txt interval export).

    For each active direction (DL / UL) prints:
      TX pps / Mbps  |  RX pps / Mbps  |  lat avg / max  |  cumulative loss%

    prev_snap is a dict maintained by the caller across calls:
      { 'ts', 'bts_tx', 'bts_rx', 'bts_lat_n', 'bts_lat_sum',
              'cpe_tx', 'cpe_rx', 'cpe_lat_n', 'cpe_lat_sum' }

    Returns: {'elapsed': float, 'dl': {...} or None, 'ul': {...} or None}
    """
    dt = now - prev_snap['ts']
    if dt < 0.01:
        return None   # avoid division by near-zero on first tick

    # Same byte count as --rate-mbps: the Ethernet frame, without preamble/IFG.
    frame_bytes = w_avg_bytes

    def _dir_line(tag, sender, recv, tk, rk, lnk, lsk):
        if sender is None or recv is None:
            return None, None
        cur_tx  = sender.sent
        cur_rx  = recv._live_rx_n.value
        cur_ln  = recv._live_lat_n.value
        cur_ls  = recv._live_lat_sum.value
        cur_lmx = recv._live_lat_max.value

        d_tx  = max(0, cur_tx - prev_snap[tk])
        d_rx  = max(0, cur_rx - prev_snap[rk])
        d_ln  = max(0, cur_ln - prev_snap[lnk])
        d_ls  = max(0.0, cur_ls - prev_snap[lsk])

        tx_pps  = d_tx / dt
        rx_pps  = d_rx / dt
        tx_mbps = tx_pps * frame_bytes * 8 / 1e6
        rx_mbps = rx_pps * frame_bytes * 8 / 1e6
        # Cumulative loss (gives stable, meaningful number even early in test)
        loss_pct = (max(0, cur_tx - cur_rx) / cur_tx * 100) if cur_tx > 0 else 0.0
        lat_avg  = (d_ls / d_ln / 1000.0) if d_ln > 0 else 0.0   # interval avg, ms
        lat_max  = cur_lmx / 1000.0                                # cumulative max, ms

        # Update snapshot fields for this direction
        prev_snap[tk] = cur_tx; prev_snap[rk] = cur_rx
        prev_snap[lnk] = cur_ln; prev_snap[lsk] = cur_ls

        line = (f"  {tag:2s}  TX {tx_pps:8.0f} pps {tx_mbps:8.2f} Mbps"
                f"  |  RX {rx_pps:8.0f} pps {rx_mbps:8.2f} Mbps"
                f"  |  lat avg {lat_avg:6.2f}ms  max {lat_max:6.2f}ms"
                f"  |  loss {loss_pct:6.3f}%")
        vals = dict(tx_pps=tx_pps, rx_pps=rx_pps, tx_mbps=tx_mbps, rx_mbps=rx_mbps,
                    lat_avg_ms=lat_avg, lat_max_ms=lat_max, loss_pct=loss_pct)
        return line, vals

    print(f"\n  ── T+{elapsed:.0f}s {'─'*60}")
    dl_line, dl_vals = _dir_line('DL', bts_sender, bts_recv,
                        'bts_tx', 'bts_rx', 'bts_lat_n', 'bts_lat_sum')
    ul_line, ul_vals = _dir_line('UL', cpe_sender, cpe_recv,
                        'cpe_tx', 'cpe_rx', 'cpe_lat_n', 'cpe_lat_sum')
    if dl_line: print(dl_line)
    if ul_line: print(ul_line)
    sys.stdout.flush()

    prev_snap['ts'] = now
    return dict(elapsed=elapsed, dl=dl_vals, ul=ul_vals)


# ============================================================
#  Core single-phase test runner
# ============================================================

def run_phase(bts_iface, cpe_iface,
              bts_flows, cpe_flows,
              bts_profile, cpe_profile,
              bts_rate_mbps, cpe_rate_mbps,
              duration, buffer_secs, prio,
              mode='bidir', no_warmup=False, warmup_rounds=1,
              label="", blackout_secs=0.0, stats_interval=0):
    """
    Run one traffic phase (fixed profile, fixed rate, fixed duration).
    Returns a flat stats dict with all the fields needed for SLA checks.

    bts_profile / cpe_profile: [(frame_size, weight), ...]
    mode: 'bidir' | 'downlink' | 'uplink'
    """
    # Build frame templates for active direction(s)
    bts_cache = bts_size_seq = bts_sizes = None
    cpe_cache = cpe_size_seq = cpe_sizes = None
    if mode in ('downlink', 'bidir'):
        bts_cache, bts_size_seq, bts_sizes = prepare_traffic(
            bts_flows, bts_profile, prio, BTS_MARKER)
    if mode in ('uplink', 'bidir'):
        cpe_cache, cpe_size_seq, cpe_sizes = prepare_traffic(
            cpe_flows, cpe_profile, prio, CPE_MARKER)

    w_avg = avg_frame_size(bts_profile or cpe_profile)

    # Calculate PPS from Mbps
    def _mbps_to_pps(mbps, profile):
        fs_avg = avg_frame_size(profile)
        return (mbps * 1e6) / (fs_avg * 8) if mbps > 0 else 0.0

    bts_pps = _mbps_to_pps(bts_rate_mbps, bts_profile) if bts_profile else 0.0
    cpe_pps = _mbps_to_pps(cpe_rate_mbps, cpe_profile) if cpe_profile else 0.0

    if not no_warmup:
        pre_test_mac_warmup(bts_iface, cpe_iface, bts_flows, cpe_flows,
                            do_bts_to_cpe=(mode in ('downlink','bidir')),
                            max_rounds=warmup_rounds)

    # Start receivers
    bts_recv = cpe_recv = None
    if mode in ('downlink', 'bidir'):
        bts_recv = Receiver(cpe_iface, bts_sizes, len(bts_flows), BTS_MARKER,
                            blackout_secs=blackout_secs)
        bts_recv.start()
        if not bts_recv.wait_ready():
            raise RuntimeError(f"RX socket on {cpe_iface} failed")
    if mode in ('uplink', 'bidir'):
        cpe_recv = Receiver(bts_iface, cpe_sizes, len(cpe_flows), CPE_MARKER,
                            blackout_secs=blackout_secs)
        cpe_recv.start()
        if not cpe_recv.wait_ready():
            raise RuntimeError(f"RX socket on {bts_iface} failed")
    time.sleep(0.3)

    # Start senders
    bts_sender = cpe_sender = None
    if mode in ('downlink', 'bidir'):
        bts_sender = Sender(bts_iface, bts_cache, bts_size_seq,
                            len(bts_flows), duration, bts_pps, bts_rate_mbps)
        bts_sender.start()
    if mode in ('uplink', 'bidir'):
        cpe_sender = Sender(cpe_iface, cpe_cache, cpe_size_seq,
                            len(cpe_flows), duration, cpe_pps, cpe_rate_mbps)
        cpe_sender.start()

    label_str = f"  [{label}]" if label else ""
    if stats_interval > 0:
        print(f"  ▶ TX running{label_str} …  ({duration:.0f}s, "
              f"live stats every {stats_interval:.0f}s)", flush=True)
    else:
        print(f"  ▶ TX running{label_str} …  ({duration:.0f}s)", end='', flush=True)

    tx_start   = time.perf_counter()
    tx_timeout = duration + 15
    deadline   = tx_start + tx_timeout
    interval_log = []   # per-interval samples from --stats-interval, if enabled

    if stats_interval > 0:
        # Polling loop: print live stats every N seconds while senders run
        next_stat = tx_start + stats_interval
        prev_snap = dict(
            ts      = tx_start,
            bts_tx=0, bts_rx=0, bts_lat_n=0, bts_lat_sum=0.0,
            cpe_tx=0, cpe_rx=0, cpe_lat_n=0, cpe_lat_sum=0.0,
        )
        while True:
            now = time.perf_counter()
            bts_alive = bts_sender and bts_sender.is_alive()
            cpe_alive = cpe_sender and cpe_sender.is_alive()
            if not bts_alive and not cpe_alive:
                break
            if now >= deadline:
                break
            if now >= next_stat:
                sample = _print_live_line(
                    now - tx_start,
                    bts_sender, bts_recv,
                    cpe_sender, cpe_recv,
                    w_avg, prev_snap, now,
                )
                if sample:
                    interval_log.append(sample)
                next_stat += stats_interval
            time.sleep(0.1)
    else:
        # Simple blocking join (original behaviour)
        if bts_sender: bts_sender.join(timeout=tx_timeout)
        if cpe_sender: cpe_sender.join(timeout=tx_timeout)

    for s in [bts_sender, cpe_sender]:
        if s and s.is_alive():
            s.stop(); s.join(timeout=5)
        elif s:
            s.join(timeout=5)

    print(f"\r  ▶ TX done.  Buffer {buffer_secs:.0f}s …      ", end='', flush=True)
    time.sleep(buffer_secs)

    if bts_recv: bts_recv.stop(); bts_recv.join(timeout=buffer_secs + 30)
    if cpe_recv: cpe_recv.stop(); cpe_recv.join(timeout=buffer_secs + 30)
    print()

    # Aggregate stats
    def _dir_stats(sender, recv):
        if sender is None or recv is None:
            return None
        sent   = sender.sent
        rx     = recv.received
        tx_dur = max(sender.end_time - sender.start_time, 1e-9)
        rx_dur = max(recv.last_rx - recv.first_rx, 1e-9) if recv.received > 1 else tx_dur
        drops  = max(0, sent - rx)
        lp     = (drops / sent * 100) if sent > 0 else 0.0
        tx_pps = sent / tx_dur
        rx_pps = rx   / rx_dur
        tx_mb  = tx_pps * w_avg * 8 / 1e6
        rx_mb  = rx_pps * w_avg * 8 / 1e6
        ov     = recv.lat_overall
        gaps   = sum(recv.seq_gaps.values())
        return dict(
            sent=sent, received=rx, dropped=drops, loss_pct=lp,
            tx_pps=tx_pps, rx_pps=rx_pps, tx_mbps=tx_mb, rx_mbps=rx_mb,
            seq_gaps=gaps, seq_ooo=sum(recv.seq_ooo.values()),
            lat_avg_ms  = ov['mean']   / 1000.0 if ov['n'] else 0.0,
            lat_min_ms  = ov['min']    / 1000.0 if ov['n'] else 0.0,
            lat_max_ms  = ov['max']    / 1000.0 if ov['n'] else 0.0,
            lat_jitter_ms= ov['jitter']/ 1000.0 if ov['n'] else 0.0,
            lat_p95_ms  = ov['p95']    / 1000.0 if ov['n'] else 0.0,
            lat_p99_ms  = ov['p99']    / 1000.0 if ov['n'] else 0.0,
            lat_samples = ov['n'],
            blackout_count      = recv.blackout_count,
            blackout_max_secs   = recv.blackout_max_secs,
            blackout_total_secs = recv.blackout_total_secs,
        )

    dl = _dir_stats(bts_sender, bts_recv)
    ul = _dir_stats(cpe_sender, cpe_recv)

    # For SLA purposes, worst of both directions
    def _worst(key, dl_s, ul_s):
        vals = [x for x in [dl_s.get(key,0) if dl_s else None,
                             ul_s.get(key,0) if ul_s else None] if x is not None]
        return max(vals) if vals else 0.0

    # Blackout: take worst (max) across both directions
    def _sum_bo(key, dl_s, ul_s):
        vals = [x for x in [dl_s.get(key, 0) if dl_s else None,
                             ul_s.get(key, 0) if ul_s else None] if x is not None]
        return sum(vals)

    combined = dict(
        dl=dl, ul=ul,
        loss_pct            = _worst('loss_pct',             dl, ul),
        lat_max_ms          = _worst('lat_max_ms',           dl, ul),
        lat_avg_ms          = _worst('lat_avg_ms',           dl, ul),
        lat_jitter_ms       = _worst('lat_jitter_ms',        dl, ul),
        lat_p99_ms          = _worst('lat_p99_ms',           dl, ul),
        tx_mbps             = (dl['tx_mbps'] if dl else 0) + (ul['tx_mbps'] if ul else 0),
        rx_mbps             = (dl['rx_mbps'] if dl else 0) + (ul['rx_mbps'] if ul else 0),
        blackout_count      = _sum_bo('blackout_count',      dl, ul),
        blackout_max_secs   = _worst('blackout_max_secs',    dl, ul),
        blackout_total_secs = _sum_bo('blackout_total_secs', dl, ul),
        intervals            = interval_log,
    )
    return combined


# ============================================================
#  Phase result printer
# ============================================================

def _verdict_str(passed, failures):
    if passed:
        return "  ✔  PASS"
    return f"  ✘  FAIL  [{'; '.join(failures)}]"


def print_phase_result(phase_name, frame_size_or_label, stats, sla=None):
    W = 80
    passed = failures = None
    if sla:
        passed, failures = sla.check(stats)

    print(f"\n  {'─'*W}")
    print(f"  PHASE : {phase_name}   frame={frame_size_or_label}")
    print(f"  {'─'*W}")
    for direction, key in [("DL (BTS→CPE)", "dl"), ("UL (CPE→BTS)", "ul")]:
        d = stats.get(key)
        if not d: continue
        print(f"  {direction}")
        print(f"    TX {d['tx_mbps']:8.3f} Mbps  RX {d['rx_mbps']:8.3f} Mbps  "
              f"Loss {d['loss_pct']:6.3f}%  Drops {d['dropped']:,}")
        if d['lat_samples']:
            print(f"    Lat avg {d['lat_avg_ms']:.3f} ms  "
                  f"min {d['lat_min_ms']:.3f} ms  "
                  f"max {d['lat_max_ms']:.3f} ms  "
                  f"jitter {d['lat_jitter_ms']:.3f} ms  "
                  f"P99 {d['lat_p99_ms']:.3f} ms")
        print(f"    Seq gaps {d['seq_gaps']:,}  OOO/dup {d['seq_ooo']:,}")
        bo_cnt = d.get('blackout_count', 0)
        bo_max = d.get('blackout_max_secs', 0.0)
        bo_tot = d.get('blackout_total_secs', 0.0)
        if bo_cnt > 0:
            print(f"    ⚠ BLACKOUT events: {bo_cnt}  "
                  f"max {bo_max:.2f}s  total {bo_tot:.2f}s")

    if sla:
        verdict = _verdict_str(passed, failures)
        pad = ' ' * (W - len(verdict) + 2)
        print(f"  {'─'*W}")
        print(f"  SLA verdict:{pad}{verdict}")
    print(f"  {'─'*W}")
    return passed if sla else None


# ============================================================
#  RFC 2544 — Throughput binary search   ← KEY VIAVI FEATURE
# ============================================================

def rfc2544_throughput(bts_iface, cpe_iface, bts_flows, cpe_flows,
                       frame_size, line_mbps, resolution_mbps,
                       trial_secs, buffer_secs, prio, mode, sla,
                       no_warmup, warmup_rounds, blackout_secs=0.0,
                       stats_interval=0):
    """
    Binary search for the maximum lossless rate at frame_size.
    Mirrors VIAVI RFC 2544 Throughput test.
    Returns (best_mbps, last_stats).
    """
    max_mbps  = wire_rate_mbps(frame_size, line_mbps)
    lo, hi    = 0.0, max_mbps
    best_mbps = 0.0
    best_stats= None
    profile   = [(frame_size, 1)]
    iteration = 0

    print(f"\n  RFC 2544 THROUGHPUT  frame={frame_size}B  "
          f"wire-rate={max_mbps:.1f} Mbps  resolution={resolution_mbps:.1f} Mbps")

    while hi - lo > resolution_mbps:
        iteration += 1
        mid = (lo + hi) / 2.0
        print(f"  iter {iteration:2d}  try {mid:8.3f} Mbps … ", end='', flush=True)
        stats = run_phase(
            bts_iface, cpe_iface, bts_flows, cpe_flows,
            profile, profile, mid, mid,
            trial_secs, buffer_secs, prio, mode,
            no_warmup=True,   # warmup done once before the search
            warmup_rounds=1, label=f"TP {mid:.1f}M",
            blackout_secs=blackout_secs,
            stats_interval=stats_interval)

        loss = stats['loss_pct']
        if loss <= sla.max_loss_pct:
            lo = mid
            best_mbps  = mid
            best_stats = stats
            print(f"OK   (loss {loss:.4f}%  ≤ {sla.max_loss_pct:.3f}%)  lo→{lo:.3f}")
        else:
            hi = mid
            print(f"FAIL (loss {loss:.4f}%  > {sla.max_loss_pct:.3f}%)  hi→{hi:.3f}")

    if best_stats is None:
        print(f"  [WARN] No lossless rate found at resolution {resolution_mbps} Mbps "
              f"— link may be saturated or loss threshold too tight.")
    else:
        print(f"\n  ✔ RFC 2544 Throughput  frame={frame_size}B  → {best_mbps:.3f} Mbps")
    return best_mbps, best_stats


# ============================================================
#  RFC 2544 — Latency phase
# ============================================================

def rfc2544_latency(bts_iface, cpe_iface, bts_flows, cpe_flows,
                    frame_size, rate_mbps, duration, buffer_secs,
                    prio, mode, sla, no_warmup, warmup_rounds, blackout_secs=0.0,
                    stats_interval=0):
    """
    Run at a fixed rate and measure one-way latency.
    Mirrors VIAVI RFC 2544 Latency test.
    """
    profile = [(frame_size, 1)]
    print(f"\n  RFC 2544 LATENCY  frame={frame_size}B  rate={rate_mbps:.3f} Mbps  "
          f"duration={duration:.0f}s")
    stats = run_phase(
        bts_iface, cpe_iface, bts_flows, cpe_flows,
        profile, profile, rate_mbps, rate_mbps,
        duration, buffer_secs, prio, mode,
        no_warmup=True, warmup_rounds=1, label=f"LAT {rate_mbps:.1f}M",
        blackout_secs=blackout_secs, stats_interval=stats_interval)
    print_phase_result("RFC2544 Latency", f"{frame_size}B @ {rate_mbps:.1f} Mbps",
                       stats, sla)
    return stats


# ============================================================
#  RFC 2544 — Frame loss rate
# ============================================================

def rfc2544_frameloss(bts_iface, cpe_iface, bts_flows, cpe_flows,
                      frame_size, line_mbps, load_pcts,
                      duration, buffer_secs, prio, mode,
                      sla, idle_secs, no_warmup, warmup_rounds, blackout_secs=0.0,
                      stats_interval=0):
    """
    Test frame loss at each load level in load_pcts.
    Mirrors VIAVI RFC 2544 Frame Loss Rate test.
    Returns list of (load_pct, stats).
    """
    max_mbps = wire_rate_mbps(frame_size, line_mbps)
    profile  = [(frame_size, 1)]
    results  = []
    print(f"\n  RFC 2544 FRAME LOSS  frame={frame_size}B  loads={load_pcts}%")

    for i, pct in enumerate(load_pcts):
        if i > 0:
            idle_gap(idle_secs, f"between frame-loss steps ({pct}%)")
        rate = max_mbps * pct / 100.0
        print(f"  Load {pct:3d}%  →  {rate:.3f} Mbps", end='', flush=True)
        stats = run_phase(
            bts_iface, cpe_iface, bts_flows, cpe_flows,
            profile, profile, rate, rate,
            duration, buffer_secs, prio, mode,
            no_warmup=True, warmup_rounds=1, label=f"FL {pct}%",
            blackout_secs=blackout_secs, stats_interval=stats_interval)
        print_phase_result(f"RFC2544 Frame Loss {pct}%", f"{frame_size}B", stats, sla)
        results.append((pct, stats))
    return results


# ============================================================
#  RFC 2544 — Back-to-back (burst)
# ============================================================

def rfc2544_backtobak(bts_iface, cpe_iface, bts_flows, cpe_flows,
                      frame_size, burst_count, buffer_secs, prio, mode,
                      sla, no_warmup, warmup_rounds, blackout_secs=0.0,
                      stats_interval=0):
    """
    Send a burst of burst_count frames at wire rate (max rate).
    Mirrors VIAVI RFC 2544 Back-to-Back test.
    burst duration ≈ burst_count × frame_size × 8 / line_rate
    """
    profile  = [(frame_size, 1)]
    # Approximate duration: at 1 Gbps, 1000 × 1518B ≈ 12 ms — add headroom
    wire_pps = (1e9 / 8.0) / (frame_size + 20)
    dur_secs = max(1.0, (burst_count / wire_pps) * 5)   # 5× headroom
    print(f"\n  RFC 2544 BACK-TO-BACK  frame={frame_size}B  "
          f"burst={burst_count} frames  wire-rate (0 pps = max)")
    stats = run_phase(
        bts_iface, cpe_iface, bts_flows, cpe_flows,
        profile, profile, 0.0, 0.0,   # 0 = max rate
        dur_secs, buffer_secs, prio, mode,
        no_warmup=True, warmup_rounds=1, label="B2B",
        blackout_secs=blackout_secs, stats_interval=stats_interval)
    print_phase_result("RFC2544 Back-to-Back", f"{frame_size}B burst×{burst_count}",
                       stats, sla)
    return stats


# ============================================================
#  ITU-T Y.1564 — CIR step   ← KEY VIAVI FEATURE
# ============================================================

def y1564_cir_step(bts_iface, cpe_iface, bts_flows, cpe_flows,
                   cir_mbps, profile, trial_secs, buffer_secs,
                   prio, mode, sla, no_warmup, warmup_rounds, blackout_secs=0.0,
                   stats_interval=0):
    """
    Run at CIR for trial_secs and verify loss < threshold.
    Mirrors VIAVI Y.1564 service configuration test (CIR step).
    """
    print(f"\n  Y.1564 CIR STEP  CIR={cir_mbps:.1f} Mbps  duration={trial_secs:.0f}s")
    stats = run_phase(
        bts_iface, cpe_iface, bts_flows, cpe_flows,
        profile, profile, cir_mbps, cir_mbps,
        trial_secs, buffer_secs, prio, mode,
        no_warmup=True, warmup_rounds=1, label=f"CIR {cir_mbps:.1f}M",
        stats_interval=stats_interval,
        blackout_secs=blackout_secs)
    print_phase_result("Y.1564 CIR Step", f"{cir_mbps:.1f} Mbps", stats, sla)
    return stats


# ============================================================
#  ITU-T Y.1564 — EIR step
# ============================================================

def y1564_eir_step(bts_iface, cpe_iface, bts_flows, cpe_flows,
                   cir_mbps, eir_mbps, profile, trial_secs, buffer_secs,
                   prio, mode, sla, idle_secs, no_warmup, warmup_rounds,
                   blackout_secs=0.0, stats_interval=0):
    """
    Run at CIR + EIR, verify that CIR traffic is delivered and EIR may be dropped.
    Simplified: run at CIR+EIR rate; VIAVI marks PASS if loss ≤ EIR fraction.
    """
    rate = cir_mbps + eir_mbps
    print(f"\n  Y.1564 EIR STEP  rate={rate:.1f} Mbps (CIR {cir_mbps}+EIR {eir_mbps})")
    # EIR traffic may legitimately be dropped — relax loss threshold for this step
    eir_sla = SLA(max_lat_ms=sla.max_lat_ms,
                  max_loss_pct=(eir_mbps / rate * 100 + sla.max_loss_pct),
                  max_jitter_ms=sla.max_jitter_ms)
    stats = run_phase(
        bts_iface, cpe_iface, bts_flows, cpe_flows,
        profile, profile, rate, rate,
        trial_secs, buffer_secs, prio, mode,
        no_warmup=True, warmup_rounds=1, label=f"EIR {rate:.1f}M",
        blackout_secs=blackout_secs, stats_interval=stats_interval)
    print_phase_result("Y.1564 EIR Step", f"{rate:.1f} Mbps (EIR allowed drop)",
                       stats, eir_sla)
    return stats


# ============================================================
#  Ramp mode runner  (same logic as base script, + SLA/blackout)
# ============================================================

def run_ramp(bts_iface, cpe_iface, bts_flows, cpe_flows,
             ramp_dl_mbps, ramp_ul_mbps,
             frame_profile, duration, buffer_secs,
             idle_secs, prio, mode, sla, blackout_secs,
             no_warmup, warmup_rounds, stats_interval=0):
    """
    Ramp test: step N uses bts_flows[:N] / cpe_flows[:N] at
    N × ramp_dl_mbps downlink and N × ramp_ul_mbps uplink.

    Identical flow-scaling logic to the base mac_vlan_traffic_test_mf.py,
    extended with idle_secs between steps and SLA / blackout verdict per step.

    Returns list of (n_flows, stats, passed, failures) for every step.
    """
    max_n   = min(len(bts_flows), len(cpe_flows))
    results = []

    # Graceful Ctrl-C: finish the current step, then stop the loop
    _abort = [False]
    def _sigint(sig, frame):
        if not _abort[0]:
            _abort[0] = True
            print("\n[WARN] Ramp test interrupted — finishing current step then stopping.")
    old_handler = signal.signal(signal.SIGINT, _sigint)

    w_avg_profile = avg_frame_size(frame_profile)

    for n in range(1, max_n + 1):
        if _abort[0]:
            print(f"[INFO] Ramp aborted after {n-1}/{max_n} step(s).")
            break

        step_dl = ramp_dl_mbps * n
        step_ul = ramp_ul_mbps * n

        print(f"\n{'━'*76}")
        print(f"  RAMP STEP {n}/{max_n}  —  {n} flow pair(s)  "
              f"DL {step_dl:.1f} Mbps / UL {step_ul:.1f} Mbps  "
              f"(= {n} × {ramp_dl_mbps:.1f}/{ramp_ul_mbps:.1f} Mbps per pair)")
        print(f"{'━'*76}")

        b_flows = bts_flows[:n]
        c_flows = cpe_flows[:n]

        # Determine per-direction rates based on mode
        dl_mbps = step_dl if mode in ('downlink', 'bidir') else 0.0
        ul_mbps = step_ul if mode in ('uplink',   'bidir') else 0.0

        try:
            stats = run_phase(
                bts_iface, cpe_iface,
                b_flows, c_flows,
                frame_profile, frame_profile,
                dl_mbps, ul_mbps,
                duration, buffer_secs, prio, mode,
                no_warmup=(no_warmup or n > 1),   # warmup only on first step
                warmup_rounds=warmup_rounds,
                label=f"RAMP {n}/{max_n}",
                blackout_secs=blackout_secs,
                stats_interval=stats_interval,
            )
        except (RuntimeError, OSError) as exc:
            print(f"\n[ERROR] Ramp step {n} failed: {exc} — skipping.")
            results.append((n, None, False, [str(exc)]))
            if n < max_n and not _abort[0]:
                idle_gap(idle_secs, f"recovery before step {n+1}")
            continue

        passed, failures = sla.check(stats)
        print_phase_result(f"Ramp step {n}/{max_n}",
                           f"{n} pair(s)  DL {step_dl:.1f}M UL {step_ul:.1f}M",
                           stats, sla)
        results.append((n, stats, passed, failures))

        if n < max_n and not _abort[0]:
            idle_gap(idle_secs, f"between ramp steps ({n} → {n+1} flow pairs)")

    signal.signal(signal.SIGINT, old_handler)
    return results


def print_ramp_summary(results, ramp_dl_mbps, ramp_ul_mbps, sla):
    """
    Compact one-line-per-step table — mirrors base script's print_ramp_summary()
    extended with max-lat, jitter, blackout, and PASS/FAIL verdict.

    results: list of (n_flows, stats, passed, failures)
    """
    W = 130
    print(f"\n{'═'*W}")
    print(f"  RAMP TEST SUMMARY  "
          f"({ramp_dl_mbps:.0f} Mbps DL / {ramp_ul_mbps:.0f} Mbps UL per flow pair  "
          f"— step N total = N × target)  "
          f"SLA: lat≤{sla.max_lat_ms}ms  loss≤{sla.max_loss_pct:.3f}%  "
          f"jitter≤{sla.max_jitter_ms}ms"
          + (f"  blackout<{sla.max_blackout_secs:.1f}s" if sla.max_blackout_secs > 0 else ""))
    print(f"{'═'*W}")
    print(f"  {'STEP':>4}  {'FLOWS':>5}  "
          f"{'DL Mbps':>9}  {'UL Mbps':>9}  "
          f"{'LOSS%':>7}  {'MAX-LAT':>9}  {'JITTER':>9}  "
          f"{'BLKOUT':>8}  {'RESULT':>10}")
    print(f"{'─'*W}")

    n_pass = 0
    for step, (n, stats, passed, failures) in enumerate(results, 1):
        if stats is None:
            print(f"  {step:>4}  {n:>5}  {'ERROR':>9}  {'—':>9}  "
                  f"{'—':>7}  {'—':>9}  {'—':>9}  {'—':>8}  {'  ✘ ERROR':>10}")
            continue

        tx_mb  = stats.get('tx_mbps', 0.0)
        rx_mb  = stats.get('rx_mbps', 0.0)
        loss   = stats.get('loss_pct', 0.0)
        mlat   = stats.get('lat_max_ms', 0.0)
        jit    = stats.get('lat_jitter_ms', 0.0)
        bo_max = stats.get('blackout_max_secs', 0.0)
        bo_cnt = stats.get('blackout_count', 0)
        res    = "  ✔ PASS" if passed else "  ✘ FAIL"
        bo_str = f"{bo_max:.1f}s×{bo_cnt}" if bo_cnt > 0 else "none"
        if passed:
            n_pass += 1
        print(f"  {step:>4}  {n:>5}  "
              f"{tx_mb:>9.2f}  {rx_mb:>9.2f}  "
              f"{loss:>6.3f}%  {mlat:>8.3f}ms  {jit:>8.3f}ms  "
              f"{bo_str:>8}  {res:>10}")

    n_fail = len(results) - n_pass
    overall = "PASS" if n_fail == 0 else "FAIL"
    print(f"{'─'*W}")
    print(f"  Overall: {n_pass}/{len(results)} PASS  —  {n_fail} FAIL  →  {overall}")
    print(f"{'═'*W}\n")


# ============================================================
#  Summary table
# ============================================================

def print_viavi_summary(all_results):
    """
    Print a VIAVI-style compact PASS/FAIL result table.
    all_results: list of (phase_label, frame_label, stats, passed, failures)
    """
    W = 110
    print(f"\n{'═'*W}")
    print(f"  VIAVI-EQUIVALENT TEST RESULT SUMMARY")
    print(f"{'═'*W}")
    print(f"  {'#':>3}  {'PHASE':<30}  {'FRAME/RATE':<18}  "
          f"{'TX Mbps':>8}  {'LOSS%':>7}  {'MAX-LAT':>9}  {'JITTER':>9}  "
          f"{'RESULT':>10}")
    print(f"{'─'*W}")
    for i, (phase, frame, stats, passed, failures) in enumerate(all_results, 1):
        tx_mb   = stats.get('tx_mbps', 0.0)
        loss    = stats.get('loss_pct', 0.0)
        max_lat = stats.get('lat_max_ms', 0.0)
        jitter  = stats.get('lat_jitter_ms', 0.0)
        result  = "PASS" if passed else "FAIL"
        r_str   = f"  ✔ {result}" if passed else f"  ✘ {result}"
        print(f"  {i:>3}  {phase:<30}  {frame:<18}  "
              f"{tx_mb:>8.2f}  {loss:>6.3f}%  {max_lat:>8.3f}ms  "
              f"{jitter:>8.3f}ms  {r_str}")
    n_pass = sum(1 for *_, p, _ in all_results if p)
    n_fail = len(all_results) - n_pass
    print(f"{'─'*W}")
    overall = "PASS" if n_fail == 0 else "FAIL"
    print(f"  Overall: {n_pass}/{len(all_results)} PASS  —  "
          f"{n_fail} FAIL  →  {overall}")
    print(f"{'═'*W}\n")


# ============================================================
#  Result export — Excel (.xlsx) + Text (.txt), named by rate-mbps
# ============================================================

def _results_filename_base(args, rate_mbps, ts):
    """
    Build a filename base stamped with the run's timestamp and the
    configured --rate-mbps value, e.g. '20260908-143012_rate-mbps-100'.
    Falls back to the effective rate_mbps (rounded) when --rate-mbps
    wasn't explicitly given on the command line.
    """
    if args.rate_mbps is not None:
        tag = f"{args.rate_mbps:g}"
    else:
        tag = f"{rate_mbps:.1f}-auto"
    return f"{ts}_rate-mbps-{tag}"


def export_results(all_results, args, rate_mbps):
    """
    Write all_results (same data shown in print_viavi_summary) to:
      <output-dir>/<timestamp>_rate-mbps-<value>.xlsx
      <output-dir>/<timestamp>_rate-mbps-<value>.txt
    """
    if getattr(args, "no_export", False):
        return
    if not all_results:
        print("  [export] No results collected — skipping file export.")
        return

    out_dir = args.output_dir or "."
    os.makedirs(out_dir, exist_ok=True)
    ts        = time.strftime("%Y%m%d-%H%M%S")
    base      = _results_filename_base(args, rate_mbps, ts)
    xlsx_path = os.path.join(out_dir, base + ".xlsx")
    txt_path  = os.path.join(out_dir, base + ".txt")

    headers = ["#", "Phase", "Frame/Rate", "TX Mbps", "RX Mbps", "Loss %",
               "Max Lat (ms)", "Avg Lat (ms)", "Jitter (ms)", "P99 Lat (ms)",
               "Blackout Count", "Blackout Max (s)", "Result", "Failures"]

    rows = []
    for i, (phase, frame, stats, passed, failures) in enumerate(all_results, 1):
        rows.append([
            i, phase, frame,
            round(stats.get('tx_mbps', 0.0), 3),
            round(stats.get('rx_mbps', 0.0), 3),
            round(stats.get('loss_pct', 0.0), 4),
            round(stats.get('lat_max_ms', 0.0), 3),
            round(stats.get('lat_avg_ms', 0.0), 3),
            round(stats.get('lat_jitter_ms', 0.0), 3),
            round(stats.get('lat_p99_ms', 0.0), 3),
            stats.get('blackout_count', 0),
            round(stats.get('blackout_max_secs', 0.0), 2),
            "PASS" if passed else "FAIL",
            "; ".join(failures) if failures else "",
        ])

    n_pass = sum(1 for r in rows if r[-2] == "PASS")
    n_fail = len(rows) - n_pass
    rate_label = (f"{args.rate_mbps:g}" if args.rate_mbps is not None
                  else f"{rate_mbps:.1f} (auto)")

    # ── Per-interval samples (from --stats-interval), if any ────────────
    interval_headers = ["#", "Phase", "Frame/Rate", "T+ (s)", "Dir",
                         "TX pps", "TX Mbps", "RX pps", "RX Mbps",
                         "Lat avg (ms)", "Lat max (ms)", "Loss %"]
    interval_rows = []
    for i, (phase, frame, stats, passed, failures) in enumerate(all_results, 1):
        for sample in stats.get('intervals', []):
            elapsed = sample.get('elapsed', 0.0)
            for tag, key in [("DL", "dl"), ("UL", "ul")]:
                v = sample.get(key)
                if not v:
                    continue
                interval_rows.append([
                    i, phase, frame, round(elapsed, 1), tag,
                    round(v.get('tx_pps', 0.0), 1),
                    round(v.get('tx_mbps', 0.0), 3),
                    round(v.get('rx_pps', 0.0), 1),
                    round(v.get('rx_mbps', 0.0), 3),
                    round(v.get('lat_avg_ms', 0.0), 3),
                    round(v.get('lat_max_ms', 0.0), 3),
                    round(v.get('loss_pct', 0.0), 4),
                ])

    # ── Text file ──────────────────────────────────────────────────────
    try:
        col_w = [4, 22, 18, 9, 9, 8, 12, 12, 11, 11, 9, 12, 7]
        with open(txt_path, "w") as f:
            f.write("VIAVI-EQUIVALENT TEST RESULT SUMMARY\n")
            f.write(f"Generated  : {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
            f.write(f"Test mode  : {args.test.upper()}\n")
            f.write(f"Rate-Mbps  : {rate_label}\n")
            f.write("=" * 140 + "\n")
            f.write("  ".join(h.ljust(w) for h, w in zip(headers[:-1], col_w))
                     + "  Failures\n")
            f.write("-" * 140 + "\n")
            for r in rows:
                f.write("  ".join(str(v).ljust(w) for v, w in zip(r[:-1], col_w))
                         + "  " + r[-1] + "\n")
            f.write("-" * 140 + "\n")
            overall = "PASS" if n_fail == 0 else "FAIL"
            f.write(f"Overall: {n_pass}/{len(rows)} PASS  -  {n_fail} FAIL  ->  {overall}\n")

            if interval_rows:
                icol_w = [4, 22, 18, 8, 4, 9, 9, 9, 9, 12, 12]
                f.write("\n\nSTATS-INTERVAL LOG (all samples, every --stats-interval seconds)\n")
                f.write("=" * 140 + "\n")
                f.write("  ".join(h.ljust(w) for h, w in
                                   zip(interval_headers[:-1], icol_w))
                         + "  Loss %\n")
                f.write("-" * 140 + "\n")
                for r in interval_rows:
                    f.write("  ".join(str(v).ljust(w) for v, w in
                                       zip(r[:-1], icol_w))
                             + "  " + str(r[-1]) + "\n")
                f.write("-" * 140 + "\n")
                f.write(f"Total interval samples: {len(interval_rows)}\n")
        print(f"  [export] Text results  -> {txt_path}")
    except OSError as e:
        print(f"  [export] WARNING: could not write text file: {e}")

    # ── Excel file ─────────────────────────────────────────────────────
    if not HAVE_OPENPYXL:
        print("  [export] WARNING: openpyxl not installed - skipping .xlsx export. "
              "Run:  pip install openpyxl")
        return

    try:
        wb = Workbook()
        ws = wb.active
        ws.title = "Results"
        ws.append(headers)
        for cell in ws[1]:
            cell.font = Font(bold=True)
            cell.fill = PatternFill("solid", fgColor="DDDDDD")
            cell.alignment = Alignment(horizontal="center")
        for r in rows:
            ws.append(r)

        result_col = headers.index("Result") + 1
        for row_idx in range(2, ws.max_row + 1):
            cell = ws.cell(row=row_idx, column=result_col)
            if cell.value == "PASS":
                cell.fill = PatternFill("solid", fgColor="C6EFCE")
                cell.font = Font(color="006100", bold=True)
            else:
                cell.fill = PatternFill("solid", fgColor="FFC7CE")
                cell.font = Font(color="9C0006", bold=True)

        for col_idx, header in enumerate(headers, 1):
            max_len = max([len(str(header))] +
                          [len(str(row[col_idx - 1])) for row in rows]) if rows else len(header)
            ws.column_dimensions[get_column_letter(col_idx)].width = max_len + 2
        ws.freeze_panes = "A2"

        ws2 = wb.create_sheet("Summary")
        ws2.append(["Test mode", args.test.upper()])
        ws2.append(["Rate-Mbps (configured)", rate_label])
        ws2.append(["Generated", time.strftime('%Y-%m-%d %H:%M:%S')])
        ws2.append(["Total phases", len(rows)])
        ws2.append(["Pass", n_pass])
        ws2.append(["Fail", n_fail])
        ws2.append(["Overall", "PASS" if n_fail == 0 else "FAIL"])
        ws2.append(["Interval samples", len(interval_rows)])
        for cell in ws2["A"]:
            cell.font = Font(bold=True)
        ws2.column_dimensions["A"].width = 26
        ws2.column_dimensions["B"].width = 20

        if interval_rows:
            ws3 = wb.create_sheet("Intervals")
            ws3.append(interval_headers)
            for cell in ws3[1]:
                cell.font = Font(bold=True)
                cell.fill = PatternFill("solid", fgColor="DDDDDD")
                cell.alignment = Alignment(horizontal="center")
            for r in interval_rows:
                ws3.append(r)
            for col_idx, header in enumerate(interval_headers, 1):
                max_len = max([len(str(header))] +
                              [len(str(row[col_idx - 1])) for row in interval_rows])
                ws3.column_dimensions[get_column_letter(col_idx)].width = max_len + 2
            ws3.freeze_panes = "A2"

        wb.save(xlsx_path)
        print(f"  [export] Excel results -> {xlsx_path}")
    except Exception as e:
        print(f"  [export] WARNING: could not write Excel file: {e}")


# ============================================================
#  CLI
# ============================================================

def parse_args():
    p = argparse.ArgumentParser(
        description=(
            "VIAVI CSC-ETHTR-P3P-618151 compatible MAC/VLAN P2P traffic test.\n"
            "Supports RFC 2544, Y.1564, fixed frame size, and IMIX modes.\n"
            "Adds idle gap periods between phases, and PASS/FAIL SLA verdict logic."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  # RFC 2544 suite — all standard frame sizes, 30s trials\n"
            "  sudo python3 viavi_p2p_traffic_test.py --test rfc2544 --idle-secs 5 "
            "--max-lat-ms 20\n\n"
            "  # Y.1564 service activation at 80 Mbps CIR\n"
            "  sudo python3 viavi_p2p_traffic_test.py --test y1564 --cir-mbps 80 "
            "--max-loss-pct 0.001\n\n"
            "  # Fixed 1518B frame, 200 Mbps, 60s, FAIL if lat > 15ms\n"
            "  sudo python3 viavi_p2p_traffic_test.py --test fixed "
            "--frame-sizes 1518 --rate-mbps 200 --max-lat-ms 15 --duration 60\n\n"
            "  # IMIX 150 Mbps bidir\n"
            "  sudo python3 viavi_p2p_traffic_test.py --test imix --rate-mbps 150\n"
        )
    )

    # ── Interface ──────────────────────────────────────────────────────────
    p.add_argument("--bts", default=None, metavar="IFACE",
                   help=f"BTS-side NIC  [{BTS_IFACE}]")
    p.add_argument("--cpe", default=None, metavar="IFACE",
                   help=f"CPE-side NIC  [{CPE_IFACE}]")
    p.add_argument("--list-ifaces", action="store_true",
                   help="Print available interfaces and exit")

    # ── Test mode ──────────────────────────────────────────────────────────
    p.add_argument("--test", choices=["rfc2544", "y1564", "fixed", "imix"],
                   default="imix",
                   help="Test mode  [imix]")
    p.add_argument("--mode", choices=["bidir", "downlink", "uplink"],
                   default="bidir",
                   help="Traffic direction  [bidir]")

    # ── Frame sizes ────────────────────────────────────────────────────────
    p.add_argument("--frame-sizes",
                   default=",".join(str(s) for s in RFC2544_FRAME_SIZES),
                   metavar="B[,B…]",
                   help=f"Frame size(s) for fixed/rfc2544 sweep  "
                        f"[{','.join(str(s) for s in RFC2544_FRAME_SIZES)}]")

    # ── Rates ──────────────────────────────────────────────────────────────
    g = p.add_mutually_exclusive_group()
    g.add_argument("--rate-mbps", default=None, type=float, metavar="MBPS",
                   help="TX rate for both directions (Mbps)  [1000 pps equivalent]")
    g.add_argument("--rate-pps",  default=None, type=float, metavar="PPS",
                   help="TX rate for both directions (pps)   [1000]")
    p.add_argument("--line-mbps", default=1000.0, type=float, metavar="MBPS",
                   help="Link line rate for wire-rate calculations  [1000]")

    # ── Timing ────────────────────────────────────────────────────────────
    p.add_argument("--duration", default=100.0, type=float, metavar="SECS",
                   help="Duration per phase / trial (s)  [30]")
    p.add_argument("--buffer",   default=3.0,  type=float, metavar="SECS",
                   help="Post-TX drain buffer (s)  [3]")

    # ── Idle gap between phases  ← KEY VIAVI PARAMETER ───────────────────
    p.add_argument("--idle-secs", default=5.0, type=float, metavar="SECS",
                   help="Silence gap between test phases (s)  [5]  "
                        "Matches VIAVI inter-test gap setting")

    # ── SLA / verdict thresholds  ← KEY VIAVI PARAMETERS ─────────────────
    p.add_argument("--max-lat-ms", default=50.0, type=float, metavar="MS",
                   help="SLA: max one-way latency (ms)  [50]  FAIL if exceeded")
    p.add_argument("--max-loss-pct", default=0.0, type=float, metavar="PCT",
                   help="SLA: max frame loss %%  [0.0]  FAIL if exceeded")
    p.add_argument("--max-jitter-ms", default=10.0, type=float, metavar="MS",
                   help="SLA: max jitter (ms)  [10.0]  FAIL if exceeded")

    # ── Traffic blackout detection ─────────────────────────────────────────
    p.add_argument("--stats-interval", default=0, type=int, metavar="SECS",
                   help="Print live stats every N seconds while TX is running "
                        "(0 = disabled, shows only final result per phase)  [0]")
    p.add_argument("--blackout-secs", default=0.0, type=float, metavar="SECS",
                   help="FAIL if RX sees no packets for this many consecutive "
                        "seconds during a phase (0 = disabled)  [0]  "
                        "Catches link drops / DUT forwarding outages mid-test")

    # ── RFC 2544 specific ──────────────────────────────────────────────────
    p.add_argument("--tp-res-mbps", default=1.0, type=float, metavar="MBPS",
                   help="RFC 2544 throughput binary-search resolution (Mbps)  [1.0]")
    p.add_argument("--tp-trial-secs", default=60.0, type=float, metavar="SECS",
                   help="RFC 2544 throughput trial duration per step (s)  [60]")
    p.add_argument("--frameloss-loads", default="10,50,100", metavar="PCT[,PCT…]",
                   help="RFC 2544 frame loss load levels (%%)  [10,50,100]")
    p.add_argument("--burst-count", default=1000, type=int, metavar="N",
                   help="RFC 2544 back-to-back frames per burst  [1000]")

    # ── Y.1564 specific ───────────────────────────────────────────────────
    p.add_argument("--cir-mbps", default=50.0, type=float, metavar="MBPS",
                   help="Y.1564 committed information rate (Mbps)  [50]")
    p.add_argument("--eir-mbps", default=0.0,  type=float, metavar="MBPS",
                   help="Y.1564 excess information rate (Mbps)  [0]")

    # ── Ramp mode  (same as base script + SLA/blackout per step) ─────────
    p.add_argument("--ramp", action="store_true",
                   help="Ramp test: run 1 flow pair, then 2, … up to all pairs "
                        "(or --sta-count). Each step N uses N × per-pair rate. "
                        "Idle gap and SLA/blackout verdict applied per step.")
    p.add_argument("--ramp-dl-mbps", default=40.0, type=float, metavar="MBPS",
                   help="Per-pair downlink rate for each ramp step  [40 Mbps]. "
                        "Step N total DL = N × this value.")
    p.add_argument("--ramp-ul-mbps", default=10.0, type=float, metavar="MBPS",
                   help="Per-pair uplink rate for each ramp step  [10 Mbps]. "
                        "Step N total UL = N × this value.")

    # ── MAC / warmup ──────────────────────────────────────────────────────
    p.add_argument("--no-warmup",     action="store_true",
                   help="Skip MAC table warm-up")
    p.add_argument("--warmup-rounds", default=3, type=int, metavar="N",
                   help="Max warm-up rounds  [3]")
    p.add_argument("--sta-count",     default=None, type=int, metavar="N",
                   help="Use first N BTS/CPE flow pairs from MAC_VLAN_TABLE")
    p.add_argument("--prio",          default=0, type=int,
                   help="802.1p priority  [0]")

    # ── Result export ──────────────────────────────────────────────────
    p.add_argument("--output-dir", default=".", metavar="DIR",
                   help="Directory to write result files into  [.]")
    p.add_argument("--no-export", action="store_true",
                   help="Skip writing the .xlsx / .txt result files")

    return p.parse_args()


# ============================================================
#  Main
# ============================================================

def main():
    args = parse_args()

    if args.list_ifaces:
        for i in get_if_list(): print(f"  {i}")
        sys.exit(0)

    bts_iface = args.bts or BTS_IFACE
    cpe_iface = args.cpe or CPE_IFACE
    mode      = args.mode

    # ── Flows ──────────────────────────────────────────────────────────────
    bts_flows = [(s,d,v) for dir_,s,d,v in MAC_VLAN_TABLE if dir_=="BTS"]
    cpe_flows = [(s,d,v) for dir_,s,d,v in MAC_VLAN_TABLE if dir_=="CPE"]
    if not bts_flows or not cpe_flows:
        sys.exit("MAC_VLAN_TABLE needs both BTS and CPE entries.")

    if args.sta_count is not None:
        n = min(args.sta_count, len(bts_flows), len(cpe_flows))
        bts_flows = bts_flows[:n]; cpe_flows = cpe_flows[:n]

    n_pairs = min(len(bts_flows), len(cpe_flows))

    # ── SLA object ─────────────────────────────────────────────────────────
    sla = SLA(max_lat_ms        = args.max_lat_ms,
              max_loss_pct      = args.max_loss_pct,
              max_jitter_ms     = args.max_jitter_ms,
              max_blackout_secs = args.blackout_secs)

    # ── Frame sizes ────────────────────────────────────────────────────────
    try:
        frame_sizes = [int(x.strip()) for x in args.frame_sizes.split(',')]
    except ValueError:
        sys.exit(f"Error: --frame-sizes must be comma-separated integers")

    # ── Rate ───────────────────────────────────────────────────────────────
    w_avg_imix = avg_frame_size(DEFAULT_IMIX)
    if args.rate_mbps is not None:
        rate_mbps = args.rate_mbps
    elif args.rate_pps is not None:
        rate_mbps = (args.rate_pps * w_avg_imix * 8) / 1e6
    else:
        rate_mbps = (1000.0 * w_avg_imix * 8) / 1e6   # 1000 pps default

    frameloss_loads = [int(x) for x in args.frameloss_loads.split(',')]

    print("=" * 76)
    print(f"  VIAVI CSC-ETHTR-P3P-618151 Compatible Test")
    print(f"  Test mode      : {args.test.upper()}")
    print(f"  Direction      : {mode}")
    print(f"  BTS iface      : {bts_iface}   CPE iface : {cpe_iface}")
    print(f"  Flow pairs     : {n_pairs}")
    print(f"  Frame sizes    : {frame_sizes}")
    print(f"  Idle gap       : {args.idle_secs:.0f}s between phases")
    bo_str = (f"{args.blackout_secs:.1f}s" if args.blackout_secs > 0 else "disabled")
    print(f"  SLA thresholds : max-lat {args.max_lat_ms} ms  |  "
          f"max-loss {args.max_loss_pct:.3f}%  |  "
          f"max-jitter {args.max_jitter_ms} ms  |  "
          f"blackout {bo_str}")
    print("=" * 76)

    # ── One-time MAC warmup before any phases ──────────────────────────────
    if not args.no_warmup:
        pre_test_mac_warmup(bts_iface, cpe_iface, bts_flows, cpe_flows,
                            do_bts_to_cpe=(mode in ('downlink','bidir')),
                            max_rounds=args.warmup_rounds)

    all_results = []   # (phase_label, frame_label, stats, passed, failures)

    # ══════════════════════════════════════════════════════════════════════
    #  RAMP MODE  (takes priority over --test when --ramp is set)
    # ══════════════════════════════════════════════════════════════════════
    if args.ramp:
        # Frame profile: fixed if --frame-sizes is a single size with
        # --test fixed, otherwise use IMIX (same as base script default)
        if args.test == "fixed" and len(frame_sizes) == 1:
            ramp_profile = [(frame_sizes[0], 1)]
            profile_desc = f"fixed {frame_sizes[0]}B"
        else:
            ramp_profile = DEFAULT_IMIX
            profile_desc = "IMIX"

        print(f"\n  RAMP MODE  ({profile_desc})")
        print(f"  Steps      : 1 … {min(len(bts_flows), len(cpe_flows))} flow pair(s)")
        print(f"  DL / UL    : {args.ramp_dl_mbps:.1f} Mbps × N  /  "
              f"{args.ramp_ul_mbps:.1f} Mbps × N  per step")
        print(f"  Idle gap   : {args.idle_secs:.0f}s between steps")
        print(f"  SLA        : lat≤{args.max_lat_ms}ms  loss≤{args.max_loss_pct:.3f}%  "
              f"jitter≤{args.max_jitter_ms}ms"
              + (f"  blackout<{args.blackout_secs:.1f}s" if args.blackout_secs > 0 else ""))

        ramp_results = run_ramp(
            bts_iface, cpe_iface,
            bts_flows, cpe_flows,
            args.ramp_dl_mbps, args.ramp_ul_mbps,
            ramp_profile,
            args.duration, args.buffer,
            args.idle_secs, args.prio, mode, sla,
            args.blackout_secs,
            args.no_warmup, args.warmup_rounds,
            stats_interval=args.stats_interval,
        )

        print_ramp_summary(ramp_results, args.ramp_dl_mbps, args.ramp_ul_mbps, sla)

        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        n_pass = sum(1 for _, _, p, _ in ramp_results if p)
        n_fail = len(ramp_results) - n_pass
        print(f"[{ts}] Ramp test complete.  {n_pass} PASS  /  {n_fail} FAIL")
        if n_fail:
            sys.exit(1)
        return

    # ══════════════════════════════════════════════════════════════════════
    #  RFC 2544 MODE
    # ══════════════════════════════════════════════════════════════════════
    if args.test == "rfc2544":
        print(f"\n  RFC 2544 SUITE  "
              f"({len(frame_sizes)} frame size(s)  ×  4 phases each)")
        print(f"  Phases: Throughput → Latency → Frame Loss → Back-to-Back")
        print(f"  Trial duration: {args.tp_trial_secs:.0f}s throughput  "
              f"/ {args.duration:.0f}s latency+frameloss  "
              f"/ {args.idle_secs:.0f}s idle gap\n")

        for fi, fs in enumerate(frame_sizes):
            print(f"\n{'━'*76}")
            print(f"  FRAME SIZE: {fs} B   "
                  f"(wire-rate ≈ {wire_rate_mbps(fs, args.line_mbps):.1f} Mbps)")
            print(f"{'━'*76}")

            # ── 1. Throughput ────────────────────────────────────────────
            tp_mbps, tp_stats = rfc2544_throughput(
                bts_iface, cpe_iface, bts_flows, cpe_flows,
                fs, args.line_mbps, args.tp_res_mbps,
                args.tp_trial_secs, args.buffer, args.prio, mode, sla,
                no_warmup=True, warmup_rounds=1,
                blackout_secs=args.blackout_secs,
                stats_interval=args.stats_interval)

            if tp_stats:
                passed, failures = sla.check(tp_stats)
                all_results.append((f"RFC2544 Throughput", f"{fs}B",
                                    tp_stats, passed, failures))

            idle_gap(args.idle_secs, "before latency phase")

            # ── 2. Latency ───────────────────────────────────────────────
            lat_rate = tp_mbps if tp_mbps > 0 else wire_rate_mbps(fs, args.line_mbps) * 0.5
            lat_stats = rfc2544_latency(
                bts_iface, cpe_iface, bts_flows, cpe_flows,
                fs, lat_rate, args.duration, args.buffer,
                args.prio, mode, sla, no_warmup=True, warmup_rounds=1,
                blackout_secs=args.blackout_secs,
                stats_interval=args.stats_interval)
            passed, failures = sla.check(lat_stats)
            all_results.append((f"RFC2544 Latency", f"{fs}B @ {lat_rate:.1f}M",
                                 lat_stats, passed, failures))

            idle_gap(args.idle_secs, "before frame loss phase")

            # ── 3. Frame loss ────────────────────────────────────────────
            fl_results = rfc2544_frameloss(
                bts_iface, cpe_iface, bts_flows, cpe_flows,
                fs, args.line_mbps, frameloss_loads,
                args.duration, args.buffer, args.prio, mode,
                sla, args.idle_secs, no_warmup=True, warmup_rounds=1,
                blackout_secs=args.blackout_secs,
                stats_interval=args.stats_interval)
            for pct, fl_stats in fl_results:
                passed, failures = sla.check(fl_stats)
                all_results.append((f"RFC2544 FrameLoss {pct}%", f"{fs}B",
                                     fl_stats, passed, failures))

            idle_gap(args.idle_secs, "before back-to-back phase")

            # ── 4. Back-to-back ──────────────────────────────────────────
            b2b_stats = rfc2544_backtobak(
                bts_iface, cpe_iface, bts_flows, cpe_flows,
                fs, args.burst_count, args.buffer, args.prio, mode,
                sla, no_warmup=True, warmup_rounds=1,
                blackout_secs=args.blackout_secs,
                stats_interval=args.stats_interval)
            passed, failures = sla.check(b2b_stats)
            all_results.append((f"RFC2544 BackToBack", f"{fs}B ×{args.burst_count}",
                                  b2b_stats, passed, failures))

            if fi < len(frame_sizes) - 1:
                idle_gap(args.idle_secs, f"between frame sizes ({fs}B → {frame_sizes[fi+1]}B)")

    # ══════════════════════════════════════════════════════════════════════
    #  Y.1564 MODE
    # ══════════════════════════════════════════════════════════════════════
    elif args.test == "y1564":
        profile = DEFAULT_IMIX   # Y.1564 typically uses IMIX or the service frame size

        print(f"\n  Y.1564 SERVICE ACTIVATION TEST")
        print(f"  CIR={args.cir_mbps} Mbps  EIR={args.eir_mbps} Mbps")
        print(f"  CIR trial={args.duration:.0f}s  Performance={args.duration:.0f}s\n")

        # ── Step 1: CIR ramp (per VIAVI — test at 25%, 50%, 75%, 100% CIR) ─
        cir_ramp = [25, 50, 75, 100]
        for i, pct in enumerate(cir_ramp):
            if i > 0:
                idle_gap(args.idle_secs, f"CIR ramp step {pct}%")
            rate = args.cir_mbps * pct / 100.0
            print(f"\n  CIR Ramp {pct}%  →  {rate:.1f} Mbps")
            cir_stats = run_phase(
                bts_iface, cpe_iface, bts_flows, cpe_flows,
                profile, profile, rate, rate,
                args.duration, args.buffer, args.prio, mode,
                no_warmup=True, warmup_rounds=1, label=f"CIR {pct}%",
                blackout_secs=args.blackout_secs,
                stats_interval=args.stats_interval)
            passed, failures = sla.check(cir_stats)
            all_results.append((f"Y.1564 CIR {pct}%", f"{rate:.1f} Mbps",
                                  cir_stats, passed, failures))
            print_phase_result(f"Y.1564 CIR {pct}%", f"{rate:.1f} Mbps",
                                cir_stats, sla)

        # ── Step 2: EIR (optional) ────────────────────────────────────────
        if args.eir_mbps > 0:
            idle_gap(args.idle_secs, "before EIR step")
            eir_stats = y1564_eir_step(
                bts_iface, cpe_iface, bts_flows, cpe_flows,
                args.cir_mbps, args.eir_mbps, profile,
                args.duration, args.buffer, args.prio, mode,
                sla, args.idle_secs, no_warmup=True, warmup_rounds=1,
                blackout_secs=args.blackout_secs,
                stats_interval=args.stats_interval)
            eir_sla = SLA(max_lat_ms=sla.max_lat_ms,
                          max_loss_pct=(args.eir_mbps/(args.cir_mbps+args.eir_mbps)*100
                                        + sla.max_loss_pct),
                          max_jitter_ms=sla.max_jitter_ms)
            passed, failures = eir_sla.check(eir_stats)
            all_results.append((f"Y.1564 EIR", f"{args.cir_mbps+args.eir_mbps:.1f} Mbps",
                                  eir_stats, passed, failures))

        # ── Step 3: Performance test (full CIR, long duration) ────────────
        idle_gap(args.idle_secs, "before performance step")
        perf_dur = max(args.duration, 60.0)   # Y.1564 recommends ≥ 60s
        print(f"\n  Y.1564 PERFORMANCE STEP  CIR={args.cir_mbps} Mbps  {perf_dur:.0f}s")
        perf_stats = run_phase(
            bts_iface, cpe_iface, bts_flows, cpe_flows,
            profile, profile, args.cir_mbps, args.cir_mbps,
            perf_dur, args.buffer, args.prio, mode,
            no_warmup=True, warmup_rounds=1, label=f"PERF {args.cir_mbps:.1f}M",
            blackout_secs=args.blackout_secs,
            stats_interval=args.stats_interval)
        passed, failures = sla.check(perf_stats)
        all_results.append((f"Y.1564 Performance", f"{args.cir_mbps:.1f} Mbps",
                              perf_stats, passed, failures))
        print_phase_result("Y.1564 Performance", f"{args.cir_mbps:.1f} Mbps",
                            perf_stats, sla)

    # ══════════════════════════════════════════════════════════════════════
    #  FIXED FRAME SIZE MODE
    # ══════════════════════════════════════════════════════════════════════
    elif args.test == "fixed":
        print(f"\n  FIXED FRAME SIZE TEST  "
              f"({len(frame_sizes)} size(s)  ×  {args.duration:.0f}s each  "
              f"/  {args.idle_secs:.0f}s idle gap)\n")

        for fi, fs in enumerate(frame_sizes):
            if fi > 0:
                idle_gap(args.idle_secs,
                         f"between frame sizes ({frame_sizes[fi-1]}B → {fs}B)")
            profile = [(fs, 1)]
            w_avg   = avg_frame_size(profile)

            # Determine rate: use --rate-mbps if given, else 90% wire rate
            if args.rate_mbps is not None:
                r_mbps = args.rate_mbps
            else:
                r_mbps = wire_rate_mbps(fs, args.line_mbps) * 0.9

            r_pps = (r_mbps * 1e6) / (fs * 8)
            print(f"\n  Fixed {fs}B  →  {r_mbps:.2f} Mbps  "
                  f"({r_pps:,.0f} pps)")

            stats = run_phase(
                bts_iface, cpe_iface, bts_flows, cpe_flows,
                profile, profile, r_mbps, r_mbps,
                args.duration, args.buffer, args.prio, mode,
                no_warmup=True, warmup_rounds=1, label=f"FIXED {fs}B",
                blackout_secs=args.blackout_secs,
                stats_interval=args.stats_interval)
            passed, failures = sla.check(stats)
            all_results.append((f"Fixed Frame", f"{fs}B @ {r_mbps:.1f}M",
                                  stats, passed, failures))
            print_phase_result("Fixed Frame", f"{fs}B @ {r_mbps:.1f} Mbps",
                                stats, sla)

    # ══════════════════════════════════════════════════════════════════════
    #  IMIX MODE  (same as base script, adds SLA verdict)
    # ══════════════════════════════════════════════════════════════════════
    elif args.test == "imix":
        profile = DEFAULT_IMIX
        w_avg   = avg_frame_size(profile)
        r_mbps  = rate_mbps
        r_pps   = (r_mbps * 1e6) / (w_avg * 8) if r_mbps > 0 else 0.0

        print(f"\n  IMIX CONSTANT BIT RATE  "
              f"{r_mbps:.1f} Mbps  ({r_pps:,.0f} pps)  "
              f"duration={args.duration:.0f}s\n")

        stats = run_phase(
            bts_iface, cpe_iface, bts_flows, cpe_flows,
            profile, profile, r_mbps, r_mbps,
            args.duration, args.buffer, args.prio, mode,
            no_warmup=True, warmup_rounds=1, label=f"IMIX {r_mbps:.1f}M",
            blackout_secs=args.blackout_secs,
            stats_interval=args.stats_interval)
        passed, failures = sla.check(stats)
        all_results.append(("IMIX CBR", f"{r_mbps:.1f} Mbps", stats, passed, failures))
        print_phase_result("IMIX CBR", f"{r_mbps:.1f} Mbps", stats, sla)

    # ── Final summary ──────────────────────────────────────────────────────
    print_viavi_summary(all_results)
    export_results(all_results, args, rate_mbps)

    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    n_pass = sum(1 for *_, p, _ in all_results if p)
    n_fail = len(all_results) - n_pass
    print(f"[{ts}] Test complete.  {n_pass} PASS  /  {n_fail} FAIL")
    if n_fail:
        sys.exit(1)


if __name__ == "__main__":
    main()

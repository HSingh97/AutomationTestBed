"""Lab traffic-shaping cases taken from the bandwidth-profile sheet.

Distance rows are not separate cases: qa-lab-01 has one link. A per-direction
enable switch and invalid-value rules are not in this catalog.
"""

from __future__ import annotations

from dataclasses import dataclass

APPLY_S = 45
TREX_S = 45
BANDWIDTH_S = 70
REBOOT_BOOT_S = 300
REBOOT_LINK_S = 300
REBOOT_S = (REBOOT_BOOT_S * 2) + REBOOT_LINK_S
STABILITY_S = 120

_BW_RANK = {"HT20": 0, "HT40+": 1, "HT80": 2, "HT160": 3}


@dataclass(frozen=True)
class ShapingCase:
    case_id: str
    title: str
    group: str
    bandwidth: str
    dllmt: int
    ullmt: int
    direction: str
    target: str
    mode: str = "hold"
    phases: tuple[tuple[int, int, bool], ...] = ()
    default_on: bool = True
    protocol: str = "udp"
    packet_size: str = "1500"

    @property
    def label(self) -> str:
        width = self.bandwidth.replace("+", "")
        return f"{self.case_id} {self.title} {width}"


def _case(
    case_id: str,
    title: str,
    group: str,
    bandwidth: str,
    dllmt: int,
    ullmt: int,
    direction: str,
    target: str,
    mode: str = "hold",
    phases: tuple[tuple[int, int, bool], ...] = (),
    default_on: bool = True,
    protocol: str = "udp",
    packet_size: str = "1500",
) -> ShapingCase:
    return ShapingCase(
        case_id, title, group, bandwidth, dllmt, ullmt, direction, target,
        mode, phases, default_on, protocol, packet_size,
    )


_PROFILE = "Bandwidth Profile Validation"
_ENABLE = "Enable/Disable Functionality"
_LIVE = "Bandwidth change on running link"
_NEGATIVE = "Negative Tests"
_STABILITY = "Stability"

# Phases are (downlink Mbps, uplink Mbps, shaping enabled).
CASES: tuple[ShapingCase, ...] = (
    _case("TS_01", "DL 4 Mbps", _PROFILE, "HT20", 4, 4, "downlink", "bts"),
    _case("TS_02", "UL 4 Mbps", _PROFILE, "HT20", 4, 4, "uplink", "bts"),
    _case("TS_03", "DL 10 Mbps", _PROFILE, "HT20", 10, 10, "downlink", "bts"),
    _case("TS_04", "UL 10 Mbps", _PROFILE, "HT20", 10, 10, "uplink", "bts"),
    _case("TS_05", "DL 15 Mbps", _PROFILE, "HT20", 15, 15, "downlink", "bts"),
    _case("TS_06", "UL 15 Mbps", _PROFILE, "HT20", 15, 15, "uplink", "bts"),
    _case("TS_07", "DL 20 Mbps", _PROFILE, "HT20", 20, 20, "downlink", "bts"),
    _case("TS_08", "UL 20 Mbps", _PROFILE, "HT40+", 20, 20, "uplink", "bts"),
    _case("TS_09", "DL 30 Mbps", _PROFILE, "HT40+", 30, 30, "downlink", "bts"),
    _case("TS_10", "UL 30 Mbps", _PROFILE, "HT40+", 30, 30, "uplink", "bts"),
    _case("TS_11", "DL 50 Mbps", _PROFILE, "HT20", 50, 50, "downlink", "cpe"),
    _case("TS_12", "UL 50 Mbps", _PROFILE, "HT20", 50, 50, "uplink", "cpe"),
    _case("TS_13", "DL 100 Mbps", _PROFILE, "HT40+", 100, 100, "downlink", "cpe"),
    _case("TS_14", "UL 100 Mbps", _PROFILE, "HT40+", 100, 100, "uplink", "cpe"),
    _case("TS_15", "DL 200 Mbps", _PROFILE, "HT40+", 200, 200, "downlink", "cpe"),
    _case("TS_16", "UL 200 Mbps", _PROFILE, "HT40+", 200, 200, "uplink", "cpe"),
    _case("TS_17", "P2P 50 Mbps", _PROFILE, "HT20", 50, 50, "bidi", "both"),
    _case("TS_19", "P2P 100 Mbps", _PROFILE, "HT40+", 100, 100, "bidi", "both"),
    _case("TS_21", "Enable DL 50", _ENABLE, "HT20", 50, 50, "downlink", "bts"),
    _case("TS_22", "Enable UL 25", _ENABLE, "HT20", 25, 25, "uplink", "bts"),
    _case("TS_23", "Enable DL 50", _ENABLE, "HT20", 50, 50, "downlink", "cpe"),
    _case("TS_24", "Enable UL 25", _ENABLE, "HT20", 25, 25, "uplink", "cpe"),
    _case("TS_25", "Disable DL 50", _ENABLE, "HT20", 50, 50, "downlink", "bts", "release"),
    _case("TS_26", "Disable UL 25", _ENABLE, "HT20", 25, 25, "uplink", "bts", "release"),
    _case("TS_27", "Disable DL 50", _ENABLE, "HT20", 50, 50, "downlink", "cpe", "release"),
    _case("TS_28", "Disable UL 25", _ENABLE, "HT20", 25, 25, "uplink", "cpe", "release"),
    _case("TS_29", "Disable both", _ENABLE, "HT20", 50, 25, "bidi", "both", "release"),
    _case("TS_31", "Raise DL 20 to 50", _LIVE, "HT20", 20, 50, "downlink", "bts", "live", ((20, 50, True), (50, 50, True))),
    _case("TS_32", "Lower DL 100 to 30", _LIVE, "HT20", 100, 100, "downlink", "bts", "live", ((100, 100, True), (30, 30, True))),
    _case("TS_33", "Raise UL 10 to 50", _LIVE, "HT20", 10, 10, "uplink", "bts", "live", ((10, 10, True), (50, 50, True))),
    _case("TS_34", "Lower UL 100 to 20", _LIVE, "HT20", 100, 100, "uplink", "bts", "live", ((100, 100, True), (20, 20, True))),
    _case("TS_35", "DL 30 to 50 to 100", _LIVE, "HT20", 30, 30, "downlink", "cpe", "live", ((30, 30, True), (50, 50, True), (100, 100, True))),
    _case("TS_36", "UL 20 to 50 to 100", _LIVE, "HT20", 20, 20, "uplink", "cpe", "live", ((20, 20, True), (50, 50, True), (100, 100, True))),
    _case("TS_37", "DL/UL 50/25 to 100/50", _LIVE, "HT20", 50, 25, "bidi", "both", "live", ((50, 25, True), (100, 50, True))),
    _case("TS_38", "Change while idle", _LIVE, "HT20", 50, 25, "bidi", "both", "idle", ((20, 20, True), (50, 25, True))),
    _case("TS_39", "20 to 50 to 100 to 30", _LIVE, "HT20", 20, 20, "bidi", "both", "live", ((20, 20, True), (50, 50, True), (100, 100, True), (30, 30, True))),
    _case("TS_40", "Disable and enable live", _LIVE, "HT20", 50, 25, "bidi", "both", "live", ((50, 25, True), (50, 25, False), (50, 25, True))),
    _case("TS_42", "Persist after reboot", _NEGATIVE, "HT20", 50, 50, "bidi", "both", "reboot"),
    _case("TS_43", "Recover after cap change", _LIVE, "HT20", 50, 50, "bidi", "both", "live", ((50, 50, True), (30, 30, True))),
    _case("TS_44", "iMix TCP 100", _STABILITY, "HT40+", 100, 100, "bidi", "both", "stability", default_on=False, protocol="tcp", packet_size="imix"),
    _case("TS_45", "TCP 1500 100", _STABILITY, "HT40+", 100, 100, "bidi", "both", "stability", default_on=False, protocol="tcp", packet_size="1500"),
    _case("TS_46", "TCP 9000 100", _STABILITY, "HT40+", 100, 100, "bidi", "both", "stability", default_on=False, protocol="tcp", packet_size="9000"),
    _case("TS_47", "iMix UDP 100", _STABILITY, "HT40+", 100, 100, "bidi", "both", "stability", default_on=False, protocol="udp", packet_size="imix"),
    _case("TS_48", "UDP 1500 100", _STABILITY, "HT40+", 100, 100, "bidi", "both", "stability", default_on=False, protocol="udp", packet_size="1500"),
    _case("TS_49", "UDP 9000 100", _STABILITY, "HT40+", 100, 100, "bidi", "both", "stability", default_on=False, protocol="udp", packet_size="9000"),
)

SKIPPED: dict[str, str] = {
    "TS_18": "Same 50 Mbps lab link as TS_17; 3–7 km cannot be set",
    "TS_20": "Same 100 Mbps lab link as TS_19; 3–7 km cannot be set",
    "TS_30": "Shaping is one switch, not a separate downlink and uplink enable",
    "TS_41": "No product rule for negative, blank, zero, or over-max values",
}


def resolve_cases(raw: str) -> list[ShapingCase]:
    text = str(raw or "").strip()
    if not text:
        return []
    if text.lower() == "all":
        return list(CASES)
    if text.lower() in {"lab", "default"}:
        return [case for case in CASES if case.default_on]
    wanted = [item.strip().upper() for item in text.split(",") if item.strip()]
    known = {case.case_id: case for case in CASES}
    missing = [item for item in wanted if item not in known]
    if missing:
        known_ids = ", ".join(case.case_id for case in CASES)
        raise ValueError(f"Unknown shaping case: {', '.join(missing)}. Known: {known_ids}")
    picked = set(wanted)
    return [case for case in CASES if case.case_id in picked]


def ordered_cases(cases: list[ShapingCase]) -> list[ShapingCase]:
    """HT20, then wider channels. Reboot cases run after every other case."""
    indexed = list(enumerate(cases))
    indexed.sort(
        key=lambda item: (
            1 if item[1].mode == "reboot" else 0,
            _BW_RANK.get(item[1].bandwidth, 9),
            item[0],
        )
    )
    return [case for _, case in indexed]


def live_phase_s(seconds_each: int) -> int:
    return max(int(seconds_each), 1)


def case_seconds(case: ShapingCase, seconds_each: int, stability_s: int = STABILITY_S) -> int:
    """Radio apply, TRex setup, and traffic. Excludes the channel-width change."""
    each = max(int(seconds_each), 1)
    if case.mode == "stability":
        traffic_runs = 1
        applies = 1
        duration = max(int(stability_s), 1)
    elif case.mode == "live":
        traffic_runs = 1
        applies = 1
        duration = live_phase_s(each) * max(len(case.phases), 1)
    elif case.mode == "release":
        traffic_runs = 2
        applies = 2
        duration = each * 2
    elif case.mode == "idle":
        traffic_runs = 1
        applies = 2
        duration = each
    else:
        traffic_runs = 1
        applies = 1
        duration = each
    reboot = REBOOT_S if case.mode == "reboot" else 0
    return applies * APPLY_S + traffic_runs * TREX_S + reboot + duration


def suite_seconds(cases: list[ShapingCase], seconds_each: int, stability_s: int = STABILITY_S) -> int:
    total = 0
    previous = ""
    for case in ordered_cases(cases):
        if case.bandwidth != previous:
            total += BANDWIDTH_S
            previous = case.bandwidth
        total += case_seconds(case, seconds_each, stability_s)
    return total


def format_eta(total_s: int) -> str:
    minutes = int(round(max(total_s, 0) / 60))
    hours, mins = divmod(minutes, 60)
    if hours and mins:
        return f"~{hours}h {mins}m"
    if hours:
        return f"~{hours}h"
    return f"~{mins}m"


def phase_means(
    samples: list[dict],
    phase_s: float,
    count: int,
    *,
    settle_ratio: float = 0.7,
) -> list[dict]:
    """Average the later part of each phase, after the new cap has been applied."""
    buckets: list[dict[str, list[float]]] = [{"dl": [], "ul": []} for _ in range(count)]
    for point in samples:
        elapsed = float(point.get("t") or 0)
        index = int(elapsed // phase_s) if phase_s else 0
        index = min(max(index, 0), count - 1)
        offset = elapsed - index * phase_s
        if offset < phase_s * settle_ratio:
            continue
        buckets[index]["dl"].append(float(point.get("dl") or 0))
        buckets[index]["ul"].append(float(point.get("ul") or 0))
    means = []
    for bucket in buckets:
        count_n = len(bucket["dl"])
        means.append(
            {
                "dl": sum(bucket["dl"]) / count_n if count_n else 0.0,
                "ul": sum(bucket["ul"]) / count_n if count_n else 0.0,
                "n": count_n,
            }
        )
    return means


def window_means(samples: list[dict], window_s: float, *, skip_s: float = 20.0) -> list[dict]:
    """Averages across the run, ignoring the opening settle interval."""
    if window_s <= 0:
        return []
    kept = [point for point in samples if float(point.get("t") or 0) >= skip_s]
    if not kept:
        return []
    last = max(float(point.get("t") or 0) for point in kept)
    count = max(int(last // window_s) + 1, 1)
    return phase_means(kept, window_s, count, settle_ratio=0.0)


def js_plan() -> dict[str, list]:
    """Budget rows: bandwidth, runs, applies, reboot, live phases, stability flag."""
    plan: dict[str, list] = {}
    for case in CASES:
        if case.mode == "release":
            runs, applies = 2, 2
        elif case.mode == "idle":
            runs, applies = 1, 2
        else:
            runs, applies = 1, 1
        plan[case.case_id] = [
            case.bandwidth,
            runs,
            applies,
            1 if case.mode == "reboot" else 0,
            len(case.phases) if case.mode == "live" else 0,
            1 if case.mode == "stability" else 0,
        ]
    return plan

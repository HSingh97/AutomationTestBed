"""Traffic-shaping limit parsing and pass/fail for dllmt / ullmt."""

from __future__ import annotations

import re

_ON = {"1", "on", "enable", "enabled"}
_OFF = {"0", "off", "disable", "disabled"}


def parse_limits(raw: str) -> list[tuple[int, int]]:
    """Parse '10/10,20/20' or '10,20' into (downlink Mbps, uplink Mbps) pairs."""
    pairs: list[tuple[int, int]] = []
    for item in str(raw or "").split(","):
        text = item.strip()
        if not text:
            continue
        if "/" in text:
            dl_text, ul_text = text.split("/", 1)
        else:
            dl_text = ul_text = text
        try:
            downlink = int(dl_text.strip())
            uplink = int(ul_text.strip())
        except ValueError as exc:
            raise ValueError(f"Limit '{text}' must look like 10/10") from exc
        if downlink < 1 or uplink < 1:
            raise ValueError(f"Limit '{text}' must be at least 1/1 Mbps")
        pairs.append((downlink, uplink))
    if not pairs:
        raise ValueError("Select at least one shaping limit")
    return pairs


def offer_mbps(limit_mbps: int) -> int:
    """Offer well above the cap so the measured rate is the shaper, not the generator."""
    return max(int(limit_mbps) * 4, 40)


def offer_token(limit_mbps: int) -> str:
    return f"{offer_mbps(limit_mbps)}M"


def mbps_to_kbps(mbps: int) -> int:
    """advwireless.athN.dllmt and ullmt are kilobits per second. 100 Mbps is 100000."""
    return int(mbps) * 1000


def shaping_ucidyn_commands(radio_idx: int, downlink_mbps: int, uplink_mbps: int) -> list[str]:
    """Enable shaping, set both limits in kbps, and leave DDRS on. Broadcast to BTS and SUs."""
    idx = int(radio_idx)
    return [
        f"ucidyn set advwireless.ath{idx}.shaping 1",
        f"ucidyn set advwireless.ath{idx}.dllmt {mbps_to_kbps(downlink_mbps)}",
        f"ucidyn set advwireless.ath{idx}.ullmt {mbps_to_kbps(uplink_mbps)}",
        f"ucidyn set txparam.ath{idx}.ddrsstatus 1",
    ]


def uci_int(raw: str) -> int | None:
    match = re.search(r"-?\d+", str(raw or ""))
    if not match:
        return None
    return int(match.group())


def uci_is_on(raw: str) -> bool:
    token = str(raw or "").strip().split()[-1].lower() if str(raw or "").strip() else ""
    if token in _ON:
        return True
    if token in _OFF:
        return False
    return False


def judge_rate(
    limit_mbps: float,
    measured_mbps: float,
    *,
    low_ratio: float = 0.6,
    high_ratio: float = 1.4,
) -> tuple[bool, str]:
    """Pass when the throughput that got through sits on the configured cap."""
    low = float(limit_mbps) * low_ratio
    high = float(limit_mbps) * high_ratio
    if measured_mbps < low:
        return False, f"{measured_mbps:.1f} Mbps is below {low:.1f}"
    if measured_mbps > high:
        return False, f"{measured_mbps:.1f} Mbps is above {high:.1f}"
    return True, f"{measured_mbps:.1f} Mbps"

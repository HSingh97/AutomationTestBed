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
    """Enable shaping, set both limits in kbps, and leave DDRS on."""
    idx = int(radio_idx)
    return [
        f"ucidyn set advwireless.ath{idx}.shaping 1",
        f"ucidyn set advwireless.ath{idx}.dllmt {mbps_to_kbps(downlink_mbps)}",
        f"ucidyn set advwireless.ath{idx}.ullmt {mbps_to_kbps(uplink_mbps)}",
        f"ucidyn set txparam.ath{idx}.ddrsstatus 1",
    ]


def shaping_apply_shell(
    radio_idx: int,
    downlink_mbps: int,
    uplink_mbps: int,
    *,
    detach_apply: bool = False,
) -> str:
    """Direct ucidyn set plus ucidyn apply. Never remote_exec.

    A CPE management session dies when apply restarts the radio, so that apply
    is detached on the CPE itself. The caller still has to read the UCI back.
    """
    sets = " && ".join(shaping_ucidyn_commands(radio_idx, downlink_mbps, uplink_mbps))
    if detach_apply:
        return (
            f"{sets} && (trap '' HUP; ucidyn apply >/tmp/ucidyn-shaping.log 2>&1 </dev/null &)"
            " && echo SHAPING_APPLY_STARTED"
        )
    return f"{sets} && ucidyn apply"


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


def shaping_disable_shell(radio_idx: int, *, detach_apply: bool = False) -> str:
    """Turn advwireless.athN.shaping off with a direct ucidyn apply."""
    command = f"ucidyn set advwireless.ath{int(radio_idx)}.shaping 0"
    if detach_apply:
        return (
            f"{command} && (trap '' HUP; ucidyn apply >/tmp/ucidyn-shaping.log 2>&1 </dev/null &)"
            " && echo SHAPING_APPLY_STARTED"
        )
    return f"{command} && ucidyn apply"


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


def judge_limit(
    limit_mbps: float,
    measured_mbps: float,
    *,
    low_ratio: float = 0.6,
    high_ratio: float = 1.15,
) -> tuple[bool, str]:
    """Pass when offered traffic reaches the cap and does not go over it."""
    return judge_rate(
        limit_mbps,
        measured_mbps,
        low_ratio=low_ratio,
        high_ratio=high_ratio,
    )


def judge_released(
    limit_mbps: float,
    measured_mbps: float,
    *,
    ratio: float = 1.15,
) -> tuple[bool, str]:
    """Pass when traffic is no longer held by a disabled shaper."""
    floor = float(limit_mbps) * ratio
    if measured_mbps <= floor:
        return False, f"{measured_mbps:.1f} Mbps is still within {floor:.1f} after shaping was disabled"
    return True, f"{measured_mbps:.1f} Mbps is above the old cap"

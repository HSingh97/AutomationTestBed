from traffic.shaping_report import live_series
from traffic.shaping_limits import (
    judge_rate,
    mbps_to_kbps,
    offer_mbps,
    parse_limits,
    shaping_apply_shell,
    shaping_ucidyn_commands,
    uci_int,
    uci_is_on,
)


def test_parse_limits_accepts_pairs_and_equal_values():
    assert parse_limits("10/10, 20/20") == [(10, 10), (20, 20)]
    assert parse_limits("10,30") == [(10, 10), (30, 30)]


def test_parse_limits_rejects_blank_and_zero():
    try:
        parse_limits("  ")
    except ValueError as exc:
        assert "at least one" in str(exc)
    else:
        raise AssertionError("blank limits should fail")
    try:
        parse_limits("0/10")
    except ValueError as exc:
        assert "at least 1" in str(exc)
    else:
        raise AssertionError("zero limit should fail")


def test_offer_is_four_times_the_cap_and_at_least_40():
    assert offer_mbps(10) == 40
    assert offer_mbps(20) == 80
    assert offer_mbps(5) == 40


def test_shaping_commands_store_limits_in_kbps():
    assert mbps_to_kbps(100) == 100000
    commands = shaping_ucidyn_commands(1, 10, 20)
    assert commands == [
        "ucidyn set advwireless.ath1.shaping 1",
        "ucidyn set advwireless.ath1.dllmt 10000",
        "ucidyn set advwireless.ath1.ullmt 20000",
        "ucidyn set txparam.ath1.ddrsstatus 1",
    ]


def test_apply_shell_is_direct_ucidyn_not_remote_exec():
    shell = shaping_apply_shell(1, 20, 20)
    assert "remote_exec" not in shell
    assert "ucidyn set advwireless.ath1.dllmt 20000" in shell
    assert "ucidyn set advwireless.ath1.ullmt 20000" in shell
    assert shell.endswith("ucidyn apply")
    detached = shaping_apply_shell(1, 50, 50, detach_apply=True)
    assert "remote_exec" not in detached
    assert "ucidyn set advwireless.ath1.dllmt 50000" in detached
    assert "ucidyn apply" in detached


def test_uci_helpers():
    assert uci_int("10") == 10
    assert uci_int("value is 20 Mbps") == 20
    assert uci_is_on("1")
    assert uci_is_on("enable")
    assert not uci_is_on("0")
    assert not uci_is_on("")


def test_live_series_uses_received_rates_over_the_run():
    points = live_series([
        {
            "timestamp": "2026-12-01 17:00:00",
            "downlink": {"rx_mbps": 18.0},
            "uplink": {"rx_mbps": 17.5},
        },
        {
            "timestamp": "2026-12-01 17:00:05",
            "downlink": {"rx_mbps": 20.2},
            "uplink": {"rx_mbps": 19.4},
        },
    ])
    assert points[0]["t"] == 0
    assert points[1]["t"] == 5
    assert points[1]["dl"] == 20.2
    assert points[1]["ul"] == 19.4


def test_judge_rate_passes_near_the_cap_and_fails_when_uncapped():
    ok, _ = judge_rate(10, 9.5)
    assert ok
    ok, detail = judge_rate(10, 40)
    assert not ok
    assert "above" in detail
    ok, detail = judge_rate(10, 1)
    assert not ok
    assert "below" in detail

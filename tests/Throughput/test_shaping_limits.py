from traffic.shaping_cases import (
    CASES,
    REBOOT_BOOT_S,
    REBOOT_LINK_S,
    SKIPPED,
    ordered_cases,
    phase_means,
    resolve_cases,
    suite_seconds,
)
from traffic.shaping_report import live_series
from traffic.shaping_limits import (
    judge_limit,
    judge_rate,
    judge_released,
    shaping_disable_shell,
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


def test_sheet_cases_are_implemented_or_explicitly_skipped():
    implemented = {case.case_id for case in CASES}
    assert implemented.isdisjoint(SKIPPED)
    expected = {f"TS_{index:02d}" for index in range(1, 50)}
    assert implemented | set(SKIPPED) == expected


def test_reboot_cases_run_after_every_bandwidth():
    order = ordered_cases(resolve_cases("all"))
    ids = [case.case_id for case in order]
    assert ids[-1] == "TS_42"
    assert all(case.mode != "reboot" for case in order[:-1])
    assert ids.index("TS_07") < ids.index("TS_08")
    assert ids.index("TS_49") < ids.index("TS_42")
    assert REBOOT_BOOT_S >= 300
    assert REBOOT_LINK_S >= 300


def test_default_suite_excludes_the_hour_run():
    lab = resolve_cases("lab")
    lab_ids = {case.case_id for case in lab}
    for case_id in ("TS_44", "TS_45", "TS_46", "TS_47", "TS_48", "TS_49"):
        assert case_id not in lab_ids
    assert "TS_01" in lab_ids
    full = suite_seconds(resolve_cases("all"), 30)
    default = suite_seconds(lab, 30)
    assert full - default >= 6 * 120
    assert default > 60 * 60


def test_phase_means_ignore_the_settle_interval():
    samples = [
        {"t": 5, "dl": 1, "ul": 1},
        {"t": 40, "dl": 20, "ul": 5},
        {"t": 80, "dl": 50, "ul": 5},
    ]
    means = phase_means(samples, 45, 2)
    assert means[0]["n"] == 1
    assert means[0]["dl"] == 20
    assert means[1]["dl"] == 50


def test_limit_must_be_reached_and_not_exceeded():
    ok, _ = judge_limit(20, 19)
    assert ok
    ok, detail = judge_limit(20, 30)
    assert not ok
    assert "above" in detail
    ok, detail = judge_released(50, 40)
    assert not ok
    ok, detail = judge_released(50, 80)
    assert ok
    shell = shaping_disable_shell(1)
    assert "remote_exec" not in shell
    assert shell.endswith("ucidyn apply")


def test_shaping_report_uses_the_validation_execution_layout(tmp_path):
    from traffic.shaping_report import write_shaping_report

    report = tmp_path / "shaping.html"
    write_shaping_report(
        report,
        [
            {
                "case_id": "TS_08",
                "title": "UL 20 Mbps",
                "bandwidth": "HT40+",
                "dllmt_mbps": 20,
                "ullmt_mbps": 20,
                "measured_dl_mbps": "",
                "measured_ul_mbps": "",
                "result": "FAIL",
                "detail": "SSH command failed on 192.168.3.21: No route to host",
            },
            {
                "case_id": "TS_34",
                "title": "Lower UL 100 to 20",
                "bandwidth": "HT20",
                "dllmt_mbps": 20,
                "ullmt_mbps": 20,
                "measured_dl_mbps": "0.0",
                "measured_ul_mbps": "11.6",
                "result": "FAIL",
                "detail": "phase 2 UL 11.6 Mbps is below 12.0",
            },
            {
                "case_id": "TS_01",
                "title": "DL 4 Mbps",
                "bandwidth": "HT20",
                "dllmt_mbps": 4,
                "ullmt_mbps": 4,
                "measured_dl_mbps": "3.9",
                "measured_ul_mbps": "0.0",
                "result": "PASS",
                "detail": "held",
            },
        ],
        {
            "bts_ip": "192.168.3.20",
            "cpe_ip": "192.168.3.21",
            "bts_fw": "1.0.0.205",
            "cpe_fw": "1.0.0.205",
            "bts_model": "UBR650",
            "build_number": "7",
            "target": "192.168.3.20",
        },
    )
    text = report.read_text(encoding="utf-8")
    assert "Senao UBR Validation Execution Report" in text
    assert "Testbed Summary" in text
    assert "Total Executed" in text
    assert "Fully Passed" in text
    assert "Partial (Mismatches)" in text
    assert "Critical Failures" in text
    assert "Module ID" in text
    assert "Lower UL 100 to 20" in text
    assert "Build release:" in text and "#7" in text
    assert "timeSeriesChart" not in text
    assert ">PASSED<" in text
    assert ">PARTIAL<" in text
    assert ">FAILED<" in text
    assert text.index("TS_01") < text.index("TS_34")
    assert text.index("Bandwidth Profile Validation") < text.index("Bandwidth change on running link")


def test_judge_rate_passes_near_the_cap_and_fails_when_uncapped():
    ok, _ = judge_rate(10, 9.5)
    assert ok
    ok, detail = judge_rate(10, 40)
    assert not ok
    assert "above" in detail
    ok, detail = judge_rate(10, 1)
    assert not ok
    assert "below" in detail

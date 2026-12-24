"""Unit tests for H81 kit DN-specific power / run-time bands."""

from __future__ import annotations

from catalog.etl.h81_kits import all_h81_kit_series


def _kit(code: str):
    return next(k for k in all_h81_kit_series() if k.code == code)


def test_h8101_power_by_dn() -> None:
    small = _kit("H8101-BV215A")
    large = _kit("H8101-BV250A")
    assert "DN15" not in small.power_consumption("24")
    assert small.power_consumption("24") == ("В рабочем режиме: 3 Вт / В режиме ожидания: 1 Вт")
    assert large.power_consumption("24") == ("В рабочем режиме: 4,5 Вт / В режиме ожидания: 1 Вт")


def test_h8102_power_by_dn() -> None:
    assert _kit("H8102-BV225A").power_consumption("230") == ("В рабочем режиме: 3,5 Вт / В режиме ожидания: 1 Вт")
    assert _kit("H8102-BV232A").power_consumption("230") == ("В рабочем режиме: 5 Вт / В режиме ожидания: 1 Вт")


def test_h8105_power_and_run_time_by_dn() -> None:
    dn20 = _kit("H8105-BV220A")
    dn32 = _kit("H8105-BV232A")
    dn50 = _kit("H8105-BV250A")
    assert dn20.power_consumption("24") == "В рабочем режиме: 3 Вт / ожидание: 0,8 Вт"
    assert dn32.power_consumption("24") == "В рабочем режиме: 3 Вт / ожидание: 0,8 Вт"
    assert dn50.power_consumption("24") == "В рабочем режиме: 4,5 Вт / ожидание: 1,0 Вт"
    assert dn20.run_time == "< 50 с"
    assert dn32.run_time == "< 70 с"
    assert dn50.run_time == "< 55 с"


def test_h8104_power_by_flanged_dn() -> None:
    assert _kit("H8104-BV265").power_consumption("24") == ("В рабочем режиме: 8 Вт / В режиме ожидания: 1 Вт")
    assert _kit("H8104-BV2100").power_consumption("24") == ("В рабочем режиме: 15 Вт / В режиме ожидания: 3 Вт")


def test_h8103_and_h8121_power_bands_match_ru_catalog() -> None:
    """RU catalog 2026, pages 12 and 24: 4.5 W for DN65-80, 5 W for DN100-150."""
    power_45 = "В рабочем режиме: 4,5 Вт / В режиме ожидания: 1 Вт"
    power_5 = "В рабочем режиме: 5 Вт / В режиме ожидания: 1 Вт"
    for prefix in ("H8103", "H8121"):
        assert _kit(f"{prefix}-BV265").power_consumption("24") == power_45
        assert _kit(f"{prefix}-BV280").power_consumption("24") == power_45
        assert _kit(f"{prefix}-BV2100").power_consumption("24") == power_5
        assert _kit(f"{prefix}-BV2150").power_consumption("24") == power_5


def test_h8107_specs_match_ru_catalog_page_20() -> None:
    """H8107: 4.5 W, IP44, run-time is split into <100/<160 s by DN."""
    small = _kit("H8107-BV265")
    large = _kit("H8107-BV2150")
    assert small.power_consumption("24") == "В рабочем режиме: 4,5 Вт / В режиме ожидания: 1 Вт"
    assert large.power_consumption("24") == "В рабочем режиме: 4,5 Вт / В режиме ожидания: 1 Вт"
    assert small.run_time == "< 100 с"
    assert large.run_time == "< 160 с"
    assert small.family.ip_rating == "IP44"


def test_h8108_specs_do_not_extrapolate_missing_large_dn_run_time() -> None:
    """RU catalog page 20 — H8108: 12 W/IP44 for all DN; <20 s only for DN65-80."""
    small = _kit("H8108-BV265")
    large = _kit("H8108-BV2100")
    assert small.power_consumption("24") == "В рабочем режиме: 12 Вт / В режиме ожидания: 1 Вт"
    assert large.power_consumption("24") == "В рабочем режиме: 12 Вт / В режиме ожидания: 1 Вт"
    assert small.run_time == "< 20 с"
    assert large.run_time == ""
    assert small.family.ip_rating == "IP44"

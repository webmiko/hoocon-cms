"""Passport lead lines follow the RU manual, not the spring-return time alone.

SA7MU-DS.pdf page 2: rotation < 30 s (95°).
DA3FU-D_DS / DA5FU-D_DS / DA5FU24-A_AS / DA10FU-D_DS / DA10FU24-A_AS page 2:
motor time and spring return are different numbers.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from passport_skus import (  # noqa: E402
    _HVA,
    _SAMU,
    _dafu_running,
    _pick_hv_hero,
    build_spec,
    mounting_stem_for,
    parse_sku,
)


def test_sa7mu_passport_running_time_is_30s() -> None:
    assert _SAMU[7]["running"] == "&lt; 30 с (95°)"
    assert _SAMU[10]["running"] == "&lt; 45 с (95°)"


def test_dafu_passport_names_motor_time_and_spring_return() -> None:
    assert _dafu_running(3, False) == "&lt; 75 с, время возврата пружины &lt; 25 с"
    assert _dafu_running(5, False) == "&lt; 70 с, время возврата пружины &lt; 20 с"
    assert _dafu_running(5, True) == "&lt; 100 с, время возврата пружины &lt; 20 с"
    assert _dafu_running(10, False) == "&lt; 100 с, время возврата пружины &lt; 25 с"
    assert _dafu_running(10, True) == "&lt; 110 с, время возврата пружины &lt; 25 с"
    assert _dafu_running(15, False) == "&lt; 150 с, время возврата пружины &lt; 25 с"
    assert _dafu_running(20, True) == "&lt; 150 с, время возврата пружины &lt; 25 с"
    assert "≤ 20 с" not in _dafu_running(3, False)
    assert "≤ 25 с" not in _dafu_running(10, False)


def test_dafu_passport_power_follows_ru_manual() -> None:
    """DAFU manuals page 2: power depends on torque and ON/OFF vs modulating edition."""
    expected = {
        "DA3FU24-D": "5 Вт при номинальном крутящем моменте<br>2 Вт в режиме удержания",
        "DA5FU24-A": "5 Вт при номинальном крутящем моменте<br>3 Вт в режиме удержания",
        "DA5FU24-D": "5 Вт при номинальном крутящем моменте<br>3 Вт в режиме удержания",
        "DA10FU24-A": "6 Вт при номинальном крутящем моменте<br>1,5 Вт в режиме удержания",
        "DA10FU24-D": "5 Вт при номинальном крутящем моменте<br>3 Вт в режиме удержания",
        "DA10FU230-D": "5 Вт при номинальном крутящем моменте<br>3 Вт в режиме удержания",
        "DA15FU24-A": "10 Вт при номинальном крутящем моменте<br>3 Вт в режиме удержания",
        "DA15FU230-D": "10 Вт при номинальном крутящем моменте<br>3 Вт в режиме удержания",
        "DA20FU24-A": "10 Вт при номинальном крутящем моменте<br>3 Вт в режиме удержания",
        "DA20FU230-D": "10 Вт при номинальном крутящем моменте<br>3 Вт в режиме удержания",
    }
    for sku, power in expected.items():
        assert build_spec(sku).ttx["power"] == power


def test_hva5uq_passport_follows_ru_manual() -> None:
    """HVA-5UQ.pdf: 2,5 с, вал 10…20 мм, трансформатор 50 ВА, не корпус HVA-5."""
    row = _HVA[(5, "uq")]
    assert row["running"] == "2,5 с (90°)"
    assert row["shaft_dia"] == "круглый 10…20 мм, квадратный 10×10…20×20 мм"
    assert row["transformer"] == "50 ВА"
    spec = build_spec("HVA24-5UQ")
    assert spec.ttx["shaft_dia"] == row["shaft_dia"]
    assert "6…16" not in spec.ttx["shaft_dia"]
    assert spec.doc_title.startswith("Электропривод воздушной заслонки сверхбыстрого срабатывания")
    assert ("Расчётная мощность", "50 ВА") in spec.extra_elec
    plain_signal = "0(2)...10 В="
    assert ("Упр. сигнал Y", plain_signal) in spec.extra_elec
    assert ("Обратная связь U", plain_signal) in spec.extra_elec
    assert all("мА" not in value and "спецзаказ" not in value for _label, value in spec.extra_elec)
    assert "wiring-24.png" in spec.wiring_src
    s_spec = build_spec("HVA230S-5UQ")
    assert "wiring-230-s.png" in s_spec.wiring_src
    assert all("мА" not in value for _label, value in s_spec.extra_elec)
    other = build_spec("HVA24-5")
    assert ("Упр. сигнал Y", f"{plain_signal} / 0(4)...20 мА (спецзаказ)") in other.extra_elec
    assert "prefix-24-A-AS" in other.wiring_src
    assert spec.ttx["power"] == ("20 Вт в режиме движения<br>2 Вт в режиме удержания")
    assert spec.ttx["voltage_label"] == "Напряжение питания"
    assert any(item.startswith("Напряжение питания:") for item in spec.lead_items)
    assert spec.lead_heading == ("Электропривод сверхбыстрого срабатывания, пропорциональное управление 5 Нм")
    aux = build_spec("HVA24S-5UQ").ttx["aux_html"]
    assert "0–10°" in aux and "10–90°" in aux
    assert "0–80°" in aux and "80–90°" in aux
    assert "21–22" in aux and "24–26" in aux
    borrowed = {
        "hva24-5": Path("HVA24-5.webp"),
        "hva-5": Path("hva-5.webp"),
        "hva24-5q": Path("HVA24-5Q.webp"),
    }
    assert _pick_hv_hero(parse_sku("HVA24-5UQ"), borrowed) is None
    assert _pick_hv_hero(parse_sku("HVA24-5"), borrowed).name == "HVA24-5.webp"
    assert _pick_hv_hero(parse_sku("HVA24-5Q"), borrowed).name == "HVA24-5Q.webp"
    # Shared hv-ms still says 6 Nm and shaft 5×5…12×12; UQ has its own sheet.
    assert mounting_stem_for(parse_sku("HVA24-5UQ")) == ("hva-5uq-ms", None)
    assert mounting_stem_for(parse_sku("HVA230S-5UQ")) == ("hva-5uq-ms", None)
    assert mounting_stem_for(parse_sku("HVA24-5")) == ("hv-ms", None)

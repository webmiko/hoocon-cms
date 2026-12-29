#!/usr/bin/env python3
"""Per-SKU GOST passport specs for DA / SA / HV (HVA + HVD-F).

ТТХ — из ETL TORQUE_SPECS / SHARED_ATTRS (RU-мануал / EN PDF).
Герои — студийные WebP из ``media-webp`` (Yandex Disk); схемы/габариты —
``{DA,SA,HV}/assets/<stem>/``. При рендере паспортов используемые фото
копируются в ``passports/assets/media/``.
"""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from manuals_paths import manuals_ru_root, media_webp_root

if TYPE_CHECKING:
    from PIL import Image

ROOT = manuals_ru_root()

# Source studio WebP (optional external asset tree); synced into assets/mounting/ on render.
MEDIA_WEBP_SRC = media_webp_root()
MOUNTING_SRC = MEDIA_WEBP_SRC / "монтажные схемы"
MOUNTING_LOCAL = ROOT / "assets" / "mounting"
WIRING_SRC = MOUNTING_SRC / "схемы подключения"
WIRING_LOCAL = ROOT / "assets" / "wiring"
HEROES_LOCAL = ROOT / "assets" / "heroes"

_SKU_RE = re.compile(
    r"^(DA|SA)(\d+)(MQU|MU|FU)(24|230)-(D|DS|DST|A|AS)$",
    re.IGNORECASE,
)
# HVA24-5UQ / HVA24S-10Q / HVD230ST-3F (ST before S; UQ before Q)
_HV_SKU_RE = re.compile(
    r"^(HVA|HVD)(24|230)(ST|S)?-(\d+)(UQ|Q|F)?$",
    re.IGNORECASE,
)
_HVA_PUBLISHED: tuple[tuple[int, str], ...] = (
    (2, ""),
    (5, ""),
    (5, "q"),
    (5, "uq"),
    (8, "q"),
    (10, ""),
    (10, "q"),
    (20, ""),
    (20, "q"),
    (40, ""),
    (40, "q"),
)
_HVA_SPEED_SUFFIX = {"": "", "q": "Q", "uq": "UQ"}

# DA2MU D/DS etalon (RU PDF / filled constructor) — do not drift these four.
_DA2_ETALON = {
    "damper": "&lt; 0,2 м²",
    "running": "&lt; 30 с (на угол 95°)",
    "ip": "IP54",
    "dimensions": "116 × 66 × 59 мм",
    "weight": "&lt; 0,5 кг",
    "shaft_len": "&gt; 50 мм",
    "shaft_dia": "круглый 6…16 мм, квадратный 5×5…12×12 мм",
    "noise": "макс. 45 дБ(А)",
    "rotation": "Выбирается с помощью переключателя",
    "manual": ("Редуктор выводится из зацепления при помощи кнопки с самовозвратом, ручная блокировка"),
    "power_24": ("3 Вт при номинальном крутящем моменте<br>0,5 Вт в режиме удержания"),
    "power_230": ("3 Вт при номинальном крутящем моменте<br>0,7 Вт в режиме удержания"),
    "wire": "2 × 0,5 мм²",
}

_DAMU = {
    2: {
        "moment": "2 Нм",
        "damper": "до 0,2 м²",
        "running": "&lt; 30 с (95°)",
        "ip": "IP54",
        "shaft_dia": "круглый 8…16 мм или квадратный 8×8 — 12×12 мм",
        "dimensions": "116 × 66 × 59 мм",
        "weight": "&lt; 0,5 кг",
        "aux_groups": 1,
        "power_24": "3 Вт (работа) / 0,5 Вт (удержание)",
        "power_230": "3 Вт (работа) / 0,7 Вт (удержание)",
    },
    4: {
        "moment": "4 Нм",
        "damper": "до 0,4 м²",
        "running": "&lt; 50 с (95°)",
        "ip": "IP44",
        "shaft_dia": "круглый 8…16 мм / квадратный 8×8…12×12 мм",
        "dimensions": "84,8 × 145,6 × 65 мм",
        "weight": "&lt; 0,7 кг",
        "aux_groups": 2,
        "power_24": "3 Вт (работа) / 0,5 Вт (удержание)",
        "power_230": "3 Вт (работа) / 0,8 Вт (удержание)",
    },
    6: {
        "moment": "6 Нм",
        "damper": "до 0,6 м²",
        "running": "&lt; 70 с (95°)",
        "ip": "IP44",
        "shaft_dia": "круглый 8…16 мм / квадратный 8×8…12×12 мм",
        "dimensions": "84,8 × 145,6 × 65 мм",
        "weight": "&lt; 0,7 кг",
        "aux_groups": 2,
        "power_24": "3 Вт (работа) / 0,5 Вт (удержание)",
        "power_230": "3 Вт (работа) / 0,8 Вт (удержание)",
    },
    8: {
        "moment": "8 Нм",
        "damper": "до 0,8 м²",
        "running": "&lt; 55 с (95°)",
        "ip": "IP44",
        "shaft_dia": "круглый 10…20 мм / квадратный 10×10…16×16 мм",
        "dimensions": "100 × 180 × 68 мм",
        "weight": "≈ 1,3 кг",
        "aux_groups": 2,
        "power_24": "4,5 Вт (работа) / 1 Вт (удержание)",
        "power_230": "4,5 Вт (работа) / 1 Вт (удержание)",
    },
    16: {
        "moment": "16 Нм",
        "damper": "до 1,6 м²",
        "running": "&lt; 100 с (95°)",
        "ip": "IP44",
        "shaft_dia": "круглый 10…20 мм / квадратный 10×10…16×16 мм",
        "dimensions": "100 × 180 × 68 мм",
        "weight": "≈ 1,3 кг",
        "aux_groups": 2,
        "power_24": "4,5 Вт (работа) / 1 Вт (удержание)",
        "power_230": "4,5 Вт (работа) / 1 Вт (удержание)",
    },
    24: {
        "moment": "24 Нм",
        "damper": "до 2,4 м²",
        "running": "&lt; 160 с (95°)",
        "ip": "IP44",
        "shaft_dia": "круглый 10…20 мм / квадратный 10×10…16×16 мм",
        "dimensions": "100 × 180 × 68 мм",
        "weight": "≈ 1,3 кг",
        "aux_groups": 2,
        "power_24": "4,5 Вт (работа) / 1 Вт (удержание)",
        "power_230": "4,5 Вт (работа) / 1 Вт (удержание)",
    },
    32: {
        "moment": "32 Нм",
        "damper": "до 3,2 м²",
        "running": "&lt; 180 с (95°)",
        "ip": "IP44",
        "shaft_dia": "круглый 10…20 мм / квадратный 10×10…16×16 мм",
        "dimensions": "100 × 180 × 68 мм",
        "weight": "≈ 1,3 кг",
        "aux_groups": 2,
        "power_24": "4,5 Вт (работа) / 1 Вт (удержание)",
        "power_230": "4,5 Вт (работа) / 1 Вт (удержание)",
    },
}

# DA8/16/24/32MU24-A/AS and DA8/16/24MQU230-A/AS share the factory DIP
# table (4 switches, all OFF at the factory) and the aux 21…26 layout.
_FACTORY_DIP_COPY = """\
          <p>Направление вращения и режим сигнала (Y / U) задаются
            DIP-переключателями. Заводская установка — все в положении OFF:
            вход 0...10 В=, обратная связь 0...10 В=, при увеличении сигнала
            привод вращается по часовой стрелке. Токовый режим
            0(4)...20 мА — спецзаказ.</p>"""
_FACTORY_ROTATION = "Выбирается DIP-переключателем 4"
_FACTORY_MANUAL = "Редуктор выводится из зацепления при помощи кнопки с самовозвратом"
_FACTORY_WIRE = "0,5 мм² (клеммы до 2,0 мм²)"
_FACTORY_INPUT_IMPEDANCE = ("Входное сопротивление Y", "≥ 200 кОм / 500 Ом")


def _factory_aux_html(note: str) -> str:
    """Aux a/b angle table; contact load 3(1.5)A AC230V is on the wiring."""
    return f"""\
            <div class="gost-aux scheme-block">
              <h2 class="banner">Вспомогательные переключатели</h2>
              <table class="data-table">
                <tbody>
                  <tr><td>Угол</td><td>Замкнуто</td><td>Разомкнуто</td></tr>
                  <tr><td>a: 0–10°</td><td>21–22</td><td>21–23</td></tr>
                  <tr><td>a: 10–90°</td><td>21–23</td><td>21–22</td></tr>
                  <tr><td>b: 0–80°</td><td>24–26</td><td>24–25</td></tr>
                  <tr><td>b: 80–90°</td><td>24–25</td><td>24–26</td></tr>
                </tbody>
              </table>
              <p class="aux-note">
                {note}
              </p>
            </div>
"""


# DA8/16/24/32MU24-A/AS — factory PDF «DA8_16_24_32MU24-A&AS.pdf» (CN).
_DAMU24_ANALOG_NM = (8, 16, 24, 32)
_DAMU24_ANALOG_FACTORY = {
    "dimensions": "180 × 100 × 68 мм",
    "weight": "1,2…1,3 кг",
    "rotation": _FACTORY_ROTATION,
    "manual": _FACTORY_MANUAL,
    "wire": _FACTORY_WIRE,
    "dip_copy": _FACTORY_DIP_COPY,
}
_DAMU24_ANALOG_ELEC = (
    ("Диапазон напряжения питания", "AC/DC 19,2…28,8 В"),
    _FACTORY_INPUT_IMPEDANCE,
)
_DAMU24_AUX_HTML = _factory_aux_html(
    """Заводская настройка; угол срабатывания устанавливается
                по требованию заказчика."""
)

# DA8/16/24MQU230-A/AS — factory «说明书DA8_16_24MQU230-A&AS.pages» (CN).
_DAMQU230_ANALOG_NM = (8, 16, 24)
_DAMQU230_ANALOG_FACTORY = {
    "noise": "65 дБ",
    "rotation": _FACTORY_ROTATION,
    "manual": _FACTORY_MANUAL,
    "wire": _FACTORY_WIRE,
    "dip_copy": _FACTORY_DIP_COPY,
    "attention": """\
        1. Запрещается использовать электропривод заслонки вне указанной
        области применения, особенно в авиационной технике.<br>
        2. Вскрывать корпус привода разрешается только квалифицированному
        монтажнику. Подключать провода под напряжением запрещено.<br>
        3. Устройство содержит электрические и электронные компоненты, в связи с
        чем недопустима утилизация вместе с бытовыми отходами. Необходимо
        соблюдать все действующие правила и инструкции, относящиеся к данной
        конкретной местности.""",
}
_DAMQU230_ANALOG_ELEC = (
    ("Диапазон напряжения питания", "AC 85…265 В"),
    _FACTORY_INPUT_IMPEDANCE,
)
_DAMQU230_AUX_HTML = _factory_aux_html(
    """Заводская настройка. Настройка: повернуть привод по часовой
                до нужного угла, ослабить винт ручки a (b), повернуть её по
                часовой до нажатия (у b — до отпускания) микропереключателя,
                затянуть винт."""
)


def is_damu24_analog_8_32(p: ParsedSku) -> bool:
    """DA8/16/24/32MU24-A/AS — specs pinned to the factory PDF."""
    return p.series == "DA" and p.kind == "MU" and p.volt == "24" and p.analog and p.nm in _DAMU24_ANALOG_NM


def is_damqu230_analog_8_24(p: ParsedSku) -> bool:
    """DA8/16/24MQU230-A/AS — specs pinned to the factory .pages source."""
    return p.series == "DA" and p.kind == "MQU" and p.volt == "230" and p.analog and p.nm in _DAMQU230_ANALOG_NM


_DAMQU = {
    5: {
        "moment": "5 Нм",
        "damper": "до 0,5 м²",
        "running": "&lt; 10 с (95°)",
        "noise": "макс. 55 дБ(А)",
        "dimensions": "165,5 × 84,8 × 65 мм",
        "weight": "&lt; 0,7 кг",
        "shaft_dia": "круглый 6…16 мм / квадратный 8×8…12×12 мм",
        "rotation": "Выбирается с помощью переключателя",
        "power": "12 Вт (работа) / 1 Вт (удержание)",
    },
    8: {
        "moment": "8 Нм",
        "damper": "до 0,8 м²",
        "running": "&lt; 8 с (95°)",
        "noise": "макс. 55 дБ(А)",
        "dimensions": "180 × 100 × 68 мм",
        "weight": "1,2…1,3 кг",
        "shaft_dia": "круглый 10…20 мм / квадратный 10×10…16×16 мм",
        "rotation": "Задаётся DIP-переключателями",
        "power": "12 Вт (работа) / 1 Вт (удержание)",
    },
    16: {
        "moment": "16 Нм",
        "damper": "до 1,6 м²",
        "running": "&lt; 16 с (95°)",
        "noise": "макс. 55 дБ(А)",
        "dimensions": "180 × 100 × 68 мм",
        "weight": "1,2…1,3 кг",
        "shaft_dia": "круглый 10…20 мм / квадратный 10×10…16×16 мм",
        "rotation": "Задаётся DIP-переключателями",
        "power": "12 Вт (работа) / 1 Вт (удержание)",
    },
    24: {
        "moment": "24 Нм",
        "damper": "до 2,4 м²",
        "running": "&lt; 45 с (95°)",
        "noise": "макс. 55 дБ(А)",
        "dimensions": "180 × 100 × 68 мм",
        "weight": "1,2…1,3 кг",
        "shaft_dia": "круглый 10…20 мм / квадратный 10×10…16×16 мм",
        "rotation": "Задаётся DIP-переключателями",
        "power": "12 Вт (работа) / 1 Вт (удержание)",
    },
}

_DAFU = {
    3: {
        "moment": "3 Нм",
        "damper": "до 0,3 м²",
        "weight": "&lt; 1,3 кг",
        "dimensions": "98 × 156 × 84 мм",
    },
    5: {
        "moment": "5 Нм",
        "damper": "до 0,5 м²",
        "weight": "&lt; 1,5 кг",
        "dimensions": "98 × 156 × 84 мм",
    },
    10: {
        "moment": "10 Нм",
        "damper": "до 1,0 м²",
        "weight": "&lt; 2,6 кг",
        "dimensions": "100 × 249 × 87,3 мм",
    },
    15: {
        "moment": "15 Нм",
        "damper": "до 1,5 м²",
        "weight": "&lt; 2,6 кг",
        "dimensions": "100 × 249 × 87,3 мм",
    },
    20: {
        "moment": "20 Нм",
        "damper": "до 2,0 м²",
        "weight": "&lt; 2,8 кг",
        "dimensions": "100 × 249 × 87,3 мм",
    },
}

_SAMU = {
    7: {
        "moment": "7 Нм",
        "damper": "до 0,7 м²",
        # SA7MU-DS.pdf стр. 2. 45 с — время SA10MU.
        "running": "&lt; 30 с (95°)",
        "shaft_len": "≥ 50 мм",
        "weight": "≈ 1,7 кг",
        "dimensions": "160 × 102 × 62 мм",
        "power": "5 Вт (работа) / 1 Вт (удержание)",
        "noise": "макс. 50 дБ(А)",
    },
    10: {
        "moment": "10 Нм",
        "damper": "до 1,0 м²",
        "running": "&lt; 45 с (95°)",
        "shaft_len": "≥ 50 мм",
        "weight": "≈ 1,7 кг",
        "dimensions": "160 × 102 × 62 мм",
        "power": "5 Вт (работа) / 1 Вт (удержание)",
        "noise": "макс. 50 дБ(А)",
    },
    15: {
        "moment": "15 Нм",
        "damper": "до 1,5 м²",
        "running": "&lt; 30 с (95°)",
        "shaft_len": "≥ 50 мм",
        "weight": "≈ 1,7 кг",
        "dimensions": "156 × 98 × 59 мм",
        "power": "5 Вт (работа) / 1 Вт (удержание)",
        "noise": "макс. 50 дБ(А)",
    },
    30: {
        "moment": "30 Нм",
        "damper": "до 3,0 м²",
        "running": "&lt; 115 с (95°)",
        "shaft_len": "≥ 90 мм",
        "weight": "≈ 2,2 кг",
        "dimensions": "249 × 100 × 60,6 мм",
        "power": "10 Вт (работа) / 2 Вт (удержание)",
        "noise": "макс. 45 дБ(А)",
    },
}

_SAFU = {
    3: {
        "moment": "3 Нм",
        "damper": "до 0,3 м²",
        "power": "5 Вт под нагрузкой / 2 Вт в режиме удержания",
        "running": "&lt; 75 с, время возврата пружины &lt; 25 с",
        "weight": "&lt; 1,3 кг",
        "noise": ("макс. 45 дБ(А) при работе двигателя, макс. 50 дБ(А) при возврате пружины"),
        "shaft_len": "&gt; 50 мм",
        "dimensions": "132 × 87 × 59 мм",
    },
    5: {
        "moment": "5 Нм",
        "damper": "до 0,5 м²",
        "power": "5 Вт под нагрузкой / 3 Вт в режиме удержания",
        "running": "&lt; 70 с, время возврата пружины &lt; 20 с",
        "weight": "&lt; 1,5 кг",
        "noise": ("макс. 45 дБ(А) при работе двигателя, макс. 62 дБ(А) при возврате пружины"),
        "shaft_len": "&lt; 90 мм",
        "dimensions": "157 × 100 × 59 мм",
    },
    10: {
        "moment": "10 Нм",
        "damper": "до 1,0 м²",
        "power": "5 Вт под нагрузкой / 3,5 Вт в режиме удержания",
        "running": "&lt; 100 с, время возврата пружины &lt; 25 с",
        "weight": "&lt; 2,5 кг",
        "noise": ("макс. 45 дБ(А) при работе двигателя, макс. 62 дБ(А) при возврате пружины"),
        "shaft_len": "&lt; 90 мм",
        "dimensions": "249,6 × 101,2 × 60,6 мм",
    },
    15: {
        "moment": "15 Нм",
        "damper": "до 1,5 м²",
        "power": "10 Вт под нагрузкой / 3,5 Вт в режиме удержания",
        "running": "&lt; 150 с, время возврата пружины &lt; 25 с",
        "weight": "&lt; 2,8 кг",
        "noise": ("макс. 45 дБ(А) при работе двигателя, макс. 62 дБ(А) при возврате пружины"),
        "shaft_len": "&lt; 90 мм",
        "dimensions": "249,6 × 101,2 × 60,6 мм",
    },
    20: {
        "moment": "20 Нм",
        "damper": "до 2,0 м²",
        "power": "10 Вт под нагрузкой / 3,5 Вт в режиме удержания",
        "running": "&lt; 150 с, время возврата пружины &lt; 25 с",
        "weight": "&lt; 2,8 кг",
        "noise": ("макс. 45 дБ(А) при работе двигателя, макс. 62 дБ(А) при возврате пружины"),
        "shaft_len": "&lt; 90 мм",
        "dimensions": "249,6 × 101,2 × 60,6 мм",
    },
}

TITLE_NO_SPRING = "Электропривод воздушной заслонки без возвратной пружины"
TITLE_FAST = "Электропривод воздушной заслонки ускоренного срабатывания без возвратной пружины"
# HVA-5UQ.pdf: «Привод сверхбыстрого срабатывания», не ряд Q.
TITLE_ULTRA = "Электропривод воздушной заслонки сверхбыстрого срабатывания без возвратной пружины"
TITLE_SPRING = "Электропривод воздушной заслонки с пружинным возвратом"
TITLE_SMOKE = "Электропривод дымового клапана без возвратной пружины"
TITLE_FIRE = "Электропривод противопожарного / дымового клапана с пружинным возвратом"
TITLE_HVDF = "Электропривод дымового клапана с пружинным возвратом"

INTRO_HVAC = """\
        Для управления воздушными заслонками в системах HVAC
        (отопления, вентиляции и кондиционирования воздуха)"""
INTRO_SPRING = """\
        Для управления воздушными заслонками в системах HVAC
        (отопления, вентиляции и кондиционирования воздуха).
        Пружинный возврат при отключении питания."""
INTRO_SMOKE = """\
        Для управления дымовыми клапанами в системах дымоудаления
        и противодымной вентиляции"""
INTRO_FIRE = """\
        Для управления противопожарными / дымовыми клапанами
        с пружинным возвратом при отключении питания"""
INTRO_HVDF = """\
        Для управления дымовыми клапанами в системах дымоудаления
        и противодымной вентиляции. Пружинный возврат при отключении питания."""

# HVA / HVA-Q / HVA-UQ — from ETL FAMILY_SPECS + RU manuals.
_HVA_SHAFT_DIA = "круглый 6…16 мм, квадратный 5×5…12×12 мм"
_HVA = {
    (2, ""): {
        "damper": "до 0,2 м²",
        "running": "&lt; 40 с (90°)",
        "noise": "макс. 45 дБ(А)",
        "shaft_len": "≥ 50 мм",
        "dimensions": "144,1 × 71,1 × 62,1 мм",
        "weight": "&lt; 0,7 кг",
        "power_24": "2,5 Вт / 0,5 Вт (удержание)",
        "power_230": "2,5 Вт / 0,5 Вт (удержание)",
    },
    (5, ""): {
        "damper": "до 0,5 м²",
        "running": "&lt; 60 с (90°)",
        "noise": "макс. 45 дБ(А)",
        "shaft_len": "≥ 50 мм",
        "dimensions": "144,1 × 71,1 × 62,1 мм",
        "weight": "&lt; 0,8 кг",
        "power_24": "3 Вт / 0,5 Вт (удержание)",
        "power_230": "3 Вт / 0,5 Вт (удержание)",
    },
    (5, "q"): {
        "damper": "до 0,5 м²",
        "running": "&lt; 20 с (90°)",
        "noise": "макс. 55 дБ(А)",
        "shaft_len": "≥ 50 мм",
        "dimensions": "144,1 × 71,1 × 62,1 мм",
        "weight": "&lt; 0,8 кг",
        "power_24": "3,5 Вт / 0,5 Вт (удержание)",
        "power_230": "3,5 Вт / 0,5 Вт (удержание)",
    },
    (5, "uq"): {
        "damper": "до 0,5 м²",
        "running": "2,5 с (90°)",
        "noise": "макс. 55 дБ(А)",
        "shaft_len": "≥ 60 мм",
        # HVA-5UQ.pdf, строка «Диаметр вала заслонки» — не общий ряд 6…16.
        "shaft_dia": "круглый 10…20 мм, квадратный 10×10…20×20 мм",
        "dimensions": "167,8 × 86,2 × 68 мм",
        "weight": "&lt; 1,2 кг",
        "power_24": "20 Вт / 2 Вт (удержание)",
        "power_230": "20 Вт / 2 Вт (удержание)",
        "transformer": "50 ВА",
    },
    (8, "q"): {
        "damper": "до 0,8 м²",
        "running": "8 с (90°)",
        "noise": "макс. 55 дБ(А)",
        "shaft_len": "≥ 60 мм",
        "dimensions": "167,8 × 86,2 × 68 мм",
        "weight": "&lt; 1,1 кг",
        "power_24": "12 Вт / 2 Вт (удержание)",
        "power_230": "12 Вт / 2 Вт (удержание)",
    },
    (10, ""): {
        "damper": "до 1,0 м²",
        "running": "&lt; 60 с (90°)",
        "noise": "макс. 45 дБ(А)",
        "shaft_len": "≥ 60 мм",
        "dimensions": "167,8 × 86,2 × 68 мм",
        "weight": "&lt; 1,1 кг",
        "power_24": "4,5 Вт / 1 Вт (удержание)",
        "power_230": "4,5 Вт / 1 Вт (удержание)",
    },
    (10, "q"): {
        "damper": "до 1,0 м²",
        "running": "&lt; 20 с (90°)",
        "noise": "макс. 55 дБ(А)",
        "shaft_len": "≥ 60 мм",
        "dimensions": "167,8 × 86,2 × 68 мм",
        "weight": "&lt; 1,1 кг",
        "power_24": "5 Вт / 1 Вт (удержание)",
        "power_230": "5 Вт / 1 Вт (удержание)",
    },
    (20, ""): {
        "damper": "до 2,0 м²",
        "running": "&lt; 150 с (90°)",
        "noise": "макс. 45 дБ(А)",
        "shaft_len": "≥ 60 мм",
        "dimensions": "191,8 × 103,4 × 68 мм",
        "weight": "&lt; 1,4 кг",
        "power_24": "4,5 Вт / 1 Вт (удержание)",
        "power_230": "4,5 Вт / 1 Вт (удержание)",
    },
    (20, "q"): {
        "damper": "до 2,0 м²",
        "running": "&lt; 20 с (90°)",
        "noise": "макс. 55 дБ(А)",
        "shaft_len": "≥ 60 мм",
        "dimensions": "191,8 × 103,4 × 68 мм",
        "weight": "&lt; 1,4 кг",
        "power_24": "8 Вт / 1 Вт (удержание)",
        "power_230": "8 Вт / 1 Вт (удержание)",
    },
    (40, ""): {
        "damper": "до 4,0 м²",
        "running": "&lt; 150 с (90°)",
        "noise": "макс. 45 дБ(А)",
        "shaft_len": "≥ 60 мм",
        "dimensions": "198,6 × 110,2 × 68 мм",
        "weight": "&lt; 1,5 кг",
        "power_24": "5 Вт / 1 Вт (удержание)",
        "power_230": "5 Вт / 1 Вт (удержание)",
    },
    (40, "q"): {
        "damper": "до 4,0 м²",
        "running": "&lt; 20 с (90°)",
        "noise": "макс. 55 дБ(А)",
        "shaft_len": "≥ 60 мм",
        "dimensions": "198,6 × 110,2 × 68 мм",
        "weight": "&lt; 1,5 кг",
        "power_24": "15 Вт / 3 Вт (удержание)",
        "power_230": "15 Вт / 3 Вт (удержание)",
    },
}

# HVD-…F (S/ST) — from ETL TORQUE_SPECS + RU manuals.
_HVDF = {
    3: {
        "damper": "до 0,3 м²",
        "running": "&lt; 75 с / возврат пружины &lt; 25 с",
        "weight": "&lt; 1,3 кг",
        "noise": ("макс. 45 дБ(А) при работе двигателя, макс. 62 дБ(А) при возврате пружины"),
        "shaft_len": "&gt; 50 мм",
        "dimensions": "132 × 88 × 59 мм",
        "power": "5 Вт под нагрузкой / 2 Вт в режиме удержания",
    },
    5: {
        "damper": "до 0,5 м²",
        "running": "&lt; 70 с / возврат пружины &lt; 20 с",
        "weight": "&lt; 1,5 кг",
        "noise": ("макс. 45 дБ(А) при работе двигателя, макс. 62 дБ(А) при возврате пружины"),
        "shaft_len": "&lt; 90 мм",
        "dimensions": "158 × 102 × 59 мм",
        "power": "5 Вт под нагрузкой / 3 Вт в режиме удержания",
    },
}
_HVDF_SHAFT_DIA = "квадратный 12×12 мм (втулки 8×8 и 10×10 мм)"

CONTROL_ONOFF = "вкл./выкл. (ON/OFF), 2- или 3-позиционное"
CONTROL_ANALOG = "пропорциональное (модулирующее)"
SIGNAL_YU = "0(2)...10 В= / 0(4)...20 мА (спецзаказ)"
# HVA-5UQ passport: voltage range only. Current 0(4)...20 мА is omitted.
SIGNAL_YU_HVA_UQ = "0(2)...10 В="
SIGNAL_Y_LABEL = "Упр. сигнал Y"
SIGNAL_U_LABEL = "Обратная связь U"
MANUAL_NONE = "Отсутствует / не предусмотрено"
MANUAL_LATCH = "Редуктор выводится из зацепления при помощи кнопки с самовозвратом, ручная блокировка"
ROTATION_SWITCH = "Выбирается с помощью переключателя"
ROTATION_HVA = "ползунком переключателя направления"
ANGLE_STOPS = "Макс. 95°, регулируется механическими упорами"
ANGLE_HVA = "Макс. 90°"
HUMIDITY_EN = "95 % относительной влажности, без конденсации / согласно EN 60730-1"
HUMIDITY_HV = "5…95 % относительной влажности, без конденсата / EN 60730-1"


@dataclass
class ParsedSku:
    sku: str
    series: str
    nm: int
    kind: str
    volt: str
    suffix: str
    speed: str = ""  # HVA: "" | "q" | "uq"; H81: body e.g. BV215A
    body: str = ""  # H81 body code
    kvs: str = ""
    ways: str = ""

    @property
    def analog(self) -> bool:
        if self.series == "HV" and self.kind == "HVA":
            return True
        return self.suffix in ("A", "AS")

    @property
    def has_aux(self) -> bool:
        if self.series == "HV":
            return self.suffix in ("S", "ST")
        return self.suffix in ("DS", "AS", "DST")

    @property
    def thermal(self) -> bool:
        if self.series == "HV":
            return self.suffix == "ST"
        return self.suffix == "DST"

    @property
    def filename(self) -> str:
        return f"{self.sku.lower()}.html"


@dataclass
class PassportSku:
    parsed: ParsedSku
    torque: str
    doc_title: str
    lead_heading: str
    lead_intro: str
    lead_items: list[str]
    ttx: dict[str, str]
    extra_elec: list[tuple[str, str]]
    aux_groups: int
    rotation_kind: str
    product_src: str
    wiring_src: str
    dims_src: str
    rot_src: str
    thermal_src: str
    mount_src: str
    wiring_caption: str
    notes: list[str] = field(default_factory=list)

    @property
    def sku(self) -> str:
        return self.parsed.sku

    @property
    def series(self) -> str:
        return self.parsed.series

    @property
    def filename(self) -> str:
        return self.parsed.filename

    @property
    def show_aux(self) -> bool:
        return self.parsed.has_aux

    @property
    def family_key(self) -> str:
        p = self.parsed
        if p.series == "H81":
            return p.kind
        if p.series == "HV" and p.kind == "HVA":
            return f"HVA{p.nm}{p.speed.upper()}"
        if p.series == "HV" and p.kind == "HVDF":
            return f"HVD{p.nm}F"
        return f"{p.series}{p.nm}{p.kind}"


def parse_sku(code: str) -> ParsedSku:
    raw = code.strip()
    from passport_h81 import build_h81_parsed, parse_h81_parts

    h81 = parse_h81_parts(raw)
    if h81 is not None:
        return build_h81_parsed(h81)
    match = _SKU_RE.match(raw)
    if match:
        series, nm, kind, volt, suffix = match.groups()
        sku = f"{series.upper()}{nm}{kind.upper()}{volt}-{suffix.upper()}"
        return ParsedSku(
            sku=sku,
            series=series.upper(),
            nm=int(nm),
            kind=kind.upper(),
            volt=volt,
            suffix=suffix.upper(),
        )
    hv = _HV_SKU_RE.match(raw)
    if not hv:
        raise ValueError(f"not a DA/SA/HV/H81 passport SKU: {code}")
    brand, volt, aux, nm_s, suffix_tag = hv.groups()
    brand_u = brand.upper()
    volt_u = volt
    aux_u = (aux or "").upper()
    nm = int(nm_s)
    tag = (suffix_tag or "").upper()
    if brand_u == "HVA":
        if tag == "F":
            raise ValueError(f"HVA SKU must not end with F: {code}")
        if tag == "UQ":
            speed_l = "uq"
        elif tag == "Q":
            speed_l = "q"
        else:
            speed_l = ""
        allowed_by_speed: dict[str, set[int]] = {
            "": {2, 5, 10, 20, 40},
            "q": {5, 8, 10, 20, 40},
            "uq": {5},
        }
        if nm not in allowed_by_speed.get(speed_l, set()):
            raise ValueError(f"HVA torque/speed not in passport scope: {code}")
        sku = f"HVA{volt_u}{aux_u}-{nm}{_HVA_SPEED_SUFFIX[speed_l]}"
        return ParsedSku(
            sku=sku,
            series="HV",
            nm=nm,
            kind="HVA",
            volt=volt_u,
            suffix=aux_u,
            speed=speed_l,
        )
    # HVD-…F only in this iteration
    if tag != "F":
        raise ValueError(f"expected HVD…F passport SKU: {code}")
    if aux_u not in ("S", "ST"):
        raise ValueError(f"HVD-F requires S or ST: {code}")
    if nm not in (3, 5):
        raise ValueError(f"HVD-F torque not in passport scope: {code}")
    sku = f"HVD{volt_u}{aux_u}-{nm}F"
    return ParsedSku(
        sku=sku,
        series="HV",
        nm=nm,
        kind="HVDF",
        volt=volt_u,
        suffix=aux_u,
        speed="",
    )


def published_sku_codes() -> list[str]:
    """Catalog-published DA/SA + HV (HVA/HVA-Q/HVD-F with manuals)."""
    codes: list[str] = []
    for nm in (2, 4, 6, 8, 16, 24, 32):
        for volt in ("24", "230"):
            for suf in ("D", "DS", "A", "AS"):
                codes.append(f"DA{nm}MU{volt}-{suf}")
    for nm in (5, 8, 16, 24):
        for volt in ("24", "230"):
            for suf in ("D", "DS", "A", "AS"):
                codes.append(f"DA{nm}MQU{volt}-{suf}")
    for nm in (3, 5, 10, 15, 20):
        for volt in ("24", "230"):
            for suf in ("D", "DS"):
                codes.append(f"DA{nm}FU{volt}-{suf}")
            if nm != 3 and volt == "24":
                codes.append(f"DA{nm}FU{volt}-A")
                codes.append(f"DA{nm}FU{volt}-AS")
    for nm in (7, 10, 15, 30):
        for volt in ("24", "230"):
            codes.append(f"SA{nm}MU{volt}-DS")
    for nm in (3, 5, 10, 15, 20):
        for volt in ("24", "230"):
            for suf in ("DS", "DST"):
                codes.append(f"SA{nm}FU{volt}-{suf}")
    # HV: HVA / HVA-Q / HVA-UQ / HVD-F (manuals under HV/assets/)
    for nm, speed in _HVA_PUBLISHED:
        speed_out = _HVA_SPEED_SUFFIX[speed]
        for volt in ("24", "230"):
            for aux in ("", "S"):
                codes.append(f"HVA{volt}{aux}-{nm}{speed_out}")
    for nm in (3, 5):
        for volt in ("24", "230"):
            for aux in ("S", "ST"):
                codes.append(f"HVD{volt}{aux}-{nm}F")
    from passport_h81 import published_h81_sku_codes

    codes.extend(published_h81_sku_codes())
    return codes


def _qty(text: str) -> str:
    return text.replace("<", "&lt;").replace(">", "&gt;").replace("≤", "≤")


# RU manual page 2. Key is (Nm, modulating). On/off and A/AS differ.
# DA3FU-D_DS, DA5FU-D_DS, DA5FU24-A_AS, DA10FU-D_DS, DA10FU24-A_AS.
_DAFU_RUNNING: dict[tuple[int, bool], str] = {
    (3, False): "< 75 с, время возврата пружины < 25 с",
    (5, False): "< 70 с, время возврата пружины < 20 с",
    (5, True): "< 100 с, время возврата пружины < 20 с",
    (10, False): "< 100 с, время возврата пружины < 25 с",
    (10, True): "< 110 с, время возврата пружины < 25 с",
    (15, False): "< 150 с, время возврата пружины < 25 с",
    (15, True): "< 150 с, время возврата пружины < 25 с",
    (20, False): "< 150 с, время возврата пружины < 25 с",
    (20, True): "< 150 с, время возврата пружины < 25 с",
}


def _dafu_running(nm: int, analog: bool) -> str:
    """Motor time and spring return for a DAFU passport lead line."""
    return _qty(_DAFU_RUNNING[(nm, analog)])


# RU manual page 2. Key is (Nm, modulating): DA10FU-D/DS uses 5/3 W,
# while DA10FU24-A/AS uses 6/1.5 W; DA15/20FU use 10/3 W in both editions.
_DAFU_POWER: dict[tuple[int, bool], str] = {
    (3, False): "5 Вт под нагрузкой / 2 Вт в режиме удержания",
    (5, False): "5 Вт под нагрузкой / 3 Вт в режиме удержания",
    (5, True): "5 Вт под нагрузкой / 3 Вт в режиме удержания",
    (10, False): "5 Вт под нагрузкой / 3 Вт в режиме удержания",
    (10, True): "6 Вт под нагрузкой / 1,5 Вт в режиме удержания",
    (15, False): "10 Вт под нагрузкой / 3 Вт в режиме удержания",
    (15, True): "10 Вт под нагрузкой / 3 Вт в режиме удержания",
    (20, False): "10 Вт под нагрузкой / 3 Вт в режиме удержания",
    (20, True): "10 Вт под нагрузкой / 3 Вт в режиме удержания",
}


def _dafu_power(nm: int, analog: bool) -> str:
    """Power consumption for the exact DAFU torque and control edition."""
    return _DAFU_POWER[(nm, analog)]


def format_power(raw: str) -> str:
    if "<br>" in raw:
        return raw
    if " / " not in raw:
        return _qty(raw)
    left, right = raw.split(" / ", 1)
    left = left.replace("(работа)", "при номинальном крутящем моменте")
    if "под нагрузкой" in left:
        left = left.replace("под нагрузкой", "при номинальном крутящем моменте")
    left = left.strip()
    if "в режиме удержания" not in right:
        right = right.replace("(удержание)", "в режиме удержания")
        if "удержание" in right and "в режиме" not in right:
            right = right.replace("удержание", "в режиме удержания")
    right = right.strip()
    return f"{_qty(left)}<br>{_qty(right)}"


def voltage_fields(volt: str) -> tuple[str, str, str]:
    if volt == "24":
        return (
            "AC/DC 24 В, 50/60 Гц",
            "III (безопасное сверхнизкое напряжение)",
            "AC/DC 24 В",
        )
    return (
        "AC 100…240 В, 50/60 Гц",
        "II (все изолировано / полная изоляция)",
        "AC 100…240 В",
    )


def _first_existing(folder: Path, names: list[str]) -> Path | None:
    for name in names:
        path = folder / name
        if path.is_file():
            return path
    return None


def asset_folder_name(p: ParsedSku) -> tuple[str, str]:
    """Return (series_dir, folder stem) under ``{DA,SA,HV}/assets/``."""
    analog = p.analog
    if p.series == "HV" and p.kind == "HVA":
        if p.speed == "uq":
            stem = f"hva-{p.nm}uq"
        elif p.speed == "q":
            stem = f"hva-{p.nm}q"
        else:
            stem = f"hva-{p.nm}"
        return "HV", stem
    if p.series == "HV" and p.kind == "HVDF":
        return "HV", f"hvd-{p.nm}f-s-st"
    if p.series == "DA" and p.kind == "MU":
        if p.nm == 2:
            return "DA", "da2mu-a-as" if analog else "da2mu-d-ds"
        if p.nm in (4, 6):
            return "DA", "da4-6mu-a-as" if analog else "da4-6mu-d-ds"
        if analog:
            return "DA", f"da8-16-24-32mu{p.volt}-a-as"
        return "DA", f"da8-16-24-32mu{p.volt}-d-ds"
    if p.series == "DA" and p.kind == "MQU":
        if p.nm == 5:
            return "DA", "da5mqu-a-as" if analog else "da5mqu-d-ds"
        if analog:
            return "DA", f"da8-16-24mqu{p.volt}-a-as"
        return "DA", "da8-16-24mqu230-d-ds"
    if p.series == "DA" and p.kind == "FU":
        if p.nm == 3:
            return "DA", "da3fu-d-ds"
        if p.nm == 5:
            return "DA", "da5fu-d-ds"
        if analog:
            return "DA", "da10-15-20fu24-a-as"
        return "DA", "da10-15-20fu24-230-d-ds"
    if p.series == "SA" and p.kind == "MU":
        return "SA", f"sa{p.nm}mu-ds-dst"
    if p.series == "SA" and p.kind == "FU":
        nm = 15 if p.nm == 20 else p.nm
        return "SA", f"sa{nm}fu-ds-dst"
    raise ValueError(f"no asset family for {p.sku}")


def rel_asset(
    series_dir: str,
    folder: str,
    name: str,
    *,
    at_root: bool = False,
    from_passports: bool = False,
) -> str:
    if at_root:
        return f"{series_dir}/assets/{folder}/{name}"
    if from_passports:
        return f"../assets/media/{series_dir}/{folder}/{name}"
    return f"assets/{folder}/{name}"


def reset_passport_media() -> None:
    media = ROOT / "passports" / "assets" / "media"
    if media.exists():
        shutil.rmtree(media)


def sync_passport_shared_assets() -> None:
    """Copy CSS/JS/logo/marks into passports/assets (standalone pack)."""
    src = ROOT / "assets"
    dest = ROOT / "passports" / "assets"
    dest.mkdir(parents=True, exist_ok=True)
    for name in (
        "passport-portrait.css",
        "passport-fit.js",
        "manual-constructor.js",
        "photo-crop-tool.js",
        "hoocon-logo.png",
    ):
        shutil.copy2(src / name, dest / name)
    marks_dest = dest / "marks"
    marks_dest.mkdir(exist_ok=True)
    for name in ("ce.svg", "eac.svg"):
        shutil.copy2(src / "marks" / name, marks_dest / name)


# SA5FU PDF crop: horizontal labels 100 / 80 / 5.2 are 180° vs the drawing.
_SA5FU_DIMS = ROOT / "SA" / "assets" / "sa5fu-ds-dst" / "dimensions.png"
_SA5FU_DIM_LABEL_BOXES: tuple[tuple[int, int, int, int], ...] = (
    (227, 15, 251, 28),
    (231, 41, 247, 53),
    (263, 595, 284, 606),
)
_SA5FU_DIMS_MARKER = "hoocon.upright_sa5fu_dims"


def upright_sa5fu_dimension_labels(path: Path | None = None) -> bool:
    """Rotate inverted SA5FU dim labels in place; skip if already marked."""
    from PIL import Image
    from PIL.PngImagePlugin import PngInfo

    dest = path or _SA5FU_DIMS
    if not dest.is_file():
        return False
    im = Image.open(dest)
    if im.info.get(_SA5FU_DIMS_MARKER) == "1":
        im.close()
        return False
    rgb = im.convert("RGB")
    for box in _SA5FU_DIM_LABEL_BOXES:
        patch = rgb.crop(box).transpose(Image.Transpose.ROTATE_180)
        rgb.paste(patch, (box[0], box[1]))
    meta = PngInfo()
    for key, val in im.info.items():
        if isinstance(val, str):
            meta.add_text(key, val)
    meta.add_text(_SA5FU_DIMS_MARKER, "1")
    im.close()
    rgb.save(dest, optimize=True, pnginfo=meta)
    return True


def stage_passport_media(src: Path) -> str:
    """Copy a family image into passports/assets/media; href from passports/DA|SA."""
    rel = src.resolve().relative_to(ROOT.resolve())
    parts = rel.parts
    if len(parts) >= 4 and parts[1] == "assets":
        dest_rel = Path("media") / parts[0] / parts[2] / src.name
    else:
        dest_rel = Path("media") / src.name
    dest = ROOT / "passports" / "assets" / dest_rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not dest.is_file() or dest.stat().st_mtime < src.stat().st_mtime:
        shutil.copy2(src, dest)
    return f"../assets/{dest_rel.as_posix()}"


def _mounting_safe_name(name: str) -> str:
    """Filenames with ``:`` break URLs; use hyphenated copies."""
    return name.replace(":", "-")


def sync_mounting_schemes() -> list[str]:
    """Copy mounting WebP from Yandex Disk into ``assets/mounting/``."""
    notes: list[str] = []
    MOUNTING_LOCAL.mkdir(parents=True, exist_ok=True)
    if not MOUNTING_SRC.is_dir():
        notes.append(f"нет папки монтажных схем: {MOUNTING_SRC}")
        return notes
    for src in sorted(MOUNTING_SRC.glob("*.webp")):
        # Skip archives / backups (``_archive-…``, ``*.bak…``).
        if src.name.startswith("_") or ".bak" in src.name.casefold():
            continue
        dest = MOUNTING_LOCAL / _mounting_safe_name(src.name)
        if not dest.is_file() or dest.stat().st_mtime < src.stat().st_mtime:
            shutil.copy2(src, dest)
            notes.append(f"mounting ← {src.name} → {dest.name}")
    return notes


def sync_wiring_schemes() -> list[str]:
    """Copy wiring prefix/SPDT WebP from Yandex Disk into ``assets/wiring/``."""
    notes: list[str] = []
    WIRING_LOCAL.mkdir(parents=True, exist_ok=True)
    if not WIRING_SRC.is_dir():
        notes.append(f"нет папки схем подключения: {WIRING_SRC}")
        return notes
    for src in sorted(WIRING_SRC.glob("*.webp")):
        # Mounting schemes sometimes land here by mistake (``hv-ms.webp``).
        if src.name.casefold().endswith("-ms.webp") or src.name.startswith("_"):
            continue
        dest = WIRING_LOCAL / _mounting_safe_name(src.name)
        if not dest.is_file() or dest.stat().st_mtime < src.stat().st_mtime:
            shutil.copy2(src, dest)
            notes.append(f"wiring ← {src.name} → {dest.name}")
    notes.extend(ensure_spdt1_10())
    return notes


def _flatten_wiring_on_white(im: Image.Image) -> Image.Image:
    """Yandex wiring WebP: тёмные линии на прозрачном → непрозрачный белый фон."""
    from PIL import Image

    rgba = im.convert("RGBA")
    bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
    return Image.alpha_composite(bg, rgba).convert("RGB")


def ensure_spdt1_10(*, force: bool = False) -> list[str]:
    """Ensure ``SPDT-1-10.webp`` exists: prefer Yandex, else DA2MU A/AS crop.

    Канон — ``схемы подключения/SPDT-1-10.webp`` (Belimo, прозрачный фон).
    Fallback — правый блок ``DA/assets/da2mu-a-as/wiring.png``.
    """
    notes: list[str] = []
    dest = WIRING_LOCAL / "SPDT-1-10.webp"
    yandex = WIRING_SRC / "SPDT-1-10.webp"
    if yandex.is_file():
        if force or not dest.is_file() or dest.stat().st_mtime < yandex.stat().st_mtime:
            shutil.copy2(yandex, dest)
            notes.append("wiring ← SPDT-1-10.webp (Yandex)")
        return notes
    if not force and dest.is_file():
        return notes
    src = ROOT / "DA" / "assets" / "da2mu-a-as" / "wiring.png"
    if not src.is_file():
        notes.append("нет SPDT-1-10 на Диске и нет da2mu-a-as/wiring.png")
        return notes
    import numpy as np
    from PIL import Image

    im = Image.open(src).convert("RGB")
    ink = np.asarray(im).mean(axis=2) < 200
    _h, w = ink.shape
    col = ink.sum(axis=0)
    gap_runs: list[tuple[int, int, int]] = []
    start = None
    for x in range(int(w * 0.45), w):
        empty = int(col[x]) < 5
        if empty and start is None:
            start = x
        elif not empty and start is not None:
            gap_runs.append((start, x - 1, x - start))
            start = None
    if start is not None:
        gap_runs.append((start, w - 1, w - start))
    inner = [g for g in gap_runs if g[1] < w - 40]
    if not inner:
        notes.append("SPDT-1-10: не найден разрыв перед aux в wiring.png")
        return notes
    gap = max(inner, key=lambda g: g[2])
    right = im.crop((gap[1] + 1, 0, w, _h))
    ri = np.asarray(right).mean(axis=2) < 200
    ys, xs = np.where(ri)
    if len(xs) == 0:
        notes.append("SPDT-1-10: пустой aux-кроп")
        return notes
    pad = 12
    aux = right.crop(
        (
            max(0, int(xs.min()) - pad),
            max(0, int(ys.min()) - pad),
            min(right.width, int(xs.max()) + pad),
            min(right.height, int(ys.max()) + pad),
        )
    )
    aux.save(dest, "WEBP", quality=95, method=6)
    notes.append("wiring ← SPDT-1-10.webp (fallback da2mu-a-as/wiring.png)")
    return notes


def wiring_prefix_stem(p: ParsedSku) -> str | None:
    """Safe stem (no ext) for Belimo-style prefix wiring WebP."""
    # HV: MU-style prefixes (no spring) for HVA; FU-style (spring) for HVD-F.
    if p.series == "HV":
        if p.kind == "HVA":
            return f"prefix-{p.volt}-A-AS"
        if p.kind == "HVDF":
            return f"prefix-{p.volt}FU-D-DS"
        return None
    if p.kind == "FU":
        if p.analog:
            return "prefix-24FU-A-AS" if p.volt == "24" else None
        return f"prefix-{p.volt}FU-D-DS"
    if p.analog:
        return f"prefix-{p.volt}-A-AS"
    return f"prefix-{p.volt}-D-DS"


def wiring_spdt_stem(p: ParsedSku) -> str | None:
    """Aux SPDT diagram stem, or None when SKU has no aux switches."""
    if not p.has_aux:
        return None
    if p.series == "HV":
        if p.kind == "HVA":
            return "SPDT-2-10-80"
        if p.kind == "HVDF":
            return "SPDT-2-5-85"
        return None
    if p.kind == "FU":
        if p.analog:
            return "SPDT-2-24-230FU-AS"
        return "SPDT-2-5-85"
    if p.series == "SA":
        return "SPDT-2-5-80"
    # DA2MU-DS/AS: one SPDT group (21–23, <10°).
    if p.kind == "MU" and p.nm == 2:
        return "SPDT-1-10"
    return "SPDT-2-10-80"


def _ensure_wiring_composite(prefix: Path, spdt: Path) -> Path:
    """Side-by-side prefix + SPDT on white; SPDT height ≈ prefix height."""
    from PIL import Image

    out = WIRING_LOCAL / f"{prefix.stem}+{spdt.stem}.webp"
    newer = max(prefix.stat().st_mtime, spdt.stat().st_mtime)
    if out.is_file() and out.stat().st_mtime >= newer:
        return out
    left = _flatten_wiring_on_white(Image.open(prefix))
    right = _flatten_wiring_on_white(Image.open(spdt))
    # Мелкий SPDT-1 (и др.) визуально догоняем по высоте до блока питания.
    if right.height > 0 and abs(left.height - right.height) / left.height > 0.08:
        scale = left.height / right.height
        right = right.resize(
            (max(1, round(right.width * scale)), left.height),
            Image.Resampling.LANCZOS,
        )
    gap = 24
    pad = 16
    h = max(left.height, right.height)
    w = left.width + gap + right.width
    canvas = Image.new("RGB", (w + pad * 2, h + pad * 2), (255, 255, 255))
    y_l = pad + (h - left.height) // 2
    y_r = pad + (h - right.height) // 2
    canvas.paste(left, (pad, y_l))
    canvas.paste(right, (pad + left.width + gap, y_r))
    canvas.save(out, "WEBP", quality=92, method=4)
    return out


def resolve_wiring(
    p: ParsedSku,
    abs_dir: Path,
    *,
    at_root: bool = False,
    from_passports: bool = False,
) -> tuple[str, list[str]]:
    """Prefer Yandex prefix/SPDT WebP; fall back to family ``wiring*.png``."""
    notes: list[str] = []

    def href_local(path: Path) -> str:
        if from_passports:
            dest = ROOT / "passports" / "assets" / "media" / "wiring" / path.name
            dest.parent.mkdir(parents=True, exist_ok=True)
            if not dest.is_file() or dest.stat().st_mtime < path.stat().st_mtime:
                shutil.copy2(path, dest)
            return f"../assets/media/wiring/{path.name}"
        if at_root:
            return f"assets/wiring/{path.name}"
        return f"../assets/wiring/{path.name}"

    def href_family(path: Path) -> str:
        if from_passports:
            return stage_passport_media(path)
        series_dir, folder = asset_folder_name(p)
        return rel_asset(
            series_dir,
            folder,
            path.name,
            at_root=at_root,
            from_passports=from_passports,
        )

    if p.series == "HV" and p.kind == "HVA" and p.speed == "uq":
        # Family board with the milliamp callouts removed. Shared prefix
        # WebP still carries 0(4)...20 mA for the other analog families.
        name = f"wiring-{p.volt}-s.png" if p.has_aux else f"wiring-{p.volt}.png"
        factory = abs_dir / name
        if factory.is_file():
            return href_family(factory), notes
        notes.append(f"нет {name}")

    if is_damu24_analog_8_32(p):
        # Generic prefix-24-A-AS has 4 terminals; factory PDF has 5 (3 = ⊥ Y/U).
        names = ["wiring-24-as.png"] if p.has_aux else ["wiring-24.png"]
        factory = _first_existing(abs_dir, names)
        if factory is not None:
            return href_family(factory), notes
        notes.append(f"нет {names[0]} — запусти fix_damu24_factory_assets.py")

    if is_damqu230_analog_8_24(p) and p.has_aux:
        # Shared SPDT-2-10-80 composite says AC250V; factory source — 230 V.
        factory = _first_existing(abs_dir, ["wiring-230-as.png"])
        if factory is not None:
            return href_family(factory), notes
        notes.append("нет wiring-230-as.png — запусти fix_damqu230_factory_assets.py")

    prefix_stem = wiring_prefix_stem(p)
    spdt_stem = wiring_spdt_stem(p)

    if prefix_stem:
        prefix_path = WIRING_LOCAL / f"{prefix_stem}.webp"
        if prefix_path.is_file():
            if spdt_stem:
                spdt_path = WIRING_LOCAL / f"{spdt_stem}.webp"
                if spdt_path.is_file():
                    comp = _ensure_wiring_composite(prefix_path, spdt_path)
                    return href_local(comp), notes
                notes.append(f"нет SPDT {spdt_stem}.webp — только prefix")
            return href_local(prefix_path), notes
        notes.append(f"нет wiring prefix {prefix_stem}.webp")

    wiring_names: list[str] = []
    if p.has_aux:
        wiring_names.append(f"wiring-{p.volt}-ds.png")
    wiring_names.extend([f"wiring-{p.volt}.png", "wiring.png"])
    wiring = _first_existing(abs_dir, wiring_names)
    if wiring is None:
        notes.append(f"нет wiring в {abs_dir.name}")
        return "", notes
    return href_family(wiring), notes


def mounting_stem_for(p: ParsedSku) -> tuple[str | None, str | None]:
    """Return (safe stem without ext, optional note) for mounting WebP."""
    if p.series == "DA" and p.kind == "MU":
        if p.nm == 2:
            return "da2mu-ms", None
        if p.nm in (4, 6):
            return "da4-6mu-ms", None
        if p.nm in (8, 16, 24, 32):
            return "da8-16-24mu-ms", None
    if p.series == "DA" and p.kind == "MQU":
        if p.nm == 5:
            return "da4-6mu-ms", "монтаж DA4/6MU (нет отдельной схемы DAMQU 5)"
        if p.nm in (8, 16, 24):
            return "da8-16-24mu-ms", "монтаж DA8/16/24MU (нет отдельной схемы DAMQU)"
    if p.series == "DA" and p.kind == "FU":
        if p.nm in (3, 5):
            stem = "da5fu-ms"
            note = "монтаж DA5FU (нет отдельной схемы DA3FU)" if p.nm == 3 else None
            return stem, note
        if p.nm in (10, 15, 20):
            return "da10-15-20fu-ms", None
    if p.series == "SA" and p.kind == "MU":
        if p.nm in (7, 10, 15):
            stem = "sa10mu-ms"
            note = None
            if p.nm == 7:
                note = "монтаж SA10MU (нет отдельной схемы SA7MU)"
            elif p.nm == 15:
                note = "монтаж SA10MU (нет отдельной схемы SA15MU)"
            return stem, note
        if p.nm == 30:
            return "sa30mu-ms", None
    if p.series == "SA" and p.kind == "FU":
        if p.nm in (3, 5):
            stem = "sa5fu-ms"
            note = "монтаж SA5FU (нет отдельной схемы SA3FU)" if p.nm == 3 else None
            return stem, note
        if p.nm in (10, 15, 20):
            return "sa10-15-20fu-ms", None
    if p.series == "HV" and p.kind == "HVDF":
        # Spring return, shaft 12×12, direction by mounting on the other side.
        # hv-ms is the HVA sheet (CW/CCW slider); HVD-F does not have that switch.
        return "sa5fu-ms", "монтаж SA5FU (пружинный возврат, вал 12×12)"
    if p.series == "HV" and p.kind == "HVA" and p.speed == "uq":
        # Shaft 10…20 / 10×10…20×20 and 5 Nm — not the shared hv-ms figures.
        return "hva-5uq-ms", None
    if p.series == "HV":
        return "hv-ms", None
    return None, f"нет монтажной схемы для {p.sku}"


def resolve_mounting(p: ParsedSku, *, at_root: bool = False, from_passports: bool = False) -> tuple[str, list[str]]:
    stem, note = mounting_stem_for(p)
    notes: list[str] = []
    if note:
        notes.append(note)
    if not stem:
        return "", notes
    local = MOUNTING_LOCAL / f"{stem}.webp"
    if not local.is_file():
        notes.append(f"нет файла {local.name}")
        return "", notes
    if from_passports:
        dest = ROOT / "passports" / "assets" / "media" / "mounting" / local.name
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not dest.is_file() or dest.stat().st_mtime < local.stat().st_mtime:
            shutil.copy2(local, dest)
        return f"../assets/media/mounting/{local.name}", notes
    if at_root:
        return f"assets/mounting/{local.name}", notes
    return f"../assets/mounting/{local.name}", notes


# DA/SA pack stems: ``da10:15:20fu-d:ds`` / ``sa3fu-ds`` (same rules as ETL).
_DA_SA_STEM_RE = re.compile(
    r"(?i)^"
    r"(?P<fam>da|sa)"
    r"(?P<nms>\d+(?::\d+)*)"
    r"(?P<series>fu|mu|mqu|eu)"
    r"(?P<volt>24|230)?"
    r"-(?P<eds>.+)$",
)
_PHOTO_NM_FALLBACK: dict[tuple[str, str], dict[int, int]] = {
    ("da", "mu"): {32: 24},
    ("da", "mqu"): {8: 10, 16: 10, 24: 10},
}
_DAFU_MOD_USES_ON_OFF_BODY_NM: frozenset[int] = frozenset({10, 15, 20})


@dataclass(frozen=True, slots=True)
class _DaSaPackShot:
    stem: str
    path: Path
    family: str
    nms: frozenset[int]
    series: str
    voltage: str | None
    editions: frozenset[str]


def _parse_da_sa_pack_stem(stem: str, path: Path) -> _DaSaPackShot | None:
    match = _DA_SA_STEM_RE.fullmatch((stem or "").strip())
    if match is None:
        return None
    nms = frozenset(int(part) for part in match.group("nms").split(":"))
    eds = frozenset(part.strip().casefold() for part in match.group("eds").split(":") if part.strip())
    if not eds:
        return None
    volt = match.group("volt")
    return _DaSaPackShot(
        stem=stem,
        path=path,
        family=match.group("fam").casefold(),
        nms=nms,
        series=match.group("series").casefold(),
        voltage=volt.casefold() if volt else None,
        editions=eds,
    )


def _da_sa_edition_score(shot: _DaSaPackShot, edition: str) -> int:
    eds = shot.editions
    if edition == "dst":
        if "ds" in eds and "dst" not in eds:
            return 3
        if "dst" in eds and "ds" not in eds:
            return 1
        if "ds" in eds:
            return 2
        return 0
    if edition in eds:
        return 2
    return 0


def _photo_edition_for_sku(p: ParsedSku) -> str:
    ed = p.suffix.casefold()
    if p.series == "DA" and p.kind == "FU" and p.nm in _DAFU_MOD_USES_ON_OFF_BODY_NM and ed in {"a", "as"}:
        return "ds"
    return ed


def _pick_da_sa_hero(p: ParsedSku, shots: list[_DaSaPackShot]) -> Path | None:
    fam = p.series.casefold()
    series = p.kind.casefold()
    fallback = _PHOTO_NM_FALLBACK.get((fam, series), {})
    nm = fallback.get(p.nm, p.nm)
    photo_ed = _photo_edition_for_sku(p)
    volt = p.volt.casefold() if p.volt else None
    best: _DaSaPackShot | None = None
    best_key: tuple[int, int] = (0, 0)
    for shot in shots:
        if shot.family != fam or nm not in shot.nms or shot.series != series:
            continue
        if shot.voltage is not None and volt is not None and shot.voltage != volt:
            continue
        if shot.voltage is not None and volt is None:
            continue
        ed_score = _da_sa_edition_score(shot, photo_ed)
        if ed_score == 0:
            continue
        volt_score = 1 if shot.voltage is not None else 0
        key = (ed_score, volt_score)
        if key > best_key:
            best_key = key
            best = shot
    return best.path if best else None


def _webp_index(root: Path) -> dict[str, Path]:
    """Basename (casefold, no ext) → path for ``*.webp`` in root."""
    out: dict[str, Path] = {}
    if not root.is_dir():
        return out
    for path in root.glob("*.webp"):
        out[path.stem.casefold()] = path
    return out


def _pick_hv_hero(p: ParsedSku, index: dict[str, Path]) -> Path | None:
    """Prefer exact SKU WebP (``HVA24S-5Q``), then the same-speed chassis.

    Do not borrow another speed: HVA-5UQ is a different body than HVA-5 / HVA-5Q
    (RU manual ``HVA-5UQ.pdf``).
    """
    exact = index.get(p.sku.casefold())
    if exact is not None:
        return exact
    if p.kind == "HVA":
        speed = p.speed.casefold()
        candidates = [
            f"hva-{p.nm}{speed}",
            f"HVA{p.volt}-{p.nm}{speed.upper()}",
            f"HVA{p.volt}S-{p.nm}{speed.upper()}",
        ]
        for stem in candidates:
            hit = index.get(stem.casefold())
            if hit is not None:
                return hit
        return None
    if p.kind == "HVDF":
        # Exact already tried; try same torque other aux / voltage.
        candidates = [
            f"HVD{p.volt}{p.suffix}-{p.nm}F",
            f"HVD{p.volt}S-{p.nm}F",
            f"HVD{p.volt}ST-{p.nm}F",
            f"HVD24{p.suffix}-{p.nm}F",
            f"HVD230{p.suffix}-{p.nm}F",
            f"HVD24S-{p.nm}F",
            f"HVD230S-{p.nm}F",
        ]
        for stem in candidates:
            hit = index.get(stem.casefold())
            if hit is not None:
                return hit
    return None


def find_hero_webp(p: ParsedSku) -> Path | None:
    """Studio product hero from ``media-webp`` (preferred over PDF crop)."""
    if not MEDIA_WEBP_SRC.is_dir():
        return None
    if p.series == "HV":
        return _pick_hv_hero(p, _webp_index(MEDIA_WEBP_SRC))
    shots: list[_DaSaPackShot] = []
    for path in sorted(MEDIA_WEBP_SRC.glob("*.webp")):
        parsed = _parse_da_sa_pack_stem(path.stem, path)
        if parsed is not None:
            shots.append(parsed)
    return _pick_da_sa_hero(p, shots)


def _flatten_hero_on_white(src: Path, dest: Path) -> None:
    """Transparent studio cutout → opaque white WebP for print."""
    from PIL import Image

    rgba = Image.open(src).convert("RGBA")
    bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
    out = Image.alpha_composite(bg, rgba).convert("RGB")
    dest.parent.mkdir(parents=True, exist_ok=True)
    out.save(dest, "WEBP", quality=92, method=4)


def stage_hero_webp(src: Path, *, from_passports: bool, at_root: bool) -> str:
    """Copy/flatten hero into local assets; return href for HTML."""
    safe = _mounting_safe_name(src.name)
    local = HEROES_LOCAL / safe
    if not local.is_file() or local.stat().st_mtime < src.stat().st_mtime or local.stat().st_size == 0:
        _flatten_hero_on_white(src, local)
    if from_passports:
        dest = ROOT / "passports" / "assets" / "media" / "heroes" / safe
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not dest.is_file() or dest.stat().st_mtime < local.stat().st_mtime:
            shutil.copy2(local, dest)
        return f"../assets/media/heroes/{safe}"
    if at_root:
        return f"assets/heroes/{safe}"
    return f"../assets/heroes/{safe}"


def resolve_images(
    p: ParsedSku, *, at_root: bool = False, from_passports: bool = False
) -> tuple[str, str, str, str, str, str, str, list[str]]:
    series_dir, folder = asset_folder_name(p)
    abs_dir = ROOT / series_dir / "assets" / folder
    notes: list[str] = []
    if p.kind == "MQU" and p.nm in (8, 16, 24) and not p.analog and p.volt == "24":
        notes.append("ассеты da8-16-24mqu230-d-ds (нет папки 24 V D/DS)")
    if p.kind == "FU" and p.series == "DA" and p.nm == 5 and p.analog:
        notes.append("ассеты da5fu-d-ds (нет папки A/AS)")
    if p.series == "SA" and p.kind == "FU" and p.nm == 20:
        notes.append("ассеты SA15FU (нет мануала SA20FU)")

    product_href = ""
    hero = find_hero_webp(p)
    if hero is not None:
        product_href = stage_hero_webp(hero, from_passports=from_passports, at_root=at_root)
        notes.append(f"hero ← media-webp/{hero.name}")
    else:
        product_names = ["product.png", "lead.png", f"{folder}_001.png"]
        # SA FU DS: product.png includes SAF72; use cropped product-ds.png.
        if p.series == "SA" and p.kind == "FU" and not p.thermal:
            product_names = ["product-ds.png", *product_names]
        product = _first_existing(abs_dir, product_names)
        if product is not None:
            if from_passports:
                product_href = stage_passport_media(product)
            else:
                product_href = rel_asset(
                    series_dir,
                    folder,
                    product.name,
                    at_root=at_root,
                    from_passports=from_passports,
                )
        else:
            notes.append(f"нет фото продукта в {folder} и media-webp")

    dims = _first_existing(abs_dir, ["dimensions.png"])
    wiring_src, wiring_notes = resolve_wiring(p, abs_dir, at_root=at_root, from_passports=from_passports)
    notes.extend(wiring_notes)
    rotation = _first_existing(abs_dir, ["rotation.png"])
    dip = _first_existing(abs_dir, ["dip-diagram.png"])
    thermal = _first_existing(abs_dir, ["thermal.png"]) if p.thermal else None

    def href(path: Path | None) -> str:
        if path is None:
            return ""
        if from_passports:
            return stage_passport_media(path)
        return rel_asset(
            series_dir,
            folder,
            path.name,
            at_root=at_root,
            from_passports=from_passports,
        )

    rot_kind = "none"
    rot_path: Path | None = None
    if rotation is not None:
        rot_kind = "switch"
        rot_path = rotation
    elif dip is not None:
        rot_kind = "dip"
        rot_path = dip

    if not wiring_src:
        notes.append(f"нет wiring в {folder}")
    if dims is None:
        notes.append(f"нет dimensions в {folder}")

    mount_src, mount_notes = resolve_mounting(p, at_root=at_root, from_passports=from_passports)
    notes.extend(mount_notes)

    return (
        product_href,
        wiring_src,
        href(dims),
        href(rot_path),
        href(thermal),
        mount_src,
        rot_kind,
        notes,
    )


def _control_label(p: ParsedSku) -> str:
    if p.analog:
        return CONTROL_ANALOG
    return CONTROL_ONOFF


def _aux_lead(p: ParsedSku, groups: int) -> str | None:
    if not p.has_aux:
        return None
    word = "группа" if groups == 1 else "группы"
    if p.series == "HV":
        tag = p.suffix  # S / ST
        line = f"Исполнение «{tag}» включает {groups} {word} вспомогательных переключателей"
        if p.thermal:
            line += "; «ST» — термодатчик SAF72 (датчик окружающей среды TS1 и датчик в канале TS2, 72 °C)"
        return line
    tag = "DS" if p.suffix in ("DS", "DST") else "AS"
    line = f"Исполнение «{tag}» включает {groups} {word} вспомогательных переключателей"
    if p.thermal:
        line += "; «DST» — термодатчик SAF72 (датчик окружающей среды TS1 и датчик в канале TS2, 72 °C)"
    return line


def _family_copy(p: ParsedSku) -> tuple[str, str, dict[str, str], int]:
    """doc_title, intro, ttx defaults, aux_groups."""
    voltage, prot, _short = voltage_fields(p.volt)
    base = {
        "voltage": voltage,
        "prot": prot,
        "wire": "0,5 мм²",
        "angle": ANGLE_STOPS,
        "position": "Механический указатель",
        "ambient": "–20…+50 °C",
        "storage": "–30…+80 °C",
        "humidity": HUMIDITY_EN,
        "shaft_len": "≥ 50 мм",
        "manual": MANUAL_LATCH,
        "rotation": ROTATION_SWITCH,
        "noise": "макс. 45 дБ(А)",
        "ip": "IP54",
    }
    if p.series == "DA" and p.kind == "MU":
        row = _DAMU[p.nm]
        if p.nm == 2:
            et = _DA2_ETALON
            power = et["power_24"] if p.volt == "24" else et["power_230"]
            base.update(
                {
                    "damper": et["damper"],
                    "running": et["running"],
                    "ip": et["ip"],
                    "dimensions": et["dimensions"],
                    "weight": et["weight"],
                    "shaft_len": et["shaft_len"],
                    "shaft_dia": et["shaft_dia"],
                    "noise": et["noise"],
                    "rotation": et["rotation"],
                    "manual": et["manual"],
                    "wire": et["wire"],
                    "power": power,
                }
            )
            return TITLE_NO_SPRING, INTRO_HVAC, base, 1
        power_key = "power_24" if p.volt == "24" else "power_230"
        base.update(
            {
                "damper": row["damper"],
                "running": _qty(row["running"]),
                "ip": row["ip"],
                "dimensions": row["dimensions"],
                "weight": _qty(row["weight"]),
                "shaft_dia": row["shaft_dia"],
                "power": format_power(row[power_key]),
            }
        )
        if is_damu24_analog_8_32(p):
            base.update(_DAMU24_ANALOG_FACTORY)
            if p.has_aux:
                base["aux_html"] = _DAMU24_AUX_HTML
        return TITLE_NO_SPRING, INTRO_HVAC, base, int(row["aux_groups"])
    if p.series == "DA" and p.kind == "MQU":
        row = _DAMQU[p.nm]
        base.update(
            {
                "damper": row["damper"],
                "running": _qty(row["running"]),
                "ip": "IP44",
                "dimensions": row["dimensions"],
                "weight": _qty(row["weight"]),
                "shaft_dia": row["shaft_dia"],
                "rotation": row["rotation"],
                "noise": row["noise"],
                "power": format_power(row["power"]),
            }
        )
        if is_damqu230_analog_8_24(p):
            base.update(_DAMQU230_ANALOG_FACTORY)
            if p.has_aux:
                base["aux_html"] = _DAMQU230_AUX_HTML
        return TITLE_FAST, INTRO_HVAC, base, 2
    if p.series == "DA" and p.kind == "FU":
        row = _DAFU[p.nm]
        base.update(
            {
                "damper": row["damper"],
                "running": _dafu_running(p.nm, p.analog),
                "ip": "IP54",
                "dimensions": row["dimensions"],
                "weight": _qty(row["weight"]),
                "shaft_dia": ("круглый 10…16 мм, квадратный 7×7…11×11 мм"),
                "shaft_len": "&gt; 50 мм",
                "storage": "–40…+70 °C",
                "humidity": "5…95 % относительной влажности",
                "rotation": "Для монтажа с противоположной стороны",
                "manual": MANUAL_NONE,
                "noise": ("макс. 45 дБ(А) при работе двигателя, макс. 62 дБ(А) при возврате пружины"),
                "power": format_power(_dafu_power(p.nm, p.analog)),
            }
        )
        return TITLE_SPRING, INTRO_SPRING, base, 2
    if p.series == "SA" and p.kind == "MU":
        row = _SAMU[p.nm]
        base.update(
            {
                "damper": row["damper"],
                "running": _qty(row["running"]),
                "ip": "IP54",
                "dimensions": row["dimensions"],
                "weight": row["weight"],
                "shaft_dia": "квадратный 12×12 мм",
                "shaft_len": _qty(row["shaft_len"]),
                "ambient": "–30…+50 °C",
                "rotation": "Для монтажа с противоположной стороны",
                "manual": "Металлическая рукоятка",
                "noise": row["noise"],
                "power": format_power(row["power"]),
            }
        )
        return TITLE_SMOKE, INTRO_SMOKE, base, 2
    if p.series == "SA" and p.kind == "FU":
        row = _SAFU[p.nm]
        base.update(
            {
                "damper": row["damper"],
                "running": _qty(row["running"]),
                "ip": "IP54",
                "dimensions": row["dimensions"],
                "weight": _qty(row["weight"]),
                "shaft_dia": ("квадратный 12×12 мм (доступны втулки 8×8, 10×10 мм)"),
                "shaft_len": _qty(row["shaft_len"]),
                "storage": "–40…+70 °C",
                "humidity": HUMIDITY_EN,
                "rotation": "Для монтажа с противоположной стороны",
                "manual": MANUAL_LATCH,
                "noise": row["noise"],
                "power": format_power(row["power"]),
            }
        )
        return TITLE_FIRE, INTRO_FIRE, base, 2
    if p.series == "HV" and p.kind == "HVA":
        row = _HVA[(p.nm, p.speed)]
        power_key = "power_24" if p.volt == "24" else "power_230"
        base.update(
            {
                "damper": row["damper"],
                "running": _qty(row["running"]),
                "ip": "IP54",
                "dimensions": row["dimensions"],
                "weight": _qty(row["weight"]),
                "shaft_dia": row.get("shaft_dia", _HVA_SHAFT_DIA),
                "shaft_len": _qty(row["shaft_len"]),
                "angle": ANGLE_HVA,
                "humidity": HUMIDITY_HV,
                "rotation": ROTATION_HVA,
                "manual": ("расцепление редуктора кнопкой, с самовозвратом"),
                "noise": row["noise"],
                "power": format_power(row[power_key]),
            }
        )
        if p.speed == "uq":
            # HVA-5UQ: 20 Вт — движение, 2 Вт — удержание.
            base["power"] = "20 Вт в режиме движения<br>2 Вт в режиме удержания"
            base["voltage_label"] = "Напряжение питания"
        if row.get("transformer"):
            base["transformer"] = row["transformer"]
        if p.speed == "uq" and p.has_aux:
            # HVA-5UQ.pdf: a 0–10°/10–90° on 21–23, b 0–80°/80–90° on 24–26.
            base["aux_html"] = _factory_aux_html(
                "Заводская настройка. Угол срабатывания устанавливается по требованию заказчика."
            )
        if p.speed == "uq":
            title = TITLE_ULTRA
        elif p.speed == "q":
            title = TITLE_FAST
        else:
            title = TITLE_NO_SPRING
        return title, INTRO_HVAC, base, 2
    if p.series == "HV" and p.kind == "HVDF":
        row = _HVDF[p.nm]
        base.update(
            {
                "damper": row["damper"],
                "running": _qty(row["running"]),
                "ip": "IP54",
                "dimensions": row["dimensions"],
                "weight": _qty(row["weight"]),
                "shaft_dia": _HVDF_SHAFT_DIA,
                "shaft_len": _qty(row["shaft_len"]),
                "storage": "–40…+70 °C",
                "humidity": HUMIDITY_HV,
                "rotation": "для монтажа с противоположной стороны",
                "manual": MANUAL_LATCH,
                "noise": row["noise"],
                "power": format_power(row["power"]),
            }
        )
        return TITLE_HVDF, INTRO_HVDF, base, 2
    raise ValueError(p.sku)


def wiring_caption(p: ParsedSku, wiring_src: str, volt_short: str) -> str:
    """Short caption under the wiring frame (page 2 is tight with aux)."""
    from_yandex = "/wiring/" in wiring_src or "prefix-" in wiring_src
    if p.analog:
        head = f"Модулирующее · питание {volt_short}."
    elif from_yandex:
        head = f"2-/3-позиционное · питание {volt_short}."
    elif f"wiring-{p.volt}" in wiring_src:
        head = f"2-/3-позиционное · питание {volt_short}."
    else:
        head = f"Схема семейства · питание {volt_short}."
    lines = [head]
    if p.has_aux:
        if "SPDT-1" in wiring_src:
            lines.append("Справа — вспомогательный переключатель.")
        elif "+SPDT-" in wiring_src or "SPDT-" in wiring_src or "-as." in wiring_src:
            lines.append("Справа — вспомогательные переключатели.")
        elif "-ds." in wiring_src:
            lines.append("Справа — вспомогательный переключатель.")
        # else: no aux diagram on frame — covered in lead list.
    return "<br>\n          ".join(lines)


def lead_heading(p: ParsedSku, torque: str) -> str:
    if p.kind == "HVA" and p.speed == "uq":
        # «5 Нм, сверхбыстрого…» обрывается: нет подлежащего.
        return f"Электропривод сверхбыстрого срабатывания, пропорциональное управление {p.nm} Нм"
    nm = torque.replace(" Нм", "")
    bits = [f"{nm} Нм"]
    if p.kind == "MQU" or (p.kind == "HVA" and p.speed == "q"):
        bits.append("ускоренного срабатывания")
    if p.analog:
        bits.append("пропорциональное (модулирующее)")
    else:
        bits.append("вкл./выкл. (ON/OFF)")
    if p.thermal:
        bits.append("SAF72")
    return ", ".join(bits)


def build_spec(code: str, *, at_root: bool = False, from_passports: bool = False) -> PassportSku:
    from passport_h81 import build_h81_spec, parse_h81_parts

    if parse_h81_parts(code) is not None:
        return build_h81_spec(code, from_passports=from_passports)
    p = parse_sku(code)
    title, intro, ttx, aux_groups = _family_copy(p)
    (
        product_src,
        wiring_src,
        dims_src,
        rot_src,
        thermal_src,
        mount_src,
        rot_kind,
        notes,
    ) = resolve_images(p, at_root=at_root, from_passports=from_passports)
    _voltage, _prot, volt_short = voltage_fields(p.volt)
    voltage_label = ttx.get("voltage_label", "Номинальное напряжение")
    items = [
        f"Крутящий момент: {p.nm} Нм",
        f"Время поворота: {ttx['running']}",
        f"{voltage_label}: {volt_short}",
        f"Управление: {_control_label(p)}",
    ]
    aux_line = _aux_lead(p, aux_groups)
    if aux_line:
        items.append(aux_line)
    extra_elec: list[tuple[str, str]] = []
    transformer = ttx.get("transformer")
    if transformer:
        extra_elec.append(("Расчётная мощность", transformer))
    if p.analog:
        signal = SIGNAL_YU
        if p.series == "HV" and p.kind == "HVA" and p.speed == "uq":
            signal = SIGNAL_YU_HVA_UQ
        extra_elec.append((SIGNAL_Y_LABEL, signal))
        extra_elec.append((SIGNAL_U_LABEL, signal))
    if is_damu24_analog_8_32(p):
        extra_elec.extend(_DAMU24_ANALOG_ELEC)
    if is_damqu230_analog_8_24(p):
        extra_elec.extend(_DAMQU230_ANALOG_ELEC)
    ttx["moment"] = f"{p.nm} Нм"
    return PassportSku(
        parsed=p,
        torque=f"{p.nm} Нм",
        doc_title=title,
        lead_heading=lead_heading(p, f"{p.nm} Нм"),
        lead_intro=intro,
        lead_items=items,
        ttx=ttx,
        extra_elec=extra_elec,
        aux_groups=aux_groups,
        rotation_kind=rot_kind,
        product_src=product_src,
        wiring_src=wiring_src,
        dims_src=dims_src,
        rot_src=rot_src,
        thermal_src=thermal_src,
        mount_src=mount_src,
        wiring_caption=wiring_caption(p, wiring_src, volt_short),
        notes=notes,
    )


def all_specs(*, at_root: bool = False, from_passports: bool = False) -> list[PassportSku]:
    return [build_spec(code, at_root=at_root, from_passports=from_passports) for code in published_sku_codes()]

"""H8101 / H8102 electric ball-valve passport specs from EN PDF.

Source: ``_инструкции-pdf/EN/Electric ball valve.pdf`` (H8101 general /
H8102 fast-running). RU copy follows Belimo glossary
(``_docs/tech-copy-belimo-ru.md``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from manuals_paths import manuals_ru_root

if TYPE_CHECKING:
    from passport_skus import ParsedSku, PassportSku

ROOT = manuals_ru_root()
MEDIA = ROOT / "passports" / "assets" / "media" / "H81"

# Canonical passport layout (constructor refs DN15 / 24 V: *-constructor.html).
H81_LAYOUT_REV = "valve-p4-attention"

# Image slot heights (mm) × scale — constructor etalons DN15 / 24 V:
# A/AS → h8101-bv215a-24a(s)-constructor.html; D/DS → …-24d(ds)-constructor.html
H81_SLOT_SIZES_ANALOG: dict[str, tuple[float, float]] = {
    "product": (68, 1.0),
    "lead": (24, 1.0),
    "wiring": (51.6, 1.0),
    "dimensions": (90, 1.0),
    "mounting": (44, 1.0),
}

H81_SLOT_SIZES_ONOFF: dict[str, tuple[float, float]] = {
    "product": (68, 1.0),
    "lead": (24, 1.0),
    "wiring": (50.3, 1.0),
    "dimensions": (90, 1.0),
    "mounting": (44, 1.0),
}

H81_SLOT_SIZES_ANALOG_AUX: dict[str, tuple[float, float]] = {
    "product": (68, 1.0),
    "lead": (24, 1.0),
    "wiring": (58, 1.0),
    "dimensions": (44, 1.0),
    "mounting": (40, 1.0),
}

H81_SLOT_SIZES_ONOFF_AUX: dict[str, tuple[float, float]] = {
    "product": (68, 1.0),
    "lead": (24, 1.0),
    "wiring": (50.3, 1.0),
    "dimensions": (44, 1.0),
    "mounting": (40, 1.0),
}

# Back-compat aliases (analog / no-aux).
H81_SLOT_SIZES = H81_SLOT_SIZES_ANALOG
H81_SLOT_SIZES_WITH_AUX = H81_SLOT_SIZES_ANALOG_AUX


def h81_slot_sizes(parsed) -> dict[str, tuple[float, float]]:
    """Slot map for one H81 SKU (A/AS/D/DS)."""
    if parsed.has_aux:
        return H81_SLOT_SIZES_ANALOG_AUX if parsed.analog else H81_SLOT_SIZES_ONOFF_AUX
    return H81_SLOT_SIZES_ANALOG if parsed.analog else H81_SLOT_SIZES_ONOFF


_H81_RE = re.compile(
    r"(?i)^(?P<kit>h81(?:01|02))-"
    r"(?P<body>bv(?P<ways>[23])(?P<dn>15|20|25|32|40|50)(?P<kv>[a-e]))-"
    r"(?P<volt>24|230)(?P<ctrl>as|a|ds|d)$",
)

# Kvs letter → value (м³/ч), EN PDF Technical Data Sheet.
_KVS: dict[tuple[int, str], str] = {
    (15, "A"): "1,6",
    (15, "B"): "2,5",
    (15, "C"): "4,0",
    (15, "D"): "6,3",
    (15, "E"): "10,1",
    (20, "A"): "1,6",
    (20, "B"): "2,5",
    (20, "C"): "4,0",
    (20, "D"): "6,3",
    (20, "E"): "10,1",
    (25, "A"): "10",
    (25, "B"): "16",
    (32, "A"): "16",
    (32, "B"): "25",
    (40, "A"): "25",
    (40, "B"): "40",
    (50, "A"): "40",
    (50, "B"): "63",
}

# Overall dimensions from EN PDF page 2 (mm). L1 only for 3-way.
# body stem BV2xx / BV3xx without Kvs letter.
_DIMS: dict[str, tuple[str, str, str, str, str, str | None]] = {
    # G, H, H1, L, S, L1
    "BV215": ("G 1/2", "136", "39", "60", "25", None),
    "BV220": ("G 3/4", "140", "43", "68", "32", None),
    "BV225": ("G 1", "144", "47", "89", "39", None),
    "BV232": ("G 1-1/4", "149", "52", "102,5", "48", None),
    "BV240": ("G 1-1/2", "154", "57", "113", "56", None),
    "BV250": ("G 2", "159", "62", "127", "70", None),
    "BV315": ("G 1/2", "136", "39", "60", "25", "30"),
    "BV320": ("G 3/4", "140", "43", "67", "32", "33"),
    "BV325": ("G 1", "144", "47", "89", "39", "47"),
    "BV332": ("G 1-1/4", "149", "52", "98", "48", "50"),
    "BV340": ("G 1-1/2", "154", "57", "106,5", "55", "53"),
    "BV350": ("G 2", "159", "62", "122,5", "70", "70"),
}

_BODIES: tuple[str, ...] = tuple(
    f"BV{ways}{dn}{kv}"
    for ways in ("2", "3")
    for dn, letters in (
        (15, "ABCDE"),
        (20, "ABCDE"),
        (25, "AB"),
        (32, "AB"),
        (40, "AB"),
        (50, "AB"),
    )
    for kv in letters
)

CONTROL_ONOFF = "вкл./выкл. (ON/OFF), 2- или 3-позиционное"
CONTROL_ANALOG = "пропорциональное (модулирующее)"
SIGNAL_YU = "0(2)...10 В= / 0(4)...20 мА (спецзаказ)"


def intro_h81(parts: H81Parts) -> str:
    """Expanded RU purpose text (EN manual sense; Belimo terms; no steam).

    Medium matches catalog canon (cold/hot water; glycol on special order).
    Per-SKU: series, ways, control. Factory kit wording — not «HV reset».
    """
    series_bit = "ускоренного срабатывания (H8102)" if parts.kit == "H8102" else "стандартной серии (H8101)"
    if parts.ctrl in ("A", "AS"):
        control_bit = "пропорциональным (модулирующим) управлением (0…10&nbsp;В=; ток — спецзаказ)"
    else:
        control_bit = "управлением вкл./выкл. (ON/OFF) и 2- или 3-позиционным режимом"
    return (
        f"Электрический шаровой кран {parts.ways} DN&nbsp;{parts.dn} "
        f"{series_bit} для систем отопления, вентиляции и кондиционирования "
        f"(HVAC): по сигналу контроллера регулирует расход холодной и горячей "
        f"воды (раствор этиленгликоля ≤&nbsp;50&nbsp;% — по спецзаказу). "
        f"Корпус — кованая латунь высокой прочности, соединение — внутренняя "
        f"резьба (DN&nbsp;15…50; 2- и 3-ходовые исполнения). Заводской комплект "
        f"корпус + электропривод с {control_bit}; допускается поставка "
        f"в сборе или монтаж привода на объекте."
    )


TITLE_H8101 = "Электрический шаровой кран (стандартная серия H8101)"
TITLE_H8102 = "Электрический шаровой кран ускоренного срабатывания (серия H8102)"

ATTENTION_H81 = """\
        1. Запрещается использовать электрический шаровой кран вне указанной
        области применения, особенно в авиационной технике.<br>
        2. Вскрытие корпуса привода разрешено только производителю. Внутри нет
        компонентов, которые пользователь может заменять или ремонтировать.<br>
        3. Устройство содержит электрические и электронные компоненты, в связи с
        чем недопустима утилизация вместе с бытовыми отходами. Необходимо
        соблюдать все действующие правила и инструкции, относящиеся к данной
        конкретной местности."""

# Prose + angle tables for aux — once as HTML (not duplicated on the photo).
AUX_INTRO_H81 = (
    "На электроприводе шарового крана установлены два вспомогательных "
    "концевых выключателя: при достижении приводом заданного угла поворота "
    "они выдают сигнал обратной связи. Углы срабатывания настраиваются по "
    "указаниям руководства по монтажу."
)

AUX_TABLE_H81 = f"""\
            <div class="gost-aux scheme-block">
              <h2 class="banner">Вспомогательные переключатели</h2>
              <p class="aux-note">{AUX_INTRO_H81}</p>
              <table class="data-table">
                <tbody>
                  <tr>
                    <td>Переключатель a</td>
                    <td>Клеммы 21, 22</td>
                    <td>Клеммы 21, 23</td>
                  </tr>
                  <tr>
                    <td>0–10°</td>
                    <td>Замкнуто</td>
                    <td>Разомкнуто</td>
                  </tr>
                  <tr>
                    <td>10–90°</td>
                    <td>Разомкнуто</td>
                    <td>Замкнуто</td>
                  </tr>
                  <tr>
                    <td>Переключатель b</td>
                    <td>Клеммы 24, 25</td>
                    <td>Клеммы 24, 26</td>
                  </tr>
                  <tr>
                    <td>0–80°</td>
                    <td>Разомкнуто</td>
                    <td>Замкнуто</td>
                  </tr>
                  <tr>
                    <td>80–90°</td>
                    <td>Замкнуто</td>
                    <td>Разомкнуто</td>
                  </tr>
                </tbody>
              </table>
              <p class="aux-note">
                Угол срабатывания переключателя устанавливается по требованию
                заказчика.
              </p>
            </div>
"""


def _dip_html(
    *,
    states: tuple[bool, bool, bool, bool],
    highlight: int | None = None,
    compact: bool = False,
    foot_label: str | None = None,
) -> str:
    """HTML/CSS 4-way DIP block; True = ON (slider up toward «ON»).

    ``highlight`` — 1-based switch index to emphasize (others muted).
    ``compact`` — smaller block for table cells.
    ``foot_label`` — optional OFF/ON caption under the block.
    """
    slots = []
    for i, on in enumerate(states):
        pos = "on" if on else "off"
        focus = " dip-slot-focus" if highlight == i + 1 else ""
        mute = " dip-slot-mute" if highlight is not None and highlight != i + 1 else ""
        focus_on = " dip-slot-focus-on" if highlight == i + 1 and on else ""
        focus_off = " dip-slot-focus-off" if highlight == i + 1 and not on else ""
        slots.append(
            f'                <div class="dip-slot{focus}{focus_on}{focus_off}{mute}">\n'
            f'                  <div class="dip-slider {pos}"></div>\n'
            f'                  <span class="dip-slot-num">{i + 1}</span>\n'
            f"                </div>"
        )
    slots_html = "\n".join(slots)
    size = " dip-block-compact" if compact else ""
    if highlight is not None:
        state_word = "ON" if states[highlight - 1] else "OFF"
        label = f' aria-label="DIP: переключатель {highlight} {state_word}"'
    else:
        label = ' aria-label="DIP-переключатель"'
    foot = ""
    if foot_label:
        foot = f'\n              <div class="dip-foot-label">{foot_label}</div>'
    return f"""\
            <div class="dip-block{size}" role="img"{label}>
              <div class="dip-on-label">ON</div>
              <div class="dip-slots">
{slots_html}
              </div>{foot}
            </div>"""


def _dip_cell(*, switch: int, on: bool, caption: str) -> str:
    """Table cell: mini DIP for one switch position + caption.

    Block always shows ON (top) / OFF (bottom) as slider orientation;
    state is the slider position + focus color.
    """
    states = tuple(i == switch - 1 and on for i in range(4))
    return (
        f'<div class="dip-cell">'
        f"{_dip_html(states=states, highlight=switch, compact=True, foot_label='OFF')}"
        f'<span class="dip-cell-cap">{caption}</span>'
        f"</div>"
    )


DIP_COPY_H81 = f"""\
          <p class="dip-lead">Направление вращения и режим сигналов Y / U задаются
            четырьмя DIP-переключателями на приводе.</p>
          <div class="dip-factory">
{_dip_html(states=(False, False, False, False))}
            <div class="dip-factory-note">
              <strong>Заводская установка — все OFF</strong>
              (ползунки внизу): вход Y и обратная связь U —
              0…10&nbsp;В=; при росте сигнала — вращение
              <em>по часовой стрелке</em>.
              <br>Ползунок <strong>вверху</strong> (к подписи ON) —
              положение ON; <strong>внизу</strong> — OFF.
            </div>
          </div>
          <table class="data-table dip-table">
            <thead>
              <tr>
                <th>№</th>
                <th>Назначение</th>
                <th>Положение OFF</th>
                <th>Положение ON</th>
              </tr>
            </thead>
            <tbody>
              <tr>
                <td class="dip-num">1</td>
                <td>Обратная связь U</td>
                <td>{_dip_cell(switch=1, on=False, caption="напряжение 0(2)…10&nbsp;В=")}</td>
                <td>{_dip_cell(switch=1, on=True, caption="ток 0(4)…20&nbsp;мА")}</td>
              </tr>
              <tr>
                <td class="dip-num">2</td>
                <td>Начало диапазона Y</td>
                <td>{_dip_cell(switch=2, on=False, caption="0…10&nbsp;В= или 0…20&nbsp;мА")}</td>
                <td>{_dip_cell(switch=2, on=True, caption="2…10&nbsp;В= или 4…20&nbsp;мА")}</td>
              </tr>
              <tr>
                <td class="dip-num">3</td>
                <td>Тип сигнала Y</td>
                <td>{_dip_cell(switch=3, on=False, caption="напряжение")}</td>
                <td>{_dip_cell(switch=3, on=True, caption="ток")}</td>
              </tr>
              <tr>
                <td class="dip-num">4</td>
                <td>Направление вращения</td>
                <td>{
    _dip_cell(
        switch=4,
        on=False,
        caption="заводское (по часовой при росте сигнала)",
    )
}</td>
                <td>{_dip_cell(switch=4, on=True, caption="инверсия направления")}</td>
              </tr>
            </tbody>
          </table>
          <p class="aux-note">Токовый режим 0(4)…20&nbsp;мА — по спецзаказу.</p>"""


@dataclass(frozen=True, slots=True)
class H81Parts:
    """Parsed H8101/H8102 edition fields."""

    sku: str
    kit: str
    body: str
    dn: int
    ways: str
    kvs: str
    volt: str
    ctrl: str


def parse_h81_parts(code: str) -> H81Parts | None:
    """Parse an H8101/H8102 kit SKU, or return None."""
    match = _H81_RE.fullmatch((code or "").strip())
    if match is None:
        return None
    dn = int(match.group("dn"))
    kv = match.group("kv").upper()
    kvs = _KVS.get((dn, kv))
    if kvs is None:
        return None
    ways_n = match.group("ways")
    ways = "2-ходовый" if ways_n == "2" else "3-ходовый"
    kit = match.group("kit").upper()
    body = match.group("body").upper()
    volt = match.group("volt")
    ctrl = match.group("ctrl").upper()
    sku = f"{kit}-{body}-{volt}{ctrl}"
    return H81Parts(
        sku=sku,
        kit=kit,
        body=body,
        dn=dn,
        ways=ways,
        kvs=kvs,
        volt=volt,
        ctrl=ctrl,
    )


def published_h81_sku_codes() -> list[str]:
    """All H8101/H8102 brass kit editions (576 SKUs)."""
    codes: list[str] = []
    for kit in ("H8101", "H8102"):
        for body in _BODIES:
            for volt in ("24", "230"):
                for ctrl in ("A", "AS", "D", "DS"):
                    codes.append(f"{kit}-{body}-{volt}{ctrl}")
    return codes


def _voltage_fields(volt: str) -> tuple[str, str, str]:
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


def _power_line(kit: str, dn: int) -> str:
    """Running / standby from EN PDF actuator tables."""
    if kit == "H8101":
        if dn <= 25:
            run = "3 Вт"
        else:
            run = "4,5 Вт"
    else:
        if dn <= 25:
            run = "3,5 Вт"
        else:
            run = "5 Вт"
    return f"{run} при номинальном крутящем моменте<br>0,5 Вт в режиме удержания"


def _running_time(kit: str, dn: int) -> str:
    if kit == "H8102":
        return "&lt; 20 с (на угол 90°)"
    if dn <= 25:
        return "&lt; 60 с (на угол 90°)"
    return "&lt; 90 с (на угол 90°)"


def _dims_for_body(body: str) -> tuple[str, str, str, str, str, str | None]:
    stem = re.sub(r"[A-E]$", "", body, flags=re.I)
    row = _DIMS.get(stem.upper())
    if row is None:
        raise ValueError(f"no dimensions for body {body}")
    return row


def _media_href(name: str, *, from_passports: bool) -> str:
    rel = f"media/H81/{name}"
    if from_passports:
        return f"../assets/{rel}"
    return f"passports/assets/{rel}"


def build_h81_parsed(parts: H81Parts) -> ParsedSku:
    """Map H81 parts onto the shared ParsedSku shape."""
    from passport_skus import ParsedSku

    return ParsedSku(
        sku=parts.sku,
        series="H81",
        nm=parts.dn,
        kind=parts.kit,
        volt=parts.volt,
        suffix=parts.ctrl,
        speed=parts.body,
        body=parts.body,
        kvs=parts.kvs,
        ways=parts.ways,
    )


def build_h81_spec(
    code: str,
    *,
    from_passports: bool = False,
) -> PassportSku:
    """Build a passport spec for one H8101/H8102 SKU."""
    from passport_skus import PassportSku

    parts = parse_h81_parts(code)
    if parts is None:
        raise ValueError(f"not an H8101/H8102 passport SKU: {code}")
    p = build_h81_parsed(parts)
    voltage, prot, volt_short = _voltage_fields(parts.volt)
    g, h, h1, length, s, l1 = _dims_for_body(parts.body)
    analog = parts.ctrl in ("A", "AS")
    has_aux = parts.ctrl in ("AS", "DS")
    running = _running_time(parts.kit, parts.dn)
    power = _power_line(parts.kit, parts.dn)
    control = CONTROL_ANALOG if analog else CONTROL_ONOFF
    title = TITLE_H8102 if parts.kit == "H8102" else TITLE_H8101
    speed_bit = "ускоренного срабатывания" if parts.kit == "H8102" else "стандартная серия"
    lead_bits = [f"DN {parts.dn}", speed_bit]
    if analog:
        lead_bits.append("пропорциональное (модулирующее)")
    else:
        lead_bits.append("вкл./выкл. (ON/OFF)")
    lead_heading = ", ".join(lead_bits)

    items = [
        f"DN {parts.dn}, {parts.ways}, Kvs {parts.kvs} м³/ч",
        f"Время поворота: {running}",
        f"Номинальное напряжение: {volt_short}",
        f"Управление: {control}",
        f"Соединение: внутренняя резьба {g}, PN20",
        "Макс. рабочий перепад давления: 0,35 МПа",
    ]
    # Aux: one HTML block on page 2 (+ diagram-only photo on page 3).
    # Do not repeat «2 группы…» in lead / wiring caption.

    dims_parts = [
        f"H {h} мм",
        f"H1 {h1} мм",
        f"L {length} мм",
        f"S {s} мм",
    ]
    if l1:
        dims_parts.append(f"L1 {l1} мм")
    dimensions = ", ".join(dims_parts)

    ttx: dict[str, str] = {
        "layout": "valve",
        "voltage": voltage,
        "prot": prot,
        "power": power,
        "wire": "0,5 мм²",
        "dn": f"DN {parts.dn}",
        "ways": parts.ways,
        "kvs": f"{parts.kvs} м³/ч",
        "angle": "Макс. 90°",
        "running": running,
        "manual": "Есть (рукоятка ручного управления)",
        "diff_pressure": "0,35 МПа",
        "pressure": "PN20",
        "thread": f"внутренняя резьба {g}",
        "material": "Латунь (ковка)",
        "medium": ("холодная и горячая вода (этиленгликоль ≤ 50 % — спецзаказ); –9…+95 °C"),
        "ip": "IP54",
        "ambient": "–20…+50 °C",
        "storage": "–30…+80 °C",
        "humidity": ("95 % относительной влажности, без конденсации / согласно EN 60730-1"),
        "dimensions": dimensions,
        "thread_g": g,
        "dim_h": f"{h} мм",
        "dim_h1": f"{h1} мм",
        "dim_l": f"{length} мм",
        "dim_s": f"{s} мм",
        "dim_l1": f"{l1} мм" if l1 else "—",
        "moment": f"DN {parts.dn}",
        "position": "Механический указатель",
        "kit_label": "Электрический шаровой кран",
        "attention": ATTENTION_H81,
        # Aux copy lives on page 3 with the diagram (page 2 ТТХ is already dense).
        "page3_aux_html": AUX_TABLE_H81 if has_aux else "",
    }

    extra_elec: list[tuple[str, str]] = []
    if analog:
        extra_elec.append(("Управляющий сигнал Y", SIGNAL_YU))
        extra_elec.append(("Обратная связь U", SIGNAL_YU))

    product_src = _media_href("product.png", from_passports=from_passports)
    wiring_name = "wiring-mod.png" if analog else "wiring-onoff.png"
    wiring_src = _media_href(wiring_name, from_passports=from_passports)
    dims_src = _media_href("dimensions.png", from_passports=from_passports)
    rot_src = ""
    mount_src = ""
    # DIP: one HTML block (factory SVG + table) — no separate icon strip.
    if has_aux:
        mount_src = _media_href("aux.png", from_passports=from_passports)

    if analog:
        wiring_caption = f"Пропорциональное (0…10&nbsp;В=) · питание {volt_short}."
    else:
        wiring_caption = f"Открыто/закрыто и 3-позиционное · питание {volt_short}."

    notes: list[str] = []
    for name in ("product.png", wiring_name, "dimensions.png"):
        if not (MEDIA / name).is_file():
            notes.append(f"missing {name}")
    if has_aux and not (MEDIA / "aux.png").is_file():
        notes.append("missing aux.png")

    return PassportSku(
        parsed=p,
        torque=f"DN {parts.dn}",
        doc_title=title,
        lead_heading=lead_heading,
        lead_intro=intro_h81(parts),
        lead_items=items,
        ttx=ttx,
        extra_elec=extra_elec,
        # Page-2 GOST aux footer off — full aux HTML is on page 3.
        aux_groups=0,
        rotation_kind="dip" if analog else "none",
        product_src=product_src,
        wiring_src=wiring_src,
        dims_src=dims_src,
        rot_src=rot_src,
        thermal_src="",
        mount_src=mount_src,
        wiring_caption=wiring_caption,
        notes=notes,
    )


def all_h81_specs(*, from_passports: bool = False) -> list[PassportSku]:
    """Passport specs for every published H8101/H8102 SKU."""
    return [build_h81_spec(code, from_passports=from_passports) for code in published_h81_sku_codes()]

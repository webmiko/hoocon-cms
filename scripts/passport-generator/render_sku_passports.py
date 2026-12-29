#!/usr/bin/env python3
"""Render passport HTML: blanks, constructor, and DA/SA/HV SKUs in passports/.

Does not touch locked family landscape manuals or pptx-manual-to-html.py.
SKU passports live in ``passports/{DA,SA,HV}/``, not next to family HTML.
Run from repo root or this folder::

    python3 scripts/passport-generator/render_sku_passports.py
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

from PIL import Image

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from manuals_paths import instruction_pdf_root, manuals_ru_root  # noqa: E402

ROOT = manuals_ru_root()
PDF_PASSPORT_DIR = instruction_pdf_root() / "паспорт изделия"
# «DA2MU24-D — паспорт (RU).pdf» / «HVA24S-10Q — паспорт (RU).pdf»
# ASCII "-" inside the SKU must stay (…-D); separators are em/en dash or " - ".
_PRINTED_PDF_SKU = re.compile(
    r"(?i)^(?P<code>"
    r"(?:DA|SA)[A-Z0-9\-]+"
    r"|HV[AD](?:24|230)(?:ST|S)?-\d+(?:UQ|Q)?(?:F)?"
    r"|H81(?:01|02)-BV\d{3}[A-E]-(?:24|230)(?:AS|A|DS|D)"
    r")$",
)

from passport_skus import (  # noqa: E402
    PassportSku,
    all_specs,
    build_spec,
    parse_sku,
    published_sku_codes,
    reset_passport_media,
    sync_mounting_schemes,
    sync_passport_shared_assets,
    sync_wiring_schemes,
    upright_sa5fu_dimension_labels,
)

DA2MU_ASSETS = ROOT / "DA" / "assets" / "da2mu-d-ds"

COLS = """
    <span>1</span><span>2</span><span>3</span>
    <span>4</span><span>5</span><span>6</span>"""

ATTENTION_HTML = """\
        1. Запрещается использовать электропривод заслонки вне указанной
        области применения, особенно в авиационной технике.<br>
        2. Вскрытие корпуса привода разрешено только производителю. Внутри нет
        компонентов, которые пользователь может заменять или ремонтировать.<br>
        3. Устройство содержит электрические и электронные компоненты, в связи с
        чем недопустима утилизация вместе с бытовыми отходами. Необходимо
        соблюдать все действующие правила и инструкции, относящиеся к данной
        конкретной местности."""

AUX_TABLE = """\
            <div class="gost-aux scheme-block">
              <h2 class="banner">Вспомогательный переключатель</h2>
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
                </tbody>
              </table>
              <p class="aux-note">
                Угол срабатывания переключателя устанавливается по требованию
                заказчика.
              </p>
            </div>
"""


def aux_table_html(*, groups: int, s_terminals: bool) -> str:
    """GOST aux table; FU/SA wiring uses S1–S6, DA MU — 21–26."""
    if groups <= 1:
        return AUX_TABLE
    if s_terminals:
        a_nc, a_no = "S1, S2", "S1, S3"
        b_nc, b_no = "S4, S5", "S4, S6"
    else:
        a_nc, a_no = "21, 22", "21, 23"
        b_nc, b_no = "24, 25", "24, 26"
    return f"""\
            <div class="gost-aux scheme-block">
              <h2 class="banner">Вспомогательные переключатели</h2>
              <table class="data-table">
                <tbody>
                  <tr>
                    <td>Переключатель a</td>
                    <td>Клеммы {a_nc}</td>
                    <td>Клеммы {a_no}</td>
                  </tr>
                  <tr>
                    <td>Переключатель b</td>
                    <td>Клеммы {b_nc}</td>
                    <td>Клеммы {b_no}</td>
                  </tr>
                </tbody>
              </table>
              <p class="aux-note">
                2 группы вспомогательных переключателей. Угол срабатывания
                устанавливается по требованию заказчика.
              </p>
            </div>
"""


# Blank / constructor defaults (DA MU numbering).
AUX_TABLE_2 = aux_table_html(groups=2, s_terminals=False)

CONTACTS_HOOGON = """\
            Юридический адрес:<br>
            <span class="maker-addr">143440, Московская область,
            го. Красногорск, пгт. Путилково, тер. Гринвуд, стр. 7,
            помещ. 98</span><br>
            Многоканальный телефон: 8 800 350-58-98<br>
            По вопросам сотрудничества: info@hoocon.ru<br>
            Отдел продаж: sales@hoocon.ru<br>
            <span class="site-www">www.hoocon.ru</span>"""


def cert_row_html(prefix: str) -> str:
    ce = f"{prefix}marks/ce.svg"
    eac = f"{prefix}marks/eac.svg"
    return f"""\
        <ul class="cert-row" aria-label="Маркировка соответствия">
          <li>
            <img class="ce-mark" src="{ce}" alt="CE"
              title="Знак CE">
          </li>
          <li>
            <img class="eac-mark-img" src="{eac}" alt="EAC"
              title="Знак обращения EAC">
          </li>
        </ul>"""


def img_or_ph(src: str, alt: str, slot: str, css: str) -> str:
    cls = f'\n          class="{css}"' if css else ""
    if src:
        return f'<img{cls}\n          src="{src}"\n          alt="{alt}" data-slot="{slot}">'
    return (
        f'<img{cls} src="" alt="{alt}" data-slot="{slot}"\n'
        f'          data-empty="1" hidden>\n'
        f'        <span class="img-slot-label">{alt}</span>\n'
        f'        <span class="placeholder">{alt}</span>'
    )


def product_media(
    src: str,
    extra_class: str = "",
    h_id: str = "product",
    *,
    slot_h: float | None = None,
    img_scale: float | None = None,
) -> str:
    inner = img_or_ph(src, "Фото продукта", "product", "product-photo")
    empty = " is-empty" if not src else ""
    extra = f" {extra_class}" if extra_class else ""
    size_cls, size_attrs, style = _slot_size_bits(slot_h, img_scale)
    if slot_h is not None or img_scale is not None:
        inner = f'<div class="img-zoom">\n        {inner}\n        </div>'
    return (
        f'<div class="product-media img-slot{empty}{extra}{size_cls}"'
        f' data-h-id="{h_id}"{size_attrs}{style}>\n'
        f"        {inner}\n"
        f"      </div>"
    )


def diagram_frame(
    src: str,
    alt: str,
    slot: str,
    extra_class: str,
    *,
    slot_h: float | None = None,
    img_scale: float | None = None,
) -> str:
    inner = img_or_ph(src, alt, slot, "")
    empty = " is-empty" if not src else ""
    size_cls, size_attrs, style = _slot_size_bits(slot_h, img_scale)
    if slot_h is not None or img_scale is not None:
        inner = f'<div class="img-zoom">\n          {inner}\n          </div>'
    return (
        f'<div class="diagram-frame {extra_class} img-slot{empty}{size_cls}"'
        f' data-h-id="{slot}"{size_attrs}{style}>\n'
        f"          {inner}\n"
        f"        </div>"
    )


def _slot_size_bits(
    slot_h: float | None,
    img_scale: float | None,
) -> tuple[str, str, str]:
    """class suffix, data-* attrs, style= for baked constructor sizes."""
    if slot_h is None and img_scale is None:
        return "", "", ""
    classes: list[str] = []
    attrs: list[str] = []
    styles: list[str] = []
    if slot_h is not None:
        classes.append("slot-sized")
        h = f"{slot_h:g}"
        attrs.append(f'data-slot-h="{h}"')
        styles.append(f"--slot-h: {h}mm")
    if img_scale is not None:
        classes.append("img-scaled")
        z = f"{img_scale:g}"
        attrs.append(f'data-img-scale="{z}"')
        styles.append(f"--img-scale: {z}")
    cls = (" " + " ".join(classes)) if classes else ""
    attr = (" " + " ".join(attrs)) if attrs else ""
    style = f' style="{"; ".join(styles)}"' if styles else ""
    return cls, attr, style


# DA4/DA6 MU — эталон с da4mu24-a (сверху вниз: product…mounting).
DA46MU_SLOT_SIZES: dict[str, tuple[float, float]] = {
    "product": (78, 0.8),
    "lead": (32, 1.0),
    "rotation": (32, 1.0),
    "wiring": (36, 1.0),
    "dimensions": (92, 0.71),
    "mounting": (140, 1.0),
}

# DA5FU — эталон (сверху вниз: product…mounting).
DA5FU_SLOT_SIZES: dict[str, tuple[float, float]] = {
    "product": (78, 0.9),
    "lead": (32, 1.0),
    "rotation": (42, 1.0),
    "wiring": (52, 1.0),
    "dimensions": (100, 0.76),
    "mounting": (140, 1.0),
}

# DA10/15/20FU — эталон (сверху вниз: product…mounting).
DA101520FU_SLOT_SIZES: dict[str, tuple[float, float]] = {
    "product": (78, 1.0),
    "lead": (32, 1.0),
    "rotation": (42, 1.0),
    "wiring": (52, 1.0),
    "dimensions": (100, 0.82),
    "mounting": (140, 1.0),
}

# DA8/16/24/32 MU — общие слоты (сверху вниз: product…mounting).
DA8162432MU_SLOT_SIZES: dict[str, tuple[float, float]] = {
    "product": (78, 1.0),
    "lead": (32, 1.0),
    "rotation": (33, 1.0),
    "wiring": (42, 1.0),
    "dimensions": (76, 1.0),
    "mounting": (140, 1.0),
}

# DA MQU (5/8/16/24) — общие слоты (сверху вниз: product…mounting).
DAMQU_SLOT_SIZES: dict[str, tuple[float, float]] = {
    "product": (78, 1.0),
    "lead": (32, 1.0),
    "rotation": (32, 1.0),
    "wiring": (36, 1.0),
    "dimensions": (72, 1.0),
    "mounting": (140, 1.0),
}

# SA (MU/FU) — product…mounting; у DST вместо rotation — thermal (SAF72).
SA_SLOT_SIZES: dict[str, tuple[float, float]] = {
    "product": (78, 1.0),
    "lead": (24, 1.0),
    "thermal": (36, 1.0),
    "wiring": (36, 1.0),
    "dimensions": (80, 1.0),
    "mounting": (140, 1.0),
}

# HV (HVA / HVA-Q / HVD-F) — product…mounting; HVD-ST uses thermal.
HV_SLOT_SIZES: dict[str, tuple[float, float]] = {
    "product": (78, 1.0),
    "lead": (24, 1.0),
    "rotation": (32, 1.0),
    "thermal": (36, 1.0),
    "wiring": (36, 1.0),
    "dimensions": (80, 1.0),
    "mounting": (140, 1.0),
}


def _sz(sizes: dict[str, tuple[float, float]] | None, key: str) -> dict[str, float]:
    if not sizes or key not in sizes:
        return {}
    h, z = sizes[key]
    return {"slot_h": h, "img_scale": z}


def logo_html(src: str) -> str:
    if src:
        return (
            '<div class="logo img-slot" role="img" aria-label="Hoocon">\n'
            '        <img class="logo-img"\n'
            f'          src="{src}"\n'
            '          alt="Hoocon" data-slot="logo">\n'
            "      </div>"
        )
    return (
        '<div class="logo img-slot is-empty" role="img" aria-label="Hoocon">\n'
        '        <img class="logo-img" src="" alt="Hoocon" data-slot="logo"\n'
        '          data-empty="1" hidden>\n'
        '        <span class="img-slot-label">Логотип</span>\n'
        "      </div>"
    )


def spec_dl(rows: list[tuple[str, str]]) -> str:
    n = len(rows)
    parts = [f'          <dl class="spec-list" style="--rows: {n}">']
    for label, value in rows:
        parts.append('            <div class="spec-row">')
        parts.append(f"              <dt>{label}</dt>")
        parts.append(f"              <dd>{value}</dd>")
        parts.append("            </div>")
    parts.append("          </dl>")
    return "\n".join(parts)


def ttx_block(
    voltage: str,
    power: str,
    prot: str,
    ttx: dict[str, str] | None = None,
    extra_elec: list[tuple[str, str]] | None = None,
    footer_html: str = "",
) -> str:
    t = ttx or {}
    if t.get("layout") == "valve":
        return ttx_block_valve(
            voltage,
            power,
            prot,
            ttx=t,
            extra_elec=extra_elec,
            footer_html=footer_html,
        )
    elec_rows: list[tuple[str, str]] = [
        (t.get("voltage_label", "Номинальное напряжение"), t.get("voltage", voltage)),
        ("Потребляемая мощность", t.get("power", power)),
        ("Сечение подключаемых проводов", t.get("wire", "0,5 мм²")),
    ]
    elec_rows.extend(extra_elec or [])
    elec = spec_dl(elec_rows)
    func = spec_dl(
        [
            (
                "Площадь обслуживаемой заслонки",
                t.get("damper", "&lt; 0,2 м²"),
            ),
            (
                "Направление вращения",
                t.get("rotation", "Выбирается с помощью переключателя"),
            ),
            (
                "Ручное управление",
                t.get("manual", "Кнопка ручного управления"),
            ),
            (
                "Угол поворота",
                t.get("angle", "Макс. 95°, регулируется механическими упорами"),
            ),
            ("Уровень звуковой мощности", t.get("noise", "макс. 45 дБ(А)")),
            (
                "Индикация положения",
                t.get("position", "Механический указатель"),
            ),
        ]
    )
    env = spec_dl(
        [
            ("Класс защиты", t.get("prot", prot)),
            ("Степень защиты корпуса", t.get("ip", "IP54")),
            (
                "Температура окружающей среды",
                t.get("ambient", "–20…+50 °C"),
            ),
            ("Температура хранения", t.get("storage", "–30…+80 °C")),
            (
                "Испытание на влажность",
                t.get(
                    "humidity",
                    "95 % относительной влажности, без конденсации / согласно EN 60730-1",
                ),
            ),
        ]
    )
    dims = spec_dl(
        [
            (
                "Габаритные размеры (Д × Ш × В)",
                t.get("dimensions", "116 × 66 × 59 мм"),
            ),
            ("Длина вала заслонки", t.get("shaft_len", "&gt; 50 мм")),
            (
                "Диаметр вала заслонки",
                t.get(
                    "shaft_dia",
                    "круглый 6…16 мм, квадратный 5×5…12×12 мм",
                ),
            ),
            ("Масса", t.get("weight", "&lt; 0,5 кг")),
        ]
    )
    return f"""\
      <div class="spec-cols">
        <div class="spec-col">
          <h3 class="spec-group">Электрические параметры</h3>
{elec}
          <h3 class="spec-group spec-group-follow">Функциональные параметры</h3>
{func}
          <h3 class="spec-group spec-group-follow">Условия эксплуатации</h3>
{env}
          <h3 class="spec-group spec-group-follow">Габаритные размеры / Масса</h3>
{dims}
        </div>
{footer_html}      </div>"""


def ttx_block_valve(
    voltage: str,
    power: str,
    prot: str,
    ttx: dict[str, str] | None = None,
    extra_elec: list[tuple[str, str]] | None = None,
    footer_html: str = "",
) -> str:
    """ТТХ блок для электрического шарового крана H8101/H8102."""
    t = ttx or {}
    elec_rows: list[tuple[str, str]] = [
        ("Номинальное напряжение", t.get("voltage", voltage)),
        ("Потребляемая мощность", t.get("power", power)),
        ("Сечение подключаемых проводов", t.get("wire", "0,5 мм²")),
    ]
    elec_rows.extend(extra_elec or [])
    elec = spec_dl(elec_rows)
    valve = spec_dl(
        [
            ("Условный проход", t.get("dn", "")),
            ("Вид", t.get("ways", "")),
            ("Пропускная способность Kvs", t.get("kvs", "")),
            ("Угол поворота", t.get("angle", "Макс. 90°")),
            ("Время поворота", t.get("running", "")),
            ("Ручное управление", t.get("manual", "Есть")),
            (
                "Макс. рабочий перепад давления",
                t.get("diff_pressure", "0,35 МПа"),
            ),
            ("Номинальное давление", t.get("pressure", "PN20")),
            ("Соединение", t.get("thread", "")),
            ("Материал корпуса", t.get("material", "Латунь")),
            ("Рабочая среда", t.get("medium", "")),
            (
                "Индикация положения",
                t.get("position", "Механический указатель"),
            ),
        ]
    )
    env = spec_dl(
        [
            ("Класс защиты", t.get("prot", prot)),
            ("Степень защиты корпуса", t.get("ip", "IP54")),
            (
                "Температура окружающей среды",
                t.get("ambient", "–20…+50 °C"),
            ),
            ("Температура хранения", t.get("storage", "–30…+80 °C")),
            (
                "Испытание на влажность",
                t.get(
                    "humidity",
                    "95 % относительной влажности, без конденсации / согласно EN 60730-1",
                ),
            ),
        ]
    )
    dim_rows = [
        ("Резьба G", t.get("thread_g", "")),
        ("H (до верха привода)", t.get("dim_h", "")),
        ("H1 (до верха штока)", t.get("dim_h1", "")),
        ("L (длина крана)", t.get("dim_l", "")),
        ("S (под ключ)", t.get("dim_s", "")),
    ]
    if t.get("dim_l1") and t.get("dim_l1") != "—":
        dim_rows.append(("L1 (вылет 3-ходового)", t["dim_l1"]))
    dims = spec_dl(dim_rows)
    return f"""\
      <div class="spec-cols">
        <div class="spec-col">
          <h3 class="spec-group">Электрические параметры</h3>
{elec}
          <h3 class="spec-group spec-group-follow">Параметры крана и привода</h3>
{valve}
          <h3 class="spec-group spec-group-follow">Условия эксплуатации</h3>
{env}
          <h3 class="spec-group spec-group-follow">Габаритные размеры</h3>
{dims}
        </div>
{footer_html}      </div>"""


def document(
    *,
    title: str,
    toolbar: str,
    sku: str,
    css_href: str,
    js_prefix: str,
    index_href: str,
    ctor_attrs: str,
    voltage_note: str,
    torque: str,
    product_src: str,
    wiring_src: str,
    dims_src: str,
    rot_src: str,
    mount_src: str = "",
    lead_heading: str,
    lead_intro: str,
    lead_items: list[str],
    ttx_voltage: str,
    ttx_power: str,
    ttx_prot: str,
    show_aux: bool,
    rotation_copy: str,
    logo_src: str,
    wiring_caption: str = "",
    include_ctor: bool = True,
    doc_title: str = ("Электропривод воздушной заслонки без возвратной пружины"),
    ttx: dict[str, str] | None = None,
    extra_elec: list[tuple[str, str]] | None = None,
    aux_groups: int = 1,
    aux_s_terminals: bool = False,
    show_rotation: bool = True,
    rot_banner: str = "Переключение направления вращения",
    rot_alt: str = "Направление вращения",
    thermal_src: str = "",
    thermal_caption: str = "",
    rot_caption: str = "",
    analog: bool = False,
    slot_sizes: dict[str, tuple[float, float]] | None = None,
    kit_label: str = "Электропривод",
    attention_html: str = "",
    dims_banner: str = "Габаритные размеры привода (мм)",
    mount_banner: str = "Монтажная схема",
) -> str:
    note_html = ""
    voltage_label = (ttx or {}).get("voltage_label", "Номинальное напряжение")
    attention_body = attention_html or ATTENTION_HTML
    valve_layout = (ttx or {}).get("layout") == "valve"
    if voltage_note:
        note_html = f'\n    <p class="span-6 template-voltage-note">\n      {voltage_note}\n    </p>'
    if show_aux:
        custom_aux = (ttx or {}).get("aux_html") if ttx else None
        if custom_aux:
            aux_html = custom_aux
        else:
            aux_html = aux_table_html(groups=aux_groups, s_terminals=aux_s_terminals)
    else:
        aux_html = ""
    scheme_extra = " has-aux" if aux_html else ""
    lead_lis = "\n          ".join(f"<li>{item}</li>" for item in lead_items)
    logo_markup = logo_html(logo_src)
    sz = slot_sizes
    specs_html = ttx_block(
        ttx_voltage,
        ttx_power,
        ttx_prot,
        ttx=ttx,
        extra_elec=extra_elec,
        footer_html=aux_html,
    )
    track_rows = track_blank_rows()
    serial_in = gost_input("serial", aria_label="Заводской номер")
    made_in = gost_input("made_at", aria_label="Дата изготовления")
    accept_date = gost_input(
        "accept_date",
        extra_class="gost-input-date",
        aria_label="Дата приёмки",
    )
    accept_sign = gost_input(
        "accept_sign",
        extra_class="gost-input-sign",
        aria_label="Подпись ОТК",
    )
    pack_date = gost_input(
        "pack_date",
        extra_class="gost-input-date",
        aria_label="Дата упаковывания",
    )
    pack_sign = gost_input(
        "pack_sign",
        extra_class="gost-input-sign",
        aria_label="Подпись упаковывания",
    )
    service_life = gost_input(
        "service_life",
        extra_class="gost-input-years",
        aria_label="Срок службы, лет",
    )
    storage_life = gost_input(
        "storage_life",
        extra_class="gost-input-years",
        aria_label="Срок хранения, лет",
    )
    body_class = "show-cols"
    if thermal_src:
        body_class += " has-thermal"
    if sku.upper().startswith("H81"):
        body_class += " series-h81"
    layout_rev_attr = ""
    if valve_layout:
        from passport_h81 import H81_LAYOUT_REV

        layout_rev_attr = f' data-layout-rev="{H81_LAYOUT_REV}"'
    body_attrs = f'class="{body_class}" data-passport="1" data-sku="{sku}"{layout_rev_attr}{ctor_attrs}'
    wiring_cap_html = ""
    if wiring_caption:
        wiring_cap_html = f'        <p class="diagram-caption">\n          {wiring_caption}\n        </p>\n'
    rot_cap_html = ""
    if rot_caption:
        rot_cap_html = f'        <p class="diagram-caption">\n          {rot_caption}\n        </p>\n'
    scripts_html = f'  <script src="{js_prefix}passport-fit.js?v=fit6"></script>\n'
    if include_ctor:
        scripts_html += f'  <script src="{js_prefix}photo-crop-tool.js?v=passport2"></script>\n'
    scripts_html += f'  <script src="{js_prefix}manual-constructor.js?v=passport28"></script>\n'
    rotation_block = ""
    if show_rotation:
        rot_fig = ""
        if rot_src:
            rot_fig = (
                f"        {diagram_frame(rot_src, rot_alt, 'rotation', 'diagram-rot', **_sz(sz, 'rotation'))}\n"
                f"{rot_cap_html}"
            )
        rotation_block = (
            '        <div class="scheme-block scheme-rot">\n'
            f'        <h2 class="banner">{rot_banner}</h2>\n'
            '        <div class="rotation-copy">\n'
            f"{rotation_copy}\n"
            "        </div>\n"
            f"{rot_fig}"
            "        </div>\n"
        )
    thermal_block = ""
    if thermal_src:
        cap = ""
        if thermal_caption:
            cap = f'        <p class="diagram-caption">\n          {thermal_caption}\n        </p>\n'
        thermal_frame = diagram_frame(
            thermal_src,
            "Термодатчик SAF72",
            "thermal",
            "diagram-thermal",
            **_sz(sz, "thermal"),
        )
        thermal_block = (
            '        <div class="scheme-block scheme-thermal">\n'
            '        <h2 class="banner">Термодатчик SAF72</h2>\n'
            f"        {thermal_frame}\n"
            f"{cap}"
            "        </div>\n"
        )
    attention_card_html = (
        '      <div class="attention-card">\n'
        '        <h2 class="banner">Внимание</h2>\n'
        '        <div class="prose">\n'
        f"{attention_body}\n"
        "        </div>\n"
        "      </div>\n"
    )
    page2_attention = "" if valve_layout else attention_card_html
    page4_attention = attention_card_html if valve_layout else ""
    page3_aux = ""
    if ttx and ttx.get("page3_aux_html"):
        page3_aux = f"      {ttx['page3_aux_html']}\n"
    page3_extra = ""
    if mount_src or page3_aux:
        page3_extra += " has-mount"
    mount_card = ""
    if mount_src or page3_aux:
        fig = ""
        if mount_src:
            # Title already in page3_aux_html when present; else use banner.
            title_html = ""
            if not page3_aux:
                title_html = f'        <h2 class="banner">{mount_banner}</h2>\n'
            mount_frame = diagram_frame(
                mount_src,
                mount_banner,
                "mounting",
                "diagram-mount",
                **_sz(sz, "mounting"),
            )
            fig = f"{title_html}        {mount_frame}\n"
        mount_card = (
            '      <section class="diagram-card mount-card" '
            f'aria-label="{mount_banner}">\n'
            f"{page3_aux}"
            f"{fig}"
            "      </section>\n"
        )
    dims_frame = diagram_frame(
        dims_src,
        "Габаритные чертежи",
        "dimensions",
        "diagram-dims",
        **_sz(sz, "dimensions"),
    )
    page3_diagrams = (
        f'      <div class="page3-diagrams{page3_extra}">\n'
        '      <section class="diagram-card dims-card" '
        'aria-label="Габаритные размеры">\n'
        f'        <h2 class="banner">{dims_banner}</h2>\n'
        f"        {dims_frame}\n"
        "      </section>\n"
        f"{mount_card}"
        "      </div>\n"
    )
    return f"""\
<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<link rel="stylesheet" href="{css_href}">
</head>
<body
  {body_attrs}>
  <div class="toolbar">
    <strong>{toolbar}</strong>
    <span>4 листа / A4 портрет / сетка 6</span>
    <button type="button" id="toggle-cols" class="secondary" aria-pressed="true">Колонки</button>
    <button type="button" onclick="window.print()">Печать / PDF</button>
    <a href="{index_href}">все инструкции</a>
  </div>

  <div class="stage">

<section class="sheet sheet-page1" aria-label="Лист 1 — паспорт, идентификация">
  <div class="col-guide" aria-hidden="true">{COLS}
  </div>
  <div class="grid">
    <header class="span-6 hero">
      <p class="running-head"><span class="site-host">hoocon.ru</span> · лист 1/4</p>
      {logo_markup}
    </header>
    <div class="span-6 product-hero">
      <div class="hero-ident">
      {product_media(product_src, **_sz(sz, "product"))}
      <div class="media-meta">
        <h1 class="torque">{torque}</h1>
        <p class="sku-code">{sku}</p>
        <p class="doc-type">Паспорт изделия</p>
      </div>
      </div>
      <div class="hero-foot">
      <div class="doc-title-box">
        <h2 class="doc-title">
          <span class="doc-title-line">{doc_title}</span>
        </h2>
      </div>
      <div class="id-row">
        <table class="data-table id-table">
          <tbody>
            <tr><td class="row-label">Заводской номер</td><td class="gost-fill">{serial_in}</td></tr>
            <tr><td class="row-label">Дата изготовления</td><td class="gost-fill">{made_in}</td></tr>
            <tr><td class="row-label">{voltage_label}</td><td>{ttx_voltage}</td></tr>
          </tbody>
        </table>
        <div class="maker-block">
          <p class="maker-name">ООО «ХОГОН»</p>
          <p class="maker-addr">
            143440, Московская область,<br>
            го. Красногорск, пгт. Путилково,<br>
            тер. Гринвуд, стр. 7, помещ. 98
          </p>
        </div>
      </div>
      </div>
    </div>{note_html}
    <p class="running-foot"><span class="site-host">hoocon.ru</span></p>
  </div>
</section>

<section class="sheet sheet-page2" aria-label="Лист 2 — описание и схемы">
  <div class="col-guide" aria-hidden="true">{COLS}
  </div>
  <div class="grid">
    <header class="span-6 hero">
      <p class="running-head"><span class="site-host">hoocon.ru</span> · лист 2/4</p>
      {logo_markup}
    </header>
    <div class="span-6 stack">
      <div class="page2-split">
      <div class="lead-col">
        {product_media(product_src, "lead-media", "lead", **_sz(sz, "lead"))}
        <div class="lead-copy">
        <h2 class="lead-heading">{lead_heading}</h2>
        <p class="lead-intro">
{lead_intro}
        </p>
        <ul class="lead-list">
          {lead_lis}
        </ul>
        </div>
{page2_attention}      <section class="scheme-col scheme-section{scheme_extra}" aria-label="Схемы">
{rotation_block}        <div class="scheme-block scheme-wiring">
        <h2 class="banner">Схема подключения</h2>
        {diagram_frame(wiring_src, "Схема подключения", "wiring", "diagram-wiring", **_sz(sz, "wiring"))}
{wiring_cap_html}        </div>
{thermal_block}      </section>
      </div>
{specs_html}
      </div>
    </div>
    <p class="running-foot"><span class="site-host">hoocon.ru</span></p>
  </div>
</section>

<section class="sheet sheet-page3" aria-label="Лист 3 — габариты и монтаж">
  <div class="col-guide" aria-hidden="true">{COLS}
  </div>
  <div class="grid">
    <header class="span-6 hero">
      <p class="running-head"><span class="site-host">hoocon.ru</span> · лист 3/4</p>
      {logo_markup}
    </header>
    <div class="span-6 stack">
{page3_diagrams}    </div>
    <p class="running-foot"><span class="site-host">hoocon.ru</span></p>
  </div>
</section>

<section class="sheet sheet-page4" aria-label="Лист 4 — бланки ГОСТ и учёт">
  <div class="col-guide" aria-hidden="true">{COLS}
  </div>
  <div class="grid">
    <header class="span-6 hero">
      <p class="running-head"><span class="site-host">hoocon.ru</span> · лист 4/4</p>
      {logo_markup}
    </header>
    <div class="span-6 stack">
{page4_attention}      <div class="gost-grid">
        <div class="gost-col">
          <div class="gost-block">
          <h2 class="banner">Комплектность</h2>
          <ul class="kit-list">
            <li>{kit_label} <span class="kit-sku">{sku}</span> — 1 шт.</li>
            <li>Паспорт — 1 экз.</li>
          </ul>
          </div>
          <div class="gost-block">
          <h2 class="banner">Свидетельство о приёмке</h2>
          <div class="prose">Изделие признано годным к эксплуатации.</div>
          <p class="gost-sign">Дата {accept_date} &nbsp; Подпись ОТК {accept_sign} &nbsp; М.П.</p>
          </div>
          <div class="gost-block">
          <h2 class="banner">Свидетельство об упаковывании</h2>
          <div class="prose">Упаковано согласно требованиям изготовителя.</div>
          <p class="gost-sign">Дата {pack_date} &nbsp; Подпись {pack_sign} &nbsp; М.П.</p>
          </div>
        </div>
        <div class="gost-col">
          <div class="gost-block">
          <h2 class="banner">Гарантийные обязательства</h2>
          <div class="prose">
            Гарантийный срок — 24 месяца при соблюдении условий настоящего
            паспорта и руководства по монтажу. Вскрытие корпуса покупателем
            снимает гарантию.
          </div>
          </div>
          <div class="gost-block">
          <h2 class="banner">Ресурсы, сроки службы и хранения</h2>
          <table class="data-table">
            <tbody>
              <tr>
                <td class="row-label">Срок службы</td>
                <td class="gost-fill">{service_life} лет</td>
              </tr>
              <tr>
                <td class="row-label">Срок хранения в упаковке изготовителя</td>
                <td class="gost-fill">{storage_life} лет</td>
              </tr>
            </tbody>
          </table>
          </div>
          <div class="gost-block">
          <h2 class="banner">Сведения об утилизации</h2>
          <div class="prose">
            Устройство содержит электрические и электронные компоненты и не
            подлежит утилизации с бытовыми отходами. Соблюдайте местные нормы.
          </div>
          </div>
        </div>
      </div>
      <div class="track-block">
      <h2 class="banner">Учёт движения изделия · особые отметки</h2>
      <table class="data-table track-table">
        <tbody>
          <tr>
            <td>Дата</td>
            <td>Где установлено</td>
            <td>Примечание</td>
          </tr>
{track_rows}
        </tbody>
      </table>
      </div>
      <div class="maker-card">
        {cert_row_html(js_prefix)}
        <div class="contacts-copy">
          <p class="maker-name">ООО «ХОГОН»</p>
          <div class="prose contacts">{CONTACTS_HOOGON}
          </div>
        </div>
      </div>
    </div>
    <p class="running-foot"><span class="site-host">hoocon.ru</span></p>
  </div>
</section>

  </div>
{scripts_html}</body>
</html>
"""


ROTATION_FILLED = """\
          <p>Заводская настройка: напряжение подаётся на клеммы 1 и 2, привод
            вращается против часовой стрелки.</p>
          <table class="data-table rotation-table">
            <tbody>
              <tr>
                <td>Электропитание</td>
                <td>Клеммы 1, 2</td>
                <td>Клеммы 1, 3</td>
              </tr>
              <tr>
                <td>Направление вращения</td>
                <td>против часовой стрелки</td>
                <td>по часовой стрелке</td>
              </tr>
            </tbody>
          </table>"""

# HVA-5UQ.pdf, блок «Изменение направления вращения».
ROTATION_HVA_UQ = """\
          <p>Направление вращения задаётся ползунком реверсивного
            переключателя (см. рисунок).</p>
          <p>Заводская установка — по часовой стрелке. При соединении
            линий 1 и 2 привод вращается против часовой стрелки;
            при соединении линий 3 и 4 — по часовой стрелке.</p>"""

ROTATION_ANALOG = """\
          <p>Направление вращения задаётся поворотным переключателем.
            При увеличении управляющего сигнала: положение 0 — против
            часовой стрелки, положение 1 — по часовой стрелке.</p>
          <table class="data-table rotation-table">
            <tbody>
              <tr>
                <td>Положение переключателя</td>
                <td>0</td>
                <td>1</td>
              </tr>
              <tr>
                <td>При увеличении управляющего сигнала</td>
                <td>против часовой стрелки</td>
                <td>по часовой стрелке</td>
              </tr>
            </tbody>
          </table>"""

ROTATION_BLANK = """\
          <p>Направление вращения задаётся переключателем (см. рисунок).
            Текст — из PDF / глоссарий Belimo RU.</p>"""

DIP_COPY = """\
          <p>Направление вращения и режим сигнала задаются DIP-переключателями
            (см. рисунок).</p>"""

DIP_COPY_ANALOG = """\
          <p>Направление вращения и режим сигнала (Y / U) задаются
            DIP-переключателями. Заводская установка: вход 0...10 В=,
            обратная связь 0...10 В=. Токовый режим 0(4)...20 мА —
            спецзаказ.</p>"""

ROTATION_MOUNT = """\
          <p>Направление вращения: для монтажа с противоположной стороны.</p>"""


def rotation_figure_caption(rot_src: str) -> str:
    """RU caption for English labels printed on the rotation / DIP figure."""
    src = (rot_src or "").lower()
    if not src or "dip-diagram" in src or "dip-icons" in src:
        return ""
    if "da8-16-24-32" in src or "da8-16-24mqu" in src:
        return "Commutating switch — коммутационный переключатель направления вращения (S1)."
    if "hva-5uq" in src:
        return "Ползунок переключателя направления вращения. CW — по часовой стрелке, CCW — против часовой стрелки."
    if "hva-" in src:
        return (
            "Reversing switch slider — ползунок переключателя направления "
            "вращения на корпусе. CW — по часовой стрелке, "
            "CCW — против часовой стрелки."
        )
    if "da4-6" in src or "da5mqu" in src:
        return (
            "Rotary switch — поворотный переключатель направления вращения. "
            "0 — против часовой стрелки, 1 — по часовой стрелке."
        )
    if "da2mu" in src:
        return "0 — против часовой стрелки · 1 — по часовой стрелке."
    return ""


INTRO_HTML = """\
        Для управления воздушными заслонками в системах HVAC
        (отопления, вентиляции и кондиционирования воздуха)"""

CSS_VER = "spec61"

TRACK_BLANK_ROW_COUNT = 4


def gost_input(
    name: str,
    *,
    extra_class: str = "",
    aria_label: str = "",
) -> str:
    cls = "gost-input"
    if extra_class:
        cls = f"{cls} {extra_class}"
    label = aria_label.replace("&", "&amp;").replace('"', "&quot;")
    aria = f' aria-label="{label}"' if label else ""
    return f'<input class="{cls}" name="{name}" type="text" autocomplete="off" spellcheck="false"{aria}>'


def track_blank_rows(n: int = TRACK_BLANK_ROW_COUNT) -> str:
    chunks: list[str] = []
    for i in range(1, n + 1):
        date_in = gost_input(f"track_date_{i}", aria_label=f"Дата учёта {i}")
        place_in = gost_input(
            f"track_place_{i}",
            aria_label=f"Где установлено {i}",
        )
        note_in = gost_input(f"track_note_{i}", aria_label=f"Примечание {i}")
        chunks.append(
            "          <tr>\n"
            f'            <td class="gost-fill">{date_in}</td>\n'
            f'            <td class="gost-fill">{place_in}</td>\n'
            f'            <td class="gost-fill">{note_in}</td>\n'
            "          </tr>"
        )
    return "\n".join(chunks)


def ensure_da2mu_wiring_crops() -> None:
    """Split family wiring.png into 24 В / 230 В / aux crops for one-SKU docs."""
    src = DA2MU_ASSETS / "wiring.png"
    im = Image.open(src).convert("RGB")
    boxes = {
        "wiring-24.png": (0, 0, 255, 227),
        "wiring-230.png": (268, 0, 530, 227),
        "wiring-aux.png": (635, 0, 828, 227),
    }
    pieces: dict[str, Image.Image] = {}
    for name, box in boxes.items():
        piece = im.crop(box)
        piece.save(DA2MU_ASSETS / name)
        pieces[name] = piece
        print("wrote", (DA2MU_ASSETS / name).relative_to(ROOT))
    gap = 18
    for volt_name, out_name in (
        ("wiring-24.png", "wiring-24-ds.png"),
        ("wiring-230.png", "wiring-230-ds.png"),
    ):
        left = pieces[volt_name]
        aux = pieces["wiring-aux.png"]
        width = left.width + gap + aux.width
        height = max(left.height, aux.height)
        canvas = Image.new("RGB", (width, height), (255, 255, 255))
        canvas.paste(left, (0, (height - left.height) // 2))
        canvas.paste(aux, (left.width + gap, (height - aux.height) // 2))
        canvas.save(DA2MU_ASSETS / out_name)
        print("wrote", (DA2MU_ASSETS / out_name).relative_to(ROOT))


def _sheet_paths(*, at_root: bool = False, from_passports: bool = False) -> tuple[str, str, str, str]:
    if at_root:
        return (
            f"assets/passport-portrait.css?v={CSS_VER}",
            "assets/",
            "index.html",
            "assets/hoocon-logo.png",
        )
    if from_passports:
        return (
            f"../assets/passport-portrait.css?v={CSS_VER}",
            "../assets/",
            "../index.html",
            "../assets/hoocon-logo.png",
        )
    return (
        f"../assets/passport-portrait.css?v={CSS_VER}",
        "../assets/",
        "../index.html",
        "../assets/hoocon-logo.png",
    )


def render_from_spec(
    spec: PassportSku,
    *,
    at_root: bool = False,
    include_ctor: bool = False,
    ctor_attrs: str = "",
    title: str | None = None,
    toolbar: str | None = None,
    from_passports: bool = False,
) -> str:
    css_href, js_prefix, index_href, logo_src = _sheet_paths(
        at_root=at_root,
        from_passports=from_passports,
    )
    analog = spec.parsed.analog
    mount_rotation = spec.parsed.kind == "FU" or spec.parsed.series == "SA" or spec.parsed.kind == "HVDF"
    if spec.rotation_kind == "dip":
        if spec.parsed.series == "H81":
            from passport_h81 import DIP_COPY_H81

            rotation_copy = DIP_COPY_H81
        else:
            rotation_copy = spec.ttx.get("dip_copy") or (DIP_COPY_ANALOG if analog else DIP_COPY)
        rot_banner = "Настройка DIP-переключателей"
        rot_alt = "DIP-переключатели"
        show_rotation = True
    elif spec.rotation_kind == "switch":
        if mount_rotation:
            rotation_copy = ROTATION_MOUNT
        elif spec.parsed.series == "HV" and spec.parsed.kind == "HVA" and spec.parsed.speed == "uq":
            rotation_copy = ROTATION_HVA_UQ
        elif analog:
            rotation_copy = ROTATION_ANALOG
        else:
            rotation_copy = ROTATION_FILLED
        rot_banner = "Переключение направления вращения"
        rot_alt = "Направление вращения"
        show_rotation = True
    else:
        rotation_copy = ""
        rot_banner = "Переключение направления вращения"
        rot_alt = "Направление вращения"
        show_rotation = False
    thermal_caption = ""
    if spec.thermal_src:
        thermal_caption = "TS1 — датчик окружающей среды, TS2 — датчик в канале; размыкание выше 72 °C."
    ttx = spec.ttx
    kit_label = ttx.get("kit_label", "Электропривод")
    attention_html = ttx.get("attention", "")
    if ttx.get("layout") == "valve":
        dims_banner = "Габаритные размеры (мм)"
        if spec.parsed.has_aux:
            mount_banner = "Вспомогательные переключатели"
        else:
            mount_banner = "Монтажная схема"
    else:
        dims_banner = "Габаритные размеры привода (мм)"
        mount_banner = "Монтажная схема"
    return document(
        title=title or f"{spec.sku} — паспорт (RU)",
        toolbar=toolbar or f"{spec.sku} — паспорт",
        sku=spec.sku,
        css_href=css_href,
        js_prefix=js_prefix,
        index_href=index_href,
        ctor_attrs=ctor_attrs,
        voltage_note="",
        torque=spec.torque,
        product_src=spec.product_src,
        wiring_src=spec.wiring_src,
        dims_src=spec.dims_src,
        rot_src=spec.rot_src,
        mount_src=spec.mount_src,
        lead_heading=spec.lead_heading,
        lead_intro=spec.lead_intro,
        lead_items=spec.lead_items,
        ttx_voltage=ttx["voltage"],
        ttx_power=ttx["power"],
        ttx_prot=ttx["prot"],
        show_aux=spec.aux_groups > 0 and spec.show_aux,
        rotation_copy=rotation_copy,
        logo_src=logo_src,
        wiring_caption=spec.wiring_caption,
        include_ctor=include_ctor,
        doc_title=spec.doc_title,
        ttx=ttx,
        extra_elec=spec.extra_elec,
        aux_groups=spec.aux_groups,
        aux_s_terminals=(spec.parsed.kind == "FU" or spec.parsed.series == "SA"),
        show_rotation=show_rotation,
        rot_banner=rot_banner,
        rot_alt=rot_alt,
        thermal_src=spec.thermal_src,
        thermal_caption=thermal_caption,
        rot_caption=rotation_figure_caption(spec.rot_src),
        analog=analog,
        slot_sizes=_passport_slot_sizes(spec.parsed),
        kit_label=kit_label,
        attention_html=attention_html,
        dims_banner=dims_banner,
        mount_banner=mount_banner,
    )


# H8101/H8102 slot sizes — passport_h81.h81_slot_sizes (A/AS/D/DS etalons).
from passport_h81 import h81_slot_sizes  # noqa: E402


def _passport_slot_sizes(p) -> dict[str, tuple[float, float]] | None:
    if p.series == "H81":
        return h81_slot_sizes(p)
    if p.series == "HV":
        return HV_SLOT_SIZES
    if p.series == "SA":
        return SA_SLOT_SIZES
    if p.kind == "MU" and p.series == "DA":
        if p.nm in (4, 6):
            return DA46MU_SLOT_SIZES
        if p.nm in (8, 16, 24, 32):
            return DA8162432MU_SLOT_SIZES
    if p.kind == "MQU" and p.series == "DA":
        return DAMQU_SLOT_SIZES
    if p.kind == "FU" and p.series == "DA":
        if p.nm == 5:
            return DA5FU_SLOT_SIZES
        if p.nm in (10, 15, 20):
            return DA101520FU_SLOT_SIZES
    return None


PASSPORT_MARK_START = "<!-- sku-passports -->"
PASSPORT_MARK_END = "<!-- /sku-passports -->"


def update_index(specs: list[PassportSku]) -> None:
    path = ROOT / "index.html"
    text = path.read_text(encoding="utf-8")
    groups: dict[str, list[PassportSku]] = {}
    for spec in specs:
        groups.setdefault(spec.family_key, []).append(spec)
    lines = [
        '    <ul id="sku-passports">',
    ]
    for family, items in groups.items():
        lines.append(f"      <li><strong>{family}</strong>")
        lines.append("        <ul>")
        for spec in items:
            extra = " (эталон)" if spec.sku == "DA2MU24-D" else ""
            href = f"passports/{spec.series}/{spec.filename}"
            lines.append(f'          <li><a href="{href}">{spec.sku}</a>{extra}</li>')
        lines.append("        </ul>")
        lines.append("      </li>")
    lines.append("    </ul>")
    inner = "\n".join(lines)
    if PASSPORT_MARK_START not in text or PASSPORT_MARK_END not in text:
        raise SystemExit("index.html missing sku-passports markers")
    before, rest = text.split(PASSPORT_MARK_START, 1)
    _old, after = rest.split(PASSPORT_MARK_END, 1)
    path.write_text(
        before + PASSPORT_MARK_START + "\n" + inner + "\n    " + PASSPORT_MARK_END + after,
        encoding="utf-8",
    )
    print("wrote", path.relative_to(ROOT))


def printed_passport_sku_codes(
    pdf_dir: Path | None = None,
) -> set[str]:
    """SKU codes that already have a PDF under ``_инструкции-pdf/паспорт изделия``."""
    folder = pdf_dir if pdf_dir is not None else PDF_PASSPORT_DIR
    found: set[str] = set()
    if not folder.is_dir():
        return found
    for path in folder.iterdir():
        if not path.is_file() or path.name.startswith("."):
            continue
        if path.suffix.lower() != ".pdf":
            continue
        stem = path.stem.strip()
        # Em/en dash: «DA24MU24-D — паспорт (RU)»
        if re.search(r"[—–]", stem):
            head = re.split(r"\s*[—–]\s*", stem, maxsplit=1)[0].strip()
        # ASCII " - " before «паспорт» / passport (not the SKU hyphen)
        elif re.search(r"\s-\s.*(паспорт|passport)", stem, re.I):
            head = re.split(r"\s-\s+", stem, maxsplit=1)[0].strip()
        else:
            head = stem
        match = _PRINTED_PDF_SKU.match(head)
        if match is None:
            continue
        code = match.group("code").strip().upper()
        found.add(code)
    return found


def write_passports_index(
    specs: list[PassportSku],
    *,
    pdf_dir: Path | None = None,
) -> None:
    """Standalone index inside passports/ so the folder zips on its own."""
    printed = printed_passport_sku_codes(pdf_dir)
    groups: dict[str, list[PassportSku]] = {}
    for spec in specs:
        groups.setdefault(spec.family_key, []).append(spec)

    def bucket(family: str) -> str:
        if family.startswith("HVA") or family.startswith("HVD"):
            return "HV"
        if family.startswith("SA"):
            return "SA"
        if "MQU" in family:
            return "DA-MQU"
        if "FU" in family:
            return "DA-FU"
        return "DA-MU"

    buckets: dict[str, list[tuple[str, list[PassportSku]]]] = {
        "DA-MU": [],
        "DA-MQU": [],
        "DA-FU": [],
        "SA": [],
        "HV": [],
    }
    for family, rows in groups.items():
        buckets[bucket(family)].append((family, rows))

    bucket_labels = {
        "DA-MU": "DA · MU",
        "DA-MQU": "DA · MQU",
        "DA-FU": "DA · FU",
        "SA": "SA",
        "HV": "HV · HVA / HVD-F",
    }

    sections: list[str] = []
    for bid, families in buckets.items():
        if not families:
            continue
        sections.append(f'  <section class="bucket" data-bucket="{bid}" id="{bid}">')
        sections.append(f'    <h2 class="bucket-title">{bucket_labels[bid]}</h2>')
        for family, rows in families:
            printed_n = sum(1 for spec in rows if spec.sku in printed)
            count_label = f"{len(rows)}" if printed_n == 0 else f"{len(rows)} · PDF {printed_n}"
            sections.append(f'    <details class="family" data-family="{family.lower()}" open>')
            sections.append(
                f'      <summary><span class="fam">{family}</span><span class="n">{count_label}</span></summary>'
            )
            sections.append('      <div class="skus">')
            for spec in rows:
                href = f"{spec.series}/{spec.filename}"
                classes: list[str] = []
                if spec.sku == "DA2MU24-D":
                    classes.append("etalon")
                if spec.sku in printed:
                    classes.append("printed")
                class_attr = f' class="{" ".join(classes)}"' if classes else ""
                marks: list[str] = []
                if spec.sku == "DA2MU24-D":
                    marks.append("эталон")
                if spec.sku in printed:
                    marks.append("PDF")
                mark = f" · {' · '.join(marks)}" if marks else ""
                sections.append(
                    f'        <a href="{href}"{class_attr} data-sku="{spec.sku.lower()}">{spec.sku}{mark}</a>'
                )
            sections.append("      </div>")
            sections.append("    </details>")
        sections.append("  </section>")

    body = "\n".join(sections)
    nav = "\n".join(f'    <a href="#{bid}">{bucket_labels[bid]}</a>' for bid, families in buckets.items() if families)
    printed_total = sum(1 for spec in specs if spec.sku in printed)
    html = f"""\
<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Паспорта HOOCON — DA / SA / HV</title>
<style>
  :root {{
    --ink: #1a1a1a;
    --muted: #5a5a5a;
    --line: #e4e4e4;
    --chip: #f3f3f3;
    --accent: #0b57d0;
    --sticky-h: 7.5rem;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0 auto;
    padding: 0 16px 48px;
    max-width: 52rem;
    font: 14px/1.4 "Helvetica Neue", Helvetica, Arial, sans-serif;
    color: var(--ink);
  }}
  .top {{
    position: sticky;
    top: 0;
    z-index: 5;
    background: rgba(255, 255, 255, 0.96);
    backdrop-filter: blur(8px);
    border-bottom: 1px solid var(--line);
    padding: 14px 0 12px;
    margin: 0 -16px;
    padding-left: 16px;
    padding-right: 16px;
  }}
  h1 {{ font-size: 1.2rem; margin: 0 0 2px; }}
  .lead {{ color: var(--muted); margin: 0 0 10px; font-size: 13px; }}
  .tools {{
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    align-items: center;
  }}
  #q {{
    flex: 1 1 12rem;
    min-width: 10rem;
    padding: 8px 10px;
    border: 1px solid #ccc;
    border-radius: 6px;
    font: inherit;
  }}
  #q:focus {{ outline: 2px solid #cfe0ff; border-color: var(--accent); }}
  .jump {{
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
  }}
  .jump a {{
    display: inline-block;
    padding: 5px 9px;
    border-radius: 999px;
    background: var(--chip);
    color: var(--ink);
    text-decoration: none;
    font-size: 12px;
    font-weight: 600;
  }}
  .jump a:hover {{ background: #e8eefc; color: var(--accent); }}
  .meta {{
    margin: 8px 0 0;
    color: var(--muted);
    font-size: 12px;
  }}
  .bucket {{ margin-top: 18px; scroll-margin-top: calc(var(--sticky-h) + 8px); }}
  .bucket-title {{
    margin: 0 0 8px;
    font-size: 12px;
    letter-spacing: 0.06em;
    text-transform: uppercase;
    color: var(--muted);
  }}
  .family {{
    border: 1px solid var(--line);
    border-radius: 8px;
    margin: 0 0 8px;
    background: #fff;
  }}
  .family[hidden], .bucket[hidden], .skus a[hidden] {{ display: none !important; }}
  .family summary {{
    cursor: pointer;
    list-style: none;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    padding: 9px 12px;
    user-select: none;
  }}
  .family summary::-webkit-details-marker {{ display: none; }}
  .family summary::before {{
    content: "▸";
    color: var(--muted);
    margin-right: 6px;
    font-size: 11px;
  }}
  .family[open] summary::before {{ content: "▾"; }}
  .fam {{ font-weight: 700; }}
  .n {{
    color: var(--muted);
    font-size: 12px;
    font-variant-numeric: tabular-nums;
  }}
  .skus {{
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    padding: 0 10px 10px;
  }}
  .skus a {{
    display: inline-block;
    padding: 5px 8px;
    border-radius: 5px;
    background: var(--chip);
    color: var(--accent);
    text-decoration: none;
    font-size: 12.5px;
    font-variant-numeric: tabular-nums;
  }}
  .skus a:hover {{ background: #e8eefc; }}
  .skus a.etalon {{
    background: #eef6e8;
    color: #1b5e20;
    font-weight: 600;
  }}
  .skus a.printed {{
    background: #e8f0fe;
    color: #174ea6;
    font-weight: 600;
  }}
  .skus a.printed.etalon {{
    background: #eef6e8;
    color: #1b5e20;
  }}
  .tools-row {{
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    align-items: center;
    margin-top: 8px;
  }}
  #btn-mark-pdf {{
    border: 0;
    border-radius: 8px;
    padding: 8px 12px;
    background: var(--accent);
    color: #fff;
    font: inherit;
    font-weight: 600;
    cursor: pointer;
  }}
  #btn-mark-pdf:disabled {{
    opacity: 0.55;
    cursor: wait;
  }}
  #btn-mark-pdf.secondary {{
    background: #ececec;
    color: var(--ink);
  }}
  body.filter-on .family:not(.is-hit) {{ display: none; }}
  body.filter-on .family.is-hit {{ display: block; }}
  body.filter-on .family.is-hit {{ border-color: #c5d4f5; }}
</style>
</head>
<body>
  <div class="top">
    <h1>Паспорта HOOCON</h1>
    <p class="lead">A4 портрет × 4 · поиск по артикулу · синим — уже есть PDF
      в <code>_инструкции-pdf/паспорт изделия</code>.</p>
    <div class="tools">
      <input id="q" type="search" placeholder="Найти: da4mu, 24-as, fu…"
        autocomplete="off" spellcheck="false">
      <nav class="jump" aria-label="Серии">
{nav}
      </nav>
      <div class="tools-row">
        <button type="button" id="btn-mark-pdf"
          title="Пересканировать папку PDF и обновить синие метки">
          Обновить PDF-метки
        </button>
      </div>
    </div>
    <p class="meta" id="status" data-printed="{printed_total}"></p>
  </div>
{body}
<script>
(function () {{
  var q = document.getElementById("q");
  var status = document.getElementById("status");
  var btn = document.getElementById("btn-mark-pdf");
  var families = [].slice.call(document.querySelectorAll(".family"));
  var links = [].slice.call(document.querySelectorAll(".skus a"));
  var total = links.length;
  var printedTotal = parseInt(status.getAttribute("data-printed") || "0", 10) || 0;
  var CMD = "python3 _manuals-ru/scripts/mark_printed_passports.py";
  var SERVE = "python3 _manuals-ru/scripts/serve_passports.py";

  function setStatus(shown) {{
    var base = shown === total
      ? total + " артикулов"
      : "найдено " + shown + " из " + total;
    status.textContent = printedTotal
      ? base + " · PDF готово " + printedTotal
      : base;
  }}

  function apply() {{
    var raw = (q.value || "").trim().toLowerCase().replace(/\\s+/g, "");
    document.body.classList.toggle("filter-on", !!raw);
    var shown = 0;
    families.forEach(function (fam) {{
      var hits = 0;
      fam.querySelectorAll(".skus a").forEach(function (a) {{
        var sku = a.getAttribute("data-sku") || "";
        var ok = !raw || sku.indexOf(raw) !== -1;
        a.hidden = !ok;
        if (ok) hits++;
      }});
      fam.classList.toggle("is-hit", hits > 0);
      if (raw && hits > 0) fam.open = true;
      shown += hits;
    }});
    document.querySelectorAll(".bucket").forEach(function (b) {{
      if (!raw) {{
        b.hidden = false;
        return;
      }}
      b.hidden = !b.querySelector(".family.is-hit");
    }});
    setStatus(shown);
  }}

  function markPrinted() {{
    if (!btn || btn.disabled) return;
    if (location.protocol === "file:") {{
      window.alert(
        "Из file:// скрипт не запустить.\\n\\n" +
        "1) " + SERVE + "\\n" +
        "2) открыть http://127.0.0.1:8765/passports/\\n\\n" +
        "Или вручную:\\n" + CMD
      );
      return;
    }}
    btn.disabled = true;
    var prev = btn.textContent;
    btn.textContent = "Сканирую…";
    fetch("/__api/mark-printed", {{ method: "POST", cache: "no-store" }})
      .then(function (r) {{
        return r.json().then(function (data) {{
          return {{ ok: r.ok, data: data }};
        }});
      }})
      .then(function (res) {{
        if (!res.ok || !res.data.ok) {{
          throw new Error((res.data && res.data.error) || "ошибка API");
        }}
        location.reload();
      }})
      .catch(function (err) {{
        btn.disabled = false;
        btn.textContent = prev;
        window.alert(
          "Не удалось обновить метки.\\n" +
          (err && err.message ? err.message + "\\n\\n" : "") +
          "Запусти сервер:\\n" + SERVE + "\\n\\n" +
          "Или CLI:\\n" + CMD
        );
      }});
  }}

  if (btn) btn.addEventListener("click", markPrinted);
  q.addEventListener("input", apply);
  setStatus(total);
  if (location.hash === "#q" || /[?&]q=/.test(location.search)) q.focus();
}})();
</script>
</body>
</html>
"""
    path = ROOT / "passports" / "index.html"
    path.write_text(html, encoding="utf-8")
    print("wrote", path.relative_to(ROOT), f"printed={printed_total}/{len(specs)}")


def remove_legacy_sku_html() -> None:
    """Drop per-SKU passports that used to sit next to family landscape manuals."""
    names = {parse_sku(code).filename for code in published_sku_codes()}
    for series in ("DA", "SA"):
        folder = ROOT / series
        if not folder.is_dir():
            continue
        for path in folder.glob("*.html"):
            if path.name in names:
                path.unlink()
                print("removed", path.relative_to(ROOT))


def main() -> None:
    ensure_da2mu_wiring_crops()
    upright_sa5fu_dimension_labels()
    for note in sync_mounting_schemes():
        print(note)
    for note in sync_wiring_schemes():
        print(note)
    reset_passport_media()
    sync_passport_shared_assets()
    v24_note = (
        "Шаблон паспорта <strong>AC/DC 24&nbsp;В</strong>, "
        "класс защиты <strong>III</strong>.<br>"
        "Один артикул на документ."
    )
    v230_note = (
        "Шаблон паспорта <strong>AC 100…240&nbsp;В</strong>, "
        "класс защиты <strong>II</strong>.<br>\n"
        "      Один артикул на документ."
    )
    blank_note = (
        "Бланк паспорта A4 портрет × 4. Один артикул на документ.<br>Legacy альбом: <code>template-kit.html</code>."
    )
    root_js = "assets/"
    root_css = f"assets/passport-portrait.css?v={CSS_VER}"

    shells = {
        "template-passport.html": document(
            title="Паспорт — бланк (портрет × 4)",
            toolbar="Паспорт — бланк",
            sku="SKU-…",
            css_href=root_css,
            js_prefix=root_js,
            index_href="index.html",
            ctor_attrs="",
            voltage_note=blank_note,
            torque="… Нм",
            product_src="",
            wiring_src="",
            dims_src="",
            rot_src="",
            lead_heading="Назначение — подставить из PDF",
            lead_intro=INTRO_HTML,
            lead_items=[
                "Крутящий момент: … Нм",
                "Время поворота: &lt; … с",
                "Номинальное напряжение: …",
                "Управление: …",
            ],
            ttx_voltage="…",
            ttx_power=("… Вт при номинальном крутящем моменте<br>… Вт в режиме удержания"),
            ttx_prot="…",
            show_aux=True,
            rotation_copy=ROTATION_BLANK,
            logo_src="assets/hoocon-logo.png",
        ),
        "constructor.html": render_from_spec(
            build_spec("DA2MU24-D", at_root=True),
            at_root=True,
            include_ctor=True,
            ctor_attrs=' data-constructor="1" data-constructor-kit="1"',
            title="Конструктор паспорта (портрет × 4)",
            toolbar="Конструктор паспорта · эталон DA2MU24-D",
        ),
        "template-passport-v24.html": document(
            title="Паспорт V24 — AC/DC 24 В (портрет × 4)",
            toolbar="Паспорт V24 — 24 В",
            sku="DANMU24-D",
            css_href=root_css,
            js_prefix=root_js,
            index_href="index.html",
            ctor_attrs="",
            voltage_note=v24_note,
            torque="… Нм",
            product_src="",
            wiring_src="",
            dims_src="",
            rot_src="",
            lead_heading="… Нм — подставить управление из PDF",
            lead_intro=INTRO_HTML,
            lead_items=[
                "Крутящий момент: … Нм",
                "Время поворота: &lt; … с",
                "Номинальное напряжение: AC/DC 24 В",
                "Управление: вкл./выкл. (ON/OFF) или пропорциональное (модулирующее)",
            ],
            ttx_voltage="AC/DC 24 В, 50/60 Гц",
            ttx_power=("… Вт при номинальном крутящем моменте<br>… Вт в режиме удержания"),
            ttx_prot="III (безопасное сверхнизкое напряжение)",
            show_aux=True,
            rotation_copy=ROTATION_BLANK,
            logo_src="assets/hoocon-logo.png",
        ),
        "template-passport-v230.html": document(
            title="Паспорт V230 — AC 100…240 В (портрет × 4)",
            toolbar="Паспорт V230 — 230 В",
            sku="DANMU230-D",
            css_href=root_css,
            js_prefix=root_js,
            index_href="index.html",
            ctor_attrs="",
            voltage_note=v230_note,
            torque="… Нм",
            product_src="",
            wiring_src="",
            dims_src="",
            rot_src="",
            lead_heading="… Нм — подставить управление из PDF",
            lead_intro=INTRO_HTML,
            lead_items=[
                "Крутящий момент: … Нм",
                "Время поворота: &lt; … с",
                "Номинальное напряжение: AC 100…240 В",
                "Управление: вкл./выкл. (ON/OFF) или пропорциональное (модулирующее)",
            ],
            ttx_voltage="AC 100…240 В, 50/60 Гц",
            ttx_power=("… Вт при номинальном крутящем моменте<br>… Вт в режиме удержания"),
            ttx_prot="II (все изолировано / полная изоляция)",
            show_aux=True,
            rotation_copy=ROTATION_BLANK,
            logo_src="assets/hoocon-logo.png",
        ),
    }

    for name, html in shells.items():
        path = ROOT / name
        path.write_text(html, encoding="utf-8")
        print("wrote", path.relative_to(ROOT))

    specs = all_specs(from_passports=True)
    for spec in specs:
        out_dir = ROOT / "passports" / spec.series
        out_dir.mkdir(parents=True, exist_ok=True)
        out = out_dir / spec.filename
        out.write_text(
            render_from_spec(spec, from_passports=True),
            encoding="utf-8",
        )
        if spec.notes:
            print(spec.sku, ";", "; ".join(spec.notes))
    remove_legacy_sku_html()
    update_index(specs)
    write_passports_index(specs)
    print(f"wrote {len(specs)} DA/SA/HV passports → passports/")


if __name__ == "__main__":
    main()

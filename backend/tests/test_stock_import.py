"""Tests for 1C Excel stock import (Артикул + Остатки)."""

from __future__ import annotations

from io import BytesIO

import pytest
from openpyxl import Workbook

from catalog.etl.stock_import import (
    StockImportError,
    apply_stock_rows,
    build_stock_template_xlsx,
    import_stock_xlsx,
    normalize_stock_article_key,
    parse_stock_qty,
    parse_stock_rows,
    stock_article_is_ma_option,
)


def _xlsx_bytes(rows: list[list[object]]) -> BytesIO:
    book = Workbook()
    sheet = book.active
    assert sheet is not None
    for row in rows:
        sheet.append(row)
    buf = BytesIO()
    book.save(buf)
    buf.seek(0)
    return buf


def test_parse_stock_qty_floors_fraction() -> None:
    assert parse_stock_qty(3.9) == 3
    assert parse_stock_qty("1,5") == 1
    assert parse_stock_qty(0) == 0
    assert parse_stock_qty(-2) == -2
    assert parse_stock_qty("нет") is None
    assert parse_stock_qty(None) is None


def test_normalize_stock_article_key_bv_aliases() -> None:
    """1C BV bodies alias to CMS 8100-bv* keys; H81 kits stay distinct."""
    assert normalize_stock_article_key("BV232-A") == "BV232A"
    assert normalize_stock_article_key("BV232A") == "BV232A"
    assert normalize_stock_article_key("8100-bv232a") == "BV232A"
    assert normalize_stock_article_key("8100-BV232A") == "BV232A"
    assert normalize_stock_article_key("BV265 DN65") == "BV265"
    assert normalize_stock_article_key("BV2100") == "BV2100"
    assert normalize_stock_article_key("H8121-BV265") == "H8121-BV265"
    assert normalize_stock_article_key("H8103-BV265-24A") == "H8103-BV265-24A"
    assert normalize_stock_article_key("H8101-BV215A-24A") == "H8101-BV215A-24A"
    assert normalize_stock_article_key("DA5FU24-DS") == "DA5FU24-DS"
    assert normalize_stock_article_key("DA10FU24-AS 4-20 mA") == "DA10FU24-AS"
    assert normalize_stock_article_key("DA15FU24-AS 4-20mA") == "DA15FU24-AS"


def test_stock_article_is_ma_option() -> None:
    """4–20 mA warehouse note is an option on the same SKU, not HVA24-20."""
    assert stock_article_is_ma_option("DA10FU24-AS 4-20 mA") is True
    assert stock_article_is_ma_option("DA15FU24-AS 4-20mA") is True
    assert stock_article_is_ma_option("DA10FU24-AS 4–20 мА") is True
    assert stock_article_is_ma_option("DA10FU24-AS") is False
    assert stock_article_is_ma_option("HVA24-20") is False
    assert stock_article_is_ma_option("BV265 DN65") is False


def test_parse_stock_rows_requires_headers() -> None:
    buf = _xlsx_bytes([["Код", "Кол-во"], ["A", 1]])
    with pytest.raises(StockImportError, match="Артикул"):
        parse_stock_rows(buf)


def test_parse_stock_rows_accepts_ostatok_alias() -> None:
    buf = _xlsx_bytes([["Артикул", "Остаток"], ["DA1", 5], ["DA2", ""], ["", 9]])
    rows = parse_stock_rows(buf)
    assert rows == [("DA1", 5), ("DA2", None)]


def test_parse_stock_rows_accepts_svobodno_header() -> None:
    """1C export uses «Свободно» for free stock qty."""
    buf = _xlsx_bytes(
        [
            ["Наименование", "Свободно", "Артикул"],
            ["BR-H Кронштейн", 2, "BR-H"],
            ["Ghost", 9, "NOPE-X"],
        ],
    )
    rows = parse_stock_rows(buf)
    assert rows == [("BR-H", 2), ("NOPE-X", 9)]


@pytest.mark.django_db
def test_apply_stock_maps_bv232_hyphen_to_8100_sku() -> None:
    """Stock «BV232-A» updates CMS «8100-bv232a»; unknown H81 bare stays ignored."""
    from catalog.models import SKU, Category, Product

    cat = Category.objects.create(name="C", slug="stock-bv-c")
    product = Product.objects.create(name="P", slug="stock-bv-p", category=cat)
    body = SKU.objects.create(
        product=product,
        name="BV232",
        slug="stock-bv232a",
        sku_code="8100-bv232a",
        stock_qty=0,
    )
    other = SKU.objects.create(
        product=product,
        name="BV265",
        slug="stock-bv265",
        sku_code="8100-bv265",
        stock_qty=0,
    )

    report = apply_stock_rows(
        [
            ("BV232-A", 12),
            ("H8121-BV265", 99),
            ("BV265 DN65", 3),
        ],
    )
    body.refresh_from_db()
    other.refresh_from_db()
    assert body.stock_qty == 12
    assert other.stock_qty == 3
    assert report.updated == 2
    assert report.ignored_unknown == 1
    assert "H8121-BV265" in report.unknown_codes


@pytest.mark.django_db
def test_apply_stock_bare_h81_kit_fans_out_to_all_editions() -> None:
    """1C ``H8121-BV265`` sets qty on every electrical edition of that body."""
    from catalog.etl.h81_kits import KIT_CONTROL_SUFFIXES, KIT_VOLTAGES
    from catalog.models import SKU, Category, Product

    cat = Category.objects.create(name="C", slug="stock-h81-c")
    product = Product.objects.create(name="P", slug="stock-h81-p", category=cat)
    for voltage in KIT_VOLTAGES:
        for suffix in KIT_CONTROL_SUFFIXES:
            code = f"H8121-BV265-{voltage}{suffix}"
            SKU.objects.create(
                product=product,
                name=code,
                slug=f"stock-{code.lower()}",
                sku_code=code,
                stock_qty=0,
            )
    other = SKU.objects.create(
        product=product,
        name="other",
        slug="stock-h8121-bv280-24a",
        sku_code="H8121-BV280-24A",
        stock_qty=0,
    )

    report = apply_stock_rows([("H8121-BV265", 1)])
    other.refresh_from_db()

    assert report.updated == 8
    assert report.ignored_unknown == 0
    assert other.stock_qty == 0
    for sku in SKU.objects.filter(sku_code__istartswith="H8121-BV265-"):
        assert sku.stock_qty == 1
        assert sku.in_stock is True


@pytest.mark.django_db
def test_apply_stock_exact_h81_edition_does_not_fan_out() -> None:
    """Full ``H8121-BV265-24A`` updates only that edition."""
    from catalog.models import SKU, Category, Product

    cat = Category.objects.create(name="C", slug="stock-h81-e")
    product = Product.objects.create(name="P", slug="stock-h81-ep", category=cat)
    a = SKU.objects.create(
        product=product,
        name="A",
        slug="stock-h8121-24a",
        sku_code="H8121-BV265-24A",
        stock_qty=0,
    )
    sibling = SKU.objects.create(
        product=product,
        name="AS",
        slug="stock-h8121-24as",
        sku_code="H8121-BV265-24AS",
        stock_qty=0,
    )
    report = apply_stock_rows([("H8121-BV265-24A", 3)])
    a.refresh_from_db()
    sibling.refresh_from_db()
    assert report.updated == 1
    assert a.stock_qty == 3
    assert sibling.stock_qty == 0


def test_h81_kit_bare_stock_key() -> None:
    from catalog.etl.stock_import import h81_kit_bare_stock_key

    assert h81_kit_bare_stock_key("H8121-BV265") == "H8121-BV265"
    assert h81_kit_bare_stock_key("H8121-BV265-24AS") == "H8121-BV265"
    assert h81_kit_bare_stock_key("H8101-BV215A-230D") == "H8101-BV215A"
    assert h81_kit_bare_stock_key("BV265") is None
    assert h81_kit_bare_stock_key("DA5FU24-D") is None


@pytest.mark.django_db
def test_apply_stock_updates_known_ignores_unknown_keeps_missing() -> None:
    from catalog.models import SKU, Category, Product

    cat = Category.objects.create(name="C", slug="stock-c")
    product = Product.objects.create(name="P", slug="stock-p", category=cat)
    a = SKU.objects.create(
        product=product,
        name="A",
        slug="stock-a",
        sku_code="DA-A",
        stock_qty=1,
    )
    b = SKU.objects.create(
        product=product,
        name="B",
        slug="stock-b",
        sku_code="DA-B",
        stock_qty=7,
    )
    c = SKU.objects.create(
        product=product,
        name="C",
        slug="stock-c-sku",
        sku_code="DA-C",
        stock_qty=3,
    )

    report = apply_stock_rows(
        [
            ("DA-A", 10),
            ("UNKNOWN-X", 99),
            ("DA-B", 0),
            ("DA-B", None),  # last wins → bad
        ],
    )
    a.refresh_from_db()
    b.refresh_from_db()
    c.refresh_from_db()

    assert a.stock_qty == 10
    assert a.in_stock is True
    assert a.stock_updated_at is not None
    # last wins is None → bad_rows, DA-B not updated
    assert b.stock_qty == 7
    assert c.stock_qty == 3  # not in file
    assert report.updated == 1
    assert report.ignored_unknown == 1
    assert report.bad_rows == 1
    assert "UNKNOWN-X" in report.unknown_codes


@pytest.mark.django_db
def test_apply_stock_splits_ma_option_from_base_qty() -> None:
    """``DA10FU24-AS 4-20 mA`` updates stock_qty_ma; base row keeps stock_qty."""
    from catalog.models import SKU, Category, Product

    cat = Category.objects.create(name="C", slug="stock-ma-c")
    product = Product.objects.create(name="P", slug="stock-ma-p", category=cat)
    both = SKU.objects.create(
        product=product,
        name="AS",
        slug="stock-da10-as",
        sku_code="DA10FU24-AS",
        stock_qty=0,
        stock_qty_ma=0,
    )
    only_ma = SKU.objects.create(
        product=product,
        name="AS15",
        slug="stock-da15-as",
        sku_code="DA15FU24-AS",
        stock_qty=9,
        stock_qty_ma=0,
    )
    only_base = SKU.objects.create(
        product=product,
        name="D",
        slug="stock-da5-d",
        sku_code="DA5FU24-D",
        stock_qty=4,
        stock_qty_ma=11,
    )
    missing = SKU.objects.create(
        product=product,
        name="Keep",
        slug="stock-keep",
        sku_code="DA08MU24-AS",
        stock_qty=2,
        stock_qty_ma=3,
    )

    report = apply_stock_rows(
        [
            ("DA10FU24-AS 4-20 mA", 58),
            ("DA10FU24-AS", 251),
            ("DA15FU24-AS 4-20mA", 60),
            ("DA5FU24-D", 4),
        ],
    )
    both.refresh_from_db()
    only_ma.refresh_from_db()
    only_base.refresh_from_db()
    missing.refresh_from_db()

    assert both.stock_qty == 251
    assert both.stock_qty_ma == 58
    assert both.in_stock is True
    assert both.in_stock_ma is True
    assert only_ma.stock_qty == 9
    assert only_ma.stock_qty_ma == 60
    assert only_base.stock_qty == 4
    assert only_base.stock_qty_ma == 0
    assert missing.stock_qty == 2
    assert missing.stock_qty_ma == 3
    assert report.updated == 3
    assert report.ignored_unknown == 0


@pytest.mark.django_db
def test_import_stock_xlsx_end_to_end() -> None:
    from catalog.models import SKU, Category, Product

    cat = Category.objects.create(name="C2", slug="stock-c2")
    product = Product.objects.create(name="P2", slug="stock-p2", category=cat)
    sku = SKU.objects.create(
        product=product,
        name="S",
        slug="stock-s",
        sku_code="HVD-1",
        stock_qty=0,
    )
    buf = _xlsx_bytes([["Артикул", "Остатки"], ["hvd-1", 4.8], ["NOPE", 1]])
    report = import_stock_xlsx(buf)
    sku.refresh_from_db()
    assert sku.stock_qty == 4
    assert sku.in_stock is True
    assert report.updated == 1
    assert report.ignored_unknown == 1
    from catalog.models import StockSnapshotLine

    line = StockSnapshotLine.objects.get(article_key="HVD-1")
    assert line.qty == 4


@pytest.mark.django_db
def test_partial_stock_upload_keeps_snapshot_and_updates_live_qty() -> None:
    """A one-row fix and the template must not become the latest warehouse picture.

    Drop cards treat an article missing from the latest snapshot as quantity
    zero. Fewer than half the lines of the stored export (here 1 or 3 against
    8) updates live stock only. A full file of the same day still replaces
    that snapshot. ``force_snapshot`` stores a short historical file.
    """
    from datetime import date

    from catalog.etl.stock_snapshots import build_snapshot_drop_report, record_stock_snapshot
    from catalog.models import SKU, Category, Product, StockSnapshot, StockSnapshotLine

    cat = Category.objects.create(name="Частичный", slug="stock-partial-cat")
    product = Product.objects.create(name="Склад", slug="stock-partial-p", category=cat)
    codes = [f"PART-{index}" for index in range(8)]
    skus = [
        SKU.objects.create(
            product=product,
            name=code,
            slug=code.lower(),
            sku_code=code,
            stock_qty=10,
        )
        for code in codes
    ]
    full = [(code, 10) for code in codes]
    record_stock_snapshot(full, taken_on=date(2026, 8, 1))
    record_stock_snapshot(full, taken_on=date(2026, 10, 1))

    report = import_stock_xlsx(
        _xlsx_bytes([["Артикул", "Свободно"], ["PART-0", 1]]),
        taken_on=date(2026, 10, 21),
        source_name="правка.xlsx",
    )
    skus[0].refresh_from_db()
    skus[1].refresh_from_db()
    assert skus[0].stock_qty == 1
    assert skus[1].stock_qty == 10
    assert report.snapshot_kept is True
    assert "Снимок склада не заменён." in report.summary()
    assert StockSnapshot.objects.count() == 2

    template = import_stock_xlsx(BytesIO(build_stock_template_xlsx()), source_name="ostatki-shablon.xlsx")
    assert template.snapshot_kept is True
    assert StockSnapshot.objects.count() == 2
    week = build_snapshot_drop_report().window("7")
    assert week is not None
    assert week.latest_on == date(2026, 10, 1)
    assert week.dropped_qty == 0
    assert skus[1].pk not in week.sku_ids

    replaced = import_stock_xlsx(
        _xlsx_bytes([["Артикул", "Свободно"], *[[code, 7] for code in codes]]),
        taken_on=date(2026, 10, 1),
        source_name="Остатки товаров на 1 октября 2026.xlsx",
    )
    assert replaced.snapshot_kept is False
    kept = StockSnapshotLine.objects.get(snapshot__taken_on=date(2026, 10, 1), article_key="PART-1")
    assert kept.qty == 7
    assert StockSnapshotLine.objects.filter(snapshot__taken_on=date(2026, 10, 1)).count() == 8

    forced = import_stock_xlsx(
        _xlsx_bytes([["Артикул", "Свободно"], ["PART-0", 2]]),
        taken_on=date(2026, 7, 1),
        source_name="Остатки товаров 1 июля 2026.xlsx",
        force_snapshot=True,
    )
    assert forced.snapshot_kept is False
    assert StockSnapshotLine.objects.filter(snapshot__taken_on=date(2026, 7, 1)).count() == 1


def test_build_stock_template_xlsx_has_headers() -> None:
    rows = parse_stock_rows(BytesIO(build_stock_template_xlsx()))
    assert rows[0][0] == "DA5FU24-D"
    assert rows[0][1] == 10


@pytest.mark.django_db
def test_apply_stock_reports_unknown_codes_in_stable_order() -> None:
    """Ключи шли в порядке хэша set: отчёт и запись менялись от запуска к запуску."""
    report = apply_stock_rows([("ZZ-UNKNOWN", 1), ("AA-UNKNOWN", 2), ("MM-UNKNOWN", 3)])
    assert report.unknown_codes == ["AA-UNKNOWN", "MM-UNKNOWN", "ZZ-UNKNOWN"]


@pytest.mark.django_db
def test_full_stock_upload_zeroes_absent_skus() -> None:
    """Полная выгрузка 1С: отсутствующий в файле артикул снимается с остатка."""
    from datetime import date

    from catalog.etl.stock_snapshots import record_stock_snapshot
    from catalog.models import SKU, Category, Product, StockSnapshotLine

    cat = Category.objects.create(name="Полный склад", slug="stock-full-zero-cat")
    product = Product.objects.create(name="Склад", slug="stock-full-zero-product", category=cat)
    skus = []
    for index in range(4):
        code = f"FULL-{index}"
        skus.append(
            SKU.objects.create(
                product=product,
                name=code,
                slug=code.lower(),
                sku_code=code,
                stock_qty=10,
                stock_qty_ma=2 if code == "FULL-3" else 0,
            ),
        )
    record_stock_snapshot([(sku.sku_code, 10) for sku in skus], taken_on=date(2026, 10, 1))

    report = import_stock_xlsx(
        _xlsx_bytes([["Артикул", "Свободно"], ["FULL-0", 1], ["FULL-1", 2], ["FULL-2", 3]]),
        taken_on=date(2026, 10, 21),
        source_name="Остатки товаров на 21 октября 2026.xlsx",
    )

    for sku in skus:
        sku.refresh_from_db()
    assert [sku.stock_qty for sku in skus[:3]] == [1, 2, 3]
    assert skus[3].stock_qty == 0
    assert skus[3].stock_qty_ma == 0
    assert skus[3].stock_updated_at is not None
    assert report.updated == 3
    assert report.zeroed == 1
    assert "обнулено" in report.summary()
    assert report.snapshot_kept is False
    assert StockSnapshotLine.objects.filter(snapshot__taken_on=date(2026, 10, 21)).count() == 3


@pytest.mark.django_db
def test_short_stock_upload_does_not_zero_absent_skus() -> None:
    """Короткая правка меняет только свои строки и не трогает остальные остатки."""
    from datetime import date

    from catalog.etl.stock_snapshots import record_stock_snapshot
    from catalog.models import SKU, Category, Product

    cat = Category.objects.create(name="Короткий склад", slug="stock-short-zero-cat")
    product = Product.objects.create(name="Склад", slug="stock-short-zero-product", category=cat)
    codes = [f"SHORT-{index}" for index in range(8)]
    skus = [
        SKU.objects.create(
            product=product,
            name=code,
            slug=code.lower(),
            sku_code=code,
            stock_qty=10,
        )
        for code in codes
    ]
    record_stock_snapshot([(code, 10) for code in codes], taken_on=date(2026, 10, 1))

    report = import_stock_xlsx(
        _xlsx_bytes([["Артикул", "Свободно"], ["SHORT-0", 3]]),
        taken_on=date(2026, 10, 21),
        source_name="правка.xlsx",
    )

    for sku in skus:
        sku.refresh_from_db()
    assert skus[0].stock_qty == 3
    assert [sku.stock_qty for sku in skus[1:]] == [10] * 7
    assert report.zeroed == 0
    assert report.snapshot_kept is True
    assert "Артикулы, которых нет в файле, не менялись." in report.summary()


@pytest.mark.django_db
def test_forced_full_stock_upload_zeroes_absent_skus() -> None:
    """``force_snapshot`` означает полную выгрузку и для короткого файла."""
    from datetime import date

    from catalog.etl.stock_snapshots import record_stock_snapshot
    from catalog.models import SKU, Category, Product

    cat = Category.objects.create(name="Принудительный склад", slug="stock-force-zero-cat")
    product = Product.objects.create(name="Склад", slug="stock-force-zero-product", category=cat)
    codes = [f"FORCE-{index}" for index in range(8)]
    skus = [
        SKU.objects.create(
            product=product,
            name=code,
            slug=code.lower(),
            sku_code=code,
            stock_qty=10,
            stock_qty_ma=1,
        )
        for code in codes
    ]
    record_stock_snapshot([(code, 10) for code in codes], taken_on=date(2026, 10, 1))

    report = import_stock_xlsx(
        _xlsx_bytes([["Артикул", "Свободно"], ["FORCE-0", 3]]),
        taken_on=date(2026, 10, 21),
        source_name="полная.xlsx",
        force_snapshot=True,
    )

    for sku in skus:
        sku.refresh_from_db()
    assert skus[0].stock_qty == 3
    assert all(sku.stock_qty == 0 and sku.stock_qty_ma == 0 for sku in skus[1:])
    assert report.updated == 1
    assert report.zeroed == 7
    assert report.snapshot_kept is False


@pytest.mark.django_db
def test_apply_stock_zero_missing_zeroes_only_unmentioned_nonzero_skus() -> None:
    """Упомянутая битая строка не обнуляется; уже нулевой SKU не считается обнулённым."""
    from catalog.models import SKU, Category, Product

    cat = Category.objects.create(name="Нули", slug="stock-zero-unit-cat")
    product = Product.objects.create(name="Склад", slug="stock-zero-unit-product", category=cat)

    def make(code: str, qty: int, qty_ma: int = 0) -> SKU:
        return SKU.objects.create(
            product=product,
            name=code,
            slug=code.lower(),
            sku_code=code,
            stock_qty=qty,
            stock_qty_ma=qty_ma,
        )

    present = make("UNIT-IN", 1)
    missing = make("UNIT-MISSING", 7, 2)
    already_zero = make("UNIT-ZERO", 0, 0)
    bad = make("UNIT-BAD", 9, 4)

    report = apply_stock_rows([("UNIT-IN", 5), ("UNIT-BAD", None)], zero_missing=True)

    for sku in (present, missing, already_zero, bad):
        sku.refresh_from_db()
    assert present.stock_qty == 5
    assert missing.stock_qty == 0
    assert missing.stock_qty_ma == 0
    assert missing.stock_updated_at is not None
    assert already_zero.stock_updated_at is None
    assert bad.stock_qty == 9
    assert bad.stock_qty_ma == 4
    assert report.updated == 1
    assert report.zeroed == 1
    assert report.bad_rows == 1


@pytest.mark.django_db
def test_apply_stock_zero_missing_treats_bare_h81_row_as_mentioning_editions() -> None:
    """Bare-ключ H81 упоминает все издания корпуса, а чужое H81-издание обнуляется."""
    from catalog.models import SKU, Category, Product

    cat = Category.objects.create(name="H81", slug="stock-zero-h81-cat")
    product = Product.objects.create(name="Склад", slug="stock-zero-h81-product", category=cat)

    def make(code: str) -> SKU:
        return SKU.objects.create(
            product=product,
            name=code,
            slug=f"zero-{code.lower()}",
            sku_code=code,
            stock_qty=8,
            stock_qty_ma=1,
        )

    first = make("H8121-BV265-24A")
    second = make("H8121-BV265-230DS")
    other = make("H8101-BV215A-24A")

    report = apply_stock_rows([("H8121-BV265", 2)], zero_missing=True)

    for sku in (first, second, other):
        sku.refresh_from_db()
    assert first.stock_qty == 2
    assert second.stock_qty == 2
    assert first.stock_qty_ma == 0
    assert second.stock_qty_ma == 0
    assert other.stock_qty == 0
    assert other.stock_qty_ma == 0
    assert report.updated == 2
    assert report.zeroed == 1


@pytest.mark.django_db
def test_apply_stock_zero_missing_ma_only_row_zeroes_base_qty() -> None:
    """В полной выгрузке строка только 4–20 мА означает нулевой базовый остаток."""
    from catalog.models import SKU, Category, Product

    cat = Category.objects.create(name="mA", slug="stock-zero-ma-cat")
    product = Product.objects.create(name="Склад", slug="stock-zero-ma-product", category=cat)
    sku = SKU.objects.create(
        product=product,
        name="DA15",
        slug="stock-zero-da15fu24-as",
        sku_code="DA15FU24-AS",
        stock_qty=9,
        stock_qty_ma=0,
    )

    report = apply_stock_rows([("DA15FU24-AS 4-20mA", 60)], zero_missing=True)

    sku.refresh_from_db()
    assert sku.stock_qty == 0
    assert sku.stock_qty_ma == 60
    assert report.updated == 1
    assert report.zeroed == 0


@pytest.mark.django_db
@pytest.mark.parametrize(
    "rows",
    [
        [("PROTECT-UNKNOWN", 5)],
        [("PROTECT-KNOWN", None)],
        [],
    ],
)
def test_apply_stock_zero_missing_requires_numeric_match(rows: list[tuple[str, int | None]]) -> None:
    """Неизвестный, полностью битый или пустой файл не может обнулить склад."""
    from catalog.models import SKU, Category, Product

    cat = Category.objects.create(name="Защита", slug="stock-zero-protect-cat")
    product = Product.objects.create(name="Склад", slug="stock-zero-protect-product", category=cat)
    sku = SKU.objects.create(
        product=product,
        name="KNOWN",
        slug="stock-zero-protect-known",
        sku_code="PROTECT-KNOWN",
        stock_qty=7,
        stock_qty_ma=2,
    )

    report = apply_stock_rows(rows, zero_missing=True)

    sku.refresh_from_db()
    assert sku.stock_qty == 7
    assert sku.stock_qty_ma == 2
    assert sku.stock_updated_at is None
    assert report.zeroed == 0


@pytest.mark.django_db
def test_apply_stock_default_keeps_absent_skus() -> None:
    """Без ``zero_missing`` поведение merge-not-wipe сохраняется."""
    from catalog.models import SKU, Category, Product

    cat = Category.objects.create(name="Merge", slug="stock-zero-default-cat")
    product = Product.objects.create(name="Склад", slug="stock-zero-default-product", category=cat)
    present = SKU.objects.create(
        product=product,
        name="IN",
        slug="stock-zero-default-in",
        sku_code="DEFAULT-IN",
        stock_qty=1,
    )
    absent = SKU.objects.create(
        product=product,
        name="OUT",
        slug="stock-zero-default-out",
        sku_code="DEFAULT-OUT",
        stock_qty=7,
        stock_qty_ma=2,
    )

    report = apply_stock_rows([("DEFAULT-IN", 5)])

    present.refresh_from_db()
    absent.refresh_from_db()
    assert present.stock_qty == 5
    assert absent.stock_qty == 7
    assert absent.stock_qty_ma == 2
    assert absent.stock_updated_at is None
    assert report.zeroed == 0

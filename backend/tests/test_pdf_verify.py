"""Behavioral regression tests for fail-closed PDF manual/passport verification.

Verifies the publication invariant from audit M-4 and every trust-boundary
abuse case (rogue files, swapped manuals, BR stem spoofing, root/nested/dup
discovery drift, mirror leftovers, JS/attachments, oversize, h81 verify-only).
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import time
from functools import lru_cache
from pathlib import Path

import pypdfium2 as pdfium
import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from catalog.etl.pdf_verify import (
    DEFAULT_ALLOWLIST_PATH,
    DEFAULT_INSTRUCTIONS_MANIFEST_PATH,
    DEFAULT_PASSPORTS_MANIFEST_PATH,
    PassportManifestEntry,
    canonical_passport_spec,
    load_allowlist,
    load_instructions_manifest,
    load_passports_manifest,
    stage_verified_files,
    verify_h81_catalog_pdf,
    verify_manuals_directory,
    verify_manuals_directory_with_payloads,
    verify_manuals_from_manifest,
    verify_passport_bytes,
)
from catalog.management.commands.attach_manual_pdfs import _attach_db_lock
from catalog.models import SKU, Category, Product, ProductFile

_FONT_PATH = Path(__file__).resolve().parents[1] / "assets" / "fonts" / "DejaVuSans.ttf"


@lru_cache(maxsize=1)
def _ensure_cyrillic_font() -> str:
    name = "TestDejaVu"
    pdfmetrics.registerFont(TTFont(name, str(_FONT_PATH)))
    return name


def make_pdf_bytes(pages: list[list[str]]) -> bytes:
    """Build a real multi-page Cyrillic PDF readable by pypdfium2."""
    font_name = _ensure_cyrillic_font()
    buf = io.BytesIO()
    pdf = canvas.Canvas(buf)
    for lines in pages:
        pdf.setFont(font_name, 10)
        y = 780
        for line in lines:
            pdf.drawString(40, y, line)
            y -= 16
        pdf.showPage()
    pdf.save()
    return buf.getvalue()


def make_pdf_with_js_bytes() -> bytes:
    """Build a minimal valid 2-page PDF containing a PDFium-detectable JavaScript action."""
    return (
        b"%PDF-1.4\n"
        b"1 0 obj << /Type /Catalog /Pages 2 0 R /Names << /JavaScript 5 0 R >> >> endobj\n"
        b"2 0 obj << /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >> endobj\n"
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] >> endobj\n"
        b"4 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] >> endobj\n"
        b"5 0 obj << /Names [(evil) 6 0 R] >> endobj\n"
        b"6 0 obj << /Type /Action /S /JavaScript /JS (app.alert('x')) >> endobj\n"
        b"xref\n0 7\n"
        b"0000000000 65535 f \n"
        b"0000000009 00000 n \n"
        b"0000000092 00000 n \n"
        b"0000000157 00000 n \n"
        b"0000000226 00000 n \n"
        b"0000000295 00000 n \n"
        b"0000000337 00000 n \n"
        b"trailer << /Size 7 /Root 1 0 R >>\nstartxref\n411\n%%EOF\n"
    )


def make_actuator_passport(
    *,
    sku: str,
    cover_sku: str | None = None,
    voltage: str,
    torque_nm: int,
    damper_area: str,
    running_time: str,
    ip_rating: str,
    power_work: str,
    power_hold: str,
) -> bytes:
    """Render a 4-page GOST-style actuator passport matching real layout."""
    p1 = [
        "hoocon.ru · лист 1/4",
        "ПАСПОРТ ИЗДЕЛИЯ",
        f"Электропривод Hoocon {cover_sku or sku}",
        f"Номинальное напряжение: {voltage}",
    ]
    p2 = [
        "hoocon.ru · лист 2/4",
        "ОСНОВНЫЕ ТЕХНИЧЕСКИЕ ХАРАКТЕРИСТИКИ",
        f"Крутящий момент: {torque_nm} Нм",
        f"Площадь обслуживаемой заслонки до {damper_area} м²",
        f"Время поворота: {running_time}",
        f"Напряжение питания: {voltage}",
        f"Степень защиты корпуса {ip_rating}",
        "Потребляемая мощность",
        f"{power_work} при номинальном крутящем моменте",
        f"{power_hold} в режиме удержания",
        "Сечение кабеля 0,5 мм²",
    ]
    p3 = [
        "hoocon.ru · лист 3/4",
        "Габаритные размеры привода (мм)",
        "Монтажная схема",
    ]
    p4 = [
        "hoocon.ru · лист 4/4",
        "Комплектность",
        f"Электропривод {sku} — 1 шт.",
        "Свидетельство о приёмке",
    ]
    return make_pdf_bytes([p1, p2, p3, p4])


def make_h81_passport(
    *,
    sku: str,
    voltage: str,
    dn: int,
    kvs: str,
    ways: str,
    running_time: str,
    ip_rating: str,
    power_work: str,
    power_hold: str,
) -> bytes:
    """Render a 4-page H81 ball-valve kit passport matching real layout."""
    p1 = [
        "hoocon.ru · лист 1/4",
        "ПАСПОРТ ИЗДЕЛИЯ",
        f"Шаровой кран с электроприводом Hoocon {sku}",
        f"Номинальное напряжение: {voltage}",
    ]
    p2 = [
        "hoocon.ru · лист 2/4",
        "ОСНОВНЫЕ ТЕХНИЧЕСКИЕ ХАРАКТЕРИСТИКИ",
        f"Условный проход DN {dn}",
        f"Пропускная способность Kvs {kvs}",
        f"Вид {ways}",
        f"Время поворота: {running_time}",
        f"Напряжение питания: {voltage}",
        f"Степень защиты корпуса {ip_rating}",
        "Потребляемая мощность",
        f"{power_work} при номинальном крутящем моменте",
        f"{power_hold} в режиме удержания",
        "Сечение кабеля 0,5 мм²",
    ]
    p3 = [
        "hoocon.ru · лист 3/4",
        "Габаритные размеры (мм)",
        "Электрическая схема",
    ]
    p4 = [
        "hoocon.ru · лист 4/4",
        "Комплектность",
        f"Комплект {sku} — 1 шт.",
        "Свидетельство о приёмке",
    ]
    return make_pdf_bytes([p1, p2, p3, p4])


def _scaffold_dirs(tmp_path: Path) -> Path:
    for sub in ("RU", "EN", "паспорт изделия"):
        (tmp_path / sub).mkdir(parents=True, exist_ok=True)
    return tmp_path


def test_valid_passports_match_manual_sources_of_truth() -> None:
    """Passports with canonical manual values (DA8MU, DA10FU, SA7MU, H8101) pass."""
    # Source: RU/DA8MU-A_AS.pdf -> 8 Nm, 0.8 m2, < 55 s, 24 V, IP44, 4.5 W / 1 W
    da8 = make_actuator_passport(
        sku="DA8MU24-A",
        voltage="AC/DC 24 В, 50/60 Гц",
        torque_nm=8,
        damper_area="0,8",
        running_time="< 55 с (95°)",
        ip_rating="IP44",
        power_work="4,5 Вт",
        power_hold="1 Вт",
    )
    res_da8 = verify_passport_bytes("DA8MU24-A", da8, rel_path="паспорт изделия/DA8MU24-A — паспорт (RU).pdf")
    assert res_da8.status == "valid", res_da8.issues

    # Source: RU/DA10FU-D_DS.pdf -> 10 Nm, 1.0 m2, < 100 s / spring < 25 s, 24 V, IP54, 5 W / 3 W
    da10 = make_actuator_passport(
        sku="DA10FU24-D",
        voltage="AC/DC 24 В, 50/60 Гц",
        torque_nm=10,
        damper_area="1,0",
        running_time="< 100 с / возврат пружины < 25 с",
        ip_rating="IP54",
        power_work="5 Вт",
        power_hold="3 Вт",
    )
    res_da10 = verify_passport_bytes("DA10FU24-D", da10, rel_path="паспорт изделия/DA10FU24-D — паспорт (RU).pdf")
    assert res_da10.status == "valid", res_da10.issues

    # Source: RU/SA7MU-DS.pdf p.2 -> 7 Nm, 0.7 m2, < 30 s (95°), 24 V, IP54, 5 W / 1 W
    sa7 = make_actuator_passport(
        sku="SA7MU24-DS",
        voltage="AC/DC 24 В, 50/60 Гц",
        torque_nm=7,
        damper_area="0,7",
        running_time="< 30 с (95°)",
        ip_rating="IP54",
        power_work="5 Вт",
        power_hold="1 Вт",
    )
    res_sa7 = verify_passport_bytes("SA7MU24-DS", sa7, rel_path="паспорт изделия/SA7MU24-DS — паспорт (RU).pdf")
    assert res_sa7.status == "valid", res_sa7.issues

    # Source: 2026 ball-valve catalog (h81_kits.py) -> DN 15, Kvs 1.6, 2-ходовый, < 60 s, 24 V, IP54, 3 W / 1 W
    h81 = make_h81_passport(
        sku="H8101-BV215A-24D",
        voltage="AC/DC 24 В",
        dn=15,
        kvs="1,6",
        ways="2-ходовый",
        running_time="< 60 с (на угол 90°)",
        ip_rating="IP54",
        power_work="3 Вт",
        power_hold="1 Вт",
    )
    res_h81 = verify_passport_bytes(
        "H8101-BV215A-24D",
        h81,
        rel_path="паспорт изделия/H8101-BV215A-24D — паспорт (RU).pdf",
    )
    assert res_h81.status == "valid", res_h81.issues


def test_h2_discrepancies_are_blocked_and_reported() -> None:
    """Exact audit H-2 defects (DAFU missing motor time, SA7MU 45 s instead of 30 s) fail closed."""
    bad_dafu = make_actuator_passport(
        sku="DA10FU24-D",
        voltage="AC/DC 24 В, 50/60 Гц",
        torque_nm=10,
        damper_area="1,0",
        running_time="≤ 25 с",
        ip_rating="IP54",
        power_work="5 Вт",
        power_hold="3 Вт",
    )
    res_dafu = verify_passport_bytes(
        "DA10FU24-D",
        bad_dafu,
        rel_path="паспорт изделия/DA10FU24-D — паспорт (RU).pdf",
    )
    assert res_dafu.status == "error"
    assert [i.field for i in res_dafu.issues] == ["running_time"]
    assert "100" in res_dafu.issues[0].expected and "25" in res_dafu.issues[0].expected

    bad_sa7 = make_actuator_passport(
        sku="SA7MU24-DS",
        voltage="AC/DC 24 В, 50/60 Гц",
        torque_nm=7,
        damper_area="0,7",
        running_time="< 45 с (95°)",
        ip_rating="IP54",
        power_work="5 Вт",
        power_hold="1 Вт",
    )
    res_sa7 = verify_passport_bytes(
        "SA7MU24-DS",
        bad_sa7,
        rel_path="паспорт изделия/SA7MU24-DS — паспорт (RU).pdf",
    )
    assert res_sa7.status == "error"
    assert [i.field for i in res_sa7.issues] == ["running_time"]
    assert res_sa7.issues[0].expected == "30 с"


def test_critical_spec_mismatches_corrupt_and_js_pdfs_fail_closed() -> None:
    """Wrong voltage/torque/IP/cover SKU, unparseable bytes, JS actions, or unknown SKU fail closed."""
    bad_fields = make_actuator_passport(
        sku="DA8MU24-A",
        cover_sku="DA16MU230-A",
        voltage="AC 100…240 В, 50/60 Гц",
        torque_nm=16,
        damper_area="1,6",
        running_time="< 55 с (95°)",
        ip_rating="IP54",
        power_work="4,5 Вт",
        power_hold="1 Вт",
    )
    res = verify_passport_bytes("DA8MU24-A", bad_fields, rel_path="паспорт изделия/DA8MU24-A — паспорт (RU).pdf")
    assert res.status == "error"
    fields = {i.field for i in res.issues}
    assert {"sku_on_cover", "voltage", "torque_nm", "damper_area", "ip_rating"} <= fields

    # Unparseable / truncated PDF bytes (has %PDF header, fails pypdfium2).
    broken = verify_passport_bytes(
        "DA8MU24-A",
        b"%PDF-1.4\ntruncated-garbage-not-a-valid-xref",
        rel_path="паспорт изделия/DA8MU24-A — паспорт (RU).pdf",
    )
    assert broken.status == "error"
    assert [i.field for i in broken.issues] == ["pdf_parse_error"]

    # Active JavaScript inside PDF fails closed (non-allowlistable).
    js_res = verify_passport_bytes(
        "DA8MU24-A",
        make_pdf_with_js_bytes(),
        rel_path="паспорт изделия/DA8MU24-A — паспорт (RU).pdf",
    )
    assert js_res.status == "error"
    assert [i.field for i in js_res.issues] == ["unsafe_pdf_content"]

    # Valid 1-page PDF (passport requires >= 2 pages) fails closed.
    one_page = verify_passport_bytes(
        "DA8MU24-A",
        make_pdf_bytes([["Hoocon DA8MU24-A"]]),
        rel_path="паспорт изделия/DA8MU24-A — паспорт (RU).pdf",
    )
    assert one_page.status == "error"
    assert [i.field for i in one_page.issues] == ["pdf_parse_error"]

    # Unknown SKU outside ETL canon fails closed.
    assert canonical_passport_spec("FAKE99MU24-A") is None
    unknown = verify_passport_bytes(
        "FAKE99MU24-A",
        make_pdf_bytes([["p1"], ["p2"]]),
        rel_path="паспорт изделия/FAKE99MU24-A — паспорт (RU).pdf",
    )
    assert unknown.status == "error"
    assert [i.field for i in unknown.issues] == ["unknown_sku_canon"]


def test_dafqu_canonical_spec_and_passport_verification() -> None:
    """M1 regression: DAFQU SKUs parse cleanly without AttributeError and validate against canon."""
    spec = canonical_passport_spec("DA10FQU24-D")
    assert spec is not None
    assert spec.family == "DAFQU"
    assert spec.voltage == "24"
    assert spec.torque_nm == 10
    assert spec.ip_rating == "IP54"


def _append_incremental_catalog_update(
    base_pdf: bytes, *, prefix_mask: bytes, catalog_body: bytes, suffix: bytes = b""
) -> bytes:
    """Append a real PDF incremental update overriding /Root with a valid xref readable by pypdfium2."""
    root_match = re.search(rb"/Root\s+(\d+)\s+0\s+R", base_pdf)
    size_match = re.search(rb"/Size\s+(\d+)", base_pdf)
    xref_match = re.search(rb"startxref\s+(\d+)", base_pdf)
    pages_match = re.search(rb"/Pages\s+(\d+)\s+0\s+R", base_pdf)
    assert root_match and size_match and xref_match and pages_match
    root_num = int(root_match.group(1))
    size_num = int(size_match.group(1))
    prev_xref = int(xref_match.group(1))
    pages_num = int(pages_match.group(1))

    out = bytearray(base_pdf)
    if not out.endswith(b"\n"):
        out.extend(b"\n")
    out.extend(prefix_mask)
    obj_offset = len(out)
    out.extend(f"{root_num} 0 obj\n".encode("ascii"))
    out.extend(catalog_body.replace(b"PAGES_REF", f"{pages_num} 0 R".encode("ascii")))
    out.extend(b"\nendobj\n")
    out.extend(suffix)
    new_xref = len(out)
    out.extend(f"xref\n{root_num} 1\n{obj_offset:010d} 00000 n \n".encode("ascii"))
    out.extend(
        f"trailer << /Size {size_num} /Root {root_num} 0 R /Prev {prev_xref} >>\n"
        f"startxref\n{new_xref}\n%%EOF\n".encode("ascii"),
    )
    return bytes(out)


def _make_4p_da8_passport(*, opaque_cover: bool = False) -> bytes:
    """Build a valid 4-page GOST DA8MU24-A passport; optionally cover every page with an opaque overlay."""
    pages = [
        [
            "hoocon.ru · лист 1/4",
            "ПАСПОРТ ИЗДЕЛИЯ",
            "Электропривод Hoocon DA8MU24-A",
            "Номинальное напряжение: AC/DC 24 В",
        ],
        [
            "hoocon.ru · лист 2/4",
            "Крутящий момент: 8 Нм",
            "Площадь обслуживаемой заслонки до 0,8 м²",
            "Время поворота: < 55 с (95°)",
            "Напряжение питания: AC/DC 24 В, 50/60 Гц",
            "Степень защиты корпуса IP44",
            "Потребляемая мощность",
            "4,5 Вт при номинальном крутящем моменте",
            "1 Вт в режиме удержания",
            "Сечение кабеля 0,5 мм²",
        ],
        ["hoocon.ru · лист 3/4", "Габаритные размеры привода (мм)", "Монтажная схема"],
        ["hoocon.ru · лист 4/4", "Комплектность", "Электропривод DA8MU24-A — 1 шт.", "Свидетельство о приёмке"],
    ]
    font_name = _ensure_cyrillic_font()
    buf = io.BytesIO()
    pdf = canvas.Canvas(buf)
    for lines in pages:
        pdf.setFont(font_name, 10)
        y = 780
        for line in lines:
            pdf.drawString(40, y, line)
            y -= 16
        if opaque_cover:
            # Visual-overlay attack (H1): opaque box hiding the real page while keeping the text layer intact.
            pdf.setFillColorRGB(1.0, 0.0, 0.0)
            pdf.rect(0, 0, 600, 850, fill=1, stroke=0)
        pdf.showPage()
    pdf.save()
    return buf.getvalue()


def test_c1_real_xref_active_content_bypasses_and_m1_linear_speed() -> None:
    """C1/M1 regression: real xref PDFs with CR comment, unclosed '(', fake stream, padded /ObjStm, and 20 MiB DoS."""
    rel = "паспорт изделия/DA8MU24-A — паспорт (RU).pdf"
    base_4p = _make_4p_da8_passport()
    assert verify_passport_bytes("DA8MU24-A", base_4p, rel_path=rel).status == "valid"

    js_catalog = b"<< /Type /Catalog /Pages PAGES_REF /OpenAction << /S /JavaScript /JS (app.alert(1)) >> >>"
    c1_cases: list[tuple[str, bytes]] = [
        (
            "cr_comment_openaction",
            _append_incremental_catalog_update(
                base_4p,
                prefix_mask=b"%comment\r",
                catalog_body=b"%x\r" + js_catalog,
            ),
        ),
        (
            "unclosed_paren_openaction",
            _append_incremental_catalog_update(
                base_4p,
                prefix_mask=b"% (\n",
                catalog_body=js_catalog,
            ),
        ),
        (
            "fake_stream_hiding_xref_catalog",
            _append_incremental_catalog_update(
                base_4p,
                prefix_mask=b"<<>>\nstream\n",
                catalog_body=js_catalog,
                suffix=b"endstream\n",
            ),
        ),
        (
            "padded_objstm_beyond_1024",
            _append_incremental_catalog_update(
                base_4p,
                prefix_mask=b"99 0 obj << /Type /ObjStm /Pad [" + b"0 " * 1200 + b"] >> endobj\n",
                catalog_body=b"<< /Type /Catalog /Pages PAGES_REF >>",
            ),
        ),
        (
            "hex_obfuscated_openaction",
            _append_incremental_catalog_update(
                base_4p,
                prefix_mask=b"",
                catalog_body=b"<< /Type /Catalog /Pages PAGES_REF /Open#41ction << /S /Java#53cript /JS (1) >> >>",
            ),
        ),
        (
            "openaction_launch",
            _append_incremental_catalog_update(
                base_4p,
                prefix_mask=b"",
                catalog_body=b"<< /Type /Catalog /Pages PAGES_REF /OpenAction << /S /Launch /F (cmd.exe) >> >>",
            ),
        ),
    ]
    for label, poisoned in c1_cases:
        # Confirm each PoC is a genuine PDFium-parseable 4-page PDF with valid xref, not a fragment.
        doc = pdfium.PdfDocument(poisoned)
        try:
            assert len(doc) == 4, f"{label} did not produce valid 4-page PDF"
        finally:
            doc.close()
        res = verify_passport_bytes("DA8MU24-A", poisoned, rel_path=rel, strict=True)
        assert res.status == "error", f"{label} bypassed verification!"
        assert [i.field for i in res.issues] == ["unsafe_pdf_content"], f"{label}: {res.issues}"

    # M1 regression: 20 MiB of repeated 'stream\n' finishes in strictly linear time (< 1.0 s).
    dos_payload = b"%PDF-1.4\n" + b"stream\n" * (20 * 1024 * 1024 // 7)
    t0 = time.monotonic()
    dos_res = verify_passport_bytes("DA8MU24-A", dos_payload, rel_path=rel)
    elapsed = time.monotonic() - t0
    assert dos_res.status == "error"
    assert elapsed < 1.0, f"Scanner took {elapsed:.2f}s on 20 MiB 'stream\\n' input (possible O(N^2))"


def test_h1_visual_overlay_and_extra_pages_blocked_by_manifest_and_structure() -> None:
    """H1 regression: opaque visual overlay over valid text layer is blocked by sha256 passports manifest."""
    rel = "паспорт изделия/DA8MU24-A — паспорт (RU).pdf"
    good_4p = _make_4p_da8_passport(opaque_cover=False)
    overlaid_4p = _make_4p_da8_passport(opaque_cover=True)
    approved_manifest = {
        rel: PassportManifestEntry(
            rel_path=rel,
            sha256=hashlib.sha256(good_4p).hexdigest(),
            sku_code="DA8MU24-A",
        ),
    }

    # Approved 4-page passport passes both Layer B (ТТХ/structure) and Layer A (sha256 manifest).
    assert (
        verify_passport_bytes("DA8MU24-A", good_4p, rel_path=rel, passports_manifest=approved_manifest).status
        == "valid"
    )
    # Visually overlaid passport has identical text layer, but sha256 manifest blocks it fail-closed.
    overlaid_res = verify_passport_bytes(
        "DA8MU24-A",
        overlaid_4p,
        rel_path=rel,
        passports_manifest=approved_manifest,
    )
    assert overlaid_res.status == "error"
    assert [i.field for i in overlaid_res.issues] == ["unapproved_passport"]

    # Appended 5th page / 8-page concatenated passport / swapped page 4 fail Layer B structure checks.
    p1 = [
        "hoocon.ru · лист 1/4",
        "ПАСПОРТ ИЗДЕЛИЯ",
        "Электропривод Hoocon DA8MU24-A",
        "Номинальное напряжение: AC/DC 24 В",
    ]
    p2 = [
        "hoocon.ru · лист 2/4",
        "Крутящий момент: 8 Нм",
        "Площадь обслуживаемой заслонки до 0,8 м²",
        "Время поворота: < 55 с (95°)",
        "Напряжение питания: AC/DC 24 В, 50/60 Гц",
        "Степень защиты корпуса IP44",
        "Потребляемая мощность",
        "4,5 Вт при номинальном крутящем моменте",
        "1 Вт в режиме удержания",
        "Сечение кабеля 0,5 мм²",
    ]
    p3 = ["hoocon.ru · лист 3/4", "Габаритные размеры привода (мм)", "Монтажная схема"]
    p4 = ["hoocon.ru · лист 4/4", "Комплектность", "Электропривод DA8MU24-A — 1 шт.", "Свидетельство о приёмке"]

    for extra_pages in (
        [p1, p2, p3, p4, ["ДОГОВОР №123, Иванов И.И., паспорт 4500 123456"]],
        [p1, p2, p3, p4, p1, p2, p3, p4],
        [p1, p2, p3, ["Договор поставки с ПДн клиента Иванов"]],
    ):
        res = verify_passport_bytes("DA8MU24-A", make_pdf_bytes(extra_pages), rel_path=rel)
        assert res.status == "error"
        assert res.issues[0].field == "passport_structure_error"


def test_h81_catalog_rejects_symlink_oversize_unapproved_and_active_js(tmp_path: Path) -> None:
    """M4 regression: H81 catalog rejects symlinks, oversize, unapproved 25-page decoy, and OpenAction JS."""
    real_pdf = tmp_path / "real.pdf"
    real_pdf.write_bytes(make_pdf_bytes([["H81"]]))
    sym = tmp_path / "link.pdf"
    sym.symlink_to(real_pdf)
    rep_sym = verify_h81_catalog_pdf(pdf_path=sym)
    assert not rep_sym.ok
    assert rep_sym.errors[0].issues[0].field == "symlink"

    # Fake 25-page PDF is rejected by default sha256 pin BEFORE parsing.
    decoy_25p = tmp_path / "decoy-25p.pdf"
    decoy_25p.write_bytes(make_pdf_bytes([[f"Чужой документ стр. {i}"] for i in range(1, 26)]))
    rep_decoy = verify_h81_catalog_pdf(pdf_path=decoy_25p)
    assert not rep_decoy.ok
    assert rep_decoy.errors[0].issues[0].field == "unapproved_manual"

    js_pdf = tmp_path / "h81-js.pdf"
    js_pdf.write_bytes(
        b"%PDF-1.4\n1 0 obj << /Type /Catalog /OpenAction << /S /JavaScript /JS (1) >> >> endobj\n%%EOF\n",
    )
    rep_js = verify_h81_catalog_pdf(pdf_path=js_pdf, instructions_manifest_path=None)
    assert not rep_js.ok
    assert rep_js.errors[0].issues[0].field == "unsafe_pdf_content"

    huge = tmp_path / "h81-huge.pdf"
    with huge.open("wb") as fh:
        fh.seek(101 * 1024 * 1024)
        fh.write(b"\0")
    rep_huge = verify_h81_catalog_pdf(pdf_path=huge)
    assert not rep_huge.ok
    assert rep_huge.errors[0].issues[0].field == "oversize_pdf"


def test_m1_power_regex_is_linear_and_sha_checked_before_pdfium(monkeypatch: pytest.MonkeyPatch) -> None:
    """M1 regression: repeated 'Потребляемая мощность' is O(N) and unapproved bytes never invoke PDFium."""
    from catalog.etl import pdf_verify

    spec = canonical_passport_spec("DA8MU24-A")
    assert spec is not None
    # 8000 repeats of 'Потребляемая мощность' without stop word used to take ~20s in quadratic regex.
    p2_evil = "Потребляемая мощность " * 8000
    t0 = time.monotonic()
    pdf_verify._compare_passport_text(spec, "DA8MU24-A", p2_evil)
    assert (time.monotonic() - t0) < 0.2

    def _boom(*_args, **_kwargs):
        raise AssertionError("PDFium should never be called for unapproved sha256!")

    monkeypatch.setattr(pdf_verify, "_open_pdf_pages_from_bytes", _boom)
    res_p = verify_passport_bytes(
        "DA8MU24-A",
        b"not-even-a-pdf-bomb",
        rel_path="паспорт изделия/DA8MU24-A — паспорт (RU).pdf",
        passports_manifest={},
    )
    assert res_p.status == "error" and res_p.issues[0].field == "unapproved_passport"
    res_m = pdf_verify.verify_manual_bytes(
        b"not-even-a-pdf-bomb",
        rel_path="RU/DA5FU-D_DS.pdf",
        instructions_manifest={},
    )
    assert res_m.status == "error" and res_m.issues[0].field == "unapproved_manual"


def test_oversize_passport_rejected_before_parsing(tmp_path: Path) -> None:
    """Oversize (>20 MiB) passport is rejected via lstat before reading/parsing."""
    root = _scaffold_dirs(tmp_path)
    huge = root / "паспорт изделия" / "DA8MU24-A — паспорт (RU).pdf"
    with huge.open("wb") as fh:
        fh.seek(21 * 1024 * 1024)
        fh.write(b"\0")
    report = verify_manuals_directory(root, allowlist_path=None, instructions_manifest_path=None)
    assert not report.ok
    assert [i.field for i in report.errors[0].issues] == ["oversize_pdf"]


def test_allowlist_is_sha256_pinned_and_rejects_disallowed_fields(tmp_path: Path) -> None:
    """Allowlist lets pinned legacy bytes pass, blocks strict/modified bytes, and forbids bypassing voltage."""
    bad_sa7 = make_actuator_passport(
        sku="SA7MU24-DS",
        voltage="AC/DC 24 В, 50/60 Гц",
        torque_nm=7,
        damper_area="0,7",
        running_time="< 45 с (95°)",
        ip_rating="IP54",
        power_work="5 Вт",
        power_hold="1 Вт",
    )
    rel = "паспорт изделия/SA7MU24-DS — паспорт (RU).pdf"
    sha = hashlib.sha256(bad_sa7).hexdigest()

    allow_file = tmp_path / "allow.json"
    allow_file.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "groups": {"H-2": "known H-2 legacy"},
                "entries": [{"rel_path": rel, "sha256": sha, "fields": ["running_time"], "group": "H-2"}],
            },
        ),
        encoding="utf-8",
    )
    allowlist = load_allowlist(allow_file)

    allowed = verify_passport_bytes("SA7MU24-DS", bad_sa7, rel_path=rel, allowlist=allowlist, strict=False)
    assert allowed.status == "allowlisted_legacy"
    assert allowed.allowlist_group == "H-2"

    strict_res = verify_passport_bytes("SA7MU24-DS", bad_sa7, rel_path=rel, allowlist=allowlist, strict=True)
    assert strict_res.status == "error"

    modified_res = verify_passport_bytes(
        "SA7MU24-DS",
        bad_sa7 + b"\n%touched",
        rel_path=rel,
        allowlist=allowlist,
        strict=False,
    )
    assert modified_res.status == "error"

    evil_allow = tmp_path / "evil.json"
    evil_allow.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "entries": [{"rel_path": rel, "sha256": sha, "fields": ["voltage"], "group": "evil"}],
            },
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="non-allowlistable"):
        load_allowlist(evil_allow)


def test_committed_allowlist_and_instructions_manifest_group_counts() -> None:
    """Committed legacy allowlist pins exact group sizes; rebuilt audit H-2 passports stay out."""
    raw_allowlist = json.loads(DEFAULT_ALLOWLIST_PATH.read_text(encoding="utf-8"))
    assert "H-2" not in raw_allowlist["groups"]
    assert all(entry["group"] != "H-2" for entry in raw_allowlist["entries"])

    entries = load_allowlist(DEFAULT_ALLOWLIST_PATH)
    by_group: dict[str, int] = {}
    for entry in entries.values():
        by_group[entry.group] = by_group.get(entry.group, 0) + 1
    assert by_group == {
        "legacy-sa-power": 6,
        "legacy-h81-catalog-vs-manual": 576,
    }
    assert len(entries) == 582

    instr = load_instructions_manifest(DEFAULT_INSTRUCTIONS_MANIFEST_PATH)
    assert len(instr) == 51
    assert sum(1 for e in instr.values() if e.kind == "br") == 3
    assert sum(1 for e in instr.values() if e.kind == "actuator") == 48

    passports = load_passports_manifest(DEFAULT_PASSPORTS_MANIFEST_PATH)
    assert len(passports) == 772


def test_br_spoofing_and_swapped_manuals_blocked_by_instructions_manifest(tmp_path: Path) -> None:
    """C1/H1 regression: rogue 'кронштейн' PDF, swapped HVA manual, or contract with Hoocon+HVA fail closed."""
    root = _scaffold_dirs(tmp_path)
    approved_pdf = make_pdf_bytes([["Hoocon DA5FU-D / DA5FU-DS", "Инструкция"]])
    instr_manifest = tmp_path / "instr.json"
    instr_manifest.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "entries": [
                    {
                        "rel_path": "RU/DA5FU-D_DS.pdf",
                        "sha256": hashlib.sha256(approved_pdf).hexdigest(),
                        "series": "dafu",
                        "kind": "actuator",
                    },
                ],
            },
        ),
        encoding="utf-8",
    )

    # C1: rogue PDF containing "кронштейн" in filename must NEVER pass as a BR drawing.
    rogue_br = root / "RU" / "Договор кронштейн Иванов.pdf"
    rogue_br.write_bytes(make_pdf_bytes([["Договор с клиентом Иванов И.И."]]))
    rep_br = verify_manuals_directory(root, allowlist_path=None, instructions_manifest_path=instr_manifest)
    assert not rep_br.ok
    assert any(i.field == "unapproved_manual" for r in rep_br.errors for i in r.issues)
    rogue_br.unlink()

    # H1: contract mentioning "Hoocon" and "HVA" named HVA-40.pdf must NEVER pass.
    rogue_hva = root / "RU" / "HVA-40.pdf"
    rogue_hva.write_bytes(make_pdf_bytes([["Договор ООО Hoocon, клиент Иванов И.И., поставка HVA"]]))
    rep_hva = verify_manuals_directory(root, allowlist_path=None, instructions_manifest_path=instr_manifest)
    assert not rep_hva.ok
    assert any(i.field == "unapproved_manual" for r in rep_hva.errors for i in r.issues)
    rogue_hva.unlink()

    # Exact approved manual + unmatched reference PDF in RU/: passes, ONLY approved manual is publishable.
    (root / "RU" / "DA5FU-D_DS.pdf").write_bytes(approved_pdf)
    (root / "RU" / "Договор_Иванов.pdf").write_bytes(make_pdf_bytes([["Посторонний файл"]]))
    rep_ok = verify_manuals_directory(root, allowlist_path=None, instructions_manifest_path=instr_manifest)
    assert rep_ok.ok, rep_ok.format_human()
    assert rep_ok.publishable_fs_paths() == ["RU/DA5FU-D_DS.pdf"]


def test_discovery_alignment_blocks_root_nested_duplicates_symlinks_and_upper_pdf(tmp_path: Path) -> None:
    """H2/L3 regression: root PDFs, nested subdirs, duplicate manual keys, symlinks, uppercase .PDF fail closed."""
    root = _scaffold_dirs(tmp_path)

    # Root PDF blocked.
    root_pdf = root / "DA5FU-D_DS.pdf"
    root_pdf.write_bytes(make_pdf_bytes([["Hoocon"]]))
    rep_root = verify_manuals_directory(root, allowlist_path=None, instructions_manifest_path=None)
    assert not rep_root.ok
    assert any(i.field == "unexpected_root_pdf" for r in rep_root.errors for i in r.issues)
    root_pdf.unlink()

    # Nested PDF in RU/0/ blocked.
    nested_dir = root / "RU" / "0"
    nested_dir.mkdir()
    (nested_dir / "DA5FU-D_DS.pdf").write_bytes(make_pdf_bytes([["Hoocon"]]))
    rep_nested = verify_manuals_directory(root, allowlist_path=None, instructions_manifest_path=None)
    assert not rep_nested.ok
    assert any(i.field == "unexpected_subdir" for r in rep_nested.errors for i in r.issues)
    (nested_dir / "DA5FU-D_DS.pdf").unlink()
    nested_dir.rmdir()

    # Duplicate manual key in RU/ (HVA-5.pdf + HVA-5 instruction.pdf) blocked.
    (root / "RU" / "HVA-5.pdf").write_bytes(make_pdf_bytes([["Hoocon HVA-5"]]))
    (root / "RU" / "HVA-5 instruction.pdf").write_bytes(make_pdf_bytes([["Hoocon HVA-5"]]))
    rep_dup = verify_manuals_directory(root, allowlist_path=None, instructions_manifest_path=None)
    assert not rep_dup.ok
    assert any(i.field == "duplicate_manual" for r in rep_dup.errors for i in r.issues)
    (root / "RU" / "HVA-5.pdf").unlink()
    (root / "RU" / "HVA-5 instruction.pdf").unlink()

    # Symlink in RU/ blocked.
    target = tmp_path / "outside.pdf"
    target.write_bytes(make_pdf_bytes([["Hoocon"]]))
    (root / "RU" / "evil.pdf").symlink_to(target)
    rep_sym = verify_manuals_directory(root, allowlist_path=None, instructions_manifest_path=None)
    assert not rep_sym.ok
    assert any(i.field == "symlink" for r in rep_sym.errors for i in r.issues)
    (root / "RU" / "evil.pdf").unlink()

    # Uppercase .PDF in паспорт изделия/ blocked (Linux glob("*.pdf") is case-sensitive).
    upper = root / "паспорт изделия" / "DA8MU24-A — паспорт (RU).PDF"
    upper.write_bytes(make_pdf_bytes([["p1"], ["p2"]]))
    rep_upper = verify_manuals_directory(root, allowlist_path=None, instructions_manifest_path=None)
    assert not rep_upper.ok
    assert any(i.field == "invalid_extension_case" for r in rep_upper.errors for i in r.issues)


def test_manifest_verification_ignores_mirror_leftovers_and_detects_tampering(tmp_path: Path) -> None:
    """H3/M2 regression: manifest scopes server check away from .~tmp~/stale files and catches tampered bytes."""
    src = _scaffold_dirs(tmp_path / "src")
    da8 = make_actuator_passport(
        sku="DA8MU24-A",
        voltage="AC/DC 24 В, 50/60 Гц",
        torque_nm=8,
        damper_area="0,8",
        running_time="< 55 с (95°)",
        ip_rating="IP44",
        power_work="4,5 Вт",
        power_hold="1 Вт",
    )
    (src / "паспорт изделия" / "DA8MU24-A — паспорт (RU).pdf").write_bytes(da8)
    passports_manifest = tmp_path / "passports.json"
    passports_manifest.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "entries": [
                    {
                        "rel_path": "паспорт изделия/DA8MU24-A — паспорт (RU).pdf",
                        "sha256": hashlib.sha256(da8).hexdigest(),
                        "sku_code": "DA8MU24-A",
                    },
                ],
            },
        ),
        encoding="utf-8",
    )
    report, payloads = verify_manuals_directory_with_payloads(
        src,
        allowlist_path=None,
        instructions_manifest_path=None,
        passports_manifest_path=passports_manifest,
    )
    assert report.ok
    mirror = tmp_path / "mirror"
    manifest = stage_verified_files(report, payloads, mirror)

    # Plant pre-M-4 stale renamed passport + aborted rsync .~tmp~ remnant in mirror.
    (mirror / "паспорт изделия" / "OLD_RENAMED_PASSPORT.pdf").write_bytes(b"corrupt-stale")
    (mirror / "паспорт изделия" / ".~tmp~").mkdir()
    (mirror / "паспорт изделия" / ".~tmp~" / "DA8MU24-A — паспорт (RU).pdf").write_bytes(b"half")

    m_report, m_payloads = verify_manuals_from_manifest(
        mirror,
        manifest,
        allowlist_path=None,
        instructions_manifest_path=None,
        passports_manifest_path=passports_manifest,
    )
    assert m_report.ok, m_report.format_human()
    assert list(m_payloads.keys()) == ["паспорт изделия/DA8MU24-A — паспорт (RU).pdf"]

    # Tampering with staged file breaks sha256 match against manifest (fail-closed).
    (mirror / "паспорт изделия" / "DA8MU24-A — паспорт (RU).pdf").write_bytes(da8 + b"\n%tampered")
    tampered_report, _ = verify_manuals_from_manifest(
        mirror,
        manifest,
        allowlist_path=None,
        instructions_manifest_path=None,
        passports_manifest_path=passports_manifest,
    )
    assert not tampered_report.ok
    assert tampered_report.errors[0].issues[0].field == "manifest_sha256_mismatch"


def test_pg_advisory_lock_blocks_contender_and_unlocks_on_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """M2 regression: PostgreSQL advisory lock rejects concurrent attach and always unlocks in finally."""
    executed: list[tuple[str, list[int]]] = []
    lock_return = [False]

    class _FakeCursor:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def execute(self, sql: str, params: list[int]) -> None:
            executed.append((sql, list(params)))

        def fetchone(self) -> tuple[bool]:
            return (lock_return[0],)

    class _FakeConn:
        vendor = "postgresql"

        def cursor(self) -> _FakeCursor:
            return _FakeCursor()

    monkeypatch.setattr("catalog.management.commands.attach_manual_pdfs.connection", _FakeConn())

    # Contender cannot acquire lock -> raises CommandError immediately without calling unlock.
    with pytest.raises(CommandError, match="DB lock"):
        with _attach_db_lock(dry_run=False):
            pass
    assert len(executed) == 1 and "pg_try_advisory_lock" in executed[0][0]

    # Acquired lock -> always calls pg_advisory_unlock even when body raises.
    executed.clear()
    lock_return[0] = True
    with pytest.raises(RuntimeError, match="boom"):
        with _attach_db_lock(dry_run=False):
            raise RuntimeError("boom")
    assert len(executed) == 2
    assert "pg_try_advisory_lock" in executed[0][0]
    assert "pg_advisory_unlock" in executed[1][0]


def test_verify_manual_pdfs_rejects_typo_series_choice() -> None:
    """L2 regression: invalid --series value fails immediately instead of silently skipping passports."""
    with pytest.raises(CommandError):
        call_command("verify_manual_pdfs", "--series", "pasport")


@pytest.mark.django_db
def test_attach_manual_pdfs_h81_verify_only_writes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """M1 regression: --series h81 --verify-only validates catalog fail-closed and never writes to DB."""
    from catalog.etl import h81_catalog_media

    called = False

    def _boom(*_args, **_kwargs):
        nonlocal called
        called = True
        return {}

    monkeypatch.setattr("catalog.management.commands.attach_manual_pdfs.apply_h81_instruction_pdfs", _boom)
    monkeypatch.setattr(h81_catalog_media, "find_h81_catalog_pdf", lambda pdf_path=None: None)
    with pytest.raises(CommandError, match="fail-closed"):
        call_command("attach_manual_pdfs", "--series", "h81", "--verify-only")
    assert called is False
    assert ProductFile.objects.count() == 0


@pytest.mark.django_db
def test_attach_manual_pdfs_command_publishes_valid_and_blocks_bad_batch(
    tmp_path: Path,
    settings,
) -> None:
    """attach_manual_pdfs publishes valid PDFs and refuses DB writes when any PDF fails verification."""
    settings.MEDIA_ROOT = str(tmp_path / "media")
    cat = Category.objects.create(slug="air-actuators", name="Приводы")
    prod = Product.objects.create(category=cat, slug="damu-8", name="Hoocon DAMU 8 Нм")
    sku_ok = SKU.objects.create(
        product=prod,
        sku_code="DA8MU24-A",
        name="DA8MU24-A",
        slug="da8mu24-a-verify",
        is_published=True,
    )
    SKU.objects.create(
        product=prod,
        sku_code="SA7MU24-DS",
        name="SA7MU24-DS",
        slug="sa7mu24-ds-verify",
        is_published=True,
    )

    manuals = _scaffold_dirs(tmp_path / "pdfs")
    valid_da8 = make_actuator_passport(
        sku="DA8MU24-A",
        voltage="AC/DC 24 В, 50/60 Гц",
        torque_nm=8,
        damper_area="0,8",
        running_time="< 55 с (95°)",
        ip_rating="IP44",
        power_work="4,5 Вт",
        power_hold="1 Вт",
    )
    bad_sa7 = make_actuator_passport(
        sku="SA7MU24-DS",
        voltage="AC/DC 24 В, 50/60 Гц",
        torque_nm=7,
        damper_area="0,7",
        running_time="< 45 с (95°)",
        ip_rating="IP54",
        power_work="5 Вт",
        power_hold="1 Вт",
    )
    (manuals / "паспорт изделия" / "DA8MU24-A — паспорт (RU).pdf").write_bytes(valid_da8)
    bad_path = manuals / "паспорт изделия" / "SA7MU24-DS — паспорт (RU).pdf"
    bad_path.write_bytes(bad_sa7)
    passports_manifest = tmp_path / "passports.json"
    passports_manifest.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "entries": [
                    {
                        "rel_path": "паспорт изделия/DA8MU24-A — паспорт (RU).pdf",
                        "sha256": hashlib.sha256(valid_da8).hexdigest(),
                        "sku_code": "DA8MU24-A",
                    },
                    {
                        "rel_path": "паспорт изделия/SA7MU24-DS — паспорт (RU).pdf",
                        "sha256": hashlib.sha256(bad_sa7).hexdigest(),
                        "sku_code": "SA7MU24-DS",
                    },
                ],
            },
        ),
        encoding="utf-8",
    )

    report_path = tmp_path / "report.json"
    with pytest.raises(CommandError, match="fail-closed"):
        call_command(
            "attach_manual_pdfs",
            "--dir",
            str(manuals),
            "--series",
            "passport",
            "--skip-category",
            "--strict",
            "--passports-manifest",
            str(passports_manifest),
            "--report-json",
            str(report_path),
        )
    assert ProductFile.objects.count() == 0
    report_data = json.loads(report_path.read_text(encoding="utf-8"))
    assert report_data["ok"] is False
    assert report_data["counts"]["errors"] == 1
    assert report_data["errors"][0]["sku_code"] == "SA7MU24-DS"
    assert report_data["errors"][0]["issues"][0]["field"] == "running_time"

    # Remove bad passport -> --verify-only passes without writing DB, then real attach publishes DA8MU24-A.
    bad_path.unlink()
    call_command(
        "attach_manual_pdfs",
        "--dir",
        str(manuals),
        "--series",
        "passport",
        "--skip-category",
        "--passports-manifest",
        str(passports_manifest),
        "--verify-only",
    )
    assert ProductFile.objects.count() == 0

    call_command(
        "attach_manual_pdfs",
        "--dir",
        str(manuals),
        "--series",
        "passport",
        "--skip-category",
        "--passports-manifest",
        str(passports_manifest),
    )
    pf = ProductFile.objects.get(sku=sku_ok)
    assert pf.title == "Паспорт DA8MU24-A"
    assert pf.is_published is True


def test_truncated_two_page_passport_fails_closed() -> None:
    """M-6 regression: truncated 2-page passports (with or without 'лист 1/4') cannot bypass structure checks."""
    rel = "паспорт изделия/DA8MU24-A — паспорт (RU).pdf"
    p1_footer = [
        "hoocon.ru · лист 1/4",
        "ПАСПОРТ ИЗДЕЛИЯ",
        "Электропривод Hoocon DA8MU24-A",
        "Номинальное напряжение: AC/DC 24 В, 50/60 Гц",
    ]
    p2_footer = [
        "hoocon.ru · лист 2/4",
        "Крутящий момент: 8 Нм",
        "Площадь обслуживаемой заслонки до 0,8 м²",
        "Время поворота: < 55 с (95°)",
        "Напряжение питания: AC/DC 24 В, 50/60 Гц",
        "Степень защиты корпуса IP44",
        "Потребляемая мощность",
        "4,5 Вт при номинальном крутящем моменте",
        "1 Вт в режиме удержания",
        "Сечение кабеля 0,5 мм²",
    ]
    for pages in ([p1_footer, p2_footer], [p1_footer[1:], p2_footer[1:]]):
        res = verify_passport_bytes("DA8MU24-A", make_pdf_bytes(pages), rel_path=rel)
        assert res.status == "error"
        assert res.issues[0].field == "pdf_parse_error"


def test_safe_read_rejects_symlink_via_o_nofollow_and_non_regular_fifo(tmp_path: Path) -> None:
    """H-2 regression: _safe_read_limited_with_stat uses O_NOFOLLOW|O_NONBLOCK (rejects symlinks and FIFOs)."""
    import os

    from catalog.etl.pdf_verify import _safe_read_limited_with_stat

    real_file = tmp_path / "real.pdf"
    real_file.write_bytes(b"%PDF-1.4\n")
    sym = tmp_path / "sym.pdf"
    sym.symlink_to(real_file)

    data, mtime, issue = _safe_read_limited_with_stat(sym, max_bytes=1024)
    assert data is None and mtime is None
    assert issue is not None and issue.field == "symlink"

    fifo = tmp_path / "pipe.pdf"
    os.mkfifo(fifo)
    data_f, mtime_f, issue_f = _safe_read_limited_with_stat(fifo, max_bytes=1024)
    assert data_f is None and mtime_f is None
    assert issue_f is not None and issue_f.field == "pdf_parse_error"


@pytest.mark.django_db
def test_attach_manual_pdfs_blocks_toctou_file_swap_after_verify(
    tmp_path: Path,
    settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """H-2 regression: swapping a live PDF after verify fails closed and rolls back DB."""
    from catalog.management.commands import attach_manual_pdfs as attach_cmd

    settings.MEDIA_ROOT = str(tmp_path / "media")
    cat = Category.objects.create(slug="air-actuators-toctou", name="Приводы")
    prod = Product.objects.create(category=cat, slug="damu-8-toctou", name="Hoocon DAMU 8 Нм")
    SKU.objects.create(
        product=prod,
        sku_code="DA8MU24-A",
        name="DA8MU24-A",
        slug="da8mu24-a-toctou",
        is_published=True,
    )

    manuals = _scaffold_dirs(tmp_path / "pdfs")
    valid_da8 = make_actuator_passport(
        sku="DA8MU24-A",
        voltage="AC/DC 24 В, 50/60 Гц",
        torque_nm=8,
        damper_area="0,8",
        running_time="< 55 с (95°)",
        ip_rating="IP44",
        power_work="4,5 Вт",
        power_hold="1 Вт",
    )
    pdf_path = manuals / "паспорт изделия" / "DA8MU24-A — паспорт (RU).pdf"
    pdf_path.write_bytes(valid_da8)
    passports_manifest = tmp_path / "passports.json"
    passports_manifest.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "entries": [
                    {
                        "rel_path": "паспорт изделия/DA8MU24-A — паспорт (RU).pdf",
                        "sha256": hashlib.sha256(valid_da8).hexdigest(),
                        "sku_code": "DA8MU24-A",
                    },
                ],
            },
        ),
        encoding="utf-8",
    )

    orig_attach = attach_cmd.attach_product_passports

    def _swap_then_attach(*args, **kwargs):
        # Simulate Yandex.Disk / concurrent rsync replacing the file after verify finished.
        pdf_path.write_bytes(b"%PDF-1.4\n%tampered-after-verify\n")
        return orig_attach(*args, **kwargs)

    monkeypatch.setattr(attach_cmd, "attach_product_passports", _swap_then_attach)

    with pytest.raises(CommandError, match="TOCTOU sha256 mismatch"):
        call_command(
            "attach_manual_pdfs",
            "--dir",
            str(manuals),
            "--series",
            "passport",
            "--skip-category",
            "--passports-manifest",
            str(passports_manifest),
        )
    assert ProductFile.objects.count() == 0


def test_verify_manual_pdfs_h81_honors_custom_instructions_manifest_and_rejects_stage_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """M-4 regression: --series h81 forwards --instructions-manifest in both verify paths and rejects --stage-dir."""
    from catalog.etl import h81_catalog_media

    h81_pdf = tmp_path / "h81.pdf"
    h81_bytes = make_pdf_bytes([[f"H81 page {i}"] for i in range(1, 26)])
    h81_pdf.write_bytes(h81_bytes)
    monkeypatch.setattr(h81_catalog_media, "find_h81_catalog_pdf", lambda pdf_path=None: h81_pdf)

    good_manifest = tmp_path / "good-instr.json"
    good_manifest.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "h81_catalog_sha256": hashlib.sha256(h81_bytes).hexdigest(),
                "entries": [],
            },
        ),
        encoding="utf-8",
    )
    bad_manifest = tmp_path / "bad-instr.json"
    bad_manifest.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "h81_catalog_sha256": "0" * 64,
                "entries": [],
            },
        ),
        encoding="utf-8",
    )

    # Custom manifest with matching sha256 passes via CLI and via verify_manuals_from_manifest.
    call_command(
        "verify_manual_pdfs",
        "--dir",
        str(tmp_path),
        "--series",
        "h81",
        "--instructions-manifest",
        str(good_manifest),
    )
    m_rep, _ = verify_manuals_from_manifest(
        tmp_path,
        tmp_path / "unused.json",
        instructions_manifest_path=good_manifest,
        series="h81",
    )
    assert m_rep.ok, m_rep.format_human()

    # Custom manifest with mismatched sha256 fails closed.
    with pytest.raises(CommandError, match="errors=1"):
        call_command(
            "verify_manual_pdfs",
            "--dir",
            str(tmp_path),
            "--series",
            "h81",
            "--instructions-manifest",
            str(bad_manifest),
        )
    m_bad, _ = verify_manuals_from_manifest(
        tmp_path,
        tmp_path / "unused.json",
        instructions_manifest_path=bad_manifest,
        series="h81",
    )
    assert not m_bad.ok

    # --series h81 --stage-dir fails explicitly instead of silently ignoring --stage-dir.
    with pytest.raises(CommandError, match="--stage-dir"):
        call_command(
            "verify_manual_pdfs",
            "--dir",
            str(tmp_path),
            "--series",
            "h81",
            "--instructions-manifest",
            str(good_manifest),
            "--stage-dir",
            str(tmp_path / "stage"),
        )


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("series", "rel_path", "sku_code", "handler_attr"),
    [
        ("dafu", "RU/DA10FU-D_DS.pdf", "DA10FU24-D", "attach_dafu_manuals"),
        ("safu", "RU/SA10FU-DS_DST.pdf", "SA10FU24-DS", "attach_safu_manuals"),
        ("safqu", "RU/SA10FQU-DS_DST.pdf", "SA10FQU24-DS", "attach_safqu_manuals"),
        ("dafqu", "RU/DA10FQU-D_DS.pdf", "DA10FQU24-D", "attach_dafqu_manuals"),
        ("damu", "RU/DA2MU-A_AS.pdf", "DA2MU24-A", "attach_damu_manuals"),
        ("damqu", "RU/DA5MQU-A_AS.pdf", "DA5MQU24-A", "attach_damqu_manuals"),
        ("samu", "RU/SA10MU-DS.pdf", "SA10MU24-DS", "attach_samu_manuals"),
        ("hvd", "RU/HVD-10F-S_ST.pdf", "HVD24S-10F", "attach_hvd_manuals"),
        ("hva", "RU/HVA-10.pdf", "HVA24-10", "attach_hva_manuals"),
        ("br", "RU/Техничка на кронштейн.pdf", "BR-M", "attach_br_adapter_manuals"),
    ],
)
def test_attach_manual_pdfs_blocks_toctou_swap_for_instructions_and_br(
    tmp_path: Path,
    settings,
    monkeypatch: pytest.MonkeyPatch,
    series: str,
    rel_path: str,
    sku_code: str,
    handler_attr: str,
) -> None:
    """R-4/С-3 regression: TOCTOU sha256 verification guards every instruction and BR series handler."""
    from catalog.management.commands import attach_manual_pdfs as attach_cmd

    settings.MEDIA_ROOT = str(tmp_path / "media")
    cat = Category.objects.create(slug=f"cat-{series}-toctou", name="Приводы")
    prod = Product.objects.create(category=cat, slug=f"prod-{series}-toctou", name=f"Hoocon {series}")
    SKU.objects.create(
        product=prod,
        sku_code=sku_code,
        name=sku_code,
        slug=f"{sku_code.lower()}-toctou",
        is_published=True,
    )

    manuals = _scaffold_dirs(tmp_path / "pdfs")
    pdf_bytes = make_pdf_bytes([[f"Hoocon {sku_code} instruction"]])
    pdf_path = manuals / rel_path
    pdf_path.write_bytes(pdf_bytes)
    instr_manifest = tmp_path / "instructions.json"
    instr_manifest.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "h81_catalog_sha256": "0" * 64,
                "entries": [
                    {
                        "rel_path": rel_path,
                        "sha256": hashlib.sha256(pdf_bytes).hexdigest(),
                        "series": series,
                        "kind": "br" if series == "br" else "actuator",
                    },
                ],
            },
        ),
        encoding="utf-8",
    )

    orig_handler = getattr(attach_cmd, handler_attr)

    def _swap_then_attach(*args, **kwargs):
        pdf_path.write_bytes(b"%PDF-1.4\n%tampered-manual-after-verify\n")
        return orig_handler(*args, **kwargs)

    monkeypatch.setattr(attach_cmd, handler_attr, _swap_then_attach)

    with pytest.raises(CommandError, match="TOCTOU sha256 mismatch"):
        call_command(
            "attach_manual_pdfs",
            "--dir",
            str(manuals),
            "--series",
            series,
            "--skip-category",
            "--instructions-manifest",
            str(instr_manifest),
        )
    assert ProductFile.objects.count() == 0


@pytest.mark.django_db
def test_attach_manual_pdfs_forwards_expected_sha256_to_all_11_series(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-4 regression: every attach_* handler in attach_manual_pdfs receives verified expected_sha256."""
    from catalog.management.commands import attach_manual_pdfs as attach_cmd

    manuals = _scaffold_dirs(tmp_path / "pdfs")
    da8 = make_actuator_passport(
        sku="DA8MU24-A",
        voltage="AC/DC 24 В, 50/60 Гц",
        torque_nm=8,
        damper_area="0,8",
        running_time="< 55 с (95°)",
        ip_rating="IP44",
        power_work="4,5 Вт",
        power_hold="1 Вт",
    )
    rel = "паспорт изделия/DA8MU24-A — паспорт (RU).pdf"
    (manuals / rel).write_bytes(da8)
    expected_map = {rel: hashlib.sha256(da8).hexdigest()}
    passports_manifest = tmp_path / "passports.json"
    passports_manifest.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "entries": [{"rel_path": rel, "sha256": expected_map[rel], "sku_code": "DA8MU24-A"}],
            },
        ),
        encoding="utf-8",
    )

    handler_names = (
        "attach_dafu_manuals",
        "attach_safu_manuals",
        "attach_safqu_manuals",
        "attach_dafqu_manuals",
        "attach_damu_manuals",
        "attach_damqu_manuals",
        "attach_samu_manuals",
        "attach_hvd_manuals",
        "attach_hva_manuals",
        "attach_br_adapter_manuals",
        "attach_product_passports",
    )
    seen: dict[str, dict[str, str] | None] = {}
    empty_summary = {"manuals": 0, "created": 0, "updated": 0, "skipped": 0, "by_sku": {}, "warnings": []}

    for name in handler_names:

        def _spy(_dir, *, dry_run=False, expected_sha256=None, _name=name):
            seen[_name] = dict(expected_sha256) if expected_sha256 is not None else None
            return dict(empty_summary)

        monkeypatch.setattr(attach_cmd, name, _spy)

    call_command(
        "attach_manual_pdfs",
        "--dir",
        str(manuals),
        "--series",
        "all",
        "--skip-category",
        "--passports-manifest",
        str(passports_manifest),
    )
    assert set(seen.keys()) == set(handler_names)
    for name in handler_names:
        assert seen[name] == expected_map, f"{name} did not receive expected_sha256"


@pytest.mark.django_db
def test_attach_manual_pdfs_rolls_back_first_series_when_second_fails_toctou(
    tmp_path: Path,
    settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """С-3 regression: outer transaction.atomic rolls back earlier series if a later series fails TOCTOU."""
    from catalog.management.commands import attach_manual_pdfs as attach_cmd

    settings.MEDIA_ROOT = str(tmp_path / "media")
    cat = Category.objects.create(slug="cat-rollback-toctou", name="Приводы")
    prod = Product.objects.create(category=cat, slug="prod-rollback-toctou", name="Hoocon rollback")
    SKU.objects.create(product=prod, sku_code="DA10FU24-D", name="DA10FU24-D", slug="da10fu24-d-rb", is_published=True)
    SKU.objects.create(product=prod, sku_code="DA8MU24-A", name="DA8MU24-A", slug="da8mu24-a-rb", is_published=True)

    manuals = _scaffold_dirs(tmp_path / "pdfs")
    instr_rel = "RU/DA10FU-D_DS.pdf"
    instr_bytes = make_pdf_bytes([["Hoocon DA10FU instruction"]])
    (manuals / instr_rel).write_bytes(instr_bytes)
    instr_manifest = tmp_path / "instructions.json"
    instr_manifest.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "h81_catalog_sha256": "0" * 64,
                "entries": [
                    {
                        "rel_path": instr_rel,
                        "sha256": hashlib.sha256(instr_bytes).hexdigest(),
                        "series": "dafu",
                        "kind": "actuator",
                    },
                ],
            },
        ),
        encoding="utf-8",
    )

    pass_rel = "паспорт изделия/DA8MU24-A — паспорт (RU).pdf"
    pass_bytes = make_actuator_passport(
        sku="DA8MU24-A",
        voltage="AC/DC 24 В, 50/60 Гц",
        torque_nm=8,
        damper_area="0,8",
        running_time="< 55 с (95°)",
        ip_rating="IP44",
        power_work="4,5 Вт",
        power_hold="1 Вт",
    )
    pass_path = manuals / pass_rel
    pass_path.write_bytes(pass_bytes)
    passports_manifest = tmp_path / "passports.json"
    passports_manifest.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "entries": [
                    {
                        "rel_path": pass_rel,
                        "sha256": hashlib.sha256(pass_bytes).hexdigest(),
                        "sku_code": "DA8MU24-A",
                    },
                ],
            },
        ),
        encoding="utf-8",
    )

    orig_passports = attach_cmd.attach_product_passports

    def _tamper_passport(*args, **kwargs):
        assert ProductFile.objects.filter(sku__sku_code="DA10FU24-D").exists()
        pass_path.write_bytes(b"%PDF-1.4\n%tampered-passport-in-second-series\n")
        return orig_passports(*args, **kwargs)

    monkeypatch.setattr(attach_cmd, "attach_product_passports", _tamper_passport)

    with pytest.raises(CommandError, match="TOCTOU sha256 mismatch"):
        call_command(
            "attach_manual_pdfs",
            "--dir",
            str(manuals),
            "--series",
            "all",
            "--skip-category",
            "--instructions-manifest",
            str(instr_manifest),
            "--passports-manifest",
            str(passports_manifest),
        )
    assert ProductFile.objects.count() == 0


def test_read_verified_pdf_bytes_rejects_unverified_path_and_oversize(tmp_path: Path) -> None:
    """С-2/С-3 regression: _read_verified_pdf_bytes rejects unpinned paths and oversize files."""
    from catalog.etl.manual_pdfs import _read_verified_pdf_bytes
    from catalog.validators import MAX_PRODUCT_FILE_SIZE_BYTES

    manuals = _scaffold_dirs(tmp_path / "pdfs")
    extra = manuals / "RU" / "unverified.pdf"
    extra.write_bytes(b"%PDF-1.4\n%small\n")
    with pytest.raises(ValueError, match="Unverified PDF path outside verified set"):
        _read_verified_pdf_bytes(extra, manuals_dir=manuals, expected_sha256={})

    huge = manuals / "RU" / "huge.pdf"
    with huge.open("wb") as fh:
        fh.truncate(MAX_PRODUCT_FILE_SIZE_BYTES + 1)
    with pytest.raises(ValueError, match="oversize PDF"):
        _read_verified_pdf_bytes(huge, manuals_dir=manuals, expected_sha256=None)


@pytest.mark.django_db
def test_hv_extra_enrichment_rejects_malicious_hva_pdf_fail_closed(
    tmp_path: Path,
    settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """С-2 regression: enrich_hv_extra verifies HVA PDFs before attaching and blocks JS PDFs."""
    from catalog.etl import series_copy_hv_extra

    settings.MEDIA_ROOT = str(tmp_path / "media")
    cat = Category.objects.create(slug="elektroprivody-vozdushnye-bez-pruzhinnogo-vozvrata", name="Воздух")
    prod = Product.objects.create(category=cat, slug="hoocon-hva-5", name="Hoocon HVA-5")
    SKU.objects.create(product=prod, sku_code="HVA24-5", name="HVA24-5", slug="hva24-5-c2", is_published=True)

    manuals = _scaffold_dirs(tmp_path / "pdfs")
    (manuals / "RU" / "hva-5.pdf").write_bytes(make_pdf_with_js_bytes())
    monkeypatch.setattr(series_copy_hv_extra, "default_manuals_dir", lambda: manuals)

    with pytest.raises(ValueError, match="HVA manual PDF verification failed"):
        series_copy_hv_extra.apply_hv_extra_enrichment(dry_run=False)
    assert ProductFile.objects.count() == 0

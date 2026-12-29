"""Passport lead lines follow the RU manual, not the spring-return time alone.

SA7MU-DS.pdf page 2: rotation < 30 s (95°).
DA3FU-D_DS / DA5FU-D_DS / DA5FU24-A_AS / DA10FU-D_DS / DA10FU24-A_AS page 2:
motor time and spring return are different numbers.
"""

from __future__ import annotations

import html
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

_SCRIPT_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _SCRIPT_DIR.parents[1]
_BACKEND_DIR = _REPO_ROOT / "backend"
for _p in (str(_SCRIPT_DIR), str(_BACKEND_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from passport_skus import (  # noqa: E402
    _HVA,
    _dafu_running,
    _pick_hv_hero,
    build_spec,
    mounting_stem_for,
    parse_sku,
    published_sku_codes,
)
from render_sku_passports import render_from_spec  # noqa: E402


def test_sa7mu_passport_running_time_is_30s() -> None:
    assert build_spec("SA7MU24-DS").ttx["running"] == "&lt; 30 с (95°)"
    assert build_spec("SA10MU24-DS").ttx["running"] == "&lt; 45 с (95°)"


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
    s_spec = build_spec("HVA230S-5UQ")
    assert all("мА" not in value for _label, value in s_spec.extra_elec)
    other = build_spec("HVA24-5")
    assert ("Упр. сигнал Y", f"{plain_signal} / 0(4)...20 мА (спецзаказ)") in other.extra_elec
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


@pytest.mark.skipif(
    not (_REPO_ROOT / "_manuals-ru" / "HV" / "assets" / "hva-5uq").is_dir(),
    reason="requires local gitignored _manuals-ru wiring assets",
)
def test_hva5uq_wiring_assets_when_manuals_ru_present() -> None:
    """Verify local wiring PNG paths when the gitignored _manuals-ru asset tree is present."""
    assert "wiring-24.png" in build_spec("HVA24-5UQ").wiring_src
    assert "wiring-230-s.png" in build_spec("HVA230S-5UQ").wiring_src
    assert "prefix-24-A-AS" in build_spec("HVA24-5").wiring_src


def _html_pages_text(doc_html: str) -> list[str]:
    """Extract plain text per ``<section class="sheet sheet-pageN">`` from rendered passport HTML."""
    parts = re.split(r'<section[^>]*class="[^"]*\bsheet\b[^"]*"[^>]*>', doc_html)[1:]
    out: list[str] = []
    for part in parts:
        cleaned = re.sub(r"<br\s*/?>", "\n", part, flags=re.I)
        cleaned = re.sub(r"</(?:tr|p|li|div|h[1-6])>", "\n", cleaned, flags=re.I)
        cleaned = re.sub(r"<[^>]+>", " ", cleaned)
        out.append(html.unescape(cleaned))
    return out


def test_all_da_sa_hv_rendered_passports_match_etl_canon() -> None:
    """M-2/M-5 regression: every DA/SA/HV passport rendered by the generator matches pdf_verify ETL canon."""
    import django
    from django.apps import apps

    if not apps.ready:
        os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
        django.setup()

    from catalog.etl.pdf_verify import _compare_passport_text, canonical_passport_spec

    skus = [code for code in published_sku_codes() if not code.startswith("H81")]
    assert len(skus) >= 190
    mismatches: list[str] = []
    for sku in skus:
        canon = canonical_passport_spec(sku)
        assert canon is not None, f"missing ETL canon for {sku}"
        pages = _html_pages_text(render_from_spec(build_spec(sku)))
        assert len(pages) == 4, f"{sku}: expected 4 rendered pages, got {len(pages)}"
        issues = _compare_passport_text(canon, pages[0], pages[1])
        if issues:
            mismatches.append(f"{sku}: {[(i.field, i.expected, i.actual) for i in issues]}")
    assert not mismatches, "Generator TTX drift vs ETL canon:\n" + "\n".join(mismatches[:20])


def test_print_passport_pdfs_refuses_live_overwrite_without_explicit_mode(tmp_path: Path) -> None:
    """M-1/R-2/R-3 regression: refuses live overwrites with explicit error (works without playwright)."""
    script = _SCRIPT_DIR / "print_passport_pdfs.mjs"
    html_root = tmp_path / "html"
    (html_root / "DA").mkdir(parents=True)
    (html_root / "DA" / "da10fu24-d.html").write_text("<html><body>passport</body></html>", encoding="utf-8")

    live_root = tmp_path / "LiveRoot"
    live_passports = live_root / "паспорт изделия"
    live_passports.mkdir(parents=True)
    sentinel = live_passports / "DA10FU24-D — паспорт (RU).pdf"
    sentinel.write_bytes(b"%PDF-1.4\n%original-pinned-bytes\n")
    symlink_root = tmp_path / "symlink-live"
    symlink_root.symlink_to(live_root)

    env = {
        **os.environ,
        "HOOCON_INSTRUCTION_PDF_DIR": str(live_root),
        "PLAYWRIGHT_CHROMIUM_EXECUTABLE": "/nonexistent",
    }
    cases: list[tuple[list[str], str]] = [
        (["--html-root", str(html_root), "DA10FU24-D"], "refusing to overwrite live PDFs"),
        (["--out-dir"], "--out-dir requires a directory path"),
        (["--html-root", str(html_root), "--out-dir", str(live_passports), "DA10FU24-D"], "refusing to write inside"),
        (
            ["--html-root", str(html_root), "--out-dir", str(symlink_root / "паспорт изделия"), "DA10FU24-D"],
            "refusing to write inside",
        ),
        (
            [
                "--html-root",
                str(html_root),
                "--out-dir",
                str(_REPO_ROOT / "_инструкции-pdf" / "паспорт изделия"),
                "DA10FU24-D",
            ],
            "refusing to write inside",
        ),
    ]
    if sys.platform in {"darwin", "win32"}:
        case_variant = tmp_path / "liveroot" / "паспорт изделия"
        cases.append(
            (
                ["--html-root", str(html_root), "--out-dir", str(case_variant), "DA10FU24-D"],
                "refusing to write inside",
            ),
        )

    for argv, expected_err in cases:
        res = subprocess.run(
            ["node", str(script), *argv],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert res.returncode != 0, f"expected refusal for argv={argv!r}, got stdout={res.stdout!r}"
        assert expected_err in res.stderr, f"wrong stderr for argv={argv!r}: {res.stderr!r}"
    assert sentinel.read_bytes() == b"%PDF-1.4\n%original-pinned-bytes\n"


def test_render_h81_write_pdfs_requires_explicit_target_and_propagates_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """M-1 regression: render_h81_passports requires --out-dir/--write-live before writing HTML and fails non-zero."""
    import render_h81_passports

    mru_dir = tmp_path / "mru"
    mru_dir.mkdir()
    cli = subprocess.run(
        [sys.executable, str(_SCRIPT_DIR / "render_h81_passports.py"), "--pdf", "--limit", "1"],
        env={**os.environ, "HOOCON_MANUALS_RU_DIR": str(mru_dir)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert cli.returncode != 0
    assert "--out-dir" in cli.stderr and "--write-live" in cli.stderr
    assert not (mru_dir / "passports" / "H81").exists()

    dummy_html = tmp_path / "passports" / "H81" / "h8101-bv215a-24a.html"
    dummy_html.parent.mkdir(parents=True)
    dummy_html.write_text("<html></html>", encoding="utf-8")

    with pytest.raises(SystemExit):
        render_h81_passports.write_pdfs([dummy_html])

    monkeypatch.setattr(
        render_h81_passports.subprocess,
        "run",
        lambda *_a, **_kw: subprocess.CompletedProcess(args=[], returncode=2),
    )
    with pytest.raises(SystemExit) as exc_info:
        render_h81_passports.write_pdfs([dummy_html], out_dir=tmp_path / "staging")
    assert exc_info.value.code == 2

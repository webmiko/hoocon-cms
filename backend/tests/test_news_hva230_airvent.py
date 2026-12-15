"""AIRVent 2027 defense news names HVA230-5UQ and keeps variant codes out."""

from __future__ import annotations

from pathlib import Path

_FIXTURES = Path(__file__).resolve().parents[1] / "content" / "fixtures"
_BODY = _FIXTURES / "news_hva230_5uq_airvent_2027.html"
_COVER = _FIXTURES / "news_hva_5uq_airvent_2027_cover.webp"

# Figures from the RU HVA-5UQ manual (tech table): 2.5 s / 90°, 5 Nm, 20 W / 2 W.
_MANUAL_FACTS = (
    "HVA230-5UQ",
    "2,5",
    "5&nbsp;Нм",
    "20&nbsp;Вт",
    "2&nbsp;Вт",
    "0(2)…10",
    "AC 100…240",
    "AC/DC 24",
    "2-/3-позиционное",
    "двумя",
)


def test_hva230_airvent_news_quotes_the_manual_without_variant_codes() -> None:
    """The defense news states HVA230-5UQ specs and does not list sibling SKUs."""
    html = _BODY.read_text(encoding="utf-8")
    for fact in _MANUAL_FACTS:
        assert fact in html
    assert "HVA24-5UQ" not in html
    assert "HVA230S-5UQ" not in html
    assert "HVD" not in html


def test_hva230_airvent_cover_is_landscape() -> None:
    """The approved cover is a 16:9 WebP next to the news body."""
    assert _COVER.is_file()
    assert _COVER.stat().st_size > 10_000
    from PIL import Image

    width, height = Image.open(_COVER).size
    assert abs(width / height - 16 / 9) < 0.02

#!/usr/bin/env python3
"""Render H8101/H8102 per-SKU passports (HTML + optional PDF).

From repo root::

    python3 scripts/passport-generator/render_h81_passports.py
    python3 scripts/passport-generator/render_h81_passports.py --pdf --out-dir /tmp/h81-pdfs --limit 4
    python3 scripts/passport-generator/render_h81_passports.py --pdf --write-live
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from manuals_paths import manuals_ru_root  # noqa: E402

ROOT = manuals_ru_root()

from passport_h81 import (  # noqa: E402
    all_h81_specs,
    build_h81_spec,
    parse_h81_parts,
    published_h81_sku_codes,
)
from render_sku_passports import render_from_spec  # noqa: E402

# Reference SKUs for editable constructor templates (crop / slot tweaks).
H81_CONSTRUCTOR_REF_SKUS: tuple[str, ...] = (
    "H8101-BV215A-24A",
    "H8101-BV215A-24AS",
    "H8101-BV215A-24D",
    "H8101-BV215A-24DS",
)

H81_CTRL_LABELS: dict[str, str] = {
    "24A": "пропорциональный (A)",
    "24AS": "пропорциональный + aux (AS)",
    "24D": "ON/OFF (D)",
    "24DS": "ON/OFF + aux (DS)",
}


def _constructor_filename(stem: str) -> str:
    return f"{stem}-constructor.html"


def write_constructor_templates(*, ctrl: str | None = None) -> list[Path]:
    """Write editable HTML with full constructor + photo-crop for ref SKUs."""
    out_dir = ROOT / "passports" / "H81"
    out_dir.mkdir(parents=True, exist_ok=True)
    ref_skus = H81_CONSTRUCTOR_REF_SKUS
    if ctrl:
        want = ctrl.upper()
        ref_skus = tuple(code for code in ref_skus if (parts := parse_h81_parts(code)) and parts.ctrl == want)
    paths: list[Path] = []
    for code in ref_skus:
        spec = build_h81_spec(code, from_passports=True)
        ctrl = code.rsplit("-", 1)[-1]
        ctrl_bit = H81_CTRL_LABELS.get(ctrl, ctrl)
        path = out_dir / _constructor_filename(spec.filename.removesuffix(".html"))
        path.write_text(
            render_from_spec(
                spec,
                from_passports=True,
                include_ctor=True,
                ctor_attrs=' data-constructor="1"',
                title=f"Конструктор · {spec.sku} — паспорт (RU)",
                toolbar=f"Конструктор H81 · {spec.sku} · {ctrl_bit}",
            ),
            encoding="utf-8",
        )
        paths.append(path)
        print("constructor", path.name)
    index_path = out_dir / "constructor-index.html"
    if not ctrl:
        index_path.write_text(
            _constructor_index_html(
                list(zip(H81_CONSTRUCTOR_REF_SKUS, paths, strict=True)),
            ),
            encoding="utf-8",
        )
    print(f"wrote {len(paths)} constructor HTML + index → {out_dir.relative_to(ROOT)}")
    return paths


def _constructor_index_html(entries: list[tuple[str, Path]]) -> str:
    links = "\n".join(
        f'    <li><a href="{path.name}">{code}</a> — {H81_CTRL_LABELS.get(code.rsplit("-", 1)[-1], "")}</li>'
        for code, path in entries
    )
    return f"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>H8101 — конструктор паспортов (эталоны)</title>
<style>
  body {{ font: 16px/1.5 system-ui, sans-serif; max-width: 42rem; margin: 2rem auto; padding: 0 1rem; }}
  h1 {{ font-size: 1.25rem; }}
  ul {{ padding-left: 1.25rem; }}
  p {{ color: #444; }}
  code {{ font-size: 0.9em; }}
</style>
</head>
<body>
  <h1>H8101 — редактируемые эталоны паспорта</h1>
  <p>Открывайте через <code>python3 -m http.server</code> из <code>_manuals-ru/</code>.
     На странице: панель «Редактирование», клик по слоту — PNG, «Кроп фото» — точная
     подгонка wiring / dims / aux. «Скачать PNG» → положить в
     <code>passports/assets/media/H81/</code>, затем «Сброс» и пересборка PDF.</p>
  <ul>
{links}
  </ul>
  <p><a href="../index.html">← каталог паспортов</a> ·
     <a href="../../TEMPLATES.md">TEMPLATES.md</a></p>
</body>
</html>
"""


def _filter_specs(specs, *, ctrl: str | None) -> list:
    if not ctrl:
        return specs
    want = ctrl.upper()
    out = []
    for spec in specs:
        parts = parse_h81_parts(spec.sku)
        if parts and parts.ctrl == want:
            out.append(spec)
    return out


def write_html(*, limit: int | None = None, ctrl: str | None = None) -> list[Path]:
    """Write passport HTML under ``passports/H81/``."""
    out_dir = ROOT / "passports" / "H81"
    out_dir.mkdir(parents=True, exist_ok=True)
    specs = _filter_specs(all_h81_specs(from_passports=True), ctrl=ctrl)
    if limit is not None:
        specs = specs[:limit]
    paths: list[Path] = []
    for spec in specs:
        path = out_dir / spec.filename
        path.write_text(
            render_from_spec(spec, from_passports=True),
            encoding="utf-8",
        )
        paths.append(path)
        if spec.notes:
            print(spec.sku, ";", "; ".join(spec.notes))
    print(f"wrote {len(paths)} HTML → {out_dir.relative_to(ROOT)}")
    return paths


def write_pdfs(
    html_paths: list[Path],
    *,
    out_dir: Path | None = None,
    write_live: bool = False,
    workers: int = 1,
) -> int:
    """Export ``SKU — паспорт (RU).pdf`` via ``print_passport_pdfs.mjs``.

    Refuses to overwrite live ``_инструкции-pdf/паспорт изделия`` unless
    ``out_dir`` (outside the live root) or ``write_live=True`` is specified.
    ``workers`` reserved for future parallel browsers; currently sequential.
    """
    del workers
    if not html_paths:
        return 0
    if out_dir is None and not write_live:
        raise SystemExit("refusing to overwrite live PDFs: pass --out-dir DIR or --write-live")
    print_script = Path(__file__).with_name("print_passport_pdfs.mjs")
    skus = [path.stem.upper() for path in html_paths]
    html_root = html_paths[0].parent.parent
    cmd = [
        "node",
        str(print_script),
        "--html-root",
        str(html_root),
    ]
    if out_dir is not None:
        cmd.extend(["--out-dir", str(out_dir)])
    if write_live:
        cmd.append("--write-live")
    cmd.extend(skus)
    completed = subprocess.run(cmd, check=False)
    if completed.returncode != 0:
        raise SystemExit(completed.returncode)
    return len(skus)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Паспорта H8101/H8102 из Electric ball valve.pdf",
    )
    parser.add_argument(
        "--pdf",
        action="store_true",
        help="Также выгрузить PDF (требует --out-dir DIR или --write-live)",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=None,
        help="Каталог для выгрузки PDF (безопасный staging вне _инструкции-pdf)",
    )
    parser.add_argument(
        "--write-live",
        action="store_true",
        help="Разрешить запись PDF напрямую в живой _инструкции-pdf/паспорт изделия/",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Ограничить число SKU (для пробы)",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=2,
        help="Параллельных Chromium для PDF (по умолчанию 2)",
    )
    parser.add_argument(
        "--constructor",
        action="store_true",
        help="Только 4 эталонных HTML с конструктором и кропом (A/AS/D/DS)",
    )
    parser.add_argument(
        "--ctrl",
        choices=("A", "AS", "D", "DS"),
        default=None,
        help="Только исполнения с данным суффиксом (A без AS и т.д.)",
    )
    args = parser.parse_args()
    if args.pdf and args.out_dir is None and not args.write_live:
        parser.error("--pdf requires --out-dir DIR or explicit --write-live")
    total = len(published_h81_sku_codes())
    print(f"H8101/H8102 SKUs in matrix: {total}")
    if args.constructor:
        write_constructor_templates(ctrl=args.ctrl)
        return
    paths = write_html(limit=args.limit, ctrl=args.ctrl)
    if args.limit is None and args.ctrl is None:
        write_constructor_templates()
    elif args.ctrl:
        write_constructor_templates(ctrl=args.ctrl)
    if args.pdf:
        write_pdfs(
            paths,
            out_dir=args.out_dir,
            write_live=args.write_live,
            workers=args.workers,
        )


if __name__ == "__main__":
    main()

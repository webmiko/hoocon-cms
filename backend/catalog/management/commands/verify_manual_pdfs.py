"""Verify manual and product-passport PDFs against canonical ETL ТТХ.

Usage::

    poetry run python manage.py verify_manual_pdfs
    poetry run python manage.py verify_manual_pdfs --strict
    poetry run python manage.py verify_manual_pdfs --dir /path/to/pdfs --report-json report.json
    poetry run python manage.py verify_manual_pdfs --stage-dir /tmp/stage
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError

from catalog.etl.manual_pdfs import default_manuals_dir
from catalog.etl.pdf_verify import (
    DEFAULT_ALLOWLIST_PATH,
    DEFAULT_INSTRUCTIONS_MANIFEST_PATH,
    DEFAULT_PASSPORTS_MANIFEST_PATH,
    VALID_SERIES_CHOICES,
    verify_manuals_directory,
    write_passports_manifest,
)


class Command(BaseCommand):
    """Fail-closed pre-flight check of PDFs before sync or attach."""

    help = "Verify manual and passport PDFs against canonical ETL specifications (fail-closed)."

    def add_arguments(self, parser: Any) -> None:
        """Register CLI flags."""
        parser.add_argument(
            "--dir",
            type=str,
            default="",
            help="Manuals directory (default: repo _инструкции-pdf).",
        )
        parser.add_argument(
            "--allowlist",
            type=str,
            default="",
            help="Path to sha256-pinned legacy passport allowlist JSON.",
        )
        parser.add_argument(
            "--instructions-manifest",
            type=str,
            default="",
            help="Path to sha256-pinned approved instruction manuals manifest JSON.",
        )
        parser.add_argument(
            "--passports-manifest",
            type=str,
            default="",
            help="Path to sha256-pinned approved GOST product passports manifest JSON.",
        )
        parser.add_argument(
            "--write-passports-manifest",
            type=str,
            default="",
            help=(
                "After passing canonical ТТХ, structure, and active-content checks, "
                "write approved passport sha256 manifest to this path (for git review)."
            ),
        )
        parser.add_argument(
            "--strict",
            action="store_true",
            help="Ignore legacy passport allowlist and fail on every discrepancy.",
        )
        parser.add_argument(
            "--series",
            choices=VALID_SERIES_CHOICES,
            default="all",
            help="Verification scope (default: all).",
        )
        parser.add_argument(
            "--report-json",
            type=str,
            default="",
            help="Write full machine-readable JSON report to this path (use '-' for stdout).",
        )
        parser.add_argument(
            "--stage-dir",
            type=str,
            default="",
            help="When verification passes, materialize exact verified bytes + .verify-manifest.json into this dir.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        """Run verification, emit human + JSON reports, optionally stage verified bytes."""
        raw_dir = str(options.get("dir") or "").strip()
        manuals_dir = Path(raw_dir).expanduser().resolve() if raw_dir else default_manuals_dir()
        raw_allowlist = str(options.get("allowlist") or "").strip()
        allowlist_path = Path(raw_allowlist).expanduser().resolve() if raw_allowlist else DEFAULT_ALLOWLIST_PATH
        raw_instr = str(options.get("instructions_manifest") or "").strip()
        instr_path = Path(raw_instr).expanduser().resolve() if raw_instr else DEFAULT_INSTRUCTIONS_MANIFEST_PATH
        raw_passports = str(options.get("passports_manifest") or "").strip()
        write_passports_raw = str(options.get("write_passports_manifest") or "").strip()
        passports_path: Path | None = (
            None
            if write_passports_raw
            else (Path(raw_passports).expanduser().resolve() if raw_passports else DEFAULT_PASSPORTS_MANIFEST_PATH)
        )
        strict = bool(options.get("strict"))
        series = str(options.get("series") or "all")
        report_json = str(options.get("report_json") or "").strip()
        stage_dir_raw = str(options.get("stage_dir") or "").strip()
        if write_passports_raw and stage_dir_raw:
            raise CommandError("--write-passports-manifest cannot be combined with --stage-dir.")

        stage_dir = Path(stage_dir_raw).expanduser() if stage_dir_raw else None
        try:
            report = verify_manuals_directory(
                manuals_dir,
                allowlist_path=allowlist_path,
                instructions_manifest_path=instr_path,
                passports_manifest_path=passports_path,
                strict=strict,
                series=series,
                stage_dir=stage_dir,
            )
        except (OSError, ValueError) as exc:
            raise CommandError(str(exc)) from exc

        payload_json = json.dumps(report.to_dict(), ensure_ascii=False, indent=2) + "\n"
        if report_json == "-":
            self.stdout.write(payload_json)
        else:
            if report_json:
                out_path = Path(report_json).expanduser()
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(payload_json, encoding="utf-8")
            self.stdout.write(report.format_human())

        if not report.ok:
            raise CommandError(
                f"verify_manual_pdfs: errors={len(report.errors)} "
                f"valid={len(report.valid)} allowlisted={len(report.allowlisted)}",
            )

        if write_passports_raw:
            out_manifest = write_passports_manifest(report, Path(write_passports_raw).expanduser())
            self.stdout.write(f"Wrote approved passports manifest: {out_manifest}")

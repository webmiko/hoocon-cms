"""Attach instruction and product-passport PDFs from ``_инструкции-pdf``.

Usage::

    poetry run python manage.py attach_manual_pdfs
    poetry run python manage.py attach_manual_pdfs --dry-run
    poetry run python manage.py attach_manual_pdfs --dir /path/to/pdfs
    poetry run python manage.py attach_manual_pdfs --dir /app/manuals-src \\
        --manifest /app/manuals-src/.verify-manifest.json
"""

from __future__ import annotations

import json
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Final

from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

from catalog.etl.h81_catalog_media import apply_h81_instruction_pdfs
from catalog.etl.manual_pdfs import (
    attach_br_adapter_manuals,
    attach_dafqu_manuals,
    attach_dafu_manuals,
    attach_damqu_manuals,
    attach_damu_manuals,
    attach_hva_manuals,
    attach_hvd_manuals,
    attach_product_passports,
    attach_safqu_manuals,
    attach_safu_manuals,
    attach_samu_manuals,
    default_manuals_dir,
    ensure_dafu_spring_category,
)
from catalog.etl.pdf_verify import (
    DEFAULT_ALLOWLIST_PATH,
    DEFAULT_INSTRUCTIONS_MANIFEST_PATH,
    DEFAULT_PASSPORTS_MANIFEST_PATH,
    VALID_SERIES_CHOICES,
    verify_h81_catalog_pdf,
    verify_manuals_directory,
    verify_manuals_from_manifest,
)

# Dedicated PostgreSQL advisory lock key for attach_manual_pdfs concurrency protection.
_PG_ADVISORY_LOCK_KEY: Final[int] = 704202612


@contextmanager
def _attach_db_lock(*, dry_run: bool) -> Iterator[None]:
    """Serialize DB writes across overlapping attach_manual_pdfs processes on PostgreSQL."""
    if dry_run or connection.vendor != "postgresql":
        yield
        return
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s)", [_PG_ADVISORY_LOCK_KEY])
        row = cursor.fetchone()
        acquired = bool(row and row[0])
    if not acquired:
        raise CommandError("Another attach_manual_pdfs process is currently holding the DB lock.")
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(%s)", [_PG_ADVISORY_LOCK_KEY])


class Command(BaseCommand):
    """Attach instruction + product-passport PDFs; align DAFU category."""

    help = "Attach instruction PDFs and GOST product passports; place DAFU under spring-return."

    def add_arguments(self, parser: Any) -> None:
        """Register CLI flags."""
        parser.add_argument(
            "--dir",
            type=str,
            default="",
            help="Manuals directory (default: repo _инструкции-pdf).",
        )
        parser.add_argument(
            "--manifest",
            type=str,
            default="",
            help="Optional .verify-manifest.json path; scopes verification + attach strictly to listed files.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Show plan without writing.",
        )
        parser.add_argument(
            "--skip-category",
            action="store_true",
            help="Do not move DAFU products to spring-return category.",
        )
        parser.add_argument(
            "--series",
            choices=VALID_SERIES_CHOICES,
            default="all",
            help="Which PDFs to attach (default: all, including passports).",
        )
        parser.add_argument(
            "--strict",
            action="store_true",
            help="Ignore legacy sha256 allowlist and block on every discrepancy.",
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
            "--report-json",
            type=str,
            default="",
            help="Write machine-readable PDF verification report to this path (or '-' for stdout).",
        )
        parser.add_argument(
            "--verify-only",
            action="store_true",
            help="Verify PDFs and print report without attaching anything.",
        )

    def _emit_report(self, report: Any, report_json: str) -> None:
        payload_json = json.dumps(report.to_dict(), ensure_ascii=False, indent=2) + "\n"
        if report_json == "-":
            self.stdout.write(payload_json)
            return
        if report_json:
            out_path = Path(report_json).expanduser()
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(payload_json, encoding="utf-8")
        self.stdout.write(report.format_human())

    def handle(self, *args: Any, **options: Any) -> None:
        """Verify PDFs (fail-closed) and attach sha256-pinned bytes under DB lock."""
        dry_run = bool(options["dry_run"])
        strict = bool(options.get("strict"))
        verify_only = bool(options.get("verify_only"))
        series = str(options.get("series") or "all")
        raw_dir = (options.get("dir") or "").strip()
        manuals_dir = Path(raw_dir).expanduser().resolve() if raw_dir else default_manuals_dir()
        raw_manifest = str(options.get("manifest") or "").strip()
        manifest_path = Path(raw_manifest).expanduser().resolve() if raw_manifest else None
        raw_allowlist = str(options.get("allowlist") or "").strip()
        allowlist_path = Path(raw_allowlist).expanduser().resolve() if raw_allowlist else DEFAULT_ALLOWLIST_PATH
        raw_instr = str(options.get("instructions_manifest") or "").strip()
        instr_path = Path(raw_instr).expanduser().resolve() if raw_instr else DEFAULT_INSTRUCTIONS_MANIFEST_PATH
        raw_passports = str(options.get("passports_manifest") or "").strip()
        passports_path = (
            Path(raw_passports).expanduser().resolve() if raw_passports else DEFAULT_PASSPORTS_MANIFEST_PATH
        )
        report_json = str(options.get("report_json") or "").strip()

        if series == "h81":
            with tempfile.TemporaryDirectory(prefix="hoocon-verified-h81-") as tmp_h81:
                staged_h81 = Path(tmp_h81) / "h81-catalog.pdf"
                with _attach_db_lock(dry_run=dry_run or verify_only):
                    report = verify_h81_catalog_pdf(
                        stage_copy_path=None if verify_only else staged_h81,
                        instructions_manifest_path=instr_path,
                    )
                    self._emit_report(report, report_json)
                    if not report.ok:
                        raise CommandError(
                            f"PDF verification failed (fail-closed): errors={len(report.errors)}",
                        )
                    if verify_only:
                        return
                    prefix = "[dry-run] " if dry_run else ""
                    h81 = apply_h81_instruction_pdfs(pdf_path=staged_h81, dry_run=dry_run)
            self.stdout.write(
                f"{prefix}H81 instructions created={h81['created']} updated={h81['updated']} skipped={h81['skipped']}",
            )
            for pair, stats in sorted(h81["by_pair"].items()):
                self.stdout.write(
                    f"  {pair}: skus={stats['skus']} +{stats['created']} ~{stats['updated']} skip={stats['skipped']}",
                )
            for warn in h81["warnings"]:
                self.stdout.write(self.style.WARNING(f"  ! {warn}"))
            self.stdout.write(self.style.SUCCESS(f"{prefix}Manual PDFs synced."))
            return

        if not manuals_dir.is_dir():
            raise CommandError(f"Manuals directory not found: {manuals_dir}")

        prefix = "[dry-run] " if dry_run else ""
        # Stream-verify and attach inside the DB lock via 0-byte shadow symlinks (low RAM, zero /tmp bloat).
        with tempfile.TemporaryDirectory(prefix="hoocon-verified-pdfs-") as tmp_shadow:
            verified_dir = Path(tmp_shadow)
            with _attach_db_lock(dry_run=dry_run or verify_only):
                try:
                    if manifest_path is not None:
                        report, _payloads = verify_manuals_from_manifest(
                            manuals_dir,
                            manifest_path,
                            allowlist_path=allowlist_path,
                            instructions_manifest_path=instr_path,
                            passports_manifest_path=passports_path,
                            strict=strict,
                            series=series,
                            shadow_dir=None if verify_only else verified_dir,
                            collect_payloads=False,
                        )
                    else:
                        report = verify_manuals_directory(
                            manuals_dir,
                            allowlist_path=allowlist_path,
                            instructions_manifest_path=instr_path,
                            passports_manifest_path=passports_path,
                            strict=strict,
                            series=series,
                            shadow_dir=None if verify_only else verified_dir,
                        )
                except ValueError as exc:
                    raise CommandError(str(exc)) from exc

                self._emit_report(report, report_json)
                if not report.ok:
                    raise CommandError(
                        f"PDF verification failed (fail-closed): errors={len(report.errors)} "
                        f"valid={len(report.valid)} allowlisted={len(report.allowlisted)}",
                    )
                if verify_only:
                    return

                verified_sha256 = {item.rel_path: item.sha256 for item in report.publishable_results()}
                series_handlers = (
                    ("dafu", "DAFU", attach_dafu_manuals),
                    ("safu", "SAFU", attach_safu_manuals),
                    ("safqu", "SAFQU", attach_safqu_manuals),
                    ("dafqu", "DAFQU", attach_dafqu_manuals),
                    ("damu", "DAMU", attach_damu_manuals),
                    ("damqu", "DAMQU", attach_damqu_manuals),
                    ("samu", "SAMU", attach_samu_manuals),
                    ("hvd", "HVD", attach_hvd_manuals),
                    ("hva", "HVA", attach_hva_manuals),
                    ("br", "BR", attach_br_adapter_manuals),
                    ("passport", "PASSPORT", attach_product_passports),
                )

                summaries: list[tuple[str, dict[str, Any]]] = []
                try:
                    with transaction.atomic():
                        if series in {"all", "dafu"} and not options["skip_category"]:
                            cat = ensure_dafu_spring_category(dry_run=dry_run)
                            self.stdout.write(
                                f"{prefix}DAFU category → {cat['category']}: "
                                f"moved={cat['moved']} already={cat['already']}",
                            )
                        for key, label, attach_fn in series_handlers:
                            if series in {"all", key}:
                                summaries.append(
                                    (
                                        label,
                                        attach_fn(
                                            verified_dir,
                                            dry_run=dry_run,
                                            expected_sha256=verified_sha256,
                                        ),
                                    ),
                                )
                        if dry_run:
                            transaction.set_rollback(True)
                except ValueError as exc:
                    raise CommandError(f"PDF attach failed (fail-closed): {exc}") from exc

        for label, summary in summaries:
            self.stdout.write(
                f"{prefix}{label} manuals={summary['manuals']} "
                f"created={summary['created']} updated={summary['updated']} "
                f"skipped={summary['skipped']}",
            )
            for code, titles in sorted(summary["by_sku"].items()):
                self.stdout.write(f"  {code}: {', '.join(titles)}")
            for warn in summary["warnings"]:
                self.stdout.write(self.style.WARNING(f"  ! {warn}"))
        self.stdout.write(self.style.SUCCESS(f"{prefix}Manual PDFs synced."))

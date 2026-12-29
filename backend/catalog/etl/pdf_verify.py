"""Fail-closed verification of local/mirrored manual and passport PDFs.

Combines two complementary verification layers before any PDF is synced or
attached as a public ``ProductFile``:

1. **Structured GOST product passports** (``паспорт изделия/*.pdf``):
   - Rejects symlinks, nested subdirectories, uppercase ``.PDF`` mismatches,
     unrecognized filenames, duplicate SKUs, unknown SKUs outside ETL canon,
     oversize (>20 MiB) files (checked via ``lstat`` before reading), invalid
     page counts/dimensions, PDF JavaScript actions, and embedded attachments.
   - Extracts pages 1–2 via ``pypdfium2`` and compares cover SKU, voltage,
     torque/damper area (or DN/Kvs/ways for H81 kits), motor + spring-return
     running time, IP rating, and power consumption against canonical ETL
     tables (``series_copy_*``, ``h81_kits``).
   - Allows an explicit sha256-pinned legacy allowlist restricted strictly to
     ``running_time`` / ``power`` mismatches on pre-existing PDFs.
2. **Unstructured RU/EN instruction manuals & BR CAD drawings**:
   - Rejects root PDFs, nested subdirectories, symlinks, and duplicate manual
     keys within a language directory.
   - Verifies structure, page dimensions, size limit, and absence of PDF
     JavaScript/attachments via ``pypdfium2``, AND requires exact
     ``(rel_path, sha256)`` membership in the git-reviewed instructions
     manifest (``manual_pdf_instructions_manifest.json``).
3. **Immutable staging & manifest**:
   - Writes the exact in-memory verified bytes and ``.verify-manifest.json``
     into a private staging directory so ``rsync`` and ``attach_manual_pdfs``
     operate on the exact verified bytes without TOCTOU or mirror-drift bugs.
"""

from __future__ import annotations

import ctypes
import errno
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Literal

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

from catalog.etl import (
    h81_catalog_media,
    h81_kits,
    manual_pdfs,
    series_copy_dafqu,
    series_copy_dafu,
    series_copy_damqu,
    series_copy_damu,
    series_copy_hv_extra,
    series_copy_hva,
    series_copy_hvd_air,
    series_copy_hvdf,
    series_copy_safqu,
    series_copy_safu,
    series_copy_samu,
)
from catalog.etl.manual_pdfs import PASSPORT_SUBDIR, parse_passport_sku_code
from catalog.validators import MAX_PRODUCT_FILE_SIZE_BYTES, PDF_MAGIC_PREFIX

logger = logging.getLogger(__name__)

DEFAULT_ALLOWLIST_PATH: Final[Path] = Path(__file__).resolve().parent / "data" / "manual_pdf_legacy_allowlist.json"
DEFAULT_INSTRUCTIONS_MANIFEST_PATH: Final[Path] = (
    Path(__file__).resolve().parent / "data" / "manual_pdf_instructions_manifest.json"
)
DEFAULT_PASSPORTS_MANIFEST_PATH: Final[Path] = (
    Path(__file__).resolve().parent / "data" / "manual_pdf_passports_manifest.json"
)
VERIFY_MANIFEST_FILENAME: Final[str] = ".verify-manifest.json"
MANUAL_SUBDIRS: Final[tuple[str, ...]] = ("RU", "EN", PASSPORT_SUBDIR)
ALLOWLISTABLE_FIELDS: Final[frozenset[str]] = frozenset({"running_time", "power"})
PASSPORT_MIN_PAGES: Final[int] = 4
PASSPORT_MAX_PAGES: Final[int] = 5
MAX_H81_CATALOG_BYTES: Final[int] = 100 * 1024 * 1024
_SAFE_URI_PREFIXES: Final[tuple[str, ...]] = ("http://", "https://", "mailto:")
_DANGEROUS_PDF_NAMES: Final[frozenset[bytes]] = frozenset(
    {
        b"JavaScript",
        b"JS",
        b"Launch",
        b"OpenAction",
        b"AA",
        b"EmbeddedFile",
        b"EmbeddedFiles",
        b"FileAttachment",
        b"RichMedia",
        b"XFA",
        b"SubmitForm",
        b"ImportData",
        b"GoToR",
        b"GoToE",
        b"AcroForm",
        b"ObjStm",
    },
)
_PDF_NAME_HEX_RE: Final[re.Pattern[bytes]] = re.compile(rb"#([0-9A-Fa-f]{2})")
_PDF_NAME_TOKEN_RE: Final[re.Pattern[bytes]] = re.compile(rb"/([^\s/<>\[\]()%{}\x00]+)")
_PASSPORT_SHEET_FOOTER_RE: Final[re.Pattern[str]] = re.compile(r"лист\s+(\d+)\s*/\s*(\d+)", re.I)
_PASSPORT_P3_MARKERS: Final[tuple[str, ...]] = (
    "габаритные размеры",
    "монтажная схема",
    "схема подключения",
    "схема",
)
# FPDF_PAGEOBJ_* constants from PDFium public/fpdfview.h.
_FPDF_PAGEOBJ_TEXT: Final[int] = 1
_FPDF_PAGEOBJ_IMAGE: Final[int] = 3
_FPDF_PAGEOBJ_FORM: Final[int] = 5
# FPDF_ANNOT_LINK and PDFACTION_* constants from PDFium public/fpdf_annot.h & fpdf_doc.h.
_FPDF_ANNOT_LINK: Final[int] = 2
_PDFACTION_GOTO: Final[int] = 1
_PDFACTION_URI: Final[int] = 3
VALID_SERIES_CHOICES: Final[tuple[str, ...]] = (
    "all",
    "dafu",
    "safu",
    "safqu",
    "dafqu",
    "damu",
    "damqu",
    "samu",
    "hvd",
    "hva",
    "h81",
    "br",
    "passport",
)
_SHA256_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")
_IGNORED_FILENAMES: Final[frozenset[str]] = frozenset({".DS_Store", "Thumbs.db", VERIFY_MANIFEST_FILENAME})

# SKU family parsers (case-insensitive, normalized without spaces).
_H81_RE: Final[re.Pattern[str]] = re.compile(
    r"^(H81\d{2}-BV\d+[A-E]?)-(24|230)(A|AS|D|DS)$",
    re.I,
)
_DAFU_RE: Final[re.Pattern[str]] = re.compile(r"^DA(\d+)FU(24|230)-(A|AS|D|DS)$", re.I)
_DAFQU_RE: Final[re.Pattern[str]] = re.compile(r"^DA(\d+)FQU(24|230)-(D|DS)$", re.I)
_DAMQU_RE: Final[re.Pattern[str]] = re.compile(r"^DA(\d+)MQU(24|230)-(A|AS|D|DS)$", re.I)
_DAMU_RE: Final[re.Pattern[str]] = re.compile(r"^DA(\d+)MU(24|230)-(A|AS|D|DS)$", re.I)
_SAFU_RE: Final[re.Pattern[str]] = re.compile(r"^SA(\d+)FU(24|230)-(DS|DST)$", re.I)
_SAFQU_RE: Final[re.Pattern[str]] = re.compile(r"^SA(\d+)FQU(24|230)-(DS|DST)$", re.I)
_SAMU_RE: Final[re.Pattern[str]] = re.compile(r"^SA(\d+)MU(24|230)-(DS)$", re.I)
_HVDF_RE: Final[re.Pattern[str]] = re.compile(r"^HVD(24|230)(S|ST|SX)-(\d+)F$", re.I)
_HVDQ_RE: Final[re.Pattern[str]] = re.compile(r"^HVD(24|230)(S)?-(\d+)Q$", re.I)
_HVQX_RE: Final[re.Pattern[str]] = re.compile(r"^HV([AD])(24|230)(S)?-(\d+)QX$", re.I)

# Text extraction patterns for Russian GOST passports (pages 1–2).
_SPRING_TIME_RE: Final[re.Pattern[str]] = re.compile(
    r"возврат\w*\s+пружин\w*[^\d\n]*(\d+(?:[.,]\d+)?)\s*с\b",
    re.I,
)
_MOTOR_TIME_RE: Final[re.Pattern[str]] = re.compile(r"(\d+(?:[.,]\d+)?)\s*с\b", re.I)
_RUNNING_TIME_LINE_RE: Final[re.Pattern[str]] = re.compile(
    r"Время поворота(?:\s*/\s*возврат\w*\s+пружин\w*)?[:\s]+([^\n]+(?:\n[^\n]*пружин[^\n]*)?)",
    re.I,
)
_VOLTAGE_LINE_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:Номинальное напряжение|Напряжение питания)[:\s]+([^\n]+)",
    re.I,
)
_TORQUE_RE: Final[re.Pattern[str]] = re.compile(r"Крутящий момент[:\s]+(\d+)\s*Нм", re.I)
_DAMPER_AREA_RE: Final[re.Pattern[str]] = re.compile(
    r"Площадь обслуживаемой заслонки\s+(?:до|<|≤)\s*(\d+(?:[.,]\d+)?)\s*м",
    re.I,
)
_DN_RE: Final[re.Pattern[str]] = re.compile(r"Условный проход\s+DN\s*(\d+)", re.I)
_KVS_RE: Final[re.Pattern[str]] = re.compile(r"Пропускная способность Kvs\s+(\d+(?:[.,]\d+)?)", re.I)
_WAYS_RE: Final[re.Pattern[str]] = re.compile(r"Вид\s+(2-ходовый|3-ходовый)", re.I)
_IP_RE: Final[re.Pattern[str]] = re.compile(r"Степень защиты корпуса\s+(IP\d{2})\b", re.I)
_POWER_HEADER_RE: Final[re.Pattern[str]] = re.compile(r"Потребляемая мощность", re.I)
_POWER_STOP_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:Сечение|ФУНКЦИОНАЛЬНЫЕ|ПАРАМЕТРЫ|Номинальное|Напряжение)",
    re.I,
)
_MANUAL_MAX_PAGES: Final[int] = 200
_PASSPORT_P1_MAX_CHARS: Final[int] = 4000
_PASSPORT_P2_MAX_CHARS: Final[int] = 10000
_WATT_RE: Final[re.Pattern[str]] = re.compile(r"(\d+(?:[.,]\d+)?)\s*Вт\b", re.I)
_FLOAT_RE: Final[re.Pattern[str]] = re.compile(r"(\d+(?:[.,]\d+)?)")

_H81_SERIES_BY_CODE: dict[str, h81_kits.H81KitSeries] | None = None

VerifyStatus = Literal["valid", "allowlisted_legacy", "error"]
FileKind = Literal["passport", "manual", "reference"]


class PdfVerificationError(ValueError):
    """Raised when fail-closed PDF verification detects blocking issues."""

    def __init__(self, report: VerificationReport) -> None:
        self.report = report
        super().__init__(
            f"PDF verification failed: errors={len(report.errors)} "
            f"valid={len(report.valid)} allowlisted={len(report.allowlisted)}",
        )


@dataclass(frozen=True, slots=True)
class CanonicalPassportSpec:
    """Canonical specification values expected in a SKU's GOST passport."""

    family: str
    sku_code: str
    voltage: str
    motor_sec: float
    spring_sec: float | None
    ip_rating: str
    power_work_w: float
    power_hold_w: float
    torque_nm: int | None = None
    damper_area_m2: float | None = None
    dn: int | None = None
    kvs: float | None = None
    ways: str | None = None


@dataclass(frozen=True, slots=True)
class FieldIssue:
    """One discrepancy or structural error found in a PDF."""

    field: str
    expected: str
    actual: str
    message: str

    def to_dict(self) -> dict[str, str]:
        """Serialize for machine-readable JSON reports."""
        return {
            "field": self.field,
            "expected": self.expected,
            "actual": self.actual,
            "message": self.message,
        }


@dataclass(frozen=True, slots=True)
class AllowlistEntry:
    """One sha256-pinned legacy passport discrepancy entry."""

    rel_path: str
    sha256: str
    fields: frozenset[str]
    group: str
    reason: str


@dataclass(frozen=True, slots=True)
class InstructionManifestEntry:
    """One human-approved sha256-pinned instruction manual entry."""

    rel_path: str
    sha256: str
    series: str
    kind: str


@dataclass(frozen=True, slots=True)
class PassportManifestEntry:
    """One human-approved sha256-pinned GOST product passport entry."""

    rel_path: str
    sha256: str
    sku_code: str


@dataclass(frozen=True, slots=True)
class FileVerifyResult:
    """Verification outcome for a single file."""

    rel_path: str
    kind: FileKind
    sku_code: str | None
    family: str | None
    sha256: str
    status: VerifyStatus
    issues: tuple[FieldIssue, ...] = ()
    allowlist_group: str | None = None
    allowlist_reason: str | None = None
    fs_rel_path: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Serialize for machine-readable JSON reports."""
        data: dict[str, Any] = {
            "rel_path": self.rel_path,
            "kind": self.kind,
            "sku_code": self.sku_code,
            "family": self.family,
            "sha256": self.sha256,
            "status": self.status,
            "issues": [issue.to_dict() for issue in self.issues],
        }
        if self.allowlist_group:
            data["allowlist_group"] = self.allowlist_group
        if self.allowlist_reason:
            data["allowlist_reason"] = self.allowlist_reason
        return data


@dataclass(frozen=True, slots=True)
class VerificationReport:
    """Aggregate report over a manuals directory or manifest."""

    manuals_dir: str
    strict: bool
    allowlist_path: str | None
    results: tuple[FileVerifyResult, ...]
    stale_allowlist: tuple[str, ...] = ()

    @property
    def valid(self) -> tuple[FileVerifyResult, ...]:
        """Files that passed every verification check."""
        return tuple(r for r in self.results if r.status == "valid")

    @property
    def allowlisted(self) -> tuple[FileVerifyResult, ...]:
        """Known legacy files matched by exact sha256 + allowlisted fields."""
        return tuple(r for r in self.results if r.status == "allowlisted_legacy")

    @property
    def errors(self) -> tuple[FileVerifyResult, ...]:
        """Files that failed verification and block publication."""
        return tuple(r for r in self.results if r.status == "error")

    @property
    def ok(self) -> bool:
        """True only when zero blocking errors were found."""
        return len(self.errors) == 0

    def publishable_results(self) -> tuple[FileVerifyResult, ...]:
        """Verified publishable items (matched manuals + passports)."""
        return tuple(
            item
            for item in self.results
            if item.kind in {"passport", "manual"} and item.status in {"valid", "allowlisted_legacy"}
        )

    def publishable_fs_paths(self) -> list[str]:
        """Relative filesystem paths of verified publishable files."""
        return [item.fs_rel_path or item.rel_path for item in self.publishable_results()]

    def to_dict(self) -> dict[str, Any]:
        """Return machine-readable JSON-serializable report."""
        by_kind: dict[str, dict[str, int]] = {}
        for item in self.results:
            bucket = by_kind.setdefault(item.kind, {"valid": 0, "allowlisted_legacy": 0, "error": 0})
            bucket[item.status] += 1
        return {
            "ok": self.ok,
            "manuals_dir": self.manuals_dir,
            "strict": self.strict,
            "allowlist_path": self.allowlist_path,
            "counts": {
                "total": len(self.results),
                "valid": len(self.valid),
                "allowlisted_legacy": len(self.allowlisted),
                "errors": len(self.errors),
                "by_kind": by_kind,
            },
            "errors": [item.to_dict() for item in self.errors],
            "allowlisted_legacy": [item.to_dict() for item in self.allowlisted],
            "stale_allowlist": list(self.stale_allowlist),
        }

    def format_human(self, *, max_items: int = 30) -> str:
        """Format a concise Russian summary for CLI/logs."""
        lines = [
            (
                f"Проверка PDF ({self.manuals_dir}): "
                f"всего={len(self.results)} валидны={len(self.valid)} "
                f"легаси-allowlist={len(self.allowlisted)} ошибок={len(self.errors)}"
            ),
        ]
        if self.errors:
            lines.append("Блокирующие ошибки (публикация остановлена):")
            for item in self.errors[:max_items]:
                detail = "; ".join(f"{iss.field}: {iss.message}" for iss in item.issues)
                lines.append(f"  [ERROR] {item.rel_path} — {detail}")
            if len(self.errors) > max_items:
                lines.append(f"  … и ещё {len(self.errors) - max_items} ошибок (см. JSON-отчёт)")
        if self.allowlisted:
            grouped: dict[str, list[FileVerifyResult]] = {}
            for item in self.allowlisted:
                key = item.allowlist_group or "legacy"
                grouped.setdefault(key, []).append(item)
            lines.append("Подтверждённые легаси-расхождения (пропущены по sha256 allowlist):")
            for group, items in sorted(grouped.items()):
                sample = ", ".join(r.sku_code or r.rel_path for r in items[:5])
                more = f" (+{len(items) - 5})" if len(items) > 5 else ""
                lines.append(f"  [LEGACY:{group}] {len(items)} шт.: {sample}{more}")
        if self.stale_allowlist:
            lines.append(
                f"Устаревшие записи allowlist (можно удалить): {len(self.stale_allowlist)}",
            )
        return "\n".join(lines)


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def _parse_float(raw: str) -> float | None:
    match = _FLOAT_RE.search(raw.replace(",", "."))
    if match is None:
        return None
    return float(match.group(1))


def _parse_running_time_pair(raw: str) -> tuple[float | None, float | None]:
    """Extract ``(motor_sec, spring_sec)`` from a canonical or PDF time string."""
    normalized = raw.replace(",", ".").replace("\r", " ").replace("\n", " ")
    spring_match = _SPRING_TIME_RE.search(normalized)
    spring_sec = float(spring_match.group(1)) if spring_match else None
    head = normalized[: spring_match.start()] if spring_match else normalized
    if spring_match is None and "/" in normalized and "возврат" in normalized.casefold():
        parts = normalized.split("/", 1)
        m0 = _MOTOR_TIME_RE.search(parts[0])
        m1 = _MOTOR_TIME_RE.search(parts[1])
        return (
            float(m0.group(1)) if m0 else None,
            float(m1.group(1)) if m1 else None,
        )
    motor_match = _MOTOR_TIME_RE.search(head)
    motor_sec = float(motor_match.group(1)) if motor_match else None
    return motor_sec, spring_sec


def _parse_power_pair(raw: str) -> tuple[float | None, float | None]:
    """Extract ``(work_w, hold_w)`` from a canonical or PDF power string."""
    nums = [float(m.replace(",", ".")) for m in _WATT_RE.findall(raw)]
    if len(nums) >= 2:
        return nums[0], nums[1]
    if len(nums) == 1:
        return nums[0], None
    return None, None


def _h81_index() -> dict[str, h81_kits.H81KitSeries]:
    global _H81_SERIES_BY_CODE
    if _H81_SERIES_BY_CODE is None:
        _H81_SERIES_BY_CODE = {item.code.upper(): item for item in h81_kits.all_h81_kit_series()}
    return _H81_SERIES_BY_CODE


def _format_num(value: float | None) -> str:
    if value is None:
        return "none"
    if value.is_integer():
        return str(int(value))
    return f"{value:g}"


def canonical_passport_spec(sku_code: str) -> CanonicalPassportSpec | None:
    """Resolve canonical ТТХ for ``sku_code`` from ETL source-of-truth tables.

    Args:
        sku_code: Catalog SKU code (e.g. ``DA10FU24-D``, ``H8101-BV215A-230A``).

    Returns:
        ``CanonicalPassportSpec`` when the SKU belongs to a known canonical
        series, or ``None`` when the SKU is outside the catalog canon.
    """
    code = (sku_code or "").strip().replace(" ", "").upper()
    if not code:
        return None

    h81_match = _H81_RE.fullmatch(code)
    if h81_match is not None:
        series_code, volt, _ctrl = h81_match.groups()
        series = _h81_index().get(series_code.upper())
        if series is None:
            return None
        motor_sec, spring_sec = _parse_running_time_pair(series.run_time)
        work_w, hold_w = _parse_power_pair(series.power_consumption(volt))
        kvs = _parse_float(series.kvs)
        if motor_sec is None or work_w is None or hold_w is None or kvs is None:
            return None
        return CanonicalPassportSpec(
            family=series.kit,
            sku_code=code,
            voltage=volt,
            motor_sec=motor_sec,
            spring_sec=spring_sec,
            ip_rating=series.family.ip_rating,
            power_work_w=work_w,
            power_hold_w=hold_w,
            dn=int(series.dn),
            kvs=kvs,
            ways=series.ways,
        )

    dafu_match = _DAFU_RE.fullmatch(code)
    if dafu_match is not None:
        nm, volt, ctrl = int(dafu_match.group(1)), dafu_match.group(2), dafu_match.group(3)
        edition = series_copy_dafu.EDITION_MODULATING if ctrl.startswith("A") else series_copy_dafu.EDITION_ON_OFF
        row = series_copy_dafu.dafu_spec(nm, edition)
        return _actuator_spec("DAFU", code, nm, volt, row, ip_rating="IP54", power_key="power")

    dafqu_match = _DAFQU_RE.fullmatch(code)
    if dafqu_match is not None:
        nm, volt = int(dafqu_match.group(1)), dafqu_match.group(2)
        row = series_copy_dafqu._row_for_nm(nm)
        return _actuator_spec("DAFQU", code, nm, volt, row, ip_rating="IP54", power_key="power")

    damqu_match = _DAMQU_RE.fullmatch(code)
    if damqu_match is not None:
        nm, volt = int(damqu_match.group(1)), damqu_match.group(2)
        row = series_copy_damqu.TORQUE_SPECS.get(nm)
        return _actuator_spec("DAMQU", code, nm, volt, row, ip_rating="IP44", power_key=f"power_{volt}")

    damu_match = _DAMU_RE.fullmatch(code)
    if damu_match is not None:
        nm, volt = int(damu_match.group(1)), damu_match.group(2)
        row = series_copy_damu.TORQUE_SPECS.get(nm)
        ip_rating = row["ip-rating"] if row else "IP44"
        return _actuator_spec("DAMU", code, nm, volt, row, ip_rating=ip_rating, power_key=f"power_{volt}")

    safu_match = _SAFU_RE.fullmatch(code)
    if safu_match is not None:
        nm, volt = int(safu_match.group(1)), safu_match.group(2)
        row = series_copy_safu.TORQUE_SPECS.get(nm)
        return _actuator_spec("SAFU", code, nm, volt, row, ip_rating="IP54", power_key="power")

    safqu_match = _SAFQU_RE.fullmatch(code)
    if safqu_match is not None:
        nm, volt = int(safqu_match.group(1)), safqu_match.group(2)
        row = series_copy_safqu.TORQUE_SPECS.get(nm)
        return _actuator_spec("SAFQU", code, nm, volt, row, ip_rating="IP54", power_key="power")

    samu_match = _SAMU_RE.fullmatch(code)
    if samu_match is not None:
        nm, volt = int(samu_match.group(1)), samu_match.group(2)
        row = series_copy_samu.TORQUE_SPECS.get(nm)
        return _actuator_spec("SAMU", code, nm, volt, row, ip_rating="IP54", power_key=f"power_{volt}")

    hvdf_match = _HVDF_RE.fullmatch(code)
    if hvdf_match is not None:
        volt, nm = hvdf_match.group(1), int(hvdf_match.group(3))
        row = series_copy_hvdf.TORQUE_SPECS.get(nm)
        return _actuator_spec("HVD-F", code, nm, volt, row, ip_rating="IP54", power_key="power")

    hva_parsed = series_copy_hva.parse_hva_std_q(code)
    if hva_parsed is not None:
        nm, speed, volt, _aux = hva_parsed
        row = series_copy_hva.FAMILY_SPECS.get((nm, speed))
        fam = f"HVA-{speed.upper()}" if speed else "HVA"
        return _actuator_spec(fam, code, nm, volt, row, ip_rating="IP54", power_key=f"power-{volt}")

    hvd_bare = series_copy_hvd_air.parse_hvd_air_bare(code)
    if hvd_bare is not None:
        nm, volt, _aux = hvd_bare
        row = series_copy_hvd_air.TORQUE_SPECS.get(nm)
        return _actuator_spec("HVD", code, nm, volt, row, ip_rating="IP54", power_key="power")

    hvdq_match = _HVDQ_RE.fullmatch(code)
    if hvdq_match is not None:
        volt, nm = hvdq_match.group(1), int(hvdq_match.group(3))
        row = series_copy_hv_extra.HVD_Q_SPECS.get(nm)
        return _actuator_spec("HVD-Q", code, nm, volt, row, ip_rating="IP54", power_key="power")

    hvqx_match = _HVQX_RE.fullmatch(code)
    if hvqx_match is not None:
        letter, volt, nm = hvqx_match.group(1).upper(), hvqx_match.group(2), int(hvqx_match.group(4))
        row = series_copy_hv_extra.QX_SPECS.get(nm)
        return _actuator_spec(f"HV{letter}-QX", code, nm, volt, row, ip_rating="IP54", power_key="power")

    return None


def _actuator_spec(
    family: str,
    code: str,
    nm: int,
    volt: str,
    row: dict[str, str] | None,
    *,
    ip_rating: str,
    power_key: str,
) -> CanonicalPassportSpec | None:
    if row is None:
        return None
    motor_sec, spring_sec = _parse_running_time_pair(row["running-time"])
    work_w, hold_w = _parse_power_pair(row[power_key])
    area = _parse_float(row["damper-area"])
    if motor_sec is None or work_w is None or hold_w is None or area is None:
        return None
    return CanonicalPassportSpec(
        family=family,
        sku_code=code,
        voltage=volt,
        motor_sec=motor_sec,
        spring_sec=spring_sec,
        ip_rating=ip_rating,
        power_work_w=work_w,
        power_hold_w=hold_w,
        torque_nm=nm,
        damper_area_m2=area,
    )


def load_allowlist(path: Path | None) -> dict[str, AllowlistEntry]:
    """Load and validate a sha256-pinned legacy passport allowlist JSON file.

    Args:
        path: Path to JSON allowlist, or ``None`` for an empty allowlist.

    Returns:
        Mapping of NFC-normalized relative path to ``AllowlistEntry``.

    Raises:
        ValueError: When the file is missing, unreadable, malformed, or tries
            to allowlist a field outside ``ALLOWLISTABLE_FIELDS``.
    """
    if path is None:
        return {}
    try:
        raw_data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Cannot load PDF allowlist {path}: {type(exc).__name__}: {exc}") from exc

    if not isinstance(raw_data, dict) or not isinstance(raw_data.get("entries"), list):
        raise ValueError(f"Invalid PDF allowlist format in {path}: expected object with 'entries' list")

    raw_groups = raw_data.get("groups") or {}
    if not isinstance(raw_groups, dict):
        raise ValueError(f"Invalid PDF allowlist 'groups' in {path}: expected object")
    groups = {str(k).strip(): str(v).strip() for k, v in raw_groups.items()}

    entries: dict[str, AllowlistEntry] = {}
    for idx, item in enumerate(raw_data["entries"]):
        if not isinstance(item, dict):
            raise ValueError(f"Invalid allowlist entry #{idx} in {path}: expected object")
        rel_raw = str(item.get("rel_path") or "").strip()
        sha = str(item.get("sha256") or "").strip().lower()
        fields_raw = item.get("fields")
        group = str(item.get("group") or "legacy").strip()
        reason = str(item.get("reason") or groups.get(group) or "").strip()
        if not rel_raw or _SHA256_RE.fullmatch(sha) is None:
            raise ValueError(f"Invalid allowlist entry #{idx} in {path}: bad rel_path or sha256")
        if not isinstance(fields_raw, list) or not fields_raw:
            raise ValueError(f"Invalid allowlist entry #{idx} in {path}: 'fields' must be non-empty list")
        fields = frozenset(str(f).strip() for f in fields_raw)
        disallowed = fields - ALLOWLISTABLE_FIELDS
        if disallowed:
            raise ValueError(
                f"Allowlist entry {rel_raw!r} tries to bypass non-allowlistable fields: {sorted(disallowed)}",
            )
        rel_key = _nfc(rel_raw)
        if rel_key in entries:
            raise ValueError(f"Duplicate allowlist rel_path {rel_key!r} in {path}")
        entries[rel_key] = AllowlistEntry(
            rel_path=rel_key,
            sha256=sha,
            fields=fields,
            group=group,
            reason=reason,
        )
    return entries


def load_instructions_manifest(path: Path | None) -> dict[str, InstructionManifestEntry]:
    """Load and validate the sha256-pinned manifest of approved instruction manuals.

    Args:
        path: Path to JSON manifest, or ``None`` for an empty manifest.

    Returns:
        Mapping of NFC-normalized relative path to ``InstructionManifestEntry``.

    Raises:
        ValueError: When the file is missing, unreadable, malformed, or invalid.
    """
    if path is None:
        return {}
    try:
        raw_data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Cannot load instructions manifest {path}: {type(exc).__name__}: {exc}") from exc

    if not isinstance(raw_data, dict) or not isinstance(raw_data.get("entries"), list):
        raise ValueError(f"Invalid instructions manifest format in {path}: expected object with 'entries' list")

    entries: dict[str, InstructionManifestEntry] = {}
    for idx, item in enumerate(raw_data["entries"]):
        if not isinstance(item, dict):
            raise ValueError(f"Invalid instructions manifest entry #{idx} in {path}: expected object")
        rel_raw = str(item.get("rel_path") or "").strip()
        sha = str(item.get("sha256") or "").strip().lower()
        series = str(item.get("series") or "").strip()
        kind = str(item.get("kind") or "actuator").strip()
        if not rel_raw or _SHA256_RE.fullmatch(sha) is None:
            raise ValueError(f"Invalid instructions manifest entry #{idx} in {path}: bad rel_path or sha256")
        rel_key = _nfc(rel_raw)
        if rel_key in entries:
            raise ValueError(f"Duplicate instructions manifest rel_path {rel_key!r} in {path}")
        entries[rel_key] = InstructionManifestEntry(
            rel_path=rel_key,
            sha256=sha,
            series=series,
            kind=kind,
        )
    return entries


def load_passports_manifest(path: Path | None) -> dict[str, PassportManifestEntry]:
    """Load the git-reviewed sha256 manifest of approved GOST product passports.

    Args:
        path: Path to JSON manifest, or ``None`` for an empty manifest.

    Returns:
        Mapping of NFC-normalized relative path to ``PassportManifestEntry``.

    Raises:
        ValueError: When the file is missing, unreadable, malformed, or invalid.
    """
    if path is None:
        return {}
    try:
        raw_data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Cannot load passports manifest {path}: {type(exc).__name__}: {exc}") from exc

    if not isinstance(raw_data, dict) or not isinstance(raw_data.get("entries"), list):
        raise ValueError(f"Invalid passports manifest format in {path}: expected object with 'entries' list")

    entries: dict[str, PassportManifestEntry] = {}
    for idx, item in enumerate(raw_data["entries"]):
        if not isinstance(item, dict):
            raise ValueError(f"Invalid passports manifest entry #{idx} in {path}: expected object")
        rel_raw = str(item.get("rel_path") or "").strip()
        sha = str(item.get("sha256") or "").strip().lower()
        sku_code = str(item.get("sku_code") or "").strip()
        if not rel_raw or _SHA256_RE.fullmatch(sha) is None:
            raise ValueError(f"Invalid passports manifest entry #{idx} in {path}: bad rel_path or sha256")
        rel_key = _nfc(rel_raw)
        if rel_key in entries:
            raise ValueError(f"Duplicate passports manifest rel_path {rel_key!r} in {path}")
        entries[rel_key] = PassportManifestEntry(
            rel_path=rel_key,
            sha256=sha,
            sku_code=sku_code,
        )
    return entries


def write_passports_manifest(report: VerificationReport, path: Path) -> Path:
    """Write a deterministic sha256 passports manifest from a clean verification report."""
    if not report.ok:
        raise PdfVerificationError(report)
    entries = [
        {
            "rel_path": item.rel_path,
            "sha256": item.sha256,
            "sku_code": item.sku_code or "",
        }
        for item in sorted(report.results, key=lambda r: r.rel_path)
        if item.kind == "passport" and item.status in {"valid", "allowlisted_legacy"}
    ]
    doc = {
        "schema_version": 1,
        "description": (
            "Git-reviewed sha256 manifest of approved GOST product passports in 'паспорт изделия/'. "
            "Blocks visual overlays, unreviewed edits, and parser-differential attacks from the shared folder. "
            "Regenerate only after passing canonical ТТХ verification and visual inspection."
        ),
        "entries": entries,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def _safe_read_limited_with_stat(
    path: Path,
    *,
    max_bytes: int,
) -> tuple[bytes | None, int | None, FieldIssue | None]:
    """Read a regular non-symlink file enforcing ``max_bytes`` atomically via ``O_NOFOLLOW``."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            return None, None, FieldIssue("symlink", "regular file", "symlink", "симлинки в папке PDF запрещены")
        return (
            None,
            None,
            FieldIssue("pdf_parse_error", "readable file", type(exc).__name__, f"ошибка открытия: {exc}"),
        )
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None, None, FieldIssue("pdf_parse_error", "regular file", oct(st.st_mode), "ожидался обычный файл")
        if st.st_size > max_bytes:
            return (
                None,
                None,
                FieldIssue(
                    "oversize_pdf",
                    f"<= {max_bytes}",
                    str(st.st_size),
                    f"размер {st.st_size} байт превышает лимит {max_bytes}",
                ),
            )
        with os.fdopen(fd, "rb") as fh:
            fd = -1
            data = fh.read(max_bytes + 1)
    except OSError as exc:
        return None, None, FieldIssue("pdf_parse_error", "readable file", type(exc).__name__, f"ошибка чтения: {exc}")
    finally:
        if fd >= 0:
            os.close(fd)
    if len(data) > max_bytes:
        return (
            None,
            None,
            FieldIssue(
                "oversize_pdf",
                f"<= {max_bytes}",
                f"> {max_bytes}",
                f"размер файла превысил лимит {max_bytes} байт при чтении",
            ),
        )
    return data, st.st_mtime_ns, None


def _safe_read_limited(path: Path, *, max_bytes: int) -> tuple[bytes | None, FieldIssue | None]:
    data, _mtime_ns, issue = _safe_read_limited_with_stat(path, max_bytes=max_bytes)
    return data, issue


def _unescape_pdf_name(raw_name: bytes) -> bytes:
    """Decode ISO 32000-1 #XX hex escapes inside a PDF /Name token."""
    if b"#" not in raw_name:
        return raw_name
    return _PDF_NAME_HEX_RE.sub(lambda m: bytes([int(m.group(1), 16)]), raw_name)


def _scan_pdf_structure_for_active_content(payload: bytes) -> list[FieldIssue]:
    """Strictly O(N) zero-skip scan for forbidden PDF /Name tokens (including #XX escapes and /ObjStm).

    Never skips comments, strings, or streams — eliminating CR-comment,
    unclosed-paren, fake-stream, padded-/ObjStm, and quadratic-DoS bypasses.
    """
    hits: set[str] = set()
    for match in _PDF_NAME_TOKEN_RE.finditer(payload):
        decoded = _unescape_pdf_name(match.group(1))
        if decoded in _DANGEROUS_PDF_NAMES:
            hits.add("/" + decoded.decode("ascii", errors="replace"))
    if not hits:
        return []
    found = ", ".join(sorted(hits))
    return [
        FieldIssue(
            "unsafe_pdf_content",
            "no active PDF actions/attachments",
            found,
            f"PDF содержит запрещённые активные объекты ({found}) — публикация заблокирована",
        ),
    ]


def _check_pdfium_page_annotations(
    doc: pdfium.PdfDocument,
    page: pdfium.PdfPage,
    page_num: int,
    *,
    allow_safe_links: bool,
) -> list[FieldIssue]:
    """Inspect all PDFium annotations and link actions on ``page``."""
    issues: list[FieldIssue] = []
    annot_count = int(pdfium_c.FPDFPage_GetAnnotCount(page.raw))
    if annot_count <= 0:
        return issues
    if not allow_safe_links:
        issues.append(
            FieldIssue(
                "unsafe_pdf_content",
                "0 PDF annotations",
                f"page {page_num}: {annot_count} annotations",
                f"страница {page_num} содержит аннотации ({annot_count}) — публикация заблокирована",
            ),
        )
        return issues

    for idx in range(annot_count):
        annot = pdfium_c.FPDFPage_GetAnnot(page.raw, idx)
        try:
            subtype = int(pdfium_c.FPDFAnnot_GetSubtype(annot))
            if subtype != _FPDF_ANNOT_LINK:
                issues.append(
                    FieldIssue(
                        "unsafe_pdf_content",
                        "only safe Link annotations",
                        f"page {page_num} subtype={subtype}",
                        f"страница {page_num} содержит запрещённый тип аннотации ({subtype})",
                    ),
                )
                return issues
            link = pdfium_c.FPDFAnnot_GetLink(annot)
            action = pdfium_c.FPDFLink_GetAction(link) if link else None
            if action:
                action_type = int(pdfium_c.FPDFAction_GetType(action))
                if action_type == _PDFACTION_URI:
                    uri_len = int(pdfium_c.FPDFAction_GetURIPath(doc.raw, action, None, 0))
                    uri = ""
                    if uri_len > 0:
                        buf = ctypes.create_string_buffer(uri_len)
                        pdfium_c.FPDFAction_GetURIPath(doc.raw, action, buf, uri_len)
                        uri = buf.value.decode("utf-8", errors="replace").strip()
                    if not uri.casefold().startswith(_SAFE_URI_PREFIXES):
                        issues.append(
                            FieldIssue(
                                "unsafe_pdf_content",
                                "http/https/mailto URI",
                                f"page {page_num}: {uri[:80]!r}",
                                f"страница {page_num} содержит небезопасную URI-ссылку ({uri[:60]!r})",
                            ),
                        )
                        return issues
                elif action_type != _PDFACTION_GOTO:
                    issues.append(
                        FieldIssue(
                            "unsafe_pdf_content",
                            "GoTo or safe URI action",
                            f"page {page_num} action_type={action_type}",
                            f"страница {page_num} содержит запрещённое действие ссылки (type={action_type})",
                        ),
                    )
                    return issues
        finally:
            pdfium_c.FPDFPage_CloseAnnot(annot)
    return issues


def _open_pdf_pages_from_bytes(
    payload: bytes,
    *,
    max_bytes: int | None,
    min_pages: int,
    max_pages: int | None = None,
    extract_all_pages: bool = False,
    allow_safe_links: bool = False,
) -> tuple[list[str], list[set[int]], list[FieldIssue]]:
    """Parse PDF via pypdfium2, check ALL pages, annotations, and active PDF structures."""
    issues: list[FieldIssue] = []
    if not payload:
        issues.append(FieldIssue("pdf_parse_error", "> 0 bytes", "0 bytes", "пустой PDF-файл"))
        return [], [], issues
    if max_bytes is not None and len(payload) > max_bytes:
        issues.append(
            FieldIssue(
                "oversize_pdf",
                f"<= {max_bytes}",
                str(len(payload)),
                f"размер {len(payload)} байт превышает лимит {max_bytes}",
            ),
        )
        return [], [], issues
    if not payload.startswith(PDF_MAGIC_PREFIX):
        issues.append(FieldIssue("pdf_parse_error", "%PDF", repr(payload[:8]), "нет сигнатуры %PDF"))
        return [], [], issues

    active_issues = _scan_pdf_structure_for_active_content(payload)
    if active_issues:
        return [], [], active_issues

    doc: pdfium.PdfDocument | None = None
    try:
        doc = pdfium.PdfDocument(payload)
        page_count = len(doc)
        if page_count < min_pages:
            issues.append(
                FieldIssue(
                    "pdf_parse_error",
                    f">= {min_pages} pages",
                    f"{page_count} pages",
                    f"недостаточно страниц в PDF: {page_count} < {min_pages}",
                ),
            )
            return [], [], issues
        if max_pages is not None and page_count > max_pages:
            issues.append(
                FieldIssue(
                    "passport_structure_error",
                    f"<= {max_pages} pages",
                    f"{page_count} pages",
                    f"слишком много страниц в PDF: {page_count} > {max_pages}",
                ),
            )
            return [], [], issues

        js_count = int(pdfium_c.FPDFDoc_GetJavaScriptActionCount(doc.raw))
        if js_count > 0:
            issues.append(
                FieldIssue(
                    "unsafe_pdf_content",
                    "0 JavaScript actions",
                    f"{js_count} JavaScript actions",
                    f"PDF содержит активный JavaScript ({js_count}) — публикация заблокирована",
                ),
            )
            return [], [], issues

        att_count = int(pdfium_c.FPDFDoc_GetAttachmentCount(doc.raw))
        if att_count > 0:
            issues.append(
                FieldIssue(
                    "unsafe_pdf_content",
                    "0 embedded attachments",
                    f"{att_count} embedded attachments",
                    f"PDF содержит скрытые вложения ({att_count}) — публикация заблокирована",
                ),
            )
            return [], [], issues

        texts: list[str] = []
        page_obj_types: list[set[int]] = []
        for idx in range(page_count):
            page = doc[idx]
            try:
                width, height = page.get_size()
                if width <= 0 or height <= 0:
                    issues.append(
                        FieldIssue(
                            "pdf_parse_error",
                            "width>0, height>0",
                            f"page {idx + 1}: {width}x{height}",
                            f"некорректный размер страницы {idx + 1} PDF",
                        ),
                    )
                    return [], [], issues
                annot_issues = _check_pdfium_page_annotations(
                    doc,
                    page,
                    idx + 1,
                    allow_safe_links=allow_safe_links,
                )
                if annot_issues:
                    return [], [], annot_issues
                if extract_all_pages:
                    obj_types: set[int] = set()
                    obj_count = int(pdfium_c.FPDFPage_CountObjects(page.raw))
                    for obj_i in range(obj_count):
                        obj = pdfium_c.FPDFPage_GetObject(page.raw, obj_i)
                        obj_types.add(int(pdfium_c.FPDFPageObj_GetType(obj)))
                    page_obj_types.append(obj_types)
                    textpage = page.get_textpage()
                    try:
                        texts.append(textpage.get_text_range())
                    finally:
                        textpage.close()
            finally:
                page.close()
        return texts, page_obj_types, issues
    except (pdfium.PdfiumError, OSError, RuntimeError, ValueError) as exc:
        issues.append(
            FieldIssue(
                "pdf_parse_error",
                "valid PDF",
                type(exc).__name__,
                f"ошибка разбора PDF (pypdfium2): {exc}",
            ),
        )
        return [], [], issues
    finally:
        if doc is not None:
            doc.close()


def _normalize_pdf_text(text: str) -> str:
    cleaned = text.replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ")
    return re.sub(r"[ \t]+", " ", cleaned)


def _voltage_matches(expected_volt: str, line: str) -> bool:
    if expected_volt == "24":
        return "24 В" in line and "230 В" not in line and "240 В" not in line
    if expected_volt == "230":
        return ("230 В" in line or "240 В" in line) and "24 В" not in line
    return False


def _compare_passport_text(spec: CanonicalPassportSpec, page1: str, page2: str) -> list[FieldIssue]:
    """Compare extracted passport text on pages 1–2 against ``spec`` (fail-closed)."""
    issues: list[FieldIssue] = []
    p1 = _normalize_pdf_text(page1)
    p2 = _normalize_pdf_text(page2)
    combined = f"{p1}\n{p2}"

    sku_re = re.compile(rf"(?<![A-Za-z0-9\-]){re.escape(spec.sku_code)}(?![A-Za-z0-9\-])", re.I)
    if sku_re.search(p1) is None:
        issues.append(
            FieldIssue(
                "sku_on_cover",
                spec.sku_code,
                "missing",
                f"на 1-й странице паспорта не найден артикул {spec.sku_code}",
            ),
        )

    volt_lines = [m.group(1).strip() for m in _VOLTAGE_LINE_RE.finditer(combined)]
    if not volt_lines:
        issues.append(
            FieldIssue(
                "missing_field",
                f"voltage {spec.voltage} В",
                "missing",
                "не найдено поле «Номинальное напряжение» / «Напряжение питания»",
            ),
        )
    else:
        bad_volts = [line for line in volt_lines if not _voltage_matches(spec.voltage, line)]
        if bad_volts:
            issues.append(
                FieldIssue(
                    "voltage",
                    f"{spec.voltage} В",
                    bad_volts[0],
                    f"напряжение {bad_volts[0]!r} не соответствует канону {spec.voltage} В",
                ),
            )

    if spec.torque_nm is not None:
        torque_match = _TORQUE_RE.search(p2)
        if torque_match is None:
            issues.append(
                FieldIssue(
                    "missing_field",
                    f"{spec.torque_nm} Нм",
                    "missing",
                    "на стр. 2 не найдено поле «Крутящий момент»",
                ),
            )
        else:
            actual_nm = int(torque_match.group(1))
            if actual_nm != spec.torque_nm:
                issues.append(
                    FieldIssue(
                        "torque_nm",
                        f"{spec.torque_nm} Нм",
                        f"{actual_nm} Нм",
                        f"крутящий момент {actual_nm} Нм != канон {spec.torque_nm} Нм",
                    ),
                )

    if spec.damper_area_m2 is not None:
        area_match = _DAMPER_AREA_RE.search(p2)
        if area_match is None:
            issues.append(
                FieldIssue(
                    "missing_field",
                    f"{_format_num(spec.damper_area_m2)} м²",
                    "missing",
                    "на стр. 2 не найдено поле «Площадь обслуживаемой заслонки»",
                ),
            )
        else:
            actual_area = float(area_match.group(1).replace(",", "."))
            if abs(actual_area - spec.damper_area_m2) > 1e-6:
                issues.append(
                    FieldIssue(
                        "damper_area",
                        f"{_format_num(spec.damper_area_m2)} м²",
                        f"{_format_num(actual_area)} м²",
                        (
                            f"площадь заслонки {_format_num(actual_area)} м² != "
                            f"канон {_format_num(spec.damper_area_m2)} м²"
                        ),
                    ),
                )

    if spec.dn is not None:
        dn_match = _DN_RE.search(p2)
        if dn_match is None:
            issues.append(
                FieldIssue("missing_field", f"DN {spec.dn}", "missing", "не найдено поле «Условный проход»"),
            )
        else:
            actual_dn = int(dn_match.group(1))
            if actual_dn != spec.dn:
                issues.append(
                    FieldIssue("dn", f"DN {spec.dn}", f"DN {actual_dn}", f"DN {actual_dn} != канон DN {spec.dn}"),
                )

    if spec.kvs is not None:
        kvs_match = _KVS_RE.search(p2)
        if kvs_match is None:
            issues.append(
                FieldIssue(
                    "missing_field",
                    f"Kvs {_format_num(spec.kvs)}",
                    "missing",
                    "не найдено поле «Пропускная способность Kvs»",
                ),
            )
        else:
            actual_kvs = float(kvs_match.group(1).replace(",", "."))
            if abs(actual_kvs - spec.kvs) > 1e-6:
                issues.append(
                    FieldIssue(
                        "kvs",
                        _format_num(spec.kvs),
                        _format_num(actual_kvs),
                        f"Kvs {_format_num(actual_kvs)} != канон {_format_num(spec.kvs)}",
                    ),
                )

    if spec.ways is not None:
        ways_match = _WAYS_RE.search(p2)
        if ways_match is None:
            issues.append(
                FieldIssue("missing_field", spec.ways, "missing", "не найдено поле «Вид» (2-/3-ходовый)"),
            )
        else:
            actual_ways = ways_match.group(1).casefold()
            if actual_ways != spec.ways.casefold():
                issues.append(
                    FieldIssue("ways", spec.ways, actual_ways, f"вид {actual_ways!r} != канон {spec.ways!r}"),
                )

    rt_matches = [m.group(1).strip() for m in _RUNNING_TIME_LINE_RE.finditer(p2)]
    expected_rt = (
        f"{_format_num(spec.motor_sec)} с / пружина {_format_num(spec.spring_sec)} с"
        if spec.spring_sec is not None
        else f"{_format_num(spec.motor_sec)} с"
    )
    if not rt_matches:
        issues.append(
            FieldIssue(
                "missing_field",
                expected_rt,
                "missing",
                "на стр. 2 не найдено поле «Время поворота»",
            ),
        )
    else:
        for rt_line in rt_matches:
            actual_motor, actual_spring = _parse_running_time_pair(rt_line)
            motor_ok = actual_motor is not None and abs(actual_motor - spec.motor_sec) <= 1e-6
            spring_ok = (spec.spring_sec is None and actual_spring is None) or (
                spec.spring_sec is not None
                and actual_spring is not None
                and abs(actual_spring - spec.spring_sec) <= 1e-6
            )
            if not (motor_ok and spring_ok):
                actual_rt = " ".join(rt_line.split())
                issues.append(
                    FieldIssue(
                        "running_time",
                        expected_rt,
                        actual_rt,
                        f"время поворота {actual_rt!r} != канон {expected_rt!r}",
                    ),
                )
                break

    ip_match = _IP_RE.search(p2)
    if ip_match is None:
        issues.append(
            FieldIssue("missing_field", spec.ip_rating, "missing", "не найдено поле «Степень защиты корпуса»"),
        )
    else:
        actual_ip = ip_match.group(1).upper()
        if actual_ip != spec.ip_rating.upper():
            issues.append(
                FieldIssue(
                    "ip_rating",
                    spec.ip_rating,
                    actual_ip,
                    f"степень защиты {actual_ip} != канон {spec.ip_rating}",
                ),
            )

    power_header = _POWER_HEADER_RE.search(p2)
    expected_power = f"{_format_num(spec.power_work_w)} Вт / {_format_num(spec.power_hold_w)} Вт"
    if power_header is None:
        issues.append(
            FieldIssue("missing_field", expected_power, "missing", "не найдено поле «Потребляемая мощность»"),
        )
    else:
        power_window = p2[power_header.end() : power_header.end() + 500]
        stop_match = _POWER_STOP_RE.search(power_window)
        power_block = power_window[: stop_match.start()] if stop_match is not None else power_window
        actual_work, actual_hold = _parse_power_pair(power_block)
        if actual_work is None or actual_hold is None:
            issues.append(
                FieldIssue(
                    "missing_field",
                    expected_power,
                    " ".join(power_block.split())[:80],
                    "не удалось разобрать оба значения потребляемой мощности (работа / удержание)",
                ),
            )
        elif abs(actual_work - spec.power_work_w) > 1e-6 or abs(actual_hold - spec.power_hold_w) > 1e-6:
            actual_power = f"{_format_num(actual_work)} Вт / {_format_num(actual_hold)} Вт"
            issues.append(
                FieldIssue(
                    "power",
                    expected_power,
                    actual_power,
                    f"мощность {actual_power} != канон {expected_power}",
                ),
            )

    return issues


def _verify_passport_pages_structure(
    spec: CanonicalPassportSpec,
    texts: list[str],
    page_obj_types: list[set[int]],
) -> list[FieldIssue]:
    """Verify ALL pages of a GOST passport to block appended contracts, PII, or second passports."""
    issues: list[FieldIssue] = []
    page_count = len(texts)
    norm_pages = [_normalize_pdf_text(t) for t in texts]

    # Guard page 1-2 text size against decompression-bomb prose before running spec regexes.
    if len(norm_pages[0]) > _PASSPORT_P1_MAX_CHARS:
        issues.append(
            FieldIssue(
                "passport_structure_error",
                f"<= {_PASSPORT_P1_MAX_CHARS} chars on page 1",
                f"{len(norm_pages[0])} chars",
                f"слишком большой текст на 1-й странице паспорта ({len(norm_pages[0])} симв.)",
            ),
        )
    if len(norm_pages[1]) > _PASSPORT_P2_MAX_CHARS:
        issues.append(
            FieldIssue(
                "passport_structure_error",
                f"<= {_PASSPORT_P2_MAX_CHARS} chars on page 2",
                f"{len(norm_pages[1])} chars",
                f"слишком большой текст на 2-й странице паспорта ({len(norm_pages[1])} симв.)",
            ),
        )

    # No page after the cover may repeat a passport cover header (blocks concatenated passports).
    for idx in range(1, page_count):
        if "паспорт изделия" in norm_pages[idx].casefold():
            issues.append(
                FieldIssue(
                    "passport_structure_error",
                    "single passport cover on page 1",
                    f"page {idx + 1} contains 'Паспорт изделия'",
                    f"страница {idx + 1} содержит повторный заголовок «Паспорт изделия»",
                ),
            )

    if page_count == 3:
        issues.append(
            FieldIssue(
                "passport_structure_error",
                "4 pages (GOST passport)",
                "3 pages",
                "нестандартное число страниц паспорта: 3 вместо 4",
            ),
        )
        return issues

    if page_count == 5:
        p5_text = norm_pages[4].strip()
        p5_objs = page_obj_types[4] if len(page_obj_types) > 4 else set()
        forbidden_objs = p5_objs & {_FPDF_PAGEOBJ_TEXT, _FPDF_PAGEOBJ_IMAGE, _FPDF_PAGEOBJ_FORM}
        if p5_text or forbidden_objs:
            issues.append(
                FieldIssue(
                    "passport_structure_error",
                    "empty trailing page 5 or 4 pages",
                    f"page 5: {len(p5_text)} chars, objs={sorted(forbidden_objs)}",
                    "обнаружено содержимое на 5-й странице паспорта — публикация заблокирована",
                ),
            )

    if page_count >= 4:
        p3 = norm_pages[2]
        p3_lower = p3.casefold()
        if not any(marker in p3_lower for marker in _PASSPORT_P3_MARKERS):
            issues.append(
                FieldIssue(
                    "passport_structure_error",
                    "dimensions/wiring schema on page 3",
                    p3[:80].strip() or "(empty)",
                    "на 3-й странице паспорта нет заголовков габаритов/схемы — возможна подмена страницы",
                ),
            )
        elif len(p3) > 1500:
            issues.append(
                FieldIssue(
                    "passport_structure_error",
                    "<= 1500 chars on page 3",
                    f"{len(p3)} chars",
                    f"слишком большой текст на 3-й странице паспорта ({len(p3)} симв.)",
                ),
            )

        p4 = norm_pages[3]
        p4_lower = p4.casefold()
        if (
            "комплектность" not in p4_lower
            or "свидетельство о приёмке" not in p4_lower
            or spec.sku_code.casefold() not in p4_lower
        ):
            issues.append(
                FieldIssue(
                    "passport_structure_error",
                    f"комплектность + свидетельство о приёмке + {spec.sku_code}",
                    p4[:80].strip() or "(empty)",
                    "4-я страница паспорта не соответствует шаблону комплектности/приёмки этого SKU",
                ),
            )
        elif len(p4) > 2500:
            issues.append(
                FieldIssue(
                    "passport_structure_error",
                    "<= 2500 chars on page 4",
                    f"{len(p4)} chars",
                    f"слишком большой текст на 4-й странице паспорта ({len(p4)} симв.)",
                ),
            )

        # If the template uses 'лист i/N' pagination footers, require consistent 1/4..4/4 across all 4 pages.
        p1_footer = _PASSPORT_SHEET_FOOTER_RE.search(norm_pages[0])
        if p1_footer is not None:
            expected_total = int(p1_footer.group(2))
            if expected_total != 4:
                issues.append(
                    FieldIssue(
                        "passport_structure_error",
                        "лист 1/4 .. 4/4",
                        f"лист {p1_footer.group(1)}/{expected_total}",
                        f"некорректный колонтитул числа листов паспорта: {expected_total}",
                    ),
                )
            else:
                for page_num in range(1, 5):
                    m_foot = _PASSPORT_SHEET_FOOTER_RE.search(norm_pages[page_num - 1])
                    if m_foot is None or int(m_foot.group(1)) != page_num or int(m_foot.group(2)) != 4:
                        issues.append(
                            FieldIssue(
                                "passport_structure_error",
                                f"лист {page_num}/4",
                                m_foot.group(0) if m_foot else "missing",
                                f"нарушена нумерация листов на странице {page_num} паспорта",
                            ),
                        )

    return issues


def _check_passport_manifest_pin(
    *,
    rel_key: str,
    raw_rel: str,
    spec: CanonicalPassportSpec,
    sha: str,
    passports_manifest: dict[str, PassportManifestEntry] | None,
) -> FileVerifyResult | None:
    """Require exact ``(rel_path, sha256)`` membership in the git-reviewed passports manifest."""
    if passports_manifest is None:
        return None
    approved = passports_manifest.get(rel_key)
    if approved is None:
        return FileVerifyResult(
            rel_path=rel_key,
            fs_rel_path=raw_rel,
            kind="passport",
            sku_code=spec.sku_code,
            family=spec.family,
            sha256=sha,
            status="error",
            issues=(
                FieldIssue(
                    "unapproved_passport",
                    "approved sha256 in manual_pdf_passports_manifest.json",
                    f"{rel_key} ({sha[:12]})",
                    (
                        f"паспорт {rel_key!r} отсутствует в одобренном манифесте "
                        "— проверьте PDF визуально и обновите manual_pdf_passports_manifest.json"
                    ),
                ),
            ),
        )
    if approved.sha256 != sha:
        return FileVerifyResult(
            rel_path=rel_key,
            fs_rel_path=raw_rel,
            kind="passport",
            sku_code=spec.sku_code,
            family=spec.family,
            sha256=sha,
            status="error",
            issues=(
                FieldIssue(
                    "unapproved_passport",
                    approved.sha256,
                    sha,
                    (
                        f"sha256 паспорта {rel_key!r} изменился ({sha[:12]} != {approved.sha256[:12]}) "
                        "— возможна визуальная подмена; после проверки обновите manual_pdf_passports_manifest.json"
                    ),
                ),
            ),
        )
    return None


def verify_passport_bytes(
    sku_code: str,
    payload: bytes,
    *,
    rel_path: str,
    fs_rel_path: str = "",
    allowlist: dict[str, AllowlistEntry] | None = None,
    passports_manifest: dict[str, PassportManifestEntry] | None = None,
    strict: bool = False,
) -> FileVerifyResult:
    """Verify one GOST product passport PDF payload against canonical ТТХ.

    Args:
        sku_code: SKU code parsed from the passport filename.
        payload: Raw PDF bytes (already read into memory to avoid TOCTOU).
        rel_path: Relative path inside manuals dir (used for allowlist lookup).
        fs_rel_path: Exact filesystem relative path (preserved for staging).
        allowlist: Optional sha256-pinned legacy allowlist mapping.
        strict: When True, ignore allowlist and fail on legacy mismatches too.

    Returns:
        ``FileVerifyResult`` with status ``valid``, ``allowlisted_legacy``, or ``error``.
    """
    rel_key = _nfc(rel_path)
    raw_rel = fs_rel_path or rel_path
    sha = hashlib.sha256(payload).hexdigest()
    spec = canonical_passport_spec(sku_code)
    if spec is None:
        return FileVerifyResult(
            rel_path=rel_key,
            fs_rel_path=raw_rel,
            kind="passport",
            sku_code=sku_code,
            family=None,
            sha256=sha,
            status="error",
            issues=(
                FieldIssue(
                    "unknown_sku_canon",
                    "known catalog SKU",
                    sku_code,
                    f"артикул {sku_code!r} отсутствует в каноне ТТХ ETL — публикация заблокирована",
                ),
            ),
        )

    # Check sha256 against the git-reviewed passports manifest BEFORE invoking PDFium (defeats PDF bombs).
    pin_err = _check_passport_manifest_pin(
        rel_key=rel_key,
        raw_rel=raw_rel,
        spec=spec,
        sha=sha,
        passports_manifest=passports_manifest,
    )
    if pin_err is not None:
        return pin_err

    texts, page_obj_types, struct_issues = _open_pdf_pages_from_bytes(
        payload,
        max_bytes=MAX_PRODUCT_FILE_SIZE_BYTES,
        min_pages=PASSPORT_MIN_PAGES,
        max_pages=PASSPORT_MAX_PAGES,
        extract_all_pages=True,
        allow_safe_links=False,
    )
    if struct_issues:
        return FileVerifyResult(
            rel_path=rel_key,
            fs_rel_path=raw_rel,
            kind="passport",
            sku_code=spec.sku_code,
            family=spec.family,
            sha256=sha,
            status="error",
            issues=tuple(struct_issues),
        )

    all_pages_issues = _verify_passport_pages_structure(spec, texts, page_obj_types)
    if all_pages_issues:
        return FileVerifyResult(
            rel_path=rel_key,
            fs_rel_path=raw_rel,
            kind="passport",
            sku_code=spec.sku_code,
            family=spec.family,
            sha256=sha,
            status="error",
            issues=tuple(all_pages_issues),
        )

    issues = _compare_passport_text(spec, texts[0], texts[1])
    if not issues:
        return FileVerifyResult(
            rel_path=rel_key,
            fs_rel_path=raw_rel,
            kind="passport",
            sku_code=spec.sku_code,
            family=spec.family,
            sha256=sha,
            status="valid",
        )

    if not strict and allowlist:
        entry = allowlist.get(rel_key)
        issue_fields = {issue.field for issue in issues}
        if (
            entry is not None
            and entry.sha256 == sha
            and issue_fields.issubset(ALLOWLISTABLE_FIELDS)
            and issue_fields.issubset(entry.fields)
        ):
            return FileVerifyResult(
                rel_path=rel_key,
                fs_rel_path=raw_rel,
                kind="passport",
                sku_code=spec.sku_code,
                family=spec.family,
                sha256=sha,
                status="allowlisted_legacy",
                issues=tuple(issues),
                allowlist_group=entry.group,
                allowlist_reason=entry.reason,
            )

    return FileVerifyResult(
        rel_path=rel_key,
        fs_rel_path=raw_rel,
        kind="passport",
        sku_code=spec.sku_code,
        family=spec.family,
        sha256=sha,
        status="error",
        issues=tuple(issues),
    )


def verify_manual_bytes(
    payload: bytes,
    *,
    rel_path: str,
    fs_rel_path: str = "",
    instructions_manifest: dict[str, InstructionManifestEntry],
) -> FileVerifyResult:
    """Verify one matched RU/EN instruction manual or BR CAD drawing (fail-closed).

    Every matched manual must pass PDFium structural + JS/attachment checks AND
    match an exact ``(rel_path, sha256)`` entry in the git-reviewed instructions
    manifest.
    """
    rel_key = _nfc(rel_path)
    raw_rel = fs_rel_path or rel_path
    sha = hashlib.sha256(payload).hexdigest()

    # Check sha256 against the git-reviewed manifest BEFORE invoking PDFium (defeats decompression bombs).
    approved = instructions_manifest.get(rel_key)
    if approved is None:
        return FileVerifyResult(
            rel_path=rel_key,
            fs_rel_path=raw_rel,
            kind="manual",
            sku_code=None,
            family=None,
            sha256=sha,
            status="error",
            issues=(
                FieldIssue(
                    "unapproved_manual",
                    "approved sha256 in manual_pdf_instructions_manifest.json",
                    f"{rel_key} ({sha[:12]})",
                    (
                        f"инструкция {rel_key!r} отсутствует в одобренном манифесте "
                        "— проверьте PDF и обновите manual_pdf_instructions_manifest.json"
                    ),
                ),
            ),
        )
    if approved.sha256 != sha:
        return FileVerifyResult(
            rel_path=rel_key,
            fs_rel_path=raw_rel,
            kind="manual",
            sku_code=None,
            family=approved.series,
            sha256=sha,
            status="error",
            issues=(
                FieldIssue(
                    "unapproved_manual",
                    approved.sha256,
                    sha,
                    (
                        f"sha256 инструкции {rel_key!r} изменился ({sha[:12]} != {approved.sha256[:12]}) "
                        "— возможна подмена файла; после проверки обновите манифест"
                    ),
                ),
            ),
        )

    _texts, _objs, issues = _open_pdf_pages_from_bytes(
        payload,
        max_bytes=MAX_PRODUCT_FILE_SIZE_BYTES,
        min_pages=1,
        max_pages=_MANUAL_MAX_PAGES,
        extract_all_pages=False,
        allow_safe_links=False,
    )
    if issues:
        return FileVerifyResult(
            rel_path=rel_key,
            fs_rel_path=raw_rel,
            kind="manual",
            sku_code=None,
            family=approved.series,
            sha256=sha,
            status="error",
            issues=tuple(issues),
        )

    return FileVerifyResult(
        rel_path=rel_key,
        fs_rel_path=raw_rel,
        kind="manual",
        sku_code=None,
        family=approved.series,
        sha256=sha,
        status="valid",
    )


def _parse_manual_slot_key(path: Path) -> tuple[str, Any] | None:
    """Pure-filesystem manual key matching ``manual_pdfs.discover_*`` deduplication."""
    br_parsed = manual_pdfs.parse_br_adapter_manual_stem(path.name)
    if br_parsed is not None:
        return ("br", br_parsed)

    stem = manual_pdfs.normalize_manual_stem(path.name)
    dafu = manual_pdfs.parse_manual_stem(stem)
    if dafu is not None:
        return ("dafu", dafu)
    safu = manual_pdfs.parse_safu_manual_stem(stem)
    if safu is not None:
        return ("safu", safu[0])
    safqu = manual_pdfs.parse_safqu_manual_stem(stem)
    if safqu is not None:
        return ("safqu", safqu[0])
    dafqu = manual_pdfs.parse_dafqu_manual_stem(stem)
    if dafqu is not None:
        return ("dafqu", dafqu)
    damu = manual_pdfs.parse_damu_manual_stem(stem)
    if damu is not None:
        return ("damu", damu)
    damqu = manual_pdfs.parse_damqu_manual_stem(stem)
    if damqu is not None:
        return ("damqu", damqu)
    samu = manual_pdfs.parse_samu_manual_stem(stem)
    if samu is not None:
        return ("samu", samu[0])
    hvd = manual_pdfs.parse_hvd_f_manual_stem(path.name)
    if hvd is not None:
        return ("hvd", hvd)
    hva = manual_pdfs.parse_hva_manual_token(path.name)
    if hva is not None:
        return ("hva", hva)
    return None


def _check_root_for_rogue_pdfs(root: Path) -> list[FileVerifyResult]:
    """Reject any PDF or symlink placed directly in the manuals root directory."""
    issues: list[FileVerifyResult] = []
    for entry in sorted(root.iterdir(), key=lambda p: _nfc(p.name)):
        if entry.name in _IGNORED_FILENAMES or entry.name in MANUAL_SUBDIRS:
            continue
        rel = _nfc(entry.name)
        if entry.is_symlink() and entry.suffix.casefold() == ".pdf":
            issues.append(
                FileVerifyResult(
                    rel_path=rel,
                    fs_rel_path=entry.name,
                    kind="manual",
                    sku_code=None,
                    family=None,
                    sha256="",
                    status="error",
                    issues=(FieldIssue("symlink", "no root symlink", "symlink", "симлинк PDF в корне запрещён"),),
                ),
            )
        elif entry.is_file() and entry.suffix.casefold() == ".pdf":
            issues.append(
                FileVerifyResult(
                    rel_path=rel,
                    fs_rel_path=entry.name,
                    kind="manual",
                    sku_code=None,
                    family=None,
                    sha256="",
                    status="error",
                    issues=(
                        FieldIssue(
                            "unexpected_root_pdf",
                            "RU/ or EN/ or паспорт изделия/",
                            rel,
                            f"PDF в корне каталога ({entry.name!r}) запрещён — перенесите в RU/ или EN/",
                        ),
                    ),
                ),
            )
    return issues


def _prepare_subdirs(target_dir: Path) -> None:
    target_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(target_dir, 0o755)
    for sub in MANUAL_SUBDIRS:
        sub_dir = target_dir / sub
        sub_dir.mkdir(exist_ok=True)
        os.chmod(sub_dir, 0o755)


def _clear_staged_dir(target_dir: Path) -> None:
    """Remove staged files/manifest if batch verification fails (fail-closed)."""
    for sub in MANUAL_SUBDIRS:
        sub_dir = target_dir / sub
        if sub_dir.is_dir():
            shutil.rmtree(sub_dir, ignore_errors=True)
    manifest_file = target_dir / VERIFY_MANIFEST_FILENAME
    manifest_file.unlink(missing_ok=True)


def _stage_one_file(
    stage_dir: Path,
    rel_path: str,
    payload: bytes,
    *,
    mtime_ns: int | None = None,
) -> None:
    """Write a single verified PDF payload into ``stage_dir`` preserving source mtime for incremental rsync."""
    sub, fname = _validate_manifest_rel_path(rel_path)
    dest = stage_dir / sub / fname
    dest.write_bytes(payload)
    os.chmod(dest, 0o644)
    if mtime_ns is not None:
        os.utime(dest, ns=(mtime_ns, mtime_ns))


def _link_one_shadow_file(shadow_dir: Path, rel_path: str, source_path: Path) -> None:
    """Expose a single verified file in ``shadow_dir`` via symlink (0 extra disk space)."""
    sub, fname = _validate_manifest_rel_path(rel_path)
    dest = shadow_dir / sub / fname
    if dest.exists() or dest.is_symlink():
        dest.unlink()
    dest.symlink_to(source_path)


def _write_verify_manifest(report: VerificationReport, stage_dir: Path) -> Path:
    manifest_files = [
        {
            "rel_path": item.rel_path,
            "sha256": item.sha256,
            "kind": item.kind,
            "sku_code": item.sku_code,
        }
        for item in report.publishable_results()
    ]
    manifest_path = stage_dir / VERIFY_MANIFEST_FILENAME
    manifest_path.write_text(
        json.dumps({"schema_version": 1, "files": manifest_files}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.chmod(manifest_path, 0o644)
    return manifest_path


def _verify_passport_subdir(
    root: Path,
    *,
    allowlist: dict[str, AllowlistEntry],
    passports_manifest: dict[str, PassportManifestEntry] | None,
    strict: bool,
    payloads: dict[str, bytes] | None = None,
    stage_dir: Path | None = None,
    shadow_dir: Path | None = None,
) -> list[FileVerifyResult]:
    folder = root / PASSPORT_SUBDIR
    if not folder.exists() and not folder.is_symlink():
        return []
    if folder.is_symlink():
        return [
            FileVerifyResult(
                rel_path=_nfc(PASSPORT_SUBDIR),
                kind="passport",
                sku_code=None,
                family=None,
                sha256="",
                status="error",
                issues=(FieldIssue("symlink", "directory", "symlink", "папка паспортов является симлинком"),),
            ),
        ]

    results: list[FileVerifyResult] = []
    seen_codes: dict[str, str] = {}

    for entry in sorted(folder.rglob("*"), key=lambda p: _nfc(p.relative_to(root).as_posix())):
        raw_rel = entry.relative_to(root).as_posix()
        rel = _nfc(raw_rel)
        if entry.name in _IGNORED_FILENAMES:
            continue
        if entry.is_symlink():
            results.append(
                FileVerifyResult(
                    rel_path=rel,
                    fs_rel_path=raw_rel,
                    kind="passport",
                    sku_code=None,
                    family=None,
                    sha256="",
                    status="error",
                    issues=(FieldIssue("symlink", "regular file", "symlink", "симлинки в папке PDF запрещены"),),
                ),
            )
            continue
        if entry.is_dir():
            continue
        if entry.parent != folder:
            results.append(
                FileVerifyResult(
                    rel_path=rel,
                    fs_rel_path=raw_rel,
                    kind="passport",
                    sku_code=None,
                    family=None,
                    sha256="",
                    status="error",
                    issues=(
                        FieldIssue(
                            "unexpected_subdir",
                            f"{PASSPORT_SUBDIR}/<file>.pdf",
                            rel,
                            "файл во вложенной подпапке «паспорт изделия» — публикация заблокирована",
                        ),
                    ),
                ),
            )
            continue
        if entry.suffix == ".PDF" or (entry.suffix.casefold() == ".pdf" and entry.suffix != ".pdf"):
            results.append(
                FileVerifyResult(
                    rel_path=rel,
                    fs_rel_path=raw_rel,
                    kind="passport",
                    sku_code=None,
                    family=None,
                    sha256="",
                    status="error",
                    issues=(
                        FieldIssue(
                            "invalid_extension_case",
                            ".pdf (lowercase)",
                            entry.suffix,
                            f"расширение {entry.suffix!r} не совпадает с glob('*.pdf') на Linux — переименуйте в .pdf",
                        ),
                    ),
                ),
            )
            continue
        if entry.suffix != ".pdf" or entry.name.startswith("."):
            results.append(
                FileVerifyResult(
                    rel_path=rel,
                    fs_rel_path=raw_rel,
                    kind="passport",
                    sku_code=None,
                    family=None,
                    sha256="",
                    status="error",
                    issues=(
                        FieldIssue(
                            "unrecognized_filename",
                            "<SKU> — паспорт (RU).pdf",
                            entry.name,
                            f"посторонний файл в папке паспортов: {entry.name!r}",
                        ),
                    ),
                ),
            )
            continue

        sku_code = parse_passport_sku_code(entry.name)
        if sku_code is None:
            results.append(
                FileVerifyResult(
                    rel_path=rel,
                    fs_rel_path=raw_rel,
                    kind="passport",
                    sku_code=None,
                    family=None,
                    sha256="",
                    status="error",
                    issues=(
                        FieldIssue(
                            "unrecognized_filename",
                            "<SKU> — паспорт (RU).pdf",
                            entry.name,
                            f"нераспознанное имя файла паспорта: {entry.name!r}",
                        ),
                    ),
                ),
            )
            continue

        key = sku_code.casefold()
        if key in seen_codes:
            results.append(
                FileVerifyResult(
                    rel_path=rel,
                    fs_rel_path=raw_rel,
                    kind="passport",
                    sku_code=sku_code,
                    family=None,
                    sha256="",
                    status="error",
                    issues=(
                        FieldIssue(
                            "duplicate_sku",
                            "unique SKU per file",
                            f"{sku_code} (уже есть {seen_codes[key]})",
                            f"дубликат паспорта для артикула {sku_code}",
                        ),
                    ),
                ),
            )
            continue
        seen_codes[key] = entry.name

        payload, mtime_ns, read_issue = _safe_read_limited_with_stat(entry, max_bytes=MAX_PRODUCT_FILE_SIZE_BYTES)
        if read_issue is not None or payload is None:
            results.append(
                FileVerifyResult(
                    rel_path=rel,
                    fs_rel_path=raw_rel,
                    kind="passport",
                    sku_code=sku_code,
                    family=None,
                    sha256="",
                    status="error",
                    issues=(read_issue or FieldIssue("pdf_parse_error", "bytes", "none", "ошибка чтения файла"),),
                ),
            )
            continue

        res = verify_passport_bytes(
            sku_code,
            payload,
            rel_path=rel,
            fs_rel_path=raw_rel,
            allowlist=allowlist,
            passports_manifest=passports_manifest,
            strict=strict,
        )
        results.append(res)
        if res.status in {"valid", "allowlisted_legacy"}:
            if payloads is not None:
                payloads[res.rel_path] = payload
            if stage_dir is not None:
                _stage_one_file(stage_dir, res.rel_path, payload, mtime_ns=mtime_ns)
            if shadow_dir is not None:
                _link_one_shadow_file(shadow_dir, res.rel_path, entry)
    return results


def _verify_manual_lang_subdirs(
    root: Path,
    *,
    instructions_manifest: dict[str, InstructionManifestEntry],
    series_filter: str,
    payloads: dict[str, bytes] | None = None,
    stage_dir: Path | None = None,
    shadow_dir: Path | None = None,
) -> list[FileVerifyResult]:
    results: list[FileVerifyResult] = []
    seen_across_langs: set[tuple[str, Any]] = set()

    for sub in ("RU", "EN"):
        folder = root / sub
        if not folder.exists() and not folder.is_symlink():
            continue
        if folder.is_symlink():
            results.append(
                FileVerifyResult(
                    rel_path=_nfc(sub),
                    fs_rel_path=sub,
                    kind="manual",
                    sku_code=None,
                    family=None,
                    sha256="",
                    status="error",
                    issues=(FieldIssue("symlink", "directory", "symlink", f"папка {sub} является симлинком"),),
                ),
            )
            continue

        seen_in_subdir: dict[tuple[str, Any], str] = {}
        for entry in sorted(folder.rglob("*"), key=lambda p: _nfc(p.relative_to(root).as_posix())):
            raw_rel = entry.relative_to(root).as_posix()
            rel = _nfc(raw_rel)
            if entry.name in _IGNORED_FILENAMES:
                continue
            if entry.is_symlink():
                results.append(
                    FileVerifyResult(
                        rel_path=rel,
                        fs_rel_path=raw_rel,
                        kind="manual",
                        sku_code=None,
                        family=None,
                        sha256="",
                        status="error",
                        issues=(FieldIssue("symlink", "regular file", "symlink", "симлинки в папке PDF запрещены"),),
                    ),
                )
                continue
            if entry.is_dir():
                continue
            if entry.parent != folder:
                if entry.suffix.casefold() == ".pdf":
                    results.append(
                        FileVerifyResult(
                            rel_path=rel,
                            fs_rel_path=raw_rel,
                            kind="manual",
                            sku_code=None,
                            family=None,
                            sha256="",
                            status="error",
                            issues=(
                                FieldIssue(
                                    "unexpected_subdir",
                                    f"{sub}/<file>.pdf",
                                    rel,
                                    f"PDF во вложенной подпапке {sub}/ запрещён (расхождение с non-recursive attach)",
                                ),
                            ),
                        ),
                    )
                continue
            if entry.suffix.casefold() != ".pdf":
                continue

            slot = _parse_manual_slot_key(entry)
            if slot is None:
                # Unmatched reference PDF (catalog, price list, etc.): never staged or published.
                results.append(
                    FileVerifyResult(
                        rel_path=rel,
                        fs_rel_path=raw_rel,
                        kind="reference",
                        sku_code=None,
                        family=None,
                        sha256="",
                        status="valid",
                    ),
                )
                continue

            if slot in seen_in_subdir:
                results.append(
                    FileVerifyResult(
                        rel_path=rel,
                        fs_rel_path=raw_rel,
                        kind="manual",
                        sku_code=None,
                        family=slot[0],
                        sha256="",
                        status="error",
                        issues=(
                            FieldIssue(
                                "duplicate_manual",
                                "unique manual per key in folder",
                                f"{entry.name} (дубль {seen_in_subdir[slot]})",
                                f"две инструкции на один слот {slot[0]} в {sub}/ — неоднозначность публикации",
                            ),
                        ),
                    ),
                )
                continue
            seen_in_subdir[slot] = entry.name

            if slot in seen_across_langs:
                # EN translation shadowed by RU — never staged or published.
                results.append(
                    FileVerifyResult(
                        rel_path=rel,
                        fs_rel_path=raw_rel,
                        kind="reference",
                        sku_code=None,
                        family=slot[0],
                        sha256="",
                        status="valid",
                    ),
                )
                continue
            seen_across_langs.add(slot)

            if series_filter != "all" and slot[0] != series_filter:
                continue

            payload, mtime_ns, read_issue = _safe_read_limited_with_stat(entry, max_bytes=MAX_PRODUCT_FILE_SIZE_BYTES)
            if read_issue is not None or payload is None:
                results.append(
                    FileVerifyResult(
                        rel_path=rel,
                        fs_rel_path=raw_rel,
                        kind="manual",
                        sku_code=None,
                        family=slot[0],
                        sha256="",
                        status="error",
                        issues=(read_issue or FieldIssue("pdf_parse_error", "bytes", "none", "ошибка чтения файла"),),
                    ),
                )
                continue

            res = verify_manual_bytes(
                payload,
                rel_path=rel,
                fs_rel_path=raw_rel,
                instructions_manifest=instructions_manifest,
            )
            results.append(res)
            if res.status == "valid":
                if payloads is not None:
                    payloads[res.rel_path] = payload
                if stage_dir is not None:
                    _stage_one_file(stage_dir, res.rel_path, payload, mtime_ns=mtime_ns)
                if shadow_dir is not None:
                    _link_one_shadow_file(shadow_dir, res.rel_path, entry)
    return results


def _raw_h81_catalog_candidate(pdf_path: Path | None) -> Path | None:
    """Return the unresolved candidate path so symlink checks work before ``.resolve()``."""
    if pdf_path is not None:
        return pdf_path
    if h81_catalog_media.CATALOG_PDF_PATH.exists() or h81_catalog_media.CATALOG_PDF_PATH.is_symlink():
        return h81_catalog_media.CATALOG_PDF_PATH
    sibling = (
        Path(__file__).resolve().parents[3]
        / ".."
        / "hoocon"
        / "data"
        / "catalog"
        / "каталог 2026 шаровые - hoocon.pdf"
    )
    if sibling.exists() or sibling.is_symlink():
        return sibling
    return None


def _load_expected_h81_catalog_sha256(manifest_path: Path | None = DEFAULT_INSTRUCTIONS_MANIFEST_PATH) -> str | None:
    """Read the git-reviewed ``h81_catalog_sha256`` pin from ``manual_pdf_instructions_manifest.json``."""
    if manifest_path is None:
        return None
    try:
        raw_data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Cannot load H81 catalog sha256 from {manifest_path}: {exc}") from exc
    pin = str(raw_data.get("h81_catalog_sha256") or "").strip().lower()
    if _SHA256_RE.fullmatch(pin) is None:
        raise ValueError(f"Missing or invalid 'h81_catalog_sha256' in {manifest_path}")
    return pin


def verify_h81_catalog_pdf(
    pdf_path: Path | None = None,
    *,
    stage_copy_path: Path | None = None,
    instructions_manifest_path: Path | None = DEFAULT_INSTRUCTIONS_MANIFEST_PATH,
) -> VerificationReport:
    """Verify the H81 2026 ball-valve catalog PDF used by ``--series h81``.

    Enforces pre-resolve symlink rejection, ``MAX_H81_CATALOG_BYTES`` size cap,
    exact sha256 pinning (before PDFium parsing), full active-content/annotation
    checks, and optionally writes the exact verified bytes to ``stage_copy_path``.
    """
    raw_candidate = _raw_h81_catalog_candidate(pdf_path)
    if raw_candidate is not None and raw_candidate.is_symlink():
        return VerificationReport(
            manuals_dir=str(raw_candidate.parent),
            strict=True,
            allowlist_path=None,
            results=(
                FileVerifyResult(
                    rel_path=_nfc(raw_candidate.name),
                    kind="manual",
                    sku_code=None,
                    family="h81",
                    sha256="",
                    status="error",
                    issues=(FieldIssue("symlink", "regular file", "symlink", "каталог H81 не может быть симлинком"),),
                ),
            ),
        )

    catalog_pdf = h81_catalog_media.find_h81_catalog_pdf(pdf_path=pdf_path)
    if catalog_pdf is None:
        return VerificationReport(
            manuals_dir=str(pdf_path or "h81-catalog"),
            strict=True,
            allowlist_path=None,
            results=(
                FileVerifyResult(
                    rel_path="h81-catalog.pdf",
                    kind="manual",
                    sku_code=None,
                    family="h81",
                    sha256="",
                    status="error",
                    issues=(FieldIssue("missing_file", "H81 catalog PDF", "missing", "каталог H81 не найден"),),
                ),
            ),
        )
    rel = _nfc(catalog_pdf.name)
    payload, read_issue = _safe_read_limited(catalog_pdf, max_bytes=MAX_H81_CATALOG_BYTES)
    if read_issue is not None or payload is None:
        return VerificationReport(
            manuals_dir=str(catalog_pdf.parent),
            strict=True,
            allowlist_path=None,
            results=(
                FileVerifyResult(
                    rel_path=rel,
                    kind="manual",
                    sku_code=None,
                    family="h81",
                    sha256="",
                    status="error",
                    issues=(read_issue or FieldIssue("pdf_parse_error", "bytes", "none", "ошибка чтения"),),
                ),
            ),
        )

    sha = hashlib.sha256(payload).hexdigest()
    expected_sha = _load_expected_h81_catalog_sha256(instructions_manifest_path)
    if expected_sha is not None and sha != expected_sha:
        issues = [
            FieldIssue(
                "unapproved_manual",
                expected_sha,
                sha,
                (
                    f"sha256 каталога H81 ({sha[:12]}) != одобренный ({expected_sha[:12]}) "
                    "— проверьте PDF и обновите h81_catalog_sha256 в manual_pdf_instructions_manifest.json"
                ),
            ),
        ]
    else:
        _texts, _objs, issues = _open_pdf_pages_from_bytes(
            payload,
            max_bytes=MAX_H81_CATALOG_BYTES,
            min_pages=25,
            extract_all_pages=False,
            allow_safe_links=True,
        )
    if not issues and stage_copy_path is not None:
        stage_copy_path.parent.mkdir(parents=True, exist_ok=True)
        stage_copy_path.write_bytes(payload)
        os.chmod(stage_copy_path, 0o600)

    return VerificationReport(
        manuals_dir=str(catalog_pdf.parent),
        strict=True,
        allowlist_path=None,
        results=(
            FileVerifyResult(
                rel_path=rel,
                kind="manual",
                sku_code=None,
                family="h81",
                sha256=sha,
                status="valid" if not issues else "error",
                issues=tuple(issues),
            ),
        ),
    )


def _run_directory_verification(
    manuals_dir: Path,
    *,
    allowlist_path: Path | None,
    instructions_manifest_path: Path | None,
    passports_manifest_path: Path | None,
    strict: bool,
    series: str,
    collect_payloads: bool = False,
    stage_dir: Path | None = None,
    shadow_dir: Path | None = None,
) -> tuple[VerificationReport, dict[str, bytes]]:
    if series not in VALID_SERIES_CHOICES:
        raise ValueError(f"Unsupported series {series!r}; expected one of {VALID_SERIES_CHOICES}")
    if series == "h81":
        if stage_dir is not None or shadow_dir is not None:
            raise ValueError("--stage-dir / shadow_dir is not supported for --series h81")
        return verify_h81_catalog_pdf(instructions_manifest_path=instructions_manifest_path), {}
    if not manuals_dir.is_dir():
        raise ValueError(f"Manuals directory not found: {manuals_dir}")
    root = manuals_dir.resolve()

    effective_allowlist_path: Path | None = None if strict else allowlist_path
    allowlist = load_allowlist(effective_allowlist_path) if effective_allowlist_path is not None else {}
    instructions_manifest = (
        load_instructions_manifest(instructions_manifest_path) if instructions_manifest_path is not None else {}
    )
    passports_manifest = (
        load_passports_manifest(passports_manifest_path) if passports_manifest_path is not None else None
    )

    if stage_dir is not None:
        _prepare_subdirs(stage_dir)
    if shadow_dir is not None:
        _prepare_subdirs(shadow_dir)

    results: list[FileVerifyResult] = []
    payloads: dict[str, bytes] | None = {} if collect_payloads else None
    check_manuals = series != "passport"
    check_passports = series in {"all", "passport"}

    if check_manuals:
        results.extend(_check_root_for_rogue_pdfs(root))
        results.extend(
            _verify_manual_lang_subdirs(
                root,
                instructions_manifest=instructions_manifest,
                series_filter=series,
                payloads=payloads,
                stage_dir=stage_dir,
                shadow_dir=shadow_dir,
            ),
        )

    if check_passports:
        results.extend(
            _verify_passport_subdir(
                root,
                allowlist=allowlist,
                passports_manifest=passports_manifest,
                strict=strict,
                payloads=payloads,
                stage_dir=stage_dir,
                shadow_dir=shadow_dir,
            ),
        )

    used_allowlist = {r.rel_path for r in results if r.status == "allowlisted_legacy"}
    stale = tuple(sorted(key for key in allowlist if key not in used_allowlist)) if check_passports else ()

    report = VerificationReport(
        manuals_dir=str(root),
        strict=strict,
        allowlist_path=str(effective_allowlist_path) if effective_allowlist_path is not None else None,
        results=tuple(results),
        stale_allowlist=stale,
    )

    if stage_dir is not None:
        if report.ok:
            _write_verify_manifest(report, stage_dir)
        else:
            _clear_staged_dir(stage_dir)
    if shadow_dir is not None and not report.ok:
        _clear_staged_dir(shadow_dir)

    return report, (payloads if payloads is not None else {})


def verify_manuals_directory_with_payloads(
    manuals_dir: Path,
    *,
    allowlist_path: Path | None = DEFAULT_ALLOWLIST_PATH,
    instructions_manifest_path: Path | None = DEFAULT_INSTRUCTIONS_MANIFEST_PATH,
    passports_manifest_path: Path | None = DEFAULT_PASSPORTS_MANIFEST_PATH,
    strict: bool = False,
    series: str = "all",
) -> tuple[VerificationReport, dict[str, bytes]]:
    """Verify ``manuals_dir`` and return both the report and exact verified bytes."""
    return _run_directory_verification(
        manuals_dir,
        allowlist_path=allowlist_path,
        instructions_manifest_path=instructions_manifest_path,
        passports_manifest_path=passports_manifest_path,
        strict=strict,
        series=series,
        collect_payloads=True,
    )


def verify_manuals_directory(
    manuals_dir: Path,
    *,
    allowlist_path: Path | None = DEFAULT_ALLOWLIST_PATH,
    instructions_manifest_path: Path | None = DEFAULT_INSTRUCTIONS_MANIFEST_PATH,
    passports_manifest_path: Path | None = DEFAULT_PASSPORTS_MANIFEST_PATH,
    strict: bool = False,
    series: str = "all",
    stage_dir: Path | None = None,
    shadow_dir: Path | None = None,
) -> VerificationReport:
    """Stream-verify all PDFs under ``manuals_dir`` (one PDF in RAM at a time).

    When ``stage_dir`` is provided and verification passes, verified PDFs are
    materialized with preserved mtimes alongside ``.verify-manifest.json``.
    When ``shadow_dir`` is provided and verification passes, verified PDFs are
    exposed via 0-byte symlinks so attach sees only the verified set.
    """
    report, _payloads = _run_directory_verification(
        manuals_dir,
        allowlist_path=allowlist_path,
        instructions_manifest_path=instructions_manifest_path,
        passports_manifest_path=passports_manifest_path,
        strict=strict,
        series=series,
        collect_payloads=False,
        stage_dir=stage_dir,
        shadow_dir=shadow_dir,
    )
    return report


def _validate_manifest_rel_path(raw: str) -> tuple[str, str]:
    """Validate a manifest relative path stays inside ``RU/``, ``EN/``, or ``паспорт изделия/``."""
    rel = _nfc(raw.strip())
    if not rel or rel.startswith("/") or "\\" in rel:
        raise ValueError(f"Invalid manifest rel_path: {raw!r}")
    parts = rel.split("/")
    if len(parts) != 2 or parts[0] not in MANUAL_SUBDIRS or parts[1] in {"", ".", ".."}:
        raise ValueError(f"Manifest rel_path must be '<subdir>/<filename>.pdf': {raw!r}")
    return parts[0], parts[1]


def stage_verified_files(
    report: VerificationReport,
    payloads: dict[str, bytes],
    stage_dir: Path,
    *,
    write_manifest: bool = True,
) -> Path:
    """Materialize verified in-memory bytes and ``.verify-manifest.json`` into ``stage_dir``.

    Sets explicit ``0o755`` directory and ``0o644`` file modes so ``rsync -rptz``
    works identically on macOS openrsync and GNU rsync without ``--chmod``.
    """
    if not report.ok:
        raise PdfVerificationError(report)

    stage_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(stage_dir, 0o755)
    for sub in MANUAL_SUBDIRS:
        sub_dir = stage_dir / sub
        sub_dir.mkdir(exist_ok=True)
        os.chmod(sub_dir, 0o755)

    manifest_files: list[dict[str, Any]] = []
    for item in report.publishable_results():
        sub, fname = _validate_manifest_rel_path(item.rel_path)
        data = payloads.get(item.rel_path)
        if data is None:
            raise ValueError(f"Missing in-memory verified payload for {item.rel_path!r}")
        if hashlib.sha256(data).hexdigest() != item.sha256:
            raise ValueError(f"Payload sha256 mismatch while staging {item.rel_path!r}")
        dest = stage_dir / sub / fname
        dest.write_bytes(data)
        os.chmod(dest, 0o644)
        manifest_files.append(
            {
                "rel_path": item.rel_path,
                "sha256": item.sha256,
                "kind": item.kind,
                "sku_code": item.sku_code,
            },
        )

    manifest_path = stage_dir / VERIFY_MANIFEST_FILENAME
    if write_manifest:
        manifest_doc = {
            "schema_version": 1,
            "files": manifest_files,
        }
        manifest_path.write_text(
            json.dumps(manifest_doc, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.chmod(manifest_path, 0o644)
    return manifest_path


def verify_manuals_from_manifest(
    manuals_dir: Path,
    manifest_path: Path,
    *,
    allowlist_path: Path | None = DEFAULT_ALLOWLIST_PATH,
    instructions_manifest_path: Path | None = DEFAULT_INSTRUCTIONS_MANIFEST_PATH,
    passports_manifest_path: Path | None = DEFAULT_PASSPORTS_MANIFEST_PATH,
    strict: bool = False,
    series: str = "all",
    shadow_dir: Path | None = None,
    collect_payloads: bool = True,
) -> tuple[VerificationReport, dict[str, bytes]]:
    """Verify ONLY the files listed in a sync manifest against sha256 AND server-side canon.

    Prevents stale files or aborted rsync ``.~tmp~`` remnants in a non-pruned
    VPS mirror from blocking publication while NEVER blindly trusting the
    client manifest (every byte is re-verified server-side).

    When ``shadow_dir`` is provided and ``collect_payloads=False``, streams one
    PDF at a time (~25 MB peak RAM) and exposes verified files via 0-byte
    symlinks inside ``shadow_dir``.
    """
    if series not in VALID_SERIES_CHOICES:
        raise ValueError(f"Unsupported series {series!r}; expected one of {VALID_SERIES_CHOICES}")
    if series == "h81":
        if shadow_dir is not None:
            raise ValueError("shadow_dir is not supported for --series h81")
        return verify_h81_catalog_pdf(instructions_manifest_path=instructions_manifest_path), {}
    if not manuals_dir.is_dir():
        raise ValueError(f"Manuals directory not found: {manuals_dir}")
    root = manuals_dir.resolve()

    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Cannot load verify manifest {manifest_path}: {type(exc).__name__}: {exc}") from exc
    if not isinstance(raw, dict) or not isinstance(raw.get("files"), list) or not raw["files"]:
        raise ValueError(f"Invalid or empty verify manifest: {manifest_path}")

    effective_allowlist_path: Path | None = None if strict else allowlist_path
    allowlist = load_allowlist(effective_allowlist_path) if effective_allowlist_path is not None else {}
    instructions_manifest = (
        load_instructions_manifest(instructions_manifest_path) if instructions_manifest_path is not None else {}
    )
    passports_manifest = (
        load_passports_manifest(passports_manifest_path) if passports_manifest_path is not None else None
    )

    if shadow_dir is not None:
        _prepare_subdirs(shadow_dir)

    results: list[FileVerifyResult] = []
    payloads: dict[str, bytes] = {}
    seen_paths: set[str] = set()
    seen_skus: set[str] = set()
    seen_manual_slots: set[tuple[str, Any]] = set()
    check_manuals = series != "passport"
    check_passports = series in {"all", "passport"}

    for idx, entry in enumerate(raw["files"]):
        if not isinstance(entry, dict):
            raise ValueError(f"Invalid manifest entry #{idx}: expected object")
        rel_raw = str(entry.get("rel_path") or "")
        expected_sha = str(entry.get("sha256") or "").strip().lower()
        kind_raw = str(entry.get("kind") or "").strip()
        if _SHA256_RE.fullmatch(expected_sha) is None:
            raise ValueError(f"Invalid sha256 in manifest entry #{idx}: {expected_sha!r}")
        if kind_raw not in {"passport", "manual"}:
            raise ValueError(f"Invalid kind in manifest entry #{idx}: {kind_raw!r}")
        sub, fname = _validate_manifest_rel_path(rel_raw)
        rel = _nfc(f"{sub}/{fname}")
        if rel in seen_paths:
            raise ValueError(f"Duplicate rel_path in manifest: {rel!r}")
        seen_paths.add(rel)

        if kind_raw == "passport" and not check_passports:
            continue
        if kind_raw == "manual" and not check_manuals:
            continue

        sub_dir = root / sub
        if sub_dir.is_symlink():
            results.append(
                FileVerifyResult(
                    rel_path=rel,
                    kind=kind_raw,
                    sku_code=None,
                    family=None,
                    sha256="",
                    status="error",
                    issues=(FieldIssue("symlink", "directory", "symlink", f"папка {sub} является симлинком"),),
                ),
            )
            continue

        file_path = sub_dir / fname
        payload, read_issue = _safe_read_limited(file_path, max_bytes=MAX_PRODUCT_FILE_SIZE_BYTES)
        if read_issue is not None or payload is None:
            results.append(
                FileVerifyResult(
                    rel_path=rel,
                    kind=kind_raw,
                    sku_code=None,
                    family=None,
                    sha256="",
                    status="error",
                    issues=(read_issue or FieldIssue("pdf_parse_error", "bytes", "none", "ошибка чтения файла"),),
                ),
            )
            continue

        actual_sha = hashlib.sha256(payload).hexdigest()
        if actual_sha != expected_sha:
            results.append(
                FileVerifyResult(
                    rel_path=rel,
                    kind=kind_raw,
                    sku_code=None,
                    family=None,
                    sha256=actual_sha,
                    status="error",
                    issues=(
                        FieldIssue(
                            "manifest_sha256_mismatch",
                            expected_sha,
                            actual_sha,
                            f"sha256 файла на сервере ({actual_sha[:12]}) != манифест ({expected_sha[:12]})",
                        ),
                    ),
                ),
            )
            continue

        if kind_raw == "passport":
            if sub != PASSPORT_SUBDIR or not fname.endswith(".pdf"):
                results.append(
                    FileVerifyResult(
                        rel_path=rel,
                        kind="passport",
                        sku_code=None,
                        family=None,
                        sha256=actual_sha,
                        status="error",
                        issues=(
                            FieldIssue("unrecognized_filename", f"{PASSPORT_SUBDIR}/*.pdf", rel, "неверный путь"),
                        ),
                    ),
                )
                continue
            sku_code = parse_passport_sku_code(fname)
            if sku_code is None:
                results.append(
                    FileVerifyResult(
                        rel_path=rel,
                        kind="passport",
                        sku_code=None,
                        family=None,
                        sha256=actual_sha,
                        status="error",
                        issues=(FieldIssue("unrecognized_filename", "<SKU> — паспорт (RU).pdf", fname, "плохое имя"),),
                    ),
                )
                continue
            if sku_code.casefold() in seen_skus:
                results.append(
                    FileVerifyResult(
                        rel_path=rel,
                        kind="passport",
                        sku_code=sku_code,
                        family=None,
                        sha256=actual_sha,
                        status="error",
                        issues=(FieldIssue("duplicate_sku", "unique SKU", sku_code, f"дубликат SKU {sku_code}"),),
                    ),
                )
                continue
            seen_skus.add(sku_code.casefold())
            res = verify_passport_bytes(
                sku_code,
                payload,
                rel_path=rel,
                allowlist=allowlist,
                passports_manifest=passports_manifest,
                strict=strict,
            )
            results.append(res)
            if res.status in {"valid", "allowlisted_legacy"}:
                if collect_payloads:
                    payloads[res.rel_path] = payload
                if shadow_dir is not None:
                    _link_one_shadow_file(shadow_dir, res.rel_path, file_path)
        else:
            if sub not in {"RU", "EN"}:
                results.append(
                    FileVerifyResult(
                        rel_path=rel,
                        kind="manual",
                        sku_code=None,
                        family=None,
                        sha256=actual_sha,
                        status="error",
                        issues=(FieldIssue("unrecognized_filename", "RU/*.pdf or EN/*.pdf", rel, "неверный путь"),),
                    ),
                )
                continue
            slot = _parse_manual_slot_key(file_path)
            if slot is None:
                results.append(
                    FileVerifyResult(
                        rel_path=rel,
                        kind="manual",
                        sku_code=None,
                        family=None,
                        sha256=actual_sha,
                        status="error",
                        issues=(
                            FieldIssue("unrecognized_filename", "known manual stem", fname, "неизвестный мануал"),
                        ),
                    ),
                )
                continue
            if slot in seen_manual_slots:
                results.append(
                    FileVerifyResult(
                        rel_path=rel,
                        kind="manual",
                        sku_code=None,
                        family=slot[0],
                        sha256=actual_sha,
                        status="error",
                        issues=(FieldIssue("duplicate_manual", "unique manual key", fname, "дубль ключа мануала"),),
                    ),
                )
                continue
            seen_manual_slots.add(slot)
            if series != "all" and slot[0] != series:
                continue
            res = verify_manual_bytes(
                payload,
                rel_path=rel,
                instructions_manifest=instructions_manifest,
            )
            results.append(res)
            if res.status == "valid":
                if collect_payloads:
                    payloads[res.rel_path] = payload
                if shadow_dir is not None:
                    _link_one_shadow_file(shadow_dir, res.rel_path, file_path)

    report = VerificationReport(
        manuals_dir=str(root),
        strict=strict,
        allowlist_path=str(effective_allowlist_path) if effective_allowlist_path is not None else None,
        results=tuple(results),
    )
    if shadow_dir is not None and not report.ok:
        _clear_staged_dir(shadow_dir)
    return report, payloads

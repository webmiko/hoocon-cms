"""Filesystem locations for the local passport generator.

The generator scripts are versioned, while large manuals and image assets stay in
the local ``_manuals-ru``/Yandex.Disk trees. Override locations with environment
variables when they differ from the repository checkout layout.
"""

from __future__ import annotations

import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def manuals_ru_root() -> Path:
    """Return the local ``_manuals-ru`` worktree root."""
    raw = os.environ.get("HOOCON_MANUALS_RU_DIR")
    if raw:
        return Path(raw).expanduser().resolve()
    return (REPO_ROOT / "_manuals-ru").resolve()


def media_webp_root() -> Path:
    """Return the optional studio WebP source directory used to refresh image assets."""
    raw = os.environ.get("HOOCON_MEDIA_WEBP_DIR")
    if raw:
        return Path(raw).expanduser().resolve()
    return (Path.home() / "Yandex.Disk.localized" / "фото для сайта" / "media-webp").resolve()


def instruction_pdf_root() -> Path:
    """Return the local instruction-PDF root containing RU/EN/паспорт изделия."""
    raw = os.environ.get("HOOCON_INSTRUCTION_PDF_DIR")
    if raw:
        return Path(raw).expanduser().resolve()
    return (REPO_ROOT / "_инструкции-pdf").resolve()

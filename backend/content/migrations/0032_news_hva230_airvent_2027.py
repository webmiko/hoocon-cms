"""Publish the AIRVent 2027 online-defense news for HVA230-5UQ."""

from __future__ import annotations

from pathlib import Path

from django.core.files.base import ContentFile
from django.db import migrations
from django.utils import timezone

_FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
_SLUG = "hva230-5uq-airvent-2027"
_TITLE = "Hoocon выходит на онлайн-защиту AIRVent 2027 с приводом HVA230-5UQ"
_BODY = _FIXTURES / "news_hva230_5uq_airvent_2027.html"
_COVER = _FIXTURES / "news_hva_5uq_airvent_2027_cover.webp"


def _publish(apps, schema_editor) -> None:  # noqa: ANN001, ARG001
    """Upsert the news, attach the cover, and file it under «Мероприятия»."""
    News = apps.get_model("content", "News")
    NewsCategory = apps.get_model("content", "NewsCategory")
    if not _BODY.is_file():
        return

    now = timezone.now()
    news, _created = News.objects.update_or_create(
        slug=_SLUG,
        defaults={
            "title": _TITLE,
            "body": _BODY.read_text(encoding="utf-8").strip(),
            "is_published": True,
        },
    )
    if news.published_at is None:
        news.published_at = now
        news.save(update_fields=["published_at", "updated_at"])

    if _COVER.is_file():
        news.cover.save(
            _COVER.name,
            ContentFile(_COVER.read_bytes()),
            save=True,
        )

    category = NewsCategory.objects.filter(slug="meropriyatiya").first()
    if category is not None and news.category_id != category.pk:
        news.category = category
        news.save(update_fields=["category", "updated_at"])


class Migration(migrations.Migration):
    dependencies = [
        ("content", "0031_article_running_time_deduped"),
    ]

    operations = [
        migrations.RunPython(_publish, migrations.RunPython.noop),
    ]

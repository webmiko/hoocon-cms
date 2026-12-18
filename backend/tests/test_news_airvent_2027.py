"""AIRVent 2027 participation news names stand C8091."""

from __future__ import annotations

from types import ModuleType

import pytest

_STAND = "стенд&nbsp;C8091"
_PLACEHOLDER = "опубликуем позже"


def _migration() -> ModuleType:
    import importlib

    return importlib.import_module("content.migrations.0033_news_airvent_2027_stand")


def test_airvent_2027_seed_matches_migration_body() -> None:
    """Seed and the data migration publish the same stand text."""
    from content.management.commands.seed_site_content import NEWS_AIRVENT_2027_BODY

    body = _migration()._BODY
    assert NEWS_AIRVENT_2027_BODY == body
    assert _STAND in body
    assert "павильон&nbsp;3" in body
    assert "зал&nbsp;15" in body
    assert _PLACEHOLDER not in body


@pytest.mark.django_db
def test_airvent_2027_migration_replaces_placeholder_body() -> None:
    """A news row that still promises the stand later gets stand C8091."""
    from django.apps import apps
    from django.utils import timezone

    from content.models import News

    _set_stand = _migration()._set_stand

    published_at = timezone.now()
    news, _created = News.objects.update_or_create(
        slug="hoocon-airvent-2027",
        defaults={
            "title": "AIRVent 2027: участие Hoocon",
            "body": "<p><strong>Стенд.</strong> Номер опубликуем позже.</p>",
            "is_published": True,
            "published_at": published_at,
        },
    )
    other = News.objects.create(
        title="Другая",
        slug="other-news",
        body="<p>опубликуем позже</p>",
        is_published=True,
    )

    _set_stand(apps, None)

    news.refresh_from_db()
    other.refresh_from_db()
    assert _STAND in news.body
    assert _PLACEHOLDER not in news.body
    assert news.published_at == published_at
    assert other.body == "<p>опубликуем позже</p>"

"""Tests for new-lead stickers (admin) and email notification prep."""

from __future__ import annotations

from pathlib import Path

import pytest
from django.contrib.auth import get_user_model
from django.core import mail
from django.test import Client, override_settings

from leads.models import Lead
from leads.services import (
    build_lead_admin_url,
    build_lead_take_token,
    count_new_leads,
    parse_notify_emails,
    render_lead_notification,
)
from leads.tasks import send_lead_notification

User = get_user_model()

_CSS = Path(__file__).resolve().parents[1] / "static/admin/css/hoocon-unfold-extras.css"


def test_parse_notify_emails_splits_and_strips() -> None:
    """Comma/semicolon lists become clean email addresses."""
    assert parse_notify_emails("a@x.ru, b@y.ru;c@z.ru") == [
        "a@x.ru",
        "b@y.ru",
        "c@z.ru",
    ]
    assert parse_notify_emails("  ") == []


@pytest.mark.django_db
def test_count_new_leads_only_unread_status_new() -> None:
    """Badge counts only status=new with seen_at empty."""
    Lead.objects.create(
        name="A",
        email="a@example.com",
        message="x" * 20,
        status=Lead.LeadStatus.NEW,
    )
    Lead.objects.create(
        name="B",
        email="b@example.com",
        message="y" * 20,
        status=Lead.LeadStatus.IN_PROGRESS,
    )
    seen = Lead.objects.create(
        name="C",
        email="c@example.com",
        message="z" * 20,
        status=Lead.LeadStatus.NEW,
    )
    from django.utils import timezone

    Lead.objects.filter(pk=seen.pk).update(seen_at=timezone.now())
    assert count_new_leads() == 1


@pytest.mark.django_db
def test_opening_lead_marks_seen_and_drops_sticker_count() -> None:
    """GET change form sets seen_at; sticker count becomes 0; status stays new."""
    lead = Lead.objects.create(
        name="Open Me",
        email="open@example.com",
        message="Откройте эту заявку в админке.",
        status=Lead.LeadStatus.NEW,
    )
    assert count_new_leads() == 1
    admin_user = User.objects.create_superuser(
        username="lead-open",
        email="lead-open@example.com",
        password="password12",
    )
    client = Client()
    client.force_login(admin_user)
    response = client.get(f"/admin/leads/lead/{lead.pk}/change/")
    assert response.status_code == 200
    lead.refresh_from_db()
    assert lead.seen_at is not None
    assert lead.status == Lead.LeadStatus.NEW
    assert count_new_leads() == 0


@pytest.mark.django_db
def test_lead_changelist_has_open_button_and_new_badge() -> None:
    """Changelist renders status tag and Открыть button; newest leads first."""
    older_new = Lead.objects.create(
        name="Older New",
        email="older@example.com",
        message="Старая новая заявка.",
        status=Lead.LeadStatus.NEW,
    )
    in_progress = Lead.objects.create(
        name="In Progress",
        email="prog@example.com",
        message="Уже в работе.",
        status=Lead.LeadStatus.IN_PROGRESS,
    )
    newer_new = Lead.objects.create(
        name="Newer New",
        email="newer@example.com",
        message="Свежая новая заявка.",
        status=Lead.LeadStatus.NEW,
    )
    admin_user = User.objects.create_superuser(
        username="lead-list",
        email="lead-list@example.com",
        password="password12",
    )
    client = Client()
    client.force_login(admin_user)
    response = client.get("/admin/leads/lead/")
    assert response.status_code == 200
    html = response.content.decode()
    assert 'class="hoocon-wl__cards"' in html
    assert "Взять в работу" in html
    assert "Открыть" in html
    assert "hoocon-lead-board" in html
    assert "hoocon-lead-view-toggle" in html
    assert "hoocon-admin-leads-board.js" in html
    assert "Очередь" in html
    assert "Канбан" in html
    assert "view=kanban" in html
    # Default board order: status blocks, newest first within each block.
    pos_newer = html.find("Newer New")
    pos_older = html.find("Older New")
    pos_prog = html.find("In Progress")
    assert pos_newer != -1 and pos_older != -1 and pos_prog != -1
    assert pos_newer < pos_older < pos_prog
    assert older_new.pk and newer_new.pk and in_progress.pk

    kanban = client.get("/admin/leads/lead/?view=kanban")
    assert kanban.status_code == 200
    kanban_html = kanban.content.decode()
    assert 'data-hoocon-lead-view="kanban"' in kanban_html
    assert "hoocon-lead-view-toggle" in kanban_html


@override_settings(SITE_URL="https://hoocon.ru")
def test_build_lead_admin_url_is_absolute() -> None:
    """Manager email links use SITE_URL + admin change path."""
    url = build_lead_admin_url(42)
    assert url == "https://hoocon.ru/admin/leads/lead/42/change/"


@pytest.mark.django_db
@override_settings(SITE_URL="https://hoocon.ru")
def test_render_lead_notification_includes_admin_link() -> None:
    """Plain and HTML bodies include absolute Admin URL for the lead."""
    lead = Lead.objects.create(
        name="Petr",
        email="petr@example.com",
        message="Нужен привод для вентиляции.",
        lead_type=Lead.LeadType.RFQ,
    )
    subject, text_body, html_body = render_lead_notification(lead)
    assert "Petr" in subject
    assert "https://hoocon.ru/admin/leads/lead/" in text_body
    assert f"/admin/leads/lead/{lead.pk}/change/" in text_body
    assert "<html" in html_body.lower() or "<p" in html_body.lower()
    assert f"/admin/leads/lead/{lead.pk}/change/" in html_body


@pytest.mark.django_db
def test_send_lead_notification_skips_missing_lead() -> None:
    """Unknown lead_id is a no-op (no mail, no crash)."""
    mail.outbox.clear()
    with override_settings(LEAD_NOTIFY_EMAIL="sales@hoocon.ru"):
        send_lead_notification.apply(args=[9_999_999]).get()
    assert mail.outbox == []


@pytest.mark.django_db
def test_send_lead_notification_skips_without_recipients() -> None:
    """Empty LEAD_NOTIFY_EMAIL skips send."""
    lead = Lead.objects.create(
        name="No Mail",
        email="nomail@example.com",
        message="Заявка без адреса менеджера.",
    )
    mail.outbox.clear()
    with override_settings(LEAD_NOTIFY_EMAIL=""):
        send_lead_notification.apply(args=[lead.pk]).get()
    assert mail.outbox == []


@pytest.mark.django_db
def test_send_lead_notification_retries_on_smtp_error() -> None:
    """SMTP failure hits retry path (eager Celery re-raises after max retries)."""
    from unittest.mock import patch

    lead = Lead.objects.create(
        name="Retry",
        email="retry@example.com",
        message="Проверка retry при SMTP ошибке.",
    )
    with (
        override_settings(
            LEAD_NOTIFY_EMAIL="sales@hoocon.ru",
            DEFAULT_FROM_EMAIL="noreply@hoocon.ru",
        ),
        patch(
            "leads.tasks.EmailMultiAlternatives.send",
            side_effect=OSError("smtp down"),
        ),
        pytest.raises(OSError, match="smtp down"),
    ):
        send_lead_notification.apply(args=[lead.pk]).get()


@pytest.mark.django_db
def test_admin_index_shows_lead_sticker_when_new_exists() -> None:
    """Staff admin chrome includes new-leads sticker with count."""
    Lead.objects.create(
        name="Sticker",
        email="sticker@example.com",
        message="Нужен КП на приводы.",
        status=Lead.LeadStatus.NEW,
    )
    admin_user = User.objects.create_superuser(
        username="lead-sticker",
        email="lead-sticker@example.com",
        password="password12",
    )
    client = Client()
    client.force_login(admin_user)
    response = client.get("/admin/")
    assert response.status_code == 200
    html = response.content.decode()
    assert "hoocon-admin-lead-sticker" in html
    assert "data-hoocon-new-leads-count" in html
    assert "status__exact=new" in html
    assert "seen_at__isempty=1" in html


@pytest.mark.django_db
def test_new_leads_count_endpoint_requires_staff() -> None:
    """JSON count endpoint is staff-only; returns new lead count."""
    Lead.objects.create(
        name="Count",
        email="count@example.com",
        message="Проверка счётчика заявок.",
        status=Lead.LeadStatus.NEW,
    )
    anon = Client()
    assert anon.get("/admin/leads/lead/new-count/").status_code in {302, 403}

    admin_user = User.objects.create_superuser(
        username="lead-count",
        email="lead-count@example.com",
        password="password12",
    )
    client = Client()
    client.force_login(admin_user)
    response = client.get("/admin/leads/lead/new-count/")
    assert response.status_code == 200
    assert response.json() == {"count": 1}


@pytest.mark.django_db
def test_new_lead_creates_crm_inbound_activity() -> None:
    """Verified Lead creates CRM Activity of type note (inbound trail)."""
    from crm.models import Activity, ActivityType

    lead = Lead.objects.create(
        name="CRM Act",
        email="crm-act@example.com",
        message="Заявка для активности CRM.",
        contact_verified=True,
    )
    lead.refresh_from_db()
    assert lead.client_id is not None
    activity = Activity.objects.filter(lead=lead, client_id=lead.client_id).first()
    assert activity is not None
    assert activity.activity_type == ActivityType.NOTE
    assert "заявк" in activity.subject.lower()


def test_admin_css_defines_lead_sticker() -> None:
    """Theme CSS includes lead sticker, status tag, and open button."""
    css = _CSS.read_text(encoding="utf-8")
    assert ".hoocon-admin-lead-sticker" in css
    assert "hoocon-admin-lead-sticker__count" in css
    assert ".hoocon-lead-status--new" in css
    assert "a.hoocon-admin-lead-open" in css


@pytest.mark.django_db
@override_settings(SITE_URL="https://hoocon.ru")
def test_unassigned_lead_email_offers_call_and_take() -> None:
    """A lead with no owner emails sales a call link and a take link."""
    lead = Lead.objects.create(
        name="Иван",
        email="ivan@example.com",
        phone="+7 (495) 111-22-33",
        message="Нужен привод на заслонку.",
        lead_type=Lead.LeadType.RFQ,
    )
    _subject, text_body, html_body = render_lead_notification(lead)
    take = f"https://hoocon.ru/admin/leads/lead/{lead.pk}/assign-me/"
    signed_take = f"{take}?t={build_lead_take_token(lead.pk)}"
    assert signed_take in text_body
    assert signed_take in html_body
    assert "Взять" in html_body
    assert "tel:+74951112233" in html_body
    assert "Позвонить" in html_body
    assert "Ответственный менеджер" not in html_body


@pytest.mark.django_db
def test_take_link_does_not_assign_until_post() -> None:
    """Opening the sales-letter link does not claim the lead. POST does.

    A second manager cannot take a lead that already has an owner.
    """
    from django.urls import reverse

    owner = User.objects.create_superuser("take-a", "take-a@example.com", "password12")
    other = User.objects.create_superuser("take-b", "take-b@example.com", "password12")
    lead = Lead.objects.create(
        name="Мария",
        email="maria@example.com",
        phone="84951112233",
        message="Срок поставки.",
    )
    url = reverse("admin:leads_lead_assign_me", args=[lead.pk])
    first = Client()
    first.force_login(owner)
    opened = first.get(url)
    assert opened.status_code == 200
    assert "Взять" in opened.content.decode()
    lead.refresh_from_db()
    assert lead.assignee_id is None

    taken = first.post(url)
    assert taken.status_code == 302
    lead.refresh_from_db()
    assert lead.assignee_id == owner.pk
    assert lead.status == Lead.LeadStatus.IN_PROGRESS

    second = Client()
    second.force_login(other)
    blocked = second.post(url)
    assert blocked.status_code == 302
    assert blocked.url == url
    evil = second.post(f"{url}?t=evil")
    assert evil.status_code == 302
    assert evil.url == url
    assert "evil" not in evil.url
    shown = second.get(url)
    assert shown.status_code == 200
    body = shown.content.decode()
    assert "уже в работе" in body
    assert "Взять" not in body
    assert "Открыть заявку" in body
    assert reverse("admin:leads_lead_change", args=[lead.pk]) in body
    lead.refresh_from_db()
    assert lead.assignee_id == owner.pk


@pytest.mark.django_db
def test_colleague_sees_who_took_the_lead_from_the_sales_link() -> None:
    """A signed sales link shows who took the lead, without PII or card access."""
    from django.contrib.auth.models import Group
    from django.urls import reverse

    from accounts.roles import GROUP_MANAGER
    from accounts.services import ensure_staff_groups

    ensure_staff_groups()
    group = Group.objects.get(name=GROUP_MANAGER)
    owner = User.objects.create_user(
        username="take-owner",
        email="take-owner@hoocon.ru",
        password="password12",
        first_name="Лариса",
        is_staff=True,
        is_active=True,
    )
    other = User.objects.create_user(
        username="take-other",
        email="take-other@hoocon.ru",
        password="password12",
        first_name="Пётр",
        is_staff=True,
        is_active=True,
    )
    owner.groups.add(group)
    other.groups.add(group)
    lead = Lead.objects.create(
        name="Мария",
        company="ООО «Спецпривод»",
        email="maria-scope@example.com",
        phone="84951112233",
        message="Срок поставки.",
    )
    url = reverse("admin:leads_lead_assign_me", args=[lead.pk])
    signed_url = f"{url}?t={build_lead_take_token(lead.pk)}"
    first = Client()
    first.force_login(owner)
    assert first.post(url).status_code == 302

    anonymous = Client().get(signed_url)
    assert anonymous.status_code == 302
    assert "/admin/login/" in anonymous.url

    colleague = Client()
    colleague.force_login(other)
    opened = colleague.get(signed_url)
    body = opened.content.decode()
    assert opened.status_code == 200
    assert "уже в работе у Лариса" in body
    assert "Взять" not in body
    assert "Мария" not in body
    assert "Спецпривод" not in body
    assert "84951112233" not in body
    assert "maria-scope@example.com" not in body
    assert reverse("admin:leads_lead_change", args=[lead.pk]) not in body

    blocked = colleague.post(signed_url)
    assert blocked.status_code == 302
    assert blocked.url == signed_url
    lead.refresh_from_db()
    assert lead.assignee_id == owner.pk

    card = colleague.get(reverse("admin:leads_lead_change", args=[lead.pk]))
    assert card.status_code in {302, 403, 404}
    assert card.status_code != 200

    assert colleague.get(url).status_code == 403
    assert colleague.post(url).status_code == 403
    assert colleague.get(f"{url}?t=bad").status_code == 403
    assert colleague.post(f"{url}?t=bad").status_code == 403
    foreign_token = build_lead_take_token(lead.pk + 999)
    assert colleague.get(f"{url}?t={foreign_token}").status_code == 403
    assert colleague.post(f"{url}?t={foreign_token}").status_code == 403
    lead.refresh_from_db()
    assert lead.assignee_id == owner.pk

    lead.status = Lead.LeadStatus.DONE
    lead.save(update_fields=["status"])
    done = colleague.get(signed_url)
    done_body = done.content.decode()
    assert done.status_code == 200
    assert "уже завершена" in done_body
    assert "уже в работе" not in done_body
    assert "Мария" not in done_body
    assert "Спецпривод" not in done_body
    assert "84951112233" not in done_body

    closed_pool_lead = Lead.objects.create(
        name="Закрытый общий пул",
        email="closed-pool@example.com",
        message="Старая заявка без ответственного.",
        status=Lead.LeadStatus.DONE,
        assignee=None,
    )
    closed_url = reverse("admin:leads_lead_assign_me", args=[closed_pool_lead.pk])
    closed_signed_url = f"{closed_url}?t={build_lead_take_token(closed_pool_lead.pk)}"
    assert colleague.get(closed_signed_url).status_code == 403


@pytest.mark.django_db
@override_settings(
    LEAD_NOTIFY_EMAIL="sales@hoocon.ru",
    SITE_URL="https://hoocon.ru",
    DEFAULT_FROM_EMAIL="crm@hoocon.ru",
    CELERY_TASK_ALWAYS_EAGER=True,
    CELERY_TASK_EAGER_PROPAGATES=True,
)
def test_taking_a_free_lead_replies_in_the_sales_thread(
    django_capture_on_commit_callbacks: object,
) -> None:
    """The sales box gets a reply in the same thread naming who took the lead.

    A second click and a failed grab do not send another letter.
    """
    from leads.services import lead_sales_notice_id, take_lead_in_work

    manager = User.objects.create_user(
        username="larisa",
        email="larisa@hoocon.ru",
        password="password12",
        first_name="Лариса",
        is_staff=True,
        is_active=True,
    )
    other = User.objects.create_user(
        username="other-take",
        email="other-take@hoocon.ru",
        password="password12",
        first_name="Пётр",
        is_staff=True,
        is_active=True,
    )
    lead = Lead.objects.create(
        name="Иван",
        email="ivan@example.com",
        message="Нужен привод для вентиляции.",
        lead_type=Lead.LeadType.RFQ,
    )
    mail.outbox.clear()
    send_lead_notification.apply(args=[lead.pk]).get()
    first = mail.outbox[0]
    assert first.to == ["sales@hoocon.ru"]
    assert first.message()["Message-ID"] == lead_sales_notice_id(lead.pk)

    with django_capture_on_commit_callbacks(execute=True):
        _lead, taken = take_lead_in_work(lead, manager)
    assert taken is True
    assert len(mail.outbox) == 2
    reply = mail.outbox[1]
    assert reply.to == ["sales@hoocon.ru"]
    assert reply.subject == f"Re: {first.subject}"
    assert reply.from_email == "crm@hoocon.ru"
    assert f"Заявка #{lead.pk} уже в работе у Лариса." in reply.body
    assert "Клиенту из первого письма не пишите" in reply.body
    html = reply.alternatives[0][0]
    assert "уже в работе у" in html
    assert "Лариса" in html
    assert "Клиенту из первого письма не пишите" in html
    assert reply.message()["In-Reply-To"] == lead_sales_notice_id(lead.pk)
    assert lead_sales_notice_id(lead.pk) in reply.message()["References"]

    with django_capture_on_commit_callbacks(execute=True):
        take_lead_in_work(lead, manager)
    assert len(mail.outbox) == 2

    fresh = Lead.objects.create(
        name="Ольга",
        email="olga@example.com",
        message="Другая заявка на привод.",
    )
    with django_capture_on_commit_callbacks(execute=True):
        _taken_first, ok_first = take_lead_in_work(fresh, manager)
        _taken_second, ok_second = take_lead_in_work(fresh, other)
    assert ok_first is True and ok_second is False
    replies = [item for item in mail.outbox if item.subject.startswith("Re:")]
    assert len(replies) == 2
    assert all(item.to == ["sales@hoocon.ru"] for item in replies)


@pytest.mark.django_db
def test_view_only_staff_cannot_take_a_lead_from_the_sales_link() -> None:
    """A staff user who can only view leads cannot open or claim one from the letter."""
    from django.contrib.auth.models import Permission
    from django.urls import reverse

    viewer = User.objects.create_user(
        username="lead-view-only",
        email="lead-view-only@example.com",
        password="password12",
        is_staff=True,
        is_superuser=False,
    )
    viewer.user_permissions.add(Permission.objects.get(codename="view_lead"))
    owner = User.objects.create_user(
        username="lead-owner-for-viewer",
        email="lead-owner-for-viewer@example.com",
        password="password12",
        is_staff=True,
    )
    lead = Lead.objects.create(
        name="Только просмотр",
        email="view-only-lead@example.com",
        message="Заявка без права изменить.",
        status=Lead.LeadStatus.NEW,
    )
    url = reverse("admin:leads_lead_assign_me", args=[lead.pk])
    signed_url = f"{url}?t={build_lead_take_token(lead.pk)}"
    client = Client()
    client.force_login(viewer)

    assert client.get(url).status_code == 403
    assert client.get(signed_url).status_code == 403
    response = client.post(url)
    assert response.status_code == 403
    lead.refresh_from_db()
    assert lead.assignee_id is None

    lead.assignee = owner
    lead.status = Lead.LeadStatus.IN_PROGRESS
    lead.save(update_fields=["assignee", "status"])
    assert client.get(url).status_code == 403
    assert client.get(signed_url).status_code == 403

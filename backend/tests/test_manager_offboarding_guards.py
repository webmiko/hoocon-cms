"""TDD tests for Stage 1.1: offboarding guards & deactivation hygiene.

Covers defense-in-depth when a staff manager is deactivated (is_active=False):
- Telegram / MAX / VK alert transports never send to inactive or non-staff users.
- Personal IMAP mailbox of an inactive user stays enabled to collect replies,
  routes new leads via assign_lead_on_create (+ notification), and alerts the
  active client assignee (or active managers fallback).
- Outbound SMTP never sends through an inactive user's personal StaffMailbox
  (falls back to default SMTP backend with DEFAULT_FROM_EMAIL).
- Public quote preview & accept/revise notifications + issued quote emails use
  shared resolve_active_quote_manager and fall back to LEAD_NOTIFY_EMAIL.
- Client cabinet lead endpoint never leaks inactive manager contacts.
- Telephony (SIP & UIS) never binds calls to inactive users.
- deactivate_staff_user revokes mobile tokens, devices, Web Push, Django sessions,
  disables TG/MAX/VK/VPBX delivery channels, and keeps StaffMailbox enabled.
- UserAdmin triggers deactivation hygiene after saving inlines and blocks
  deleting users with CRM history (single delete + bulk delete_selected).
"""

from __future__ import annotations

from datetime import timedelta
from email.message import EmailMessage as StdEmailMessage
from typing import Any
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.sessions.models import Session
from django.test import Client as DjangoClient
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import (
    ClientAccount,
    StaffMailbox,
    StaffMaxProfile,
    StaffTelegramProfile,
    StaffVkProfile,
    StaffVpbxProfile,
)
from accounts.roles import GROUP_MANAGER
from crm.models import (
    Client,
    Company,
    EmailDirection,
    EmailMessage,
    EmailStatus,
    Quote,
    QuoteStatus,
)
from leads.models import Lead
from staff_api.models import StaffAuthToken, StaffDevice
from staff_api.tokens import hash_staff_token
from webpush.models import PushSubscription

User = get_user_model()


def _make_staff(
    username: str,
    *,
    email: str | None = None,
    first_name: str = "",
    is_active: bool = True,
    is_staff: bool = True,
    is_superuser: bool = False,
    group_name: str | None = GROUP_MANAGER,
) -> Any:
    user = User.objects.create_user(
        username=username,
        email=email or f"{username}@hoocon.test",
        first_name=first_name or username.title(),
        password="test-password-123!",
        is_active=is_active,
        is_staff=is_staff,
        is_superuser=is_superuser,
    )
    if group_name:
        group, _ = Group.objects.get_or_create(name=group_name)
        user.groups.add(group)
    return user


# ── 1. Messenger alert transport guards (TG / MAX / VK) ──────────────


@pytest.mark.django_db
def test_messenger_alert_helpers_reject_inactive_and_non_staff_users() -> None:
    """telegram/max/vk helpers return '' and never send for inactive or non-staff users."""
    from accounts.max_alerts import max_user_id_for, send_max_to_users
    from accounts.telegram_alerts import send_telegram_to_users, telegram_chat_id_for
    from accounts.vk_alerts import send_vk_to_users, vk_user_id_for

    inactive = _make_staff("off_mgr", is_active=False, is_staff=True)
    non_staff = _make_staff("ext_user", is_active=True, is_staff=False, group_name=None)
    active = _make_staff("on_mgr", is_active=True, is_staff=True)

    for idx, user in enumerate((inactive, non_staff, active), start=1):
        StaffTelegramProfile.objects.create(
            user=user,
            telegram_chat_id=f"10000{idx}",
            telegram_alerts_enabled=True,
        )
        StaffMaxProfile.objects.create(
            user=user,
            max_user_id=f"20000{idx}",
            max_alerts_enabled=True,
        )
        StaffVkProfile.objects.create(
            user=user,
            vk_user_id=f"30000{idx}",
            vk_alerts_enabled=True,
        )

    assert telegram_chat_id_for(inactive) == ""
    assert telegram_chat_id_for(non_staff) == ""
    assert telegram_chat_id_for(active) == "100003"

    assert max_user_id_for(inactive) == ""
    assert max_user_id_for(non_staff) == ""
    assert max_user_id_for(active) == "200003"

    assert vk_user_id_for(inactive) == ""
    assert vk_user_id_for(non_staff) == ""
    assert vk_user_id_for(active) == "300003"

    with patch("accounts.telegram_alerts.publish_telegram") as tg_send:
        assert send_telegram_to_users([inactive, non_staff], "Ping") == 0
        tg_send.assert_not_called()

    with patch("accounts.max_alerts.publish_max") as max_send:
        assert send_max_to_users([inactive, non_staff], "Ping") == 0
        max_send.assert_not_called()

    with patch("accounts.vk_alerts.publish_vk_dm") as vk_send:
        assert send_vk_to_users([inactive, non_staff], "Ping") == 0
        vk_send.assert_not_called()


# ── 2. Personal IMAP mailbox of an inactive user + outbound SMTP ─────


def _raw_rfc822(
    *,
    message_id: str,
    from_addr: str,
    to_addr: str,
    subject: str,
    body: str,
) -> bytes:
    msg = StdEmailMessage()
    msg["Message-ID"] = message_id
    msg["From"] = from_addr
    msg["To"] = to_addr
    msg["Subject"] = subject
    msg["Date"] = "Mon, 28 Dec 2026 10:00:00 +0300"
    msg.set_content(body)
    return msg.as_bytes()


@pytest.mark.django_db
def test_imap_new_lead_to_inactive_mailbox_routes_to_active_manager(
    django_capture_on_commit_callbacks,
) -> None:
    """New email into deactivated manager's personal mailbox routes via assign_lead_on_create."""
    from crm.imap_fetch import _Mailbox, _store_raw

    old_mgr = _make_staff("old_imap", is_active=False)
    active_mgr = _make_staff("new_imap", is_active=True)
    StaffTelegramProfile.objects.create(user=old_mgr, telegram_chat_id="111", telegram_alerts_enabled=True)
    StaffTelegramProfile.objects.create(user=active_mgr, telegram_chat_id="222", telegram_alerts_enabled=True)
    mailbox = StaffMailbox.objects.create(
        user=old_mgr,
        imap_user="old_imap@hoocon.test",
        imap_password="app-not-secret",
        is_enabled=True,
    )
    box = _Mailbox(
        key=f"staff:{mailbox.pk}",
        user=mailbox.imap_user,
        password="app-not-secret",
        folder="INBOX",
        state=mailbox,
        staff_mailbox=mailbox,
    )
    raw = _raw_rfc822(
        message_id="<new-lead-inactive-box@acme.test>",
        from_addr="Новый Покупатель <fresh.buyer@acme.test>",
        to_addr=mailbox.imap_user,
        subject="Запрос приводов DA10",
        body="Добрый день, нужен счёт на 5 приводов.",
    )

    alerted_users: list[list[int]] = []

    def _capture_tg(users: Any, text: str, **kw: Any) -> int:
        alerted_users.append([u.pk for u in users])
        return len(alerted_users[-1])

    with (
        patch("accounts.telegram_alerts.send_telegram_to_users", side_effect=_capture_tg),
        patch("leads.tasks.send_lead_notification.delay") as lead_notify_mock,
        django_capture_on_commit_callbacks(execute=True),
    ):
        status = _store_raw(raw, 101, box, {mailbox.imap_user})

    assert status == "created"
    lead = Lead.objects.get(email="fresh.buyer@acme.test")
    assert lead.assignee_id == active_mgr.pk
    assert lead.assignee_id != old_mgr.pk
    lead_notify_mock.assert_called_once_with(lead.pk)
    assert alerted_users == [[active_mgr.pk]]


@pytest.mark.django_db
def test_imap_new_sender_from_transferred_company_routes_to_company_assignee_over_rr(
    django_capture_on_commit_callbacks,
) -> None:
    """M3: New contact from a transferred company emailing old mailbox goes to company.assignee, not RR."""
    from crm.imap_fetch import _Mailbox, _store_raw

    old_mgr = _make_staff("old_m3", is_active=False)
    # Create first_rr BEFORE target so round-robin would pick first_rr first.
    first_rr = _make_staff("first_rr_m3", is_active=True)
    target = _make_staff("target_m3", is_active=True)
    assert first_rr.pk < target.pk

    StaffTelegramProfile.objects.create(user=old_mgr, telegram_chat_id="301", telegram_alerts_enabled=True)
    StaffTelegramProfile.objects.create(user=first_rr, telegram_chat_id="302", telegram_alerts_enabled=True)
    StaffTelegramProfile.objects.create(user=target, telegram_chat_id="303", telegram_alerts_enabled=True)

    comp = Company.objects.create(name="vektor.test", assignee=target)
    # Existing contact of the company has no personal assignee (e.g. free contact inside transferred company).
    Client.objects.create(name="Коллега", email="colleague@vektor.test", company="vektor.test", company_ref=comp)

    mailbox = StaffMailbox.objects.create(
        user=old_mgr,
        imap_user="old_m3@hoocon.test",
        imap_password="app-not-secret",
        is_enabled=True,
    )
    box = _Mailbox(
        key=f"staff:{mailbox.pk}",
        user=mailbox.imap_user,
        password="app-not-secret",
        folder="INBOX",
        state=mailbox,
        staff_mailbox=mailbox,
    )
    raw = _raw_rfc822(
        message_id="<new-sender-vektor@vektor.test>",
        from_addr="Новый Сотрудник <new.person@vektor.test>",
        to_addr=mailbox.imap_user,
        subject="Запрос от Вектор",
        body="Добрый день, нужен привод DA10.",
    )

    alerted_users: list[list[int]] = []

    def _capture_tg(users: Any, text: str, **kw: Any) -> int:
        alerted_users.append([u.pk for u in users])
        return len(alerted_users[-1])

    with (
        patch("accounts.telegram_alerts.send_telegram_to_users", side_effect=_capture_tg),
        patch("leads.tasks.send_lead_notification.delay") as lead_notify_mock,
        django_capture_on_commit_callbacks(execute=True),
    ):
        status = _store_raw(raw, 109, box, {mailbox.imap_user})

    assert status == "created"
    client = Client.objects.get(email="new.person@vektor.test")
    lead = Lead.objects.get(email="new.person@vektor.test")
    assert client.company_ref_id == comp.pk
    assert lead.assignee_id == target.pk
    assert client.assignee_id == target.pk
    lead_notify_mock.assert_called_once_with(lead.pk)
    assert alerted_users == [[target.pk]]


@pytest.mark.django_db
def test_imap_reply_to_inactive_mailbox_alerts_active_client_assignee_or_managers() -> None:
    """Reply to inactive mailbox alerts active client.assignee; if none, alerts active managers."""
    from crm.imap_fetch import _Mailbox, _store_raw

    old_mgr = _make_staff("old_reply", is_active=False)
    new_mgr = _make_staff("new_reply", is_active=True)
    other_mgr = _make_staff("other_reply", is_active=True)
    StaffTelegramProfile.objects.create(user=old_mgr, telegram_chat_id="401", telegram_alerts_enabled=True)
    StaffTelegramProfile.objects.create(user=new_mgr, telegram_chat_id="402", telegram_alerts_enabled=True)
    StaffTelegramProfile.objects.create(user=other_mgr, telegram_chat_id="403", telegram_alerts_enabled=True)
    mailbox = StaffMailbox.objects.create(
        user=old_mgr,
        imap_user="old_reply@hoocon.test",
        imap_password="app-not-secret",
        is_enabled=True,
    )
    box = _Mailbox(
        key=f"staff:{mailbox.pk}",
        user=mailbox.imap_user,
        password="app-not-secret",
        folder="INBOX",
        state=mailbox,
        staff_mailbox=mailbox,
    )

    assigned_client = Client.objects.create(
        name="Переданный Клиент",
        email="moved@acme.test",
        assignee=new_mgr,
    )
    orphan_client = Client.objects.create(
        name="Ничей Клиент",
        email="orphan@acme.test",
        assignee=old_mgr,
    )

    seen_targets: list[set[int]] = []

    def _capture_tg(users: Any, text: str, **kw: Any) -> int:
        seen_targets.append({u.pk for u in users})
        return 1

    with patch("accounts.telegram_alerts.send_telegram_to_users", side_effect=_capture_tg):
        _store_raw(
            _raw_rfc822(
                message_id="<reply-assigned@acme.test>",
                from_addr=f"{assigned_client.name} <{assigned_client.email}>",
                to_addr=mailbox.imap_user,
                subject="Re: Счёт",
                body="Оплатили сегодня.",
            ),
            201,
            box,
            {mailbox.imap_user},
        )
        _store_raw(
            _raw_rfc822(
                message_id="<reply-orphan@acme.test>",
                from_addr=f"{orphan_client.name} <{orphan_client.email}>",
                to_addr=mailbox.imap_user,
                subject="Re: Вопрос",
                body="Ждём ответ.",
            ),
            202,
            box,
            {mailbox.imap_user},
        )

    assert seen_targets[0] == {new_mgr.pk}
    assert seen_targets[1] == {new_mgr.pk, other_mgr.pk}
    assert old_mgr.pk not in seen_targets[1]


@pytest.mark.django_db
def test_outbound_smtp_skips_inactive_owner_mailbox_and_falls_back(
    monkeypatch: pytest.MonkeyPatch,
    settings: Any,
) -> None:
    """Retrying an email tied to an inactive user's StaffMailbox uses default SMTP backend."""
    from django.core import mail as dj_mail

    from crm.services import create_outbound_email
    from crm.tasks import send_crm_email

    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    settings.DEFAULT_FROM_EMAIL = "sales@hoocon.test"

    old_mgr = _make_staff("old_smtp", is_active=False)
    mailbox = StaffMailbox.objects.create(
        user=old_mgr,
        imap_user="old_smtp@hoocon.test",
        imap_password="app-not-secret",
        smtp_host="smtp.test",
        smtp_port=587,
        smtp_use_ssl=False,
        is_enabled=True,
    )
    client = Client.objects.create(email="buyer-smtp@acme.test", name="Покупатель")

    # 1. Existing queued/failed draft from before deactivation
    old_draft = EmailMessage.objects.create(
        client=client,
        mailbox=mailbox,
        direction=EmailDirection.OUTBOUND,
        status=EmailStatus.QUEUED,
        to_email=client.email,
        from_email="old_smtp@hoocon.test",
        subject="Старый черновик",
        body="Текст",
    )
    conn_calls: list[dict[str, Any]] = []
    monkeypatch.setattr("crm.tasks.get_connection", lambda **kw: conn_calls.append(kw))

    send_crm_email.run(old_draft.pk)

    assert conn_calls == []
    assert len(dj_mail.outbox) == 1
    assert dj_mail.outbox[0].from_email == "sales@hoocon.test"
    old_draft.refresh_from_db()
    assert old_draft.status == EmailStatus.SENT
    assert old_draft.from_email == "sales@hoocon.test"

    # 2. Creating outbound email with inactive author does not attach personal mailbox
    created = create_outbound_email(
        client=client,
        subject="Новое",
        body="Текст",
        author=old_mgr,
        send_now=False,
    )
    assert created.mailbox_id is None
    assert created.from_email == "sales@hoocon.test"


@pytest.mark.django_db
def test_outbound_smtp_does_not_bcc_deactivated_author_or_mailbox_owner(settings: Any) -> None:
    """M4: Retrying a lead email after deactivation must not BCC the deactivated user."""
    from django.core import mail as dj_mail

    from crm.tasks import send_crm_email

    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    settings.DEFAULT_FROM_EMAIL = "sales@hoocon.test"

    old_mgr = _make_staff("old_bcc", is_active=False)
    mailbox = StaffMailbox.objects.create(
        user=old_mgr,
        imap_user="old_bcc@hoocon.test",
        imap_password="app-not-secret",
        smtp_host="smtp.test",
        smtp_port=587,
        smtp_use_ssl=False,
        is_enabled=True,
    )
    client = Client.objects.create(email="buyer-bcc@acme.test", name="Покупатель BCC")
    lead = Lead.objects.create(name="Покупатель BCC", email=client.email, client=client)

    # Case A: inactive mailbox owner with lead + reply_to
    msg_with_box = EmailMessage.objects.create(
        client=client,
        lead=lead,
        mailbox=mailbox,
        direction=EmailDirection.OUTBOUND,
        status=EmailStatus.QUEUED,
        to_email=client.email,
        from_email="old_bcc@hoocon.test",
        reply_to_email="old_bcc@hoocon.test",
        subject="Ответ по заявке (ящик)",
        body="Текст",
    )
    # Case B: no mailbox, inactive created_by with lead + reply_to
    msg_with_author = EmailMessage.objects.create(
        client=client,
        lead=lead,
        created_by=old_mgr,
        direction=EmailDirection.OUTBOUND,
        status=EmailStatus.QUEUED,
        to_email=client.email,
        from_email="sales@hoocon.test",
        reply_to_email="old_bcc@hoocon.test",
        subject="Ответ по заявке (автор)",
        body="Текст",
    )

    send_crm_email.run(msg_with_box.pk)
    send_crm_email.run(msg_with_author.pk)

    assert len(dj_mail.outbox) == 2
    assert dj_mail.outbox[0].bcc == []
    assert dj_mail.outbox[1].bcc == []


# ── 3. Quotes: shared resolve_active_quote_manager + fallback ────────


@pytest.mark.django_db
def test_quote_public_preview_and_notifications_replace_inactive_creator(settings: Any) -> None:
    """Public /kp preview, accept/revise notifications, and issued emails use active replacement manager."""
    from crm.quote_docs import notify_quote_issued, render_quote_issued_email
    from crm.quote_reply import (
        accept_quote,
        load_reply_quote,
        reply_preview,
        resolve_active_quote_manager,
        revise_quote,
        sign_quote_token,
    )

    settings.SITE_URL = "https://hoocon.test"
    settings.LEAD_NOTIFY_EMAIL = "ops@hoocon.test, boss@hoocon.test"
    settings.MANAGER_SIGNATURE_CONTACTS = {
        "old_kp@hoocon.test": {"name": "Уволенный Иван", "phone": "+7 495 111-11-11", "company": "Hoocon"},
        "new_kp@hoocon.test": {"name": "Активная Мария", "phone": "+7 495 222-22-22", "company": "Hoocon"},
    }

    old_mgr = _make_staff("old_kp", email="old_kp@hoocon.test", is_active=False)
    new_mgr = _make_staff("new_kp", email="new_kp@hoocon.test", is_active=True)

    # Case A: inactive created_by, active client.assignee -> resolves to new_mgr
    client = Client.objects.create(name="Заказчик", email="kp@acme.test", assignee=new_mgr)
    quote = Quote.objects.create(
        client=client,
        created_by=old_mgr,
        status=QuoteStatus.SENT,
        valid_until=timezone.localdate() + timedelta(days=10),
    )
    assert resolve_active_quote_manager(quote) == new_mgr

    loaded = load_reply_quote(sign_quote_token(quote.pk))
    assert loaded is not None
    preview = reply_preview(loaded)
    assert preview["manager_name"] == "Активная Мария"
    assert preview["manager_phone"] == "+7 495 222-22-22"

    _subject, text_body, _html = render_quote_issued_email(quote)
    assert "Активная Мария" in text_body
    assert "Уволенный Иван" not in text_body
    issued_msg = notify_quote_issued(quote, send_now=False)
    assert issued_msg.reply_to_email == "new_kp@hoocon.test"

    with patch("crm.tasks.send_quote_reply_mail.delay") as mail_delay:
        revise_quote(sign_quote_token(quote.pk), comment="Уточните срок")
    mail_delay.assert_called_once()
    assert mail_delay.call_args.args[2] == "new_kp@hoocon.test"

    # Case B: inactive created_by AND no active client.assignee -> hides old contacts & falls back to LEAD_NOTIFY_EMAIL
    orphan_client = Client.objects.create(name="Без менеджера", email="kp2@acme.test", assignee=old_mgr)
    orphan_quote = Quote.objects.create(
        client=orphan_client,
        created_by=old_mgr,
        status=QuoteStatus.SENT,
        valid_until=timezone.localdate() + timedelta(days=10),
    )
    assert resolve_active_quote_manager(orphan_quote) is None

    loaded_orphan = load_reply_quote(sign_quote_token(orphan_quote.pk))
    assert loaded_orphan is not None
    orphan_preview = reply_preview(loaded_orphan)
    assert orphan_preview["manager_name"] == ""
    assert orphan_preview["manager_phone"] == ""

    with patch("crm.tasks.send_quote_reply_mail.delay") as fallback_delay:
        outcome = accept_quote(sign_quote_token(orphan_quote.pk))
    assert outcome["status"] == QuoteStatus.ACCEPTED
    recipients = [call.args[2] for call in fallback_delay.call_args_list]
    assert recipients == ["ops@hoocon.test", "boss@hoocon.test"]


# ── 4. Client cabinet never leaks inactive manager contacts ──────────


@pytest.mark.django_db
def test_cabinet_leads_replaces_or_hides_inactive_manager(settings: Any) -> None:
    """GET /api/account/leads/ falls back to active client.assignee or empty dict."""
    from sitesettings.models import SiteSettings

    SiteSettings.objects.update_or_create(pk=1, defaults={"cabinet_enabled": True})
    settings.MANAGER_SIGNATURE_CONTACTS = {
        "old_cab@hoocon.test": {"name": "Уволенный Сергей", "phone": "+7 495 333-33-33", "company": "Hoocon"},
        "new_cab@hoocon.test": {"name": "Активная Ольга", "phone": "+7 495 444-44-44", "company": "Hoocon"},
    }
    old_mgr = _make_staff("old_cab", email="old_cab@hoocon.test", first_name="Сергей", is_active=False)
    new_mgr = _make_staff("new_cab", email="new_cab@hoocon.test", first_name="Ольга", is_active=True)

    # Case A: lead.assignee is inactive (e.g. DONE lead), client.assignee is active -> shows active client.assignee
    account_a = ClientAccount.objects.create(
        email="cab-a@acme.test", name="Клиент А", email_verified_at=timezone.now()
    )
    client_a = Client.objects.create(name="Клиент А", email="cab-a@acme.test", account=account_a, assignee=new_mgr)
    lead_a = Lead.objects.create(
        name="Клиент А",
        email="cab-a@acme.test",
        client=client_a,
        assignee=old_mgr,
        status=Lead.LeadStatus.DONE,
        contact_verified=True,
    )
    api = APIClient()
    session = api.session
    session["client_account_id"] = account_a.pk
    session.save()
    resp_a = api.get("/api/account/leads/")
    assert resp_a.status_code == 200
    rows_a = resp_a.json()["results"]
    assert rows_a[0]["id"] == lead_a.pk
    assert rows_a[0]["manager_name"] == "Активная Ольга"
    assert rows_a[0]["manager_phone"] == "+7 495 444-44-44"

    # Case B: both lead.assignee and client.assignee are inactive -> returns blank contacts
    account_b = ClientAccount.objects.create(
        email="cab-b@acme.test", name="Клиент Б", email_verified_at=timezone.now()
    )
    client_b = Client.objects.create(name="Клиент Б", email="cab-b@acme.test", account=account_b, assignee=old_mgr)
    Lead.objects.create(
        name="Клиент Б",
        email="cab-b@acme.test",
        client=client_b,
        assignee=old_mgr,
        status=Lead.LeadStatus.DONE,
        contact_verified=True,
    )
    api_b = APIClient()
    session_b = api_b.session
    session_b["client_account_id"] = account_b.pk
    session_b.save()
    resp_b = api_b.get("/api/account/leads/")
    assert resp_b.status_code == 200
    rows_b = resp_b.json()["results"]
    assert rows_b[0]["manager_name"] == ""
    assert rows_b[0]["manager_phone"] == ""


# ── 5. Telephony ignores inactive managers ───────────────────────────


@pytest.mark.django_db
def test_telephony_resolvers_ignore_inactive_users() -> None:
    """SIP and UIS manager resolvers skip inactive users even if VPBX profile is enabled."""
    from crm.novosystem import _resolve_uis_manager
    from crm.telephony import _resolve_manager

    old_mgr = _make_staff("old_tel", is_active=False)
    StaffVpbxProfile.objects.create(
        user=old_mgr,
        extension="777",
        uis_employee_id="999001",
        is_enabled=True,
    )

    assert _resolve_manager("777") is None
    assert _resolve_uis_manager("999001", "777") is None


# ── 6. Deactivation hygiene + UserAdmin save/delete guards ───────────


@pytest.mark.django_db
def test_deactivate_staff_user_revokes_access_and_preserves_mailbox() -> None:
    """deactivate_staff_user revokes tokens/devices/push/sessions, turns off channels, keeps mailbox."""
    from accounts.offboarding import deactivate_staff_user

    target = _make_staff("leaving_mgr", is_active=True)
    bystander = _make_staff("staying_mgr", is_active=True)

    # Create active Django sessions for both users
    c_target = DjangoClient()
    c_target.force_login(target)
    c_bystander = DjangoClient()
    c_bystander.force_login(bystander)
    target_session_key = c_target.session.session_key
    bystander_session_key = c_bystander.session.session_key

    StaffAuthToken.objects.create(
        user=target,
        key=hash_staff_token("raw-token-leaving"),
        expires_at=timezone.now() + timedelta(days=7),
    )
    StaffDevice.objects.create(user=target, fcm_token="fcm-leaving-1", platform="ios")
    PushSubscription.objects.create(
        user=target,
        endpoint="https://push.test/leaving-1",
        p256dh="p256dh-val",
        auth="auth-val",
        topic_support=True,
    )
    tg = StaffTelegramProfile.objects.create(user=target, telegram_chat_id="501", telegram_alerts_enabled=True)
    mx = StaffMaxProfile.objects.create(user=target, max_user_id="502", max_alerts_enabled=True)
    vk = StaffVkProfile.objects.create(user=target, vk_user_id="503", vk_alerts_enabled=True)
    vpbx = StaffVpbxProfile.objects.create(user=target, extension="504", is_enabled=True)
    mailbox = StaffMailbox.objects.create(
        user=target,
        imap_user="leaving@hoocon.test",
        imap_password="app-not-secret",
        is_enabled=True,
    )

    result = deactivate_staff_user(target)

    target.refresh_from_db()
    assert target.is_active is False
    assert StaffAuthToken.objects.filter(user=target).count() == 0
    assert StaffDevice.objects.filter(user=target).count() == 0
    assert PushSubscription.objects.filter(user=target).count() == 0
    assert not Session.objects.filter(session_key=target_session_key).exists()
    assert Session.objects.filter(session_key=bystander_session_key).exists()
    tg.refresh_from_db()
    mx.refresh_from_db()
    vk.refresh_from_db()
    vpbx.refresh_from_db()
    mailbox.refresh_from_db()
    assert tg.telegram_alerts_enabled is False
    assert mx.max_alerts_enabled is False
    assert vk.vk_alerts_enabled is False
    assert vpbx.is_enabled is False
    assert mailbox.is_enabled is True
    assert result["tokens"] == 1
    assert result["devices"] == 1
    assert result["push_subscriptions"] == 1
    assert result["sessions"] >= 1


@pytest.mark.django_db
def test_user_admin_deactivation_runs_hygiene_after_inline_save() -> None:
    """Unchecking is_active in UserAdmin disables channels even when inline POST still has them checked."""
    superuser = _make_staff("root_uadmin", is_superuser=True, group_name=None)
    target = _make_staff("off_uadmin", is_active=True)
    StaffAuthToken.objects.create(
        user=target,
        key=hash_staff_token("raw-token-uadmin"),
        expires_at=timezone.now() + timedelta(days=7),
    )
    tg = StaffTelegramProfile.objects.create(user=target, telegram_chat_id="601", telegram_alerts_enabled=True)
    vpbx = StaffVpbxProfile.objects.create(user=target, extension="602", is_enabled=True)
    mailbox = StaffMailbox.objects.create(
        user=target,
        imap_user="off_uadmin@hoocon.test",
        imap_password="app-not-secret",
        is_enabled=True,
    )

    admin_client = DjangoClient()
    admin_client.force_login(superuser)
    change_url = reverse("admin:auth_user_change", args=[target.pk])
    # Load real change form to obtain all management form fields and inline IDs
    get_resp = admin_client.get(change_url)
    assert get_resp.status_code == 200
    form = get_resp.context["adminform"].form
    post_data: dict[str, Any] = {
        "username": target.username,
        "first_name": target.first_name,
        "last_name": target.last_name,
        "email": target.email,
        "password": target.password,
        "is_staff": "on",
        "date_joined_0": target.date_joined.strftime("%Y-%m-%d"),
        "date_joined_1": target.date_joined.strftime("%H:%M:%S"),
        # is_active intentionally omitted -> False
    }
    for inline_formset in get_resp.context["inline_admin_formsets"]:
        fs = inline_formset.formset
        mgmt = fs.management_form
        for name in ("TOTAL_FORMS", "INITIAL_FORMS", "MIN_NUM_FORMS", "MAX_NUM_FORMS"):
            post_data[f"{fs.prefix}-{name}"] = mgmt[name].value()
        for f in fs.forms:
            for field_name, field in f.fields.items():
                key = f.add_prefix(field_name)
                val = f[field_name].value()
                if isinstance(val, bool):
                    if val:
                        post_data[key] = "on"
                elif val is not None:
                    post_data[key] = val
    assert form is not None

    post_resp = admin_client.post(change_url, post_data)
    assert post_resp.status_code == 302

    target.refresh_from_db()
    tg.refresh_from_db()
    vpbx.refresh_from_db()
    mailbox.refresh_from_db()
    assert target.is_active is False
    assert StaffAuthToken.objects.filter(user=target).count() == 0
    assert tg.telegram_alerts_enabled is False
    assert vpbx.is_enabled is False
    assert mailbox.is_enabled is True


@pytest.mark.django_db
def test_user_admin_blocks_deleting_user_with_crm_history_single_and_bulk() -> None:
    """UserAdmin refuses single and bulk delete for users with CRM history, allows clean users."""
    superuser = _make_staff("root_del", is_superuser=True, group_name=None)
    with_history = _make_staff("has_history", is_active=True)
    clean_user = _make_staff("clean_user", is_active=True)
    Company.objects.create(name="ООО История", assignee=with_history)

    admin_client = DjangoClient()
    admin_client.force_login(superuser)

    # 1. Single delete POST with post=yes must NOT delete user with CRM history
    delete_url = reverse("admin:auth_user_delete", args=[with_history.pk])
    resp = admin_client.post(delete_url, {"post": "yes"})
    assert resp.status_code == 200
    assert User.objects.filter(pk=with_history.pk).exists()
    html = resp.content.decode()
    assert "Нельзя удалить сотрудника с историей в CRM" in html

    # 2. Bulk delete_selected POST with post=yes must NOT delete user with CRM history
    changelist_url = reverse("admin:auth_user_changelist")
    bulk_resp = admin_client.post(
        changelist_url,
        {
            "action": "delete_selected",
            "_selected_action": [str(with_history.pk)],
            "post": "yes",
        },
    )
    assert bulk_resp.status_code == 200
    assert User.objects.filter(pk=with_history.pk).exists()
    assert "Нельзя удалить сотрудника с историей в CRM" in bulk_resp.content.decode()

    # 3. Clean user with zero CRM history can still be deleted
    clean_del_resp = admin_client.post(
        reverse("admin:auth_user_delete", args=[clean_user.pk]),
        {"post": "yes"},
    )
    assert clean_del_resp.status_code == 302
    assert not User.objects.filter(pk=clean_user.pk).exists()

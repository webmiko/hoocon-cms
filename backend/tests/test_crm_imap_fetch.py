"""Tests for crm.imap_fetch: IMAP → EmailMessage(inbound) → Client/Lead.

Фейковый IMAP (imaplib замокан), реальные email.message-письма байтами.
Покрытие: создание+привязка, дедуп по message_id, тред по In-Reply-To,
«Заявка #N» в теме, новый отправитель → заявка-консультация, вложения
в private media, курсор last_uid, disabled-флаг, Message-ID исходящих.
"""

from __future__ import annotations

import imaplib
from email.message import EmailMessage as StdEmailMessage
from typing import Any, ClassVar

import pytest
from django.conf import settings as django_settings
from django_celery_beat.models import PeriodicTask

from crm.imap_fetch import fetch_inbound_email
from crm.mail_intake import MailIntake
from crm.models import (
    Activity,
    Client,
    EmailAttachment,
    EmailDirection,
    EmailMessage,
    EmailStatus,
    InboundMailboxState,
)
from leads.models import Lead


def _raw_email(
    *,
    message_id: str = "<mail-1@example.test>",
    from_addr: str = "Buyer <buyer@example.test>",
    to_addr: str = "sales@hoocon.ru",
    subject: str = "Вопрос",
    body: str = "Текст письма",
    in_reply_to: str | None = None,
    references: str | None = None,
    cc_addr: str | None = None,
    attachment: tuple[str, bytes] | None = None,
) -> bytes:
    """Build a raw RFC-822 message for the fake IMAP store."""
    msg = StdEmailMessage()
    msg["Message-ID"] = message_id
    msg["From"] = from_addr
    msg["To"] = to_addr
    if cc_addr:
        msg["Cc"] = cc_addr
    msg["Subject"] = subject
    msg["Date"] = "Mon, 06 Oct 2026 10:00:00 +0300"
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
    if references:
        msg["References"] = references
    msg.set_content(body)
    if attachment:
        fname, payload = attachment
        msg.add_attachment(
            payload,
            maintype="application",
            subtype="octet-stream",
            filename=fname,
        )
    return msg.as_bytes()


class _FakeIMAP:
    """Minimal imaplib.IMAP4_SSL stub over an in-memory UID store."""

    fail_logins: ClassVar[set[str]] = set()
    selected: ClassVar[list[str]] = []

    def __init__(self, host: str, port: int, *, messages: dict[int, bytes]) -> None:
        self._messages = messages

    def login(self, user: str, password: str) -> str:
        if user in self.fail_logins:
            raise imaplib.IMAP4.error("AUTHENTICATIONFAILED")
        return "OK"

    def select(self, folder: str, readonly: bool = True) -> tuple[str, list[bytes]]:
        type(self).selected.append(folder)
        return "OK", [b"1"]

    def uid(self, command: str, *args: Any) -> tuple[str, list[Any]]:
        if command == "search":
            start = int(str(args[-1]).split(":")[0])
            found = sorted(uid for uid in self._messages if uid >= start)
            return "OK", [b" ".join(str(uid).encode() for uid in found)]
        if command == "fetch":
            uid = int(str(args[0]))
            return "OK", [(b"1 (UID)", self._messages[uid])]
        raise AssertionError(f"unexpected IMAP command {command}")

    def logout(self) -> str:
        return "OK"


_IMAP_CONNECT_TIMEOUTS: list[float | None] = []


@pytest.fixture()
def _imap(
    monkeypatch: pytest.MonkeyPatch,
    settings: Any,
    tmp_path: Any,
    db: None,
) -> dict[int, bytes]:
    """Enable IMAP with an empty fake store; silence staff notify.

    The shared mailbox stays on «Вся папка»: these tests check delivery,
    not which subjects count as a request. Request-only mode has its own tests.
    """
    store: dict[int, bytes] = {}
    settings.IMAP_ENABLED = True
    settings.IMAP_USE_SSL = True
    settings.IMAP_HOST = "imap.test"
    settings.IMAP_PORT = 993
    settings.IMAP_USER = "sales@hoocon.ru"
    settings.IMAP_PASSWORD = "secret"
    settings.IMAP_FETCH_LIMIT = 50
    # Storage резолвит settings при импорте модели — патчим location.
    storage = EmailAttachment._meta.get_field("file").storage
    monkeypatch.setattr(storage, "location", str(tmp_path / "private_media"))

    def _connect(host: str, port: int, *, timeout: float | None = None) -> _FakeIMAP:
        _IMAP_CONNECT_TIMEOUTS.append(timeout)
        return _FakeIMAP(host, port, messages=store)

    _IMAP_CONNECT_TIMEOUTS.clear()
    _FakeIMAP.selected.clear()
    monkeypatch.setattr("crm.imap_fetch.imaplib.IMAP4_SSL", _connect)
    monkeypatch.setattr("crm.imap_fetch._notify_staff", lambda msg_row, box: None)
    state = InboundMailboxState.get_solo()
    state.intake = MailIntake.ALL
    state.save(update_fields=["intake"])
    return store


@pytest.mark.django_db
def test_fetch_creates_inbound_linked_to_existing_client(_imap: dict[int, bytes]) -> None:
    """From known client → inbound EmailMessage on that client, no new lead."""
    client = Client.objects.create(email="buyer@example.test", name="Buyer")
    _imap[11] = _raw_email(message_id="<m1@t>", subject="Привет")

    report = fetch_inbound_email()

    assert report == {"seen": 1, "created": 1, "duplicates": 0, "errors": 0}
    row = EmailMessage.objects.get(message_id="<m1@t>")
    assert row.client_id == client.pk
    assert row.direction == EmailDirection.INBOUND
    assert row.status == EmailStatus.RECEIVED
    assert row.lead_id is None  # клиент известен, треда нет — заявку не плодим
    assert row.imap_uid == 11
    assert row.received_at is not None
    assert InboundMailboxState.get_solo().last_uid == 11


@pytest.mark.django_db
def test_fetch_stores_html_plain_part_without_tags(_imap: dict[int, bytes]) -> None:
    """text/plain that is HTML source is stored as readable text, not tags."""
    Client.objects.create(email="buyer@example.test", name="Buyer")
    raw = StdEmailMessage()
    raw["Message-ID"] = "<html-plain@t>"
    raw["From"] = "Buyer <buyer@example.test>"
    raw["To"] = "sales@hoocon.ru"
    raw["Subject"] = "HTML в plain"
    raw["Date"] = "Mon, 06 Oct 2026 10:00:00 +0300"
    raw.set_content(
        "<p>Здравствуйте!</p><p>Каталог:&nbsp;https://hoocon.ru/catalog</p>",
        subtype="plain",
    )
    _imap[21] = raw.as_bytes()

    fetch_inbound_email()

    row = EmailMessage.objects.get(message_id="<html-plain@t>")
    assert row.body == "Здравствуйте!\n\nКаталог: https://hoocon.ru/catalog"
    assert "<" not in row.body
    assert "&nbsp;" not in row.body


@pytest.mark.django_db
def test_fetch_dedup_by_message_id(_imap: dict[int, bytes]) -> None:
    """Same Message-ID fetched twice → single row, second run counts dup."""
    Client.objects.create(email="buyer@example.test", name="B")
    _imap[5] = _raw_email(message_id="<dup@t>")

    fetch_inbound_email()
    # Повторный poll: сервер отдаёт то же письмо (last_uid не защищает,
    # если курсор сброшен) — дедуп держит message_id unique.
    InboundMailboxState.objects.update(last_uid=0)
    report = fetch_inbound_email()

    assert report["duplicates"] == 1
    assert EmailMessage.objects.filter(message_id="<dup@t>").count() == 1


@pytest.mark.django_db
def test_fetch_links_thread_via_in_reply_to(_imap: dict[int, bytes]) -> None:
    """In-Reply-To → outbound message_id → lead of the thread."""
    client = Client.objects.create(email="buyer@example.test", name="B")
    lead = Lead.objects.create(
        lead_type=Lead.LeadType.RFQ,
        name="B",
        email="buyer@example.test",
        message="RFQ",
    )
    outbound = EmailMessage.objects.create(
        client=client,
        lead=lead,
        direction=EmailDirection.OUTBOUND,
        status=EmailStatus.SENT,
        to_email="buyer@example.test",
        subject="КП",
        body="…",
        message_id="<crm-email-7@hoocon.ru>",
    )
    _imap[3] = _raw_email(
        message_id="<reply@t>",
        in_reply_to="<crm-email-7@hoocon.ru>",
        subject="Re: КП",
    )

    fetch_inbound_email()

    row = EmailMessage.objects.get(message_id="<reply@t>")
    assert row.lead_id == lead.pk == outbound.lead_id


@pytest.mark.django_db
def test_fetch_links_lead_by_subject_ref(_imap: dict[int, bytes]) -> None:
    """Тема «Re: Заявка #N» → привязка к заявке N без треда."""
    Client.objects.create(email="buyer@example.test", name="B")
    lead = Lead.objects.create(
        lead_type=Lead.LeadType.CONSULTATION,
        name="B",
        email="buyer@example.test",
        message="Вопрос",
    )
    _imap[9] = _raw_email(
        message_id="<subj@t>",
        subject=f"Re: Заявка #{lead.pk} — уточнение",
    )

    fetch_inbound_email()

    row = EmailMessage.objects.get(message_id="<subj@t>")
    assert row.lead_id == lead.pk


@pytest.mark.django_db
def test_subject_ref_ignored_for_foreign_sender(_imap: dict[int, bytes]) -> None:
    """M20: «Заявка #N» от чужого адреса не попадает в чужую заявку."""
    Client.objects.create(email="buyer@example.test", name="B")
    lead = Lead.objects.create(
        lead_type=Lead.LeadType.CONSULTATION, name="B", email="buyer@example.test", message="Вопрос"
    )
    _imap[11] = _raw_email(
        message_id="<spoof@t>",
        from_addr="Злоумышленник <evil@attacker.test>",
        subject=f"Re: Заявка #{lead.pk}",
    )

    fetch_inbound_email()

    row = EmailMessage.objects.get(message_id="<spoof@t>")
    assert row.lead_id != lead.pk
    assert row.client.email == "evil@attacker.test"


@pytest.mark.django_db
def test_thread_reference_ignored_for_foreign_sender(_imap: dict[int, bytes]) -> None:
    """M20: утёкший Message-ID исходящего не привязывает письмо чужого отправителя."""
    owner = Client.objects.create(email="buyer@example.test", name="B")
    lead = Lead.objects.create(lead_type=Lead.LeadType.RFQ, name="B", email=owner.email, message="RFQ")
    EmailMessage.objects.create(
        client=owner,
        lead=lead,
        direction=EmailDirection.OUTBOUND,
        status=EmailStatus.SENT,
        to_email=owner.email,
        subject="КП",
        body="…",
        message_id="<leaked@hoocon.ru>",
    )
    _imap[12] = _raw_email(
        message_id="<spoof2@t>",
        from_addr="Злоумышленник <evil2@attacker.test>",
        in_reply_to="<leaked@hoocon.ru>",
        subject="Re: КП",
    )

    fetch_inbound_email()

    assert EmailMessage.objects.get(message_id="<spoof2@t>").lead_id != lead.pk


@pytest.mark.django_db
def test_fetch_unknown_sender_creates_client_and_lead(_imap: dict[int, bytes]) -> None:
    """Новый отправитель → Client + заявка-консультация (письмо не теряется)."""
    _imap[2] = _raw_email(
        message_id="<new@t>",
        from_addr="Новый Клиент <newbie@corp.test>",
        subject="Нужен привод",
    )

    fetch_inbound_email()

    row = EmailMessage.objects.get(message_id="<new@t>")
    assert row.client.email == "newbie@corp.test"
    assert row.lead_id is not None
    lead = row.lead
    assert lead is not None
    assert lead.lead_type == Lead.LeadType.CONSULTATION
    lead.refresh_from_db()
    assert lead.client_id == row.client_id  # сигнал привязал карточку


def _alexander_mailbox(settings: Any) -> Any:
    """Личный ящик Александра. Общий IMAP выключен, чтобы тест читал только его."""
    from accounts.models import StaffMailbox

    settings.IMAP_ENABLED = False
    owner = _staff_user("alexander")
    return StaffMailbox.objects.create(
        user=owner,
        imap_user="alexander@hoocon.ru",
        imap_password="app-not-secret",
        folder="Заявки",
    )


@pytest.mark.django_db
def test_manager_reply_arriving_before_the_client_joins_one_lead(
    _imap: dict[int, bytes],
    settings: Any,
) -> None:
    """Копия ответа в «Заявках» раньше письма клиента — одна заявка, не две.

    От кого — ящик менеджера, кому — клиент, In-Reply-To — письмо клиента.
    Заявка создаётся из письма клиента; ответ лежит в ней как исходящее.
    """
    _alexander_mailbox(settings)
    _imap[6] = _raw_email(
        message_id="<reply@yandex>",
        from_addr="Александр Шевченко <alexander@hoocon.ru>",
        to_addr="yurich@bk.ru",
        subject="Re: Запрос на аналоги",
        body="Антон Юрьевич, здравствуйте!",
        in_reply_to="<client@bk.ru>",
    )
    _imap[7] = _raw_email(
        message_id="<client@bk.ru>",
        from_addr="Тарасов <yurich@bk.ru>",
        to_addr="alexander@hoocon.ru",
        subject="Запрос на аналоги",
        body="Просим выставить КП",
    )

    fetch_inbound_email()

    assert not Client.objects.filter(email="alexander@hoocon.ru").exists()
    assert Lead.objects.count() == 1
    lead = Lead.objects.get()
    assert lead.email == "yurich@bk.ru"
    assert lead.lead_type == Lead.LeadType.CONSULTATION
    assert "Просим выставить КП" in lead.message
    assert "здравствуйте" not in lead.message
    incoming = EmailMessage.objects.get(message_id="<client@bk.ru>")
    reply = EmailMessage.objects.get(message_id="<reply@yandex>")
    assert incoming.direction == EmailDirection.INBOUND
    assert incoming.lead_id == lead.pk
    assert reply.direction == EmailDirection.OUTBOUND
    assert reply.status == EmailStatus.SENT
    assert reply.from_email == "alexander@hoocon.ru"
    assert reply.to_email == "yurich@bk.ru"
    assert reply.lead_id == lead.pk
    assert reply.client_id == incoming.client_id
    assert Activity.objects.filter(lead=lead, subject="Re: Запрос на аналоги").exists()


@pytest.mark.django_db
def test_manager_reply_waits_until_the_client_letter_arrives(
    _imap: dict[int, bytes],
    settings: Any,
) -> None:
    """Ответ менеджера без письма клиента в базе не открывает заявку.

    Адрес клиента ещё не существует. Копия ждёт без карточки менеджера.
    Следующий опрос забирает письмо клиента и собирает оба в одну заявку.
    """
    _alexander_mailbox(settings)
    _imap[6] = _raw_email(
        message_id="<reply@yandex>",
        from_addr="Александр Шевченко <alexander@hoocon.ru>",
        to_addr="yurich@bk.ru",
        subject="Re: Запрос на аналоги",
        body="Антон Юрьевич, здравствуйте!",
        in_reply_to="<client@bk.ru>",
    )

    fetch_inbound_email()

    assert Lead.objects.count() == 0
    assert not Client.objects.filter(email__in=["alexander@hoocon.ru", "yurich@bk.ru"]).exists()
    reply = EmailMessage.objects.get(message_id="<reply@yandex>")
    assert reply.client_id is None
    assert reply.lead_id is None
    assert reply.to_email == "yurich@bk.ru"

    _imap[7] = _raw_email(
        message_id="<client@bk.ru>",
        from_addr="Тарасов <yurich@bk.ru>",
        to_addr="alexander@hoocon.ru",
        subject="Запрос на аналоги",
        body="Просим выставить КП",
    )
    fetch_inbound_email()

    assert Lead.objects.count() == 1
    lead = Lead.objects.get()
    assert lead.email == "yurich@bk.ru"
    reply.refresh_from_db()
    assert reply.lead_id == lead.pk
    assert reply.client is not None
    assert reply.client.email == "yurich@bk.ru"


@pytest.mark.django_db
def test_known_manager_address_does_not_open_a_lead(_imap: dict[int, bytes]) -> None:
    """Письмо с адреса менеджера в общий ящик — не новая заявка-консультация."""
    manager = _staff_user("alexander")
    manager.email = "alexander@hoocon.ru"
    manager.save(update_fields=["email"])
    _imap[3] = _raw_email(
        message_id="<mgr@t>",
        from_addr="Александр Шевченко <alexander@hoocon.ru>",
        to_addr="yurich@bk.ru",
        subject="Re: Запрос на аналоги",
        body="Ответ клиенту",
    )

    fetch_inbound_email()

    assert Lead.objects.count() == 0
    assert not Client.objects.filter(email__in=["alexander@hoocon.ru", "yurich@bk.ru"]).exists()
    row = EmailMessage.objects.get(message_id="<mgr@t>")
    assert row.lead_id is None
    assert row.from_email == "alexander@hoocon.ru"
    assert row.to_email == "yurich@bk.ru"


@pytest.mark.django_db
def test_manager_copy_does_not_join_a_lead_by_subject_number(
    _imap: dict[int, bytes],
    settings: Any,
) -> None:
    """«Заявка #N» в теме своей копии не прикрепляет её к чужой заявке."""
    _alexander_mailbox(settings)
    buyer = Client.objects.create(email="buyer@example.test", name="B")
    lead = Lead.objects.create(
        lead_type=Lead.LeadType.CONSULTATION,
        name="B",
        email=buyer.email,
        message="Вопрос",
        client=buyer,
    )
    _imap[4] = _raw_email(
        message_id="<own-subject@t>",
        from_addr="Александр Шевченко <alexander@hoocon.ru>",
        to_addr="other@corp.test",
        subject=f"Re: Заявка #{lead.pk}",
        body="Это не ответ buyer",
    )

    fetch_inbound_email()

    assert Lead.objects.count() == 1
    row = EmailMessage.objects.get(message_id="<own-subject@t>")
    assert row.lead_id is None
    assert not Client.objects.filter(email="other@corp.test").exists()


@pytest.mark.django_db
def test_stranger_addressed_to_the_client_does_not_join_the_thread(
    _imap: dict[int, bytes],
) -> None:
    """Чужой From не становится ответом менеджера, даже если «кому» — клиент."""
    buyer = Client.objects.create(email="buyer@example.test", name="B")
    lead = Lead.objects.create(
        lead_type=Lead.LeadType.RFQ,
        name="B",
        email=buyer.email,
        message="RFQ",
        client=buyer,
    )
    EmailMessage.objects.create(
        client=buyer,
        lead=lead,
        direction=EmailDirection.OUTBOUND,
        status=EmailStatus.SENT,
        to_email=buyer.email,
        from_email="sales@hoocon.ru",
        subject="КП",
        body="…",
        message_id="<sent@hoocon.ru>",
    )
    _imap[8] = _raw_email(
        message_id="<spoof-to@t>",
        from_addr="Злоумышленник <evil@attacker.test>",
        to_addr=buyer.email,
        in_reply_to="<sent@hoocon.ru>",
        subject="Re: КП",
    )

    fetch_inbound_email()

    row = EmailMessage.objects.get(message_id="<spoof-to@t>")
    assert row.lead_id != lead.pk
    assert row.client.email == "evil@attacker.test"


def _requests_only() -> None:
    """Shared mailbox: new mail only when the subject is a consultation or a quote."""
    state = InboundMailboxState.get_solo()
    state.intake = MailIntake.REQUESTS
    state.intake_subjects = ""
    state.save(update_fields=["intake", "intake_subjects"])


@pytest.mark.django_db
def test_requests_intake_skips_ordinary_mail_and_keeps_a_quote_request(
    _imap: dict[int, bytes],
) -> None:
    """Обычное письмо из ящика не забирается. «Запрос» и отдельное «КП» — забираются."""
    _requests_only()
    _imap[4] = _raw_email(
        message_id="<addr@t>",
        from_addr="Светлана <svetlana@yandex.ru>",
        subject="Смена юр. адреса",
    )
    _imap[5] = _raw_email(
        message_id="<buy@t>",
        from_addr="Пётр <petr@corp.test>",
        subject="Покупка клапана",
    )
    _imap[6] = _raw_email(
        message_id="<ask@t>",
        from_addr="Тарасов <yurich@bk.ru>",
        subject="Запрос на аналоги сервоприводов",
        body="Просим выставить КП",
    )
    _imap[7] = _raw_email(
        message_id="<kp@t>",
        from_addr="Ольга <olga@corp.test>",
        subject="Нужно КП на склад",
    )

    fetch_inbound_email()

    assert not EmailMessage.objects.filter(message_id__in=["<addr@t>", "<buy@t>"]).exists()
    assert not Client.objects.filter(email__in=["svetlana@yandex.ru", "petr@corp.test"]).exists()
    assert Lead.objects.filter(email="yurich@bk.ru").exists()
    assert Lead.objects.filter(email="olga@corp.test").exists()
    assert InboundMailboxState.get_solo().last_uid == 7


@pytest.mark.django_db
@pytest.mark.parametrize("default_from", ["noreply@hoocon.ru", "Hoocon <noreply@hoocon.ru>"])
def test_noreply_lead_notice_does_not_open_a_lead(
    _imap: dict[int, bytes],
    settings: Any,
    default_from: str,
) -> None:
    """Служебное письмо noreply про заявку остаётся в ящике и не становится клиентом."""
    settings.DEFAULT_FROM_EMAIL = default_from
    _imap[8] = _raw_email(
        message_id="<lead-8-new@hoocon.ru>",
        from_addr="noreply <noreply@hoocon.ru>",
        subject="Новая заявка #8: Запрос КП от Иван",
        body="Поступила новая заявка с сайта Hoocon.",
    )
    _imap[9] = _raw_email(
        message_id="<lead-8-taken@hoocon.ru>",
        from_addr="noreply <noreply@hoocon.ru>",
        subject="Re: Новая заявка #8: Запрос КП от Иван",
        body="Заявка #8 уже в работе у Лариса.",
        in_reply_to="<lead-8-new@hoocon.ru>",
    )

    fetch_inbound_email()

    assert not Client.objects.filter(email="noreply@hoocon.ru").exists()
    assert not Lead.objects.filter(email="noreply@hoocon.ru").exists()
    assert not EmailMessage.objects.filter(from_email="noreply@hoocon.ru").exists()
    assert InboundMailboxState.get_solo().last_uid == 9


@pytest.mark.django_db
def test_reply_to_noreply_notice_does_not_seed_related_uids_in_requests_mode(
    _imap: dict[int, bytes],
    settings: Any,
) -> None:
    """Пропущенное письмо noreply не делает ответ клиента «связанным» в режиме заявок."""
    _requests_only()
    settings.DEFAULT_FROM_EMAIL = "noreply@hoocon.ru"
    _imap[8] = _raw_email(
        message_id="<lead-8-new@hoocon.ru>",
        from_addr="noreply <noreply@hoocon.ru>",
        subject="Новая заявка #8: Запрос КП от Иван",
        body="Поступила новая заявка с сайта Hoocon.",
    )
    _imap[9] = _raw_email(
        message_id="<partner-reply-8@corp.test>",
        from_addr="Partner <partner@corp.test>",
        subject="Re: Ок",
        body="Хорошо.",
        in_reply_to="<lead-8-new@hoocon.ru>",
    )

    fetch_inbound_email()

    assert Client.objects.count() == 0
    assert Lead.objects.count() == 0
    assert EmailMessage.objects.count() == 0
    assert InboundMailboxState.get_solo().last_uid == 9


@pytest.mark.django_db
def test_staff_reply_in_noreply_notice_thread_with_real_subject_is_skipped(
    _imap: dict[int, bytes],
    settings: Any,
) -> None:
    """Внутренний ответ менеджера в цепочке noreply не входит в CRM даже с темой заявки."""
    from django.contrib.auth import get_user_model

    _requests_only()
    settings.DEFAULT_FROM_EMAIL = "noreply@hoocon.ru"
    get_user_model().objects.create_user(
        username="alexander",
        email="alexander@hoocon.ru",
        password="password12",
        is_staff=True,
    )
    _imap[8] = _raw_email(
        message_id="<lead-8-new@hoocon.ru>",
        from_addr="noreply <noreply@hoocon.ru>",
        subject="Новая заявка #8: Запрос КП от Иван",
        body="Поступила новая заявка с сайта Hoocon.",
    )
    for uid, to_addr in ((9, "noreply@hoocon.ru"), (10, "sales@hoocon.ru")):
        _imap[uid] = _raw_email(
            message_id=f"<manager-reply-{uid}@hoocon.ru>",
            from_addr="Александр <alexander@hoocon.ru>",
            to_addr=to_addr,
            subject="Re: Новая заявка #8: Запрос КП от Иван",
            body="Принято.",
            in_reply_to="<lead-8-new@hoocon.ru>",
        )

    fetch_inbound_email()

    assert Client.objects.count() == 0
    assert Lead.objects.count() == 0
    assert EmailMessage.objects.count() == 0
    assert InboundMailboxState.get_solo().last_uid == 10


@pytest.mark.django_db
def test_outbound_copy_kept_when_default_from_matches_staff_mailbox(
    _imap: dict[int, bytes],
    settings: Any,
) -> None:
    """DEFAULT_FROM_EMAIL=sales не глотает реальную исходящую копию клиенту."""
    settings.DEFAULT_FROM_EMAIL = "sales@hoocon.ru"
    buyer = Client.objects.create(email="buyer@example.test", name="Buyer")
    EmailMessage.objects.create(
        client=buyer,
        direction=EmailDirection.INBOUND,
        status=EmailStatus.RECEIVED,
        to_email="sales@hoocon.ru",
        from_email=buyer.email,
        subject="КП",
        body="Просим цену.",
        message_id="<client-thread@example.test>",
    )
    _imap[8] = _raw_email(
        message_id="<lead-8-new@hoocon.ru>",
        from_addr="sales@hoocon.ru",
        to_addr="sales@hoocon.ru",
        subject="Новая заявка #8: Запрос КП от Иван",
        body="Поступила новая заявка с сайта Hoocon.",
    )
    _imap[9] = _raw_email(
        message_id="<outbound-buyer@hoocon.ru>",
        from_addr="sales@hoocon.ru",
        to_addr="buyer@example.test",
        subject="Re: КП",
        body="Отправляем коммерческое предложение.",
    )
    _imap[10] = _raw_email(
        message_id="<thread-copy@hoocon.ru>",
        from_addr="sales@hoocon.ru",
        to_addr="sales@hoocon.ru",
        subject="Re: КП",
        body="Внутренняя пометка в сохранённой цепочке.",
        in_reply_to="<client-thread@example.test>",
    )
    _imap[11] = _raw_email(
        message_id="<cc-copy@hoocon.ru>",
        from_addr="sales@hoocon.ru",
        to_addr="sales@hoocon.ru",
        cc_addr="buyer@example.test",
        subject="Re: КП",
        body="Копия клиенту в Cc.",
        in_reply_to="<client-thread@example.test>",
    )

    fetch_inbound_email()

    assert not EmailMessage.objects.filter(message_id="<lead-8-new@hoocon.ru>").exists()
    assert not Lead.objects.exists()
    row = EmailMessage.objects.get(message_id="<outbound-buyer@hoocon.ru>")
    assert row.direction == EmailDirection.OUTBOUND
    assert row.to_email == "buyer@example.test"
    assert row.client == buyer
    thread_copy = EmailMessage.objects.get(message_id="<thread-copy@hoocon.ru>")
    assert thread_copy.client == buyer
    cc_copy = EmailMessage.objects.get(message_id="<cc-copy@hoocon.ru>")
    assert cc_copy.direction == EmailDirection.OUTBOUND
    assert cc_copy.to_email == "buyer@example.test"
    assert cc_copy.client == buyer


@pytest.mark.django_db
def test_reply_without_request_words_is_kept_when_the_thread_is_in_crm(
    _imap: dict[int, bytes],
) -> None:
    """Ответ без слов «заявка/КП» забирается, если это продолжение письма в CRM."""
    _requests_only()
    buyer = Client.objects.create(email="buyer@example.test", name="B")
    lead = Lead.objects.create(
        lead_type=Lead.LeadType.RFQ,
        name="B",
        email=buyer.email,
        message="RFQ",
        client=buyer,
    )
    EmailMessage.objects.create(
        client=buyer,
        lead=lead,
        direction=EmailDirection.OUTBOUND,
        status=EmailStatus.SENT,
        to_email=buyer.email,
        from_email="sales@hoocon.ru",
        subject="КП",
        body="…",
        message_id="<sent@hoocon.ru>",
    )
    _imap[3] = _raw_email(
        message_id="<follow@t>",
        from_addr="Buyer <buyer@example.test>",
        subject="Уточнение по заслонке",
        in_reply_to="<sent@hoocon.ru>",
    )

    fetch_inbound_email()

    row = EmailMessage.objects.get(message_id="<follow@t>")
    assert row.lead_id == lead.pk


@pytest.mark.django_db
def test_bland_manager_reply_in_the_same_batch_follows_the_request(
    _imap: dict[int, bytes],
    settings: Any,
) -> None:
    """Ответ менеджера без ключевых слов в той же пачке берётся вместе с запросом клиента."""
    _alexander_mailbox(settings)
    _imap[6] = _raw_email(
        message_id="<reply@yandex>",
        from_addr="Александр Шевченко <alexander@hoocon.ru>",
        to_addr="yurich@bk.ru",
        subject="Уточнение по заслонке",
        body="Антон Юрьевич, уточните площадь.",
        in_reply_to="<client@bk.ru>",
    )
    _imap[7] = _raw_email(
        message_id="<client@bk.ru>",
        from_addr="Тарасов <yurich@bk.ru>",
        to_addr="alexander@hoocon.ru",
        subject="Запрос на аналоги",
        body="Просим выставить КП",
    )

    fetch_inbound_email()

    assert Lead.objects.count() == 1
    reply = EmailMessage.objects.get(message_id="<reply@yandex>")
    assert reply.lead_id == Lead.objects.get().pk
    assert reply.direction == EmailDirection.OUTBOUND


@pytest.mark.django_db
def test_mailbox_subject_list_replaces_the_standard_words(_imap: dict[int, bytes]) -> None:
    """Свой список слов заменяет стандартный: «запрос» больше не проходит, «счёт» проходит."""
    state = InboundMailboxState.get_solo()
    state.intake = MailIntake.REQUESTS
    state.intake_subjects = "счёт"
    state.save(update_fields=["intake", "intake_subjects"])
    _imap[2] = _raw_email(
        message_id="<ask@t>",
        from_addr="Тарасов <yurich@bk.ru>",
        subject="Запрос на аналоги",
    )
    _imap[3] = _raw_email(
        message_id="<bill@t>",
        from_addr="Ольга <olga@corp.test>",
        subject="Счет на приводы",
    )

    fetch_inbound_email()

    assert not EmailMessage.objects.filter(message_id="<ask@t>").exists()
    assert Lead.objects.filter(email="olga@corp.test").exists()


@pytest.mark.django_db
def test_threads_intake_does_not_open_a_lead_from_a_new_request(
    _imap: dict[int, bytes],
) -> None:
    """Режим «только продолжение» не заводит заявку из нового «Запроса»."""
    state = InboundMailboxState.get_solo()
    state.intake = MailIntake.THREADS
    state.save(update_fields=["intake"])
    _imap[2] = _raw_email(
        message_id="<ask@t>",
        from_addr="Тарасов <yurich@bk.ru>",
        subject="Запрос на аналоги",
    )

    fetch_inbound_email()

    assert Lead.objects.count() == 0
    assert not EmailMessage.objects.filter(message_id="<ask@t>").exists()
    assert InboundMailboxState.get_solo().last_uid == 2


@pytest.mark.django_db
def test_fetch_saves_attachment_in_private_media(
    _imap: dict[int, bytes],
    settings: Any,
) -> None:
    """Attachment → EmailAttachment; файл — вне public MEDIA_ROOT."""
    Client.objects.create(email="buyer@example.test", name="B")
    _imap[4] = _raw_email(
        message_id="<att@t>",
        attachment=("spec.xlsx", b"XLSXDATA"),
    )

    fetch_inbound_email()

    att = EmailAttachment.objects.get(email__message_id="<att@t>")
    assert att.filename == "spec.xlsx"
    assert att.size == len(b"XLSXDATA")
    assert "private_media" in att.file.path
    assert f"{settings.MEDIA_ROOT}/" not in att.file.path
    assert att.file.read() == b"XLSXDATA"


@pytest.mark.django_db
def test_fetch_skips_poison_message_and_advances_cursor(
    _imap: dict[int, bytes],
) -> None:
    """Письмо без From → error в отчёте, курсор всё равно двигается."""
    Client.objects.create(email="buyer@example.test", name="B")
    _imap[7] = _raw_email(message_id="<bad@t>", from_addr="")
    _imap[8] = _raw_email(message_id="<good@t>")

    report = fetch_inbound_email()

    assert report["errors"] == 1
    assert report["created"] == 1
    assert EmailMessage.objects.filter(message_id="<bad@t>").count() == 0
    assert InboundMailboxState.get_solo().last_uid == 8


def _flaky_fetch(monkeypatch: pytest.MonkeyPatch, *, uid: int, failures: int) -> None:
    """``_fetch_raw`` raises a network error for ``uid`` the first ``failures`` times."""
    from django.core.cache import cache

    from crm import imap_fetch

    cache.clear()
    real = imap_fetch._fetch_raw
    left = {"n": failures}

    def _fetch(conn: Any, current: int) -> bytes:
        if current == uid and left["n"] > 0:
            left["n"] -= 1
            raise OSError("connection reset")
        return real(conn, current)

    monkeypatch.setattr(imap_fetch, "_fetch_raw", _fetch)


@pytest.mark.django_db
def test_transient_error_keeps_cursor_before_failed_uid(
    _imap: dict[int, bytes], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Курсор уезжал за письмо при сетевой ошибке — письмо терялось навсегда."""
    Client.objects.create(email="buyer@example.test", name="B")
    _imap[6] = _raw_email(message_id="<six@t>")
    _imap[7] = _raw_email(message_id="<seven@t>")
    _imap[8] = _raw_email(message_id="<eight@t>")
    _flaky_fetch(monkeypatch, uid=7, failures=1)

    first = fetch_inbound_email()
    state = InboundMailboxState.get_solo()
    assert first["created"] == 1 and first["errors"] == 1
    assert state.last_uid == 6
    assert "UID 7" in state.last_error

    second = fetch_inbound_email()
    assert second["created"] == 2
    assert set(EmailMessage.objects.values_list("message_id", flat=True)) == {"<six@t>", "<seven@t>", "<eight@t>"}
    assert InboundMailboxState.get_solo().last_error == ""


@pytest.mark.django_db
def test_transient_error_gives_up_after_retries(_imap: dict[int, bytes], monkeypatch: pytest.MonkeyPatch) -> None:
    """Вечно падающий UID не блокирует ящик: после 3 попыток курсор идёт дальше."""
    Client.objects.create(email="buyer@example.test", name="B")
    _imap[7] = _raw_email(message_id="<stuck@t>")
    _imap[8] = _raw_email(message_id="<after@t>")
    _flaky_fetch(monkeypatch, uid=7, failures=99)

    fetch_inbound_email()
    fetch_inbound_email()
    assert InboundMailboxState.get_solo().last_uid == 0
    fetch_inbound_email()
    assert InboundMailboxState.get_solo().last_uid == 8
    assert EmailMessage.objects.filter(message_id="<after@t>").exists()


@pytest.mark.django_db
def test_long_message_id_stored_hashed_and_deduped(_imap: dict[int, bytes]) -> None:
    """Message-ID > 255 символов падал на INSERT, а курсор уходил дальше — письмо пропадало."""
    from crm.imap_fetch import normalize_message_id

    Client.objects.create(email="buyer@example.test", name="B")
    long_id = "<" + "x" * 300 + "@example.test>"
    _imap[3] = _raw_email(message_id=long_id, in_reply_to=long_id)

    assert fetch_inbound_email()["created"] == 1
    row = EmailMessage.objects.get()
    assert row.message_id == normalize_message_id(long_id)
    assert row.message_id.startswith("sha256:") and len(row.message_id) <= 255
    assert row.in_reply_to == row.message_id

    InboundMailboxState.objects.update(last_uid=0)
    assert fetch_inbound_email()["duplicates"] == 1
    assert normalize_message_id("<short@t>") == "<short@t>"


@pytest.mark.django_db
def test_fetch_disabled_returns_skipped(settings: Any) -> None:
    """IMAP_ENABLED=false → задача выходит без подключения."""
    settings.IMAP_ENABLED = False
    assert fetch_inbound_email() == {"skipped": 1}
    assert EmailMessage.objects.count() == 0


@pytest.mark.django_db
def test_beat_periodic_task_registered() -> None:
    """Миграция создаёт PeriodicTask — регресс на beat-расписание."""
    task = PeriodicTask.objects.get(name="crm.fetch_inbound_email")
    assert task.enabled is True
    assert task.task == "crm.fetch_inbound_email"


@pytest.mark.django_db
def test_stale_outbound_mail_has_its_own_periodic_task() -> None:
    """Сторож зависших исходящих не зависит от задачи входящей почты."""
    watchdog = PeriodicTask.objects.get(name="crm.requeue_stale_crm_emails")
    inbound = PeriodicTask.objects.get(name="crm.fetch_inbound_email")
    assert watchdog.enabled is True
    assert watchdog.task == "crm.requeue_stale_crm_emails"
    assert watchdog.task != inbound.task
    assert watchdog.interval is not None
    assert watchdog.interval.every == 15


@pytest.mark.django_db
def test_outbound_send_stamps_message_id() -> None:
    """Исходящее получает Message-ID — ключ будущего In-Reply-To клиента."""
    from crm.tasks import send_crm_email

    client = Client.objects.create(email="buyer@example.test", name="B")
    row = EmailMessage.objects.create(
        client=client,
        direction=EmailDirection.OUTBOUND,
        status=EmailStatus.QUEUED,
        to_email="buyer@example.test",
        from_email="noreply@hoocon.ru",
        subject="КП",
        body="…",
    )

    send_crm_email.run(row.pk)

    row.refresh_from_db()
    assert row.status == EmailStatus.SENT
    assert row.message_id.startswith("<")
    assert row.message_id.endswith(f".crm-email-{row.pk}@{row.from_email.split('@')[-1]}>")


@pytest.mark.django_db
def test_outbound_message_id_not_guessable() -> None:
    """M20: Message-ID исходящих случайный — по номеру письма его не угадать."""
    from crm.tasks import send_crm_email

    client = Client.objects.create(email="guess@example.test", name="B")
    ids = []
    for _ in range(2):
        row = EmailMessage.objects.create(
            client=client,
            direction=EmailDirection.OUTBOUND,
            status=EmailStatus.QUEUED,
            to_email=client.email,
            from_email="noreply@hoocon.ru",
            subject="КП",
            body="…",
        )
        send_crm_email.run(row.pk)
        row.refresh_from_db()
        assert row.message_id != f"<crm-email-{row.pk}@hoocon.ru>"
        ids.append(row.message_id)
    assert ids[0] != ids[1]


def _staff_user(username: str = "mgr") -> Any:
    """Staff user — владелец личного ящика."""
    from django.contrib.auth import get_user_model

    return get_user_model().objects.create_user(
        username=username,
        email=f"{username}@example.com",
        password="password12",
        is_staff=True,
    )


@pytest.mark.django_db
def test_staff_mailbox_fetched_when_env_disabled(
    _imap: dict[int, bytes],
    settings: Any,
) -> None:
    """Личный ящик менеджера опрашивается даже без общего IMAP_ENABLED."""
    from accounts.models import StaffMailbox

    settings.IMAP_ENABLED = False
    owner = _staff_user()
    mailbox = StaffMailbox.objects.create(
        user=owner,
        imap_user="ivan@hoocon.ru",
        imap_password="app-not-secret",
    )
    _imap[4] = _raw_email(
        message_id="<staff@t>",
        from_addr="Клиент <cl@corp.test>",
        subject="Запрос на привод",
    )

    report = fetch_inbound_email()

    assert report["created"] == 1
    row = EmailMessage.objects.get(message_id="<staff@t>")
    assert row.mailbox_id == mailbox.pk
    assert row.to_email == "ivan@hoocon.ru"
    # новый отправитель → заявка-консультация сразу на владельце ящика,
    # клиент тоже закрепляется за ним
    assert row.lead is not None
    assert row.lead.assignee_id == owner.pk
    assert row.client.assignee_id == owner.pk
    mailbox.refresh_from_db()
    assert mailbox.last_uid == 4


@pytest.mark.django_db
def test_cyrillic_folder_is_selected_and_a_folder_change_resets_the_cursor(
    _imap: dict[int, bytes],
    settings: Any,
) -> None:
    """«Заявки» is sent as IMAP UTF-7. Switching folders does not keep the old UID."""
    from accounts.models import StaffMailbox
    from crm.imap_fetch import encode_imap_utf7

    settings.IMAP_ENABLED = False
    encoded = encode_imap_utf7("Заявки")
    assert encoded.isascii()
    assert encoded.startswith("&")
    assert encode_imap_utf7("INBOX") == "INBOX"

    owner = _staff_user("zayavki")
    mailbox = StaffMailbox.objects.create(
        user=owner,
        imap_user="alexander@hoocon.ru",
        imap_password="app-not-secret",
        folder="INBOX",
        last_uid=265,
        last_error="UnicodeEncodeError",
    )
    mailbox.folder = "Заявки"
    mailbox.save()
    mailbox.refresh_from_db()
    assert mailbox.last_uid == 0
    assert mailbox.last_error == ""

    _imap[3] = _raw_email(
        message_id="<zayavki@t>",
        from_addr="Клиент <cl@corp.test>",
        subject="Заявка из папки",
    )
    report = fetch_inbound_email()

    assert _FakeIMAP.selected == [encoded]
    assert report["created"] == 1
    assert EmailMessage.objects.filter(message_id="<zayavki@t>").exists()


@pytest.mark.django_db
def test_each_enabled_staff_mailbox_selects_its_own_folder(
    _imap: dict[int, bytes],
    settings: Any,
) -> None:
    """Каждый личный ящик открывает свою папку IMAP, не общий INBOX."""
    from accounts.models import StaffMailbox
    from crm.imap_fetch import encode_imap_utf7

    settings.IMAP_ENABLED = False
    StaffMailbox.objects.create(
        user=_staff_user("mgr-inbox"),
        imap_user="inbox@hoocon.ru",
        imap_password="app-not-secret",
        folder="INBOX",
    )
    StaffMailbox.objects.create(
        user=_staff_user("mgr-zayavki"),
        imap_user="zayavki@hoocon.ru",
        imap_password="app-not-secret",
        folder="Заявки",
    )

    fetch_inbound_email()

    assert _FakeIMAP.selected == ["INBOX", encode_imap_utf7("Заявки")]


@pytest.mark.django_db
def test_same_message_in_two_boxes_deduped(
    _imap: dict[int, bytes],
) -> None:
    """Письмо в общем и личном ящике → одна строка (дедуп по Message-ID)."""
    from accounts.models import StaffMailbox

    StaffMailbox.objects.create(
        user=_staff_user(),
        imap_user="ivan@hoocon.ru",
        imap_password="app-not-secret",
        intake=MailIntake.ALL,
    )
    Client.objects.create(email="buyer@example.test", name="B")
    _imap[6] = _raw_email(message_id="<both@t>")

    report = fetch_inbound_email()

    assert report["seen"] == 2
    assert report["created"] == 1
    assert report["duplicates"] == 1
    assert EmailMessage.objects.filter(message_id="<both@t>").count() == 1


@pytest.mark.django_db
def test_broken_mailbox_does_not_block_others(
    _imap: dict[int, bytes],
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ошибка логина в один ящик → last_error там, остальные работают."""
    from accounts.models import StaffMailbox

    settings.IMAP_ENABLED = False
    bad = StaffMailbox.objects.create(
        user=_staff_user("bad"),
        imap_user="bad@hoocon.ru",
        imap_password="expired",
    )
    good = StaffMailbox.objects.create(
        user=_staff_user("good"),
        imap_user="good@hoocon.ru",
        imap_password="app-not-secret",
        intake=MailIntake.ALL,
    )
    monkeypatch.setattr(_FakeIMAP, "fail_logins", {"bad@hoocon.ru"})
    _imap[3] = _raw_email(message_id="<ok@t>")

    report = fetch_inbound_email()

    assert report["errors"] == 1
    assert report["created"] == 1
    assert EmailMessage.objects.get(message_id="<ok@t>").mailbox_id == good.pk
    bad.refresh_from_db()
    good.refresh_from_db()
    assert bad.last_error  # ошибка записана на ящике
    assert bad.last_uid == 0
    assert good.last_uid == 3
    assert good.last_error == ""


@pytest.mark.django_db
def test_disabled_staff_mailbox_skipped(
    _imap: dict[int, bytes],
    settings: Any,
) -> None:
    """is_enabled=False → ящик не опрашивается, ничего не создаётся."""
    from accounts.models import StaffMailbox

    settings.IMAP_ENABLED = False
    StaffMailbox.objects.create(
        user=_staff_user(),
        imap_user="ivan@hoocon.ru",
        imap_password="app-not-secret",
        is_enabled=False,
    )
    _imap[1] = _raw_email(message_id="<off@t>")

    assert fetch_inbound_email() == {"skipped": 1}
    assert EmailMessage.objects.count() == 0


@pytest.mark.django_db
def test_mailbox_scope_owner_sees_own_mail(
    _imap: dict[int, bytes],
    settings: Any,
) -> None:
    """Менеджер видит входящие из своего ящика через scope_emails."""
    from accounts.models import StaffMailbox
    from crm.services import scope_emails_for_manager

    settings.IMAP_ENABLED = False
    owner = _staff_user("owner")
    other = _staff_user("other")
    mailbox = StaffMailbox.objects.create(
        user=owner,
        imap_user="owner@hoocon.ru",
        imap_password="p",
        intake=MailIntake.ALL,
    )
    Client.objects.create(email="buyer@example.test", name="B")
    _imap[5] = _raw_email(message_id="<own@t>")
    fetch_inbound_email()
    row = EmailMessage.objects.get(message_id="<own@t>")
    assert row.mailbox_id == mailbox.pk

    assert row in scope_emails_for_manager(EmailMessage.objects.all(), owner)
    assert row not in scope_emails_for_manager(EmailMessage.objects.all(), other)


@pytest.mark.django_db
def test_new_client_company_guessed_from_corporate_domain(
    _imap: dict[int, bytes],
) -> None:
    """Корпоративный домен → company карточки; бесплатный — нет.

    company_key карточки тогда матчится owner-правилами (pinned-rule /
    sticky-владелец), а менеджер при необходимости правит юрлицо руками.
    """
    _imap[1] = _raw_email(
        message_id="<corp@t>",
        from_addr="Иван <i.petrov@romashka.test>",
    )
    _imap[2] = _raw_email(
        message_id="<free@t>",
        from_addr="Петя <petr@gmail.com>",
    )

    fetch_inbound_email()

    corp = EmailMessage.objects.get(message_id="<corp@t>")
    free = EmailMessage.objects.get(message_id="<free@t>")
    assert corp.client.company == "romashka.test"
    assert corp.client.company_key == "romashka.test"
    assert corp.lead is not None
    corp.lead.refresh_from_db()
    assert corp.lead.company == "romashka.test"  # заявка тоже с компанией
    assert free.client.company == ""


@pytest.mark.django_db
def test_env_box_routes_via_canonical_pipeline(
    _imap: dict[int, bytes],
    django_capture_on_commit_callbacks: object,
) -> None:
    """Общий ящик + новый отправитель остаётся без ответственного.

    Письмо на sales предлагает «Взять». Круговая очередь на входящие не ставит
    менеджера и не закрепляет карточку клиента.
    """
    from unittest.mock import patch

    from django.contrib.auth.models import Group

    from accounts.roles import GROUP_MANAGER
    from sitesettings.models import SiteSettings

    group = Group.objects.get(name=GROUP_MANAGER)
    m1 = _staff_user("m1")
    m2 = _staff_user("m2")
    m1.groups.add(group)
    m2.groups.add(group)
    site = SiteSettings.load()
    site.lead_routing_mode = SiteSettings.LeadRoutingMode.ASSIGN_MANAGER
    site.lead_rr_last_user = None
    site.save(update_fields=["lead_routing_mode", "lead_rr_last_user", "updated_at"])
    _imap[1] = _raw_email(message_id="<d1@t>", from_addr="Новый <n1@alpha.test>")
    _imap[2] = _raw_email(message_id="<d2@t>", from_addr="Другой <n2@beta.test>")

    with (
        patch("leads.tasks.send_lead_notification.delay") as notify,
        django_capture_on_commit_callbacks(execute=True),
    ):
        fetch_inbound_email()

    row1 = EmailMessage.objects.get(message_id="<d1@t>")
    row2 = EmailMessage.objects.get(message_id="<d2@t>")
    assert row1.lead is not None and row2.lead is not None
    assert row1.lead.assignee_id is None
    assert row1.client.assignee_id is None
    assert row2.lead.assignee_id is None
    assert {call.args[0] for call in notify.call_args_list} == {row1.lead.pk, row2.lead.pk}


@pytest.mark.django_db
def test_routing_off_keeps_shared_pool(
    _imap: dict[int, bytes],
) -> None:
    """lead_routing_mode=off (дефолт) → заявка в общий пул (assignee=None)."""
    _imap[1] = _raw_email(message_id="<np@t>", from_addr="Новый <n@corp.test>")

    fetch_inbound_email()

    row = EmailMessage.objects.get(message_id="<np@t>")
    assert row.lead is not None
    assert row.lead.assignee_id is None


@pytest.mark.django_db
def test_mailbox_form_keeps_password_on_empty_input() -> None:
    """Пустое поле пароля в Admin-форме не затирает сохранённый пароль."""
    from accounts.forms import StaffMailboxForm
    from accounts.models import StaffMailbox

    mailbox = StaffMailbox.objects.create(
        user=_staff_user(),
        imap_user="ivan@hoocon.ru",
        imap_password="old-not-secret",
    )
    form = StaffMailboxForm(
        data={
            "user": str(mailbox.user_id),
            "imap_user": "ivan@hoocon.ru",
            "imap_password": "",
            "folder": "INBOX",
            "intake": MailIntake.REQUESTS,
            "intake_subjects": "",
            "smtp_host": "smtp.yandex.ru",
            "smtp_port": "465",
            "smtp_use_ssl": "on",
            "is_enabled": "on",
            "last_uid": "0",
        },
        instance=mailbox,
    )
    assert form.is_valid(), form.errors
    saved = form.save()
    assert saved.imap_password_plain == "old-not-secret"
    assert saved.imap_password != "old-not-secret"


@pytest.mark.django_db
def test_mailbox_password_roundtrip_survives_save() -> None:
    """Plain app passwords are encrypted at rest and decrypt for IMAP."""
    from accounts.mailbox_secrets import decrypt_mailbox_secret, encrypt_mailbox_secret
    from accounts.models import StaffMailbox

    mailbox = StaffMailbox.objects.create(
        user=_staff_user(),
        imap_user="roundtrip@hoocon.ru",
        imap_password="app-not-secret-1",
    )
    mailbox.refresh_from_db()
    assert mailbox.imap_password.startswith("fernet1:")
    assert decrypt_mailbox_secret(mailbox.imap_password) == "app-not-secret-1"
    assert encrypt_mailbox_secret(mailbox.imap_password) == mailbox.imap_password


@pytest.mark.django_db
def test_mailbox_password_unreadable_from_db_dump() -> None:
    """Регресс: signing.dumps — это base64, пароль читался из дампа БД без ключа."""
    import base64

    from accounts.models import StaffMailbox

    mailbox = StaffMailbox.objects.create(
        user=_staff_user(),
        imap_user="dump@hoocon.ru",
        imap_password="app-not-secret-2",
    )
    stored = StaffMailbox.objects.values_list("imap_password", flat=True).get(pk=mailbox.pk)
    token = stored.split(":", 1)[1]
    blob = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
    assert b"app-not-secret-2" not in blob
    assert "app-not-secret-2" not in stored


@pytest.mark.django_db
def test_legacy_signed_mailbox_password_upgrades_on_save() -> None:
    """Старые строки signed1: читаются и при сохранении переходят на Fernet."""
    from django.core.signing import dumps

    from accounts.mailbox_secrets import decrypt_mailbox_secret
    from accounts.models import StaffMailbox

    legacy = "signed1:" + dumps("legacy-pass", salt="hoocon.staff-mailbox.imap", compress=True)
    assert decrypt_mailbox_secret(legacy) == "legacy-pass"
    mailbox = StaffMailbox.objects.create(user=_staff_user(), imap_user="l@hoocon.ru", imap_password=legacy)
    mailbox.refresh_from_db()
    assert mailbox.imap_password.startswith("fernet1:")
    assert mailbox.imap_password_plain == "legacy-pass"


def test_legacy_signed_bad_signature_preserved_not_wiped() -> None:
    """Bugbot: rotated SECRET_KEY made _decode_legacy return '' → encrypt persisted ''."""
    from accounts.mailbox_secrets import encrypt_mailbox_secret

    corrupted = "signed1:INVALID_PAYLOAD_THAT_CANNOT_VERIFY"
    result = encrypt_mailbox_secret(corrupted)
    assert result == corrupted, "Bad-signature legacy token must stay intact, not become ''"


def test_mailbox_password_uses_explicit_key(settings: Any) -> None:
    """MAILBOX_ENCRYPTION_KEY отделяет ключ ящиков от SECRET_KEY."""
    from cryptography.fernet import Fernet

    from accounts.mailbox_secrets import decrypt_mailbox_secret, encrypt_mailbox_secret

    settings.MAILBOX_ENCRYPTION_KEY = Fernet.generate_key().decode()
    sealed = encrypt_mailbox_secret("k-pass")
    assert decrypt_mailbox_secret(sealed) == "k-pass"
    settings.MAILBOX_ENCRYPTION_KEY = Fernet.generate_key().decode()
    assert decrypt_mailbox_secret(sealed) == ""


class _FakeConnection:
    """SMTP backend stub: captures sent messages."""

    def __init__(self) -> None:
        self.sent: list[Any] = []

    def send_messages(self, messages: list[Any]) -> int:
        self.sent.extend(messages)
        return len(messages)


@pytest.mark.django_db
def test_outbound_sends_via_personal_smtp(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Письмо с mailbox → отправка через SMTP-креды этого ящика.

    From принудительно = адрес ящика (Яндекс отклоняет чужой From),
    ответ клиента по In-Reply-To придёт в тот же личный ящик.
    """
    from accounts.models import StaffMailbox
    from crm.tasks import send_crm_email

    owner = _staff_user("ivan")
    mailbox = StaffMailbox.objects.create(
        user=owner,
        imap_user="ivan@hoocon.ru",
        imap_password="app-not-secret",
        smtp_host="smtp.test",
        smtp_port=587,
        smtp_use_ssl=False,
    )
    client = Client.objects.create(email="buyer@example.test", name="B")
    row = EmailMessage.objects.create(
        client=client,
        mailbox=mailbox,
        direction=EmailDirection.OUTBOUND,
        status=EmailStatus.QUEUED,
        to_email="buyer@example.test",
        from_email="noreply@hoocon.ru",
        subject="КП",
        body="…",
    )
    conn = _FakeConnection()
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "crm.tasks.get_connection",
        lambda **kw: calls.append(kw) or conn,
    )

    send_crm_email.run(row.pk)

    assert calls == [
        {
            "host": "smtp.test",
            "port": 587,
            "username": "ivan@hoocon.ru",
            "password": "app-not-secret",
            "use_ssl": False,
            "use_tls": True,
            "timeout": django_settings.EMAIL_TIMEOUT,
            "fail_silently": False,
        }
    ]
    assert len(conn.sent) == 1
    sent = conn.sent[0]
    assert sent.from_email == "ivan@hoocon.ru"
    row.refresh_from_db()
    assert row.from_email == "ivan@hoocon.ru"  # в досье — реальный отправитель
    assert row.status == EmailStatus.SENT


@pytest.mark.django_db
def test_outbound_without_mailbox_uses_default_backend(
    monkeypatch: pytest.MonkeyPatch,
    settings: Any,
) -> None:
    """Без mailbox → личный get_connection не вызывается, общий backend."""
    from django.core import mail as dj_mail

    from crm.tasks import send_crm_email

    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    client = Client.objects.create(email="buyer@example.test", name="B")
    row = EmailMessage.objects.create(
        client=client,
        direction=EmailDirection.OUTBOUND,
        status=EmailStatus.QUEUED,
        to_email="buyer@example.test",
        from_email="noreply@hoocon.ru",
        subject="КП",
        body="…",
    )
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "crm.tasks.get_connection",
        lambda **kw: calls.append(kw),
    )

    send_crm_email.run(row.pk)

    assert calls == []  # личное подключение не строилось
    assert len(dj_mail.outbox) == 1
    row.refresh_from_db()
    assert row.status == EmailStatus.SENT


@pytest.mark.django_db
def test_create_outbound_uses_author_mailbox(settings) -> None:
    """create_outbound_email: у автора с ящиком From = его адрес + mailbox."""
    from accounts.models import StaffMailbox
    from crm.services import create_outbound_email

    settings.DEFAULT_FROM_EMAIL = "sales@hoocon.ru"

    owner = _staff_user("ivan2")
    mailbox = StaffMailbox.objects.create(
        user=owner,
        imap_user="ivan2@hoocon.ru",
        imap_password="app-not-secret",
    )
    stranger = _staff_user("petr")  # без ящика — общий отправитель
    client = Client.objects.create(email="buyer@example.test", name="B")

    own = create_outbound_email(
        client=client,
        subject="КП",
        body="…",
        author=owner,
        send_now=False,
    )
    shared = create_outbound_email(
        client=client,
        subject="КП2",
        body="…",
        author=stranger,
        send_now=False,
    )

    assert own.mailbox_id == mailbox.pk
    assert own.from_email == "ivan2@hoocon.ru"
    assert shared.mailbox_id is None
    assert shared.from_email == "sales@hoocon.ru"  # общий DEFAULT_FROM_EMAIL


@pytest.mark.django_db
def test_lead_reply_via_own_mailbox_no_bcc(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ответ из личного ящика менеджера → без BCC себе.

    Копия и так лежит в «Отправленных» этого ящика; BCC создал бы
    дубль во «Входящих».
    """
    from accounts.models import StaffMailbox
    from crm.tasks import send_crm_email

    owner = _staff_user("bcc-own")
    mailbox = StaffMailbox.objects.create(
        user=owner,
        imap_user="bcc-own@hoocon.ru",
        imap_password="x-not-secret",
        smtp_host="smtp.test",
        smtp_port=587,
        smtp_use_ssl=False,
    )
    client = Client.objects.create(email="buyer@example.test", name="B")
    lead = Lead.objects.create(
        lead_type=Lead.LeadType.RFQ,
        name="B",
        email="buyer@example.test",
        message="RFQ",
    )
    row = EmailMessage.objects.create(
        client=client,
        lead=lead,
        mailbox=mailbox,
        direction=EmailDirection.OUTBOUND,
        status=EmailStatus.QUEUED,
        to_email="buyer@example.test",
        from_email="noreply@hoocon.ru",
        reply_to_email="bcc-own@hoocon.ru",
        subject="Ответ",
        body="…",
    )
    conn = _FakeConnection()
    monkeypatch.setattr("crm.tasks.get_connection", lambda **kw: conn)

    send_crm_email.run(row.pk)

    assert len(conn.sent) == 1
    sent = conn.sent[0]
    assert sent.from_email == "bcc-own@hoocon.ru"
    assert sent.reply_to == ["bcc-own@hoocon.ru"]
    assert not sent.bcc  # менеджеру дубля в «Входящие» не уходит


@pytest.mark.django_db
def test_lead_reply_via_shared_mailbox_bcc_manager(
    monkeypatch: pytest.MonkeyPatch,
    settings: Any,
) -> None:
    """Ответ через общий ящик → ровно один BCC менеджеру.

    Тред стартует в его ящике одной копией; повторная выборка IMAP
    отсекается дедупом по message_id.
    """
    from django.core import mail as dj_mail

    from crm.tasks import send_crm_email

    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    client = Client.objects.create(email="buyer@example.test", name="B")
    lead = Lead.objects.create(
        lead_type=Lead.LeadType.RFQ,
        name="B",
        email="buyer@example.test",
        message="RFQ",
    )
    row = EmailMessage.objects.create(
        client=client,
        lead=lead,
        direction=EmailDirection.OUTBOUND,
        status=EmailStatus.QUEUED,
        to_email="buyer@example.test",
        from_email="noreply@hoocon.ru",
        reply_to_email="mgr@hoocon.ru",
        subject="Ответ",
        body="…",
    )

    send_crm_email.run(row.pk)

    assert len(dj_mail.outbox) == 1
    sent = dj_mail.outbox[0]
    assert sent.bcc == ["mgr@hoocon.ru"]  # одна копия, не массив дублей
    assert sent.reply_to == ["mgr@hoocon.ru"]


@pytest.mark.django_db
def test_lead_reply_no_bcc_when_reply_to_is_client(
    monkeypatch: pytest.MonkeyPatch,
    settings: Any,
) -> None:
    """reply_to == адресу клиента → BCC не ставится (не дублируем клиенту)."""
    from django.core import mail as dj_mail

    from crm.tasks import send_crm_email

    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    client = Client.objects.create(email="buyer@example.test", name="B")
    lead = Lead.objects.create(
        lead_type=Lead.LeadType.RFQ,
        name="B",
        email="buyer@example.test",
        message="RFQ",
    )
    row = EmailMessage.objects.create(
        client=client,
        lead=lead,
        direction=EmailDirection.OUTBOUND,
        status=EmailStatus.QUEUED,
        to_email="buyer@example.test",
        from_email="noreply@hoocon.ru",
        reply_to_email="buyer@example.test",
        subject="Ответ",
        body="…",
    )

    send_crm_email.run(row.pk)

    assert len(dj_mail.outbox) == 1
    assert not dj_mail.outbox[0].bcc


@pytest.mark.django_db
def test_imap_connect_uses_timeout(_imap: dict[int, bytes], settings: Any) -> None:
    """M35: IMAP без timeout вешал воркер Celery навсегда (concurrency 2 → OTP/чат стоят)."""
    settings.IMAP_TIMEOUT = 17
    fetch_inbound_email()
    assert _IMAP_CONNECT_TIMEOUTS == [17]


@pytest.mark.django_db
def test_fetch_task_skips_when_previous_run_holds_lock(_imap: dict[int, bytes]) -> None:
    """M35: медленный опрос IMAP не перекрывается следующим запуском beat."""
    from django.core.cache import cache

    from crm.tasks import _IMAP_FETCH_LOCK
    from crm.tasks import fetch_inbound_email as fetch_task

    cache.add(_IMAP_FETCH_LOCK, 1, timeout=60)
    try:
        assert fetch_task.run() == "locked"
        assert _IMAP_CONNECT_TIMEOUTS == []
    finally:
        cache.delete(_IMAP_FETCH_LOCK)

    assert fetch_task.run().startswith("seen=")
    assert cache.get(_IMAP_FETCH_LOCK) is None


@pytest.mark.django_db
def test_personal_smtp_connection_has_timeout(settings: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """M35: личный SMTP менеджера тоже с timeout (EMAIL_TIMEOUT)."""
    from accounts.models import StaffMailbox
    from crm.tasks import _smtp_connection_for

    settings.EMAIL_TIMEOUT = 23
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr("crm.tasks.get_connection", lambda **kw: calls.append(kw) or object())
    user = _staff_user("smtp-mgr")
    box = StaffMailbox.objects.create(
        user=user, imap_user="mgr@hoocon.ru", imap_password="pw", smtp_host="smtp.test", smtp_port=465
    )
    row = EmailMessage(mailbox=box, direction=EmailDirection.OUTBOUND, to_email="c@x.test")

    assert _smtp_connection_for(row) is not None
    assert calls[0]["timeout"] == 23


def test_celery_has_global_time_limits() -> None:
    """M35: глобальные soft/hard лимиты задач подхватываются приложением Celery."""
    from config.celery import app

    assert app.conf.task_soft_time_limit and app.conf.task_time_limit
    assert app.conf.task_soft_time_limit < app.conf.task_time_limit


@pytest.mark.django_db
def test_existing_client_company_filled_from_verified_lead(
    _imap: dict[int, bytes],
) -> None:
    """Пустая «Компания» добирается из верифицированной заявки этого email.

    Прод-симптом: у контакта merge не прошёл (verify-flip по update()),
    письма шли, поле висело пустым — карточки компании не было.
    """
    from crm.models import CompanyMember

    client = Client.objects.create(email="svetlana@yandex.ru", name="Svetlana")
    lead = Lead.objects.create(
        email="svetlana@yandex.ru",
        name="Светлана",
        company='ООО "ВВК"',
        message="Реквизиты",
    )
    # Verify-flip через update() — merge в карточку не запускался.
    Lead.objects.filter(pk=lead.pk).update(contact_verified=True)
    client.refresh_from_db()
    assert client.company == ""

    _imap[1] = _raw_email(
        message_id="<enrich-lead@t>",
        from_addr="Svetlana <svetlana@yandex.ru>",
        body="Добрый день!",
    )
    fetch_inbound_email()

    client.refresh_from_db()
    assert client.company == 'ООО "ВВК"'
    assert client.company_ref is not None
    assert client.company_ref.name == 'ООО "ВВК"'
    assert CompanyMember.objects.filter(company=client.company_ref, client=client).exists()


@pytest.mark.django_db
def test_existing_client_company_guessed_from_signature(
    _imap: dict[int, bytes],
) -> None:
    """Подпись «ООО "СпецКомлект-С"» — источник, когда заявки молчат (кейс Тарасова)."""
    client = Client.objects.create(email="t196@yandex.ru", name="Тарасов")
    _imap[1] = _raw_email(
        message_id="<sig@t>",
        from_addr="Тарасов <t196@yandex.ru>",
        subject="Запрос на приводы",
        body=('Просим цены на H8205.\n\nС уважением,\nТарасов Антон Юрьевич\nООО "СпецКомлект-С"\n+7 900 300-20-01'),
    )
    fetch_inbound_email()

    client.refresh_from_db()
    assert client.company == "ООО «СпецКомлект-С»"
    assert client.company_ref is not None


@pytest.mark.django_db
def test_existing_client_company_guessed_from_subject(
    _imap: dict[int, bytes],
) -> None:
    """Тема «Смена юр. адреса ООО "ВВК"» отдаёт юрлицо — прод-кейс Светланы."""
    client = Client.objects.create(email="svet@yandex.ru", name="S")
    _imap[1] = _raw_email(
        message_id="<subj@t>",
        from_addr="S <svet@yandex.ru>",
        subject='Смена юр. адреса ООО "ВВК"',
        body="Добрый день! Отправляю новые реквизиты.",
    )
    fetch_inbound_email()

    client.refresh_from_db()
    assert client.company == "ООО «ВВК»"


@pytest.mark.django_db
def test_existing_client_company_never_overwritten(
    _imap: dict[int, bytes],
) -> None:
    """Заполненное вручную «ООО "Старое"» угадывание не трогает."""
    client = Client.objects.create(email="keep@mail.ru", name="K", company='ООО "Старое"')
    _imap[1] = _raw_email(
        message_id="<keep@t>",
        from_addr="K <keep@mail.ru>",
        body='С уважением,\nООО "Другое"',
    )
    fetch_inbound_email()

    client.refresh_from_db()
    assert client.company == 'ООО "Старое"'


@pytest.mark.django_db
def test_existing_client_without_hints_gets_clarify_note(
    _imap: dict[int, bytes],
) -> None:
    """Ни заявок, ни подписи — в заметках одна строка «уточнить компанию»."""
    client = Client.objects.create(email="quiet@gmail.com", name="Q")
    _imap[1] = _raw_email(
        message_id="<quiet@t>",
        from_addr="Q <quiet@gmail.com>",
        body="Здравствуйте, есть вопрос по ценам.",
    )
    _imap[2] = _raw_email(
        message_id="<quiet2@t>",
        from_addr="Q <quiet@gmail.com>",
        subject="Ещё вопрос",
        body="И ещё один вопрос.",
    )
    fetch_inbound_email()

    client.refresh_from_db()
    assert client.company == ""
    assert client.notes.casefold().count("уточнить") == 1


@pytest.mark.django_db
def test_mid_body_org_mention_does_not_become_company(
    _imap: dict[int, bytes],
) -> None:
    """Упоминание третьей стороны в тексте — не повод для карточки."""
    client = Client.objects.create(email="mid@mail.ru", name="M")
    _imap[1] = _raw_email(
        message_id="<mid@t>",
        from_addr="M <mid@mail.ru>",
        body=('Мы работаем с ООО "Рога" по этому проекту.\nПришлите цены на 8100 и H8205.\nИван'),
    )
    fetch_inbound_email()

    client.refresh_from_db()
    assert client.company == ""


@pytest.mark.django_db
def test_new_client_company_from_signature_when_domain_free(
    _imap: dict[int, bytes],
) -> None:
    """Новый отправитель с бесплатного домена: компанию даёт подпись."""
    _imap[1] = _raw_email(
        message_id="<new-sig@t>",
        from_addr="Ольга <olga.vvk@yandex.ru>",
        body="Просим КП.\n\nС уважением,\nОльга\nООО «ВВК»",
    )
    fetch_inbound_email()

    row = EmailMessage.objects.get(message_id="<new-sig@t>")
    assert row.client.company == "ООО «ВВК»"
    assert row.client.company_ref is not None
    row.lead.refresh_from_db()
    assert row.lead.company == "ООО «ВВК»"  # заявка тоже с компанией

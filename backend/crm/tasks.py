"""Celery tasks for CRM email: outbound send + inbound IMAP fetch."""

from __future__ import annotations

from email.utils import make_msgid
from typing import Any, cast

from celery import shared_task
from django.conf import settings
from django.core.mail import EmailMessage as DjangoEmailMessage
from django.core.mail import EmailMultiAlternatives, get_connection, send_mail

from config.logging_utils import setup_logger
from crm.email_body import html_email_to_plain, is_html_email_body
from crm.models import EmailMessage, EmailStatus

logger = setup_logger("hoocon.crm")

# A QUEUED row still inside this window is in flight. Older QUEUED rows are
# re-queued: the worker died before it claimed the send. SENDING is left
# alone — SMTP may already have accepted the message.
_EMAIL_SEND_STAMP = "crm:email-send:{pk}"
_EMAIL_SEND_STAMP_TTL = 24 * 60 * 60
_EMAIL_SEND_STALE_SECONDS = 20 * 60


def note_email_enqueued(email_id: int) -> None:
    """Remember when this QUEUED row was handed to the broker."""
    from django.core.cache import cache
    from django.utils import timezone

    cache.set(
        _EMAIL_SEND_STAMP.format(pk=email_id),
        timezone.now().timestamp(),
        timeout=_EMAIL_SEND_STAMP_TTL,
    )


def email_send_is_stale(email_id: int) -> bool:
    """True when nobody enqueued this id inside the in-flight window."""
    from django.core.cache import cache
    from django.utils import timezone

    stamped = cache.get(_EMAIL_SEND_STAMP.format(pk=email_id))
    if stamped is None:
        return True
    return timezone.now().timestamp() - float(stamped) >= _EMAIL_SEND_STALE_SECONDS


def requeue_stale_crm_emails() -> int:
    """Hand QUEUED rows older than the in-flight window back to the broker.

    The first time a row is seen without a stamp, stamp it and wait. That
    avoids a second copy while a send that failed to stamp is still running.
    """
    from django.core.cache import cache
    from django.utils import timezone

    now = timezone.now().timestamp()
    cutoff = now - _EMAIL_SEND_STALE_SECONDS
    sent = 0
    queued_ids = EmailMessage.objects.filter(status=EmailStatus.QUEUED).values_list("pk", flat=True)[:100]
    for email_id in queued_ids:
        key = _EMAIL_SEND_STAMP.format(pk=email_id)
        stamped = cache.get(key)
        if stamped is None:
            cache.set(key, now, timeout=_EMAIL_SEND_STAMP_TTL)
            continue
        if float(stamped) > cutoff:
            continue
        if not EmailMessage.objects.filter(pk=email_id, status=EmailStatus.QUEUED).exists():
            continue
        cache.set(key, now, timeout=_EMAIL_SEND_STAMP_TTL)
        send_crm_email.delay(email_id)
        sent += 1
    return sent


@shared_task(name="crm.requeue_stale_crm_emails")
def requeue_stale_crm_emails_task() -> str:
    """Beat: hand QUEUED mail stuck past the in-flight window back to the broker.

    This does not ride on IMAP fetch. Turning off inbound mail must not stop
    the watchdog for outbound mail that never left QUEUED.
    """
    found = requeue_stale_crm_emails()
    return f"requeued:{found}"


def claim_crm_email_send(email_id: int) -> bool:
    """Move the row to SENDING before SMTP. Only one worker's update matches.

    A redelivery after this returns False, so a crash between SMTP and
    mark_sent does not send a second copy. FAILED stays claimable: an SMTP
    error marks the row failed and the Celery retry must be able to send.
    """
    updated = EmailMessage.objects.filter(
        pk=email_id,
        status__in=(EmailStatus.DRAFT, EmailStatus.QUEUED, EmailStatus.FAILED),
    ).update(status=EmailStatus.SENDING)
    if not updated:
        return False
    note_email_enqueued(email_id)
    return True


def _smtp_connection_for(msg: EmailMessage) -> Any | None:
    """Personal SMTP connection for outbound tied to a staff mailbox.

    У письма с ``mailbox`` (личный ящик менеджера) отправка идёт с его
    SMTP-кредов — ответ клиента придёт в тот же личный ящик. Пустой
    ``smtp_host``/логин/пароль или отсутствие ящика → None → дефолтный
    (общий env) backend.
    """
    mailbox = cast(Any, msg.mailbox)
    if mailbox is None or not getattr(mailbox, "is_enabled", False):
        return None
    owner = getattr(mailbox, "user", None)
    if owner is None or not getattr(owner, "is_active", False) or not getattr(owner, "is_staff", False):
        return None
    host = (mailbox.smtp_host or "").strip()
    username = (mailbox.imap_user or "").strip()
    password = getattr(mailbox, "imap_password_plain", None) or mailbox.imap_password or ""
    if not (host and username and password):
        return None
    return get_connection(
        host=host,
        port=mailbox.smtp_port,
        username=username,
        password=password,
        use_ssl=bool(mailbox.smtp_use_ssl),
        use_tls=not mailbox.smtp_use_ssl,
        timeout=settings.EMAIL_TIMEOUT,
        fail_silently=False,
    )


@shared_task(
    bind=True,
    max_retries=3,
    default_retry_delay=60,
    acks_late=True,
    reject_on_worker_lost=True,
)
def send_quote_reply_mail(self: object, subject: str, body: str, recipient: str) -> None:
    """Tell the manager a client accepted a quote or asked for changes.

    Queued from the public reply page so a slow SMTP server does not hold
    the HTTP response after the status is already saved. A failed send is
    retried: swallowing it left the manager unaware.
    """
    try:
        send_mail(
            subject,
            body,
            settings.DEFAULT_FROM_EMAIL,
            [recipient],
            fail_silently=False,
        )
    except Exception as exc:
        logger.exception("quote_reply_notify_failed type=%s", type(exc).__name__)
        raise self.retry(exc=exc)  # type: ignore[attr-defined]


def _bcc_manager_for_client_thread(msg: EmailMessage, reply_to: str, sender: str) -> bool:
    """Whether to BCC the manager mailbox for a client-bound outbound row."""
    from crm.quote_docs import QUOTE_ISSUED_SUBJECT_MARKER

    mailbox = cast(Any, msg.mailbox)
    if mailbox is not None:
        owner = getattr(mailbox, "user", None)
        if owner is None or not getattr(owner, "is_active", False) or not getattr(owner, "is_staff", False):
            return False
    created_by = cast(Any, msg.created_by)
    if created_by is not None and (
        not getattr(created_by, "is_active", False) or not getattr(created_by, "is_staff", False)
    ):
        return False

    to_addr = (msg.to_email or "").strip().casefold()
    manager = reply_to.casefold()
    if not manager or manager == to_addr:
        return False
    if QUOTE_ISSUED_SUBJECT_MARKER in (msg.subject or ""):
        return True
    return bool(msg.lead_id) and manager != sender.casefold()


@shared_task(
    bind=True,
    max_retries=3,
    default_retry_delay=60,
    acks_late=True,
    reject_on_worker_lost=True,
)
def send_crm_email(self: object, email_id: int) -> None:
    """Send a queued CRM EmailMessage via Django SMTP.

    Args:
        self: Celery task instance.
        email_id: EmailMessage primary key.

    Note:
        Logs only email_id and status — never full recipient PII.
    """
    try:
        msg = EmailMessage.objects.select_related("client", "mailbox", "mailbox__user", "created_by").get(pk=email_id)
    except EmailMessage.DoesNotExist:
        logger.warning("crm_email_missing id=%s", email_id)
        return

    if msg.status in (EmailStatus.SENT, EmailStatus.SENDING):
        return

    try:
        # Thread key: без него SMTP-сервер генерирует свой Message-ID и
        # входящий ответ (In-Reply-To) не свяжется с этой записью.
        if not msg.message_id:
            domain = (msg.from_email or "").split("@")[-1] or "hoocon.ru"
            msg.message_id = make_msgid(idstring=f"crm-email-{msg.pk}", domain=domain)
            EmailMessage.objects.filter(pk=msg.pk, message_id__isnull=True).update(
                message_id=msg.message_id,
            )
        reply_to = (msg.reply_to_email or "").strip()
        connection = _smtp_connection_for(msg)
        # Личный ящик → From = адрес этого ящика (SMTP-сервер иначе
        # отклонит несовпадающий From); если личный SMTP недоступен
        # (ящик или учётка отключены) — возвращаемся на DEFAULT_FROM_EMAIL.
        mailbox = cast(Any, msg.mailbox)
        if mailbox is not None and connection is not None:
            sender = (mailbox.imap_user or "").strip() or msg.from_email
        elif (
            mailbox is not None
            and (mailbox.imap_user or "").strip()
            and (msg.from_email or "").strip().casefold() == (mailbox.imap_user or "").strip().casefold()
        ):
            sender = getattr(settings, "DEFAULT_FROM_EMAIL", "") or msg.from_email
        else:
            sender = msg.from_email
        if sender != msg.from_email:
            msg.from_email = sender
            EmailMessage.objects.filter(pk=msg.pk).update(from_email=sender)
        django_msg: EmailMultiAlternatives | DjangoEmailMessage
        if is_html_email_body(msg.body):
            django_msg = EmailMultiAlternatives(
                subject=msg.subject,
                body=html_email_to_plain(msg.body),
                from_email=sender,
                to=[msg.to_email],
            )
            django_msg.attach_alternative(msg.body, "text/html")
        else:
            django_msg = DjangoEmailMessage(
                subject=msg.subject,
                body=msg.body,
                from_email=sender,
                to=[msg.to_email],
            )
        django_msg.extra_headers = {"Message-ID": msg.message_id}
        for att in msg.attachments.all():
            try:
                with att.file.open("rb") as fh:
                    django_msg.attach(
                        att.filename or "attachment",
                        fh.read(),
                        att.content_type or None,
                    )
            except OSError:
                logger.warning(
                    "crm_email_attachment_missing id=%s att=%s",
                    email_id,
                    att.pk,
                )
        if reply_to:
            django_msg.reply_to = [reply_to]
            # Lead reply / issued quote: BCC manager so the thread lands in their
            # mailbox (общий SMTP). КП с личного ящика тоже BCC — иначе копия
            # только в «Отправленных», а папку «Заявки» менеджер не опрашивает.
            if _bcc_manager_for_client_thread(msg, reply_to, sender):
                django_msg.bcc = [reply_to]
        if not claim_crm_email_send(email_id):
            logger.info("crm_email_send_skipped id=%s", email_id)
            return
        if connection is not None:
            connection.send_messages([django_msg])
        else:
            django_msg.send(fail_silently=False)
    except Exception as exc:
        logger.exception("crm_email_send_failed id=%s", email_id)
        msg.mark_failed(f"{type(exc).__name__}")
        raise self.retry(exc=exc)  # type: ignore[attr-defined]

    msg.mark_sent()
    logger.info("crm_email_sent id=%s", email_id)


_IMAP_FETCH_LOCK = "crm:imap_fetch:lock"
_IMAP_FETCH_LOCK_TTL = 15 * 60


@shared_task(
    name="crm.fetch_inbound_email",
    bind=True,
    max_retries=2,
    default_retry_delay=120,
    soft_time_limit=10 * 60,
    time_limit=11 * 60,
)
def fetch_inbound_email(self: object) -> str:
    """Poll IMAP for new inbound mail → EmailMessage(direction=inbound).

    Beat task (см. PeriodicTask ``crm.fetch_inbound_email``): общий ящик
    из env + личные ящики менеджеров (``accounts.StaffMailbox``). Когда
    источников нет — выходит сразу. Ошибка одного ящика не роняет цикл;
    здоровье каждого — в его ``last_error``.
    """
    from django.core.cache import cache

    from crm.imap_fetch import fetch_inbound_email as _fetch
    from crm.models import InboundMailboxState

    # Beat fires every few minutes; a slow run must not overlap the next one
    # (same UIDs fetched twice, both workers busy).
    if not cache.add(_IMAP_FETCH_LOCK, 1, timeout=_IMAP_FETCH_LOCK_TTL):
        return "locked"
    try:
        report = _fetch()
    except Exception as exc:
        state = InboundMailboxState.get_solo()
        state.last_error = type(exc).__name__[:300]
        state.save(update_fields=["last_error"])
        logger.exception("imap_fetch_failed")
        raise self.retry(exc=exc)  # type: ignore[attr-defined]
    finally:
        cache.delete(_IMAP_FETCH_LOCK)
    if report.get("skipped"):
        return "disabled"
    return f"seen={report['seen']} created={report['created']} dup={report['duplicates']} err={report['errors']}"


@shared_task(name="crm.fetch_mango_recording", bind=True, max_retries=3, default_retry_delay=60)
def fetch_mango_recording(self: object, entry_id: str) -> str:
    """Download the Mango recording for a Call row into private media.

    Вызывается из webhook при ``recording_state=Completed``. Файл
    складывается в ``PRIVATE_MEDIA_ROOT/call_recordings/`` — скачивание
    только из админки (карточка звонка).
    """
    from crm.mango import download_recording
    from crm.models import Call

    try:
        call = Call.objects.get(entry_id=entry_id)
    except Call.DoesNotExist:
        logger.warning("mango_recording_no_call entry=%s", entry_id)
        return "no-call"
    if call.recording:
        return "already"
    recording_id = (call.recording_id or "").strip()
    if not recording_id:
        return "no-recording-id"

    try:
        payload = download_recording(recording_id)
    except Exception as exc:
        logger.exception("mango_recording_fetch_failed entry=%s", entry_id)
        raise self.retry(exc=exc)  # type: ignore[attr-defined]
    if not payload:
        return "empty"
    from django.core.files.base import ContentFile

    call.recording.save(f"{recording_id[:60]}.mp3", ContentFile(payload), save=True)
    logger.info("mango_recording_saved entry=%s bytes=%d", entry_id, len(payload))
    return "saved"


@shared_task(name="crm.notify_planned_touches")
def notify_planned_touches() -> str:
    """Remind assignees about planned calls by email and in MAX."""
    from crm.outreach import notify_due_touches

    delivered = notify_due_touches()
    return f"sent:{delivered}"


@shared_task(name="crm.send_weekly_sales_report")
def send_weekly_sales_report() -> str:
    """Monday digest: manager funnel for the previous 7 days → РОП inbox."""
    from datetime import timedelta

    from django.conf import settings as django_settings
    from django.core.mail import send_mail
    from django.template.loader import render_to_string
    from django.utils import timezone

    from crm.reports import build_sales_report, sales_report_recipients

    recipients = sales_report_recipients()
    if not recipients:
        logger.info("sales_report_skip_no_recipients")
        return "no-recipients"
    until = timezone.now()
    since = until - timedelta(days=7)
    report = build_sales_report(since=since, until=until, user=None)
    body = render_to_string(
        "crm/email/sales_report.txt",
        {"report": report, "days": 7},
    )
    send_mail(
        subject="Отчёт по менеджерам за 7 дней",
        message=body,
        from_email=getattr(django_settings, "DEFAULT_FROM_EMAIL", "") or None,
        recipient_list=recipients,
        fail_silently=False,
    )
    logger.info(
        "sales_report_sent recipients=%s managers=%s",
        len(recipients),
        len(report["managers"]),
    )
    return f"sent={len(recipients)}"


@shared_task(name="crm.backfill_company_refs")
def backfill_company_refs() -> str:
    """Beat: link clients with a company label to their Company card.

    ``ensure_company_ref`` runs only inside ``Client.save()`` — rows written
    via ``update()``, imports, or before the card feature keep
    ``company_ref`` empty and stay invisible in «Компании» (прод-долг
    17.11: девять контактов, карточки заведены руками). The sweep replays
    ``save()`` on the debt; ``company_key`` makes repeats idempotent.
    """
    from crm.models import Client

    debt = list(Client.objects.exclude(company="").filter(company_ref__isnull=True).values_list("pk", flat=True))
    linked = 0
    for pk in debt:
        client = Client.objects.filter(pk=pk).first()
        if client is None:
            continue
        # Пробельная строка не образует ключ — сбрасываем, чтобы строка
        # не висела вечным долгом в счётчике.
        client.company = client.company.strip()
        # Точечная запись: полный save() мог бы затирать параллельные
        # правки менеджера в других полях.
        client.save(update_fields=["company", "company_key", "updated_at"])
        if client.company_ref_id:
            linked += 1
    logger.info("crm_company_refs_backfill debt=%d linked=%d", len(debt), linked)
    return f"debt={len(debt)} linked={linked}"


_HANDOVER_COUNT_LABELS: tuple[tuple[str, str], ...] = (
    ("companies", "компании"),
    ("clients", "контакты"),
    ("leads", "открытые заявки"),
    ("planned_touches", "плановые звонки"),
    ("conversations", "открытые чаты"),
    ("company_rules", "закрепления компаний"),
)


@shared_task(
    name="crm.notify_manager_handover",
    bind=True,
    max_retries=3,
    default_retry_delay=60,
    acks_late=True,
    reject_on_worker_lost=True,
)
def notify_manager_handover(self: object, handover_id: int) -> str:
    """Send one PII-free summary notification to the receiving manager.

    Delivers via Email, Telegram, and MAX (when configured on the target user).
    Never includes client names, emails, phones, or company names.
    """
    from accounts.max_alerts import send_max_to_users
    from accounts.telegram_alerts import format_staff_telegram_message, send_telegram_to_users
    from crm.mail_links import staff_reply_to_email
    from crm.models import ManagerHandover
    from leads.services import manager_display_name

    try:
        handover = ManagerHandover.objects.select_related("source_user", "target_user", "actor").get(pk=handover_id)
    except ManagerHandover.DoesNotExist:
        logger.warning("handover_notify_missing id=%s", handover_id)
        return "missing"

    target: Any = handover.target_user
    if target is None or not getattr(target, "is_active", False) or not getattr(target, "is_staff", False):
        return "inactive-target"

    source: Any = handover.source_user
    source_name = (
        (manager_display_name(source) or getattr(source, "email", "") or getattr(source, "username", ""))
        if source is not None
        else "сотрудника"
    )
    raw_counts = handover.counts if isinstance(handover.counts, dict) else {}
    summary_parts = [
        f"{label}: {int(raw_counts[key])}" for key, label in _HANDOVER_COUNT_LABELS if raw_counts.get(key)
    ]
    summary_line = ", ".join(summary_parts) if summary_parts else "без переноса активных записей"

    site_url = getattr(settings, "SITE_URL", "").rstrip("/") or "https://hoocon.ru"
    companies_path = f"/admin/crm/company/?manager={target.pk}"
    workspace_path = "/admin/workspace/"

    lines = [
        f"Вам переданы дела в CRM от {source_name}.",
        f"Состав передачи: {summary_line}.",
    ]
    if handover.note:
        lines.append(f"Комментарий: {handover.note}")
    lines.append(f"Мои компании: {site_url}{companies_path}")
    lines.append(f"Мой день: {site_url}{workspace_path}")
    plain_body = "\n".join(lines)

    sent_channels = 0
    recipient_email = staff_reply_to_email(target)
    if recipient_email:
        try:
            send_mail(
                subject="Передача дел в CRM",
                message=plain_body,
                from_email=getattr(settings, "DEFAULT_FROM_EMAIL", "") or None,
                recipient_list=[recipient_email],
                fail_silently=False,
            )
            sent_channels += 1
        except Exception as exc:
            logger.exception("handover_notify_email_failed id=%s type=%s", handover.pk, type(exc).__name__)
            if self.request.retries < self.max_retries:  # type: ignore[attr-defined]
                raise self.retry(exc=exc)  # type: ignore[attr-defined]

    short_lines = [f"Вам переданы дела от {source_name}.", f"Передано: {summary_line}."]
    if handover.note:
        short_lines.append(f"Комментарий: {handover.note}")
    short_body = "\n".join(short_lines)

    try:
        tg_text = format_staff_telegram_message(
            title="Передача дел в CRM",
            body=short_body,
            url=companies_path,
        )
        sent_channels += send_telegram_to_users([target], tg_text)
    except Exception as exc:
        logger.exception("handover_notify_tg_failed id=%s type=%s", handover.pk, type(exc).__name__)

    try:
        max_text = f"Передача дел в CRM\n\n{short_body}\n{site_url}{companies_path}"
        sent_channels += send_max_to_users([target], max_text)
    except Exception as exc:
        logger.exception("handover_notify_max_failed id=%s type=%s", handover.pk, type(exc).__name__)

    return f"sent={sent_channels}"

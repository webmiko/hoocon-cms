"""CRM services: find/create Client from Lead, queue outbound email."""

from __future__ import annotations

import html
import re
from collections.abc import Iterable
from typing import Any, cast

from django.conf import settings
from django.contrib.auth.base_user import AbstractBaseUser
from django.db import transaction
from django.db.models import Q, QuerySet

from config.logging_utils import setup_logger
from crm.models import (
    Activity,
    ActivityType,
    Client,
    Company,
    EmailDirection,
    EmailMessage,
    EmailStatus,
    EmailTemplate,
    Quote,
    QuoteItem,
    QuoteStatus,
)
from leads.models import Lead

logger = setup_logger("hoocon.crm")

_HTML_TAG_RE = re.compile(r"<(p|br|div|ul|ol|li|b|strong|i|em|u|a|span|blockquote)\b", re.IGNORECASE)


def normalize_client_email(raw: str) -> str:
    """Normalize email for Client dedup (strip + lower).

    Args:
        raw: raw email string.

    Returns:
        Normalized email.
    """
    return (raw or "").strip().lower()


def normalize_client_name(raw: str) -> str:
    """Normalize contact name for comparison (strip + collapse spaces)."""
    return " ".join((raw or "").split())


def normalize_client_company(raw: str) -> str:
    """Normalize company for comparison (strip + collapse spaces)."""
    return " ".join((raw or "").split())


def contact_matches_client(
    client: Client,
    *,
    email: str,
    name: str,
    company: str,
) -> bool:
    """True when email (ID) matches and name/company are the same profile.

    Empty company on either side still matches on email + name when the
    other side is empty (first lead without company).

    Args:
        client: existing CRM card.
        email: normalized lead email.
        name: normalized lead name.
        company: normalized lead company.

    Returns:
        Whether this lead belongs to the same client card.
    """
    if normalize_client_email(client.email) != email:
        return False
    client_name = normalize_client_name(client.name)
    if client_name and name and client_name.casefold() != name.casefold():
        return False
    client_company = normalize_client_company(client.company)
    if client_company and company and client_company.casefold() != company.casefold():
        return False
    return True


def find_client_for_lead(lead: Lead) -> Client | None:
    """Find existing Client by email (ID); prefer name/company match.

    Email is the unique card key: several leads with the same email always
    map to one Client. When several cards somehow share an email prefix
    search, prefer the row whose name and company also match.

    Args:
        lead: Lead with contact fields.

    Returns:
        Matching Client or None.
    """
    email = normalize_client_email(lead.email)
    if not email:
        return None
    candidates = list(Client.objects.filter(email=email))
    if not candidates:
        return None
    name = normalize_client_name(lead.name)
    company = normalize_client_company(lead.company)
    for client in candidates:
        if contact_matches_client(client, email=email, name=name, company=company):
            return client
    # Same email ID → always the same card (unique constraint).
    return candidates[0]


def get_or_create_client_from_lead(lead: Lead) -> Client:
    """Find Client by email (ID) or create from Lead contact fields.

    Multiple requests with the same email attach to one client card.
    Name/company are used for profile match and to fill empty fields.

    Field merge into an EXISTING card runs only for ``contact_verified``
    leads: a forged public form must not rewrite the mailbox owner's card
    (audit M1). Unverified leads keep the dedup link but write nothing.

    The whole read/create/merge sequence runs in one transaction and the
    returned row is re-locked with ``select_for_update()`` so concurrent
    leads with the same email cannot overwrite each other's merge.

    Args:
        lead: saved Lead instance.

    Returns:
        Client linked (or to be linked) to this lead.
    """
    email = normalize_client_email(lead.email)
    if lead.contact_verified:
        defaults = {
            "name": normalize_client_name(lead.name) or email,
            "phone": lead.phone or "",
            "company": normalize_client_company(lead.company),
        }
    else:
        # Unverified contact fields must not pre-write a fresh card either:
        # the future mailbox owner would inherit attacker's name/phone/company.
        defaults = {"name": email, "phone": "", "company": ""}
    with transaction.atomic():
        client, created = Client.objects.get_or_create(
            email=email,
            defaults=defaults,
        )
        # Re-fetch locked so a concurrent lead with the same email waits for
        # this transaction before it reads/merges the same card.
        client = Client.objects.select_for_update().get(pk=client.pk)
        if not created and lead.contact_verified:
            return _merge_lead_contact_into_client(client, lead)
        if not lead.contact_verified:
            # Компания из неподтверждённой заявки — не факт, а подсказка:
            # в поле её не пишем (audit M1), но и не теряем совсем.
            from crm.company import append_client_note

            company = normalize_client_company(lead.company)
            if company:
                append_client_note(
                    client,
                    f"В заявке #{lead.pk} указана компания «{company}» — "
                    "не подтверждено; перенос в поле «Компания» — руками менеджера.",
                )
        return client


def get_or_create_client_by_email(
    *,
    email: str,
    name: str = "",
    phone: str = "",
    company: str = "",
) -> Client:
    """Find or create the CRM card by email (used by client auth linking).

    Same normalization as the lead path; fills only empty fields.
    """
    email = normalize_client_email(email)
    with transaction.atomic():
        client, created = Client.objects.get_or_create(
            email=email,
            defaults={
                "name": normalize_client_name(name) or email,
                "phone": (phone or "").strip(),
                "company": normalize_client_company(company),
            },
        )
        client = Client.objects.select_for_update().get(pk=client.pk)
        if not created:
            updated = False
            if not client.phone and phone:
                client.phone = phone.strip()
                updated = True
            if not client.company and company:
                client.company = normalize_client_company(company)
                updated = True
            if updated:
                client.save()
        return client


def _merge_lead_contact_into_client(client: Client, lead: Lead) -> Client:
    """Attach lead contact data to an existing card without duplicating it.

    Fills empty phone/company/name; does not overwrite filled fields when
    the lead brings a different name/company (same email = same client).
    """
    updated = False
    if not client.phone and lead.phone:
        client.phone = lead.phone
        updated = True
    lead_company = normalize_client_company(lead.company)
    if not client.company and lead_company:
        client.company = lead_company
        updated = True
    lead_name = normalize_client_name(lead.name)
    if lead_name and (
        not client.name
        or client.name == client.email
        or normalize_client_name(client.name).casefold() == lead_name.casefold()
    ):
        if client.name != lead_name:
            client.name = lead_name
            updated = True
    if updated:
        client.save()
    return client


def link_lead_to_client(lead: Lead) -> Client:
    """Ensure Lead.client is set; reuse Client card for the same email ID.

    Args:
        lead: Lead to attach.

    Returns:
        The Client instance.
    """
    if lead.client_id:
        return lead.client  # type: ignore[return-value]
    client = get_or_create_client_from_lead(lead)
    Lead.objects.filter(pk=lead.pk).update(client_id=client.pk)
    lead.client_id = client.pk
    lead.client = client
    return client


def record_lead_inbound(lead: Lead) -> Client | None:
    """Enrich the card and log the inbound note for a proven lead.

    Runs on create (post_save signal) and at every ``contact_verified``
    flip (sent quote, admin confirm). An unverified lead keeps the dedup
    ``lead.client`` link but writes nothing on the card — a forged email
    must not put attacker text or contact fields onto the owner's card
    (audit M1). Idempotent: the auto-note is created once per lead.

    Args:
        lead: saved Lead instance.

    Returns:
        The linked Client, or None while the contact is unverified.
    """
    if not lead.contact_verified:
        return None
    client = link_lead_to_client(lead)
    _merge_lead_contact_into_client(client, lead)
    subject = f"Входящая заявка #{lead.pk}"
    already = Activity.objects.filter(
        lead=lead,
        activity_type=ActivityType.NOTE,
        subject__startswith=subject,
    ).exists()
    if already:
        return client
    Activity.objects.create(
        client=client,
        lead=lead,
        activity_type=ActivityType.NOTE,
        subject=f"{subject}: {lead.get_lead_type_display()}",
        body=(lead.message or "")[:2000],
    )
    return client


def enqueue_crm_email(email_id: int) -> None:
    """Schedule Celery send after the current DB transaction commits.

    Args:
        email_id: EmailMessage primary key.
    """
    from crm.tasks import note_email_enqueued, send_crm_email

    note_email_enqueued(email_id)

    def _enqueue() -> None:
        send_crm_email.delay(email_id)

    transaction.on_commit(_enqueue)


def _personal_smtp_mailbox(user: Any) -> Any | None:
    """Author's StaffMailbox ready for SMTP, or None → общий env-ящик.

    Ящик считается готовым к отправке, когда он включён и заполнены
    адрес, пароль приложения и SMTP-сервер.
    """
    if user is None or not getattr(user, "is_active", False) or not getattr(user, "is_staff", False):
        return None
    mailbox = getattr(user, "mailbox", None)
    if (
        mailbox is not None
        and mailbox.is_enabled
        and (mailbox.smtp_host or "").strip()
        and (mailbox.imap_user or "").strip()
        and (getattr(mailbox, "imap_password_plain", None) or mailbox.imap_password or "")
    ):
        return mailbox
    return None


def create_outbound_email(
    *,
    client: Client,
    subject: str,
    body: str,
    to_email: str | None = None,
    lead: Lead | None = None,
    quote: Quote | None = None,
    author: AbstractBaseUser | None = None,
    reply_to_email: str | None = None,
    send_now: bool = True,
    attachments: Iterable[tuple[str, str, bytes]] | None = None,
) -> EmailMessage:
    """Create an outbound EmailMessage and optionally queue send.

    Args:
        client: CRM client.
        subject: email subject.
        body: plain-text body.
        to_email: override recipient (default client.email).
        lead: optional related Lead.
        quote: optional related Quote (issued KP letter).
        author: staff User who composed the message.
        reply_to_email: optional Reply-To header (manager mailbox).
        send_now: enqueue Celery send after commit.
        attachments: optional ``(filename, content_type, bytes)`` rows stored
            as ``EmailAttachment`` (private media) and sent with the email.

    Returns:
        Created EmailMessage (status DRAFT or QUEUED).
    """
    from django.core.files.base import ContentFile

    from crm.models import EmailAttachment

    from_addr = getattr(settings, "DEFAULT_FROM_EMAIL", "") or "webmaster@localhost"
    created_by = author if author is not None and author.is_authenticated else None
    mailbox = _personal_smtp_mailbox(created_by)
    if mailbox is not None:
        from_addr = (mailbox.imap_user or "").strip() or from_addr
    reply_to = (reply_to_email or "").strip()
    msg = EmailMessage.objects.create(
        client=client,
        lead=lead,
        quote=quote,
        direction=EmailDirection.OUTBOUND,
        status=EmailStatus.QUEUED if send_now else EmailStatus.DRAFT,
        to_email=(to_email or client.email).strip(),
        from_email=from_addr,
        reply_to_email=reply_to,
        mailbox=mailbox,
        subject=subject.strip(),
        body=body.strip(),
        created_by=created_by,  # type: ignore[misc]
    )
    for filename, content_type, content in attachments or ():
        EmailAttachment.objects.create(
            email=msg,
            filename=filename,
            content_type=content_type,
            size=len(content),
            file=ContentFile(content, name=filename),
        )
    from crm.email_body import html_email_to_plain, is_html_email_body

    activity_body = msg.body
    if is_html_email_body(activity_body):
        activity_body = html_email_to_plain(activity_body)
    Activity.objects.create(
        client=client,
        lead=lead,
        activity_type=ActivityType.EMAIL,
        subject=msg.subject,
        body=activity_body[:2000],
        author=created_by,  # type: ignore[misc]
    )
    if send_now:
        enqueue_crm_email(msg.pk)
    return msg


def create_lead_reply_email(
    *,
    lead: Lead,
    subject: str,
    body: str,
    to_email: str | None = None,
    author: AbstractBaseUser | None = None,
    reply_to_email: str | None = None,
    send_now: bool = True,
) -> EmailMessage:
    """Queue a KP reply to a lead: CRM client card, Reply-To manager, footer hint.

    Args:
        lead: RFQ / consultation lead being answered.
        subject: email subject.
        body: manager-edited plain text (footer appended on send).
        to_email: override recipient (default lead.email).
        author: staff user who composed the reply.
        reply_to_email: manager mailbox for client replies.
        send_now: enqueue Celery send after commit.

    Returns:
        Created EmailMessage linked to the lead and CRM client.
    """
    from crm.manager_signatures import assemble_lead_reply_body

    client = get_or_create_client_from_lead(lead)
    reply_to = (reply_to_email or "").strip()
    full_body = assemble_lead_reply_body(body, reply_to)
    return create_outbound_email(
        client=client,
        lead=lead,
        subject=subject,
        body=full_body,
        to_email=to_email,
        author=author,
        reply_to_email=reply_to,
        send_now=send_now,
    )


def scope_clients_for_manager(queryset: QuerySet[Client], user: Any) -> QuerySet[Client]:
    """Limit CRM clients for a non-superuser manager.

    Superuser / «Админ» / «Аналитик» see all. Otherwise visible when: assigned
    to the manager, linked to a scoped lead, or the manager authored an
    activity on the card (timeline access without unlocking foreign leads —
    Lead inline stays scoped separately).

    Args:
        queryset: base Client queryset.
        user: authenticated staff user.

    Returns:
        Filtered Client queryset.
    """
    from accounts.roles import staff_sees_all_leads
    from leads.services import scope_leads_for_manager

    if staff_sees_all_leads(user):
        return queryset
    if not getattr(user, "is_authenticated", False) or not getattr(user, "pk", None):
        return queryset.none()

    scoped_lead_ids = scope_leads_for_manager(Lead.objects.all(), user).values("pk")
    return queryset.filter(
        Q(assignee_id=user.pk) | Q(leads__pk__in=scoped_lead_ids) | Q(activities__author_id=user.pk),
    ).distinct()


def scope_companies_for_manager(queryset: QuerySet[Company], user: Any) -> QuerySet[Company]:
    """Firms a manager counts as their own on the dashboard.

    Admin and analyst see every firm. A manager counts firms assigned to them.
    The «Клиенты» list is wider: it also shows firms with no assignee.
    See :func:`scope_company_directory_for_manager`.

    Args:
        queryset: base Company queryset.
        user: authenticated staff user.

    Returns:
        Filtered Company queryset.
    """
    from accounts.roles import staff_sees_all_leads

    if staff_sees_all_leads(user):
        return queryset
    if not getattr(user, "is_authenticated", False) or not getattr(user, "pk", None):
        return queryset.none()
    return queryset.filter(assignee_id=user.pk)


def scope_company_directory_for_manager(queryset: QuerySet[Company], user: Any) -> QuerySet[Company]:
    """Firms a manager may open in «Клиенты».

    Admin and analyst see every firm. A manager sees firms assigned to them
    and firms that still have no assignee. A colleague's firm is absent from
    the list and from a direct link.
    """
    from accounts.roles import staff_sees_all_leads

    if staff_sees_all_leads(user):
        return queryset
    if not getattr(user, "is_authenticated", False) or not getattr(user, "pk", None):
        return queryset.none()
    return queryset.filter(Q(assignee_id=user.pk) | Q(assignee_id__isnull=True))


def scope_activities_for_manager(
    queryset: QuerySet[Activity],
    user: Any,
) -> QuerySet[Activity]:
    """Limit activities to scoped clients or ones authored by the user.

    Args:
        queryset: base Activity queryset.
        user: authenticated staff user.

    Returns:
        Filtered Activity queryset.
    """
    from accounts.roles import staff_sees_all_leads

    if staff_sees_all_leads(user):
        return queryset
    if not getattr(user, "is_authenticated", False) or not getattr(user, "pk", None):
        return queryset.none()

    client_ids = scope_clients_for_manager(Client.objects.all(), user).values("pk")
    return queryset.filter(
        Q(client_id__in=client_ids) | Q(author_id=user.pk),
    ).distinct()


def scope_emails_for_manager(
    queryset: QuerySet[EmailMessage],
    user: Any,
) -> QuerySet[EmailMessage]:
    """Limit email rows to clients visible to the manager.

    Args:
        queryset: base EmailMessage queryset.
        user: authenticated staff user.

    Returns:
        Filtered EmailMessage queryset.
    """
    from accounts.roles import staff_sees_all_leads

    if staff_sees_all_leads(user):
        return queryset
    if not getattr(user, "is_authenticated", False) or not getattr(user, "pk", None):
        return queryset.none()

    client_ids = scope_clients_for_manager(Client.objects.all(), user).values("pk")
    return queryset.filter(
        Q(client_id__in=client_ids) | Q(mailbox__user=user),
    ).distinct()


def _scoped_or_none(queryset: QuerySet[Any], user: Any) -> QuerySet[Any] | None:
    """Return unfiltered qs for unscoped staff, empty qs for anon, else None."""
    from accounts.roles import staff_sees_all_leads

    if staff_sees_all_leads(user):
        return queryset
    if not getattr(user, "is_authenticated", False) or not getattr(user, "pk", None):
        return queryset.none()
    return None


def scope_quotes_for_manager(queryset: QuerySet[Quote], user: Any) -> QuerySet[Quote]:
    """Limit quotes to CRM clients visible to the manager."""
    fast = _scoped_or_none(queryset, user)
    if fast is not None:
        return fast
    client_ids = scope_clients_for_manager(Client.objects.all(), user).values("pk")
    return queryset.filter(client_id__in=client_ids)


def scope_orders_for_manager(queryset: QuerySet[Any], user: Any) -> QuerySet[Any]:
    """Limit cabinet orders to CRM clients visible to the manager."""
    fast = _scoped_or_none(queryset, user)
    if fast is not None:
        return fast
    client_ids = scope_clients_for_manager(Client.objects.all(), user).values("pk")
    return queryset.filter(client_id__in=client_ids)


def scope_calls_for_manager(queryset: QuerySet[Any], user: Any) -> QuerySet[Any]:
    """Limit call journal: unlinked rows stay shared; linked rows follow client scope."""
    fast = _scoped_or_none(queryset, user)
    if fast is not None:
        return fast
    client_ids = scope_clients_for_manager(Client.objects.all(), user).values("pk")
    return queryset.filter(
        Q(client_id__isnull=True) | Q(client_id__in=client_ids) | Q(manager_id=user.pk),
    ).distinct()


def planned_touch_owner_q(user_id: int) -> Q:
    """Calls this user may take: already theirs, or still free.

    The owner is the company assignee when the company has one, otherwise
    the event assignee. Same rule as the dashboard «Взять» button.
    """
    return (
        Q(company__assignee_id=user_id)
        | Q(company__assignee__isnull=True, assignee_id=user_id)
        | Q(company__assignee__isnull=True, assignee__isnull=True)
    )


def scope_planned_touches_for_manager(queryset: QuerySet[Any], user: Any) -> QuerySet[Any]:
    """Hide another manager's planned calls. The free queue stays shared."""
    fast = _scoped_or_none(queryset, user)
    if fast is not None:
        return fast
    return queryset.filter(planned_touch_owner_q(user.pk))


def scope_spec_lists_for_manager(queryset: QuerySet[Any], user: Any) -> QuerySet[Any]:
    """Limit cabinet spec templates to accounts linked to visible CRM cards."""
    fast = _scoped_or_none(queryset, user)
    if fast is not None:
        return fast
    account_ids = scope_clients_for_manager(Client.objects.all(), user).exclude(account_id=None).values("account_id")
    return queryset.filter(account_id__in=account_ids)


def email_templates_for_user(
    user: Any,
    queryset: QuerySet[EmailTemplate] | None = None,
    *,
    active_only: bool = False,
) -> QuerySet[EmailTemplate]:
    """Templates this staff user may see in Admin and in the compose picker.

    A manager sees shared templates and those where they are checked.
    Superuser, «Админ» and «Аналитик» see every template. An anonymous
    user sees nothing. An unknown user (``None``) sees only shared templates,
    so a forgotten caller cannot pull a private draft.

    Args:
        user: staff user, anonymous user, or None.
        queryset: optional base queryset (admin may already have select_related).
        active_only: when True, drop inactive templates (compose picker).

    Returns:
        Filtered EmailTemplate queryset.
    """
    from accounts.roles import staff_sees_all_leads

    qs = EmailTemplate.objects.all() if queryset is None else queryset
    if active_only:
        qs = qs.filter(is_active=True)
    if user is not None and staff_sees_all_leads(user):
        return qs
    if user is None:
        return qs.filter(visibility=EmailTemplate.Visibility.ALL)
    if not getattr(user, "is_authenticated", False) or not getattr(user, "pk", None):
        return qs.none()
    chosen = EmailTemplate.objects.filter(visible_to=user.pk).values("pk")
    return qs.filter(
        Q(visibility=EmailTemplate.Visibility.ALL) | Q(visibility=EmailTemplate.Visibility.SELECTED, pk__in=chosen),
    )


def get_active_email_template(
    template_id: str | int | None,
    user: Any | None = None,
) -> EmailTemplate | None:
    """Active EmailTemplate picked in a compose form (``?template=<pk>``).

    Args:
        template_id: raw GET/POST value (str/int/None).
        user: staff user. None keeps shared templates only, so a private
            template cannot be loaded by guessing its id without a user.

    Returns:
        EmailTemplate instance or None when missing, inactive, hidden, or malformed.
    """
    raw = str(template_id or "").strip()
    if not raw.isdigit():
        return None
    return email_templates_for_user(user, active_only=True).filter(pk=int(raw)).first()


def email_template_context_for_client(client: Client, user: Any | None = None) -> dict[str, str]:
    """Placeholder values for template substitution from a Client card.

    ``{заказ}`` is the latest lead of this card that ``user`` may see:
    the client's message and SKU lines. Without ``user``, every lead on the
    card is eligible (tests and callers that already checked access).
    """
    leads = client.leads.all()
    if user is not None:
        from leads.services import scope_leads_for_manager

        leads = scope_leads_for_manager(leads, user)
    lead = leads.order_by("-created_at", "-pk").first()
    return {
        "имя": client.name or "",
        "компания": client.company or "",
        "почта": client.email or "",
        "телефон": client.phone or "",
        "заказ": _email_template_order_text(lead),
    }


def email_template_context_for_lead(lead: Lead) -> dict[str, str]:
    """Placeholder values for template substitution from a Lead contact.

    ``{заказ}`` is this lead: the message and SKU lines.
    """
    return {
        "имя": lead.name or "",
        "компания": lead.company or "",
        "почта": lead.email or "",
        "телефон": lead.phone or "",
        "заказ": _email_template_order_text(lead),
    }


def _email_template_order_text(lead: Lead | None) -> str:
    """Plain text of a lead's request for the ``{заказ}`` placeholder."""
    if lead is None:
        return ""
    from crm.mail_links import format_lead_reply_body

    return format_lead_reply_body(lead).strip()


def render_email_template(
    template: EmailTemplate,
    *,
    context: dict[str, str],
) -> tuple[str, str]:
    """Substitute ``{имя}``/``{компания}``/``{почта}``/``{телефон}``/``{заказ}`` placeholders.

    Plain ``str.replace`` — unknown placeholders and stray braces are kept
    as-is (no ``format()`` crash on user-edited text). An empty value drops
    the tag and a line that held only that tag, so the letter has no blank hole.

    Args:
        template: EmailTemplate with subject/body.
        context: placeholder → value mapping (see ``email_template_context_*``).

    Returns:
        ``(subject, body)`` with placeholders substituted. Values come from
        public forms, so they are HTML-escaped inside an HTML body.
    """
    subject, body = template.subject, template.body
    body_is_html = bool(_HTML_TAG_RE.search(body))
    for key, value in context.items():
        token = "{" + key + "}"
        raw = str(value or "").strip()
        if not raw:
            subject = subject.replace(token, "")
            body = body.replace(token, "")
            continue
        subject = subject.replace(token, " ".join(raw.split()))
        body = body.replace(token, html.escape(raw) if body_is_html else raw)
    return _tidy_placeholder_text(subject), _tidy_placeholder_text(body, html_body=body_is_html)


_EMPTY_FIELD_LINE = re.compile(
    r"^(?:почта|телефон|имя|компания|заказ)\s*[—–:-]\s*$",
    re.IGNORECASE,
)
_HTML_EMPTY_BLOCK = re.compile(
    r"<(p|div)\b[^>]*>(.*?)</\1>",
    re.IGNORECASE | re.DOTALL,
)


def _tidy_placeholder_text(text: str, *, html_body: bool = False) -> str:
    """Drop lines left empty after an omitted placeholder."""
    if html_body:
        text = _HTML_EMPTY_BLOCK.sub(_drop_empty_html_block, text)
        return text.strip()
    kept: list[str] = []
    for line in text.split("\n"):
        stripped = line.strip()
        if not stripped or _EMPTY_FIELD_LINE.match(stripped):
            kept.append("")
            continue
        kept.append(line.rstrip())
    cleaned = re.sub(r"\n{3,}", "\n\n", "\n".join(kept))
    return cleaned.strip()


def _drop_empty_html_block(match: re.Match[str]) -> str:
    """Remove a paragraph whose text was only an empty placeholder."""
    inner = re.sub(r"<[^>]+>", "", match.group(2))
    inner = inner.replace("&nbsp;", " ").strip()
    if not inner or _EMPTY_FIELD_LINE.match(inner):
        return ""
    return match.group(0)


def quote_lines_from_lead(lead: Lead) -> list[dict[str, Any]]:
    """SKU lines to drop into an empty КП form.

    Each dict has ``sku_id`` (null when the code is not in the catalog),
    ``sku_code``, ``label``, ``quantity`` and ``sort_order``. Price is left
    for the manager. A lead with no rows falls back to the legacy ``sku``.
    """
    from catalog.models import SKU

    items = list(lead.items.select_related("sku").order_by("sort_order", "id"))
    if not items and lead.sku_id:
        legacy = cast(SKU | None, lead.sku)
        if legacy is None:
            return []
        return [
            {
                "sku_id": legacy.pk,
                "sku_code": legacy.sku_code,
                "label": legacy.sku_code,
                "quantity": lead.quantity or 1,
                "sort_order": 0,
            }
        ]
    missing = [item.sku_code for item in items if item.sku_id is None and item.sku_code]
    by_code = {row.sku_code: row for row in SKU.objects.filter(sku_code__in=missing)} if missing else {}
    lines: list[dict[str, Any]] = []
    for index, item in enumerate(items):
        article = cast(SKU | None, item.sku) if item.sku_id else by_code.get(item.sku_code)
        code = (article.sku_code if article is not None else item.sku_code).strip()
        if not code:
            continue
        lines.append(
            {
                "sku_id": article.pk if article is not None else None,
                "sku_code": code,
                "label": code,
                "quantity": item.quantity or 1,
                "sort_order": index,
            }
        )
    return lines


def create_quote_from_lead(lead: Lead, *, author: Any) -> tuple[Quote, bool]:
    """Create a draft Quote prefilled from the lead's items.

    Кнопка «Создать КП» на карточке заявки. Строки те же, что подставляет
    форма КП (``quote_lines_from_lead``): код из каталога, если артикул
    найден, иначе снимок с заявки; старая заявка без строк берёт ``sku``.
    Цена не копируется. Если у заявки уже есть открытое КП (черновик/выдано)
    — возвращает его, дубли не создаются. Без карточки клиента — привязывает
    по email через ``link_lead_to_client``.

    Args:
        lead: исходная заявка.
        author: менеджер, выписывающий КП.

    Returns:
        ``(quote, created)`` — ``created`` False при переиспользовании
        открытого КП.
    """
    open_quote = lead.quotes.filter(status__in=(QuoteStatus.DRAFT, QuoteStatus.SENT)).order_by("-created_at").first()
    if open_quote is not None:
        return open_quote, False
    client = link_lead_to_client(lead)
    with transaction.atomic():
        quote = Quote.objects.create(
            client=client,
            lead=lead,
            created_by=author,
            status=QuoteStatus.DRAFT,
        )
        items = [
            QuoteItem(
                quote=quote,
                sku_id=line["sku_id"],
                sku_code=line["sku_code"],
                quantity=line["quantity"],
                sort_order=line["sort_order"],
            )
            for line in quote_lines_from_lead(lead)
        ]
        if items:
            QuoteItem.objects.bulk_create(items)
    return quote, True


def merge_clients(target: Client, sources: list[Client], *, actor: Any = None) -> dict[str, int]:
    """Merge duplicate client cards into ``target`` (same company, diff emails).

    Все связи переносятся на целевую карточку: заявки, активности, письма,
    КП, документы, заказы, RMA, диалоги поддержки, звонки, членства в компаниях.
    Пустые поля цели заполняются из источников; привязка аккаунта ЛК
    сохраняется (у цели приоритет, иначе берётся первый найденный).
    Исходные карточки деактивируются (``is_active=False``), не удаляются —
    email уникален, а история перенесена.

    Args:
        target: целевая карточка (остаётся).
        sources: карточки-дубли (минимум одна).
        actor: staff-пользователь для записи в таймлайн.

    Returns:
        Счётчики перенесённых связей по типам.
    """
    from cabinet.models import Order, RmaCase
    from supportchat.models import Conversation

    moved = {
        "leads": 0,
        "activities": 0,
        "emails": 0,
        "quotes": 0,
        "documents": 0,
        "orders": 0,
        "rma_cases": 0,
        "conversations": 0,
        "calls": 0,
    }
    emails_log: list[str] = []
    with transaction.atomic():
        for source in sources:
            if source.pk == target.pk:
                continue
            moved["leads"] += source.leads.update(client=target)
            moved["activities"] += source.activities.update(client=target)
            moved["emails"] += source.emails.update(client=target)
            moved["quotes"] += source.quotes.update(client=target)
            moved["documents"] += source.documents.update(client=target)
            moved["orders"] += Order.objects.filter(client=source).update(client=target)
            moved["rma_cases"] += RmaCase.objects.filter(client=source).update(client=target)
            moved["conversations"] += Conversation.objects.filter(client=source).update(
                client=target,
            )
            moved["calls"] += source.calls.update(client=target)
            source.company_memberships.update(client=target)
            if source.account_id and target.account_id is None:
                target.account_id = source.account_id
                source.account = None
                source.save(update_fields=["account", "updated_at"])
            # Fill empty target fields from the richest source.
            for field in ("name", "phone", "company"):
                if not getattr(target, field) and getattr(source, field):
                    setattr(target, field, getattr(source, field))
            if source.company_ref_id and target.company_ref_id is None:
                target.company_ref_id = source.company_ref_id
            if source.branch_id and target.branch_id is None and target.company_ref_id == source.company_ref_id:
                target.branch_id = source.branch_id
            if source.assignee_id and target.assignee_id is None:
                target.assignee_id = source.assignee_id
            if source.notes:
                target.notes = f"{target.notes}\n[{source.email}] {source.notes}".strip()
            emails_log.append(source.email)
            source.is_active = False
            source.save(update_fields=["is_active", "updated_at"])
        target.save()
        Activity.objects.create(
            client=target,
            activity_type=ActivityType.OTHER,
            subject="Объединение карточек",
            body=f"Перенесены связи с карточек: {', '.join(emails_log)}",
            author=actor if actor is not None and actor.is_authenticated else None,  # type: ignore[misc]
        )
    return moved

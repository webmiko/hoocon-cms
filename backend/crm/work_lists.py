"""Semantic work cards for CRM changelists — the «Мой день» pattern applied to lists.

A table row answers «какие поля есть у записи». A work card answers the
manager's real questions: кто это, что случилось, сколько ждёт и что делать.
One card = one object = one primary action; everything else stays quiet.

The builders read only already-fetched fields and annotations of the
changelist queryset (``select_related``/``annotate`` in each ModelAdmin),
so rendering a page of cards does not add queries.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

from django.urls import reverse
from django.utils import timezone

from crm.workspace import human_wait

if TYPE_CHECKING:
    from django.contrib.auth.models import User

    from cabinet.models import Order, RmaCase
    from crm.models import Client, Company, Quote
    from leads.models import Lead
    from supportchat.models import Conversation

CLIP_TEXT = 140


@dataclass(frozen=True)
class Chip:
    """One quiet fact on a card. ``cls`` reuses existing style hooks
    (e.g. ``hoocon-lead-origin--missed``); ``url`` makes the fact actionable."""

    label: str
    cls: str = ""
    url: str = ""


@dataclass(frozen=True)
class WorkListCard:
    """One semantic row of a manager's work list."""

    pk: int
    title: str
    url: str
    subtitle: str = ""
    text: str = ""
    waiting: str = ""
    chips: tuple[Chip, ...] = ()
    primary_label: str = "Открыть"
    primary_url: str = ""
    primary_post: bool = False
    secondary_label: str = ""
    secondary_url: str = ""
    secondary_post: bool = False
    urgent: bool = False
    avatar: str = ""


def _clip(text: str, limit: int = CLIP_TEXT) -> str:
    """Squash whitespace and clip long client text for a card."""
    squashed = " ".join((text or "").split())
    if len(squashed) <= limit:
        return squashed
    return squashed[: limit - 1].rstrip() + "…"


def _chips(*values: str) -> tuple[Chip, ...]:
    return tuple(Chip(v) for v in values if v)


def _person_label(user: Any) -> str:
    if user is None:
        return ""
    name = user.get_full_name()
    return name or user.get_username()


def _lead_contact_chip(lead: Lead, phone_label: str) -> Chip | None:
    """Phone as ``tel:``, otherwise a real mailbox. A call stub address is not a mailbox."""
    from crm.telephony import normalize_phone_digits
    from leads.channel import is_call_stub_email

    if phone_label and phone_label != "без номера":
        raw = (lead.phone or "").strip()
        if not raw and is_call_stub_email(lead.email):
            raw = lead.email.split("@", 1)[0]
        digits = normalize_phone_digits(raw)
        if digits:
            return Chip(phone_label, url=f"tel:+{digits}", cls="hoocon-wl__chip--link")
        return Chip(phone_label)
    email = (lead.email or "").strip()
    if email and not is_call_stub_email(email):
        return Chip(email, url=f"mailto:{email}", cls="hoocon-wl__chip--link")
    return None


def _wait_since(moment: datetime | None, now: datetime) -> str:
    if moment is None:
        return ""
    return human_wait(now - moment)


def lead_card(lead: Lead, user: User, now: datetime) -> WorkListCard:
    """A lead is a task: take it, answer it, or open the one you already run."""
    url = reverse("admin:leads_lead_change", args=[lead.pk])
    # A call stub has no real name yet: the board title is the outcome,
    # number and time («Звонок пропущен · +7 … · 30.11 11:15»), same as the
    # old table showed. Once the manager types a real name it wins.
    from leads.channel import (
        is_call_stub_email,
        name_is_call_placeholder,
        temporary_call_name,
    )
    from leads.channel import (
        phone_label_for_lead as _phone_of,
    )

    if is_call_stub_email(lead.email) and name_is_call_placeholder(lead.name, _phone_of(lead)):
        who = temporary_call_name(lead)
    else:
        who = lead.name or lead.email or lead.phone or f"Заявка #{lead.pk}"
    title = f"{who}, {lead.company}" if lead.company else who
    is_new = lead.status == lead.LeadStatus.NEW
    free = lead.assignee_id is None
    mine = lead.assignee_id == getattr(user, "pk", None)
    waiting = _wait_since(lead.created_at, now) if is_new else ""

    # Origin matters more than the technical lead type: a missed call and
    # a site form are different work. Uses the changelist call prefetch.
    from leads.channel import (
        CALL_ANSWERED_LABEL,
        CALL_MISSED_LABEL,
        CALL_OUTBOUND_LABEL,
        CALL_OUTBOUND_MISSED_LABEL,
        SITE_LABEL,
        STUB_CARD_HINT,
        lead_channel,
        phone_label_for_lead,
    )

    channel = lead_channel(lead)
    chips_list: list[Chip] = []
    if channel.site:
        chips_list.append(Chip(SITE_LABEL, "hoocon-lead-origin hoocon-lead-origin--site"))
    if channel.call == "answered":
        label = CALL_OUTBOUND_LABEL if channel.outbound else CALL_ANSWERED_LABEL
        chips_list.append(Chip(label, "hoocon-lead-origin hoocon-lead-origin--answered"))
    elif channel.call == "missed":
        label = CALL_OUTBOUND_MISSED_LABEL if channel.outbound else CALL_MISSED_LABEL
        chips_list.append(Chip(label, "hoocon-lead-origin hoocon-lead-origin--missed"))
    if not channel.site and not channel.call:
        chips_list.append(Chip(lead.get_lead_type_display()))
    chips_list.append(
        Chip("Новая" if is_new else ("Завершена" if lead.status == lead.LeadStatus.DONE else "В работе"))
    )

    contact = _lead_contact_chip(lead, phone_label_for_lead(lead))
    if contact is not None:
        chips_list.append(contact)
    if channel.stub and lead.client_id:
        chips_list.append(
            Chip(
                STUB_CARD_HINT,
                "hoocon-lead-origin-hint",
                reverse("admin:crm_client_change", args=[lead.client_id]),
            )
        )
    if lead.assignee_id and not mine:
        chips_list.append(Chip(_person_label(lead.assignee) or "у коллеги"))
    chips = tuple(chips_list)

    if is_new and free:
        primary_label, primary_url, primary_post = (
            "Взять в работу",
            reverse("crm-workspace-take-lead", args=[lead.pk]),
            True,
        )
        secondary_label, secondary_url = "Открыть", url
    else:
        primary_label, primary_url, primary_post = "Открыть", url, False
        secondary_label, secondary_url = "", ""

    if is_new:
        subtitle = "Ждёт первого ответа"
    elif lead.status == lead.LeadStatus.DONE:
        subtitle = "Заявка закрыта"
    elif mine:
        subtitle = "Вы ведёте — ответьте или создайте КП"
    else:
        subtitle = "В работе у менеджера"

    return WorkListCard(
        pk=lead.pk,
        title=title,
        url=url,
        subtitle=subtitle,
        text=_clip(lead.message),
        waiting=waiting,
        chips=chips,
        primary_label=primary_label,
        primary_url=primary_url,
        primary_post=primary_post,
        secondary_label=secondary_label,
        secondary_url=secondary_url,
        urgent=is_new and bool(waiting) and (now - lead.created_at).total_seconds() >= 3600,
    )


def conversation_card(chat: Conversation, user: User, now: datetime) -> WorkListCard:
    """A dialog is a promise to answer: take it or open yours."""
    url = reverse("admin:supportchat_conversation_change", args=[chat.pk])
    if chat.display_name:
        title = chat.display_name
    elif chat.channel == "web":
        # Anonymous site visitor: a raw UUID is database noise, not a name.
        external = (chat.external_user_id or "").strip()
        suffix = external[:4] if external else ""
        title = f"Гость сайта · {suffix}" if suffix else "Гость сайта"
    else:
        title = chat.external_user_id or f"Диалог #{chat.pk}"
    unread = int(getattr(chat, "staff_unread_count", 0) or 0)
    preview = _clip(getattr(chat, "_last_body", "") or "")
    free = chat.assignee_id is None
    mine = chat.assignee_id == getattr(user, "pk", None)
    closed = chat.status == "closed"

    chips = _chips(
        chat.get_channel_display() if hasattr(chat, "get_channel_display") else "",
        f"непрочитано: {unread}" if unread else "",
        "у коллеги" if chat.assignee_id and not mine else "",
        "закрыт" if closed else "",
    )

    if not closed and free:
        primary_label, primary_url, primary_post = (
            "Взять диалог",
            reverse("crm-workspace-take-chat", args=[chat.pk]),
            True,
        )
        secondary_label, secondary_url = "Открыть", url
    else:
        primary_label, primary_url, primary_post = ("Открыть диалог" if not closed else "Открыть"), url, False
        secondary_label, secondary_url = "", ""

    if closed:
        subtitle = "Диалог закрыт"
    elif unread:
        subtitle = "Клиент ждёт ответа"
    elif mine:
        subtitle = "Вы ведёте диалог"
    elif free:
        subtitle = "Свободный диалог"
    else:
        subtitle = "Ведёт коллега"

    return WorkListCard(
        pk=chat.pk,
        title=title,
        url=url,
        avatar=title[:1].upper(),
        subtitle=subtitle,
        text=preview,
        waiting=_wait_since(getattr(chat, "last_message_at", None), now) if unread and not closed else "",
        chips=chips,
        primary_label=primary_label,
        primary_url=primary_url,
        primary_post=primary_post,
        secondary_label=secondary_label,
        secondary_url=secondary_url,
        urgent=bool(unread) and not closed,
    )


def company_card(company: Company, user: User, now: datetime) -> WorkListCard:
    """A company card leads with the next step, not with registration data.

    Stop-labels («Не звонить» and friends) outrank the next step: a flagged
    firm is never urgent and never says «Пора вернуться», so the queue does
    not push the manager into a call the base forbids.
    """
    url = reverse("admin:crm_company_change", args=[company.pk])
    labels = [label for label in company.work_labels.all() if label.is_active]
    do_not_call = any(label.code == "do_not_call" for label in labels)
    next_at = company.next_contact_at
    overdue = bool(next_at and next_at <= now)
    waiting = ""
    if do_not_call:
        subtitle = "Отмечена «не звонить»"
    elif next_at is None:
        subtitle = "Следующий шаг не назначен"
    elif overdue:
        subtitle = "Пора вернуться к клиенту"
        waiting = human_wait(now - next_at)
    else:
        subtitle = "Вернуться " + timezone.localtime(next_at).strftime("%d.%m в %H:%M")

    count = getattr(company, "_clients_count", None)
    label_chips = tuple(
        Chip(
            label.name,
            cls="hoocon-wl__chip--danger" if label.code in {"do_not_call", "prepaid_only"} else "",
        )
        for label in labels
    )
    chips = label_chips + _chips(
        company.get_relevance_display() if company.relevance else "",
        company.city,
        f"людей: {count}" if count else "",
        _person_label(company.assignee) if company.assignee_id else "свободная",
    )
    text = _clip(company.comment) or _clip(company.contact_name)

    return WorkListCard(
        pk=company.pk,
        title=company.name,
        url=url,
        subtitle=subtitle,
        text=text,
        waiting=waiting,
        chips=chips,
        primary_label="Открыть",
        primary_url=url,
        urgent=overdue and not do_not_call,
    )


def client_card(person: Client, user: User, now: datetime) -> WorkListCard:
    """A contact card: who this is, where they work, when to call back."""
    url = reverse("admin:crm_client_change", args=[person.pk])
    next_at = person.next_contact_at
    overdue = bool(next_at and next_at <= now)
    company_ref = person.company_ref if person.company_ref_id else None
    company_label = person.company or (getattr(company_ref, "name", "") if company_ref is not None else "")
    leads_count = getattr(person, "_leads_count", None)

    if next_at is None:
        subtitle = company_label or "Контакт без компании"
    elif overdue:
        subtitle = "Пора вернуться к человеку"
    else:
        subtitle = "Вернуться " + timezone.localtime(next_at).strftime("%d.%m в %H:%M")

    title = person.name or person.email
    chips = _chips(
        company_label if overdue or next_at is not None else "",
        f"заявок: {leads_count}" if leads_count else "",
        "" if person.is_active else "архивный",
    )
    contact_chips = []
    if person.email and person.email != title:
        contact_chips.append(Chip(person.email, url=f"mailto:{person.email}", cls="hoocon-wl__chip--link"))
    if person.phone:
        dial = "".join(ch for ch in person.phone if ch.isdigit() or ch == "+")
        contact_chips.append(Chip(person.phone, url=f"tel:{dial}", cls="hoocon-wl__chip--link"))
    owner = _person_label(person.assignee) if person.assignee_id else "без ответственного"
    chips = tuple(contact_chips) + chips + (Chip(owner),)

    return WorkListCard(
        pk=person.pk,
        title=title,
        url=url,
        subtitle=subtitle,
        text=_clip(person.notes),
        waiting=human_wait(now - next_at) if overdue and next_at else "",
        chips=chips,
        primary_label="Открыть",
        primary_url=url,
        urgent=overdue,
    )


def quote_card(quote: Quote, user: User, now: datetime) -> WorkListCard:
    """A quote card says the next step: issue, wait for the answer, or record it."""
    from crm.models import QuoteStatus

    url = reverse("admin:crm_quote_change", args=[quote.pk])
    client = quote.client
    client_label = str(getattr(client, "name", "") or getattr(client, "email", "") or client)
    number = quote.number or f"КП-{quote.pk}"

    if quote.status == QuoteStatus.DRAFT:
        subtitle = "Проверьте и выдайте клиенту"
    elif quote.status == QuoteStatus.SENT:
        subtitle = "Ждём ответ клиента"
    elif quote.status == QuoteStatus.ACCEPTED:
        subtitle = "Согласовано — оформите заказ"
    else:
        subtitle = "Клиент отклонил — уточните причину"

    waiting = _wait_since(quote.sent_at, now) if quote.status == QuoteStatus.SENT and quote.sent_at else ""
    chips = _chips(
        quote.get_status_display(),
        f"до {quote.valid_until.strftime('%d.%m')}"
        if quote.valid_until and quote.status in (QuoteStatus.DRAFT, QuoteStatus.SENT)
        else "",
    )

    return WorkListCard(
        pk=quote.pk,
        title=f"{number} · {client_label}",
        url=url,
        subtitle=subtitle,
        text=_clip(quote.comment),
        waiting=waiting,
        chips=chips,
        primary_label="Открыть КП",
        primary_url=url,
        urgent=bool(
            quote.valid_until and quote.valid_until < timezone.localdate() and quote.status == QuoteStatus.SENT
        ),
    )


def order_card(order: Order, user: User, now: datetime) -> WorkListCard:
    """An order card is production state: how ready and when it ships."""
    from cabinet.models import OrderStatus

    url = reverse("admin:cabinet_order_change", args=[order.pk])
    client_label = str(order.client.name or order.client.email)
    active = order.status not in (OrderStatus.DONE, OrderStatus.CANCELLED)

    parts = []
    if order.progress:
        parts.append(f"готовность {order.progress}%")
    if order.planned_ship_date:
        overdue_ship = active and order.planned_ship_date < timezone.localdate()
        when = order.planned_ship_date.strftime("%d.%m")
        parts.append(f"отгрузка {when}" + (" — срок вышел" if overdue_ship else ""))
    elif active:
        overdue_ship = False
        parts.append("дата отгрузки не назначена")
    else:
        overdue_ship = False
    subtitle = " · ".join(parts) or order.get_status_display()

    chips = _chips(
        order.get_status_display(),
        order.track_number if order.track_number else "",
    )

    waiting = ""
    if overdue_ship and order.planned_ship_date:
        lag = timezone.localdate() - order.planned_ship_date
        waiting = f"{lag.days} дн."

    return WorkListCard(
        pk=order.pk,
        title=f"{order.number} · {client_label}",
        url=url,
        subtitle=subtitle,
        text=_clip(order.comment),
        waiting=waiting,
        chips=chips,
        primary_label="Открыть заказ",
        primary_url=url,
        urgent=overdue_ship,
    )


def rma_card(case: RmaCase, user: User, now: datetime) -> WorkListCard:
    """A reclamation is a client's problem: new ones wait for a first reaction."""
    from cabinet.models import RmaStatus

    url = reverse("admin:cabinet_rmacase_change", args=[case.pk])
    client_label = str(case.client.name or case.client.email)
    fresh = case.status in (RmaStatus.NEW, RmaStatus.IN_REVIEW)

    if case.status == RmaStatus.NEW:
        subtitle = "Новая рекламация — разберите и ответьте клиенту"
    elif case.status == RmaStatus.IN_REVIEW:
        subtitle = "На рассмотрении — не забудьте вернуться с решением"
    elif case.status == RmaStatus.ACCEPTED:
        subtitle = "Принята — ведём замену или ремонт"
    elif case.status == RmaStatus.REJECTED:
        subtitle = "Отклонена"
    else:
        subtitle = "Решена"

    chips = _chips(
        case.get_status_display(),
        f"с/н {case.serial_number}" if case.serial_number else "",
        f"заказ {case.order.number}" if case.order_id and case.order is not None else "",
    )

    return WorkListCard(
        pk=case.pk,
        title=f"#{case.pk} · {case.subject}",
        url=url,
        subtitle=subtitle,
        text=client_label,
        waiting=_wait_since(case.created_at, now) if fresh else "",
        chips=chips,
        primary_label="Разобрать" if fresh else "Открыть",
        primary_url=url,
        urgent=case.status == RmaStatus.NEW,
    )


_BUILDERS: dict[str, Any] = {
    "lead": lead_card,
    "conversation": conversation_card,
    "company": company_card,
    "client": client_card,
    "quote": quote_card,
    "order": order_card,
    "rmacase": rma_card,
}


def build_work_cards(objects: list[Any], kind: str, user: User) -> list[WorkListCard]:
    """Build semantic cards for one page of changelist objects.

    Raises KeyError for an unknown kind — a wiring bug, not data.
    """
    builder = _BUILDERS[kind]
    now = timezone.now()
    return [builder(obj, user, now) for obj in objects]

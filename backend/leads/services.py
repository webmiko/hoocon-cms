"""Lead notification helpers, manager assignment, and processing stats.

Admin stickers use count_new_leads(); Celery email uses render_lead_notification.
Manager ownership: assignee (в работе) / processed_by (завершил).
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from email.utils import parseaddr
from typing import Any

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.signing import BadSignature, Signer
from django.db import transaction
from django.db.models import (
    Avg,
    Count,
    DurationField,
    Exists,
    ExpressionWrapper,
    F,
    OuterRef,
    Q,
    QuerySet,
)
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone

from leads.models import Lead
from leads.rfq_bundle import normalize_rfq_company

User = get_user_model()

# Client confirmation email copy (public site contacts, see frontend Layout).
_SITE_BRAND = "Hoocon"
_SITE_COMPANY = 'ООО "ХОГОН"'
_SITE_PHONE = "8 800 350-58-98"
_SITE_PHONE_TEL = "+78003505898"
_CLIENT_RESPONSE_TIME = "2 рабочих часов"

# Fixed assignee for ООО Атерна (overrides round-robin).
_ATERNA_ASSIGNEE_EMAIL = "assistant@hoocon.ru"
_ATERNA_COMPANY_LABELS = frozenset(
    {
        "ооо атерна",
        "атерна",
    },
)


def parse_notify_emails(raw: str) -> list[str]:
    """Split LEAD_NOTIFY_EMAIL into unique addresses.

    Args:
        raw: comma- and/or semicolon-separated emails.

    Returns:
        Deduplicated list of non-empty addresses (order preserved).
    """
    seen: set[str] = set()
    result: list[str] = []
    for chunk in raw.replace(";", ",").split(","):
        addr = parseaddr(chunk.strip())[1].strip()
        if not addr:
            continue
        key = addr.lower()
        if key in seen:
            continue
        seen.add(key)
        result.append(addr)
    return result


def normalize_company_label(raw: str) -> str:
    """Collapse spaces, casefold, strip quotes for company routing rules."""
    text = normalize_rfq_company(raw)
    for ch in "«»\"'":
        text = text.replace(ch, "")
    return " ".join(text.split())


def is_aterna_company(company: str) -> bool:
    """Whether the lead belongs to ООО Атерна (flexible spelling)."""
    return normalize_company_label(company) in _ATERNA_COMPANY_LABELS


def pinned_rule_for_company(company: str) -> Any | None:
    """Active Admin-editable pinned rule for a company label, or None.

    Match is by the same normalized key as the Aterna rule, so spelling
    variations («ООО "Ромашка"» vs «ооо ромашка») hit the same rule.
    """
    from leads.models import CompanyManagerRule

    key = normalize_company_label(company)
    if not key:
        return None
    retarget_pin_to_card_owner(key)
    return CompanyManagerRule.objects.filter(company_key=key, is_active=True).select_related("assignee").first()


def sync_company_pin(company: Any, *, pinned: bool, previous_key: str = "") -> None:
    """Create or drop the lead-routing row for a company card.

    The pinned-company list does not grow a second card. The switch on the
    company card writes one ``CompanyManagerRule`` for the responsible manager,
    or removes it. ``previous_key`` is the key before a rename, so the old row
    follows the new name instead of being left behind.

    Args:
        company: saved ``crm.Company`` with ``name``, ``company_key`` and ``assignee``.
        pinned: whether this company should route new leads to its assignee.
        previous_key: company key before this save. Empty when the card is new.
    """
    from leads.models import CompanyManagerRule

    keys = {key for key in (previous_key, company.company_key) if key}
    rules = list(CompanyManagerRule.objects.filter(company_key__in=keys).order_by("pk"))
    primary = rules[0] if rules else None
    extra_ids = [rule.pk for rule in rules if primary is None or rule.pk != primary.pk]
    if extra_ids:
        CompanyManagerRule.objects.filter(pk__in=extra_ids).delete()
    released = {rule.assignee_id for rule in rules if rule.assignee_id}
    if not pinned or company.assignee_id is None:
        if primary is not None:
            released.add(primary.assignee_id)
            primary.delete()
        for assignee_id in released:
            release_queue_mode_without_pins(assignee_id)
        return
    previous_assignee_id = primary.assignee_id if primary is not None else None
    if primary is None:
        primary = CompanyManagerRule(company_label=company.name, assignee=company.assignee)
    else:
        primary.company_label = company.name
        primary.assignee = company.assignee
        primary.is_active = True
    primary.save()
    for assignee_id in released:
        if assignee_id != company.assignee_id:
            release_queue_mode_without_pins(assignee_id)
    if previous_assignee_id and previous_assignee_id != company.assignee_id:
        release_queue_mode_without_pins(previous_assignee_id)


def retarget_pin_to_card_owner(company_key: str) -> bool:
    """Move the pin to whoever the company card names. The card itself stays.

    Returns:
        True when a pin row changed manager.
    """
    if not company_key:
        return False
    from crm.models import Company
    from leads.models import CompanyManagerRule

    owner_id = Company.objects.filter(company_key=company_key).values_list("assignee_id", flat=True).first()
    if not owner_id:
        return False
    updated = (
        CompanyManagerRule.objects.filter(company_key=company_key)
        .exclude(assignee_id=owner_id)
        .update(
            assignee_id=owner_id,
        )
    )
    return updated > 0


def release_queue_mode_without_pins(assignee_id: int | None) -> None:
    """A manager with no companies left returns to the shared queue.

    ``pinned_only`` without a single active company would drop every new lead
    until someone opens the switch by hand.
    """
    if not assignee_id:
        return
    from leads.models import CompanyManagerRule, ManagerQueueMode

    if CompanyManagerRule.objects.filter(assignee_id=assignee_id, is_active=True).exists():
        return
    ManagerQueueMode.objects.filter(assignee_id=assignee_id, pinned_only=True).update(pinned_only=False)


def align_pinned_rules_to_company_assignee() -> int:
    """Point each pin at the company card's responsible person.

    The pin list must not gather every company under one manager. The card
    keeps its assignee; only a drifted pin row is moved to that same person.
    A card with no assignee is left alone.

    Returns:
        How many pin rows were moved.
    """
    from crm.models import Company
    from leads.models import CompanyManagerRule

    rules = list(CompanyManagerRule.objects.all().only("pk", "company_key", "assignee_id"))
    if not rules:
        return 0
    owners = {
        row["company_key"]: row["assignee_id"]
        for row in Company.objects.filter(company_key__in=[rule.company_key for rule in rules]).values(
            "company_key",
            "assignee_id",
        )
    }
    moved = 0
    for rule in rules:
        if rule.company_key not in owners:
            continue
        owner_id = owners[rule.company_key]
        if owner_id is None or owner_id == rule.assignee_id:
            continue
        CompanyManagerRule.objects.filter(pk=rule.pk).update(assignee_id=owner_id)
        moved += 1
    return moved


def company_owner_assignee(company: str, *, client: Any | None = None) -> Any | None:
    """CRM owner of a company: assignee of an existing Client card.

    Sticky ownership: once a contact card is pinned to a manager (by lead
    assignment or manually in Admin), later leads from the same company go
    to that manager. The lead's own ``client`` card wins over other cards
    of the same company; among other cards the earliest claim wins.

    Match runs on the indexed ``Client.company_key`` (same normalization as
    ``CompanyManagerRule.company_key``) — a single DB lookup, not a Python
    scan of every assigned card.
    """
    from crm.models import Client as CrmClient

    # Карточка клиента с закреплённым менеджером побеждает даже при
    # пустом lead.company — связь «клиент → его менеджер» прямая.
    if client is not None:
        pick = getattr(client, "assignee", None)
        if pick is not None and pick.is_active and pick.is_staff:
            return pick

    key = normalize_company_label(company)
    if not key:
        return None

    owners = (
        CrmClient.objects.filter(
            company_key=key,
            assignee__isnull=False,
            assignee__is_active=True,
            assignee__is_staff=True,
        )
        .select_related("assignee")
        .order_by("created_at", "pk")
    )
    if client is not None:
        owners = owners.exclude(pk=client.pk)
    first = owners.first()
    if first is not None:
        return first.assignee

    # Unverified leads keep their cards neutral (company is not copied),
    # so the same-company claim lives on the lead rows of claimed cards.
    lead_claims = (
        Lead.objects.filter(
            client__assignee__isnull=False,
            client__assignee__is_active=True,
            client__assignee__is_staff=True,
        )
        .exclude(company="")
        .values_list("client_id", "company")
        .distinct()
    )
    if client is not None:
        lead_claims = lead_claims.exclude(client_id=client.pk)
    claimed = {cid for cid, lead_company in lead_claims if normalize_company_label(lead_company) == key}
    if not claimed:
        return None
    first = CrmClient.objects.filter(pk__in=claimed).select_related("assignee").order_by("created_at", "pk").first()
    return first.assignee if first is not None else None


def lookup_aterna_assignee() -> Any | None:
    """Active staff user for Aterna leads (Людмила, assistant@hoocon.ru)."""
    return (
        User.objects.filter(
            email__iexact=_ATERNA_ASSIGNEE_EMAIL,
            is_staff=True,
            is_active=True,
        )
        .order_by("pk")
        .first()
    )


def _assign_lead_to_user(lead: Lead, pick: Any) -> Any:
    """Persist assignee on lead and linked CRM client (when empty)."""
    with transaction.atomic():
        locked = Lead.objects.select_for_update().get(pk=lead.pk)
        locked.assignee = pick
        locked.save(update_fields=["assignee", "updated_at"])

        if locked.client_id:
            from crm.models import Client as CrmClient

            client = CrmClient.objects.select_for_update().get(pk=locked.client_id)
            if client.assignee_id is None:
                client.assignee = pick
                client.save(update_fields=["assignee", "updated_at"])

    lead.refresh_from_db()
    return pick


def assign_lead_to_user(lead: Lead, user: Any) -> Any:
    """Explicitly pin ``lead`` to ``user`` and claim the CRM client if free.

    Same persistence as the pipeline steps (select_for_update + client
    backfill) — for channel-specific owners, e.g. an inbound letter in a
    manager's personal mailbox assigns to that manager directly.
    """
    return _assign_lead_to_user(lead, user)


def assign_lead_on_create(lead: Lead) -> Any | None:
    """Assign manager on a new lead: pinned rule → Aterna → CRM owner → round-robin.

    Pinned company rules (Admin), the code-level Aterna rule and an
    existing CRM owner of the company run before rotation and keep the
    RR cursor untouched. A rule/owner whose assignee is inactive or
    non-staff is skipped — the lead falls through to the next step
    rather than staying unassigned by accident.
    """
    rule = pinned_rule_for_company(lead.company)
    if rule is not None:
        pick = rule.assignee
        if pick is not None and pick.is_active and pick.is_staff:
            return _assign_lead_to_user(lead, pick)
    if is_aterna_company(lead.company):
        pick = lookup_aterna_assignee()
        if pick is not None:
            return _assign_lead_to_user(lead, pick)
    owner = company_owner_assignee(lead.company, client=getattr(lead, "client", None))
    if owner is not None:
        return _assign_lead_to_user(lead, owner)
    return assign_lead_round_robin(lead)


def manager_rotation_queryset() -> QuerySet[Any]:
    """Pool for auto-assignment: only **active** managers.

    Filters: ``is_active=True``, ``is_staff=True``, group «Менеджер»,
    non-empty login email. Inactive users never receive new round-robin
    assignments (and should not get ``assign_manager`` notify).

    Excluded from the pool:
    - ``assistant@hoocon.ru`` — she handles ООО Атерна only (invariant,
      enforced in code so she stays out of rotation even without an
      Admin rule);
    - managers with ``ManagerQueueMode.pinned_only`` and at least one active
      company. The switch alone, after the last company is removed, does not
      take them out of the queue.

    Returns:
        User queryset ordered by primary key (stable round-robin order).
    """
    from accounts.roles import GROUP_MANAGER
    from leads.models import CompanyManagerRule, ManagerQueueMode

    has_company = CompanyManagerRule.objects.filter(assignee_id=OuterRef("assignee_id"), is_active=True)
    exclusive = ManagerQueueMode.objects.filter(pinned_only=True).filter(Exists(has_company)).values("assignee_id")
    return (
        User.objects.filter(
            is_active=True,
            is_staff=True,
            groups__name=GROUP_MANAGER,
        )
        .exclude(email="")
        .exclude(email__iexact=_ATERNA_ASSIGNEE_EMAIL)
        .exclude(pk__in=exclusive)
        .order_by("pk")
        .distinct()
    )


def assign_lead_round_robin(lead: Lead) -> Any | None:
    """Assign the next manager from the rotation pool to ``lead``.

    Only runs when SiteSettings ``lead_routing_mode`` is an assign mode.
    Empty pool → no-op (returns None). Uses ``select_for_update`` on the
    SiteSettings singleton so concurrent creates advance the cursor safely.

    Args:
        lead: saved Lead (preferably already linked to a CRM Client).

    Returns:
        Assigned User, or None when mode is off / pool empty.
    """
    from sitesettings.models import SiteSettings

    with transaction.atomic():
        SiteSettings.load()
        site = SiteSettings.objects.select_for_update().get(
            pk=SiteSettings.SINGLETON_PK,
        )
        mode = site.lead_routing_mode
        if mode not in (
            SiteSettings.LeadRoutingMode.ASSIGN_SALES,
            SiteSettings.LeadRoutingMode.ASSIGN_MANAGER,
        ):
            return None

        managers = list(manager_rotation_queryset())
        if not managers:
            return None

        last_id = site.lead_rr_last_user_id
        ids = [user.pk for user in managers]
        if last_id is not None and last_id in ids:
            pick = managers[(ids.index(last_id) + 1) % len(managers)]
        else:
            pick = managers[0]

        site.lead_rr_last_user = pick
        site.save(update_fields=["lead_rr_last_user", "updated_at"])

        return _assign_lead_to_user(lead, pick)


def resolve_lead_notify_recipients(lead: Lead) -> list[str]:
    """Pick notification To: addresses for a new lead.

    Company pinned to a manager (Aterna code rule, Admin
    ``CompanyManagerRule``, or an existing CRM owner) or
    ``assign_manager`` mode + **active** assignee with email → that
    User.email. Otherwise ``LEAD_NOTIFY_EMAIL`` (sales@ list).

    Args:
        lead: Lead (use ``select_related("assignee")`` when possible).

    Returns:
        Deduplicated recipient list (may be empty if env unset).
    """
    from sitesettings.models import SiteSettings

    sales = parse_notify_emails(getattr(settings, "LEAD_NOTIFY_EMAIL", "") or "")
    site = SiteSettings.load()
    pinned = is_aterna_company(lead.company) or pinned_rule_for_company(lead.company) is not None
    if not pinned:
        # Прямой owner-check по lead.client пропускаем: RR/наследование
        # проставило карточке assignee этой же заявки — это не заранее
        # закреплённый владелец. Owner ищем по company_label (company_key
        # любых карточек, включая эту — там пин ставится до lead и он
        # значит уже «заведомо закреплённую» компанию).
        pinned = company_owner_assignee(lead.company) is not None
    if pinned or site.lead_routing_mode == SiteSettings.LeadRoutingMode.ASSIGN_MANAGER:
        assignee = getattr(lead, "assignee", None)
        if assignee is not None and getattr(assignee, "is_active", False) and getattr(assignee, "is_staff", False):
            addr = (getattr(assignee, "email", "") or "").strip()
            if addr:
                return parse_notify_emails(addr)
    return sales


def count_new_leads(*, user: Any | None = None) -> int:
    """Return unread new leads for the admin sticker / dashboard.

    Counts leads with status=new and seen_at IS NULL.
    When ``user`` is set and is not a superuser, count is limited to leads
    visible via :func:`scope_leads_for_manager` (unassigned NEW pool + own).

    Args:
        user: optional staff user for scoped counting.

    Returns:
        Non-negative count of unread new leads.
    """
    qs = Lead.objects.filter(
        status=Lead.LeadStatus.NEW,
        seen_at__isnull=True,
    )
    if user is not None:
        qs = scope_leads_for_manager(qs, user)
    return qs.count()


def scope_leads_for_manager(queryset: QuerySet[Lead], user: Any) -> QuerySet[Lead]:
    """Limit leads for a working manager in Admin.

    Superuser / «Админ» / «Аналитик» see all (see ``staff_sees_all_leads``).
    A regular staff manager sees:
    - unassigned new leads (shared pool: NEW and assignee IS NULL);
    - leads assigned to them (``assignee``), including NEW with assignee;
    - leads they finished (``processed_by``);
    - leads on CRM clients they own (``client.assignee``).

    Activity authorship does **not** unlock a foreign lead (closes IDOR via
    ``Activity.lead`` + author self-assignment).

    Args:
        queryset: base Lead queryset (may already be annotated).
        user: authenticated staff user.

    Returns:
        Filtered queryset (``.distinct()`` when joins are needed).
    """
    from accounts.roles import staff_sees_all_leads

    if staff_sees_all_leads(user):
        return queryset
    if not getattr(user, "is_authenticated", False) or not getattr(user, "pk", None):
        return queryset.none()

    return queryset.filter(
        Q(status=Lead.LeadStatus.NEW, assignee__isnull=True)
        | Q(assignee_id=user.pk)
        | Q(processed_by_id=user.pk)
        | Q(client__assignee_id=user.pk),
    ).distinct()


def lead_visible_to_manager(lead: Lead | None, user: Any) -> bool:
    """Whether ``user`` may link/see this lead under manager scope.

    Args:
        lead: Lead instance or None (None is always allowed for empty FK).
        user: staff user.

    Returns:
        True when lead is None or present in the scoped queryset.
    """
    if lead is None:
        return True
    return scope_leads_for_manager(Lead.objects.filter(pk=lead.pk), user).exists()


def mark_lead_seen(lead_id: int) -> bool:
    """Mark a lead as seen when a manager opens it in Admin.

    Only updates rows that are still unseen. Does not change status
    (тег «Новая» остаётся до ручной смены статуса).

    Args:
        lead_id: Lead primary key.

    Returns:
        True if a row was updated.
    """
    updated = Lead.objects.filter(pk=lead_id, seen_at__isnull=True).update(
        seen_at=timezone.now(),
    )
    return updated > 0


def manager_display_name(user: Any) -> str:
    """Human-readable manager label for Admin / stats.

    Args:
        user: Django user instance.

    Returns:
        Full name, or username if name is empty.
    """
    full = (user.get_full_name() or "").strip()
    return full or user.get_username()


def take_lead_in_work(lead: Lead, manager: Any) -> tuple[Lead, bool]:
    """Assign lead to manager and set status to in_progress.

    Uses select_for_update; skips overwrite if another assignee already set.

    Args:
        lead: Lead to claim.
        manager: staff user taking the lead.

    Returns:
        ``(lead, taken)`` — ``taken`` is False when another assignee held it.
    """
    with transaction.atomic():
        locked = Lead.objects.select_for_update().get(pk=lead.pk)
        if locked.assignee_id and locked.assignee_id != manager.pk:
            lead.refresh_from_db()
            return lead, False
        was_free = locked.assignee_id is None
        locked.assignee = manager
        locked.status = Lead.LeadStatus.IN_PROGRESS
        if locked.seen_at is None:
            locked.seen_at = timezone.now()
        locked.save(
            update_fields=["assignee", "status", "seen_at", "updated_at"],
        )
        if was_free:
            lead_id = locked.pk
            transaction.on_commit(lambda: _enqueue_lead_taken_notice(lead_id))
        lead.refresh_from_db()
    _log_manager_activity(
        lead,
        author=manager,
        subject=f"Взята в работу: {manager_display_name(manager)}",
        body="Статус → В работе",
    )
    return lead, True


def _enqueue_lead_taken_notice(lead_id: int) -> None:
    from leads.tasks import send_lead_taken_notice

    send_lead_taken_notice.delay(lead_id)


def apply_lead_manager_on_save(lead: Lead, *, actor: Any) -> None:
    """Fill assignee / processed_* from status transitions (in-memory).

    Call before ``lead.save()`` from Admin ``save_model``.
    Leaving DONE clears processed_* so stats stay accurate.

    Args:
        lead: Lead being saved (may be unsaved status change).
        actor: current staff user performing the save.
    """
    if lead.status != Lead.LeadStatus.DONE:
        if lead.processed_by_id is not None or lead.processed_at is not None:
            lead.processed_by = None
            lead.processed_at = None
    if lead.status == Lead.LeadStatus.IN_PROGRESS and lead.assignee_id is None:
        lead.assignee = actor
    if lead.status == Lead.LeadStatus.DONE:
        if lead.processed_by_id is None:
            lead.processed_by = actor
        if lead.processed_at is None:
            lead.processed_at = timezone.now()
        if lead.assignee_id is None:
            lead.assignee = actor


def set_lead_status(lead: Lead, *, status: str, actor: Any) -> tuple[Lead, str | None]:
    """Update lead status from Admin kanban (or similar staff actions).

    ``in_progress`` uses :func:`take_lead_in_work` (no steal). Other statuses
    set the field and apply manager stamps via :func:`apply_lead_manager_on_save`.

    Args:
        lead: Lead to update (caller must already scope visibility).
        status: one of ``Lead.LeadStatus`` values.
        actor: staff user performing the change.

    Returns:
        ``(lead, error)`` — ``error`` is ``None`` on success, ``"invalid_status"``,
        or ``"conflict"`` when another assignee holds the lead.
    """
    allowed = {choice.value for choice in Lead.LeadStatus}
    if status not in allowed:
        return lead, "invalid_status"

    if status == Lead.LeadStatus.IN_PROGRESS:
        updated, taken = take_lead_in_work(lead, actor)
        if not taken:
            return updated, "conflict"
        return updated, None

    prev_status = lead.status
    lead.status = status
    apply_lead_manager_on_save(lead, actor=actor)
    lead.save()
    if status == Lead.LeadStatus.DONE and prev_status != Lead.LeadStatus.DONE:
        log_manager_activity(
            lead,
            author=actor,
            subject=f"Завершена: {manager_display_name(actor)}",
            body="Статус → Завершена",
        )
    elif status == Lead.LeadStatus.NEW and prev_status != Lead.LeadStatus.NEW:
        log_manager_activity(
            lead,
            author=actor,
            subject=f"Возвращена в новые: {manager_display_name(actor)}",
            body="Статус → Новая",
        )
    lead.refresh_from_db()
    return lead, None


def log_manager_activity(
    lead: Lead,
    *,
    author: Any,
    subject: str,
    body: str = "",
) -> None:
    """Public wrapper for CRM Activity on manager actions."""
    _log_manager_activity(lead, author=author, subject=subject, body=body)


def _log_manager_activity(
    lead: Lead,
    *,
    author: Any,
    subject: str,
    body: str = "",
) -> None:
    """Best-effort CRM Activity when manager ownership changes.

    Args:
        lead: related Lead (needs client for Activity).
        author: staff user.
        subject: short activity title.
        body: optional details.
    """
    if not lead.client_id:
        return
    from crm.models import Activity, ActivityType

    Activity.objects.create(
        client_id=lead.client_id,
        lead=lead,
        activity_type=ActivityType.STATUS,
        subject=subject[:300],
        body=body,
        author=author,
    )


def build_lead_processing_stats(
    *,
    since: datetime | None = None,
    queryset: QuerySet[Lead] | None = None,
) -> dict[str, Any]:
    """Aggregate lead processing totals and per-manager breakdown.

    Uses grouped annotations to avoid N+1 per manager.

    Args:
        since: optional lower bound for ``done_in_period`` / avg time
            (uses ``processed_at``).
        queryset: optional Lead queryset (manager scope). Defaults to all.

    Returns:
        Dict with ``totals``, ``managers``, ``since`` ISO string or None.
    """
    base = queryset if queryset is not None else Lead.objects.all()
    status_counts = {row["status"]: row["n"] for row in base.values("status").annotate(n=Count("id"))}
    totals: dict[str, Any] = {
        "new": status_counts.get(Lead.LeadStatus.NEW, 0),
        "in_progress": status_counts.get(Lead.LeadStatus.IN_PROGRESS, 0),
        "done": status_counts.get(Lead.LeadStatus.DONE, 0),
        "unassigned_open": base.filter(
            status__in=(Lead.LeadStatus.NEW, Lead.LeadStatus.IN_PROGRESS),
            assignee__isnull=True,
        ).count(),
    }
    done_filter = Q(status=Lead.LeadStatus.DONE)
    period_done = done_filter
    if since is not None:
        period_done &= Q(processed_at__gte=since)

    duration = ExpressionWrapper(
        F("processed_at") - F("created_at"),
        output_field=DurationField(),
    )
    done_qs = base.filter(done_filter, processed_at__isnull=False)
    if since is not None:
        done_qs = done_qs.filter(processed_at__gte=since)
    totals["done_in_period"] = done_qs.count()
    avg_duration = done_qs.aggregate(avg_duration=Avg(duration))["avg_duration"]
    totals["avg_hours_to_done"] = round(avg_duration.total_seconds() / 3600, 1) if avg_duration else None

    assignee_rows = (
        base.exclude(assignee_id=None)
        .values("assignee_id")
        .annotate(
            assigned_open=Count(
                "id",
                filter=Q(status__in=(Lead.LeadStatus.NEW, Lead.LeadStatus.IN_PROGRESS)),
            ),
            in_progress=Count(
                "id",
                filter=Q(status=Lead.LeadStatus.IN_PROGRESS),
            ),
        )
    )
    processed_rows = (
        base.exclude(processed_by_id=None)
        .filter(status=Lead.LeadStatus.DONE)
        .values("processed_by_id")
        .annotate(
            done_total=Count("id"),
            done_in_period=Count("id", filter=period_done),
            avg_duration=Avg(
                duration,
                filter=Q(processed_at__isnull=False) & period_done,
            ),
        )
    )
    by_assignee = {row["assignee_id"]: row for row in assignee_rows}
    by_processed = {row["processed_by_id"]: row for row in processed_rows}
    staff_ids = set(by_assignee) | set(by_processed)

    managers: list[dict[str, Any]] = []
    if staff_ids:
        users = User.objects.filter(pk__in=staff_ids).order_by("first_name", "username")
        for user in users:
            a = dict(by_assignee.get(user.pk, {}))
            p = dict(by_processed.get(user.pk, {}))
            mgr_avg = p.get("avg_duration")
            managers.append(
                {
                    "user_id": user.pk,
                    "username": user.get_username(),
                    "display_name": manager_display_name(user),
                    "assigned_open": a.get("assigned_open", 0),
                    "in_progress": a.get("in_progress", 0),
                    "done_total": p.get("done_total", 0),
                    "done_in_period": p.get("done_in_period", 0),
                    "avg_hours_to_done": (
                        round(mgr_avg.total_seconds() / 3600, 1) if isinstance(mgr_avg, timedelta) else None
                    ),
                },
            )

    managers.sort(key=lambda row: (-row["done_in_period"], -row["assigned_open"]))
    return {
        "totals": totals,
        "managers": managers,
        "since": since.isoformat() if since else None,
    }


def new_leads_changelist_url() -> str:
    """Relative Admin URL for unread new leads (matches sticker count).

    Returns:
        Path with status=new and seen_at empty.
    """
    base = reverse("admin:leads_lead_changelist")
    return f"{base}?status__exact=new&seen_at__isempty=1"


def lead_sales_notice_id(lead_id: int) -> str:
    """Message-ID of the first sales letter, so a later reply stays in that thread."""
    return f"<lead-{lead_id}-new@{_notify_mail_domain()}>"


def lead_taken_notice_id(lead_id: int) -> str:
    """Message-ID of the reply that names the manager who took the lead."""
    return f"<lead-{lead_id}-taken@{_notify_mail_domain()}>"


def _notify_mail_domain() -> str:
    site = getattr(settings, "SITE_URL", "") or "https://hoocon.ru"
    host = site.split("://", 1)[-1].split("/", 1)[0].split(":", 1)[0]
    return host or "hoocon.ru"


_LEAD_TAKE_TOKEN_SALT = "leads.assign_me.sales"


def build_lead_take_token(lead_id: int) -> str:
    """Signed token embedded in the sales-letter «Взять» link.

    Proves the manager came from the shared sales notice rather than
    enumerating arbitrary lead IDs.
    """
    return Signer(salt=_LEAD_TAKE_TOKEN_SALT).sign(str(lead_id))


def valid_lead_take_token(lead_id: int, raw_token: str) -> bool:
    """True when ``raw_token`` is a valid sales-link token for ``lead_id``."""
    token = (raw_token or "").strip()
    if not token:
        return False
    try:
        unsigned = Signer(salt=_LEAD_TAKE_TOKEN_SALT).unsign(token)
    except BadSignature:
        return False
    return unsigned == str(lead_id)


def build_lead_admin_url(lead_id: int) -> str:
    """Absolute Admin change URL for a lead (for email body).

    Args:
        lead_id: Lead primary key.

    Returns:
        Absolute URL using SITE_URL.
    """
    site = getattr(settings, "SITE_URL", "").rstrip("/") or "https://hoocon.ru"
    path = reverse("admin:leads_lead_change", args=[lead_id])
    return f"{site}{path}"


def render_lead_notification(lead: Lead) -> tuple[str, str, str]:
    """Build subject, plain text, and HTML bodies for a new-lead email.

    Args:
        lead: saved Lead instance (with optional sku / assignee / items).

    Returns:
        Tuple of (subject, text_body, html_body).
    """
    from crm.mail_links import build_yandex_compose_web_url, format_lead_reply_subject

    site_url = getattr(settings, "SITE_URL", "").rstrip("/") or "https://hoocon.ru"
    admin_url = build_lead_admin_url(lead.pk)
    inbox_url = site_url + new_leads_changelist_url()
    assignee = getattr(lead, "assignee", None)
    assignee_display = manager_display_name(assignee) if assignee is not None else ""
    items = list(lead.items.select_related("sku").order_by("sort_order", "id"))
    is_continuation = lead.rfq_bundle_root_id is not None
    root = lead.rfq_bundle_root
    reply_url = build_yandex_compose_web_url(
        to=lead.email,
        subject=f"Re: {format_lead_reply_subject(lead)}",
        from_email=(getattr(assignee, "email", "") or "").strip(),
    )
    take_url = ""
    call_url = ""
    if assignee is None:
        token = build_lead_take_token(lead.pk)
        take_url = f"{site_url}{reverse('admin:leads_lead_assign_me', args=[lead.pk])}?t={token}"
        phone = (lead.phone or "").strip()
        digits = "".join(ch for ch in phone if ch.isdigit() or ch == "+")
        if digits:
            call_url = f"tel:{digits}"
    context = {
        "lead": lead,
        "site_url": site_url,
        "admin_url": admin_url,
        "inbox_url": inbox_url,
        "lead_type_display": lead.get_lead_type_display(),
        "assignee_display": assignee_display,
        "lead_items": items,
        "is_continuation": is_continuation,
        "bundle_root": root,
        "reply_url": reply_url,
        "take_url": take_url,
        "call_url": call_url,
    }
    if is_continuation and root is not None:
        subject = f"Продолжение КП #{root.pk} → заявка #{lead.pk}: {lead.get_lead_type_display()} от {lead.name}"
    else:
        subject = f"Новая заявка #{lead.pk}: {lead.get_lead_type_display()} от {lead.name}"
    text_body = render_to_string("leads/email/new_lead.txt", context).strip()
    html_body = render_to_string("leads/email/new_lead.html", context).strip()
    return subject, text_body, html_body


def render_lead_taken_notice(lead: Lead) -> tuple[str, str, str]:
    """Subject and bodies for the sales-thread reply after a manager takes a lead.

    The subject keeps the original one with ``Re:``, so the mailbox groups it
    with the first letter even when threading headers are dropped.
    """
    original, _text, _html = render_lead_notification(lead)
    subject = original if original.lower().startswith("re:") else f"Re: {original}"
    name = manager_display_name(lead.assignee) if lead.assignee_id else ""
    context = {
        "lead": lead,
        "manager_name": name,
        "admin_url": build_lead_admin_url(lead.pk),
    }
    text_body = render_to_string("leads/email/lead_taken.txt", context).strip()
    html_body = render_to_string("leads/email/lead_taken.html", context).strip()
    return subject, text_body, html_body


def resolve_lead_reply_to(lead: Lead) -> str:
    """Reply-To mailbox for the client confirmation email.

    Active staff assignee → their email; otherwise the first address from
    ``LEAD_NOTIFY_EMAIL`` (sales list). Empty string = no Reply-To header.

    Args:
        lead: Lead (use ``select_related("assignee")`` when possible).

    Returns:
        Email address or empty string.
    """
    assignee = getattr(lead, "assignee", None)
    if assignee is not None and getattr(assignee, "is_active", False) and getattr(assignee, "is_staff", False):
        addr = (getattr(assignee, "email", "") or "").strip()
        if addr:
            return addr
    sales = parse_notify_emails(getattr(settings, "LEAD_NOTIFY_EMAIL", "") or "")
    return sales[0] if sales else ""


def _client_signature(lead: Lead, assignee: Any | None) -> dict[str, str]:
    """Signature block for the client confirmation — personal manager contacts.

    Format: ``С уважением, {name}`` / ``{company}`` / ``{phone} | {email}``.
    Contacts come from ``crm.manager_signatures`` (per-mailbox profile);
    without an assignee — generic sales signature (site phone + Reply-To).

    Args:
        lead: Lead (for the Reply-To fallback).
        assignee: staff user or None.

    Returns:
        Dict with name/company/phone/tel_href/email display values.
    """
    from crm.manager_signatures import manager_signature_contacts

    reply_to = resolve_lead_reply_to(lead)
    if assignee is not None:
        email = (getattr(assignee, "email", "") or "").strip()
        contacts = manager_signature_contacts(email) or {}
        phone = (contacts.get("phone") or "").strip()
        return {
            "name": contacts.get("name") or manager_display_name(assignee),
            "company": contacts.get("company") or _SITE_COMPANY,
            "phone": phone,
            "tel_href": "+" + re.sub(r"\D", "", phone) if phone else "",
            "email": email or reply_to,
        }
    return {
        "name": f"Команда продаж {_SITE_BRAND}",
        "company": _SITE_COMPANY,
        "phone": _SITE_PHONE,
        "tel_href": _SITE_PHONE_TEL,
        "email": reply_to,
    }


def render_lead_client_confirmation(lead: Lead) -> tuple[str, str, str]:
    """Build subject, plain text, and HTML bodies for the client confirmation.

    «Заявка принята в работу» — номер, тема, дата, позиции и ведущий менеджер.

    Args:
        lead: saved Lead instance (with optional assignee / items).

    Returns:
        Tuple of (subject, text_body, html_body).
    """
    site_url = getattr(settings, "SITE_URL", "").rstrip("/") or "https://hoocon.ru"
    assignee = getattr(lead, "assignee", None)
    assignee_display = manager_display_name(assignee) if assignee is not None else ""
    items = list(lead.items.select_related("sku").order_by("sort_order", "id"))
    signature = _client_signature(lead, assignee)
    context = {
        "lead": lead,
        "site_url": site_url,
        "site_phone": _SITE_PHONE,
        "brand_name": _SITE_BRAND,
        "lead_type_display": lead.get_lead_type_display(),
        "assignee_display": assignee_display,
        "lead_items": items,
        "response_time": _CLIENT_RESPONSE_TIME,
        "signature": signature,
    }
    subject = f"Мы получили вашу заявку №{lead.pk}"
    text_body = render_to_string("leads/email/lead_client_confirm.txt", context).strip()
    html_body = render_to_string("leads/email/lead_client_confirm.html", context).strip()
    return subject, text_body, html_body

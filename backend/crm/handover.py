"""Manager offboarding & handover service layer (full and partial transfer).

Transfers active CRM ownership from a departing or reassigned manager to an
active manager in one atomic transaction while preserving historical
attribution (closed leads, quotes, emails, calls, activities, finished touches,
closed chats).
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Count, Exists, OuterRef, Q, QuerySet
from django.utils import timezone

from accounts.offboarding import deactivate_staff_user
from accounts.roles import GROUP_ADMIN, GROUP_MANAGER
from crm.models import (
    Activity,
    ActivityType,
    Client,
    Company,
    EmailTemplate,
    HandoverMode,
    ManagerHandover,
    PlannedTouch,
    PlannedTouchStatus,
)
from leads.models import CompanyManagerRule, Lead
from leads.services import (
    _ATERNA_ASSIGNEE_EMAIL,
    manager_display_name,
    release_queue_mode_without_pins,
)
from supportchat.models import Conversation, ConversationStatus, Message, MessageDirection

logger = logging.getLogger("hoocon.crm")

User = get_user_model()

OPEN_LEAD_STATUSES: tuple[str, ...] = (Lead.LeadStatus.NEW, Lead.LeadStatus.IN_PROGRESS)
FINISHED_TOUCH_STATUSES: tuple[str, ...] = (PlannedTouchStatus.REACHED, PlannedTouchStatus.DONE)
HANDOVER_ACTIVITY_SUBJECT_PREFIX: str = "Клиент передан:"


@dataclass(frozen=True)
class HandoverCounts:
    """Count of transferable CRM records across all 6 active entity types."""

    companies: int = 0
    clients: int = 0
    leads: int = 0
    planned_touches: int = 0
    conversations: int = 0
    company_rules: int = 0

    @property
    def total(self) -> int:
        return (
            self.companies + self.clients + self.leads + self.planned_touches + self.conversations + self.company_rules
        )

    def as_dict(self) -> dict[str, int]:
        return {
            "companies": self.companies,
            "clients": self.clients,
            "leads": self.leads,
            "planned_touches": self.planned_touches,
            "conversations": self.conversations,
            "company_rules": self.company_rules,
        }


@dataclass(frozen=True)
class HandoverPreview:
    """Dry-run counts and external offboarding warnings for a handover."""

    counts: HandoverCounts
    exclusive_templates: list[str]
    active_mailbox: str
    has_vpbx: bool
    vpbx_extension: str
    is_aterna_assignee: bool


@dataclass(frozen=True)
class SourceCandidate:
    """One staff user eligible as a handover source with aggregated counts."""

    user: Any
    counts: HandoverCounts
    display_name: str
    is_active: bool

    @property
    def total(self) -> int:
        return self.counts.total


@dataclass(frozen=True)
class _HandoverScope:
    """Resolved querysets for a single preview or execution."""

    companies: QuerySet[Company]
    clients: QuerySet[Client]
    leads: QuerySet[Lead]
    planned_touches: QuerySet[PlannedTouch]
    conversations: QuerySet[Conversation]
    company_rules: QuerySet[CompanyManagerRule]


def can_handover_manager(user: Any) -> bool:
    """Only active superuser or group «Админ» may transfer manager workload.

    Intentionally never uses ``staff_sees_all_leads`` because «Аналитик» is
    strictly read-only.
    """
    if user is None or not getattr(user, "is_authenticated", False):
        return False
    if not getattr(user, "is_active", False) or not getattr(user, "is_staff", False):
        return False
    if getattr(user, "is_superuser", False):
        return True
    groups = getattr(user, "groups", None)
    if groups is None:
        return False
    return bool(groups.filter(name=GROUP_ADMIN).exists())


def handover_target_candidates(*, exclude_user_id: int | None = None) -> QuerySet[Any]:
    """Active staff users eligible to receive transferred CRM workload.

    Excludes inactive users, non-staff users, pure «Аналитик» accounts, and
    optionally ``exclude_user_id`` (the source manager).
    """
    qs = (
        User.objects.filter(is_active=True, is_staff=True)
        .filter(Q(groups__name__in=(GROUP_MANAGER, GROUP_ADMIN)) | Q(is_superuser=True))
        .distinct()
        .order_by("first_name", "email", "pk")
    )
    if exclude_user_id is not None:
        qs = qs.exclude(pk=exclude_user_id)
    return qs


def _normalize_company_ids(company_ids: Iterable[int] | None) -> list[int]:
    if not company_ids:
        return []
    seen: set[int] = set()
    out: list[int] = []
    for raw in company_ids:
        try:
            pk = int(raw)
        except (TypeError, ValueError):
            continue
        if pk > 0 and pk not in seen:
            seen.add(pk)
            out.append(pk)
    return out


def _select_handover_scope(
    source_id: int,
    *,
    mode: str,
    company_ids: Iterable[int] | None = None,
    include_orphan_clients: bool = False,
) -> _HandoverScope:
    """Compute exact querysets for full or partial mode (shared by preview & execute)."""
    if mode not in (HandoverMode.FULL, HandoverMode.PARTIAL):
        raise ValueError("Неизвестный режим передачи дел.")

    if mode == HandoverMode.FULL:
        return _HandoverScope(
            companies=Company.objects.filter(assignee_id=source_id),
            clients=Client.objects.filter(assignee_id=source_id),
            leads=Lead.objects.filter(assignee_id=source_id, status__in=OPEN_LEAD_STATUSES),
            planned_touches=PlannedTouch.objects.filter(assignee_id=source_id).exclude(
                status__in=FINISHED_TOUCH_STATUSES
            ),
            conversations=Conversation.objects.filter(assignee_id=source_id, status=ConversationStatus.OPEN),
            company_rules=CompanyManagerRule.objects.filter(assignee_id=source_id),
        )

    selected_ids = _normalize_company_ids(company_ids)
    companies = (
        Company.objects.filter(assignee_id=source_id, pk__in=selected_ids) if selected_ids else Company.objects.none()
    )
    moved_company_rows = list(companies.values_list("pk", "company_key"))
    moved_company_ids = [row[0] for row in moved_company_rows]
    moved_company_keys = [row[1] for row in moved_company_rows if row[1]]

    client_filter = Q()
    if moved_company_ids:
        client_filter |= Q(company_ref_id__in=moved_company_ids)
    if include_orphan_clients:
        client_filter |= Q(company_ref__isnull=True)
    clients = (
        Client.objects.filter(assignee_id=source_id).filter(client_filter) if client_filter else Client.objects.none()
    )
    moved_client_ids = list(clients.values_list("pk", flat=True))

    lead_filter = Q()
    if moved_client_ids:
        lead_filter |= Q(client_id__in=moved_client_ids)
    if moved_company_ids:
        lead_filter |= Q(client__company_ref_id__in=moved_company_ids)
    leads = (
        Lead.objects.filter(assignee_id=source_id, status__in=OPEN_LEAD_STATUSES).filter(lead_filter)
        if lead_filter
        else Lead.objects.none()
    )
    moved_lead_ids = list(leads.values_list("pk", flat=True))

    touch_filter = Q()
    if moved_company_ids:
        touch_filter |= Q(company_id__in=moved_company_ids)
    if moved_client_ids:
        touch_filter |= Q(client_id__in=moved_client_ids)
    planned_touches = (
        PlannedTouch.objects.filter(assignee_id=source_id)
        .exclude(status__in=FINISHED_TOUCH_STATUSES)
        .filter(touch_filter)
        if touch_filter
        else PlannedTouch.objects.none()
    )

    conv_filter = Q()
    if moved_client_ids:
        conv_filter |= Q(client_id__in=moved_client_ids)
    if moved_lead_ids:
        conv_filter |= Q(lead_id__in=moved_lead_ids)
    conversations = (
        Conversation.objects.filter(assignee_id=source_id, status=ConversationStatus.OPEN).filter(conv_filter)
        if conv_filter
        else Conversation.objects.none()
    )

    company_rules = (
        CompanyManagerRule.objects.filter(assignee_id=source_id, company_key__in=moved_company_keys)
        if moved_company_keys
        else CompanyManagerRule.objects.none()
    )

    return _HandoverScope(
        companies=companies,
        clients=clients,
        leads=leads,
        planned_touches=planned_touches,
        conversations=conversations,
        company_rules=company_rules,
    )


def _counts_by_assignee(qs: QuerySet[Any]) -> dict[int, int]:
    """Single GROUP BY query returning ``{assignee_id: count}``."""
    return {
        int(row["assignee_id"]): int(row["total"])
        for row in qs.filter(assignee__isnull=False).values("assignee_id").annotate(total=Count("pk"))
    }


def _aggregate_candidates(*, inactive_only: bool = False) -> list[SourceCandidate]:
    """Build candidate list with 6 GROUP BY queries + 1 User fetch (zero N+1)."""
    company_qs = Company.objects.all()
    client_qs = Client.objects.filter(is_active=True) if inactive_only else Client.objects.all()
    lead_qs = Lead.objects.filter(status__in=OPEN_LEAD_STATUSES)
    touch_qs = PlannedTouch.objects.exclude(status__in=FINISHED_TOUCH_STATUSES)
    conv_qs = Conversation.objects.filter(status=ConversationStatus.OPEN)
    rule_qs = CompanyManagerRule.objects.filter(is_active=True) if inactive_only else CompanyManagerRule.objects.all()

    if inactive_only:
        company_qs = company_qs.filter(assignee__is_active=False)
        client_qs = client_qs.filter(assignee__is_active=False)
        lead_qs = lead_qs.filter(assignee__is_active=False)
        touch_qs = touch_qs.filter(assignee__is_active=False)
        conv_qs = conv_qs.filter(assignee__is_active=False)
        rule_qs = rule_qs.filter(assignee__is_active=False)

    c_comp = _counts_by_assignee(company_qs)
    c_cli = _counts_by_assignee(client_qs)
    c_lead = _counts_by_assignee(lead_qs)
    c_touch = _counts_by_assignee(touch_qs)
    c_conv = _counts_by_assignee(conv_qs)
    c_rule = _counts_by_assignee(rule_qs)

    user_ids: set[int] = set(c_comp) | set(c_cli) | set(c_lead) | set(c_touch) | set(c_conv) | set(c_rule)
    if not inactive_only:
        user_ids |= set(User.objects.filter(is_staff=True, is_active=False).values_list("pk", flat=True))
    if not user_ids:
        return []

    users = User.objects.filter(pk__in=user_ids)
    candidates: list[SourceCandidate] = []
    for user in users:
        uid = user.pk
        counts = HandoverCounts(
            companies=c_comp.get(uid, 0),
            clients=c_cli.get(uid, 0),
            leads=c_lead.get(uid, 0),
            planned_touches=c_touch.get(uid, 0),
            conversations=c_conv.get(uid, 0),
            company_rules=c_rule.get(uid, 0),
        )
        if inactive_only and counts.total == 0:
            continue
        candidates.append(
            SourceCandidate(
                user=user,
                counts=counts,
                display_name=manager_display_name(user) or user.email or user.username,
                is_active=bool(user.is_active),
            )
        )

    candidates.sort(key=lambda item: (item.is_active, -item.total, item.display_name.casefold(), item.user.pk))
    return candidates


def handover_source_candidates() -> list[SourceCandidate]:
    """Users who have transferable CRM records or are deactivated staff (inactive first)."""
    return _aggregate_candidates(inactive_only=False)


def inactive_managers_with_workload() -> list[SourceCandidate]:
    """Deactivated users who still own companies, active contacts, open leads/touches/chats, or active rules."""
    return _aggregate_candidates(inactive_only=True)


def user_transferable_counts(user: Any) -> HandoverCounts:
    """Quick count of transferable CRM items currently assigned to ``user``."""
    if not getattr(user, "pk", None):
        return HandoverCounts()
    scope = _select_handover_scope(user.pk, mode=HandoverMode.FULL)
    return HandoverCounts(
        companies=scope.companies.count(),
        clients=scope.clients.count(),
        leads=scope.leads.count(),
        planned_touches=scope.planned_touches.count(),
        conversations=scope.conversations.count(),
        company_rules=scope.company_rules.count(),
    )


def source_companies_for_handover(source: Any) -> QuerySet[Company]:
    """Companies owned by ``source`` annotated with source's contacts & open leads counts."""
    return (
        Company.objects.filter(assignee_id=source.pk)
        .annotate(
            source_clients_count=Count("clients", filter=Q(clients__assignee_id=source.pk), distinct=True),
            source_open_leads_count=Count(
                "clients__leads",
                filter=Q(
                    clients__leads__assignee_id=source.pk,
                    clients__leads__status__in=OPEN_LEAD_STATUSES,
                ),
                distinct=True,
            ),
        )
        .order_by("name", "pk")
    )


def _source_warnings(source: Any) -> tuple[list[str], str, bool, str, bool]:
    """Gather external/template warnings for a source manager."""
    from accounts.models import StaffMailbox, StaffVpbxProfile

    other_active_viewers = EmailTemplate.visible_to.through.objects.filter(
        emailtemplate_id=OuterRef("pk"),
        user__is_active=True,
        user__is_staff=True,
    ).exclude(user_id=source.pk)
    exclusive_templates = list(
        EmailTemplate.objects.filter(
            is_active=True,
            visibility=EmailTemplate.Visibility.SELECTED,
            visible_to=source,
        )
        .annotate(_has_other=Exists(other_active_viewers))
        .filter(_has_other=False)
        .order_by("name", "pk")
        .values_list("name", flat=True)
    )

    mailbox = (
        StaffMailbox.objects.filter(user=source, is_enabled=True)
        .exclude(imap_user="")
        .values_list("imap_user", flat=True)
        .first()
    )
    active_mailbox = (mailbox or "").strip()

    vpbx = (
        StaffVpbxProfile.objects.filter(user=source)
        .filter(Q(is_enabled=True) | ~Q(extension="") | ~Q(uis_employee_id=""))
        .first()
    )
    has_vpbx = vpbx is not None
    vpbx_extension = (vpbx.extension or "").strip() if vpbx is not None else ""

    email_norm = (getattr(source, "email", "") or "").strip().casefold()
    is_aterna = bool(email_norm and email_norm == _ATERNA_ASSIGNEE_EMAIL.casefold())
    return exclusive_templates, active_mailbox, has_vpbx, vpbx_extension, is_aterna


def preview_manager_handover(
    source: Any,
    *,
    mode: str = HandoverMode.FULL,
    company_ids: Iterable[int] | None = None,
    include_orphan_clients: bool = False,
) -> HandoverPreview:
    """Compute dry-run counts and offboarding warnings without mutating DB."""
    scope = _select_handover_scope(
        source.pk,
        mode=mode,
        company_ids=company_ids,
        include_orphan_clients=include_orphan_clients,
    )
    counts = HandoverCounts(
        companies=scope.companies.count(),
        clients=scope.clients.count(),
        leads=scope.leads.count(),
        planned_touches=scope.planned_touches.count(),
        conversations=scope.conversations.count(),
        company_rules=scope.company_rules.count(),
    )
    exclusive_templates, active_mailbox, has_vpbx, vpbx_extension, is_aterna = _source_warnings(source)
    return HandoverPreview(
        counts=counts,
        exclusive_templates=exclusive_templates,
        active_mailbox=active_mailbox,
        has_vpbx=has_vpbx,
        vpbx_extension=vpbx_extension,
        is_aterna_assignee=is_aterna,
    )


def build_offboarding_checklist(source: Any) -> list[dict[str, str]]:
    """Build external offboarding reminder items for the post-handover screen."""
    if source is None or not getattr(source, "pk", None):
        return []
    exclusive_templates, active_mailbox, has_vpbx, vpbx_extension, is_aterna = _source_warnings(source)
    items: list[dict[str, str]] = []
    if active_mailbox:
        items.append(
            {
                "title": f"Почта Яндекс 360 ({active_mailbox})",
                "detail": (
                    "Смените пароль и пароль приложения в Яндекс 360 и обновите его в карточке "
                    "пользователя («Почта сотрудника (IMAP)»). Сам ящик остаётся включённым, "
                    "чтобы ответы клиентов приходили в CRM новому менеджеру."
                ),
            }
        )
    if has_vpbx:
        ext_hint = f" (добавочный {vpbx_extension})" if vpbx_extension else ""
        items.append(
            {
                "title": f"Телефония UIS / Новосистем{ext_hint}",
                "detail": "Отключите или переназначьте добавочный номер и сотрудника в личном кабинете АТС.",
            }
        )
    items.append(
        {
            "title": "Конфигурация рассылок и подписей",
            "detail": (
                "Проверьте, нет ли адреса сотрудника в LEAD_NOTIFY_EMAIL и MANAGER_SIGNATURE_CONTACTS_JSON "
                "в файле окружения .env на сервере."
            ),
        }
    )
    if exclusive_templates:
        names = ", ".join(exclusive_templates[:5])
        items.append(
            {
                "title": "Личные шаблоны писем",
                "detail": (
                    f"Шаблоны видны только этому сотруднику: {names}. "
                    "Откройте «Шаблоны писем» и передайте доступ активным менеджерам."
                ),
            }
        )
    if is_aterna:
        items.append(
            {
                "title": "Спецправило «ООО Атерна»",
                "detail": (
                    "Адрес этого сотрудника закреплён за маршрутизацией «ООО Атерна» в коде "
                    "(leads/services.py) — обновите ответственного при следующем релизе."
                ),
            }
        )
    return items


def execute_manager_handover(
    *,
    source: Any,
    target: Any,
    actor: Any,
    mode: str = HandoverMode.FULL,
    company_ids: Iterable[int] | None = None,
    include_orphan_clients: bool = False,
    note: str = "",
    deactivate_source: bool = False,
) -> ManagerHandover | None:
    """Atomically transfer active CRM workload from ``source`` to ``target``.

    Returns:
        Created :class:`ManagerHandover` audit row, or ``None`` if there were
        zero records to move and no deactivation took place (idempotent retry).
    """
    if not can_handover_manager(actor):
        raise PermissionDenied("Недостаточно прав для передачи дел.")
    if mode not in (HandoverMode.FULL, HandoverMode.PARTIAL):
        raise ValueError("Неизвестный режим передачи дел.")
    if source is None or target is None or not getattr(source, "pk", None) or not getattr(target, "pk", None):
        raise ValueError("Выберите передающего и принимающего сотрудников.")
    if source.pk == target.pk:
        raise ValueError("Нельзя передать дела самому себе.")
    if deactivate_source:
        if not getattr(actor, "is_superuser", False):
            raise PermissionDenied("Отключать учётную запись сотрудника может только супер-админ.")
        if source.pk == actor.pk:
            raise PermissionDenied("Нельзя отключить собственную учётную запись.")

    clean_note = (note or "").strip()[:300]

    with transaction.atomic():
        # Lock source and target in deterministic PK order (FOR NO KEY UPDATE avoids
        # deadlocks with concurrent FK checks such as Client updates + LogEntry inserts).
        locked_users = {
            u.pk: u
            for u in User.objects.select_for_update(no_key=True).filter(pk__in=[source.pk, target.pk]).order_by("pk")
        }
        locked_source = locked_users.get(source.pk)
        locked_target = locked_users.get(target.pk)
        if locked_source is None or locked_target is None:
            raise ValueError("Сотрудник не найден.")

        if not handover_target_candidates(exclude_user_id=locked_source.pk).filter(pk=locked_target.pk).exists():
            raise ValueError("Принимающий сотрудник должен быть активным менеджером или администратором.")

        scope = _select_handover_scope(
            locked_source.pk,
            mode=mode,
            company_ids=company_ids,
            include_orphan_clients=include_orphan_clients,
        )
        moved_company_ids = list(scope.companies.values_list("pk", flat=True))
        moved_client_ids = list(scope.clients.values_list("pk", flat=True))
        moved_lead_ids = list(scope.leads.values_list("pk", flat=True))
        moved_touch_ids = list(scope.planned_touches.values_list("pk", flat=True))
        moved_conv_ids = list(scope.conversations.values_list("pk", flat=True))
        moved_rule_ids = list(scope.company_rules.values_list("pk", flat=True))

        counts = HandoverCounts(
            companies=len(moved_company_ids),
            clients=len(moved_client_ids),
            leads=len(moved_lead_ids),
            planned_touches=len(moved_touch_ids),
            conversations=len(moved_conv_ids),
            company_rules=len(moved_rule_ids),
        )
        did_deactivate = bool(deactivate_source and locked_source.is_active)

        if counts.total == 0 and not did_deactivate:
            return None

        now = timezone.now()
        if moved_company_ids:
            Company.objects.filter(pk__in=moved_company_ids, assignee_id=locked_source.pk).update(
                assignee=locked_target,
                updated_at=now,
            )
        if moved_client_ids:
            Client.objects.filter(pk__in=moved_client_ids, assignee_id=locked_source.pk).update(
                assignee=locked_target,
                updated_at=now,
            )
        if moved_lead_ids:
            Lead.objects.filter(
                pk__in=moved_lead_ids,
                assignee_id=locked_source.pk,
                status__in=OPEN_LEAD_STATUSES,
            ).update(assignee=locked_target, updated_at=now)
        if moved_touch_ids:
            PlannedTouch.objects.filter(pk__in=moved_touch_ids, assignee_id=locked_source.pk).exclude(
                status__in=FINISHED_TOUCH_STATUSES
            ).update(assignee=locked_target)
        if moved_conv_ids:
            Conversation.objects.filter(
                pk__in=moved_conv_ids,
                assignee_id=locked_source.pk,
                status=ConversationStatus.OPEN,
            ).update(assignee=locked_target, updated_at=now)
        if moved_rule_ids:
            CompanyManagerRule.objects.filter(pk__in=moved_rule_ids, assignee_id=locked_source.pk).update(
                assignee=locked_target,
                updated_at=now,
            )

        release_queue_mode_without_pins(locked_source.pk)

        source_name = manager_display_name(locked_source) or locked_source.email or locked_source.username
        target_name = manager_display_name(locked_target) or locked_target.email or locked_target.username
        actor_name = manager_display_name(actor) or getattr(actor, "email", "") or getattr(actor, "username", "")

        if moved_client_ids:
            subject = f"{HANDOVER_ACTIVITY_SUBJECT_PREFIX} {source_name} → {target_name}"[:200]
            body_lines = [f"Выполнил: {actor_name}"] if actor_name else []
            if clean_note:
                body_lines.append(f"Комментарий: {clean_note}")
            body = "\n".join(body_lines)
            # bulk_create intentionally skips post_save alert signals to avoid an alert storm,
            # and author=None prevents inflating ROP activity metrics or expanding actor scope.
            Activity.objects.bulk_create(
                [
                    Activity(
                        client_id=client_id,
                        activity_type=ActivityType.STATUS,
                        subject=subject,
                        body=body,
                        author=None,
                    )
                    for client_id in moved_client_ids
                ]
            )

        if moved_conv_ids:
            note_body = f"Диалог передан: {source_name} → {target_name}"
            if clean_note:
                note_body = f"{note_body} ({clean_note})"
            Message.objects.bulk_create(
                [
                    Message(
                        conversation_id=conv_id,
                        direction=MessageDirection.NOTE,
                        author=actor,
                        body=note_body,
                    )
                    for conv_id in moved_conv_ids
                ]
            )

        if did_deactivate:
            deactivate_staff_user(locked_source)

        handover = ManagerHandover.objects.create(
            source_user=locked_source,
            target_user=locked_target,
            actor=actor,
            mode=mode,
            note=clean_note,
            counts=counts.as_dict(),
            moved_ids={
                "companies": moved_company_ids,
                "clients": moved_client_ids,
                "leads": moved_lead_ids,
                "planned_touches": moved_touch_ids,
                "conversations": moved_conv_ids,
                "company_rules": moved_rule_ids,
            },
            deactivated_source=did_deactivate,
        )

        if counts.total > 0:
            handover_id = handover.pk
            from crm.tasks import notify_manager_handover

            def _enqueue_notify() -> None:
                try:
                    notify_manager_handover.delay(handover_id)
                except Exception as exc:  # noqa: BLE001 — handover already committed; never 500 on broker outage
                    logger.exception("handover_notify_enqueue_failed id=%s type=%s", handover_id, type(exc).__name__)

            transaction.on_commit(_enqueue_notify)

    logger.info(
        "manager_handover_completed id=%s mode=%s source=%s target=%s actor=%s total=%s deactivated=%s",
        handover.pk,
        mode,
        locked_source.pk,
        locked_target.pk,
        actor.pk,
        counts.total,
        did_deactivate,
    )
    return handover

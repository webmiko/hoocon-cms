"""Staff offboarding hygiene and CRM history delete guards."""

from __future__ import annotations

import logging
from typing import Any

from django.contrib.sessions.models import Session
from django.core.exceptions import SuspiciousOperation
from django.db import transaction
from django.utils import timezone

logger = logging.getLogger("hoocon.accounts")

USER_DELETE_WITH_HISTORY_ERROR = (
    "Нельзя удалить сотрудника с историей в CRM — отключите учётку («Активен» = выкл) и передайте дела."
)


def _revoke_user_sessions(user_id: int) -> int:
    """Delete active Django sessions belonging to ``user_id``."""
    target_id = str(user_id)
    keys_to_delete: list[str] = []
    for session in Session.objects.filter(expire_date__gte=timezone.now()).iterator():
        try:
            decoded = session.get_decoded()
        except (SuspiciousOperation, ValueError, TypeError) as exc:
            logger.warning("offboarding_session_decode_skipped type=%s", type(exc).__name__)
            continue
        if str(decoded.get("_auth_user_id") or "") == target_id:
            keys_to_delete.append(session.session_key)
    if not keys_to_delete:
        return 0
    deleted, _ = Session.objects.filter(session_key__in=keys_to_delete).delete()
    return int(deleted)


def deactivate_staff_user(user: Any) -> dict[str, int]:
    """Deactivate a staff account, revoke active access, and silence personal alerts.

    Preserves ``StaffMailbox.is_enabled`` so customer replies sent to the
    former employee's personal address keep arriving into CRM.
    """
    from accounts.models import (
        StaffMaxProfile,
        StaffTelegramProfile,
        StaffVkProfile,
        StaffVpbxProfile,
    )
    from staff_api.models import StaffAuthToken, StaffDevice
    from webpush.models import PushSubscription

    with transaction.atomic():
        if getattr(user, "is_active", False):
            user.is_active = False
            user.save(update_fields=["is_active"])

        tokens_deleted, _ = StaffAuthToken.objects.filter(user=user).delete()
        devices_deleted, _ = StaffDevice.objects.filter(user=user).delete()
        push_deleted, _ = PushSubscription.objects.filter(user=user).delete()
        sessions_deleted = _revoke_user_sessions(user.pk)

        disabled_channels = 0
        disabled_channels += StaffTelegramProfile.objects.filter(
            user=user,
            telegram_alerts_enabled=True,
        ).update(telegram_alerts_enabled=False)
        disabled_channels += StaffMaxProfile.objects.filter(
            user=user,
            max_alerts_enabled=True,
        ).update(max_alerts_enabled=False)
        disabled_channels += StaffVkProfile.objects.filter(
            user=user,
            vk_alerts_enabled=True,
        ).update(vk_alerts_enabled=False)
        disabled_channels += StaffVpbxProfile.objects.filter(
            user=user,
            is_enabled=True,
        ).update(is_enabled=False)

    return {
        "tokens": int(tokens_deleted),
        "devices": int(devices_deleted),
        "push_subscriptions": int(push_deleted),
        "sessions": int(sessions_deleted),
        "channels_disabled": int(disabled_channels),
    }


def user_crm_history_counts(user: Any) -> dict[str, int]:
    """Count CRM / leads / support rows tied to ``user`` (active or historical)."""
    if not getattr(user, "pk", None):
        return {}
    from crm.models import Client, Company, PlannedTouch, Quote
    from leads.models import CompanyManagerRule, Lead
    from supportchat.models import Conversation

    uid = user.pk
    return {
        "companies": Company.objects.filter(assignee_id=uid).count(),
        "clients": Client.objects.filter(assignee_id=uid).count(),
        "assigned_leads": Lead.objects.filter(assignee_id=uid).count(),
        "processed_leads": Lead.objects.filter(processed_by_id=uid).count(),
        "quotes": Quote.objects.filter(created_by_id=uid).count(),
        "planned_touches": PlannedTouch.objects.filter(assignee_id=uid).count(),
        "conversations": Conversation.objects.filter(assignee_id=uid).count(),
        "company_rules": CompanyManagerRule.objects.filter(assignee_id=uid).count(),
    }


def user_has_crm_history(user: Any) -> bool:
    """True if deleting ``user`` would break CRM ownership, mailbox ingest, or audit trail."""
    if not getattr(user, "pk", None):
        return False
    from django.db.models import Q

    from accounts.models import StaffMailbox
    from crm.models import (
        Activity,
        Call,
        Client,
        ClientDocument,
        Company,
        EmailMessage,
        ManagerHandover,
        PlannedTouch,
        Quote,
    )
    from leads.models import CompanyManagerRule, Lead
    from supportchat.models import Conversation, Message

    uid = user.pk
    return (
        Company.objects.filter(assignee_id=uid).exists()
        or Client.objects.filter(assignee_id=uid).exists()
        or Lead.objects.filter(assignee_id=uid).exists()
        or Lead.objects.filter(processed_by_id=uid).exists()
        or Quote.objects.filter(created_by_id=uid).exists()
        or PlannedTouch.objects.filter(assignee_id=uid).exists()
        or Conversation.objects.filter(assignee_id=uid).exists()
        or CompanyManagerRule.objects.filter(assignee_id=uid).exists()
        or StaffMailbox.objects.filter(user_id=uid).exists()
        or Activity.objects.filter(author_id=uid).exists()
        or EmailMessage.objects.filter(created_by_id=uid).exists()
        or Call.objects.filter(manager_id=uid).exists()
        or ClientDocument.objects.filter(uploaded_by_id=uid).exists()
        or Message.objects.filter(author_id=uid).exists()
        or ManagerHandover.objects.filter(Q(source_user_id=uid) | Q(target_user_id=uid) | Q(actor_id=uid)).exists()
    )

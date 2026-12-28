"""TDD tests for Stages 1.2 & 1.3: manager handover model, service, task, UI, and dashboard.

Covers:
- Full handover: moves Company, Client (including orphan & free-company),
  open Lead (NEW/IN_PROGRESS), unfinished PlannedTouch, open Conversation,
  and CompanyManagerRule; preserves historical ownership fields; resets
  ManagerQueueMode.pinned_only; writes Activity(STATUS) and Message(NOTE)
  via bulk_create without alert storms; records ManagerHandover audit row;
  schedules one summary notify_manager_handover task on commit without PII.
- Partial handover: moves only selected source-owned companies, their source
  contacts, open leads, unfinished touches, open conversations, and matching
  pin rules; leaves unselected companies and other managers' contacts intact;
  ignores forged company_ids; respects include_orphan_clients.
- Idempotency, self-handover, target candidate validation, superuser-only
  deactivation, preview warnings (exclusive EmailTemplate, StaffMailbox,
  StaffVpbxProfile, Aterna email).
- Roles & HTTP security on /admin/crm/company/handover/, ManagerHandoverAdmin
  view-only audit log, CompanyAdmin & UserAdmin entry points, Russian UI lint,
  and admin dashboard warning for inactive managers with remaining workload.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core import mail as dj_mail
from django.core.exceptions import PermissionDenied
from django.core.management import call_command
from django.test import Client as DjangoClient
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone

from accounts.models import (
    StaffMailbox,
    StaffMaxProfile,
    StaffTelegramProfile,
    StaffVpbxProfile,
)
from accounts.roles import GROUP_ADMIN, GROUP_ANALYST, GROUP_MANAGER
from config.dashboard import build_admin_dashboard
from config.empty_state import EMPTY_STATE_HELP
from config.ru_ui_lint import find_unexpected_english_in_html
from crm.models import (
    Activity,
    ActivityType,
    Call,
    CallDirection,
    Client,
    Company,
    EmailDirection,
    EmailMessage,
    EmailStatus,
    EmailTemplate,
    PlannedTouch,
    PlannedTouchStatus,
    Quote,
    QuoteStatus,
)
from leads.models import CompanyManagerRule, Lead, ManagerQueueMode
from leads.services import _ATERNA_ASSIGNEE_EMAIL
from supportchat.models import Conversation, ConversationStatus, Message, MessageDirection

User = get_user_model()


def _make_user(
    username: str,
    *,
    email: str | None = None,
    first_name: str = "",
    is_active: bool = True,
    is_staff: bool = True,
    is_superuser: bool = False,
    group_name: str | None = GROUP_MANAGER,
) -> Any:
    call_command("sync_staff_groups")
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
        user.groups.add(Group.objects.get(name=group_name))
    return user


# ── 1. Full handover + historical preservation + no alert storm ──────


@pytest.mark.django_db
def test_full_handover_moves_active_work_preserves_history_and_notifies_once(
    django_capture_on_commit_callbacks,
    settings: Any,
) -> None:
    """Full handover moves all 6 active entity types, preserves history, sends 1 PII-free summary."""
    from crm.handover import execute_manager_handover
    from crm.models import HandoverMode, ManagerHandover
    from crm.tasks import notify_manager_handover

    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    settings.DEFAULT_FROM_EMAIL = "noreply@hoocon.test"
    settings.SITE_URL = "https://hoocon.test"

    superuser = _make_user("boss_full", is_superuser=True, group_name=None)
    source = _make_user("ivan_full", first_name="Иван", email="ivan@hoocon.test")
    target = _make_user("maria_full", first_name="Мария", email="maria@hoocon.test")
    StaffTelegramProfile.objects.create(user=target, telegram_chat_id="701", telegram_alerts_enabled=True)
    StaffMaxProfile.objects.create(user=target, max_user_id="702", max_alerts_enabled=True)
    StaffTelegramProfile.objects.create(user=superuser, telegram_chat_id="700", telegram_alerts_enabled=True)

    # Active entities owned by source
    comp = Company.objects.create(name="ООО Секретная Альфа", assignee=source)
    free_comp = Company.objects.create(name="ООО Свободная Бета", assignee=None)
    c_in_comp = Client.objects.create(
        name="Петров Секрет",
        email="secret-petrov@alpha.test",
        phone="+7 999 888-77-66",
        company=comp.name,
        company_ref=comp,
        assignee=source,
    )
    c_orphan = Client.objects.create(
        name="Сидоров Без Компании",
        email="sidorov@orphan.test",
        assignee=source,
    )
    c_in_free = Client.objects.create(
        name="Кузнецов В Свободной",
        email="kuznetsov@beta.test",
        company=free_comp.name,
        company_ref=free_comp,
        assignee=source,
    )

    lead_new = Lead.objects.create(
        name="Лид Новый",
        email="lead-new@alpha.test",
        client=c_in_comp,
        assignee=source,
        status=Lead.LeadStatus.NEW,
    )
    lead_prog = Lead.objects.create(
        name="Лид В Работе",
        email="lead-prog@alpha.test",
        client=c_orphan,
        assignee=source,
        status=Lead.LeadStatus.IN_PROGRESS,
    )
    lead_done = Lead.objects.create(
        name="Лид Завершён",
        email="lead-done@alpha.test",
        client=c_in_comp,
        assignee=source,
        processed_by=source,
        status=Lead.LeadStatus.DONE,
    )

    now = timezone.now()
    touch_open = PlannedTouch.objects.create(
        company=comp,
        client=c_in_comp,
        assignee=source,
        starts_at=now + timedelta(hours=3),
        status=PlannedTouchStatus.PLANNED,
        title="Позвонить по КП",
    )
    touch_callback = PlannedTouch.objects.create(
        client=c_orphan,
        assignee=source,
        starts_at=now + timedelta(hours=4),
        status=PlannedTouchStatus.RESCHEDULED,
        title="Перезвонить",
    )
    touch_done = PlannedTouch.objects.create(
        company=comp,
        client=c_in_comp,
        assignee=source,
        starts_at=now - timedelta(hours=2),
        status=PlannedTouchStatus.DONE,
        title="Уже закрыт",
    )

    conv_open = Conversation.objects.create(
        channel="web",
        external_user_id="handover-open-1",
        client=c_in_comp,
        lead=lead_new,
        assignee=source,
        status=ConversationStatus.OPEN,
    )
    conv_closed = Conversation.objects.create(
        channel="web",
        external_user_id="handover-closed-1",
        client=c_in_comp,
        assignee=source,
        status=ConversationStatus.CLOSED,
    )

    rule = CompanyManagerRule.objects.create(
        company_key=comp.company_key,
        company_label=comp.name,
        assignee=source,
        is_active=True,
    )
    queue_mode = ManagerQueueMode.objects.create(assignee=source, pinned_only=True)

    # Historical attribution rows — MUST stay attributed to source
    quote = Quote.objects.create(client=c_in_comp, created_by=source, status=QuoteStatus.SENT)
    email_row = EmailMessage.objects.create(
        client=c_in_comp,
        direction=EmailDirection.OUTBOUND,
        status=EmailStatus.SENT,
        to_email=c_in_comp.email,
        from_email="ivan@hoocon.test",
        subject="Старое письмо",
        body="Текст",
        created_by=source,
    )
    call_row = Call.objects.create(
        entry_id="call-hist-1",
        client=c_in_comp,
        manager=source,
        direction=CallDirection.OUTBOUND,
        from_number="101",
        to_number="79998887766",
        started_at=now - timedelta(days=1),
    )
    hist_activity = Activity.objects.create(
        client=c_in_comp,
        activity_type=ActivityType.NOTE,
        subject="Историческая заметка",
        author=source,
    )

    with (
        patch("crm.tasks.notify_manager_handover.delay") as delay_mock,
        patch("accounts.telegram_alerts.send_telegram_to_users") as tg_storm_guard,
        patch("accounts.tasks.notify_superuser_vk_crm.delay") as vk_storm_guard,
        django_capture_on_commit_callbacks(execute=True),
    ):
        handover = execute_manager_handover(
            source=source,
            target=target,
            actor=superuser,
            mode=HandoverMode.FULL,
            note="Увольнение менеджера",
        )

    assert isinstance(handover, ManagerHandover)
    # No per-client alert storm to superuser from Activity.bulk_create!
    tg_storm_guard.assert_not_called()
    vk_storm_guard.assert_not_called()
    # Exactly one summary notification task queued after commit
    delay_mock.assert_called_once_with(handover.pk)

    # Verify active work moved
    for obj in (
        comp,
        c_in_comp,
        c_orphan,
        c_in_free,
        lead_new,
        lead_prog,
        touch_open,
        touch_callback,
        conv_open,
        rule,
    ):
        obj.refresh_from_db()
        assert obj.assignee_id == target.pk

    # Free company stays unassigned; only source's contact inside it moved
    free_comp.refresh_from_db()
    assert free_comp.assignee_id is None

    # Verify historical rows kept source attribution
    lead_done.refresh_from_db()
    touch_done.refresh_from_db()
    conv_closed.refresh_from_db()
    quote.refresh_from_db()
    email_row.refresh_from_db()
    call_row.refresh_from_db()
    hist_activity.refresh_from_db()
    assert lead_done.assignee_id == source.pk
    assert lead_done.processed_by_id == source.pk
    assert touch_done.assignee_id == source.pk
    assert conv_closed.assignee_id == source.pk
    assert quote.created_by_id == source.pk
    assert email_row.created_by_id == source.pk
    assert call_row.manager_id == source.pk
    assert hist_activity.author_id == source.pk

    # Queue mode pinned_only reset
    queue_mode.refresh_from_db()
    assert queue_mode.pinned_only is False

    # Audit counts & moved_ids
    assert handover.counts == {
        "companies": 1,
        "clients": 3,
        "leads": 2,
        "planned_touches": 2,
        "conversations": 1,
        "company_rules": 1,
    }
    assert set(handover.moved_ids["companies"]) == {comp.pk}
    assert set(handover.moved_ids["clients"]) == {c_in_comp.pk, c_orphan.pk, c_in_free.pk}
    assert set(handover.moved_ids["leads"]) == {lead_new.pk, lead_prog.pk}

    # Activity(STATUS) written for every moved client; NOTE written for moved open conversation
    assert (
        Activity.objects.filter(
            activity_type=ActivityType.STATUS,
            subject__contains="Клиент передан",
        ).count()
        == 3
    )
    assert (
        Message.objects.filter(
            conversation=conv_open,
            direction=MessageDirection.NOTE,
            body__contains="Диалог передан",
        ).count()
        == 1
    )

    # Run notify_manager_handover task and verify NO client PII leaks!
    sent_tg: list[str] = []
    sent_max: list[str] = []
    with (
        patch(
            "accounts.telegram_alerts.send_telegram_to_users", side_effect=lambda u, t, **kw: sent_tg.append(t) or 1
        ),
        patch("accounts.max_alerts.send_max_to_users", side_effect=lambda u, t, **kw: sent_max.append(t) or 1),
    ):
        notify_manager_handover.run(handover.pk)

    assert len(dj_mail.outbox) == 1
    assert dj_mail.outbox[0].to == ["maria@hoocon.test"]
    combined = dj_mail.outbox[0].body + "\n" + "".join(sent_tg) + "\n" + "".join(sent_max)
    assert "Передача дел" in dj_mail.outbox[0].subject
    assert "Иван" in combined
    assert "Увольнение менеджера" in combined
    # Strictly NO client PII (client names, emails, phones, company names)
    for forbidden in ("Петров Секрет", "secret-petrov@alpha.test", "888-77-66", "Секретная Альфа"):
        assert forbidden not in combined


# ── 2. Partial handover + foreign isolation + orphan option ──────────


@pytest.mark.django_db
def test_partial_handover_moves_only_selected_companies_and_respects_isolation() -> None:
    """Partial mode moves only selected source companies, ignores foreign ids, respects orphan flag."""
    from crm.handover import execute_manager_handover
    from crm.models import HandoverMode

    superuser = _make_user("boss_part", is_superuser=True, group_name=None)
    source = _make_user("src_part")
    target = _make_user("dst_part")
    other = _make_user("oth_part")

    comp_move = Company.objects.create(name="ООО Перенос", assignee=source)
    comp_keep = Company.objects.create(name="ООО Остаётся", assignee=source)
    comp_foreign = Company.objects.create(name="ООО Чужая", assignee=other)

    c_move = Client.objects.create(name="Свой 1", email="m1@part.test", company_ref=comp_move, assignee=source)
    c_foreign_in_moved = Client.objects.create(
        name="Чужой в перенесённой",
        email="f1@part.test",
        company_ref=comp_move,
        assignee=other,
    )
    c_keep = Client.objects.create(name="Свой 2", email="k1@part.test", company_ref=comp_keep, assignee=source)
    c_orphan = Client.objects.create(name="Сирота", email="orph@part.test", assignee=source)

    lead_move = Lead.objects.create(
        name="L1", email="m1@part.test", client=c_move, assignee=source, status=Lead.LeadStatus.NEW
    )
    lead_keep = Lead.objects.create(
        name="L2", email="k1@part.test", client=c_keep, assignee=source, status=Lead.LeadStatus.NEW
    )
    rule_move = CompanyManagerRule.objects.create(
        company_key=comp_move.company_key,
        company_label=comp_move.name,
        assignee=source,
    )
    rule_keep = CompanyManagerRule.objects.create(
        company_key=comp_keep.company_key,
        company_label=comp_keep.name,
        assignee=source,
    )

    with patch("crm.tasks.notify_manager_handover.delay"):
        handover = execute_manager_handover(
            source=source,
            target=target,
            actor=superuser,
            mode=HandoverMode.PARTIAL,
            company_ids=[comp_move.pk, comp_foreign.pk],  # comp_foreign forged -> ignored!
            include_orphan_clients=False,
        )

    assert handover is not None
    comp_move.refresh_from_db()
    comp_keep.refresh_from_db()
    comp_foreign.refresh_from_db()
    c_move.refresh_from_db()
    c_foreign_in_moved.refresh_from_db()
    c_keep.refresh_from_db()
    c_orphan.refresh_from_db()
    lead_move.refresh_from_db()
    lead_keep.refresh_from_db()
    rule_move.refresh_from_db()
    rule_keep.refresh_from_db()

    assert comp_move.assignee_id == target.pk
    assert comp_keep.assignee_id == source.pk
    assert comp_foreign.assignee_id == other.pk
    assert c_move.assignee_id == target.pk
    assert c_foreign_in_moved.assignee_id == other.pk
    assert c_keep.assignee_id == source.pk
    assert c_orphan.assignee_id == source.pk
    assert lead_move.assignee_id == target.pk
    assert lead_keep.assignee_id == source.pk
    assert rule_move.assignee_id == target.pk
    assert rule_keep.assignee_id == source.pk

    # Second partial handover with include_orphan_clients=True moves c_orphan
    with patch("crm.tasks.notify_manager_handover.delay"):
        handover2 = execute_manager_handover(
            source=source,
            target=target,
            actor=superuser,
            mode=HandoverMode.PARTIAL,
            company_ids=[],
            include_orphan_clients=True,
        )
    assert handover2 is not None
    c_orphan.refresh_from_db()
    assert c_orphan.assignee_id == target.pk


# ── 3. Idempotency, target validation, permissions, preview warnings ─


@pytest.mark.django_db
def test_handover_idempotency_validation_and_warnings(django_capture_on_commit_callbacks) -> None:
    """Repeat handover returns None; invalid targets rejected; warnings flag templates/mailbox/vpbx/Aterna."""
    from crm.handover import (
        execute_manager_handover,
        handover_target_candidates,
        preview_manager_handover,
    )
    from crm.models import HandoverMode, ManagerHandover

    superuser = _make_user("boss_val", is_superuser=True, group_name=None)
    admin_user = _make_user("adm_val", group_name=GROUP_ADMIN)
    analyst = _make_user("ana_val", group_name=GROUP_ANALYST)
    inactive_mgr = _make_user("off_val", is_active=False)
    non_staff = _make_user("ext_val", is_staff=False, group_name=None)
    source = _make_user("aterna_src", email=_ATERNA_ASSIGNEE_EMAIL)
    target = _make_user("dst_val")

    Company.objects.create(name="ООО Предупреждения", assignee=source)
    StaffMailbox.objects.create(user=source, imap_user="aterna@hoocon.test", imap_password="x", is_enabled=True)
    StaffVpbxProfile.objects.create(user=source, extension="321", is_enabled=True)
    tpl = EmailTemplate.objects.create(
        name="Личный шаблон",
        subject="S",
        body="B",
        visibility=EmailTemplate.Visibility.SELECTED,
        is_active=True,
    )
    tpl.visible_to.add(source)

    # Target candidates exclude inactive, non-staff, pure analyst, and source itself
    candidate_ids = set(handover_target_candidates(exclude_user_id=source.pk).values_list("pk", flat=True))
    assert target.pk in candidate_ids
    assert admin_user.pk in candidate_ids
    assert superuser.pk in candidate_ids
    assert source.pk not in candidate_ids
    assert analyst.pk not in candidate_ids
    assert inactive_mgr.pk not in candidate_ids
    assert non_staff.pk not in candidate_ids

    # Preview warnings
    preview = preview_manager_handover(source)
    assert preview.counts.companies == 1
    assert preview.exclusive_templates == ["Личный шаблон"]
    assert preview.active_mailbox == "aterna@hoocon.test"
    assert preview.has_vpbx is True
    assert preview.is_aterna_assignee is True

    # Invalid targets & self-handover
    for bad_target in (source, analyst, inactive_mgr, non_staff):
        with pytest.raises(ValueError):
            execute_manager_handover(source=source, target=bad_target, actor=superuser)

    # Non-superuser cannot deactivate
    with pytest.raises(PermissionDenied):
        execute_manager_handover(
            source=source,
            target=target,
            actor=admin_user,
            deactivate_source=True,
        )
    source.refresh_from_db()
    assert source.is_active is True

    # First run transfers and deactivates (superuser)
    with (
        patch("crm.tasks.notify_manager_handover.delay") as delay_mock,
        django_capture_on_commit_callbacks(execute=True),
    ):
        first = execute_manager_handover(
            source=source,
            target=target,
            actor=superuser,
            mode=HandoverMode.FULL,
            deactivate_source=True,
        )
    assert first is not None
    assert first.deactivated_source is True
    source.refresh_from_db()
    assert source.is_active is False
    delay_mock.assert_called_once_with(first.pk)

    # Second run (idempotency — 0 records & already inactive) returns None, no duplicate log/notification
    with (
        patch("crm.tasks.notify_manager_handover.delay") as delay_mock2,
        django_capture_on_commit_callbacks(execute=True),
    ):
        second = execute_manager_handover(
            source=source,
            target=target,
            actor=superuser,
            mode=HandoverMode.FULL,
            deactivate_source=True,
        )
    assert second is None
    delay_mock2.assert_not_called()
    assert ManagerHandover.objects.count() == 1


# ── 4. Roles, Admin UI, HTTP security, empty state, and dashboard ────


@pytest.mark.django_db
def test_handover_admin_ui_permissions_russian_copy_and_dashboard_warning() -> None:
    """Admin UI enforces role matrix, superuser-only deactivate, Russian copy, and dashboard alert."""
    from crm.models import ManagerHandover

    superuser = _make_user("root_ui", first_name="Суперадмин", is_superuser=True, group_name=None)
    admin_user = _make_user("adm_ui", first_name="Администратор", group_name=GROUP_ADMIN)
    manager_user = _make_user("mgr_ui", first_name="Менеджер", group_name=GROUP_MANAGER)
    analyst_user = _make_user("ana_ui", first_name="Аналитик", group_name=GROUP_ANALYST)
    source = _make_user("leaving_ui", first_name="Уходящий", is_active=False)
    target = _make_user("receiving_ui", first_name="Принимающий", is_active=True)

    comp = Company.objects.create(name="ООО Висящее", assignee=source)
    Client.objects.create(name="Контакт Висящий", email="hang@acme.test", company_ref=comp, assignee=source)

    handover_url = reverse("admin:crm_company_handover")
    company_list_url = reverse("admin:crm_company_changelist")
    audit_list_url = reverse("admin:crm_managerhandover_changelist")

    def _dash_notifications(user: Any) -> list[dict[str, Any]]:
        req = RequestFactory().get("/admin/")
        req.user = user
        return build_admin_dashboard(req)["hoocon_dashboard"]["notifications"]

    # 1. Manager & Analyst -> 403 on GET and POST handover; no button in CompanyAdmin; no dashboard alert
    for restricted in (manager_user, analyst_user):
        c = DjangoClient()
        c.force_login(restricted)
        assert c.get(handover_url).status_code == 403
        assert c.post(handover_url, {"source": source.pk, "target": target.pk, "mode": "full"}).status_code == 403
        list_html = c.get(company_list_url).content.decode()
        assert handover_url not in list_html
        assert not any("У отключённых менеджеров остались дела" in n["title"] for n in _dash_notifications(restricted))

    # Analyst CAN view ManagerHandoverAdmin (read-only), Manager CANNOT
    c_ana = DjangoClient()
    c_ana.force_login(analyst_user)
    assert c_ana.get(audit_list_url).status_code == 200
    assert c_ana.get(reverse("admin:crm_managerhandover_add")).status_code == 403

    c_mgr = DjangoClient()
    c_mgr.force_login(manager_user)
    assert c_mgr.get(audit_list_url).status_code == 403

    # 2. Dashboard warning is visible to superuser & Admin while inactive manager has workload
    for privileged in (superuser, admin_user):
        alerts = [n for n in _dash_notifications(privileged) if "У отключённых менеджеров остались дела" in n["title"]]
        assert len(alerts) == 1
        assert handover_url in alerts[0]["url"]

    # 3. Group «Админ» sees button, GET 200 without deactivate checkbox, forged deactivate_source=1 -> 403
    active_source = _make_user("active_src_ui", first_name="Активный", is_active=True)
    Company.objects.create(name="ООО Для Админа", assignee=active_source)
    c_adm = DjangoClient()
    c_adm.force_login(admin_user)
    assert handover_url in c_adm.get(company_list_url).content.decode()
    adm_get = c_adm.get(f"{handover_url}?source={active_source.pk}")
    assert adm_get.status_code == 200
    assert 'name="deactivate_source"' not in adm_get.content.decode()
    forged_post = c_adm.post(
        handover_url,
        {
            "source": str(active_source.pk),
            "target": str(target.pk),
            "mode": "full",
            "deactivate_source": "1",
        },
    )
    assert forged_post.status_code == 403
    active_source.refresh_from_db()
    assert active_source.is_active is True

    # 4. Superuser sees UserAdmin CRM block + deactivate checkbox + Russian UI copy + executes handover
    c_root = DjangoClient()
    c_root.force_login(superuser)
    user_html = c_root.get(reverse("admin:auth_user_change", args=[source.pk])).content.decode()
    assert "Дела в CRM" in user_html
    assert f"{handover_url}?source={source.pk}" in user_html

    def _page_content(html: str) -> str:
        start = html.find('<section id="manager-handover-page">')
        end = html.find("</section>", start)
        assert start >= 0 and end > start
        return html[start:end]

    root_get = c_root.get(f"{handover_url}?source={active_source.pk}")
    assert root_get.status_code == 200
    root_html = root_get.content.decode()
    assert 'name="deactivate_source"' in root_html
    assert find_unexpected_english_in_html(_page_content(root_html)) == []

    # Transfer inactive `source`'s remaining workload via POST -> PRG redirect to ?done=<pk>
    with patch("crm.tasks.notify_manager_handover.delay"):
        post_resp = c_root.post(
            handover_url,
            {
                "source": str(source.pk),
                "target": str(target.pk),
                "mode": "full",
                "note": "Увольнение",
            },
        )
    assert post_resp.status_code == 302
    assert "?done=" in post_resp["Location"]
    done_html = c_root.get(post_resp["Location"]).content.decode()
    assert "Чек-лист внешних систем" in done_html
    assert find_unexpected_english_in_html(_page_content(done_html)) == []

    # Dashboard warning disappears immediately after handover!
    assert not any("У отключённых менеджеров остались дела" in n["title"] for n in _dash_notifications(superuser))

    # ManagerHandoverAdmin is view-only even for superuser & listed in EMPTY_STATE_HELP
    assert "crm.ManagerHandover" in EMPTY_STATE_HELP
    assert ManagerHandover.objects.count() == 1
    assert c_root.get(audit_list_url).status_code == 200
    assert c_root.get(reverse("admin:crm_managerhandover_add")).status_code == 403


@pytest.mark.django_db
def test_delete_blocked_after_full_handover_for_source_and_actor() -> None:
    """H1: Full handover without DONE leads/quotes still protects source, mailbox, and actor from delete."""
    from accounts.models import StaffMailbox
    from accounts.offboarding import user_has_crm_history
    from crm.handover import execute_manager_handover
    from crm.models import ClientDocument, HandoverMode, ManagerHandover

    superuser = _make_user("root_h1", first_name="Суперадмин", is_superuser=True, group_name=None)
    admin_actor = _make_user("actor_h1", first_name="Админ", group_name=GROUP_ADMIN)
    source = _make_user("source_h1", first_name="Уходящий", is_active=True)
    target = _make_user("target_h1", first_name="Принимающий", is_active=True)

    mailbox = StaffMailbox.objects.create(
        user=source,
        imap_user="source_h1@hoocon.test",
        imap_password="app-not-secret",
        is_enabled=True,
    )
    comp = Company.objects.create(name="ООО Защита Удаления", assignee=source)
    Client.objects.create(name="Контакт H1", email="h1@acme.test", company_ref=comp, assignee=source)

    with patch("crm.tasks.notify_manager_handover.delay"):
        handover = execute_manager_handover(
            source=source,
            target=target,
            actor=admin_actor,
            mode=HandoverMode.FULL,
            note="Полная передача перед увольнением",
        )
    assert isinstance(handover, ManagerHandover)

    # Even with zero active companies/clients/leads and no DONE leads/quotes, delete must be blocked.
    c_root = DjangoClient()
    c_root.force_login(superuser)
    changelist_url = reverse("admin:auth_user_changelist")
    for protected_user in (source, admin_actor):
        single_resp = c_root.post(reverse("admin:auth_user_delete", args=[protected_user.pk]), {"post": "yes"})
        assert single_resp.status_code == 200
        assert User.objects.filter(pk=protected_user.pk).exists()
        bulk_resp = c_root.post(
            changelist_url,
            {"action": "delete_selected", "_selected_action": [str(protected_user.pk)], "post": "yes"},
        )
        assert bulk_resp.status_code == 200
        assert User.objects.filter(pk=protected_user.pk).exists()

    assert StaffMailbox.objects.filter(pk=mailbox.pk).exists()
    handover.refresh_from_db()
    assert handover.source_user_id == source.pk
    assert handover.actor_id == admin_actor.pk

    # Also verify each individual historical link guards deletion on its own.
    c_misc = Client.objects.create(name="Прочий", email="misc-h1@acme.test")
    u_mb = _make_user("only_mb_h1")
    StaffMailbox.objects.create(user=u_mb, imap_user="only_mb_h1@hoocon.test", imap_password="x")
    assert user_has_crm_history(u_mb) is True

    u_act = _make_user("only_act_h1")
    Activity.objects.create(client=c_misc, activity_type=ActivityType.NOTE, subject="Заметка", author=u_act)
    assert user_has_crm_history(u_act) is True

    u_mail = _make_user("only_mail_h1")
    EmailMessage.objects.create(
        client=c_misc,
        direction=EmailDirection.OUTBOUND,
        status=EmailStatus.SENT,
        to_email=c_misc.email,
        from_email="sales@hoocon.test",
        subject="Письмо",
        body="Текст",
        created_by=u_mail,
    )
    assert user_has_crm_history(u_mail) is True

    u_call = _make_user("only_call_h1")
    Call.objects.create(
        entry_id="h1-call",
        client=c_misc,
        manager=u_call,
        direction="out",
        from_number="100",
        to_number="79990001122",
        started_at=timezone.now(),
    )
    assert user_has_crm_history(u_call) is True

    u_doc = _make_user("only_doc_h1")
    ClientDocument.objects.create(client=c_misc, title="Счёт", uploaded_by=u_doc)
    assert user_has_crm_history(u_doc) is True

    u_msg = _make_user("only_msg_h1")
    conv = Conversation.objects.create(client=c_misc, status=ConversationStatus.CLOSED)
    Message.objects.create(conversation=conv, direction=MessageDirection.NOTE, author=u_msg, body="Ответ")
    assert user_has_crm_history(u_msg) is True

    u_ho_src = _make_user("only_ho_src_h1")
    u_ho_tgt = _make_user("only_ho_tgt_h1")
    u_ho_act = _make_user("only_ho_act_h1")
    ManagerHandover.objects.create(
        source_user=u_ho_src,
        target_user=u_ho_tgt,
        actor=u_ho_act,
        mode=HandoverMode.FULL,
    )
    assert user_has_crm_history(u_ho_src) is True
    assert user_has_crm_history(u_ho_tgt) is True
    assert user_has_crm_history(u_ho_act) is True


@pytest.mark.django_db(transaction=True)
def test_handover_concurrent_client_update_and_logentry_does_not_deadlock() -> None:
    """M1: select_for_update(no_key=True) avoids deadlocks with concurrent Client save + LogEntry."""
    import threading

    from django.contrib.admin.models import CHANGE, LogEntry
    from django.contrib.contenttypes.models import ContentType
    from django.db import close_old_connections, transaction

    from crm.handover import execute_manager_handover
    from crm.models import HandoverMode

    superuser = _make_user("root_m1", first_name="Суперадмин", is_superuser=True, group_name=None)
    source = _make_user("src_m1", first_name="Уходящий")
    target = _make_user("tgt_m1", first_name="Принимающий")
    client_row = Client.objects.create(name="Клиент M1", email="m1@acme.test", assignee=source)
    ct = ContentType.objects.get_for_model(Client)

    client_locked = threading.Event()
    handover_started = threading.Event()
    errors: list[BaseException] = []

    def _manager_saves_card() -> None:
        close_old_connections()
        try:
            with transaction.atomic():
                Client.objects.filter(pk=client_row.pk).update(notes="Правка менеджера")
                client_locked.set()
                handover_started.wait(timeout=5)
                # Inserting a LogEntry references auth_user (FOR KEY SHARE lock on source).
                LogEntry.objects.create(
                    user_id=source.pk,
                    content_type_id=ct.pk,
                    object_id=str(client_row.pk),
                    object_repr="Клиент M1",
                    action_flag=CHANGE,
                    change_message="Изменил заметку",
                )
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)
        finally:
            close_old_connections()

    def _admin_runs_handover() -> None:
        close_old_connections()
        try:
            assert client_locked.wait(timeout=5)
            # Signal after acquiring auth_user lock via monkeypatched order: start immediately.
            with patch("crm.tasks.notify_manager_handover.delay"):
                threading.Timer(0.05, handover_started.set).start()
                execute_manager_handover(
                    source=source,
                    target=target,
                    actor=superuser,
                    mode=HandoverMode.FULL,
                )
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)
        finally:
            close_old_connections()

    t1 = threading.Thread(target=_manager_saves_card)
    t2 = threading.Thread(target=_admin_runs_handover)
    t1.start()
    t2.start()
    t1.join(timeout=15)
    t2.join(timeout=15)

    assert not errors, f"Concurrent handover deadlocked/failed: {errors!r}"
    client_row.refresh_from_db()
    assert client_row.assignee_id == target.pk
    assert client_row.notes == "Правка менеджера"


@pytest.mark.django_db
def test_handover_survives_broker_outage_and_retries_on_smtp_error(
    settings: Any,
    django_capture_on_commit_callbacks,
) -> None:
    """M2: Redis outage on .delay does not 500 the handover; SMTP failure retries before TG/MAX."""
    from crm.models import HandoverMode, ManagerHandover
    from crm.tasks import notify_manager_handover

    superuser = _make_user("root_m2", first_name="Суперадмин", is_superuser=True, group_name=None)
    source = _make_user("src_m2", first_name="Уходящий")
    target = _make_user("tgt_m2", first_name="Принимающий")
    Company.objects.create(name="ООО M2", assignee=source)

    # 1. Broker down during POST /admin/crm/company/handover/ -> still 302 to ?done=<pk>
    c_root = DjangoClient()
    c_root.force_login(superuser)
    handover_url = reverse("admin:crm_company_handover")
    with (
        patch("crm.tasks.notify_manager_handover.delay", side_effect=OSError("redis down")),
        django_capture_on_commit_callbacks(execute=True),
    ):
        resp = c_root.post(
            handover_url,
            {"source": str(source.pk), "target": str(target.pk), "mode": HandoverMode.FULL},
        )
    assert resp.status_code == 302
    assert "?done=" in resp["Location"]
    assert c_root.get(resp["Location"]).status_code == 200
    handover = ManagerHandover.objects.get(source_user=source, target_user=target)

    # 2. SMTP failure inside notify_manager_handover calls self.retry before TG/MAX
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    with (
        patch("crm.tasks.send_mail", side_effect=OSError("smtp down")),
        patch.object(notify_manager_handover, "retry", side_effect=RuntimeError("celery-retry")) as retry_mock,
        patch("accounts.telegram_alerts.send_telegram_to_users") as tg_mock,
        patch("accounts.max_alerts.send_max_to_users") as max_mock,
        pytest.raises(RuntimeError, match="celery-retry"),
    ):
        notify_manager_handover.run(handover.pk)
    retry_mock.assert_called_once()
    tg_mock.assert_not_called()
    max_mock.assert_not_called()

    # 3. Once SMTP retries are exhausted, fall through to TG and MAX once each
    with (
        patch("crm.tasks.send_mail", side_effect=OSError("smtp permanently down")),
        patch("accounts.telegram_alerts.send_telegram_to_users", return_value=1) as tg_final,
        patch("accounts.max_alerts.send_max_to_users", return_value=1) as max_final,
    ):
        result = notify_manager_handover.apply(args=[handover.pk], retries=3, throw=True)
    assert result.get() == "sent=2"
    tg_final.assert_called_once()
    max_final.assert_called_once()


@pytest.mark.django_db
def test_handover_activity_does_not_inflate_rop_report_or_expand_actor_scope() -> None:
    """M5: Handover timeline rows use author=None, mention actor in body, and do not skew ROP or scope."""
    from django.contrib.auth.models import Group

    from crm.handover import execute_manager_handover
    from crm.models import HandoverMode
    from crm.reports import build_sales_report
    from crm.services import scope_clients_for_manager

    admin_actor = _make_user("adm_m5", first_name="Руководитель", group_name=GROUP_ADMIN)
    source = _make_user("src_m5", first_name="Уходящий")
    target = _make_user("tgt_m5", first_name="Принимающий")
    clients = [Client.objects.create(name=f"Клиент {i}", email=f"m5-{i}@acme.test", assignee=source) for i in range(3)]

    before = build_sales_report(since=None)
    before_total = before["totals"]["activities"]
    before_actor = next((r["activities"] for r in before["managers"] if r["user_id"] == admin_actor.pk), 0)

    with patch("crm.tasks.notify_manager_handover.delay"):
        execute_manager_handover(
            source=source,
            target=target,
            actor=admin_actor,
            mode=HandoverMode.FULL,
            note="Перераспределение",
        )

    handover_acts = list(Activity.objects.filter(client__in=clients, subject__startswith="Клиент передан:"))
    assert len(handover_acts) == 3
    for act in handover_acts:
        assert act.author_id is None
        assert "Руководитель" in act.body
        assert "Перераспределение" in act.body

    after = build_sales_report(since=None)
    assert after["totals"]["activities"] == before_total
    after_actor = next((r["activities"] for r in after["managers"] if r["user_id"] == admin_actor.pk), 0)
    assert after_actor == before_actor

    # If the former admin is later moved to Менеджер, they must NOT see transferred clients via Activity.author.
    admin_actor.groups.set([Group.objects.get(name=GROUP_MANAGER)])
    visible = set(scope_clients_for_manager(Client.objects.all(), admin_actor).values_list("pk", flat=True))
    assert not (visible & {c.pk for c in clients})

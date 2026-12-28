"""Append-only Django Admin and handover wizard view for manager offboarding."""

from __future__ import annotations

from typing import Any

from django.contrib import admin, messages
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db.models import QuerySet
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from unfold.admin import ModelAdmin

from config.admin_mixins import OpenChangeLinkMixin
from crm.admin.scope import ManagerUsesTheCard
from crm.handover import (
    build_offboarding_checklist,
    can_handover_manager,
    execute_manager_handover,
    handover_source_candidates,
    handover_target_candidates,
    preview_manager_handover,
    source_companies_for_handover,
)
from crm.models import HandoverMode, ManagerHandover
from leads.services import manager_display_name

User = get_user_model()

_COUNT_LABELS: tuple[tuple[str, str], ...] = (
    ("companies", "компаний"),
    ("clients", "контактов"),
    ("leads", "открытых заявок"),
    ("planned_touches", "плановых звонков"),
    ("conversations", "открытых чатов"),
    ("company_rules", "закреплений"),
)


def _parse_positive_int(raw: Any) -> int | None:
    try:
        value = int(str(raw or "").strip())
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def _parse_company_ids(raw_values: list[str]) -> list[int]:
    out: list[int] = []
    seen: set[int] = set()
    for raw in raw_values:
        pk = _parse_positive_int(raw)
        if pk is not None and pk not in seen:
            seen.add(pk)
            out.append(pk)
    return out


def _format_counts(raw: dict[str, Any]) -> str:
    parts = [f"{label}: {int(raw[key])}" for key, label in _COUNT_LABELS if raw.get(key)]
    return ", ".join(parts) if parts else "0"


class CompanyHandoverMixin:
    """Admin wizard view ``/admin/crm/company/handover/`` mounted on CompanyAdmin."""

    def handover_view(self: Any, request: HttpRequest) -> HttpResponse:
        """Preview and execute full or partial manager workload handover."""
        if not can_handover_manager(request.user):
            raise PermissionDenied("Недостаточно прав для передачи дел.")

        handover_url = reverse("admin:crm_company_handover")
        changelist_url = reverse("admin:crm_company_changelist")
        audit_url = reverse("admin:crm_managerhandover_changelist")

        error_message = ""
        if request.method == "POST":
            deactivate_source = bool(request.POST.get("deactivate_source"))
            if deactivate_source and not request.user.is_superuser:
                raise PermissionDenied("Отключать учётную запись сотрудника может только супер-админ.")

            source_id = _parse_positive_int(request.POST.get("source"))
            target_id = _parse_positive_int(request.POST.get("target"))
            mode = (request.POST.get("mode") or HandoverMode.FULL).strip()
            selected_company_ids = _parse_company_ids(request.POST.getlist("company_ids"))
            include_orphan_clients = bool(request.POST.get("include_orphan_clients"))
            note = (request.POST.get("note") or "").strip()[:300]

            source = User.objects.filter(pk=source_id).first() if source_id else None
            target = User.objects.filter(pk=target_id).first() if target_id else None
            try:
                if mode == HandoverMode.PARTIAL and not selected_company_ids and not include_orphan_clients:
                    raise ValueError("Выберите хотя бы одну компанию или отметьте перенос контактов без компании.")
                handover = execute_manager_handover(
                    source=source,
                    target=target,
                    actor=request.user,
                    mode=mode,
                    company_ids=selected_company_ids,
                    include_orphan_clients=include_orphan_clients,
                    note=note,
                    deactivate_source=deactivate_source,
                )
            except ValueError as exc:
                error_message = str(exc)
            else:
                if handover is None:
                    messages.info(request, "Нечего передавать — подходящих записей у сотрудника уже нет.")
                    redirect_target = f"{handover_url}?source={source.pk}" if source is not None else handover_url
                    return HttpResponseRedirect(redirect_target)
                summary = _format_counts(handover.counts if isinstance(handover.counts, dict) else {})
                suffix = " Учётная запись сотрудника отключена." if handover.deactivated_source else ""
                messages.success(request, f"Дела переданы ({summary}).{suffix}")
                return HttpResponseRedirect(f"{handover_url}?done={handover.pk}")
        else:
            source_id = _parse_positive_int(request.GET.get("source"))
            target_id = _parse_positive_int(request.GET.get("target"))
            mode = (request.GET.get("mode") or HandoverMode.FULL).strip()
            if mode not in (HandoverMode.FULL, HandoverMode.PARTIAL):
                mode = HandoverMode.FULL
            selected_company_ids = _parse_company_ids(request.GET.getlist("company_ids"))
            include_orphan_clients = bool(request.GET.get("include_orphan_clients"))
            note = (request.GET.get("note") or "").strip()[:300]
            source = User.objects.filter(pk=source_id).first() if source_id else None

        done_id = _parse_positive_int(request.GET.get("done")) if request.method == "GET" else None
        completed_handover = (
            ManagerHandover.objects.select_related("source_user", "target_user", "actor").filter(pk=done_id).first()
            if done_id
            else None
        )
        checklist = (
            build_offboarding_checklist(completed_handover.source_user) if completed_handover is not None else []
        )
        completed_summary = (
            _format_counts(completed_handover.counts if isinstance(completed_handover.counts, dict) else {})
            if completed_handover is not None
            else ""
        )

        source_candidates = handover_source_candidates()
        # Ensure an explicitly preselected user (e.g. from UserAdmin) stays selectable even with 0 records.
        if source is not None and not any(item.user.pk == source.pk for item in source_candidates):
            from crm.handover import SourceCandidate, user_transferable_counts

            source_candidates.insert(
                0,
                SourceCandidate(
                    user=source,
                    counts=user_transferable_counts(source),
                    display_name=manager_display_name(source) or source.email or source.username,
                    is_active=bool(source.is_active),
                ),
            )

        target_candidates = list(handover_target_candidates(exclude_user_id=source.pk)) if source is not None else []
        target_options = [
            {
                "id": u.pk,
                "label": manager_display_name(u) or u.email or u.username,
                "email": u.email,
            }
            for u in target_candidates
        ]
        source_companies = list(source_companies_for_handover(source)) if source is not None else []
        preview = (
            preview_manager_handover(
                source,
                mode=mode,
                company_ids=selected_company_ids,
                include_orphan_clients=include_orphan_clients,
            )
            if source is not None
            else None
        )
        can_deactivate_source = bool(
            request.user.is_superuser and source is not None and source.is_active and source.pk != request.user.pk
        )

        context = {
            **self.admin_site.each_context(request),
            "opts": self.model._meta,
            "title": "Передать дела менеджера",
            "handover_url": handover_url,
            "changelist_url": changelist_url,
            "audit_url": audit_url,
            "error_message": error_message,
            "source_candidates": source_candidates,
            "source": source,
            "source_label": (
                (manager_display_name(source) or source.email or source.username) if source is not None else ""
            ),
            "target_id": target_id,
            "target_options": target_options,
            "mode": mode,
            "mode_full": HandoverMode.FULL,
            "mode_partial": HandoverMode.PARTIAL,
            "source_companies": source_companies,
            "selected_company_ids": set(selected_company_ids),
            "include_orphan_clients": include_orphan_clients,
            "note": note,
            "preview": preview,
            "can_deactivate_source": can_deactivate_source,
            "completed_handover": completed_handover,
            "completed_summary": completed_summary,
            "checklist": checklist,
        }
        return render(request, "admin/crm/company/handover.html", context)


@admin.register(ManagerHandover)
class ManagerHandoverAdmin(ManagerUsesTheCard, OpenChangeLinkMixin, ModelAdmin):
    """Read-only audit journal of CRM manager handovers."""

    actions = None
    list_display = (
        "created_at",
        "source_user",
        "target_user",
        "actor",
        "mode",
        "summary_counts",
        "deactivated_source",
        "note",
    )
    list_filter = ("mode", "deactivated_source", "created_at")
    search_fields = (
        "note",
        "source_user__email",
        "source_user__first_name",
        "target_user__email",
        "target_user__first_name",
        "actor__email",
    )
    readonly_fields = (
        "source_user",
        "target_user",
        "actor",
        "mode",
        "note",
        "deactivated_source",
        "counts",
        "moved_ids",
        "created_at",
    )
    fields = readonly_fields
    date_hierarchy = "created_at"

    def get_queryset(self, request: HttpRequest) -> QuerySet[ManagerHandover]:
        return super().get_queryset(request).select_related("source_user", "target_user", "actor")

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    @admin.display(description="передано")
    def summary_counts(self, obj: ManagerHandover) -> str:
        raw = obj.counts if isinstance(obj.counts, dict) else {}
        return _format_counts(raw)

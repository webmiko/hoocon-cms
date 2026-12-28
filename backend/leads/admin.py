"""Admin registration for leads.Lead (TDD).

Spec: ПЛАН §6 Iter 3 — leads.Lead; docs/readiness-backend-ux.md §2.2.
Staff manages leads via Django Admin: read/edit status, view PII in admin
context only (PII never exposed in public API — Slice 19).

Also exposes ``/admin/leads/lead/new-count/`` for the header sticker poll,
``/admin/leads/lead/stats/`` for processing statistics, and
``POST /admin/leads/lead/<id>/set-status/`` for kanban drag-and-drop.
Opening a lead marks it seen (sticker drops); status «Новая» stays until edited.

Change form opens in **view mode** by default; editing requires ``?edit=1``
or the «Редактировать» button.
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any, cast
from urllib.parse import urlencode

from django.contrib import admin, messages
from django.contrib.admin import helpers
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db.models import (
    Case,
    Count,
    Exists,
    IntegerField,
    OuterRef,
    Prefetch,
    Q,
    QuerySet,
    Subquery,
    Value,
    When,
)
from django.db.models.functions import Coalesce
from django.http import HttpRequest, HttpResponse, HttpResponseNotAllowed, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import path, reverse
from django.utils import timezone
from django.utils.html import format_html
from django.utils.safestring import mark_safe
from django.utils.translation import gettext_lazy as _
from unfold.admin import ModelAdmin, TabularInline

from catalog.models import SKU
from config.admin_mixins import OpenChangeLinkMixin, ScopedForeignKeyMixin, filter_autocomplete_by_client
from config.admin_toggle import LabeledToggleMixin
from crm.admin.filters import WorkQueueFilter
from crm.admin.inline_extra import OneBlankInlineRowMixin
from crm.admin.work_label_form import WorkLabelAssignableFormMixin
from crm.forms import ComposeEmailForm
from crm.mail_links import (
    format_lead_reply_body,
    format_lead_reply_subject,
    staff_reply_to_email,
)
from crm.manager_signatures import manager_reply_signature
from crm.models import Client as CrmClient
from crm.models import EmailStatus
from crm.services import (
    create_lead_reply_email,
    email_template_context_for_lead,
    email_templates_for_user,
    get_active_email_template,
    render_email_template,
)
from leads.channel import (
    CALL_ANSWERED_LABEL,
    CALL_MISSED_LABEL,
    CALL_OUTBOUND_LABEL,
    CALL_OUTBOUND_MISSED_LABEL,
    SITE_LABEL,
    STUB_CARD_DETAIL,
    STUB_CARD_HINT,
    is_call_stub_email,
    lead_channel,
    name_is_call_placeholder,
    phone_label_for_lead,
    temporary_call_name,
)
from leads.models import CompanyManagerRule, Lead, LeadItem, ManagerQueueMode
from leads.rfq_bundle import mark_rfq_bundle_done, rfq_bundle_queryset
from leads.services import (
    apply_lead_manager_on_save,
    build_lead_processing_stats,
    count_new_leads,
    lead_visible_to_manager,
    log_manager_activity,
    manager_display_name,
    mark_lead_seen,
    scope_leads_for_manager,
    set_lead_status,
    take_lead_in_work,
    valid_lead_take_token,
)

_LEAD_EDIT_QUERY = "edit"

# Changelist sort UI: (label, list_display column name).
# «Имя» is contact_name, not the model field: Django's lookup_field
# prints a concrete field and skips a ModelAdmin method of the same name.
_LEAD_SORT_COLUMNS: tuple[tuple[str, str | None], ...] = (
    ("Имя", "contact_name"),
    ("Компания", "company"),
    ("Email", "email_id"),
    ("Статус", "status_badge"),
)


class LeadItemInlineFormSet(helpers.InlineAdminFormSet):
    """Tabular inline add-row label with correct Russian grammar."""

    def inline_formset_data(self) -> str:
        payload = json.loads(super().inline_formset_data())
        add_text = getattr(self.opts, "add_button_text", None)
        if add_text:
            payload["options"]["addText"] = str(add_text)
        return json.dumps(payload, ensure_ascii=False)


class OverdueLeadFilter(admin.SimpleListFilter):
    """New leads past the first-response SLA (working hours)."""

    title = _("SLA первого ответа")
    parameter_name = "sla_overdue"

    def lookups(self, request: HttpRequest, model_admin: Any) -> list[tuple[str, str]]:
        """Single «Просрочено» option (empty value = filter off)."""
        return [("yes", "Просрочено")]

    def queryset(self, request: HttpRequest, queryset: QuerySet[Lead]) -> QuerySet[Lead]:
        """Keep only overdue new leads when the filter is on."""
        if self.value() != "yes":
            return queryset
        from leads.sla import overdue_new_lead_pks

        return queryset.filter(pk__in=overdue_new_lead_pks(queryset))


class LeadItemInline(OneBlankInlineRowMixin, TabularInline):
    """SKU lines on a lead (multi-RFQ)."""

    model = LeadItem
    fk_name = "lead"
    autocomplete_fields = ("sku",)
    fields = ("sku", "sku_code", "quantity", "sort_order")
    ordering = ("sort_order", "id")
    add_button_text = _("Добавить ещё одну позицию к заявке")


def _scoped_crm_clients(request: HttpRequest) -> QuerySet[CrmClient]:
    from crm.services import scope_clients_for_manager

    return scope_clients_for_manager(CrmClient.objects.all(), request.user)


def _scoped_leads(request: HttpRequest) -> QuerySet[Lead]:
    return scope_leads_for_manager(Lead.objects.all(), request.user)


@admin.register(Lead)
class LeadAdmin(
    WorkLabelAssignableFormMixin,
    LabeledToggleMixin,
    ScopedForeignKeyMixin,
    OpenChangeLinkMixin,
    ModelAdmin,
):
    """Admin for customer inquiries (RFQ / consultation / replacement).

    PII (email/phone) is visible to staff in Admin — that's the only
    place where full contact data is exposed. Public API (Slice 19)
    never returns email/phone in the response.

    Existing leads open read-only; enable changes via «Редактировать».
    """

    toggle_labels = {"contact_verified": ("Не подтверждён", "Подтверждён")}
    list_before_template = "admin/includes/hoocon_page_memo.html"

    list_display = (
        "status_badge",
        "email_id",
        "contact_name",
        "company",
        "lead_type",
        "rfq_thread_badge",
        "assignee",
        "processed_by",
        "created_at",
    )
    list_display_links = ("email_id", "contact_name")
    list_filter = (
        "lead_type",
        "status",
        "assignee",
        "processed_by",
        "company",
        ("rfq_bundle_root", admin.EmptyFieldListFilter),
        ("seen_at", admin.EmptyFieldListFilter),
        OverdueLeadFilter,
        "work_labels",
        WorkQueueFilter,
        "created_at",
    )
    search_fields = (
        "email",
        "name",
        "company",
        "message",
        "analog_belimo_code",
        "phone",
        "rfq_bundle_key",
        "items__sku_code",
    )
    autocomplete_fields = ("sku", "client", "assignee", "processed_by", "rfq_bundle_root")
    scoped_fk = {"client": _scoped_crm_clients, "rfq_bundle_root": _scoped_leads}
    readonly_fields = (
        "created_at",
        "updated_at",
        "seen_at",
        "processed_at",
        "rfq_bundle_key",
        "rfq_desk_summary",
        "rfq_thread_links",
        "pdn_consent_at",
        "pdn_policy_version",
    )
    ordering = ()
    actions = ("action_take_in_work", "action_mark_done", "action_mark_thread_done")
    inlines = (LeadItemInline,)
    change_form_template = "admin/leads/lead/change_form.html"
    fieldsets = (
        (
            "Сводка для менеджера",
            {
                "fields": ("rfq_desk_summary",),
                "description": ("Кто запросил и что нужно в КП — без прокрутки к инлайну."),
            },
        ),
        (
            "Контакт",
            {
                "fields": ("company", "name", "phone", "email", "client", "contact_verified"),
                "description": (
                    "Эл. почта = ID клиента в CRM. Нить КП = компания + имя (для RFQ компания обязательна)."
                ),
            },
        ),
        (
            "Нить КП",
            {
                "fields": ("rfq_bundle_key", "rfq_bundle_root", "rfq_thread_links"),
                "description": (
                    "Заявки с одной компанией и именем мягко связываются в нить. Разные компании — разные КП."
                ),
            },
        ),
        (
            "Сообщение",
            {
                "fields": ("message",),
            },
        ),
        (
            "Тип заявки",
            {
                "fields": (
                    "lead_type",
                    "status",
                    "sku",
                    "quantity",
                    "analog_belimo_code",
                ),
                "classes": ("collapse",),
            },
        ),
        (
            "Менеджеры",
            {
                "fields": ("assignee", "processed_by", "processed_at", "work_labels"),
                "description": (
                    "«В работе у» — кто ведёт заявку сейчас. «Обработал» заполняется при статусе «Завершена»."
                ),
                "classes": ("collapse",),
            },
        ),
        (
            "Метаданные",
            {
                "fields": ("seen_at", "created_at", "updated_at"),
                "classes": ("collapse",),
            },
        ),
        (
            "Согласие на обработку ПДн",
            {
                "fields": ("pdn_consent_at", "pdn_policy_version"),
                "description": "Отмечено в форме на сайте; пусто — заявка пришла не из формы (почта, кабинет).",
                "classes": ("collapse",),
            },
        ),
    )

    def get_inline_formsets(
        self,
        request: HttpRequest,
        formsets: list,
        inline_instances: list,
        obj: Lead | None = None,
    ) -> list[helpers.InlineAdminFormSet]:
        """Use custom add-row copy for lead line items."""
        can_edit_parent = self.has_change_permission(request, obj) if obj else self.has_add_permission(request)
        inline_admin_formsets: list[helpers.InlineAdminFormSet] = []
        for inline, formset in zip(inline_instances, formsets, strict=True):
            fieldsets = list(inline.get_fieldsets(request, obj))
            readonly = list(inline.get_readonly_fields(request, obj))
            if can_edit_parent:
                has_add_permission = inline.has_add_permission(request, obj)
                has_change_permission = inline.has_change_permission(request, obj)
                has_delete_permission = inline.has_delete_permission(request, obj)
            else:
                has_add_permission = has_change_permission = has_delete_permission = False
                formset.extra = formset.max_num = 0
            has_view_permission = inline.has_view_permission(request, obj)
            prepopulated = dict(inline.get_prepopulated_fields(request, obj))
            formset_class = (
                LeadItemInlineFormSet if getattr(inline, "add_button_text", None) else helpers.InlineAdminFormSet
            )
            inline_admin_formsets.append(
                formset_class(
                    inline,
                    formset,
                    fieldsets,
                    prepopulated,
                    readonly,
                    model_admin=self,
                    has_add_permission=has_add_permission,
                    has_change_permission=has_change_permission,
                    has_delete_permission=has_delete_permission,
                    has_view_permission=has_view_permission,
                )
            )
        return inline_admin_formsets

    def get_list_display(self, request: HttpRequest) -> tuple[Any, ...]:
        """A manager's list drops the columns only the head of sales reads."""
        from accounts.roles import staff_sees_all_leads

        columns = tuple(super().get_list_display(request))
        if staff_sees_all_leads(request.user):
            return columns
        return tuple(name for name in columns if name not in {"rfq_thread_badge", "processed_by"})

    def get_list_filter(self, request: HttpRequest) -> list[Any]:
        """Side filters a manager can use without knowing the database.

        «Обработал», «Нить КП», «Открыта» and the manager picker are for the head of
        sales. The tabs above the list already answer «мои» and «новые».
        """
        from accounts.roles import staff_sees_all_leads

        filters = list(super().get_list_filter(request))
        if staff_sees_all_leads(request.user):
            return filters
        hidden = {"assignee", "processed_by", "work_labels"}
        return [
            item
            for item in filters
            if not (isinstance(item, str) and item in hidden)
            and not (isinstance(item, tuple) and item[0] in {"rfq_bundle_root", "seen_at"})
        ]

    @admin.display(description="Почта", ordering="email")
    def email_id(self, obj: Lead) -> str:
        """Contact id. A call stub shows a temporary name until the card is filled in."""
        if is_call_stub_email(obj.email):
            phone_label = phone_label_for_lead(obj)
            if name_is_call_placeholder(obj.name, phone_label):
                return temporary_call_name(obj)
            return phone_label
        return obj.email

    @admin.display(description="Контакт", ordering="name")
    def contact_name(self, obj: Lead) -> str:
        """Person name. A call stub keeps the number here; the temporary name is the title.

        The method is not called ``name``: that is a model field, and the
        changelist would print the stored value and ignore this method.
        """
        if is_call_stub_email(obj.email) and name_is_call_placeholder(obj.name, phone_label_for_lead(obj)):
            return phone_label_for_lead(obj)
        return obj.name

    @admin.display(description="Статус", ordering="status")
    def status_badge(self, obj: Lead) -> str:
        """Status chip plus where the lead came from (form or a call).

        Args:
            obj: Lead row.

        Returns:
            Safe HTML: status, origin chips, and a stub-card hint when needed.
        """
        channel = lead_channel(obj)
        parts: list[str] = [
            str(
                format_html(
                    '<span class="hoocon-lead-status hoocon-lead-status--{}">{}</span>',
                    obj.status,
                    obj.get_status_display(),
                )
            )
        ]
        if channel.site:
            parts.append(
                str(
                    format_html(
                        '<span class="hoocon-lead-origin hoocon-lead-origin--site">{}</span>',
                        SITE_LABEL,
                    )
                )
            )
        if channel.call == "answered":
            answered_label = CALL_OUTBOUND_LABEL if channel.outbound else CALL_ANSWERED_LABEL
            parts.append(
                str(
                    format_html(
                        '<span class="hoocon-lead-origin hoocon-lead-origin--answered">{}</span>',
                        answered_label,
                    )
                )
            )
        elif channel.call == "missed":
            missed_label = CALL_OUTBOUND_MISSED_LABEL if channel.outbound else CALL_MISSED_LABEL
            parts.append(
                str(
                    format_html(
                        '<span class="hoocon-lead-origin hoocon-lead-origin--missed">{}</span>',
                        missed_label,
                    )
                )
            )
        if channel.stub and obj.client_id:
            parts.append(
                str(
                    format_html(
                        '<a class="hoocon-lead-origin-hint" href="{}">{}</a>',
                        reverse("admin:crm_client_change", args=[obj.client_id]),
                        STUB_CARD_HINT,
                    )
                )
            )
        return mark_safe("".join(parts))

    @admin.display(description="Нить")
    def rfq_thread_badge(self, obj: Lead) -> str:
        """Sibling count for RFQ soft-bundle (empty if alone)."""
        bundle_size = getattr(obj, "_bundle_size", None)
        if bundle_size is None:
            # Fallback outside changelist (e.g., change form read-only field).
            if not obj.rfq_bundle_key:
                return "—"
            bundle_size = rfq_bundle_queryset(obj).count()
        if not obj.rfq_bundle_key:
            return "—"
        n = bundle_size or 1
        if n <= 1:
            return "1"
        root_id = obj.rfq_bundle_root_id or obj.pk
        url = reverse("admin:leads_lead_change", args=[root_id])
        return format_html('<a href="{}">{} заявки</a>', url, n)

    @admin.display(description="Кто и что")
    def rfq_desk_summary(self, obj: Lead) -> str:
        """One-screen contact + positions for sales managers."""
        if not obj.pk:
            return "—"
        from django.conf import settings
        from django.utils.safestring import mark_safe

        from catalog.urls_paths import catalog_path_for_sku

        site = (getattr(settings, "SITE_URL", "") or "").rstrip("/")
        phone = (obj.phone or "").strip()
        email = (obj.email or "").strip()
        company = (obj.company or "").strip() or "—"
        contact_bits: list[str] = [
            format_html("<strong>{}</strong>", company),
            format_html("{}", obj.name),
        ]
        if phone:
            contact_bits.append(
                format_html('<a href="tel:{}">{}</a>', phone, phone),
            )
        if email:
            from crm.mail_links import build_yandex_compose_web_url, format_lead_reply_body

            subject = f"КП #{obj.pk} — {company}"
            web_url = build_yandex_compose_web_url(
                to=email,
                subject=subject,
                body=format_lead_reply_body(obj),
            )
            contact_bits.append(
                format_html(
                    '<a href="{}" target="_blank" rel="noopener noreferrer">{}</a>',
                    web_url,
                    email,
                ),
            )

        item_rows: list[str] = []
        items = list(obj.items.select_related("sku").order_by("sort_order", "id"))
        legacy_sku = cast(SKU | None, obj.sku)
        if not items and obj.sku_id and legacy_sku is not None:
            code = legacy_sku.sku_code
            qty = obj.quantity or 1
            path = catalog_path_for_sku(legacy_sku)
            href = f"{site}{path}" if site else path
            item_rows.append(
                format_html(
                    '<tr><td><a href="{}" target="_blank" rel="noopener">{}</a></td><td>×&nbsp;{}</td></tr>',
                    href,
                    code,
                    qty,
                ),
            )
        else:
            for item in items:
                code = (item.sku_code or "?").strip() or "?"
                qty = item.quantity or 1
                item_sku = cast(SKU | None, item.sku)
                if item.sku_id and item_sku is not None:
                    path = catalog_path_for_sku(item_sku)
                    href = f"{site}{path}" if site else path
                    item_rows.append(
                        format_html(
                            '<tr><td><a href="{}" target="_blank" rel="noopener">{}</a></td><td>×&nbsp;{}</td></tr>',
                            href,
                            code,
                            qty,
                        ),
                    )
                else:
                    item_rows.append(
                        format_html(
                            "<tr><td>{}</td><td>×&nbsp;{}</td></tr>",
                            code,
                            qty,
                        ),
                    )

        if item_rows:
            table = format_html(
                '<table class="hoocon-lead-desk__items"><thead>'
                "<tr><th>Артикул</th><th>Кол-во</th></tr></thead>"
                "<tbody>{}</tbody></table>",
                mark_safe("".join(item_rows)),
            )
        else:
            table = format_html(
                "{}",
                mark_safe(
                    '<p class="hoocon-lead-desk__empty">Позиции не указаны</p>',
                ),
            )
        return format_html(
            '<div class="hoocon-lead-desk">'
            '<div class="hoocon-lead-desk__contact">{}</div>'
            '<div class="hoocon-lead-desk__type">{} · {}</div>'
            "{}"
            "</div>",
            mark_safe(" · ".join(contact_bits)),
            obj.get_lead_type_display(),
            obj.get_status_display(),
            table,
        )

    @admin.display(description="Связанные заявки нити")
    def rfq_thread_links(self, obj: Lead) -> str:
        """HTML list of siblings with SKU snapshot for the change form."""
        if not obj.pk or not obj.rfq_bundle_key:
            return "—"
        from django.utils.safestring import mark_safe

        rows: list[str] = []
        scope_user = getattr(self, "_rfq_scope_user", None)
        qs = rfq_bundle_queryset(obj, user=scope_user).prefetch_related("items").select_related("sku")
        for sibling in qs:
            url = reverse("admin:leads_lead_change", args=[sibling.pk])
            mark = " (корень)" if sibling.rfq_bundle_root_id is None else ""
            # Sort the prefetched rows: order_by()/values_list() re-query per sibling.
            codes = [
                item.sku_code
                for item in sorted(sibling.items.all(), key=lambda row: (row.sort_order, row.pk))
                if item.sku_code
            ]
            sibling_sku = cast(SKU | None, sibling.sku)
            if not codes and sibling.sku_id and sibling_sku is not None:
                codes = [sibling_sku.sku_code]
            codes_label = ", ".join(codes) or "без позиций"
            rows.append(
                format_html(
                    '<a href="{}">#{}</a> {} · {} · {}{}',
                    url,
                    sibling.pk,
                    sibling.get_status_display(),
                    timezone.localtime(sibling.created_at).strftime("%Y-%m-%d %H:%M"),
                    codes_label,
                    mark,
                ),
            )
        if not rows:
            return "—"
        return mark_safe("<br>".join(rows))

    def _client_dossier_html(self, request: HttpRequest, obj: Lead) -> str:
        """Client card link + its recent leads/emails — контекст без перехода.

        Заявки скоупятся как ``LeadInline`` на карточке клиента, письма —
        из досье (та же поверхность, что ``EmailMessageInline``). Считается
        в ``changeform_view``: display-методы не получают request, а
        TemplateResponse рендерится после выхода из него.
        """
        client = cast("CrmClient | None", obj.client) if obj.pk else None
        if client is None:
            return ""
        from django.utils.safestring import mark_safe

        card_url = reverse("admin:crm_client_change", args=[client.pk])
        if is_call_stub_email(client.email):
            head = format_html(
                '<p><a href="{}"><strong>Карточка клиента ещё не заполнена →</strong></a></p>',
                card_url,
            )
        else:
            head = format_html(
                '<p><a href="{}"><strong>Карточка клиента ({}) →</strong></a></p>',
                card_url,
                client.email,
            )
        leads_qs = client.leads.exclude(pk=obj.pk).order_by("-created_at")
        leads_qs = scope_leads_for_manager(leads_qs, request.user)
        lead_rows = [
            format_html(
                '<li><a href="{}">#{} · {} · {}</a> — {}</li>',
                reverse("admin:leads_lead_change", args=[lead.pk]),
                lead.pk,
                lead.get_lead_type_display(),
                lead.get_status_display(),
                timezone.localtime(lead.created_at).strftime("%d.%m.%Y"),
            )
            for lead in leads_qs[:5]
        ]
        lead_block = (
            format_html(
                "<p><strong>Заявки:</strong></p><ul>{}</ul>",
                mark_safe("".join(str(r) for r in lead_rows)),
            )
            if lead_rows
            else "<p><strong>Заявки:</strong> других нет</p>"
        )
        from crm.services import scope_emails_for_manager

        mail_rows: list[str] = []
        emails_qs = scope_emails_for_manager(
            client.emails.select_related("lead"),
            request.user,
        ).order_by("-created_at")[:5]
        for mail in emails_qs:
            lead_ref = ""
            if mail.lead_id:
                lead_ref = format_html(
                    ' (<a href="{}">заявка #{}</a>)',
                    reverse("admin:leads_lead_change", args=[mail.lead_id]),
                    mail.lead_id,
                )
            arrow = "←" if mail.direction == "inbound" else "→"
            mail_rows.append(
                format_html(
                    '<li><a href="{}">{} {}</a>{} — {}</li>',
                    reverse("admin:crm_emailmessage_change", args=[mail.pk]),
                    arrow,
                    mail.subject[:60],
                    mark_safe(lead_ref),
                    timezone.localtime(mail.created_at).strftime("%d.%m.%Y"),
                ),
            )
        mail_block = (
            format_html(
                "<p><strong>Письма:</strong></p><ul>{}</ul>",
                mark_safe("".join(str(r) for r in mail_rows)),
            )
            if mail_rows
            else "<p><strong>Письма:</strong> нет</p>"
        )
        return mark_safe(f"{head}{lead_block}{mail_block}")

    def is_lead_edit_mode(self, request: HttpRequest, obj: Lead | None) -> bool:
        """Whether the change form allows editing (new or ``?edit=1``)."""
        if obj is None:
            return True
        if request.POST.get("_lead_edit") == "1":
            return True
        return request.GET.get(_LEAD_EDIT_QUERY) == "1"

    def get_readonly_fields(
        self,
        request: HttpRequest,
        obj: Lead | None = None,
    ) -> tuple[str, ...]:
        """All fields read-only in view mode; timestamps always locked."""
        computed = tuple(self.readonly_fields)
        if obj is not None and not self.is_lead_edit_mode(request, obj):
            names = [f.name for f in self.model._meta.fields]
            # Keep admin-only displays (e.g. rfq_thread_links) in the form.
            return tuple(dict.fromkeys([*names, *computed]))
        return computed

    def changeform_view(
        self,
        request: HttpRequest,
        object_id: str | None = None,
        form_url: str = "",
        extra_context: dict | None = None,
    ) -> HttpResponse:
        """Mark seen on open; view mode unless ``?edit=1``.

        Args:
            request: admin request.
            object_id: lead pk when editing.
            form_url: unused passthrough.
            extra_context: template context extras.

        Returns:
            Changeform response from ModelAdmin.
        """
        extra = dict(extra_context or {})
        self._rfq_scope_user = request.user
        try:
            return self._changeform_view_inner(
                request,
                object_id=object_id,
                form_url=form_url,
                extra=extra,
            )
        finally:
            del self._rfq_scope_user

    def _changeform_view_inner(
        self,
        request: HttpRequest,
        *,
        object_id: str | None,
        form_url: str,
        extra: dict,
    ) -> HttpResponse:
        obj: Lead | None = None
        if object_id:
            obj = self.get_object(request, object_id)
            if obj is not None and request.method == "GET":
                try:
                    mark_lead_seen(int(object_id))
                except (TypeError, ValueError):
                    pass
            edit_mode = self.is_lead_edit_mode(request, obj)
            extra["lead_view_mode"] = not edit_mode
            if obj is not None:
                change_url = reverse("admin:leads_lead_change", args=[obj.pk])
                if obj.email and not is_call_stub_email(obj.email):
                    extra["lead_compose_reply_url"] = reverse(
                        "admin:leads_lead_compose_reply",
                        args=[obj.pk],
                    )
                if lead_channel(obj).stub and obj.client_id:
                    extra["lead_call_card_hint"] = format_html(
                        '<p class="hoocon-lead-call-hint">{} <a href="{}">Открыть карточку клиента</a></p>',
                        STUB_CARD_DETAIL,
                        reverse("admin:crm_client_change", args=[obj.client_id]),
                    )
                if edit_mode:
                    extra["lead_view_url"] = change_url
                    # Keep edit=1 on the form action URL for POST.
                    if not form_url:
                        form_url = f"?{_LEAD_EDIT_QUERY}=1"
                else:
                    extra["lead_edit_url"] = f"{change_url}?{_LEAD_EDIT_QUERY}=1"
        else:
            extra["lead_view_mode"] = False

        # Reject POST without edit flag (view mode must not mutate).
        if (
            object_id
            and request.method == "POST"
            and request.GET.get(_LEAD_EDIT_QUERY) != "1"
            and request.POST.get("_lead_edit") != "1"
        ):
            messages.warning(
                request,
                _("Заявка открыта на просмотр. Нажмите «Редактировать», чтобы сохранить изменения."),
            )
            return HttpResponseRedirect(
                reverse("admin:leads_lead_change", args=[object_id]),
            )

        if obj is not None:
            if extra.get("lead_view_mode") and self.has_view_permission(request, obj):
                from crm.lead_card import build_lead_card

                extra["lead_card"] = build_lead_card(obj, request.user)
            extra["lead_dossier_html"] = self._client_dossier_html(request, obj)
            extra["lead_create_quote_url"] = reverse(
                "admin:leads_lead_create_quote",
                args=[obj.pk],
            )
        return super().changeform_view(request, object_id, form_url, extra_context=extra)

    def create_quote_view(self, request: HttpRequest, object_id: str) -> HttpResponse:
        """«Создать КП»: черновик Quote из позиций заявки → карточка КП.

        Открытое КП (черновик/выдано) переиспользуется — дублей нет.
        """
        if not self.has_change_permission(request):
            raise PermissionDenied
        if not request.user.has_perm("crm.add_quote"):
            raise PermissionDenied
        lead = get_object_or_404(self.get_queryset(request), pk=object_id)
        if not self.has_change_permission(request, lead):
            raise PermissionDenied
        change_url = reverse("admin:leads_lead_change", args=[lead.pk])
        if request.method != "POST":
            return HttpResponseRedirect(change_url)
        if not (lead.email or "").strip():
            self.message_user(
                request,
                _("У заявки нет email — КП привязать не к кому."),
                messages.ERROR,
            )
            return HttpResponseRedirect(change_url)
        from crm.services import create_quote_from_lead

        quote, created = create_quote_from_lead(lead, author=request.user)
        if created:
            self.message_user(
                request,
                _(f"Черновик {quote.number} создан из заявки."),
                messages.SUCCESS,
            )
        else:
            self.message_user(
                request,
                _(f"У заявки уже есть открытое {quote.number}."),
                messages.INFO,
            )
        from crm.quote_ops import sibling_open_quotes

        client = cast("CrmClient | None", quote.client)
        siblings = sibling_open_quotes(client) if client is not None else []
        if siblings:
            labels = ", ".join(f"{row.number} ({cast('CrmClient', row.client).email})" for row in siblings)
            self.message_user(
                request,
                _(f"У коллег по компании уже есть открытые КП: {labels}."),
                messages.WARNING,
            )
        return HttpResponseRedirect(
            reverse("admin:crm_quote_change", args=[quote.pk]),
        )

    def compose_reply_view(
        self,
        request: HttpRequest,
        object_id: str,
    ) -> HttpResponse:
        """Compose and send a KP reply to the lead contact from Admin."""
        if not self.has_change_permission(request):
            raise PermissionDenied
        lead = get_object_or_404(self.get_queryset(request), pk=object_id)
        if not self.has_change_permission(request, lead):
            raise PermissionDenied
        if not (lead.email or "").strip():
            self.message_user(
                request,
                _("У заявки нет email — отправить ответ нельзя."),
                messages.ERROR,
            )
            return HttpResponseRedirect(
                reverse("admin:leads_lead_change", args=[lead.pk]),
            )

        change_url = reverse("admin:leads_lead_change", args=[lead.pk])
        author = request.user if request.user.is_authenticated else None
        manager_email = staff_reply_to_email(author)
        template = get_active_email_template(request.GET.get("template"), request.user)

        if request.method == "POST":
            form = ComposeEmailForm(request.POST)
            if form.is_valid():
                msg = create_lead_reply_email(
                    lead=lead,
                    subject=form.cleaned_data["subject"],
                    body=form.cleaned_data["body"],
                    to_email=form.cleaned_data["to_email"],
                    author=author,
                    reply_to_email=manager_email,
                    send_now=bool(form.cleaned_data.get("send_now")),
                )
                if msg.status == EmailStatus.QUEUED:
                    self.message_user(
                        request,
                        _("Письмо поставлено в очередь на отправку."),
                        messages.SUCCESS,
                    )
                else:
                    self.message_user(
                        request,
                        _("Черновик сохранён. Отправьте из раздела «Письма»."),
                        messages.INFO,
                    )
                return HttpResponseRedirect(change_url)
        else:
            initial = {
                "to_email": lead.email,
                "subject": format_lead_reply_subject(lead),
                "body": format_lead_reply_body(lead),
                "send_now": True,
            }
            if template is not None:
                tpl_subject, tpl_body = render_email_template(
                    template,
                    context=email_template_context_for_lead(lead),
                )
                if tpl_subject:
                    initial["subject"] = tpl_subject
                if tpl_body:
                    initial["body"] = tpl_body
            form = ComposeEmailForm(initial=initial)

        context = {
            **self.admin_site.each_context(request),
            "opts": self.opts,
            "original": lead,
            "title": _("Ответ клиенту: %(name)s") % {"name": lead.name},
            "form": form,
            "media": self.media,
            "manager_reply_to_email": manager_email,
            "manager_signature_preview": manager_reply_signature(manager_email),
            "lead_change_url": change_url,
            "email_templates": email_templates_for_user(request.user, active_only=True).only("pk", "name"),
            "selected_template_id": template.pk if template else None,
        }
        return render(request, "admin/leads/compose_reply.html", context)

    def response_change(
        self,
        request: HttpRequest,
        obj: Lead,
    ) -> HttpResponse:
        """After save, return to view mode (drop ``?edit=1``)."""
        response = super().response_change(request, obj)
        if isinstance(response, HttpResponseRedirect):
            view_url = reverse("admin:leads_lead_change", args=[obj.pk])
            if "_continue" in request.POST:
                return HttpResponseRedirect(f"{view_url}?{_LEAD_EDIT_QUERY}=1")
            if "_addanother" not in request.POST:
                return HttpResponseRedirect(view_url)
        return response

    def _lead_calls_for_channel(self) -> QuerySet[Any]:
        """Calls newest-first so the board label follows the latest one."""
        from django.db.models import F

        from crm.models import Call

        return Call.objects.order_by(F("started_at").desc(nulls_last=True), "-pk")

    def get_queryset(self, request: HttpRequest) -> QuerySet[Lead]:
        """Annotate status rank; scope rows for non-superuser managers.

        Manager sees: new leads, own (assignee / processed_by), and leads on
        CRM clients they own. Superuser sees all.

        Does not call ModelAdmin.get_queryset order_by before annotate —
        ``_status_rank`` is not a model field.

        Args:
            request: current admin request.

        Returns:
            Lead queryset with ``_status_rank`` and default ordering.
        """
        bundle_root_id = Coalesce("rfq_bundle_root_id", "pk")
        # Group all matching rows into one bucket — grouping by
        # rfq_bundle_root_id splits root (NULL) from siblings.
        bundle_size = (
            Lead.objects.filter(Q(pk=OuterRef("_bundle_root")) | Q(rfq_bundle_root_id=OuterRef("_bundle_root")))
            .order_by()
            .values(bucket=Value(1, output_field=IntegerField()))
            .annotate(cnt=Count("pk"))
            .values("cnt")
        )
        from crm.call_cards import STUB_EMAIL_SUFFIX

        qs = (
            self.model._default_manager.get_queryset()
            .select_related("client", "sku", "assignee", "processed_by", "rfq_bundle_root")
            .prefetch_related(
                "items",
                "work_labels",
                Prefetch(
                    "calls",
                    queryset=self._lead_calls_for_channel(),
                ),
            )
            .annotate(
                _status_rank=Case(
                    When(status=Lead.LeadStatus.NEW, then=0),
                    When(status=Lead.LeadStatus.IN_PROGRESS, then=1),
                    default=2,
                    output_field=IntegerField(),
                ),
                # 0 — форма сайта (и письмо), 1 — звонок. Внутри одного статуса
                # они не чередуются по дате.
                _origin_rank=Case(
                    When(email__iendswith=STUB_EMAIL_SUFFIX, then=Value(1)),
                    default=Value(0),
                    output_field=IntegerField(),
                ),
                _bundle_root=bundle_root_id,
                _bundle_size=Subquery(bundle_size),
            )
        )
        qs = scope_leads_for_manager(qs, request.user)
        # Chained «заявка» autocompletes (quote/activity/email/call forms)
        # send ?client=<id>; keep only that client's leads.
        return filter_autocomplete_by_client(request, qs)

    def get_ordering(self, request: HttpRequest) -> tuple[str, ...]:
        """Lead changelist: status blocks by default; ``lead_sort=date`` for flat timeline.

        Other admins (e.g. EmailMessage FK widgets) call this without the
        annotation — return model fields only in that case.

        Args:
            request: current admin request.

        Returns:
            Ordering tuple safe for the current admin URL.
        """
        match = getattr(request, "resolver_match", None)
        url_name = getattr(match, "url_name", "") or ""
        if url_name.startswith("leads_lead_changelist"):
            lead_sort = str(getattr(request, "hoocon_lead_sort", "") or "").strip()
            # Wall section titles assume status blocks (new → in progress → done).
            # Inside a block, site forms stay together and calls stay together.
            # Pure date / column sort mixes both — use ``lead_sort=date`` for that.
            if lead_sort == "date" or request.GET.get("o"):
                return ("-created_at", "-pk")
            return ("_status_rank", "_origin_rank", "-created_at", "-pk")
        return ("-created_at", "-pk")

    def _lead_changelist_sort_options(
        self,
        request: HttpRequest,
        query: dict[str, str] | object,
    ) -> list[dict[str, str | bool]]:
        """Build sort dropdown entries (А→Я / Я→А) for the leads board.

        Uses Django admin ``?o=<col>`` / ``?o=-<col>`` (0-based ``list_display`` index).

        Args:
            request: admin request.
            query: preserved GET params (filters/search; without ``view``).

        Returns:
            Options for the changelist sort ``<select>``.
        """
        from django.http import QueryDict

        params = query.copy() if hasattr(query, "copy") else QueryDict(mutable=True)
        if hasattr(params, "pop"):
            params.pop("view", None)
        list_display = list(self.get_list_display(request))
        current_o = (params.get("o") if hasattr(params, "get") else "") or ""
        current_o = str(current_o).strip()
        options: list[dict[str, str | bool]] = []

        def _url(extra: dict[str, str | None]) -> str:
            merged = params.copy()
            for key, value in extra.items():
                if value is None:
                    merged.pop(key, None)
                else:
                    merged[key] = value
            encoded = merged.urlencode()
            return f"?{encoded}" if encoded else "?"

        lead_sort = (params.get("lead_sort") if hasattr(params, "get") else "") or ""
        lead_sort = str(lead_sort).strip()
        default_status_blocks = not current_o and lead_sort != "date"

        options.append(
            {
                "label": "По статусу",
                "url": _url({"o": None, "lead_sort": "status"}),
                "selected": default_status_blocks,
            }
        )
        options.append(
            {
                "label": "Дата · Я→А",
                "url": _url({"o": None, "lead_sort": "date"}),
                "selected": not current_o and lead_sort == "date",
            }
        )

        try:
            date_index = list_display.index("created_at")
            options.append(
                {
                    "label": "Дата · А→Я",
                    "url": _url({"o": str(date_index), "lead_sort": None}),
                    "selected": current_o == str(date_index),
                },
            )
        except ValueError:
            pass

        for field_label, column in _LEAD_SORT_COLUMNS:
            if not column:
                continue
            try:
                col_index = list_display.index(column)
            except ValueError:
                continue
            for desc, suffix in ((False, "А→Я"), (True, "Я→А")):
                o_val = f"-{col_index}" if desc else str(col_index)
                options.append(
                    {
                        "label": f"{field_label} · {suffix}",
                        "url": _url({"o": o_val, "lead_sort": None}),
                        "selected": current_o == o_val,
                    }
                )
        return options

    def save_model(
        self,
        request: HttpRequest,
        obj: Lead,
        form: object,
        change: bool,
    ) -> None:
        """Auto-fill assignee / processed_by from status when empty.

        Args:
            request: admin request (actor = request.user).
            obj: Lead being saved.
            form: ModelForm instance.
            change: True when editing an existing row.
        """
        prev_status = ""
        prev_assignee_id: int | None = None
        prev_verified = False
        if change and obj.pk:
            prev = Lead.objects.filter(pk=obj.pk).values("status", "assignee_id", "contact_verified").first()
            if prev is not None:
                prev_status = str(prev.get("status") or "")
                prev_assignee_id = prev.get("assignee_id")
                prev_verified = bool(prev.get("contact_verified"))
        if not change or ("client" in (getattr(form, "changed_data", None) or []) and obj.client_id):
            obj.contact_verified = True
        apply_lead_manager_on_save(obj, actor=request.user)
        super().save_model(request, obj, form, change)
        if change and obj.contact_verified and not prev_verified:
            # Manager marked the contact proven: card gets its inbound trail.
            from crm.services import record_lead_inbound

            record_lead_inbound(obj)
        if not change:
            return
        status_changed = prev_status != obj.status
        assignee_changed = prev_assignee_id != obj.assignee_id
        if not (status_changed or assignee_changed):
            return
        from django.db import transaction

        lead_id = obj.pk
        status_label = obj.get_status_display()
        actor_name = (getattr(request.user, "first_name", "") or "").strip() or str(
            request.user,
        )

        def _crm_tg() -> None:
            from accounts.tasks import notify_superuser_vk_crm

            bits: list[str] = [f"Заявка #{lead_id}"]
            if status_changed:
                bits.append(f"статус → {status_label}")
            if assignee_changed:
                bits.append("сменён ответственный")
            bits.append(f"({actor_name})")
            notify_superuser_vk_crm.delay(
                "Изменение заявки",
                "; ".join(bits),
                f"/admin/leads/lead/{lead_id}/change/",
            )

        transaction.on_commit(_crm_tg)
        if prev_assignee_id is None and obj.assignee_id is not None:
            from leads.services import _enqueue_lead_taken_notice

            transaction.on_commit(lambda: _enqueue_lead_taken_notice(lead_id))

    @admin.action(description="Взять в работу (назначить на меня)", permissions=("change",))
    def action_take_in_work(
        self,
        request: HttpRequest,
        queryset: QuerySet[Lead],
    ) -> None:
        """Assign selected leads to the current manager.

        Args:
            request: admin request.
            queryset: selected Lead rows.
        """
        count = 0
        skipped = 0
        for lead in queryset:
            _lead, taken = take_lead_in_work(lead, request.user)
            if taken:
                count += 1
            else:
                skipped += 1
        if skipped:
            self.message_user(
                request,
                f"Взято в работу: {count}. Пропущено (уже у другого): {skipped}",
                messages.WARNING if count == 0 else messages.SUCCESS,
            )
        else:
            self.message_user(
                request,
                f"Взято в работу: {count}",
                messages.SUCCESS,
            )

    @admin.action(description="Отметить обработанными (я завершил)", permissions=("change",))
    def action_mark_done(
        self,
        request: HttpRequest,
        queryset: QuerySet[Lead],
    ) -> None:
        """Mark selected leads done and stamp processed_by.

        Args:
            request: admin request.
            queryset: selected Lead rows.
        """
        now = timezone.now()
        count = 0
        already = 0
        for lead in queryset:
            if lead.status == Lead.LeadStatus.DONE:
                already += 1
                continue
            lead.status = Lead.LeadStatus.DONE
            apply_lead_manager_on_save(lead, actor=request.user)
            if lead.processed_at is None:
                lead.processed_at = now
            lead.save()
            log_manager_activity(
                lead,
                author=request.user,
                subject=f"Завершена: {request.user.get_username()}",
                body="Статус → Завершена",
            )
            count += 1
        self.message_user(
            request,
            f"Завершено: {count}" + (f". Уже были завершены: {already}" if already else ""),
            messages.SUCCESS,
        )

    @admin.action(description="Отметить нить КП завершённой", permissions=("change",))
    def action_mark_thread_done(
        self,
        request: HttpRequest,
        queryset: QuerySet[Lead],
    ) -> None:
        """Mark each selected lead's RFQ soft-bundle as done."""
        total = 0
        seen_roots: set[int] = set()
        for lead in queryset:
            root_id = lead.rfq_bundle_root_id or lead.pk
            if root_id in seen_roots:
                continue
            seen_roots.add(root_id)
            total += mark_rfq_bundle_done(lead, actor=request.user)
        self.message_user(
            request,
            f"Завершено в нитях: {total}",
            messages.SUCCESS,
        )

    def changelist_view(
        self,
        request: HttpRequest,
        extra_context: dict | None = None,
    ) -> HttpResponse:
        """Add stats link and wall/kanban view toggle to the leads list.

        ``view`` and ``lead_sort`` are not model lookups — strip them before
        ChangeList runs, and remember the choice in the session so pagination
        and filters keep wall/kanban mode and sort mode.

        Args:
            request: admin request.
            extra_context: optional template context.

        Returns:
            Changelist response.
        """
        extra = dict(extra_context or {})
        extra["hoocon_leads_stats_url"] = reverse("admin:leads_lead_stats")

        original = request.GET.copy()
        raw_view = (original.get("view") or "").strip().lower()
        if raw_view in {"wall", "kanban", "rows"}:
            view = raw_view
            request.session["hoocon_lead_view"] = view
        else:
            view = (request.session.get("hoocon_lead_view") or "wall").strip().lower()
            if view not in {"wall", "kanban", "rows"}:
                view = "wall"

        raw_sort = (original.get("lead_sort") or "").strip().lower()
        if raw_sort in {"date", "status"}:
            request.session["hoocon_lead_sort"] = raw_sort
        elif "lead_sort" in original:
            request.session.pop("hoocon_lead_sort", None)
            raw_sort = ""
        else:
            raw_sort = (request.session.get("hoocon_lead_sort") or "").strip().lower()
        if raw_sort not in {"date", "status", ""}:
            request.session.pop("hoocon_lead_sort", None)
            raw_sort = ""
        request.hoocon_lead_sort = raw_sort  # type: ignore[attr-defined]

        filter_params = original.copy()
        filter_params.pop("view", None)
        filter_params.pop("lead_sort", None)
        sort_params = filter_params.copy()
        if raw_sort:
            sort_params["lead_sort"] = raw_sort
        wall_params = sort_params.copy()
        wall_params["view"] = "wall"
        kanban_params = sort_params.copy()
        kanban_params["view"] = "kanban"
        rows_params = sort_params.copy()
        rows_params["view"] = "rows"
        extra["hoocon_lead_view"] = view
        extra["hoocon_lead_view_wall_url"] = f"?{wall_params.urlencode()}"
        extra["hoocon_lead_view_kanban_url"] = f"?{kanban_params.urlencode()}"
        extra["hoocon_lead_view_rows_url"] = f"?{rows_params.urlencode()}"
        extra["hoocon_lead_sort_options"] = self._lead_changelist_sort_options(
            request,
            sort_params,
        )

        # ChangeList rejects unknown GET keys (redirects with ?e=1).
        request.GET = filter_params  # type: ignore[assignment]
        extra["hoocon_tabs"] = self._list_tabs(request, filter_params)
        return super().changelist_view(request, extra_context=extra)

    def _list_tabs(self, request: HttpRequest, params: Any) -> list[Any]:
        """«Новые / Мои в работе / Завершённые» above the list."""
        from crm.list_tabs import TabSpec, build_list_tabs

        me = str(request.user.pk)
        specs = [
            TabSpec("Все", rows=None, hint="Все заявки, которые вы видите"),
            TabSpec(
                "Новые",
                {"status__exact": "new"},
                Q(status=Lead.LeadStatus.NEW),
                "Ждут, пока кто-то возьмёт в работу",
            ),
            TabSpec(
                "Мои в работе",
                {"status__exact": "in_progress", "assignee__id__exact": me},
                Q(status=Lead.LeadStatus.IN_PROGRESS, assignee_id=request.user.pk),
                "Вы взяли, но ещё не закрыли",
            ),
            TabSpec(
                "Завершённые",
                {"status__exact": "done"},
                Q(status=Lead.LeadStatus.DONE),
                "Закрыты результатом или вручную",
            ),
        ]
        return build_list_tabs(params, self.get_queryset(request), specs)

    def get_urls(self) -> list:
        """Add sticker poll + processing stats endpoints.

        Returns:
            Custom URLs before default ModelAdmin URLs.
        """
        custom = [
            path(
                "new-count/",
                self.admin_site.admin_view(self.new_leads_count_view),
                name="leads_lead_new_count",
            ),
            path(
                "stats/",
                self.admin_site.admin_view(self.stats_view),
                name="leads_lead_stats",
            ),
            path(
                "<int:object_id>/assign-me/",
                self.admin_site.admin_view(self.assign_me_view),
                name="leads_lead_assign_me",
            ),
            path(
                "<int:object_id>/set-status/",
                self.admin_site.admin_view(self.set_status_view),
                name="leads_lead_set_status",
            ),
            path(
                "<path:object_id>/compose-reply/",
                self.admin_site.admin_view(self.compose_reply_view),
                name="leads_lead_compose_reply",
            ),
            path(
                "<path:object_id>/create-quote/",
                self.admin_site.admin_view(self.create_quote_view),
                name="leads_lead_create_quote",
            ),
        ]
        return custom + super().get_urls()

    def assign_me_view(self, request: HttpRequest, object_id: int) -> HttpResponse:
        """Page from the signed sales-letter link: call, or take a lead that has no owner.

        GET does not assign. Mail scanners follow links, so the claim is a POST
        by a logged-in manager, same as «Взять» on the dashboard.

        A colleague whose card scope is closed may open this status page only
        with the signed sales-link token after another manager took the lead.
        The page then names the owner but hides client contacts and the card link.
        """
        if not self.has_change_permission(request):
            raise PermissionDenied
        lead = get_object_or_404(Lead.objects.select_related("assignee"), pk=object_id)
        visible = lead_visible_to_manager(lead, request.user)
        taken_by_other = bool(lead.assignee_id and lead.assignee_id != request.user.pk)
        raw_token = (request.GET.get("t") or "").strip()
        has_valid_token = valid_lead_take_token(lead.pk, raw_token)
        if not visible and not (taken_by_other and has_valid_token):
            raise PermissionDenied
        status_url = reverse("admin:leads_lead_assign_me", args=[lead.pk])
        if has_valid_token:
            status_url = f"{status_url}?{urlencode({'t': raw_token}, safe=':')}"
        if request.method == "POST":
            if not visible:
                return HttpResponseRedirect(status_url)
            lead, taken = take_lead_in_work(lead, request.user)
            if not taken:
                return HttpResponseRedirect(status_url)
            messages.success(request, "Вы взяли заявку.")
            return HttpResponseRedirect(reverse("admin:leads_lead_change", args=[lead.pk]))
        elif request.method != "GET":
            return HttpResponseNotAllowed(["GET", "POST"])
        owner = manager_display_name(lead.assignee) if taken_by_other else ""
        phone = (lead.phone or "").strip() if visible else ""
        digits = "".join(ch for ch in phone if ch.isdigit() or ch == "+")
        context = {
            **self.admin_site.each_context(request),
            "title": f"Заявка #{lead.pk}",
            "lead_pk": lead.pk,
            "lead_name": lead.name if visible else "",
            "lead_company": lead.company if visible else "",
            "lead_phone": phone,
            "can_open": visible,
            "is_done": lead.status == Lead.LeadStatus.DONE,
            "owner": owner,
            "mine": lead.assignee_id == request.user.pk,
            "call_href": f"tel:{digits}" if digits else "",
            "open_url": reverse("admin:leads_lead_change", args=[lead.pk]) if visible else "",
        }
        return render(request, "admin/leads/lead/assign_me.html", context)

    def set_status_view(self, request: HttpRequest, object_id: int) -> JsonResponse:
        """JSON status update for kanban drag-and-drop.

        POST body: ``{"status": "new"|"in_progress"|"done"}``.

        Args:
            request: authenticated staff request (admin_view + CSRF).
            object_id: Lead primary key.

        Returns:
            ``{"ok": true, "status": "..."}`` or an error payload.
        """
        if request.method != "POST":
            return JsonResponse({"ok": False, "error": "method_not_allowed"}, status=405)
        if not request.user.has_perm("leads.change_lead"):
            raise PermissionDenied

        try:
            payload = json.loads(request.body.decode() or "{}")
        except json.JSONDecodeError:
            return JsonResponse({"ok": False, "error": "invalid_json"}, status=400)
        if not isinstance(payload, dict):
            return JsonResponse({"ok": False, "error": "invalid_json"}, status=400)

        status = str(payload.get("status") or "").strip()
        scoped = scope_leads_for_manager(Lead.objects.all(), request.user)
        lead = get_object_or_404(scoped, pk=object_id)
        prev_status = lead.status
        prev_assignee_id = lead.assignee_id

        updated, error = set_lead_status(lead, status=status, actor=request.user)
        if error == "invalid_status":
            return JsonResponse({"ok": False, "error": error}, status=400)
        if error == "conflict":
            return JsonResponse(
                {"ok": False, "error": error, "status": updated.status},
                status=409,
            )

        status_changed = prev_status != updated.status
        assignee_changed = prev_assignee_id != updated.assignee_id
        if status_changed or assignee_changed:
            from django.db import transaction

            lead_id = updated.pk
            status_label = updated.get_status_display()
            actor_name = (getattr(request.user, "first_name", "") or "").strip() or str(
                request.user,
            )

            def _crm_tg() -> None:
                from accounts.tasks import notify_superuser_vk_crm

                bits: list[str] = [f"Заявка #{lead_id}"]
                if status_changed:
                    bits.append(f"статус → {status_label}")
                if assignee_changed:
                    bits.append("сменён ответственный")
                bits.append(f"({actor_name})")
                notify_superuser_vk_crm.delay(
                    "Изменение заявки",
                    "; ".join(bits),
                    f"/admin/leads/lead/{lead_id}/change/",
                )

            transaction.on_commit(_crm_tg)

        return JsonResponse({"ok": True, "status": updated.status})

    def new_leads_count_view(self, request: HttpRequest) -> JsonResponse:
        """Return ``{"count": N}`` for staff sticker refresh.

        Args:
            request: authenticated staff request (enforced by admin_view).

        Returns:
            JSON with unread new-lead count (scoped for managers).
        """
        if not request.user.has_perm("leads.view_lead"):
            raise PermissionDenied
        return JsonResponse({"count": count_new_leads(user=request.user)})

    def stats_view(self, request: HttpRequest) -> HttpResponse:
        """Processing statistics for admins / managers.

        Query ``?days=7|30|0`` — period for done_in_period (0 = all time).
        Non-superuser managers see only their scoped lead set.

        Args:
            request: authenticated staff request.

        Returns:
            Rendered stats page.
        """
        if not request.user.has_perm("leads.view_lead"):
            raise PermissionDenied
        raw_days = request.GET.get("days", "30")
        try:
            days = int(raw_days)
        except (TypeError, ValueError):
            days = 30
        since = None if days <= 0 else timezone.now() - timedelta(days=days)
        scoped = scope_leads_for_manager(Lead.objects.all(), request.user)
        stats = build_lead_processing_stats(since=since, queryset=scoped)
        context = {
            **self.admin_site.each_context(request),
            "title": "Статистика заявок",
            "stats": stats,
            "days": days,
            "opts": self.model._meta,
            "changelist_url": reverse("admin:leads_lead_changelist"),
        }
        return render(request, "admin/leads/stats.html", context)


@admin.register(CompanyManagerRule)
class CompanyManagerRuleAdmin(ModelAdmin):
    """Pinned company → manager rules, listed under each manager.

    The queue switch is one per manager (``ManagerQueueMode``), drawn once
    above that manager's companies. A company row only names the company.
    """

    change_list_template = "admin/leads/companymanagerrule/change_list.html"
    list_display = ("company_label",)
    list_display_links = ("company_label",)
    list_filter = ("is_active", "assignee")
    search_fields = ("company_label", "company_key", "assignee__username", "assignee__email", "assignee__first_name")
    readonly_fields = ("company_key", "created_at", "updated_at")
    fields = (
        "company_label",
        "company_key",
        "assignee",
        "is_active",
        "comment",
        "created_at",
        "updated_at",
    )

    list_per_page = 500

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Companies are pinned from the company card, not by a second card here."""
        return False

    def changelist_view(
        self,
        request: HttpRequest,
        extra_context: dict[str, Any] | None = None,
    ) -> HttpResponse:
        """Group pins by the company card's assignee before the page is built.

        Someone who cannot open the list does not get to rewrite the rows.
        """
        if self.has_view_permission(request):
            from leads.services import align_pinned_rules_to_company_assignee

            align_pinned_rules_to_company_assignee()
        return super().changelist_view(request, extra_context)

    def change_view(
        self,
        request: HttpRequest,
        object_id: str,
        form_url: str = "",
        extra_context: dict[str, Any] | None = None,
    ) -> HttpResponse:
        """Open the company card when this row belongs to exactly one.

        ``Company.company_key`` is unique. A second match is not guessed at,
        and the redirect waits until the person may see this row.
        """
        if not self.has_view_or_change_permission(request):
            return super().change_view(request, object_id, form_url, extra_context)
        from crm.models import Company

        rule = self.get_object(request, object_id)
        if rule is not None:
            matches = list(Company.objects.filter(company_key=rule.company_key).only("pk")[:2])
            if len(matches) == 1:
                return HttpResponseRedirect(reverse("admin:crm_company_change", args=[matches[0].pk]))
        return super().change_view(request, object_id, form_url, extra_context)

    def get_queryset(self, request: HttpRequest) -> QuerySet[CompanyManagerRule]:
        """Load the manager, their queue switch, and whether rotation includes them."""
        from accounts.roles import GROUP_MANAGER

        in_rotation = (
            get_user_model()
            .objects.filter(
                pk=OuterRef("assignee_id"),
                is_active=True,
                is_staff=True,
                groups__name=GROUP_MANAGER,
            )
            .values("pk")
        )
        return (
            super()
            .get_queryset(request)
            .select_related("assignee", "assignee__lead_queue_mode")
            .annotate(assignee_in_rotation=Exists(in_rotation))
        )

    def get_changelist(self, request: HttpRequest, **kwargs: Any) -> type:
        """Keep each manager's companies together. Column sort would split the groups."""
        base = super().get_changelist(request, **kwargs)

        class GroupedByManager(base):  # type: ignore[valid-type,misc]
            def get_ordering(self, request: HttpRequest, queryset: QuerySet[Any]) -> list[str]:
                return ["assignee__first_name", "assignee__email", "company_label", "pk"]

        return GroupedByManager

    def get_urls(self) -> list[Any]:
        """POST target for the one queue switch in a manager's group header."""
        custom = [
            path(
                "queue-mode/",
                self.admin_site.admin_view(self.queue_mode_view),
                name="leads_companymanagerrule_queue_mode",
            ),
        ]
        return custom + super().get_urls()

    def queue_mode_view(self, request: HttpRequest) -> HttpResponse:
        """Save «только закреплённые» for one manager, not for one company."""
        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])
        if not self.has_change_permission(request):
            raise PermissionDenied
        raw_id = str(request.POST.get("assignee") or "").strip()
        if not raw_id.isdigit():
            raise PermissionDenied
        from accounts.roles import GROUP_MANAGER

        assignee = (
            get_user_model()
            .objects.filter(
                pk=int(raw_id),
                is_active=True,
                is_staff=True,
                groups__name=GROUP_MANAGER,
            )
            .first()
        )
        if assignee is None:
            raise PermissionDenied
        ManagerQueueMode.objects.update_or_create(
            assignee=assignee,
            defaults={"pinned_only": request.POST.get("pinned_only") == "1"},
        )
        return HttpResponseRedirect(reverse("admin:leads_companymanagerrule_changelist"))

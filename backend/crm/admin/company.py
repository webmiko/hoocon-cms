"""Company admin with member inline."""

from __future__ import annotations

from typing import Any

from django import forms
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.db.models import Q, QuerySet
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.urls import path, reverse
from django.utils.translation import gettext_lazy as _
from unfold.admin import ModelAdmin, TabularInline

from accounts.roles import staff_sees_all_leads
from config.admin_mixins import OpenChangeLinkMixin
from config.admin_toggle import HooconToggleInput, LabeledToggleMixin
from crm.admin.filters import ManagerFilter, WorkQueueFilter
from crm.admin.handover import CompanyHandoverMixin
from crm.admin.inline_extra import OneBlankInlineRowMixin
from crm.admin.list_view import remember_list_view
from crm.admin.work_label_form import WorkLabelAssignableFormMixin
from crm.models import Client, Company, CompanyBranch, CompanyMember, PlannedTouch
from crm.phone_widget import MultiPhoneWidget


def _manager_may_add_to_company(user: Any, company: Company | None) -> bool:
    """Contacts and planned calls are added on a free company or on one's own.

    Reading another manager's rows is already hidden by the queryset. This
    stops a new row on a company that already has an owner.
    """
    if company is None or company.pk is None:
        return True
    if staff_sees_all_leads(user):
        return True
    return company.assignee_id in (None, getattr(user, "pk", None))


class CompanyClientInline(OneBlankInlineRowMixin, TabularInline):
    """People of this company. The contact card opens from the row link."""

    model = Client
    fk_name = "company_ref"
    fields = ("name", "email", "phone", "branch", "assignee")
    autocomplete_fields = ("assignee",)
    show_change_link = True
    can_delete = False
    verbose_name = "человек"
    verbose_name_plural = "Люди"
    template_before = "admin/crm/company/inline_help_clients.html"

    def get_queryset(self, request: HttpRequest) -> QuerySet[Client]:
        """A manager edits only the contacts already on their own list."""
        from crm.services import scope_clients_for_manager

        return scope_clients_for_manager(super().get_queryset(request), request.user).select_related("branch")

    def formfield_for_foreignkey(self, db_field: Any, request: HttpRequest, **kwargs: Any) -> Any:
        """A person on this card may be attached only to a branch of this firm."""
        if db_field.name == "branch":
            kwargs["queryset"] = _branches_for_request(request)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def has_add_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        """No new contact on a company that already belongs to someone else."""
        if not super().has_add_permission(request, obj):
            return False
        return _manager_may_add_to_company(request.user, obj)


class CompanyBranchInline(OneBlankInlineRowMixin, TabularInline):
    """Legal units of this firm. Each branch keeps its own INN and address."""

    model = CompanyBranch
    fk_name = "company"
    fields = ("name", "inn", "legal_address", "city", "phone", "email")
    verbose_name = "филиал"
    verbose_name_plural = "Филиалы"
    template_before = "admin/crm/company/inline_help_branches.html"

    def has_add_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        """No new branch on a company that already belongs to someone else."""
        if not super().has_add_permission(request, obj):
            return False
        return _manager_may_add_to_company(request.user, obj)

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        """A colleague's firm is already hidden; its branches stay read-only too."""
        if not super().has_change_permission(request, obj):
            return False
        return _manager_may_add_to_company(request.user, obj)

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        """Deleting a branch is the same write as editing the firm."""
        if not super().has_delete_permission(request, obj):
            return False
        return _manager_may_add_to_company(request.user, obj)


def _branches_for_request(request: HttpRequest) -> QuerySet[CompanyBranch]:
    """Branches of the company card currently open in Admin."""
    match = getattr(request, "resolver_match", None)
    object_id = (getattr(match, "kwargs", None) or {}).get("object_id")
    if not object_id:
        return CompanyBranch.objects.none()
    return CompanyBranch.objects.filter(company_id=object_id)


class CompanyCallInline(OneBlankInlineRowMixin, TabularInline):
    """Planned calls live on the company, not in a separate daily section."""

    model = PlannedTouch
    fk_name = "company"
    fields = ("starts_at", "status", "assignee", "title")
    autocomplete_fields = ("assignee",)
    show_change_link = True
    verbose_name = "плановый звонок"
    verbose_name_plural = "плановые звонки"
    template_before = "admin/crm/company/inline_help_calls.html"

    def get_queryset(self, request: HttpRequest) -> QuerySet[PlannedTouch]:
        """Another manager's calls are not on this card and are not saved from it."""
        from crm.services import scope_planned_touches_for_manager

        return scope_planned_touches_for_manager(super().get_queryset(request), request.user)

    def has_add_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        """No new planned call on a company that already belongs to someone else."""
        if not super().has_add_permission(request, obj):
            return False
        return _manager_may_add_to_company(request.user, obj)


class CompanyMemberInline(LabeledToggleMixin, OneBlankInlineRowMixin, TabularInline):
    """Members of a company card (CRM-x)."""

    model = CompanyMember
    toggle_labels = {"is_confirmed": ("Не подтверждён", "Подтверждён")}
    fields = ("client", "account", "role", "is_confirmed")
    autocomplete_fields = ("client",)
    verbose_name = "сотрудник компании"
    verbose_name_plural = "Сотрудники компании (кабинет)"
    template_before = "admin/crm/company/inline_help_members.html"

    def get_queryset(self, request: HttpRequest) -> QuerySet[CompanyMember]:
        """Hide members whose contact card the manager cannot open."""
        from crm.services import scope_clients_for_manager

        qs = super().get_queryset(request)
        scoped = scope_clients_for_manager(Client.objects.all(), request.user)
        return qs.filter(Q(client_id__isnull=True) | Q(client_id__in=scoped.values("pk")))

    def formfield_for_foreignkey(self, db_field: Any, request: HttpRequest, **kwargs: Any) -> Any:
        """A posted client pk must be one this manager may already see."""
        if db_field.name == "client":
            from crm.services import scope_clients_for_manager

            kwargs["queryset"] = scope_clients_for_manager(Client.objects.all(), request.user)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def has_add_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        """No new cabinet member on a company that already belongs to someone else."""
        if not super().has_add_permission(request, obj):
            return False
        return _manager_may_add_to_company(request.user, obj)

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        """Confirmation of a member on someone else's company is not this manager's write."""
        if not super().has_change_permission(request, obj):
            return False
        return _manager_may_add_to_company(request.user, obj)


_INTAKE_INLINE_FIELDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("branches", ("name", "inn", "legal_address", "city", "phone", "email")),
    ("clients", ("name", "email", "phone", "branch", "assignee")),
    ("planned_touches", ("starts_at", "starts_at_0", "starts_at_1", "assignee", "title")),
    ("members", ("client", "account")),
)


def _has_filled_inline_rows(data: Any) -> bool:
    """Any inline row with real content. Rows holding only widget defaults do not count."""
    for prefix, fields in _INTAKE_INLINE_FIELDS:
        try:
            total = int(data.get(f"{prefix}-TOTAL_FORMS") or 0)
        except (TypeError, ValueError):
            continue
        for index in range(min(total, 200)):
            for field_name in fields:
                if str(data.get(f"{prefix}-{index}-{field_name}") or "").strip():
                    return True
    return False


class CompanyAdminForm(forms.ModelForm):
    """Phone is one input per number. The column still stores them together."""

    pin_for_leads = forms.BooleanField(
        required=False,
        label="В списке закреплённых",
        help_text=(
            "Заявки с этим названием пойдут ответственному. "
            "Отдельная карточка в разделе «Закреплённые компании» не создаётся."
        ),
        widget=HooconToggleInput(labels=("Не в списке", "Закреплена")),
    )

    class Meta:
        model = Company
        fields = "__all__"
        widgets = {"phone": MultiPhoneWidget()}

    intake_decision = forms.ChoiceField(
        label="Похожая компания",
        required=False,
        choices=(
            ("", "Выберите"),
            ("separate", "Отдельная компания"),
            ("branch", "Филиал найденной компании"),
        ),
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.viewer = kwargs.pop("viewer", None)
        super().__init__(*args, **kwargs)
        company = self.instance
        if company.pk:
            self.fields.pop("intake_decision", None)
            from leads.models import CompanyManagerRule

            key = company.company_key
            already = bool(key) and CompanyManagerRule.objects.filter(company_key=key).exists()
            self.fields["pin_for_leads"].initial = already

    def clean(self) -> dict[str, Any]:
        cleaned = super().clean()
        if cleaned is None:
            return {}
        if cleaned.get("pin_for_leads") and not cleaned.get("assignee"):
            self.add_error("pin_for_leads", "Сначала выберите ответственного — без него компанию не за кем закрепить.")
        if self.instance.pk:
            return cleaned
        from crm.forms import validate_company_intake_form

        validate_company_intake_form(
            self,
            name_field="name",
            name=str(cleaned.get("name") or ""),
            inn=str(cleaned.get("inn") or ""),
            phone=str(cleaned.get("phone") or ""),
            email=str(cleaned.get("email") or ""),
            viewer=self.viewer,
        )
        if cleaned.get("intake_decision") == "branch" and not self.errors and _has_filled_inline_rows(self.data):
            self.add_error(
                "intake_decision",
                "При добавлении как филиал оставьте таблицы ниже пустыми — "
                "людей и звонки добавьте после сохранения на карточке компании.",
            )
        return cleaned


@admin.register(Company)
class CompanyAdmin(CompanyHandoverMixin, WorkLabelAssignableFormMixin, OpenChangeLinkMixin, ModelAdmin):
    """Карточка юрлица: реквизиты + члены (целевая схема CRM-x)."""

    form = CompanyAdminForm
    list_before_template = "admin/includes/hoocon_page_memo.html"
    # Outside the company <form>: the panel has its own forms, and a nested
    # <form> is dropped by the browser, so its buttons would save the card.
    change_form_outer_before_template = "admin/crm/company/card_panel.html"

    list_display = (
        "name",
        "clients_count",
        "city",
        "relevance",
        "work_label_list",
        "next_contact_at",
        "assignee",
    )
    list_display_links = ("name",)
    list_filter = (ManagerFilter, "relevance", "region", "niche", WorkQueueFilter, "work_labels")
    search_fields = (
        "name",
        "inn",
        "city",
        "phone",
        "email",
        "website",
        "contact_name",
        "clients__name",
        "clients__email",
        "clients__phone",
        "clients__phone_digits",
        "branches__name",
        "branches__inn",
        "branches__city",
    )
    autocomplete_fields = ("assignee",)
    filter_horizontal = ()
    readonly_fields = ("company_key", "created_at", "updated_at")
    inlines = (CompanyBranchInline, CompanyClientInline, CompanyCallInline, CompanyMemberInline)
    actions = ("merge_companies_action", "assign_to_me")
    fieldsets = (
        (
            "С кем работаем",
            {
                "fields": (
                    "name",
                    "assignee",
                    "next_contact_at",
                    "niche",
                    "relevance",
                    "work_labels",
                    "pin_for_leads",
                    "comment",
                ),
                "description": (
                    "Одна карточка — одна фирма. Сначала кто ведёт и когда связаться. "
                    "Человека с письмами и КП открывайте в таблице «Люди» ниже."
                ),
            },
        ),
        (
            "Как связаться",
            {
                "fields": ("contact_name", "phone", "email", "website", "city", "region"),
                "description": ("Общий телефон и почта фирмы. Письмо конкретному человеку — из его строки в «Людях»."),
            },
        ),
        (
            "Реквизиты",
            {
                "fields": ("inn", "legal_address"),
                "classes": ("collapse",),
                "description": "ИНН и юридический адрес головной фирмы. У филиала свои реквизиты в таблице «Филиалы».",
            },
        ),
        (
            "Служебное",
            {"fields": ("company_key", "created_at", "updated_at"), "classes": ("collapse",)},
        ),
    )

    def change_view(
        self,
        request: HttpRequest,
        object_id: str,
        form_url: str = "",
        extra_context: dict[str, Any] | None = None,
    ) -> HttpResponse:
        """Put the action bar and the shared history above the form."""
        from crm.company_card import build_company_card

        extra = dict(extra_context or {})
        company = self.get_object(request, object_id)
        if company is not None and self.has_view_permission(request, company):
            extra["company_card"] = build_company_card(company, request.user)
        return super().change_view(request, object_id, form_url, extra_context=extra)

    def get_urls(self) -> list[Any]:
        """Mount the manager handover screen under /admin/crm/company/handover/."""
        custom = [
            path(
                "handover/",
                self.admin_site.admin_view(self.handover_view),
                name="crm_company_handover",
            ),
        ]
        return custom + super().get_urls()

    def changelist_view(
        self,
        request: HttpRequest,
        extra_context: dict[str, Any] | None = None,
    ) -> HttpResponse:
        """Link to client Excel import, export, and manager handover."""
        from crm.handover import can_handover_manager

        extra = dict(extra_context or {})
        client_admin = self.admin_site._registry[Client]
        if client_admin.has_add_permission(request):
            extra["client_import_url"] = reverse("admin:crm_client_import_clients")
        if client_admin.has_view_permission(request):
            extra["client_export_url"] = reverse("admin:crm_client_export_clients")
            extra["client_people_url"] = reverse("admin:crm_client_changelist")
        if request.user.has_perm("crm.view_managerhandover") and can_handover_manager(request.user):
            extra["manager_handover_url"] = reverse("admin:crm_company_handover")
        extra.update(remember_list_view(request, "company"))
        extra["hoocon_tabs"] = self._list_tabs(request)
        return super().changelist_view(request, extra_context=extra)

    def _list_tabs(self, request: HttpRequest) -> list[Any]:
        """«Мои / Звонок сегодня / Пора вернуться / Свободные» above the list."""
        from datetime import datetime, time, timedelta

        from django.utils import timezone

        from crm.list_tabs import TabSpec, build_list_tabs

        now = timezone.now()
        start = timezone.make_aware(datetime.combine(timezone.localdate(), time.min))
        specs = [
            TabSpec("Все", hint="Все клиенты, которых вы видите"),
            TabSpec(
                "Мои",
                {"manager": str(request.user.pk)},
                Q(assignee_id=request.user.pk),
                "Клиенты, которых ведёте вы",
            ),
            TabSpec(
                "Звонок сегодня",
                {"work_queue": "today"},
                Q(next_contact_at__gte=start, next_contact_at__lt=start + timedelta(days=1)),
                "Дата «следующий шаг» — сегодня",
            ),
            TabSpec(
                "Пора вернуться",
                {"work_queue": "overdue"},
                Q(next_contact_at__isnull=False, next_contact_at__lt=now),
                "Дата «следующий шаг» уже прошла",
            ),
            TabSpec(
                "Свободные",
                {"work_queue": "unassigned"},
                Q(assignee__isnull=True),
                "Пока ни за кем не закреплены",
            ),
        ]
        return build_list_tabs(request.GET, self.get_queryset(request), specs)

    def has_merge_permission(self, request: HttpRequest) -> bool:
        """Merge deletes the source companies."""
        return self.has_change_permission(request) and self.has_delete_permission(request)

    @admin.action(description="Объединить компании (карточки перейдут на основную)", permissions=("merge",))
    def merge_companies_action(
        self,
        request: HttpRequest,
        queryset: QuerySet[Company],
    ) -> None:
        """Merge selected legal entities into the oldest row."""
        companies = list(queryset.order_by("created_at", "pk"))
        if len(companies) < 2:
            self.message_user(
                request,
                _("Выберите хотя бы две компании для объединения."),
                messages.WARNING,
            )
            return
        target = companies[0]
        sources = companies[1:]
        from crm.company import merge_companies

        moved = merge_companies(target, sources, actor=request.user)
        self.message_user(
            request,
            _("Компании объединены в «%(name)s»: карточек %(clients)s, сотрудников %(members)s.")
            % {
                "name": target.name,
                "clients": moved["clients"],
                "members": moved["members"],
            },
            messages.SUCCESS,
        )

    @admin.display(description="сотрудников", ordering="_members_count")
    def members_count(self, obj: Company) -> int:
        count = getattr(obj, "_members_count", None)
        if count is not None:
            return int(count)
        return obj.members.count()

    @admin.display(description="люди", ordering="_clients_count")
    def clients_count(self, obj: Company) -> int:
        count = getattr(obj, "_clients_count", None)
        if count is not None:
            return int(count)
        return obj.clients.count()

    def get_readonly_fields(self, request: HttpRequest, obj: Company | None = None) -> tuple[str, ...]:
        """The assignee of someone else's company is not a field a manager can post."""
        readonly = tuple(super().get_readonly_fields(request, obj))
        if obj is None or obj.pk is None or staff_sees_all_leads(request.user):
            return readonly
        if obj.assignee_id not in (None, request.user.pk):
            return (*readonly, "assignee")
        return readonly

    def get_form(self, request: HttpRequest, obj: Company | None = None, change: bool = False, **kwargs: Any) -> Any:
        """Pass the viewer so a duplicate message does not leak another manager's card."""
        from crm.forms import form_with_viewer

        return form_with_viewer(super().get_form(request, obj, change=change, **kwargs), request)

    def get_fieldsets(self, request: HttpRequest, obj: Company | None = None) -> Any:
        """On a new card, ask what to do with a look-alike company."""
        fieldsets = list(super().get_fieldsets(request, obj))
        if obj is None:
            fieldsets.append(("Проверка", {"fields": ("intake_decision",)}))
        return fieldsets

    def save_model(self, request: HttpRequest, obj: Company, form: Any, change: bool) -> None:
        """Keep the stored owner when a manager saves a company that is not theirs.

        Pinning for lead routing follows the company card. A manager does not
        retarget a company that already belongs to someone else.
        """
        from leads.services import sync_company_pin

        previous_key = ""
        owns_pin = True
        decision = form.cleaned_data.get("intake_decision") or ""
        check = getattr(form, "intake_check", None)
        if not change and decision == "branch" and check is not None and check.match is not None:
            from crm.company_match import attach_branch_from_intake, viewer_may_open

            parent = check.match.company
            if not viewer_may_open(request.user, parent):
                raise PermissionDenied
            attach_branch_from_intake(
                parent,
                name=obj.name,
                inn=obj.inn,
                legal_address=obj.legal_address,
                phone=obj.phone,
                email=obj.email,
                city=obj.city,
            )
            request._hoocon_branch_parent = parent.pk  # type: ignore[attr-defined]
            self.message_user(request, f"Филиал добавлен в компанию «{parent.name}».")
            return
        if change and obj.pk:
            stored = Company.objects.filter(pk=obj.pk).values_list("company_key", "assignee_id").first()
            if stored is not None:
                previous_key = stored[0] or ""
                if not staff_sees_all_leads(request.user) and stored[1] not in (None, request.user.pk):
                    obj.assignee_id = stored[1]
                    owns_pin = False
        super().save_model(request, obj, form, change)
        if not owns_pin:
            return
        sync_company_pin(
            obj,
            pinned=bool(form.cleaned_data.get("pin_for_leads")),
            previous_key=previous_key,
        )

    def save_formset(self, request: HttpRequest, form: Any, formset: Any, change: bool) -> None:
        """Pin inline people to the company name saved in the same POST.

        A simultaneous rename + person edit must not write the stale label
        back: the next full save would resurrect the old firm from it.
        """
        if formset.model is Client and form.instance.pk:
            for inline_form in formset.forms:
                person = inline_form.instance
                if person.pk and person.company_ref_id:
                    person.company = form.instance.name
        super().save_formset(request, form, formset, change)

    def save_related(self, request: HttpRequest, form: Any, formsets: Any, change: bool) -> None:
        """A branch choice does not create a second company, so there are no inline rows to save."""
        if getattr(request, "_hoocon_branch_parent", None):
            for formset in formsets:
                formset.new_objects = []
                formset.changed_objects = []
                formset.deleted_objects = []
            return
        super().save_related(request, form, formsets, change)

    def log_addition(self, request: HttpRequest, obj: Company, message: Any) -> None:
        """The branch was written on the existing company, not as a new card."""
        if getattr(request, "_hoocon_branch_parent", None):
            return
        super().log_addition(request, obj, message)

    def response_add(self, request: HttpRequest, obj: Company, post_url_continue: str | None = None) -> HttpResponse:
        """After a branch choice, open the company that received the branch."""
        parent_id = getattr(request, "_hoocon_branch_parent", None)
        if parent_id:
            return HttpResponseRedirect(reverse("admin:crm_company_change", args=[parent_id]))
        return super().response_add(request, obj, post_url_continue)

    def get_queryset(self, request: HttpRequest) -> QuerySet[Company]:
        """Own firms and firms with no assignee. Admin and analyst see every firm."""
        from django.db.models import Count

        from crm.services import scope_company_directory_for_manager

        return (
            scope_company_directory_for_manager(super().get_queryset(request), request.user)
            .select_related("assignee")
            .prefetch_related("work_labels")
            .annotate(
                _members_count=Count("members", distinct=True),
                _clients_count=Count("clients", distinct=True),
            )
        )

    @admin.display(description="отметки")
    def work_label_list(self, obj: Company) -> str:
        names = [label.name for label in obj.work_labels.all()]
        return ", ".join(names) if names else "—"

    @admin.action(description="Назначить меня ответственным", permissions=["change"])
    def assign_to_me(self, request: HttpRequest, queryset: QuerySet[Company]) -> None:
        """Claim a company with no manager. One that already has an owner stays theirs."""
        from leads.services import retarget_pin_to_card_owner

        mine = getattr(request.user, "pk", None)
        claimable = queryset.none()
        if mine is not None:
            claimable = queryset.filter(Q(assignee_id=None) | Q(assignee_id=mine))
        keys = list(claimable.values_list("company_key", flat=True))
        updated = claimable.update(assignee=request.user)
        for key in keys:
            retarget_pin_to_card_owner(key)
        self.message_user(request, f"Назначено компаний: {updated}.", messages.SUCCESS)

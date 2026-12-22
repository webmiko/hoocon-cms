"""Manager scope helpers and list filters shared by CRM admin classes."""

from __future__ import annotations

from typing import Any

from django.contrib import admin
from django.db.models import Q, QuerySet
from django.http import HttpRequest
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from cabinet.models import Order
from crm.models import Client, Company, CompanyBranch, Quote
from crm.services import (
    scope_clients_for_manager,
    scope_company_directory_for_manager,
    scope_orders_for_manager,
    scope_quotes_for_manager,
)
from leads.models import Lead
from leads.services import scope_leads_for_manager


class ManagerUsesTheCard:
    """Managers do not get a separate section for this list.

    Админ and аналитик still see the registry. A manager opens the same
    records from the client or company card, and today's calls from the panel.
    """

    def has_module_permission(self, request: HttpRequest) -> bool:
        user = getattr(request, "user", None)
        if user is None or not getattr(user, "is_authenticated", False):
            return False
        if user.is_superuser:
            return True
        from accounts.roles import staff_sees_all_leads

        if staff_sees_all_leads(user):
            return super().has_module_permission(request)  # type: ignore[misc]
        return False


def _scoped_lead_queryset(request: HttpRequest) -> QuerySet[Lead]:
    """Leads the current manager may attach to CRM rows."""
    return scope_leads_for_manager(Lead.objects.all(), request.user)


def _scoped_client_queryset(request: HttpRequest) -> QuerySet[Client]:
    return scope_clients_for_manager(Client.objects.all(), request.user)


def _scoped_company_queryset(request: HttpRequest) -> QuerySet[Company]:
    """Firms a manager may attach a person to: their own and still unassigned."""
    return scope_company_directory_for_manager(Company.objects.all(), request.user)


class ScopedBranchForeignKey:
    """POST of a branch pk is limited to the open person card and this manager."""

    def formfield_for_foreignkey(self, db_field: Any, request: HttpRequest, **kwargs: Any) -> Any:
        if db_field.name == "branch":
            kwargs["queryset"] = _scoped_branch_queryset(request)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)  # type: ignore[misc]


def _scoped_branch_queryset(request: HttpRequest) -> QuerySet[CompanyBranch]:
    """Branches of firms this manager may open, limited to the open person card.

    The branch already stored on the card stays a valid choice, so saving
    notes on a contact linked by automation does not wipe the branch.
    """
    companies = _scoped_company_queryset(request)
    branches = CompanyBranch.objects.filter(company__in=companies)
    match = getattr(request, "resolver_match", None)
    object_id = (getattr(match, "kwargs", None) or {}).get("object_id")
    if not object_id:
        return branches
    row = Client.objects.filter(pk=object_id).values_list("company_ref_id", "branch_id").first()
    if row is None:
        return branches.none()
    company_id, current_branch_id = row
    if not company_id:
        return branches.none()
    scoped = branches.filter(company_id=company_id)
    if current_branch_id:
        return CompanyBranch.objects.filter(Q(pk__in=scoped.values("pk")) | Q(pk=current_branch_id))
    return scoped


def _scoped_quote_queryset(request: HttpRequest) -> QuerySet[Quote]:
    return scope_quotes_for_manager(Quote.objects.all(), request.user)


def _scoped_order_queryset(request: HttpRequest) -> QuerySet[Order]:
    return scope_orders_for_manager(Order.objects.all(), request.user)


_CLIENT_AND_LEAD = {"client": _scoped_client_queryset, "lead": _scoped_lead_queryset}


class OverdueNextContactFilter(admin.SimpleListFilter):
    """Clients whose next-contact reminder is in the past."""

    title = _("следующий контакт")
    parameter_name = "next_contact_overdue"

    def lookups(self, request: HttpRequest, model_admin: Any) -> list[tuple[str, str]]:
        """Single overdue option."""
        del request, model_admin
        return [("yes", "Просрочен")]

    def queryset(self, request: HttpRequest, queryset: QuerySet[Client]) -> QuerySet[Client]:
        """Keep cards with next_contact_at in the past."""
        del request
        if self.value() != "yes":
            return queryset
        return queryset.filter(
            next_contact_at__isnull=False,
            next_contact_at__lt=timezone.now(),
        )

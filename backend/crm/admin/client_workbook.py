"""Excel import and export views for the client changelist."""

from __future__ import annotations

import uuid
from typing import Any

from django.contrib import messages
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone

from crm.client_import import (
    ClientImportError,
    build_client_template_xlsx,
    export_clients_xlsx,
    import_clients_xlsx,
    preview_client_import,
)
from crm.forms import ClientCardsUploadForm


def _import_cache_key(user_id: int | None, token: str) -> str:
    return f"crm-client-import:{user_id or 0}:{token}"


def _bytes(raw: bytes) -> Any:
    from io import BytesIO

    return BytesIO(raw)


class ClientWorkbookMixin:
    """Upload and download the client workbook from the client admin."""

    def export_clients_view(self: Any, request: HttpRequest) -> HttpResponse:
        """Download the cards this user can see, in the import column layout."""
        if not self.has_view_permission(request):
            raise PermissionDenied
        payload = export_clients_xlsx(self.get_queryset(request))
        filename = f"klienty-{timezone.localdate().isoformat()}.xlsx"
        response = HttpResponse(
            payload,
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response

    def import_clients_template_view(self: Any, request: HttpRequest) -> HttpResponse:
        """Download the client-card workbook (data sheet + ignored example)."""
        if not self.has_add_permission(request):
            raise PermissionDenied
        response = HttpResponse(
            build_client_template_xlsx(),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        response["Content-Disposition"] = 'attachment; filename="klienty-shablon.xlsx"'
        return response

    def import_clients_view(self: Any, request: HttpRequest) -> HttpResponse:
        """Upload .xlsx and create client cards plus company requisites."""
        if not self.has_add_permission(request):
            raise PermissionDenied
        changelist_url = reverse("admin:crm_client_changelist")
        template_url = reverse("admin:crm_client_import_clients_template")
        questions: list[dict[str, str]] = []
        token = ""
        if request.method == "POST" and request.POST.get("import_token"):
            token = str(request.POST.get("import_token") or "")
            payload = cache.get(_import_cache_key(request.user.pk, token))
            if not payload:
                self.message_user(request, "Файл больше не хранится. Загрузите его ещё раз.", messages.ERROR)
                return HttpResponseRedirect(reverse("admin:crm_client_import_clients"))
            cache.delete(_import_cache_key(request.user.pk, token))
            decisions = {
                key.removeprefix("decision_"): str(value)
                for key, value in request.POST.items()
                if key.startswith("decision_") and value in {"separate", "branch", "skip"}
            }
            return self._finish_client_import(request, payload, decisions, changelist_url)
        if request.method == "POST":
            form = ClientCardsUploadForm(request.POST, request.FILES)
            if form.is_valid():
                uploaded = form.cleaned_data["file"]
                raw = uploaded.read()
                try:
                    questions = preview_client_import(_bytes(raw), viewer=request.user)
                except ClientImportError as exc:
                    self.message_user(request, str(exc), messages.ERROR)
                    questions = []
                    raw = b""
                if questions:
                    token = uuid.uuid4().hex
                    cache.set(_import_cache_key(request.user.pk, token), raw, timeout=1800)
                elif raw:
                    return self._finish_client_import(request, raw, {}, changelist_url)
        else:
            form = ClientCardsUploadForm()
        context = {
            **self.admin_site.each_context(request),
            "opts": self.opts,
            "title": "Загрузить карточки клиентов",
            "form": form,
            "template_url": template_url,
            "changelist_url": changelist_url,
            "media": self.media,
            "questions": questions,
            "import_token": token,
        }
        return render(request, "admin/crm/client/import_clients.html", context)

    def _finish_client_import(
        self: Any,
        request: HttpRequest,
        payload: bytes,
        decisions: dict[str, str],
        changelist_url: str,
    ) -> HttpResponse:
        from accounts.roles import staff_sees_all_leads

        owner = None if staff_sees_all_leads(request.user) else request.user
        try:
            report = import_clients_xlsx(_bytes(payload), assignee=owner, decisions=decisions, viewer=request.user)
        except ClientImportError as exc:
            self.message_user(request, str(exc), messages.ERROR)
            return HttpResponseRedirect(reverse("admin:crm_client_import_clients"))
        level = messages.SUCCESS if report.created else messages.WARNING
        self.message_user(request, report.summary(), level)
        return HttpResponseRedirect(changelist_url)

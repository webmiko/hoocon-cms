"""Forms for CRM Admin (compose outbound email)."""

from __future__ import annotations

from typing import Any

from django import forms
from django.core.exceptions import PermissionDenied
from unfold.widgets import UnfoldAdminFileFieldWidget

from catalog.validators import validate_stock_xlsx_upload
from config.admin_toggle import HooconToggleInput
from crm.company_match import (
    FOREIGN_BRANCH_ERROR,
    FOREIGN_EXISTS_ERROR,
    SAME_KEY_ERROR,
    ask_message,
    attach_branch_from_intake,
    check_company_intake,
    exists_message,
    viewer_may_open,
)
from crm.models import Client, Company
from leads.services import normalize_company_label


class ComposeEmailForm(forms.Form):
    """Staff form: write and optionally queue an email to a Client."""

    to_email = forms.EmailField(
        label="Кому",
        max_length=254,
        help_text="Адрес получателя (по умолчанию — email клиента).",
    )
    subject = forms.CharField(label="Тема", max_length=300)
    body = forms.CharField(
        label="Текст письма",
        max_length=20000,
        widget=forms.Textarea(attrs={"rows": 12, "cols": 80}),
        help_text="Не более 20 000 символов.",
        error_messages={
            "max_length": "Лимит 20 000 символов исчерпан. Сократите текст письма.",
        },
    )
    send_now = forms.BooleanField(
        label="Отправить сразу",
        required=False,
        initial=True,
        # The caption flips with the state, so the field name stays in aria-label.
        widget=HooconToggleInput(
            attrs={"aria-label": "Отправить сразу"},
            labels=("Черновик", "Отправить сразу"),
        ),
        help_text="Если выключить — сохранится черновик без отправки.",
    )


class SpecImportForm(forms.Form):
    """Staff form: upload an .xlsx spec → draft lead with positions (ЛК-9)."""

    file = forms.FileField(
        label="Файл спецификации (.xlsx)",
        help_text=(
            "Первая страница: колонки «артикул» и «количество». Чужие артикулы "
            "подбираются по карте аналогов; неопознанные попадут в заявку как есть."
        ),
    )

    def clean_file(self) -> Any:
        """Accept only .xlsx up to 5 MB."""
        f = self.cleaned_data["file"]
        if f.size > 5 * 1024 * 1024:
            raise forms.ValidationError("Файл больше 5 МБ.")
        if not (f.name or "").lower().endswith(".xlsx"):
            raise forms.ValidationError("Поддерживается только .xlsx.")
        return f


class ClientCardsUploadForm(forms.Form):
    """Staff form: .xlsx of company contacts → client and company cards."""

    file = forms.FileField(
        label="Файл клиентов (.xlsx)",
        help_text=(
            "Лист «Клиенты»: колонки «Компания», «Контакт», «Эл. почта». "
            "Необязательно: «ИНН», «Юридический адрес», «Телефон», «Заметки»."
        ),
        allow_empty_file=False,
        widget=UnfoldAdminFileFieldWidget,
    )

    def clean_file(self) -> Any:
        """Validate extension, size, and ZIP magic bytes."""
        uploaded = self.cleaned_data["file"]
        validate_stock_xlsx_upload(uploaded)
        return uploaded


def _validate_client_company_link(form: ClientIntakeForm, cleaned: dict[str, Any]) -> bool:
    """Stop a cross-company hijack through the free-text company or the FK.

    A colleague's firm may never be linked from another manager's contact,
    neither by typing its name nor by posting its pk. A card that is already
    linked keeps saving: the guard fires only on a new or changed link.
    """
    company_text = str(cleaned.get("company") or "").strip()
    chosen = cleaned.get("company_ref")
    text_key = normalize_company_label(company_text)
    if (
        form.instance.pk
        and chosen is not None
        and chosen.pk == form._orig_company_ref_id
        and company_text == form._orig_company
    ):
        # Neither field was touched. The firm may have been renamed or merged
        # since: sync the label at save time instead of resurrecting the old
        # name through ensure_company_ref.
        if text_key and text_key != chosen.company_key:
            form._sync_company_label = True
        return True
    mismatch = (
        "Название компании расходится с выбранной карточкой юрлица. Очистите одно из полей или выберите ту же фирму."
    )
    if chosen is not None:
        already_chosen = bool(form.instance.pk and form.instance.company_ref_id == chosen.pk)
        if not already_chosen and not viewer_may_open(form.viewer, chosen):
            form.add_error("company_ref", FOREIGN_EXISTS_ERROR)
            return False
    if text_key:
        by_text = Company.objects.filter(company_key=text_key).first()
        if by_text is not None:
            already_linked = bool(form.instance.pk and form.instance.company_ref_id == by_text.pk)
            if not already_linked and not viewer_may_open(form.viewer, by_text):
                form.add_error("company", FOREIGN_EXISTS_ERROR)
                return False
            if chosen is not None and chosen.pk != by_text.pk:
                form.add_error("company", mismatch)
                return False
        elif chosen is not None and text_key != chosen.company_key:
            form.add_error("company", mismatch)
            return False
    return True


def validate_company_intake_form(
    form: Any,
    *,
    name_field: str,
    name: str,
    inn: str = "",
    phone: str = "",
    email: str = "",
    viewer: Any = None,
    chosen_company_id: int | None = None,
) -> None:
    """Shared intake guard: hard identities block, look-alike names ask.

    A namesake answer («отдельная компания» / «филиал») is honoured, but a
    branch of a colleague's firm and a byte-identical company_key are not.
    """
    check = check_company_intake(name=name, inn=inn, phone=phone, email=email)
    form.intake_check = check
    if check.match is None:
        return
    if chosen_company_id is not None and check.match.company.pk == chosen_company_id:
        return
    decision = str(form.cleaned_data.get("intake_decision") or "")
    can_open = viewer_may_open(viewer, check.match.company)
    incoming_key = normalize_company_label(name)
    if check.exists:
        if check.match.reason != "name":
            form.add_error(name_field, exists_message(check.match, can_open=can_open))
            return
        if decision == "branch":
            if not can_open:
                form.add_error("intake_decision", FOREIGN_BRANCH_ERROR)
        elif decision == "separate":
            if incoming_key and Company.objects.filter(company_key=incoming_key).exists():
                form.add_error(name_field, SAME_KEY_ERROR)
        else:
            form.add_error(name_field, exists_message(check.match, can_open=can_open))
            form.add_error(
                "intake_decision",
                "Если это другая фирма с таким же названием, выберите «Отдельная компания» "
                "(уточнив название, например город) или «Филиал».",
            )
        return
    if check.needs_choice:
        if decision == "branch":
            if not can_open:
                form.add_error("intake_decision", FOREIGN_BRANCH_ERROR)
        elif decision == "separate":
            if incoming_key and Company.objects.filter(company_key=incoming_key).exists():
                form.add_error(name_field, SAME_KEY_ERROR)
        else:
            form.add_error("intake_decision", ask_message(check.match, can_open=can_open))


class ClientIntakeAdminMixin:
    """Show the look-alike choice only while a person card is being created."""

    def get_form(self, request: Any, obj: Any = None, change: bool = False, **kwargs: Any) -> Any:
        return form_with_viewer(super().get_form(request, obj, change=change, **kwargs), request)  # type: ignore[misc]

    def get_fieldsets(self, request: Any, obj: Any = None) -> Any:
        fieldsets = super().get_fieldsets(request, obj)  # type: ignore[misc]
        if obj is not None:
            return fieldsets
        updated = []
        for title, opts in fieldsets:
            fields = list(opts.get("fields") or ())
            if "company_ref" in fields and "intake_decision" not in fields:
                fields.append("intake_decision")
            updated.append((title, {**opts, "fields": tuple(fields)}))
        return updated

    def save_model(self, request: Any, obj: Any, form: Any, change: bool) -> None:
        """Write the deferred intake branch only after the inline formsets are valid."""
        if not change:
            pending = getattr(form, "_pending_branch", None)
            if pending is not None and obj.branch_id is None:
                from crm.company_match import attach_branch_from_intake, viewer_may_open

                parent, branch_name = pending
                if not viewer_may_open(request.user, parent):
                    raise PermissionDenied
                obj.branch = attach_branch_from_intake(parent, name=branch_name)
        super().save_model(request, obj, form, change)  # type: ignore[misc]


def form_with_viewer(form_class: Any, request: Any) -> Any:
    """Admin form class that knows which staff user is adding the card."""

    class _Form(form_class):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            kwargs["viewer"] = request.user
            super().__init__(*args, **kwargs)

    return _Form


class ClientIntakeForm(forms.ModelForm):
    """New person card: stop a duplicate firm, or ask if a look-alike is a branch."""

    intake_decision = forms.ChoiceField(
        label="Похожая компания",
        required=False,
        choices=(
            ("", "Выберите"),
            ("separate", "Отдельная компания"),
            ("branch", "Филиал найденной компании"),
        ),
    )

    class Meta:
        model = Client
        fields = "__all__"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.viewer = kwargs.pop("viewer", None)
        super().__init__(*args, **kwargs)
        self._orig_company = (self.instance.company or "").strip()
        self._orig_company_ref_id = self.instance.company_ref_id
        self._sync_company_label = False
        if self.instance.pk:
            self.fields.pop("intake_decision", None)

    def clean(self) -> dict[str, Any]:
        cleaned = super().clean()
        if cleaned is None:
            return {}
        if not _validate_client_company_link(self, cleaned):
            return cleaned
        if self.instance.pk:
            return cleaned
        validate_company_intake_form(
            self,
            name_field="company",
            name=str(cleaned.get("company") or ""),
            phone=str(cleaned.get("phone") or ""),
            email=str(cleaned.get("email") or ""),
            viewer=self.viewer,
            chosen_company_id=getattr(cleaned.get("company_ref"), "pk", None),
        )
        return cleaned

    def save(self, commit: bool = True) -> Client:
        client = super().save(commit=False)
        if self.instance.pk and self._sync_company_label and client.company_ref is not None:
            client.company = client.company_ref.name
        check = getattr(self, "intake_check", None)
        decision = self.cleaned_data.get("intake_decision") or ""
        if not self.instance.pk and decision == "branch" and check is not None and check.match is not None:
            parent = check.match.company
            if not viewer_may_open(self.viewer, parent):
                raise PermissionDenied
            client.company = parent.name
            client.company_ref = parent
            if check.match.branch is not None:
                client.branch = check.match.branch
            elif commit:
                client.branch = attach_branch_from_intake(
                    parent,
                    name=self.cleaned_data.get("company") or parent.name,
                )
            else:
                # Admin path: the branch is written in save_model, after the
                # inline formsets are known to be valid.
                self._pending_branch = (parent, self.cleaned_data.get("company") or parent.name)
        if commit:
            client.save()
        return client

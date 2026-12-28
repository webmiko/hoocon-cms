"""Auth admin: Unfold-compatible User/Group (Add button + ActionForm).

Superuser break-glass: generate one-time recovery codes (shown once).
"""

from __future__ import annotations

from typing import Any, Protocol, cast

from django.contrib import admin, messages
from django.contrib.admin.exceptions import NotRegistered
from django.contrib.admin.sites import AdminSite
from django.contrib.auth.admin import GroupAdmin as BaseGroupAdmin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.contrib.auth.models import Group, User
from django.core.exceptions import PermissionDenied
from django.db import models
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import path, reverse
from django.utils.html import format_html
from unfold.admin import ModelAdmin, StackedInline, TabularInline
from unfold.forms import ActionForm

from accounts.forms import StaffMailboxForm, StaffUserChangeForm, StaffUserCreationForm, StaffVpbxProfileForm
from accounts.models import (
    ClientAccount,
    PasskeyCredential,
    SocialAccount,
    StaffMailbox,
    StaffMaxProfile,
    StaffTelegramProfile,
    StaffVkProfile,
    StaffVpbxProfile,
)
from accounts.passkeys import admin_passkey_enabled
from accounts.recovery_codes import replace_recovery_codes, unused_recovery_code_count
from config.admin_mixins import OpenChangeLinkMixin
from config.admin_toggle import LabeledToggleMixin


class StaffTelegramProfileInline(StackedInline):
    """Personal Telegram chat id for staff alerts."""

    model = StaffTelegramProfile
    can_delete = False
    extra = 1
    max_num = 1
    fields = ("telegram_chat_id", "telegram_alerts_enabled")
    verbose_name = "Telegram"
    verbose_name_plural = "Telegram сотрудника"


class StaffMaxProfileInline(StackedInline):
    """Personal MAX user_id for staff alerts."""

    model = StaffMaxProfile
    can_delete = False
    extra = 1
    max_num = 1
    fields = ("max_user_id", "max_alerts_enabled")
    verbose_name = "MAX"
    verbose_name_plural = "MAX сотрудника"


class StaffVkProfileInline(StackedInline):
    """Personal VK user_id for staff alerts."""

    model = StaffVkProfile
    can_delete = False
    extra = 1
    max_num = 1
    fields = ("vk_user_id", "vk_alerts_enabled")
    verbose_name = "VK"
    verbose_name_plural = "VK сотрудника"


class _InlineAdminFieldsProtocol(Protocol):
    """Structural typing for the InlineModelAdmin surface used by the secret-hiding mixin."""

    admin_site: AdminSite
    parent_model: type[models.Model]
    model: type[models.Model]

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool: ...

    def has_add_permission(self, request: HttpRequest, obj: Any = None) -> bool: ...

    def get_fields(self, request: HttpRequest, obj: Any = None) -> tuple[str, ...] | list[str]: ...


class _HideSecretWhenReadonlyInlineMixin:
    """Hide write-only secret inputs whenever Django would render the inline readonly."""

    secret_field_name: str = ""

    def _inline_admin(self) -> _InlineAdminFieldsProtocol:
        return cast(_InlineAdminFieldsProtocol, self)

    def _can_edit_parent(self, request: HttpRequest, obj: Any) -> bool:
        """Whether the parent object form accepts edits on this request."""
        inline = self._inline_admin()
        try:
            parent_admin = inline.admin_site.get_model_admin(inline.parent_model)
        except NotRegistered:
            return False
        if obj is not None:
            return bool(parent_admin.has_change_permission(request, obj))
        return bool(parent_admin.has_add_permission(request))

    def _secret_is_editable(self, request: HttpRequest, obj: Any) -> bool:
        """Whether the secret input is part of a form that can actually save it."""
        inline = self._inline_admin()
        if not self._can_edit_parent(request, obj):
            return False
        if inline.has_change_permission(request, obj):
            return True
        if not inline.has_add_permission(request, obj):
            return False
        return obj is None or not inline.model._default_manager.filter(user=obj).exists()

    def get_fields(self, request: HttpRequest, obj: Any = None) -> tuple[str, ...] | list[str]:
        """Remove the secret from readonly field lists without hiding non-secret bindings."""
        fields = cast(_InlineAdminFieldsProtocol, super()).get_fields(request, obj)
        if self.secret_field_name and not self._secret_is_editable(request, obj):
            return tuple(name for name in fields if name != self.secret_field_name)
        return fields


class StaffMailboxInline(_HideSecretWhenReadonlyInlineMixin, LabeledToggleMixin, StackedInline):
    """Personal IMAP mailbox: CRM-mail fetch source for this manager."""

    model = StaffMailbox
    form = StaffMailboxForm
    toggle_labels = {"smtp_use_ssl": ("STARTTLS", "SSL")}
    can_delete = False
    extra = 1
    max_num = 1
    fields = (
        "imap_user",
        "imap_password",
        "folder",
        "intake",
        "intake_subjects",
        "smtp_host",
        "smtp_port",
        "smtp_use_ssl",
        "is_enabled",
        "last_uid",
        "last_run_at",
        "last_error",
    )
    readonly_fields = ("last_uid", "last_run_at", "last_error")
    secret_field_name = "imap_password"
    verbose_name = "Почта (IMAP/SMTP)"
    verbose_name_plural = "Почта менеджера (IMAP/SMTP)"


class StaffVpbxProfileInline(_HideSecretWhenReadonlyInlineMixin, StackedInline):
    """Telephony binding: extension, UIS employee id, browser-phone token."""

    model = StaffVpbxProfile
    form = StaffVpbxProfileForm
    can_delete = False
    extra = 1
    max_num = 1
    fields = ("extension", "uis_employee_id", "is_enabled", "uis_webrtc_token")
    secret_field_name = "uis_webrtc_token"
    verbose_name = "Телефония сотрудника"
    verbose_name_plural = "Телефония сотрудника"


class UserAdmin(BaseUserAdmin, ModelAdmin):
    """Staff users — login email, display name, Unfold Add button."""

    action_form = ActionForm
    filter_horizontal = ()
    # Unfold add_link.html gates on this; Django UserAdmin alone omits the button.
    show_add_link = True
    form = StaffUserChangeForm
    add_form = StaffUserCreationForm
    inlines = (
        StaffVkProfileInline,
        StaffMaxProfileInline,
        StaffTelegramProfileInline,
        StaffMailboxInline,
        StaffVpbxProfileInline,
    )
    list_display = (
        "email",
        "first_name",
        "is_staff",
        "is_active",
        "is_superuser",
        "telegram_chat_short",
        "max_user_short",
        "vk_user_short",
        "mailbox_short",
    )
    list_filter = ("is_staff", "is_superuser", "is_active", "groups")
    search_fields = ("email", "first_name", "username", "last_name")
    ordering = ("email",)

    fieldsets = (
        (
            None,
            {
                "fields": ("email", "password"),
                "description": (
                    "Логин — адрес эл. почты (совпадает со служебным логином). Имя для отображения задаётся ниже."
                ),
            },
        ),
        (
            "Личные данные",
            {
                "fields": ("first_name", "last_name"),
                "description": ("«Имя для отображения» попадает в письма о заявках (кто из менеджеров назначен)."),
            },
        ),
        (
            "Права доступа",
            {
                "fields": (
                    "is_active",
                    "is_staff",
                    "is_superuser",
                    "groups",
                    "user_permissions",
                ),
            },
        ),
        (
            "Дела в CRM",
            {
                "fields": ("crm_workload_summary",),
                "description": (
                    "Активная база, закреплённая за сотрудником. Перед увольнением или отключением "
                    "передайте дела активному менеджеру; удалять сотрудника с историей в CRM нельзя."
                ),
            },
        ),
        (
            "Аварийный вход",
            {
                "fields": ("recovery_codes_summary",),
                "description": (
                    "Резервные одноразовые коды только для супер-админа: "
                    "если нет почты и забыт постоянный пароль. "
                    "Новая генерация аннулирует старые коды."
                ),
            },
        ),
        (
            "Ключи доступа",
            {
                "fields": ("passkeys_summary",),
                "description": (
                    "Passkey (Связка ключей / Google Password Manager) — "
                    "вход в админку без пароля. Включается флагом "
                    "ADMIN_PASSKEY_ENABLED."
                ),
            },
        ),
        ("Важные даты", {"fields": ("last_login", "date_joined")}),
        (
            "Служебное",
            {
                "classes": ("collapse",),
                "fields": ("username",),
                "description": "Служебный логин синхронизируется с почтой при сохранении.",
            },
        ),
    )
    add_fieldsets = (
        (
            None,
            {
                "classes": ("wide",),
                "fields": ("email", "first_name", "usable_password", "password1", "password2"),
                "description": (
                    "Логин = эл. почта. Имя для отображения — подпись менеджера "
                    "в письмах о назначенных заявках. Для группы «Менеджер» "
                    "включите «статус персонала» на следующем шаге."
                ),
            },
        ),
    )
    readonly_fields = (
        "username",
        "last_login",
        "date_joined",
        "crm_workload_summary",
        "recovery_codes_summary",
        "passkeys_summary",
    )

    def get_fieldsets(self, request: HttpRequest, obj: User | None = None) -> tuple:
        """On add with OTP: only email + display name (no password fields)."""
        if obj is None:
            from accounts.forms import admin_email_otp_enabled

            if admin_email_otp_enabled():
                return (
                    (
                        None,
                        {
                            "classes": ("wide",),
                            "fields": ("email", "first_name"),
                            "description": (
                                "Логин = эл. почта. Вход — одноразовым кодом на "
                                "эту почту (постоянный пароль не задаётся). "
                                "Имя для отображения — в письмах о заявках. "
                                "Для группы «Менеджер» включите «статус "
                                "персонала» на следующем шаге."
                            ),
                        },
                    ),
                )
            return self.add_fieldsets
        fieldsets: tuple = self.fieldsets
        from crm.handover import can_handover_manager

        if not can_handover_manager(request.user):
            fieldsets = tuple(fs for fs in fieldsets if fs[0] != "Дела в CRM")
        if not obj.is_superuser or not request.user.is_superuser:
            # Hide recovery fieldset for non-superuser targets/viewers.
            fieldsets = tuple(fs for fs in fieldsets if fs[0] != "Аварийный вход")
        if not admin_passkey_enabled():
            fieldsets = tuple(fs for fs in fieldsets if fs[0] != "Ключи доступа")
        if obj is not None and not self.has_change_permission(request, obj):
            fieldsets = tuple(
                (
                    title,
                    {
                        **options,
                        "fields": tuple(field for field in options.get("fields", ()) if field != "password"),
                    },
                )
                for title, options in fieldsets
            )
        return fieldsets

    def get_readonly_fields(self, request: HttpRequest, obj: User | None = None) -> tuple:
        base = super().get_readonly_fields(request, obj)
        extra = ("crm_workload_summary", "recovery_codes_summary", "passkeys_summary")
        out = tuple(base)
        for name in extra:
            if name not in out:
                out = (*out, name)
        return out

    @admin.display(description="Telegram")
    def telegram_chat_short(self, obj: User) -> str:
        """Show linked chat id on the user list."""
        profile = getattr(obj, "telegram_profile", None)
        if profile is None:
            return "—"
        chat = (profile.telegram_chat_id or "").strip()
        if not chat:
            return "—"
        if not profile.telegram_alerts_enabled:
            return f"{chat} (выкл)"
        return chat

    @admin.display(description="MAX")
    def max_user_short(self, obj: User) -> str:
        """Show linked MAX user id on the user list."""
        profile = getattr(obj, "max_profile", None)
        if profile is None:
            return "—"
        uid = (profile.max_user_id or "").strip()
        if not uid:
            return "—"
        if not profile.max_alerts_enabled:
            return f"{uid} (выкл)"
        return uid

    @admin.display(description="VK")
    def vk_user_short(self, obj: User) -> str:
        """Show linked VK user id on the user list."""
        profile = getattr(obj, "vk_profile", None)
        if profile is None:
            return "—"
        uid = (profile.vk_user_id or "").strip()
        if not uid:
            return "—"
        if not profile.vk_alerts_enabled:
            return f"{uid} (выкл)"
        return uid

    @admin.display(description="Почта (IMAP)")
    def mailbox_short(self, obj: User) -> str:
        """Show configured mailbox on the user list."""
        mailbox = getattr(obj, "mailbox", None)
        if mailbox is None:
            return "—"
        addr = (mailbox.imap_user or "").strip()
        if not addr:
            return "—"
        if not mailbox.is_enabled:
            return f"{addr} (выкл)"
        return addr

    def get_queryset(self, request: HttpRequest) -> Any:
        return (
            super()
            .get_queryset(request)
            .select_related(
                "telegram_profile",
                "max_profile",
                "vk_profile",
                "mailbox",
            )
        )

    @admin.display(description="Дела в CRM")
    def crm_workload_summary(self, obj: User) -> str:
        """Show active CRM workload counts and a shortcut to the handover screen."""
        if not obj.pk:
            return "—"
        from crm.handover import user_transferable_counts

        counts = user_transferable_counts(obj)
        url = f"{reverse('admin:crm_company_handover')}?source={obj.pk}"
        return format_html(
            '<p class="mb-2">Компаний: <strong>{}</strong> · Контактов: <strong>{}</strong> · '
            "Открытых заявок: <strong>{}</strong> · Плановых звонков: <strong>{}</strong> · "
            "Открытых чатов: <strong>{}</strong> · Закреплений: <strong>{}</strong></p>"
            '<a class="button" href="{}">Передать дела…</a>',
            counts.companies,
            counts.clients,
            counts.leads,
            counts.planned_touches,
            counts.conversations,
            counts.company_rules,
            url,
        )

    @admin.display(description="Резервные коды")
    def recovery_codes_summary(self, obj: User) -> str:
        """Unused count + generate button (HTML for change form)."""
        if not obj.pk or not obj.is_superuser:
            return "—"
        unused = unused_recovery_code_count(obj)
        url = reverse("admin:auth_user_generate_recovery_codes", args=[obj.pk])
        return format_html(
            '<p class="mb-2">Неиспользованных кодов: <strong>{}</strong></p>'
            '<a class="button" href="{}">Сгенерировать новые коды</a>'
            '<p class="help mt-2">Старые коды будут аннулированы. '
            "Текст кодов покажется один раз.</p>",
            unused,
            url,
        )

    @admin.display(description="Ключи доступа")
    def passkeys_summary(self, obj: User) -> str:
        """Count + link to manage page."""
        if not obj.pk or not admin_passkey_enabled():
            return "—"
        count = PasskeyCredential.objects.filter(user=obj).count()
        url = reverse("admin:passkey_manage")
        if obj.pk:
            url = f"{url}?user={obj.pk}"
        return format_html(
            '<p class="mb-2">Зарегистрировано ключей: <strong>{}</strong></p>'
            '<a class="button" href="{}">Управлять ключами доступа</a>',
            count,
            url,
        )

    def get_urls(self) -> list:
        urls = super().get_urls()
        custom = [
            path(
                "<id>/generate-recovery-codes/",
                self.admin_site.admin_view(self.generate_recovery_codes_view),
                name="auth_user_generate_recovery_codes",
            ),
        ]
        return custom + urls

    def generate_recovery_codes_view(
        self,
        request: HttpRequest,
        id: str,  # noqa: A002 — Django admin URL kwarg
    ) -> HttpResponse:
        """POST generates codes; GET confirms. Superuser-only."""
        if not request.user.is_superuser:
            raise PermissionDenied("Только супер-админ.")
        if not self.has_change_permission(request):
            raise PermissionDenied
        target = get_object_or_404(User, pk=id)
        if not self.has_change_permission(request, target):
            raise PermissionDenied
        if not target.is_superuser:
            messages.error(request, "Резервные коды доступны только супер-админам.")
            return HttpResponseRedirect(
                reverse("admin:auth_user_change", args=[target.pk]),
            )

        if request.method == "POST":
            codes = replace_recovery_codes(target)
            context = {
                **self.admin_site.each_context(request),
                "title": "Резервные коды",
                "recovery_codes": codes,
                "target_user": target,
                "back_url": reverse("admin:auth_user_change", args=[target.pk]),
                "opts": self.model._meta,
                "has_permission": True,
            }
            return render(request, "admin/recovery_codes_once.html", context)

        context = {
            **self.admin_site.each_context(request),
            "title": "Сгенерировать резервные коды",
            "target_user": target,
            "unused_count": unused_recovery_code_count(target),
            "back_url": reverse("admin:auth_user_change", args=[target.pk]),
            "opts": self.model._meta,
            "has_permission": True,
        }
        return render(request, "admin/recovery_codes_confirm.html", context)

    def save_model(
        self,
        request: HttpRequest,
        obj: User,
        form: Any,
        change: bool,
    ) -> None:
        """Ensure username stays equal to normalized email and run offboarding hygiene on deactivation."""
        email = (obj.email or "").strip().lower()
        if email:
            obj.email = email
            obj.username = email
        was_active = False
        if change and obj.pk:
            was_active = bool(User.objects.filter(pk=obj.pk).values_list("is_active", flat=True).first())
        super().save_model(request, obj, form, change)
        if was_active and not obj.is_active:
            from accounts.offboarding import deactivate_staff_user

            deactivate_staff_user(obj)
            # Re-run after save_related so inline POST checkboxes cannot re-enable alerts/VPBX.
            request._hoocon_deactivated_user = obj  # type: ignore[attr-defined]

    def save_related(
        self,
        request: HttpRequest,
        form: Any,
        formsets: Any,
        change: bool,
    ) -> None:
        """Re-apply offboarding hygiene after inlines are saved."""
        super().save_related(request, form, formsets, change)
        deactivated = getattr(request, "_hoocon_deactivated_user", None)
        if deactivated is not None:
            from accounts.offboarding import deactivate_staff_user

            deactivate_staff_user(deactivated)

    def get_deleted_objects(
        self,
        objs: Any,
        request: HttpRequest,
    ) -> tuple[Any, dict[str, int], set[str], list[str]]:
        """Block single and bulk admin delete when any selected user has CRM history."""
        from accounts.offboarding import USER_DELETE_WITH_HISTORY_ERROR, user_has_crm_history

        deletable, model_count, perms_needed, protected = super().get_deleted_objects(objs, request)
        extra_protected = list(protected)
        for user_obj in objs:
            if user_has_crm_history(user_obj):
                extra_protected.append(f"{user_obj}: {USER_DELETE_WITH_HISTORY_ERROR}")
        return deletable, model_count, perms_needed, extra_protected

    def delete_model(self, request: HttpRequest, obj: User) -> None:
        """Defense-in-depth guard against deleting a user with CRM history."""
        from accounts.offboarding import USER_DELETE_WITH_HISTORY_ERROR, user_has_crm_history

        if user_has_crm_history(obj):
            raise PermissionDenied(USER_DELETE_WITH_HISTORY_ERROR)
        super().delete_model(request, obj)

    def delete_queryset(self, request: HttpRequest, queryset: Any) -> None:
        """Defense-in-depth guard against bulk-deleting users with CRM history."""
        from accounts.offboarding import USER_DELETE_WITH_HISTORY_ERROR, user_has_crm_history

        for user_obj in queryset:
            if user_has_crm_history(user_obj):
                raise PermissionDenied(USER_DELETE_WITH_HISTORY_ERROR)
        super().delete_queryset(request, queryset)


class GroupAdmin(BaseGroupAdmin, ModelAdmin):
    """Auth groups — same Unfold ActionForm / Add button as UserAdmin."""

    action_form = ActionForm
    show_add_link = True
    filter_horizontal = ()


admin.site.unregister(User)
admin.site.unregister(Group)
admin.site.register(User, UserAdmin)
admin.site.register(Group, GroupAdmin)


@admin.register(PasskeyCredential)
class PasskeyCredentialAdmin(ModelAdmin):
    """Read-mostly list of registered Admin passkeys."""

    action_form = ActionForm
    list_display = ("device_name", "user", "created_at", "last_used_at", "sign_count")
    list_filter = ("created_at",)
    search_fields = ("device_name", "user__email", "user__username", "credential_id")
    readonly_fields = (
        "user",
        "credential_id",
        "sign_count",
        "created_at",
        "last_used_at",
    )
    fields = (
        "user",
        "device_name",
        "credential_id",
        "sign_count",
        "created_at",
        "last_used_at",
    )

    def get_queryset(self, request: HttpRequest) -> Any:
        return super().get_queryset(request).select_related("user")

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_module_permission(self, request: HttpRequest) -> bool:
        return admin_passkey_enabled() and super().has_module_permission(request)


class SocialAccountInline(TabularInline):
    """OAuth привязки аккаунта (задел под Яндекс ID)."""

    model = SocialAccount
    extra = 0
    fields = ("provider", "provider_user_id", "created_at")
    readonly_fields = fields
    can_delete = False

    def has_add_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False


@admin.register(ClientAccount)
class ClientAccountAdmin(OpenChangeLinkMixin, ModelAdmin):
    """Аккаунты личного кабинета клиентов (read-mostly; пароль — только хеш)."""

    list_display = ("email", "name", "auth_mode", "is_active", "email_verified_at", "created_at")
    list_display_links = ("email",)
    list_filter = ("auth_mode", "is_active")
    search_fields = ("email", "name", "phone")
    readonly_fields = (
        "password_hash",
        "email_verified_at",
        "pdn_consent_at",
        "pdn_policy_version",
        "created_at",
        "updated_at",
    )
    inlines = (SocialAccountInline,)

    def has_add_permission(self, request: HttpRequest) -> bool:
        """Аккаунты создаются через публичную регистрацию."""
        return False

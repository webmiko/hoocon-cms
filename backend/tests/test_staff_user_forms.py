"""Tests for staff User forms: login = email, display name = first_name."""

from __future__ import annotations

import pytest
from django.contrib.auth.models import Permission, User
from django.forms import modelform_factory
from django.test import override_settings
from django.urls import reverse

from accounts.forms import StaffUserChangeForm, StaffUserCreationForm, StaffVpbxProfileForm
from accounts.models import StaffMailbox, StaffVpbxProfile
from leads.models import Lead
from leads.services import render_lead_notification
from tests.admin_form import _admin_change_post


@pytest.mark.django_db
@override_settings(ADMIN_EMAIL_OTP_ENABLED=False)
def test_staff_user_creation_sets_username_from_email() -> None:
    """Creating staff copies email into username and keeps display name."""
    form = StaffUserCreationForm(
        data={
            "email": "Ivan.Manager@Hoocon.ru",
            "first_name": "Иван",
            "usable_password": "true",
            "password1": "ComplexPass123!",
            "password2": "ComplexPass123!",
        },
    )
    assert form.is_valid(), form.errors
    user = form.save()
    assert user.email == "ivan.manager@hoocon.ru"
    assert user.username == "ivan.manager@hoocon.ru"
    assert user.first_name == "Иван"
    assert user.has_usable_password() is True


@pytest.mark.django_db
@override_settings(ADMIN_EMAIL_OTP_ENABLED=True)
def test_staff_user_creation_otp_mode_skips_password() -> None:
    """With email OTP, create user without permanent password."""
    form = StaffUserCreationForm(
        data={
            "email": "otp.manager@hoocon.ru",
            "first_name": "Ольга",
            "usable_password": "false",
        },
    )
    assert form.is_valid(), form.errors
    user = form.save()
    assert user.email == "otp.manager@hoocon.ru"
    assert user.username == "otp.manager@hoocon.ru"
    assert user.first_name == "Ольга"
    assert user.has_usable_password() is False


@pytest.mark.django_db
@override_settings(ADMIN_EMAIL_OTP_ENABLED=True)
def test_admin_add_user_otp_hides_password_fields(client) -> None:
    """OTP mode: add form has email + name, no password inputs."""
    admin = User.objects.create_superuser(
        username="creator@hoocon.ru",
        email="creator@hoocon.ru",
        password="password12",
    )
    client.force_login(admin)
    response = client.get(reverse("admin:auth_user_add"))
    assert response.status_code == 200
    html = response.content.decode()
    assert "Логин (эл. почта)" in html
    assert "Имя для отображения" in html
    assert "одноразовым кодом" in html
    assert 'name="password1"' not in html
    assert 'name="password2"' not in html
    # Unfold input widgets give visible bordered fields (not bare border:0).
    assert "border-base-" in html
    assert 'id="id_email"' in html
    assert 'id="id_first_name"' in html


@pytest.mark.django_db
@override_settings(ADMIN_EMAIL_OTP_ENABLED=False)
def test_staff_user_creation_rejects_duplicate_email() -> None:
    """Duplicate email is rejected on create."""
    User.objects.create_user(
        username="dup@hoocon.ru",
        email="dup@hoocon.ru",
        password="password12",
    )
    form = StaffUserCreationForm(
        data={
            "email": "dup@hoocon.ru",
            "first_name": "Дубль",
            "usable_password": "true",
            "password1": "ComplexPass123!",
            "password2": "ComplexPass123!",
        },
    )
    assert form.is_valid() is False
    assert "email" in form.errors


@pytest.mark.django_db
@override_settings(ADMIN_EMAIL_OTP_ENABLED=False)
def test_admin_add_user_form_has_email_and_display_name(client) -> None:
    """Add-user Admin page asks for email login and display name."""
    admin = User.objects.create_superuser(
        username="creator2@hoocon.ru",
        email="creator2@hoocon.ru",
        password="password12",
    )
    client.force_login(admin)
    response = client.get(reverse("admin:auth_user_add"))
    assert response.status_code == 200
    html = response.content.decode()
    assert "Логин (эл. почта)" in html
    assert "Имя для отображения" in html
    assert 'name="email"' in html
    assert 'name="first_name"' in html


@pytest.mark.django_db
def test_lead_notification_includes_assignee_display_name() -> None:
    """New-lead email names the assigned manager by first_name."""
    mgr = User.objects.create_user(
        username="anna@hoocon.ru",
        email="anna@hoocon.ru",
        password="password12",
        first_name="Анна",
        is_staff=True,
    )
    lead = Lead.objects.create(
        name="Клиент",
        email="client@example.com",
        message="Нужен привод для вентиляции.",
        assignee=mgr,
    )
    _subject, text_body, html_body = render_lead_notification(lead)
    assert "Ответственный менеджер: Анна" in text_body
    assert "Анна" in html_body


@pytest.mark.django_db
def test_admin_user_change_view_only_renders_without_keyerror_and_blocks_post(client) -> None:
    """View-only staff can read the user card; Django must not build editable inputs or accept POST."""
    viewer = User.objects.create_user(
        username="viewer.only@hoocon.ru",
        email="viewer.only@hoocon.ru",
        password="password12",
        is_staff=True,
    )
    viewer.user_permissions.add(Permission.objects.get(content_type__app_label="auth", codename="view_user"))
    target = User.objects.create_user(
        username="target.viewonly@hoocon.ru",
        email="target.viewonly@hoocon.ru",
        first_name="Целевой",
        password="password12",
    )
    target.user_permissions.add(Permission.objects.get(content_type__app_label="leads", codename="view_lead"))
    client.force_login(viewer)
    url = reverse("admin:auth_user_change", args=[target.pk])

    response = client.get(url)
    assert response.status_code == 200
    html = response.content.decode()
    assert "target.viewonly@hoocon.ru" in html
    assert "Целевой" in html
    assert 'name="email"' not in html
    assert 'name="first_name"' not in html
    assert "data-hoocon-perm-fold" not in html
    assert target.password not in html

    post = client.post(url, {"email": "hacked@hoocon.ru", "first_name": "Взлом"})
    assert post.status_code == 403
    target.refresh_from_db()
    assert target.email == "target.viewonly@hoocon.ru"
    assert target.first_name == "Целевой"


@pytest.mark.django_db
def test_staff_user_change_and_vpbx_forms_tolerate_excluded_fields() -> None:
    """Readonly admin formsets may exclude fields that custom __init__ decorates."""
    target = User.objects.create_user(
        username="form-target@hoocon.ru",
        email="form-target@hoocon.ru",
        first_name="Форма",
        password="password12",
    )
    change_form_class = modelform_factory(User, form=StaffUserChangeForm, exclude=["email", "first_name"])
    change_form = change_form_class(instance=target)
    assert "email" not in change_form.fields
    assert "first_name" not in change_form.fields

    normal_form = StaffUserChangeForm(instance=target)
    assert normal_form.fields["email"].label == "Логин (эл. почта)"
    assert normal_form.fields["email"].required is True
    assert normal_form.fields["first_name"].label == "Имя для отображения"
    assert normal_form.fields["first_name"].required is True

    vpbx_form_class = modelform_factory(StaffVpbxProfile, form=StaffVpbxProfileForm, fields=("extension",))
    vpbx_form = vpbx_form_class(instance=StaffVpbxProfile(user=target, extension="101"))
    assert "extension" in vpbx_form.fields


@pytest.mark.django_db
def test_vpbx_clear_checkbox_cannot_zero_excluded_token_field() -> None:
    """A tampered clear checkbox is inert when admin excluded the token field itself."""
    target = User.objects.create_user(
        username="clear-target@hoocon.ru",
        email="clear-target@hoocon.ru",
        password="password12",
    )
    profile = StaffVpbxProfile.objects.create(
        user=target,
        extension="207",
        uis_webrtc_token="stored-webrtc-secret",
    )
    form = StaffVpbxProfileForm(
        data={
            "extension": "207",
            "uis_employee_id": "",
            "clear_uis_webrtc_token": "on",
        },
        instance=profile,
    )
    form.fields.pop("uis_webrtc_token")

    assert form.is_valid(), form.errors
    form.save()

    profile.refresh_from_db()
    assert profile.uis_webrtc_token_plain == "stored-webrtc-secret"


def _inline_prefix(response, model) -> str:
    """Find the real admin inline formset prefix for a related model."""
    for inline_formset in response.context["inline_admin_formsets"]:
        formset = inline_formset.formset
        if formset.model is model:
            return formset.prefix
    raise AssertionError(f"нет inline formset для {model.__name__}")


def _assert_admin_post_redirects(response) -> None:
    """Assert a replayed admin POST validated, exposing form errors when it did not."""
    if response.status_code == 302:
        return
    details = [f"status={response.status_code}"]
    if response.context is not None:
        details.append(str(response.context["adminform"].form.errors))
        for inline_formset in response.context["inline_admin_formsets"]:
            formset = inline_formset.formset
            details.append(f"{formset.prefix}: {formset.non_form_errors()} {formset.errors}")
    raise AssertionError(" | ".join(details))


@pytest.mark.django_db
@pytest.mark.parametrize(
    "inline_change_perms",
    [pytest.param(False, id="view-inline-perms"), pytest.param(True, id="change-inline-perms")],
)
def test_admin_user_change_view_only_inlines_never_render_encrypted_secrets(client, inline_change_perms: bool) -> None:
    """Readonly parent User keeps inline secrets hidden and rejects POST even with inline change perms."""
    viewer = User.objects.create_user(
        username="inline.viewer@hoocon.ru",
        email="inline.viewer@hoocon.ru",
        password="password12",
        is_staff=True,
    )
    action = "change" if inline_change_perms else "view"
    viewer.user_permissions.add(
        Permission.objects.get(content_type__app_label="auth", codename="view_user"),
        Permission.objects.get(content_type__app_label="accounts", codename=f"{action}_staffmailbox"),
        Permission.objects.get(content_type__app_label="accounts", codename=f"{action}_staffvpbxprofile"),
    )
    target = User.objects.create_user(
        username="inline.target@hoocon.ru",
        email="inline.target@hoocon.ru",
        first_name="Инлайн",
        password="password12",
    )
    mailbox = StaffMailbox.objects.create(
        user=target,
        imap_user="mgr@hoocon.ru",
        imap_password="plain-imap-not-secret",
    )
    vpbx = StaffVpbxProfile.objects.create(
        user=target,
        extension="205",
        uis_webrtc_token="plain-webrtc-token",
    )
    mailbox.refresh_from_db()
    vpbx.refresh_from_db()
    client.force_login(viewer)
    url = reverse("admin:auth_user_change", args=[target.pk])

    response = client.get(url)

    assert response.status_code == 200
    html = response.content.decode()
    assert "mgr@hoocon.ru" in html
    assert "205" in html
    assert "plain-imap-not-secret" not in html
    assert mailbox.imap_password not in html
    assert "plain-webrtc-token" not in html
    assert vpbx.uis_webrtc_token not in html
    assert "fernet1:" not in html

    mailbox_prefix = _inline_prefix(response, StaffMailbox)
    vpbx_prefix = _inline_prefix(response, StaffVpbxProfile)
    posted = _admin_change_post(client, url)
    posted["email"] = "hacked@hoocon.ru"
    posted["first_name"] = "Взлом"
    posted[f"{mailbox_prefix}-0-imap_user"] = "stolen@hoocon.ru"
    posted[f"{mailbox_prefix}-0-imap_password"] = "stolen-imap-not-secret"
    posted[f"{vpbx_prefix}-0-extension"] = "999"
    posted[f"{vpbx_prefix}-0-uis_webrtc_token"] = "stolen-webrtc-secret"
    posted[f"{vpbx_prefix}-0-clear_uis_webrtc_token"] = "on"

    post = client.post(url, posted)

    assert post.status_code == 403
    target.refresh_from_db()
    mailbox.refresh_from_db()
    vpbx.refresh_from_db()
    assert target.email == "inline.target@hoocon.ru"
    assert target.first_name == "Инлайн"
    assert mailbox.imap_user == "mgr@hoocon.ru"
    assert mailbox.imap_password_plain == "plain-imap-not-secret"
    assert vpbx.extension == "205"
    assert vpbx.uis_webrtc_token_plain == "plain-webrtc-token"


@pytest.mark.django_db
def test_admin_user_change_add_only_inlines_save_initial_secret_then_hide_ciphertext(client) -> None:
    """Add-only inline perms may create the first row, but existing ciphertext is never rendered back."""
    editor = User.objects.create_user(
        username="inline.editor@hoocon.ru",
        email="inline.editor@hoocon.ru",
        password="password12",
        is_staff=True,
    )
    editor.user_permissions.add(
        Permission.objects.get(content_type__app_label="auth", codename="view_user"),
        Permission.objects.get(content_type__app_label="auth", codename="change_user"),
        Permission.objects.get(content_type__app_label="accounts", codename="add_staffmailbox"),
        Permission.objects.get(content_type__app_label="accounts", codename="view_staffmailbox"),
        Permission.objects.get(content_type__app_label="accounts", codename="add_staffvpbxprofile"),
        Permission.objects.get(content_type__app_label="accounts", codename="view_staffvpbxprofile"),
    )
    target = User.objects.create_user(
        username="addonly.target@hoocon.ru",
        email="addonly.target@hoocon.ru",
        first_name="Добавление",
        password="password12",
    )
    client.force_login(editor)
    url = reverse("admin:auth_user_change", args=[target.pk])

    response = client.get(url)

    assert response.status_code == 200
    html = response.content.decode()
    mailbox_prefix = _inline_prefix(response, StaffMailbox)
    vpbx_prefix = _inline_prefix(response, StaffVpbxProfile)
    assert f'name="{mailbox_prefix}-0-imap_password"' in html
    assert f'name="{vpbx_prefix}-0-uis_webrtc_token"' in html

    posted = _admin_change_post(client, url)
    posted[f"{mailbox_prefix}-0-imap_user"] = "new@hoocon.ru"
    posted[f"{mailbox_prefix}-0-imap_password"] = "initial-imap-not-secret"
    posted[f"{vpbx_prefix}-0-extension"] = "309"
    posted[f"{vpbx_prefix}-0-uis_webrtc_token"] = "initial-webrtc-secret"

    post = client.post(url, posted)

    _assert_admin_post_redirects(post)
    mailbox = StaffMailbox.objects.get(user=target)
    vpbx = StaffVpbxProfile.objects.get(user=target)
    assert mailbox.imap_password_plain == "initial-imap-not-secret"
    assert vpbx.uis_webrtc_token_plain == "initial-webrtc-secret"

    second = client.get(url)

    assert second.status_code == 200
    html = second.content.decode()
    mailbox.refresh_from_db()
    vpbx.refresh_from_db()
    assert "new@hoocon.ru" in html
    assert "309" in html
    assert "initial-imap-not-secret" not in html
    assert mailbox.imap_password not in html
    assert "initial-webrtc-secret" not in html
    assert vpbx.uis_webrtc_token not in html
    assert "fernet1:" not in html

    posted = _admin_change_post(client, url)
    posted.pop(f"{vpbx_prefix}-0-uis_webrtc_token", None)
    posted[f"{mailbox_prefix}-0-imap_user"] = "stolen@hoocon.ru"
    posted[f"{mailbox_prefix}-0-imap_password"] = "stolen-imap-not-secret"
    posted[f"{vpbx_prefix}-0-extension"] = "999"
    posted[f"{vpbx_prefix}-0-clear_uis_webrtc_token"] = "on"

    tampered = client.post(url, posted)

    _assert_admin_post_redirects(tampered)
    mailbox.refresh_from_db()
    vpbx.refresh_from_db()
    assert mailbox.imap_user == "new@hoocon.ru"
    assert mailbox.imap_password_plain == "initial-imap-not-secret"
    assert vpbx.extension == "309"
    assert vpbx.uis_webrtc_token_plain == "initial-webrtc-secret"

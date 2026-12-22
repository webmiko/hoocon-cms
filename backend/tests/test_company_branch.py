"""Филиал внутри карточки фирмы: свои реквизиты для КП и кабинета."""

from __future__ import annotations

import io
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.test import Client as HttpClient
from django.urls import reverse
from rest_framework.test import APIClient

from accounts.roles import GROUP_MANAGER
from accounts.services import ensure_staff_groups
from crm.company import merge_companies
from crm.models import Client, Company, CompanyBranch, CompanyMember, Quote, QuoteItem, QuoteStatus
from crm.quote_pdf import render_quote_pdf
from tests.quote_pdf_text import pdf_text
from tests.test_account_api import _register

User = get_user_model()


def _manager(name: str):
    ensure_staff_groups()
    user = User.objects.create_user(username=name, email=f"{name}@example.com", password="password12", is_staff=True)
    user.groups.add(Group.objects.get(name=GROUP_MANAGER))
    return user


def _firm_with_branch() -> tuple[Company, CompanyBranch, Client, Client]:
    head = Company.objects.create(
        name="ООО Неватом",
        inn="5402170450",
        legal_address="Новосибирск, Выборная, 141",
        phone="+7 804 700-14-00",
    )
    branch = CompanyBranch.objects.create(
        company=head,
        name="ООО Неватом Поволжье",
        inn="6317162548",
        legal_address="Самара, Заводская, 11Д",
        phone="+7 (846) 267-34-46",
        city="Самара",
    )
    hq_person = Client.objects.create(
        name="Самойлов",
        email="nsk@nevatom.test",
        company=head.name,
        company_ref=head,
    )
    branch_person = Client.objects.create(
        name="Павленко",
        email="samara@nevatom.test",
        company=head.name,
        company_ref=head,
        branch=branch,
    )
    return head, branch, hq_person, branch_person


def _quote_for(person: Client) -> Quote:
    quote = Quote.objects.create(client=person, status=QuoteStatus.DRAFT, vat_rate=Decimal("22.00"))
    QuoteItem.objects.create(quote=quote, sku_code="DA3FU24-D", quantity=1, unit_price=Decimal("1000.00"))
    return quote


@pytest.mark.django_db
def test_quote_for_branch_person_prints_branch_inn_not_head_office() -> None:
    """КП человеку филиала печатает ИНН и адрес филиала, а не головной фирмы."""
    _head, branch, _hq, person = _firm_with_branch()
    text = " ".join(pdf_text(render_quote_pdf(_quote_for(person))).split())
    assert f"Для {branch.name}" in text
    assert "ИНН 6317162548" in text
    assert "Самара, Заводская, 11Д" in text
    assert "5402170450" not in text
    assert "Новосибирск, Выборная, 141" not in text


@pytest.mark.django_db
def test_quote_for_head_office_person_keeps_head_requisites() -> None:
    """Человек без филиала по-прежнему получает реквизиты головной карточки."""
    head, _branch, person, _branch_person = _firm_with_branch()
    text = " ".join(pdf_text(render_quote_pdf(_quote_for(person))).split())
    assert f"Для {head.name}" in text
    assert "ИНН 5402170450" in text
    assert "Новосибирск, Выборная, 141" in text
    assert "6317162548" not in text


@pytest.mark.django_db
def test_cabinet_shows_branch_requisites_only_after_confirmation() -> None:
    """Кабинет отдаёт ИНН филиала подтверждённому сотруднику и прячет его до подтверждения."""
    from sitesettings.models import SiteSettings

    site = SiteSettings.load()
    site.cabinet_enabled = True
    site.save()

    _head, branch, _hq, person = _firm_with_branch()
    api = _register(APIClient(), person.email)
    hidden = api.get("/api/account/company/").json()
    assert hidden["inn"] == ""
    assert hidden["legal_address"] == ""

    CompanyMember.objects.filter(client=person).update(is_confirmed=True)
    shown = api.get("/api/account/company/").json()
    assert shown["name"] == branch.name
    assert shown["inn"] == branch.inn
    assert shown["legal_address"] == branch.legal_address
    assert shown["inn"] != "5402170450"


@pytest.mark.django_db
def test_foreign_branch_is_rejected_and_does_not_move_the_person() -> None:
    """Филиал чужой фирмы нельзя повесить на человека: карточка фирмы не меняется."""
    head, _branch, person, _other = _firm_with_branch()
    stranger = Company.objects.create(name="Чужая фирма", inn="7700000001")
    foreign = CompanyBranch.objects.create(company=stranger, name="Чужой филиал", inn="7700000002")

    person.branch = foreign
    with pytest.raises(ValidationError):
        person.full_clean()

    Client.objects.filter(pk=person.pk).update(branch=foreign)
    person.refresh_from_db()
    person.save()
    person.refresh_from_db()
    assert person.company_ref_id == head.pk
    assert person.branch_id is None


@pytest.mark.django_db
def test_merge_moves_branches_and_their_people() -> None:
    """Слияние фирм переносит филиал: иначе удаление исходной карточки стёрло бы его."""
    target = Company.objects.create(name="Головная")
    source = Company.objects.create(name="Дубль головной")
    branch = CompanyBranch.objects.create(company=source, name="Поволжье", inn="6317162548")
    person = Client.objects.create(
        name="Павленко",
        email="merge-branch@nevatom.test",
        company=source.name,
        company_ref=source,
        branch=branch,
    )

    merge_companies(target, [source])

    branch.refresh_from_db()
    person.refresh_from_db()
    assert not Company.objects.filter(pk=source.pk).exists()
    assert branch.company_id == target.pk
    assert person.company_ref_id == target.pk
    assert person.branch_id == branch.pk


@pytest.mark.django_db
def test_manager_finds_firm_by_branch_inn_and_sees_branches_on_the_card() -> None:
    """Поиск в «Клиентах» находит фирму по ИНН филиала, на карточке есть таблица филиалов."""
    manager = _manager("branch-mgr")
    head, branch, _hq, _person = _firm_with_branch()
    head.assignee = manager
    head.save(update_fields=["assignee"])

    http = HttpClient()
    http.force_login(manager)
    listing = http.get(reverse("admin:crm_company_changelist"), {"q": branch.inn})
    assert listing.status_code == 200
    body = listing.content.decode()
    assert head.name in body

    card = http.get(reverse("admin:crm_company_change", args=[head.pk]))
    assert card.status_code == 200
    html = card.content.decode()
    assert "Филиалы" in html
    assert branch.name in html
    assert branch.inn in html


@pytest.mark.django_db
def test_manager_cannot_open_colleague_firm_to_edit_its_branch() -> None:
    """Чужая фирма не открывается, поэтому её филиал менеджер править не может."""
    owner = _manager("branch-owner")
    stranger = _manager("branch-stranger")
    head, _branch, _hq, _person = _firm_with_branch()
    head.assignee = owner
    head.save(update_fields=["assignee"])

    http = HttpClient()
    http.force_login(stranger)
    response = http.get(reverse("admin:crm_company_change", args=[head.pk]))
    assert response.status_code in (302, 403, 404)


@pytest.mark.django_db
def test_cabinet_returns_canonical_company_name_over_drifted_text() -> None:
    """Кабинет показывает каноническое имя карточки, даже если текст у клиента отличается."""
    from sitesettings.models import SiteSettings

    site = SiteSettings.load()
    site.cabinet_enabled = True
    site.save()

    person = Client.objects.create(name="Иван", email="canon@acme.test", company="ООО Акме")
    org = Company.objects.get(pk=person.company_ref_id)
    org.name = "ООО «Акме»"
    org.save()
    assert person.company == "ООО Акме"
    CompanyMember.objects.filter(company=org, client=person).update(is_confirmed=True)

    api = _register(APIClient(), person.email)
    data = api.get("/api/account/company/").json()
    assert data["name"] == "ООО «Акме»"


@pytest.mark.django_db
def test_branch_without_company_is_a_validation_error() -> None:
    """Филиал без выбранной компании не сохраняется: сначала нужна фирма-владелец."""
    head = Company.objects.create(name="Головная фирма")
    branch = CompanyBranch.objects.create(company=head, name="Филиал")
    person = Client(email="no-company@test.test", name="Иван", branch=branch, company_ref=None)
    with pytest.raises(ValidationError) as excinfo:
        person.full_clean()
    assert "branch" in excinfo.value.message_dict


@pytest.mark.django_db
def test_inline_client_with_branch_on_company_card_still_saves() -> None:
    """В инлайне «Люди» карточки компании человек с филиалом сохраняется — компания известна."""
    manager = _manager("inline-branch-mgr")
    head = Company.objects.create(name="Головная для инлайна")
    head.assignee = manager
    head.save(update_fields=["assignee"])
    branch = CompanyBranch.objects.create(company=head, name="Инлайн-филиал", inn="6317162548")

    http = HttpClient()
    http.force_login(manager)
    payload = {
        "name": head.name,
        "branches-TOTAL_FORMS": "1",
        "branches-INITIAL_FORMS": "1",
        "branches-0-id": str(branch.pk),
        "branches-0-name": branch.name,
        "branches-0-inn": branch.inn,
        "clients-TOTAL_FORMS": "1",
        "clients-INITIAL_FORMS": "0",
        "clients-0-name": "Новый человек",
        "clients-0-email": "inline-person@test.test",
        "clients-0-branch": str(branch.pk),
        "planned_touches-TOTAL_FORMS": "0",
        "planned_touches-INITIAL_FORMS": "0",
        "members-TOTAL_FORMS": "0",
        "members-INITIAL_FORMS": "0",
    }
    response = http.post(reverse("admin:crm_company_change", args=[head.pk]), payload)
    assert response.status_code == 302
    person = Client.objects.get(email="inline-person@test.test")
    assert person.branch_id == branch.pk
    assert person.company_ref_id == head.pk


@pytest.mark.django_db
def test_attach_branch_fills_empty_fields_without_overwriting() -> None:
    """Повторный «филиал» с тем же именем дополняет пустые реквизиты и не трогает заполненные."""
    from crm.company_match import attach_branch_from_intake

    parent = Company.objects.create(name="Неватом")
    branch = CompanyBranch.objects.create(company=parent, name="Неватом Поволжье", inn="6317162548")

    updated = attach_branch_from_intake(
        parent,
        name="Неватом Поволжье",
        inn="7707083893",
        legal_address="Самара, Заводская, 11Д",
        phone="+7 846 267-34-46",
    )
    updated.refresh_from_db()
    assert updated.pk == branch.pk
    assert updated.inn == "6317162548"
    assert updated.legal_address == "Самара, Заводская, 11Д"
    assert updated.phone == "+7 846 267-34-46"


@pytest.mark.django_db
def test_cabinet_quote_pdf_hides_requisites_until_membership_confirmed() -> None:
    """КП из кабинета без подтверждения — без ИНН и адреса; после подтверждения — с ними."""
    from sitesettings.models import SiteSettings

    site = SiteSettings.load()
    site.cabinet_enabled = True
    site.save()

    _head, branch, _hq, person = _firm_with_branch()
    quote = _quote_for(person)
    quote.status = QuoteStatus.SENT
    quote.number = "КП-ТЕСТ"
    quote.save(update_fields=["status", "number"])

    def _pdf(api_client: APIClient) -> str:
        response = api_client.get(f"/api/account/quotes/{quote.pk}/pdf/")
        payload = b"".join(response.streaming_content) if response.streaming else response.content
        return " ".join(pdf_text(io.BytesIO(payload)).split())

    api = _register(APIClient(), person.email)
    hidden = _pdf(api)
    assert "6317162548" not in hidden
    assert "Самара, Заводская, 11Д" not in hidden

    CompanyMember.objects.filter(client=person).update(is_confirmed=True)
    api = _register(APIClient(), person.email)
    shown = _pdf(api)
    assert "ИНН 6317162548" in shown
    assert "Самара, Заводская, 11Д" in shown


@pytest.mark.django_db
def test_quote_document_download_and_zip_hide_requisites_until_confirmed() -> None:
    """Выданное КП в «Документах» кабинета: до подтверждения — без ИНН и адреса филиала."""
    import zipfile as zipfile_module

    from crm.quote_docs import ensure_quote_pdf_document
    from sitesettings.models import SiteSettings

    site = SiteSettings.load()
    site.cabinet_enabled = True
    site.save()

    _head, branch, _hq, person = _firm_with_branch()
    quote = _quote_for(person)
    quote.status = QuoteStatus.SENT
    quote.number = "КП-АРХИВ"
    quote.save(update_fields=["status", "number"])
    document = ensure_quote_pdf_document(quote)

    def _pdf_texts(api_client: APIClient) -> tuple[str, str]:
        single = api_client.get(f"/api/account/documents/{document.pk}/download/")
        payload = b"".join(single.streaming_content) if single.streaming else single.content
        single_text = " ".join(pdf_text(io.BytesIO(payload)).split())
        archive = api_client.get("/api/account/documents/zip/")
        zipped = b"".join(archive.streaming_content) if archive.streaming else archive.content
        zip_text = ""
        with zipfile_module.ZipFile(io.BytesIO(zipped)) as zf:
            for entry in zf.namelist():
                if entry.lower().endswith(".pdf"):
                    zip_text = " ".join(pdf_text(io.BytesIO(zf.read(entry))).split())
                    break
        return single_text, zip_text

    api = _register(APIClient(), person.email)
    single_hidden, zip_hidden = _pdf_texts(api)
    assert "6317162548" not in single_hidden
    assert "Самара, Заводская, 11Д" not in single_hidden
    assert "6317162548" not in zip_hidden
    assert "Самара, Заводская, 11Д" not in zip_hidden

    CompanyMember.objects.filter(client=person).update(is_confirmed=True)
    api = _register(APIClient(), person.email)
    single_shown, zip_shown = _pdf_texts(api)
    assert "ИНН 6317162548" in single_shown
    assert "Самара, Заводская, 11Д" in single_shown
    assert "ИНН 6317162548" in zip_shown
    assert "Самара, Заводская, 11Д" in zip_shown


@pytest.mark.django_db
def test_orphan_quote_pdf_hidden_until_membership_confirmed() -> None:
    """Осиротевший PDF КП: до подтверждения — 404 и пропуск в архиве, после — доступен."""
    import zipfile as zipfile_module

    from crm.quote_docs import ensure_quote_pdf_document
    from sitesettings.models import SiteSettings

    site = SiteSettings.load()
    site.cabinet_enabled = True
    site.save()

    _head, branch, _hq, person = _firm_with_branch()
    quote = _quote_for(person)
    quote.status = QuoteStatus.SENT
    quote.number = "КП-ОСИРОТ"
    quote.save(update_fields=["status", "number"])
    document = ensure_quote_pdf_document(quote)
    document_pk = document.pk
    branch_inn = branch.inn
    assert branch_inn

    api = _register(APIClient(), person.email)
    url = f"/api/account/documents/{document_pk}/download/"
    first = api.get(url)
    assert first.status_code == 200

    quote.delete()
    document.refresh_from_db()
    assert document.quote_id is None

    hidden = api.get(url)
    assert hidden.status_code == 404
    archive = api.get("/api/account/documents/zip/")
    assert archive.status_code == 200
    zipped = b"".join(archive.streaming_content) if archive.streaming else archive.content
    with zipfile_module.ZipFile(io.BytesIO(zipped)) as zf:
        names = zf.namelist()
    assert document.title not in names

    CompanyMember.objects.filter(client=person).update(is_confirmed=True)
    api = _register(APIClient(), person.email)
    shown = api.get(url)
    assert shown.status_code == 200
    payload = b"".join(shown.streaming_content) if shown.streaming else shown.content
    assert branch_inn in " ".join(pdf_text(io.BytesIO(payload)).split())
    archive = api.get("/api/account/documents/zip/")
    zipped = b"".join(archive.streaming_content) if archive.streaming else archive.content
    with zipfile_module.ZipFile(io.BytesIO(zipped)) as zf:
        assert document.title in zf.namelist()

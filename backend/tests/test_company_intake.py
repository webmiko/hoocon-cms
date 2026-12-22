"""Новая фирма: дубль по ИНН или контактам, похожее имя — вопрос про филиал."""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.urls import reverse

from crm.client_import import import_clients_xlsx, preview_client_import
from crm.company_match import check_company_intake
from crm.models import Client, Company, CompanyBranch, CompanyMember
from tests.test_client_import import HEADERS, _upload, _xlsx

User = get_user_model()


@pytest.mark.django_db
def test_same_inn_is_an_existing_company() -> None:
    """Тот же ИНН — это уже заведённая компания, даже если название другое."""
    Company.objects.create(name="ООО Ромашка", inn="7707083893", phone="+7 495 111-11-11")
    check = check_company_intake(name="Ромашка-Сервис", inn="7707083893")
    assert check.exists
    assert check.match is not None
    assert check.match.company.name == "ООО Ромашка"


@pytest.mark.django_db
def test_same_phone_is_an_existing_company() -> None:
    """Тот же телефон — компания уже есть."""
    Company.objects.create(name="ООО Ромашка", phone="+7 495 111-11-11")
    check = check_company_intake(name="Другое имя", phone="8 495 111-11-11")
    assert check.exists


@pytest.mark.django_db
def test_similar_name_with_other_inn_and_phone_asks() -> None:
    """Похожее название при других ИНН и телефоне само карточку не склеивает."""
    Company.objects.create(name="Неватом", inn="5402170450", phone="+7 804 700-14-00")
    check = check_company_intake(
        name="Неватом Поволжье",
        inn="6317162548",
        phone="+7 846 267-34-46",
    )
    assert check.needs_choice
    assert check.match is not None
    assert check.match.company.name == "Неватом"


def _company_add_payload(**extra: str) -> dict[str, str]:
    payload = {
        "name": "",
        "inn": "",
        "phone": "",
        "email": "",
        "branches-TOTAL_FORMS": "0",
        "branches-INITIAL_FORMS": "0",
        "clients-TOTAL_FORMS": "0",
        "clients-INITIAL_FORMS": "0",
        "planned_touches-TOTAL_FORMS": "0",
        "planned_touches-INITIAL_FORMS": "0",
        "members-TOTAL_FORMS": "0",
        "members-INITIAL_FORMS": "0",
    }
    payload.update(extra)
    return payload


@pytest.mark.django_db
def test_company_add_refuses_an_existing_inn(client) -> None:
    """Ручное добавление фирмы с уже известным ИНН не создаёт вторую карточку."""
    admin = User.objects.create_superuser("intake-admin", "intake@example.com", "password12")
    client.force_login(admin)
    Company.objects.create(name="ООО Ромашка", inn="7707083893")
    response = client.post(
        reverse("admin:crm_company_add"),
        _company_add_payload(name="Ромашка новая", inn="7707083893"),
    )
    assert response.status_code == 200
    assert "Уже есть такая компания" in response.content.decode()
    assert Company.objects.filter(name="Ромашка новая").count() == 0


@pytest.mark.django_db
def test_company_add_asks_when_the_name_is_similar(client) -> None:
    """Похожее имя без ответа не сохраняется: нужен выбор «отдельная» или «филиал»."""
    admin = User.objects.create_superuser("intake-ask", "intake-ask@example.com", "password12")
    client.force_login(admin)
    Company.objects.create(name="Неватом", inn="5402170450", phone="+7 804 700-14-00")
    response = client.post(
        reverse("admin:crm_company_add"),
        _company_add_payload(name="Неватом Поволжье", inn="6317162548", phone="+7 846 267-34-46"),
    )
    assert response.status_code == 200
    assert "отдельная компания или филиал" in response.content.decode().casefold()
    assert Company.objects.filter(name="Неватом Поволжье").count() == 0


@pytest.mark.django_db
def test_company_add_branch_choice_writes_a_branch(client) -> None:
    """Выбор «филиал» кладёт новое юрлицо внутрь найденной компании."""
    admin = User.objects.create_superuser("intake-branch", "intake-branch@example.com", "password12")
    client.force_login(admin)
    parent = Company.objects.create(name="Неватом", inn="5402170450", phone="+7 804 700-14-00")
    response = client.post(
        reverse("admin:crm_company_add"),
        _company_add_payload(
            name="Неватом Поволжье",
            inn="6317162548",
            phone="+7 846 267-34-46",
            intake_decision="branch",
        ),
    )
    assert response.status_code == 302
    assert response.url == reverse("admin:crm_company_change", args=[parent.pk])
    assert Company.objects.filter(name="Неватом Поволжье").count() == 0
    branch = CompanyBranch.objects.get(company=parent, name="Неватом Поволжье")
    assert branch.inn == "6317162548"


@pytest.mark.django_db
def test_client_add_refuses_a_company_that_already_has_this_phone(client) -> None:
    """Новый человек с телефоном уже известной фирмы не создаёт вторую компанию."""
    admin = User.objects.create_superuser("intake-person", "intake-person@example.com", "password12")
    client.force_login(admin)
    Company.objects.create(name="ООО Ромашка", phone="+7 495 111-11-11")
    response = client.post(
        reverse("admin:crm_client_add"),
        {
            "email": "new-person@example.com",
            "name": "Анна",
            "phone": "+7 495 111-11-11",
            "company": "Ромашка-Сервис",
            "is_active": "on",
        },
    )
    assert response.status_code == 200
    assert "Уже есть такая компания" in response.content.decode()
    assert Client.objects.filter(email="new-person@example.com").count() == 0


@pytest.mark.django_db
def test_import_asks_before_creating_a_lookalike_company() -> None:
    """Excel с похожим названием и другими реквизитами сначала спрашивает, а не создаёт фирму."""
    Company.objects.create(name="Неватом", inn="5402170450", phone="+7 804 700-14-00")
    rows = [
        HEADERS,
        ["Неватом Поволжье", "6317162548", "Самара", "Павленко", "samara@nevatom.test", "+7 846 267-34-46", ""],
    ]
    questions = preview_client_import(_xlsx(rows))
    assert questions and questions[0]["existing"] == "Неватом"
    report = import_clients_xlsx(_xlsx(rows))
    assert report.created == 0
    assert Company.objects.filter(name="Неватом Поволжье").count() == 0
    assert Client.objects.filter(email="samara@nevatom.test").count() == 0


@pytest.mark.django_db
def test_import_branch_decision_creates_a_branch_and_the_person() -> None:
    """Ответ «филиал» в Excel создаёт филиал и вешает на него контакт."""
    parent = Company.objects.create(name="Неватом", inn="5402170450", phone="+7 804 700-14-00")
    report = import_clients_xlsx(
        _xlsx(
            [
                HEADERS,
                [
                    "Неватом Поволжье",
                    "6317162548",
                    "Самара",
                    "Павленко",
                    "samara@nevatom.test",
                    "+7 846 267-34-46",
                    "",
                ],
            ],
        ),
        decisions={"2": "branch"},
    )
    assert report.created == 1
    person = Client.objects.get(email="samara@nevatom.test")
    assert person.company_ref_id == parent.pk
    assert person.branch is not None
    assert person.branch.inn == "6317162548"
    assert Company.objects.count() == 1


@pytest.mark.django_db
def test_import_admin_shows_the_branch_question(client) -> None:
    """Загрузка Excel с похожим названием открывает вопрос, а не сразу пишет карточки."""
    admin = User.objects.create_superuser("intake-xlsx", "intake-xlsx@example.com", "password12")
    client.force_login(admin)
    Company.objects.create(name="Неватом", inn="5402170450", phone="+7 804 700-14-00")
    response = client.post(
        reverse("admin:crm_client_import_clients"),
        {
            "file": _upload(
                [
                    HEADERS,
                    [
                        "Неватом Поволжье",
                        "6317162548",
                        "Самара",
                        "Павленко",
                        "samara@nevatom.test",
                        "+7 846 267-34-46",
                        "",
                    ],
                ],
            ),
        },
    )
    assert response.status_code == 200
    html = response.content.decode()
    assert "Отдельная компания" in html
    assert "Филиал" in html
    assert Client.objects.filter(email="samara@nevatom.test").count() == 0


# ---------- Ревью-регрессии: граница доверия, индекс, одноимённые фирмы ----------


def _staff(name: str, group: str):
    from accounts.services import ensure_staff_groups

    ensure_staff_groups()
    user = User.objects.create_user(username=name, email=f"{name}@example.com", password="password12", is_staff=True)
    user.groups.add(Group.objects.get(name=group))
    return user


def _owned_firm(owner, **kwargs) -> Company:
    org = Company.objects.create(**kwargs)
    org.assignee = owner
    org.save(update_fields=["assignee"])
    return org


@pytest.mark.django_db
def test_stranger_manager_cannot_attach_branch_to_colleague_firm(client) -> None:
    """Чужой менеджер не добавляет филиал в фирму коллеги: ни названия в HTML, ни записи."""
    from accounts.roles import GROUP_MANAGER

    owner = _staff("intake-own1", GROUP_MANAGER)
    stranger = _staff("intake-str1", GROUP_MANAGER)
    parent = _owned_firm(owner, name="Неватом", inn="5402170450", phone="+7 804 700-14-00")
    client.force_login(stranger)
    response = client.post(
        reverse("admin:crm_company_add"),
        _company_add_payload(
            name="Неватом Поволжье",
            inn="6317162548",
            phone="+7 846 267-34-46",
            intake_decision="branch",
        ),
    )
    assert response.status_code == 200
    html = response.content.decode()
    assert f"«{parent.name}»" not in html
    assert CompanyBranch.objects.filter(company=parent).count() == 0
    assert Company.objects.filter(name="Неватом Поволжье").count() == 0


@pytest.mark.django_db
def test_owner_manager_attaches_branch_to_own_firm(client) -> None:
    """Ответственный менеджер добавляет филиал в свою фирму — карточка сохраняется."""
    from accounts.roles import GROUP_MANAGER

    owner = _staff("intake-own2", GROUP_MANAGER)
    parent = _owned_firm(owner, name="Неватом", inn="5402170450", phone="+7 804 700-14-00")
    client.force_login(owner)
    response = client.post(
        reverse("admin:crm_company_add"),
        _company_add_payload(
            name="Неватом Поволжье",
            inn="6317162548",
            phone="+7 846 267-34-46",
            intake_decision="branch",
        ),
    )
    assert response.status_code == 302
    assert CompanyBranch.objects.filter(company=parent, name="Неватом Поволжье").exists()


@pytest.mark.django_db
def test_unassigned_firm_accepts_a_branch_from_any_manager(client) -> None:
    """Свободная фирма (без ответственного) принимает филиал от любого менеджера."""
    from accounts.roles import GROUP_MANAGER

    stranger = _staff("intake-free", GROUP_MANAGER)
    parent = Company.objects.create(name="Неватом", inn="5402170450", phone="+7 804 700-14-00")
    client.force_login(stranger)
    response = client.post(
        reverse("admin:crm_company_add"),
        _company_add_payload(
            name="Неватом Поволжье",
            inn="6317162548",
            phone="+7 846 267-34-46",
            intake_decision="branch",
        ),
    )
    assert response.status_code == 302
    assert CompanyBranch.objects.filter(company=parent, name="Неватом Поволжье").exists()


@pytest.mark.django_db
def test_analyst_gets_403_on_intake_surfaces(client) -> None:
    """Аналитик — view-only: добавление фирмы, человека и загрузка Excel закрыты."""
    from accounts.roles import GROUP_ANALYST

    analyst = _staff("intake-analyst", GROUP_ANALYST)
    client.force_login(analyst)
    assert client.get(reverse("admin:crm_company_add")).status_code == 403
    assert client.get(reverse("admin:crm_client_add")).status_code == 403
    assert client.get(reverse("admin:crm_client_import_clients")).status_code == 403


@pytest.mark.django_db
def test_stranger_manager_cannot_branch_a_person_into_colleague_firm(client) -> None:
    """Карточка человека с выбором «филиал» чужой фирмы не создаёт ни филиал, ни клиента."""
    from accounts.roles import GROUP_MANAGER

    owner = _staff("intake-own3", GROUP_MANAGER)
    stranger = _staff("intake-str3", GROUP_MANAGER)
    parent = _owned_firm(owner, name="Неватом", inn="5402170450", phone="+7 804 700-14-00")
    client.force_login(stranger)
    response = client.post(
        reverse("admin:crm_client_add"),
        {
            "email": "samara@nevatom.test",
            "name": "Павленко",
            "phone": "+7 846 267-34-46",
            "company": "Неватом Поволжье",
            "is_active": "on",
            "intake_decision": "branch",
        },
    )
    assert response.status_code == 200
    assert CompanyBranch.objects.filter(company=parent).count() == 0
    assert Client.objects.filter(email="samara@nevatom.test").count() == 0


@pytest.mark.django_db
def test_import_preview_hides_colleague_firm_and_offers_skip(client) -> None:
    """Превью импорта для чужой фирмы: без названия, без «филиала», есть «отдельная» и «пропустить»."""
    from accounts.roles import GROUP_MANAGER

    owner = _staff("intake-own4", GROUP_MANAGER)
    stranger = _staff("intake-str4", GROUP_MANAGER)
    parent = _owned_firm(owner, name="Неватом", inn="5402170450", phone="+7 804 700-14-00")
    rows = [
        HEADERS,
        ["Неватом Поволжье", "6317162548", "Самара", "Павленко", "samara@nevatom.test", "+7 846 267-34-46", ""],
    ]
    questions = preview_client_import(_xlsx(rows), viewer=stranger)
    assert questions
    assert questions[0]["existing"] == ""
    assert questions[0]["existing_id"] == ""
    assert questions[0]["can_attach_branch"] == ""

    client.force_login(stranger)
    response = client.post(reverse("admin:crm_client_import_clients"), {"file": _upload(rows)})
    assert response.status_code == 200
    html = response.content.decode()
    assert f"«{parent.name}»" not in html
    assert 'value="branch"' not in html
    assert 'value="separate"' in html
    assert 'value="skip"' in html
    assert "закреплена за коллегой" in html


def _confirm_import(client_http, rows, decisions: dict[str, str]) -> None:
    """Upload once for the token, then confirm with the given decisions."""
    first = client_http.post(reverse("admin:crm_client_import_clients"), {"file": _upload(rows)})
    html = first.content.decode()
    marker = 'name="import_token" value="'
    token = html.split(marker, 1)[1].split('"', 1)[0]
    payload: dict[str, str] = {"import_token": token}
    payload.update(decisions)
    client_http.post(reverse("admin:crm_client_import_clients"), payload)


@pytest.mark.django_db
def test_forged_branch_decision_on_colleague_firm_is_a_row_error(client) -> None:
    """Подделанный POST с «филиал» чужой фирмы отклоняется: ни филиала, ни клиента."""
    from accounts.roles import GROUP_MANAGER

    owner = _staff("intake-own5", GROUP_MANAGER)
    stranger = _staff("intake-str5", GROUP_MANAGER)
    parent = _owned_firm(owner, name="Неватом", inn="5402170450", phone="+7 804 700-14-00")
    rows = [
        HEADERS,
        ["Неватом Поволжье", "6317162548", "Самара", "Павленко", "samara@nevatom.test", "+7 846 267-34-46", ""],
    ]
    client.force_login(stranger)
    _confirm_import(client, rows, {"decision_2": "branch"})
    assert CompanyBranch.objects.filter(company=parent).count() == 0
    assert Client.objects.filter(email="samara@nevatom.test").count() == 0


@pytest.mark.django_db
def test_import_inn_of_colleague_firm_is_rejected_without_mutation(client) -> None:
    """Строка с ИНН чужой фирмы — ошибка строки: фирма не меняется, клиент и член не создаются."""
    from accounts.roles import GROUP_MANAGER

    owner = _staff("intake-own6", GROUP_MANAGER)
    stranger = _staff("intake-str6", GROUP_MANAGER)
    parent = _owned_firm(owner, name="ООО Ромашка", inn="7707083893")
    rows = [
        HEADERS,
        ["Ромашка-Сервис", "7707083893", "Москва, иной адрес", "Анна", "anna@romashka.test", "+7 495 000-00-00", ""],
    ]
    client.force_login(stranger)
    _upload_and_finish(client, rows)
    parent.refresh_from_db()
    assert parent.legal_address == ""
    assert Client.objects.filter(email="anna@romashka.test").count() == 0
    assert CompanyMember.objects.filter(company=parent).count() == 0


def _upload_and_finish(client_http, rows) -> None:
    """Upload a workbook with no look-alike questions (or skip them) to the end."""
    first = client_http.post(reverse("admin:crm_client_import_clients"), {"file": _upload(rows)})
    html = first.content.decode()
    if 'name="import_token"' not in html:
        return
    marker = 'name="import_token" value="'
    token = html.split(marker, 1)[1].split('"', 1)[0]
    client_http.post(reverse("admin:crm_client_import_clients"), {"import_token": token})


@pytest.mark.django_db
def test_import_exact_name_of_colleague_firm_is_rejected(client) -> None:
    """Строка с точным названием чужой фирмы («АБС», короткий ключ) — ошибка строки без мутаций."""
    from accounts.roles import GROUP_MANAGER

    owner = _staff("intake-own7", GROUP_MANAGER)
    stranger = _staff("intake-str7", GROUP_MANAGER)
    parent = _owned_firm(owner, name="АБС")
    rows = [
        HEADERS,
        ["АБС", "", "", "Анна", "anna@abs.test", "", ""],
    ]
    client.force_login(stranger)
    _upload_and_finish(client, rows)
    parent.refresh_from_db()
    assert Client.objects.filter(email="anna@abs.test").count() == 0
    assert parent.city == ""


@pytest.mark.django_db
def test_reupload_with_existing_email_does_not_mutate_colleague_firm(client) -> None:
    """Повторная загрузка базовой подборки не дописывает город и нишу в чужую фирму."""
    from accounts.roles import GROUP_MANAGER

    owner = _staff("intake-own8", GROUP_MANAGER)
    stranger = _staff("intake-str8", GROUP_MANAGER)
    parent = _owned_firm(owner, name="ООО Ромашка")
    Client.objects.create(
        name="Анна",
        email="anna@romashka.test",
        company=parent.name,
        company_ref=parent,
        assignee=owner,
    )
    rows = [
        ["Компания", "Город", "Сайт", "Телефон", "Email", "Профиль", "Регион", "Релевантность", "Ниша hoocon"],
        [
            "ООО Ромашка",
            "Казань",
            "romashka.test",
            "+7 495 000-00-00",
            "anna@romashka.test",
            "",
            "Поволжье",
            "Высокая",
            "",
        ],
    ]
    client.force_login(stranger)
    _upload_and_finish(client, rows)
    parent.refresh_from_db()
    assert parent.city == ""
    assert parent.website == ""


@pytest.mark.django_db
def test_preview_query_count_does_not_depend_on_rows() -> None:
    """Превью 15 строк — константное число запросов: один пакетный индекс вместо скана на строку."""
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    for idx in range(15):
        Company.objects.create(name=f"Сидоров {idx} группа", inn="")
    rows = [HEADERS]
    for idx in range(15):
        rows.append([f"Свежая {idx} компания", "", "", "Контакт", f"fresh{idx}@test.test", "", ""])
    with CaptureQueriesContext(connection) as captured:
        preview_client_import(_xlsx(rows))
    assert len(captured.captured_queries) <= 6


@pytest.mark.django_db
def test_import_prefetches_company_tables_once() -> None:
    """Импорт 15 строк читает филиалы и телефоны компаний один раз, а не на каждую строку."""
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    for idx in range(15):
        Company.objects.create(name=f"Петров {idx} трейд")
    rows = [HEADERS]
    for idx in range(15):
        rows.append([f"Новая {idx} фирма", "", "", "Контакт", f"new{idx}@test.test", "", ""])
    with CaptureQueriesContext(connection) as captured:
        import_clients_xlsx(_xlsx(rows))
    branch_selects = [
        q["sql"]
        for q in captured.captured_queries
        if q["sql"].upper().startswith("SELECT") and "crm_companybranch" in q["sql"]
    ]
    phone_batch_selects = [
        q["sql"]
        for q in captured.captured_queries
        if q["sql"].upper().startswith("SELECT") and "crm_companyphone" in q["sql"] and " IN " in q["sql"].upper()
    ]
    assert len(branch_selects) <= 1
    assert len(phone_batch_selects) <= 1


@pytest.mark.django_db
def test_person_phone_is_a_question_not_a_duplicate() -> None:
    """Телефон контакта (не фирмы) — это вопрос «отдельная или филиал», а не «уже есть»."""
    org = Company.objects.create(name="Старая Фирма")
    Client.objects.create(
        name="Иван",
        email="ivan@personal.test",
        phone="+7 999 111-22-33",
        company=org.name,
        company_ref=org,
    )
    check = check_company_intake(name="Тандем Строй", phone="+7 999 111-22-33")
    assert check.needs_choice
    assert not check.exists
    assert check.match is not None
    assert check.match.reason == "person_contact"


@pytest.mark.django_db
def test_person_email_is_a_question_not_a_duplicate() -> None:
    """Почта контакта (не фирмы) — тоже вопрос, а не блокирующий дубль."""
    org = Company.objects.create(name="Старая Фирма")
    Client.objects.create(
        name="Иван",
        email="ivan@personal.test",
        phone="",
        company=org.name,
        company_ref=org,
    )
    check = check_company_intake(name="Тандем Строй", email="ivan@personal.test")
    assert check.needs_choice
    assert check.match is not None
    assert check.match.reason == "person_contact"


@pytest.mark.django_db
def test_cli_imports_lookalike_as_separate_company_by_default(tmp_path) -> None:
    """CLI без флагов: похожее название заводится отдельной компанией, а не теряется в ошибках."""
    from django.core.management import call_command

    Company.objects.create(name="Неватом", inn="5402170450", phone="+7 804 700-14-00")
    path = tmp_path / "clients.xlsx"
    path.write_bytes(
        _xlsx(
            [
                HEADERS,
                [
                    "Неватом Поволжье",
                    "6317162548",
                    "Самара",
                    "Павленко",
                    "samara@nevatom.test",
                    "+7 846 267-34-46",
                    "",
                ],
            ],
        ).getvalue(),
    )
    call_command("import_client_workbook", str(path))
    assert Company.objects.filter(name="Неватом Поволжье").exists()
    assert Client.objects.filter(email="samara@nevatom.test").exists()
    assert CompanyBranch.objects.count() == 0


@pytest.mark.django_db
def test_cli_on_similar_branch_attaches_a_branch(tmp_path) -> None:
    """CLI с --on-similar=branch кладёт похожее юрлицо филиалом в найденную фирму."""
    from django.core.management import call_command

    parent = Company.objects.create(name="Неватом", inn="5402170450", phone="+7 804 700-14-00")
    path = tmp_path / "clients.xlsx"
    path.write_bytes(
        _xlsx(
            [
                HEADERS,
                [
                    "Неватом Поволжье",
                    "6317162548",
                    "Самара",
                    "Павленко",
                    "samara@nevatom.test",
                    "+7 846 267-34-46",
                    "",
                ],
            ],
        ).getvalue(),
    )
    call_command("import_client_workbook", str(path), on_similar="branch")
    assert CompanyBranch.objects.filter(company=parent, name="Неватом Поволжье").exists()
    assert not Company.objects.filter(name="Неватом Поволжье").exists()


@pytest.mark.django_db
def test_cli_on_similar_ask_skips_the_row(tmp_path) -> None:
    """CLI с --on-similar=ask не решает за менеджера: строка уходит в ошибки."""
    from io import StringIO

    from django.core.management import call_command

    Company.objects.create(name="Неватом", inn="5402170450", phone="+7 804 700-14-00")
    path = tmp_path / "clients.xlsx"
    path.write_bytes(
        _xlsx(
            [
                HEADERS,
                [
                    "Неватом Поволжье",
                    "6317162548",
                    "Самара",
                    "Павленко",
                    "samara@nevatom.test",
                    "+7 846 267-34-46",
                    "",
                ],
            ],
        ).getvalue(),
    )
    out = StringIO()
    call_command("import_client_workbook", str(path), on_similar="ask", stdout=out)
    assert not Company.objects.filter(name="Неватом Поволжье").exists()
    assert not Client.objects.filter(email="samara@nevatom.test").exists()
    assert "с ошибкой: 1" in out.getvalue()


@pytest.mark.django_db
def test_namesake_company_with_clarified_key_is_allowed(client) -> None:
    """Одноимённая фирма другой формы («АО Меридиан» vs «ООО Меридиан») — отдельная карточка."""
    admin = User.objects.create_superuser("intake-namesake", "namesake@example.com", "password12")
    client.force_login(admin)
    Company.objects.create(name="ООО Меридиан")
    response = client.post(
        reverse("admin:crm_company_add"),
        _company_add_payload(name="АО Меридиан", intake_decision="separate"),
    )
    assert response.status_code == 302
    assert Company.objects.filter(name="АО Меридиан").exists()


@pytest.mark.django_db
def test_namesake_with_identical_key_is_a_clean_validation_error(client) -> None:
    """Точно такое же название — чистая ошибка формы на «name», а не 500 от IntegrityError."""
    admin = User.objects.create_superuser("intake-samekey", "samekey@example.com", "password12")
    client.force_login(admin)
    Company.objects.create(name="ООО Меридиан")
    response = client.post(
        reverse("admin:crm_company_add"),
        _company_add_payload(name="ООО Меридиан", intake_decision="separate"),
    )
    assert response.status_code == 200
    assert "уточните название" in response.content.decode()
    assert Company.objects.filter(name="ООО Меридиан").count() == 1


@pytest.mark.django_db
def test_branch_import_keeps_branch_inn_off_the_head_office() -> None:
    """Филиал из Excel несёт свои реквизиты: ИНН и адрес не копируются на головную фирму."""
    parent = Company.objects.create(name="Неватом", inn="", legal_address="", phone="+7 804 700-14-00")
    report = import_clients_xlsx(
        _xlsx(
            [
                HEADERS,
                [
                    "Неватом Поволжье",
                    "6317162548",
                    "Самара, Заводская, 11Д",
                    "Павленко",
                    "samara@nevatom.test",
                    "+7 846 267-34-46",
                    "",
                ],
            ],
        ),
        decisions={"2": "branch"},
    )
    assert report.created == 1
    parent.refresh_from_db()
    assert parent.inn == ""
    assert parent.legal_address == ""
    branch = CompanyBranch.objects.get(company=parent, name="Неватом Поволжье")
    assert branch.inn == "6317162548"
    assert branch.legal_address == "Самара, Заводская, 11Д"


# ---------- Ревью-регрессии Opus (#1-#11, #14) ----------


@pytest.mark.django_db
def test_client_add_cannot_hijack_colleague_firm_by_text_with_own_ref(client) -> None:
    """#1: company_ref=своя фирма + текст чужой фирмы — блок, без утечки названия."""
    from accounts.roles import GROUP_MANAGER

    owner = _staff("hij-own1", GROUP_MANAGER)
    stranger = _staff("hij-str1", GROUP_MANAGER)
    own = _owned_firm(stranger, name="Своя Фирма", phone="+7 495 111-11-11")
    colleague = _owned_firm(owner, name="ООО Неватом", inn="5402170450")
    client.force_login(stranger)
    response = client.post(
        reverse("admin:crm_client_add"),
        {
            "email": "hijack@test.test",
            "name": "Иван",
            "phone": "+7 495 111-11-11",
            "company": "ооо неватом",
            "company_ref": str(own.pk),
            "is_active": "on",
        },
    )
    assert response.status_code == 200
    html = response.content.decode()
    assert "закреплена за коллегой" in html
    assert "ООО Неватом" not in html
    assert Client.objects.filter(email="hijack@test.test").count() == 0
    assert CompanyMember.objects.filter(company=colleague).count() == 0


def _client_change_payload(page, url) -> dict:
    from tests.admin_form import _admin_change_post

    return _admin_change_post(page, url)


@pytest.mark.django_db
def test_client_change_cannot_repoint_company_text_to_colleague_firm(client) -> None:
    """#2: правка своего контакта с текстом чужой фирмы — ошибка, ссылка не меняется."""
    from accounts.roles import GROUP_MANAGER

    owner = _staff("hij-own2", GROUP_MANAGER)
    stranger = _staff("hij-str2", GROUP_MANAGER)
    colleague = _owned_firm(owner, name="ООО Неватом", inn="5402170450")
    own = _owned_firm(stranger, name="Своя Фирма")
    person = Client.objects.create(
        name="Иван",
        email="repoint@test.test",
        company=own.name,
        company_ref=own,
        assignee=stranger,
    )
    client.force_login(stranger)
    url = reverse("admin:crm_client_change", args=[person.pk])
    payload = _client_change_payload(client, url)
    payload["company"] = "ооо неватом"
    response = client.post(url, payload)
    assert response.status_code == 200
    assert "закреплена за коллегой" in response.content.decode()
    person.refresh_from_db()
    assert person.company_ref_id == own.pk
    assert CompanyMember.objects.filter(company=colleague).count() == 0


@pytest.mark.django_db
def test_client_change_on_card_already_linked_to_colleague_firm_still_saves(client) -> None:
    """#2: заметка на своём контакте, уже привязанном к чужой фирме, сохраняется."""
    from accounts.roles import GROUP_MANAGER

    owner = _staff("hij-own3", GROUP_MANAGER)
    stranger = _staff("hij-str3", GROUP_MANAGER)
    colleague = _owned_firm(owner, name="ООО Неватом", inn="5402170450")
    person = Client.objects.create(
        name="Иван",
        email="linked@test.test",
        company="",
        company_ref=colleague,
        assignee=stranger,
    )
    client.force_login(stranger)
    url = reverse("admin:crm_client_change", args=[person.pk])
    payload = _client_change_payload(client, url)
    payload["notes"] = "просто заметка"
    response = client.post(url, payload)
    assert response.status_code == 302
    person.refresh_from_db()
    assert person.notes == "просто заметка"
    assert person.company_ref_id == colleague.pk


def _base_rows(rows: list[list[object]]) -> list[list[object]]:
    header = ["Компания", "Город", "Сайт", "Телефон", "Email", "Профиль", "Регион", "Релевантность", "Ниша hoocon"]
    return [header, *rows]


@pytest.mark.django_db
def test_branch_import_keeps_profile_off_the_head_office() -> None:
    """#3: строка-филиал не пишет телефон, почту, город, сайт и заметки на головную фирму."""
    parent = Company.objects.create(name="Неватом")
    report = import_clients_xlsx(
        _xlsx(
            _base_rows(
                [
                    [
                        "Неватом Поволжье",
                        "Самара",
                        "nevatom.test",
                        "+7 846 267-34-46",
                        "samara@nevatom.test",
                        "профиль",
                        "Поволжье",
                        "Высокая",
                        "",
                    ],
                ],
            ),
        ),
        decisions={"2": "branch"},
    )
    assert report.created == 1
    parent.refresh_from_db()
    assert parent.inn == ""
    assert parent.legal_address == ""
    assert parent.phone == ""
    assert parent.email == ""
    assert parent.city == ""
    assert parent.website == ""
    assert parent.comment == ""


@pytest.mark.django_db
def test_branch_reimport_creates_no_stray_company_and_preview_is_empty() -> None:
    """#4A: повторная загрузка строки-филиала не плодит вторую компанию, превью пустое."""
    parent = Company.objects.create(name="Неватом", phone="+7 804 700-14-00")
    rows = [
        HEADERS,
        ["Неватом Поволжье", "6317162548", "Самара", "Павленко", "samara@nevatom.test", "+7 846 267-34-46", ""],
    ]
    first = import_clients_xlsx(_xlsx(rows), decisions={"2": "branch"})
    assert first.created == 1
    assert CompanyBranch.objects.filter(company=parent).exists()
    assert preview_client_import(_xlsx(rows)) == []
    import_clients_xlsx(_xlsx(rows), decisions={"2": "branch"})
    assert Company.objects.filter(name="Неватом Поволжье").count() == 0
    assert Company.objects.count() == 1


@pytest.mark.django_db
def test_reimport_with_skip_decision_mutates_nothing() -> None:
    """#4B: «пропустить строку» при повторной загрузке не трогает даже город филиала."""
    parent = Company.objects.create(name="Неватом", phone="+7 804 700-14-00")
    rows = _base_rows(
        [
            [
                "Неватом Поволжье",
                "Самара",
                "",
                "+7 846 267-34-46",
                "samara@nevatom.test",
                "",
                "",
                "",
                "",
            ],
        ],
    )
    first = import_clients_xlsx(_xlsx(rows), decisions={"2": "branch"})
    assert first.created == 1
    branch = CompanyBranch.objects.get(company=parent)
    assert branch.city == "Самара"
    branch.city = ""
    branch.save(update_fields=["city", "updated_at"])
    companies_before = Company.objects.count()
    import_clients_xlsx(_xlsx(rows), decisions={"2": "skip"})
    assert Company.objects.count() == companies_before
    branch.refresh_from_db()
    assert branch.city == ""
    import_clients_xlsx(_xlsx(rows))
    branch.refresh_from_db()
    assert branch.city == "Самара"
    assert Company.objects.count() == companies_before


@pytest.mark.django_db
def test_two_rows_same_firm_keep_city_and_website() -> None:
    """#5: строка-дополнение и строка-новичок одной фирмы не затирают город и сайт друг друга."""
    org = Company.objects.create(name="ООО Ромашка", phone="+7 495 000-00-00")
    Client.objects.create(name="Анна", email="anna@romashka.test", company=org.name, company_ref=org)
    rows = _base_rows(
        [
            ["ООО Ромашка", "Казань", "romashka.test", "+7 495 000-00-00", "anna@romashka.test", "", "", "", ""],
            ["ООО Ромашка", "", "", "+7 495 000-00-00", "boris@romashka.test", "", "", "", ""],
        ],
    )
    report = import_clients_xlsx(_xlsx(rows))
    assert report.created == 1
    org.refresh_from_db()
    assert org.city == "Казань"
    assert org.website == "romashka.test"


@pytest.mark.django_db
def test_change_form_keeps_branch_of_colleague_firm(client) -> None:
    """#6: менеджер правит заметку на своём контакте — филиал чужой фирмы не стирается."""
    from accounts.roles import GROUP_MANAGER

    owner = _staff("brp-own", GROUP_MANAGER)
    editor = _staff("brp-editor", GROUP_MANAGER)
    firm = _owned_firm(owner, name="ООО Неватом", inn="5402170450")
    branch = CompanyBranch.objects.create(company=firm, name="Неватом Поволжье", inn="6317162548")
    person = Client.objects.create(
        name="Иван",
        email="keep-branch@test.test",
        company="",
        company_ref=firm,
        branch=branch,
        assignee=editor,
    )
    client.force_login(editor)
    url = reverse("admin:crm_client_change", args=[person.pk])
    payload = _client_change_payload(client, url)
    payload["notes"] = "заметка без потери филиала"
    response = client.post(url, payload)
    assert response.status_code == 302
    person.refresh_from_db()
    assert person.branch_id == branch.pk


@pytest.mark.django_db
def test_company_add_branch_decision_with_filled_inline_is_an_error(client) -> None:
    """#7: «филиал» с заполненной строкой «Люди» — ошибка формы, филиал не создаётся."""
    admin = User.objects.create_superuser("inl-admin", "inl-admin@example.com", "password12")
    client.force_login(admin)
    parent = Company.objects.create(name="Неватом", inn="5402170450", phone="+7 804 700-14-00")
    payload = _company_add_payload(
        name="Неватом Поволжье",
        inn="6317162548",
        phone="+7 846 267-34-46",
        intake_decision="branch",
    )
    payload.update(
        {
            "clients-TOTAL_FORMS": "1",
            "clients-INITIAL_FORMS": "0",
            "clients-0-name": "Павленко",
            "clients-0-email": "samara@nevatom.test",
        },
    )
    response = client.post(reverse("admin:crm_company_add"), payload)
    assert response.status_code == 200
    assert "оставьте таблицы ниже пустыми" in response.content.decode()
    assert CompanyBranch.objects.filter(company=parent).count() == 0
    assert Client.objects.filter(email="samara@nevatom.test").count() == 0


@pytest.mark.django_db
def test_company_add_branch_decision_with_default_only_inline_rows_succeeds(client) -> None:
    """#7: пустые допстроки инлайнов (только значения по умолчанию) не блокируют филиал."""
    admin = User.objects.create_superuser("inl-admin2", "inl-admin2@example.com", "password12")
    client.force_login(admin)
    parent = Company.objects.create(name="Неватом", inn="5402170450", phone="+7 804 700-14-00")
    payload = _company_add_payload(
        name="Неватом Поволжье",
        inn="6317162548",
        phone="+7 846 267-34-46",
        intake_decision="branch",
    )
    payload.update(
        {
            "planned_touches-TOTAL_FORMS": "1",
            "planned_touches-INITIAL_FORMS": "0",
            "planned_touches-0-status": "planned",
            "members-TOTAL_FORMS": "1",
            "members-INITIAL_FORMS": "0",
            "members-0-role": "buyer",
        },
    )
    response = client.post(reverse("admin:crm_company_add"), payload)
    assert response.status_code == 302
    assert CompanyBranch.objects.filter(company=parent, name="Неватом Поволжье").exists()


@pytest.mark.django_db
def test_client_add_branch_decision_with_invalid_inline_creates_no_branch(client) -> None:
    """#8: невалидный инлайн отменяет сохранение — филиал не остаётся сиротой в базе."""
    admin = User.objects.create_superuser("inl-admin3", "inl-admin3@example.com", "password12")
    client.force_login(admin)
    Company.objects.create(name="Неватом", inn="5402170450", phone="+7 804 700-14-00")
    response = client.post(
        reverse("admin:crm_client_add"),
        {
            "email": "orphan@test.test",
            "name": "Павленко",
            "phone": "+7 846 267-34-46",
            "company": "Неватом Поволжье",
            "is_active": "on",
            "intake_decision": "branch",
            "quotes-TOTAL_FORMS": "1",
            "quotes-INITIAL_FORMS": "0",
            "quotes-MIN_NUM_FORMS": "0",
            "quotes-MAX_NUM_FORMS": "1000",
            "quotes-0-vat_rate": "не-число",
        },
    )
    assert response.status_code == 200
    assert CompanyBranch.objects.count() == 0
    assert Client.objects.filter(email="orphan@test.test").count() == 0


@pytest.mark.django_db
def test_branch_from_import_keeps_person_phone_as_person_contact() -> None:
    """#9: телефон человека не копируется на филиал — следующая проверка видит person_contact."""
    Company.objects.create(name="Неватом", inn="5402170450", phone="+7 804 700-14-00")
    report = import_clients_xlsx(
        _xlsx(
            [
                HEADERS,
                [
                    "Неватом Поволжье",
                    "6317162548",
                    "Самара",
                    "Павленко",
                    "samara@nevatom.test",
                    "+7 846 267-34-46",
                    "",
                ],
            ],
        ),
        decisions={"2": "branch"},
    )
    assert report.created == 1
    branch = CompanyBranch.objects.get(name="Неватом Поволжье")
    assert branch.phone == ""
    assert branch.email == ""
    check = check_company_intake(name="Тандем Строй", phone="+7 846 267-34-46")
    assert check.needs_choice
    assert check.match is not None
    assert check.match.reason == "person_contact"
    check = check_company_intake(name="Тандем Строй", email="samara@nevatom.test")
    assert check.needs_choice
    assert check.match is not None
    assert check.match.reason == "person_contact"


@pytest.mark.django_db
def test_merge_clients_carries_branch_with_company() -> None:
    """#11: слияние людей переносит филиал вместе с карточкой компании."""
    from crm.services import merge_clients

    org = Company.objects.create(name="Неватом")
    branch = CompanyBranch.objects.create(company=org, name="Неватом Поволжье", inn="6317162548")
    target = Client.objects.create(name="Иван", email="merge-target@test.test", company="")
    source = Client.objects.create(
        name="Иван",
        email="merge-source@test.test",
        company=org.name,
        company_ref=org,
        branch=branch,
    )
    merge_clients(target, [source])
    target.refresh_from_db()
    assert target.company_ref_id == org.pk
    assert target.branch_id == branch.pk


@pytest.mark.django_db
def test_import_does_not_scope_companies_per_row() -> None:
    """#14: десять строк по своим фирмам — ни одного точечного scope-запроса на строку."""
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from accounts.roles import GROUP_MANAGER

    manager = _staff("scope-mgr", GROUP_MANAGER)
    rows = [HEADERS]
    for idx in range(10):
        _owned_firm(manager, name=f"Фирма {idx}", phone=f"+7 495 000-00-{idx:02d}")
        rows.append([f"Фирма {idx}", "", "", "Контакт", f"row{idx}@test.test", f"+7 495 000-00-{idx:02d}", ""])
    with CaptureQueriesContext(connection) as captured:
        import_clients_xlsx(_xlsx(rows), viewer=manager)
    scoped_single = [
        q["sql"]
        for q in captured.captured_queries
        if q["sql"].upper().startswith("SELECT (1)") and "crm_company" in q["sql"] and "assignee" in q["sql"]
    ]
    assert scoped_single == []


# ---------- Ревью-регрессии Opus, раунд 2 (A, B, C, Low #1-#3) ----------


@pytest.mark.django_db
def test_reimport_for_other_firm_does_not_touch_contacts_old_company() -> None:
    """A: строка про «Бета Монтаж» с почтой человека из «Альфа Строй» не пишет в «Альфа Строй»."""
    alpha = Company.objects.create(name="Альфа Строй")
    beta = Company.objects.create(name="Бета Монтаж")
    Client.objects.create(name="Иван", email="ivan@alpha.test", company=alpha.name, company_ref=alpha)
    rows = _base_rows(
        [["Бета Монтаж", "Казань", "beta.test", "+7 843 000-00-00", "ivan@alpha.test", "", "", "", ""]],
    )
    import_clients_xlsx(_xlsx(rows))
    alpha.refresh_from_db()
    beta.refresh_from_db()
    assert alpha.city == ""
    assert alpha.website == ""
    assert alpha.phone == ""
    assert beta.city == "Казань"
    assert beta.website == "beta.test"


@pytest.mark.django_db
def test_reimport_for_unknown_firm_creates_nothing_and_touches_nothing() -> None:
    """A: строка про несуществующую фирму с уже известной почтой не создаёт компанию."""
    alpha = Company.objects.create(name="Альфа Строй")
    Client.objects.create(name="Иван", email="ivan@alpha.test", company=alpha.name, company_ref=alpha)
    rows = _base_rows(
        [["Бета Монтаж", "Казань", "beta.test", "+7 843 000-00-00", "ivan@alpha.test", "", "", "", ""]],
    )
    import_clients_xlsx(_xlsx(rows))
    alpha.refresh_from_db()
    assert alpha.city == ""
    assert alpha.website == ""
    assert Company.objects.filter(name="Бета Монтаж").count() == 0
    assert Company.objects.count() == 1


@pytest.mark.django_db
def test_reimport_for_other_firm_leaves_branch_city_blank() -> None:
    """A: контакт филиала + строка про чужую фирму — город филиала не заполняется."""
    alpha = Company.objects.create(name="Альфа Строй")
    branch = CompanyBranch.objects.create(company=alpha, name="Альфа Урал", city="")
    Client.objects.create(
        name="Иван",
        email="ivan@alpha.test",
        company=alpha.name,
        company_ref=alpha,
        branch=branch,
    )
    rows = _base_rows(
        [["Бета Монтаж", "Казань", "", "+7 843 000-00-00", "ivan@alpha.test", "", "", "", ""]],
    )
    import_clients_xlsx(_xlsx(rows))
    branch.refresh_from_db()
    assert branch.city == ""
    assert Company.objects.filter(name="Бета Монтаж").count() == 0


@pytest.mark.django_db
def test_reimport_matching_branch_name_fills_branch_city() -> None:
    """A: строка про сам филиал — город филиала дополняется, головная фирма не трогается."""
    alpha = Company.objects.create(name="Альфа Строй")
    branch = CompanyBranch.objects.create(company=alpha, name="Альфа Урал", city="")
    Client.objects.create(
        name="Иван",
        email="ivan@alpha.test",
        company=alpha.name,
        company_ref=alpha,
        branch=branch,
    )
    rows = _base_rows(
        [["Альфа Урал", "Казань", "", "+7 843 000-00-00", "ivan@alpha.test", "", "", "", ""]],
    )
    import_clients_xlsx(_xlsx(rows))
    branch.refresh_from_db()
    alpha.refresh_from_db()
    assert branch.city == "Казань"
    assert alpha.city == ""


@pytest.mark.django_db
def test_failed_first_row_does_not_poison_the_company_index(monkeypatch) -> None:
    """B: откат первой строки не оставляет фантомную компанию в индексе — вторая строка проходит."""
    from django.db.utils import DataError

    import crm.client_import as module

    real = module.apply_company_profile
    calls: list[int] = []

    def flaky(org, profile):
        calls.append(1)
        if len(calls) == 1:
            raise DataError("значение не помещается")
        return real(org, profile)

    monkeypatch.setattr(module, "apply_company_profile", flaky)
    rows = [
        HEADERS,
        ["ООО Роллбэк", "", "", "Первый", "first@rollback.test", "", ""],
        ["ООО Роллбэк", "", "", "Второй", "second@rollback.test", "", ""],
    ]
    report = import_clients_xlsx(_xlsx(rows))
    assert report.bad_rows == 1
    assert not Client.objects.filter(email="first@rollback.test").exists()
    assert Client.objects.filter(email="second@rollback.test").exists()
    assert Company.objects.filter(name="ООО Роллбэк").count() == 1
    assert Company.objects.count() == 1


@pytest.mark.django_db
def test_stale_company_label_syncs_on_notes_save_without_resurrecting(client) -> None:
    """C: переименованная фирма — заметка сохраняется, старое название не воскресает."""
    from accounts.roles import GROUP_MANAGER

    manager = _staff("sync-mgr", GROUP_MANAGER)
    org = Company.objects.create(name="ООО Старое")
    org.assignee = manager
    org.save(update_fields=["assignee"])
    branch = CompanyBranch.objects.create(company=org, name="Старое Поволжье", inn="6317162548")
    person = Client.objects.create(
        name="Иван",
        email="stale@test.test",
        company="ООО Старое",
        company_ref=org,
        branch=branch,
        assignee=manager,
    )
    org.name = "ООО Новое"
    org.save()
    # Переименование синхронизирует подпись на карточках — устаревшая подпись
    # остаётся только в наследованных строках, записанных до синхронизации.
    Client.objects.filter(pk=person.pk).update(company="ООО Старое")

    client.force_login(manager)
    url = reverse("admin:crm_client_change", args=[person.pk])
    payload = _client_change_payload(client, url)
    payload["notes"] = "заметка после переименования"
    response = client.post(url, payload)
    assert response.status_code == 302
    person.refresh_from_db()
    assert person.notes == "заметка после переименования"
    assert person.company_ref_id == org.pk
    assert person.branch_id == branch.pk
    assert person.company == "ООО Новое"
    assert Company.objects.filter(name="ООО Старое").count() == 0


@pytest.mark.django_db
def test_longer_legal_name_wins_on_reuse() -> None:
    """Low #1: «ООО Ромашка» расширяет карточку «Ромашка», а не создаёт вторую."""
    org = Company.objects.create(name="Ромашка")
    rows = [
        HEADERS,
        ["ООО Ромашка", "", "", "Анна", "anna@romashka.test", "", ""],
    ]
    report = import_clients_xlsx(_xlsx(rows))
    assert report.created == 1
    org.refresh_from_db()
    assert org.name == "ООО Ромашка"
    assert Company.objects.count() == 1


def _add_form_inline_management(page, url) -> dict[str, str]:
    """Zero-row management forms for every inline on the add page."""
    response = page.get(url)
    assert response.status_code == 200
    data: dict[str, str] = {}
    for formset in response.context["inline_admin_formsets"]:
        forms = formset.formset
        data[f"{forms.prefix}-TOTAL_FORMS"] = "0"
        data[f"{forms.prefix}-INITIAL_FORMS"] = "0"
        data[f"{forms.prefix}-MIN_NUM_FORMS"] = "0"
        data[f"{forms.prefix}-MAX_NUM_FORMS"] = str(forms.max_num)
    return data


@pytest.mark.django_db
def test_client_add_branch_happy_path_keeps_person_contacts_off_branch(client) -> None:
    """Low #2: «филиал» из карточки человека создаёт филиал без телефона и почты человека."""
    admin = User.objects.create_superuser("happy-admin", "happy@example.com", "password12")
    client.force_login(admin)
    parent = Company.objects.create(name="Неватом", inn="5402170450", phone="+7 804 700-14-00")
    payload = {
        "email": "happy@nevatom.test",
        "name": "Павленко",
        "phone": "+7 846 267-34-46",
        "company": "Неватом Поволжье",
        "is_active": "on",
        "intake_decision": "branch",
    }
    payload.update(_add_form_inline_management(client, reverse("admin:crm_client_add")))
    response = client.post(reverse("admin:crm_client_add"), payload)
    assert response.status_code == 302
    branch = CompanyBranch.objects.get(company=parent, name="Неватом Поволжье")
    person = Client.objects.get(email="happy@nevatom.test")
    assert person.branch_id == branch.pk
    assert person.company_ref_id == parent.pk
    assert branch.phone == ""
    assert branch.email == ""
    check = check_company_intake(name="Тандем Строй", phone="+7 846 267-34-46")
    assert check.needs_choice
    assert check.match is not None
    assert check.match.reason == "person_contact"


@pytest.mark.django_db
def test_targeted_and_indexed_intake_checks_agree() -> None:
    """Low #3: точечные запросы и пакетный индекс дают одинаковый ответ на одних данных."""
    from crm.company_match import CompanyIntakeIndex

    org = Company.objects.create(
        name="ООО Неватом",
        inn="5402170450",
        phone="+7 804 700-14-00",
        email="office@nevatom.test",
    )
    CompanyBranch.objects.create(
        company=org,
        name="Неватом Поволжье",
        inn="6317162548",
        phone="+7 846 267-34-46",
        email="samara@nevatom.test",
    )
    Client.objects.create(
        name="Павленко",
        email="person@nevatom.test",
        phone="+7 900 111-22-33",
        company=org.name,
        company_ref=org,
    )
    short = Company.objects.create(name="АБС")

    def signature(check) -> tuple:
        match = check.match
        return (
            check.kind,
            match.company.pk if match else None,
            match.reason if match else None,
            match.branch.pk if match and match.branch else None,
        )

    scenarios = [
        {"name": "Другая фирма", "inn": "5402170450"},
        {"name": "Другая фирма", "inn": "6317162548"},
        {"name": "Другая фирма", "phone": "+7 804 700-14-00"},
        {"name": "Другая фирма", "phone": "+7 846 267-34-46"},
        {"name": "Другая фирма", "email": "office@nevatom.test"},
        {"name": "Другая фирма", "email": "samara@nevatom.test"},
        {"name": "ООО Неватом"},
        {"name": "ооо неватом"},
        {"name": "Неватом", "inn": "5402170450"},
        {"name": "Неватом", "inn": "6317162548"},
        {"name": "Неватом", "inn": "7707083893"},
        {"name": "Неватом Север"},
        {"name": "АБС"},
        {"name": "Свежая фирма", "phone": "+7 900 111-22-33"},
        {"name": "Свежая фирма", "email": "person@nevatom.test"},
        {"name": "Совсем новая фирма", "inn": "7707083893", "phone": "+7 495 999-99-99", "email": "new@firm.test"},
    ]
    index = CompanyIntakeIndex.from_db()
    for kwargs in scenarios:
        targeted = check_company_intake(**kwargs)
        batched = index.check(**kwargs)
        assert signature(targeted) == signature(batched), kwargs
    assert short.pk is not None  # короткое имя тоже участвует в паритете


# ---------- Ревью-регрессии Opus, раунд 3 (sync подписи, merge, филиал/голова, ИНН-расширение) ----------


@pytest.mark.django_db
def test_company_rename_syncs_labels_on_linked_clients() -> None:
    """#1: переименование компании переписывает подпись на карточках людей."""
    org = Company.objects.create(name="ООО Старое")
    branch = CompanyBranch.objects.create(company=org, name="Старое Поволжье", inn="6317162548")
    person = Client.objects.create(
        name="Иван",
        email="rename-sync@test.test",
        company=org.name,
        company_ref=org,
        branch=branch,
    )
    org.name = "ООО Новое"
    org.save()
    person.refresh_from_db()
    assert person.company == "ООО Новое"
    assert person.company_ref_id == org.pk
    assert person.branch_id == branch.pk


@pytest.mark.django_db
def test_company_admin_rename_with_inline_person_edit_never_resurrects(client) -> None:
    """#1: одним POST — переименование фирмы и правка человека в инлайне."""
    admin = User.objects.create_superuser("rename-admin", "rename@example.com", "password12")
    client.force_login(admin)
    org = Company.objects.create(name="ООО Старое")
    branch = CompanyBranch.objects.create(company=org, name="Старое Поволжье", inn="6317162548")
    person = Client.objects.create(
        name="Иван",
        email="inline-rename@test.test",
        company=org.name,
        company_ref=org,
        branch=branch,
    )
    url = reverse("admin:crm_company_change", args=[org.pk])
    payload = _client_change_payload(client, url)
    payload["name"] = "ООО Новое"
    person_keys = [key for key in payload if key.startswith("clients-") and key.endswith("-name")]
    assert person_keys, payload.keys()
    payload[person_keys[0]] = "Иван Петров"
    response = client.post(url, payload)
    assert response.status_code == 302, response.content.decode()[:800]
    person.refresh_from_db()
    assert person.name == "Иван Петров"
    assert person.company == "ООО Новое"
    assert person.company_ref_id == org.pk
    assert person.branch_id == branch.pk
    assert Company.objects.filter(name="ООО Старое").count() == 0


@pytest.mark.django_db
def test_append_client_note_with_stale_in_memory_label_keeps_the_link() -> None:
    """#1: заметка со «сталого» объекта не воскрешает старую фирму и не роняет филиал."""
    from crm.company import append_client_note

    org = Company.objects.create(name="ООО Старое")
    branch = CompanyBranch.objects.create(company=org, name="Старое Поволжье", inn="6317162548")
    person = Client.objects.create(
        name="Иван",
        email="note-stale@test.test",
        company=org.name,
        company_ref=org,
        branch=branch,
    )
    stale = Client.objects.get(pk=person.pk)
    org.name = "ООО Новое"
    org.save()
    # Запись в БД уже «ООО Новое», а объект в памяти держит «ООО Старое».
    assert stale.company == "ООО Старое"
    append_client_note(stale, "новая заметка")
    person.refresh_from_db()
    assert "новая заметка" in person.notes
    assert person.company == "ООО Новое"
    assert person.company_ref_id == org.pk
    assert person.branch_id == branch.pk
    assert Company.objects.filter(name="ООО Старое").count() == 0


@pytest.mark.django_db
def test_merge_companies_relabels_clients_and_notes_save_stays_clean() -> None:
    """#1: merge переписывает подпись людей на целевую фирму, ветка сохраняется."""
    from crm.company import merge_companies

    target = Company.objects.create(name="ООО Целевая", inn="5402170450")
    source = Company.objects.create(name="ООО Поглощаемая", inn="7707083893")
    branch = CompanyBranch.objects.create(company=source, name="Поглощаемая Урал", inn="6317162548")
    person = Client.objects.create(
        name="Иван",
        email="merge-label@test.test",
        company=source.name,
        company_ref=source,
        branch=branch,
    )
    merge_companies(target, [source])
    person.refresh_from_db()
    assert person.company == target.name
    assert person.company_ref_id == target.pk
    assert person.branch_id == branch.pk
    person.notes = "x"
    person.save()
    person.refresh_from_db()
    assert person.company == target.name
    assert person.company_ref_id == target.pk
    assert person.branch_id == branch.pk
    assert Company.objects.filter(name="ООО Поглощаемая").count() == 0
    assert Company.objects.count() == 1


@pytest.mark.django_db
def test_head_office_row_enriches_head_office_not_the_branch() -> None:
    """#3: строка про головную фирму пишет город и сайт голове, филиал не трогается."""
    alpha = Company.objects.create(name="Альфа Строй", city="", website="")
    branch = CompanyBranch.objects.create(company=alpha, name="Альфа Урал", city="")
    Client.objects.create(
        name="Иван",
        email="ivan@alpha.test",
        company=alpha.name,
        company_ref=alpha,
        branch=branch,
    )
    rows = _base_rows(
        [["Альфа Строй", "Москва", "https://alpha.test", "+7 495 000-00-00", "ivan@alpha.test", "", "", "", ""]],
    )
    import_clients_xlsx(_xlsx(rows))
    alpha.refresh_from_db()
    branch.refresh_from_db()
    assert alpha.city == "Москва"
    assert alpha.website == "https://alpha.test"
    assert branch.city == ""


@pytest.mark.django_db
def test_longer_legal_name_wins_on_inn_match() -> None:
    """#4: совпадение по ИНН тоже расширяет короткое название до полного."""
    org = Company.objects.create(name="Ромашка", inn="7707083893")
    rows = [
        HEADERS,
        ["ООО Ромашка", "7707083893", "", "Анна", "anna-inn@romashka.test", "", ""],
    ]
    report = import_clients_xlsx(_xlsx(rows))
    assert report.created == 1
    org.refresh_from_db()
    assert org.name == "ООО Ромашка"
    assert Company.objects.count() == 1


@pytest.mark.django_db
def test_longer_legal_name_wins_on_phone_match() -> None:
    """#4: совпадение по телефону фирмы тоже расширяет короткое название."""
    org = Company.objects.create(name="Василёк", phone="+7 804 700-14-00")
    rows = [
        HEADERS,
        ["ООО Василёк", "", "", "Анна", "anna@vasilek.test", "+7 804 700-14-00", ""],
    ]
    report = import_clients_xlsx(_xlsx(rows))
    assert report.created == 1
    org.refresh_from_db()
    assert org.name == "ООО Василёк"
    assert Company.objects.count() == 1

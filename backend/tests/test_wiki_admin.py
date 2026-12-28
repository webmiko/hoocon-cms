"""Tests for staff Wiki admin (browse + read HTML)."""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse

from content.models import WikiDocument

User = get_user_model()


@pytest.mark.django_db
def test_wiki_browse_page_for_superuser(client) -> None:
    """Staff with view_wikidocument sees Wiki index grouped by category."""
    admin_user = User.objects.create_superuser(
        username="wiki-admin",
        email="wiki-admin@example.com",
        password="password12",
    )
    WikiDocument.objects.create(
        title="Тестовый отчёт",
        slug="test-report",
        category="Аналитика склада",
        summary="Пояснение к цифрам.",
        body="<p>42</p>",
    )
    client.force_login(admin_user)
    url = reverse("admin:content_wikidocument_browse")
    response = client.get(url)
    assert response.status_code == 200
    html = response.content.decode()
    assert "Вики" in html
    assert "Тестовый отчёт" in html
    assert "Аналитика склада" in html
    assert "Пояснение к цифрам" in html


@pytest.mark.django_db
def test_wiki_read_full_html_document(client) -> None:
    """Full HTML documents are returned as-is for staff read view."""
    admin_user = User.objects.create_superuser(
        username="wiki-read",
        email="wiki-read@example.com",
        password="password12",
    )
    WikiDocument.objects.create(
        title="Dashboard",
        slug="dash-full",
        body="<!DOCTYPE html><html><body><h1>Stock</h1></body></html>",
    )
    client.force_login(admin_user)
    url = reverse("admin:content_wikidocument_read", args=["dash-full"])
    response = client.get(url)
    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/html")
    assert "<h1>Stock</h1>" in response.content.decode()


@pytest.mark.django_db
def test_wiki_read_fragment_uses_admin_wrapper(client) -> None:
    """HTML fragments render inside admin read template with |safe body."""
    admin_user = User.objects.create_superuser(
        username="wiki-frag",
        email="wiki-frag@example.com",
        password="password12",
    )
    WikiDocument.objects.create(
        title="Фрагмент",
        slug="frag",
        body="<p>Фрагмент Wiki</p>",
    )
    client.force_login(admin_user)
    url = reverse("admin:content_wikidocument_read", args=["frag"])
    response = client.get(url)
    assert response.status_code == 200
    html = response.content.decode()
    assert "hoocon-wiki-read__body" in html
    assert "Фрагмент Wiki" in html


@pytest.mark.django_db
def test_csp_wiki_read_allows_inline_scripts_for_dashboards(client) -> None:
    """Wiki read CSP allows inline Chart.js bootstrap (staff HTML dashboards)."""
    admin_user = User.objects.create_superuser(
        username="wiki-csp",
        email="wiki-csp@example.com",
        password="password12",
    )
    WikiDocument.objects.create(
        title="Dashboard",
        slug="dash-csp",
        body="<!DOCTYPE html><html><body><script>window.ok=1</script></body></html>",
    )
    client.force_login(admin_user)
    url = reverse("admin:content_wikidocument_read", args=["dash-csp"])
    response = client.get(url)
    csp = (
        response.headers.get("Content-Security-Policy")
        or response.headers.get("Content-Security-Policy-Report-Only")
        or ""
    )
    assert response.status_code == 200
    assert "'unsafe-inline'" in csp
    assert "nonce-" not in csp.split("script-src", 1)[1].split(";", 1)[0]


@pytest.mark.django_db
def test_wiki_stock_fixture_uses_self_hosted_chart_js() -> None:
    """Stock dashboard fixture loads Chart.js from static (CSP script-src 'self')."""
    from pathlib import Path

    wiki_dir = Path(__file__).resolve().parents[1] / "content" / "fixtures" / "wiki"
    for name in (
        "stock-dashboard-14-09-2026.html",
        "stock-dashboard-year-2025-09-2026-08.html",
    ):
        html = (wiki_dir / name).read_text(encoding="utf-8")
        assert "/static/admin/js/vendor/chart-4.4.4.umd.min.js" in html
        assert "cdn.jsdelivr.net" not in html

    chart_js = Path(__file__).resolve().parents[1] / "static" / "admin" / "js" / "vendor" / "chart-4.4.4.umd.min.js"
    assert chart_js.is_file()
    assert "Chart" in chart_js.read_text(encoding="utf-8", errors="ignore")[:500]


@pytest.mark.django_db
def test_seed_wiki_admin_3_0_covers_crm_ops() -> None:
    """Инструкция 3.0 описывает канбан КП, заказ из КП и отчёт РОП."""
    from io import StringIO

    from django.core.management import call_command

    call_command("seed_wiki", stdout=StringIO())
    doc = WikiDocument.objects.get(slug="admin-3-0-manager-guide")
    assert "Отчёт начальника отдела продаж" in doc.body
    assert "crm.send_weekly_sales_report" in doc.body
    assert "Создать заказ" in doc.body
    assert "следующий контакт" in doc.body
    assert 'id="rop"' in doc.body
    assert "Копия черновиком" in doc.body
    assert "07.10.2026" in doc.body
    assert 'id="chat"' in doc.body
    assert 'id="changelog"' in doc.body
    assert 'id="changelog-company-intake-guard"' in doc.body
    assert doc.body.index("changelog-company-intake-guard") < doc.body.index("changelog-company-branches")
    assert 'id="changelog-company-branches"' in doc.body
    assert "Филиалы" in doc.body
    assert doc.body.index("changelog-company-branches") < doc.body.index("changelog-work-cards")
    assert 'id="changelog-quote-lead-items"' in doc.body
    assert doc.body.index("changelog-quote-lead-items") < doc.body.index("changelog-company-autofill")
    lead_items_row = doc.body.split('id="changelog-quote-lead-items"', 1)[1].split("</tr>", 1)[0]
    assert "18.11.2026" in lead_items_row
    assert "Строка с ценой" in lead_items_row
    assert "не трогает" in lead_items_row
    assert 'id="changelog-dashboard-firm-labels"' in doc.body
    assert doc.body.index("changelog-dashboard-firm-labels") < doc.body.index("changelog-dashboard-own-firms")
    assert 'id="changelog-dashboard-own-firms"' in doc.body
    assert doc.body.index("changelog-dashboard-own-firms") < doc.body.index("changelog-email-template-author")
    assert 'id="changelog-email-template-author"' in doc.body
    assert doc.body.index("changelog-email-template-author") < doc.body.index("changelog-mail-manager-filter")
    assert 'id="changelog-mail-manager-filter"' in doc.body
    assert doc.body.index("changelog-mail-manager-filter") < doc.body.index("changelog-client-manager-filter")
    assert 'id="changelog-client-manager-filter"' in doc.body
    assert doc.body.index("changelog-client-manager-filter") < doc.body.index("changelog-one-client-list")
    assert 'id="changelog-one-client-list"' in doc.body
    assert doc.body.index("changelog-one-client-list") < doc.body.index("changelog-email-template-audience")
    assert 'id="changelog-email-template-audience"' in doc.body
    assert "Один раздел «Клиенты»" in doc.body
    assert "конкретных людей" in doc.body
    assert doc.body.index("changelog-email-template-audience") < doc.body.index("changelog-email-body-plain")
    assert 'id="changelog-email-body-plain"' in doc.body
    assert doc.body.index("changelog-email-body-plain") < doc.body.index("changelog-pin-from-company")
    assert 'id="changelog-pin-from-company"' in doc.body
    assert doc.body.index("changelog-pin-from-company") < doc.body.index("changelog-pinned-by-manager")
    assert 'id="changelog-pinned-by-manager"' in doc.body
    assert doc.body.index("changelog-pinned-by-manager") < doc.body.index("changelog-email-template-visibility")
    assert 'id="changelog-email-template-visibility"' in doc.body
    assert doc.body.index("changelog-email-template-visibility") < doc.body.index("changelog-unverified-lead-card")
    assert "Кому видно" in doc.body
    assert "неподтверждённым контактом больше не пишет на карточку" in doc.body
    assert "Диалоги поддержки" in doc.body
    assert "отчёт роп" in doc.summary.casefold()
    assert "диалоги" in doc.summary.casefold()


@pytest.mark.django_db
def test_seed_wiki_admin_3_0_my_day_section() -> None:
    """Раздел 2б «Мой день»: очередь дня описана в основном тексте, не только в журнале."""
    from io import StringIO

    from django.core.management import call_command

    call_command("seed_wiki", stdout=StringIO())
    doc = WikiDocument.objects.get(slug="admin-3-0-manager-guide")
    assert 'id="myday"' in doc.body
    assert 'href="#myday"' in doc.body
    main = doc.body.split('id="changelog"', 1)[0]
    assert "Мой день: с чего начинается работа" in main
    assert "Начните с этого" in main
    for group in (
        "Новые заявки",
        "Клиенты пишут в чат",
        "Звонки на сегодня",
        "КП без ответа",
        "Пора вернуться к клиентам",
        "Мои заявки в работе",
    ):
        assert group in main
    for button in ("Взять в работу", "Записать итог", "Выдать клиенту", "Взять диалог"):
        assert button in main
    assert "Клиент согласился" in main
    assert "Вернуться к клиенту" in main
    # Старый контур «очередь — блок "Сегодня" на панели» из основного текста ушёл.
    assert "Очередь на сегодня — блок «Сегодня»" not in main
    assert "очередь — блок «Сегодня» на панели" not in main
    # Строка журнала об актуализации — выше записи про двух менеджеров.
    assert 'id="changelog-guide-myday-refresh"' in doc.body
    assert doc.body.index("changelog-guide-myday-refresh") < doc.body.index("changelog-uis-two-managers")


@pytest.mark.django_db
def test_seed_wiki_admin_3_0_manager_handover_section() -> None:
    """Раздел 6б «Передача дел менеджера» и запись в журнале обновлений."""
    from io import StringIO

    from django.core.management import call_command

    call_command("seed_wiki", stdout=StringIO())
    doc = WikiDocument.objects.get(slug="admin-3-0-manager-guide")
    assert 'id="handover"' in doc.body
    assert 'href="#handover"' in doc.body
    assert 'id="changelog-manager-handover"' in doc.body
    assert doc.body.index("changelog-manager-handover") < doc.body.index("changelog-lead-taken-mail")
    assert "/admin/crm/company/handover/" in doc.body
    assert "Передать дела" in doc.body
    assert "Отключить учётную запись сотрудника после передачи" in doc.body
    assert "Яндекс 360" in doc.body


@pytest.mark.django_db
def test_seed_wiki_novosystem_guide() -> None:
    """Вики Новосистем: виджет, ЛК UIS, ID сотрудника; ссылка в руководстве 3.0."""
    from io import StringIO
    from pathlib import Path

    from django.core.management import call_command

    from config.release import RELEASE_VERSION

    call_command("seed_wiki", stdout=StringIO())
    doc = WikiDocument.objects.get(slug="novosystem-telephony-guide")
    assert doc.category == "Инструкции"
    for anchor in ("widget", "uis", "employee", "call", "inbound", "journal", "trouble"):
        assert f'id="{anchor}"' in doc.body
    assert "8 800 350-58-98" in doc.body
    assert "+7 (499) 995-12-77" in doc.body
    assert "Переадресация 1" in doc.body
    assert "кто ответил первым" in doc.body
    assert "Кирилла и Виктории" in doc.body
    assert "204" in doc.body
    assert "205" in doc.body
    assert "в сценарий не входят" not in doc.body
    assert "Личные мобильные в этот дозвон не входят" in doc.body
    assert "called_phone_number" in doc.body
    assert "employee_phone_number" in doc.body
    assert "Схема выше — прежний способ" not in doc.body
    assert "Окно «Телефон» и кнопка «Позвонить клиенту» звонят через UIS" in doc.body
    assert "Mango" not in doc.body
    guide = WikiDocument.objects.get(slug="admin-3-0-manager-guide")
    assert "Mango" not in guide.body
    assert 'id="playbooks"' in guide.body
    shots = Path(__file__).resolve().parents[1] / "static" / "wiki" / "admin-3-0"
    for name in (
        "lead-form.png",
        "lead-call.png",
        "lead-call-open.png",
        "client.png",
        "templates.png",
        "quote.png",
        "order.png",
    ):
        assert (shots / name).is_file()
        assert f"/static/wiki/admin-3-0/{name}" in guide.body
    assert 'id="outgoing-call"' in doc.body
    assert 'id="outgoing-call"' in guide.body
    outgoing = guide.body.split('id="outgoing-call"', 1)[1].split("<ol", 1)[1].split("</ol>", 1)[0]
    assert outgoing.index("Добавить") < outgoing.index("Ответственный") < outgoing.index("Позвонить клиенту")
    phone_steps = doc.body.split('id="outgoing-call"', 1)[1].split("<ol", 1)[1].split("</ol>", 1)[0]
    assert phone_steps.index("Добавить") < phone_steps.index("Ответственный") < phone_steps.index("Сохранить")
    assert 'id="changelog-tech-support"' in guide.body
    section = guide.body.split('id="staff-requests"', 1)[1].split("</section>", 1)[0]
    assert ">Техподдержка</h2>" in section
    assert "Обращения" not in section
    assert guide.body.index("changelog-tech-support") < guide.body.index("changelog-pbx-mask")
    assert 'id="changelog-pbx-mask"' in guide.body
    assert guide.body.index("changelog-pbx-mask") < guide.body.index("changelog-rop-mail")
    assert 'id="changelog-rop-mail"' in guide.body
    assert guide.body.index("changelog-rop-mail") < guide.body.index("changelog-staff-requests")
    assert 'id="changelog-staff-requests"' in guide.body
    assert guide.body.index("changelog-staff-requests") < guide.body.index("changelog-rop-kpi")
    assert guide.body.index("changelog-rop-kpi") < guide.body.index("changelog-mango-gone")
    assert 'id="changelog-mango-gone"' in guide.body
    assert guide.body.index("changelog-mango-gone") < guide.body.index("changelog-outgoing-call")
    assert 'id="changelog-outgoing-call"' in guide.body
    assert guide.body.index("changelog-outgoing-call") < guide.body.index("changelog-wiki-playbooks")
    assert 'id="changelog-wiki-playbooks"' in guide.body
    assert 'id="changelog-uis-only"' in guide.body
    assert 'id="changelog-lead-origin"' in guide.body
    assert guide.body.index("changelog-wiki-playbooks") < guide.body.index("changelog-lead-origin")
    assert 'id="unknown-call"' in guide.body
    assert 'id="changelog-client-reply"' in guide.body
    assert guide.body.index("changelog-lead-origin") < guide.body.index("changelog-client-reply")
    assert guide.body.index("changelog-client-reply") < guide.body.index("changelog-call-confirm")
    assert guide.body.index("changelog-call-confirm") < guide.body.index("changelog-uis-only")
    assert guide.body.index("changelog-uis-only") < guide.body.index("changelog-email-order-tag")
    assert "74999951277" in doc.body
    assert "Базовые отраслевые решения" in doc.body
    assert ">201<" in doc.body and ">202<" in doc.body and ">203<" in doc.body
    assert "ID сотрудника UIS" in doc.body
    assert "call_session_id" in doc.body
    assert "employee_id" in doc.body
    assert "именно на этот номер" not in doc.body
    assert "?token=" in doc.body
    assert "Укажите ID сотрудника UIS в профиле пользователя" in doc.body
    assert "09.10.2026" in guide.body
    assert 'id="changelog-email-order-tag"' in guide.body
    assert 'id="changelog-uis-lines"' in guide.body
    assert "+7 (499) 995-12-77" in guide.body
    assert 'id="changelog-uis-call-order"' in guide.body
    assert "12.10.2026" in guide.body
    assert "Телефония Новосистем (UIS)" in guide.body
    releases = WikiDocument.objects.get(slug="admin-releases")
    assert releases.is_active is True
    # Бейдж и строка таблицы совпадают с номером продукта в release.py.
    assert f"Сейчас v{RELEASE_VERSION}" in releases.body
    assert f"<b>v{RELEASE_VERSION}</b>" in releases.body
    assert f"текущей v{RELEASE_VERSION}" in releases.summary
    assert "v3.7.0" in releases.body
    assert "Что появилось" in releases.body
    assert "Mango" not in releases.body


@pytest.mark.django_db
def test_seed_wiki_guide_explains_current_workplace() -> None:
    """Руководство 3.0: очередь, чужая компания и зависшее письмо описаны в шагах."""
    from io import StringIO

    from django.core.management import call_command

    call_command("seed_wiki", stdout=StringIO())
    guide = WikiDocument.objects.get(slug="admin-3-0-manager-guide")
    body, _changelog = guide.body.split('id="changelog"', 1)
    assert 'id="workplace"' in body
    assert 'id="mail-stuck"' in body
    assert "Для чего эта страница" in body
    assert "прямая ссылка не открывает карточку" in body
    assert "сохраняются оба" in body
    assert "Отправить выбранные (очередь)" in body
    assert "статус «Отправка»" in body
    assert "Назначить меня ответственным" in body


@pytest.mark.django_db
def test_seed_wiki_explains_browser_phone() -> None:
    """Вики: телефон в браузере — настройка токена, все сообщения окна и запись в журнале 3.0."""
    import re
    from io import StringIO
    from pathlib import Path

    from django.core.management import call_command

    from accounts.forms import StaffVpbxProfileForm

    call_command("seed_wiki", stdout=StringIO())
    doc = WikiDocument.objects.get(slug="novosystem-telephony-guide")
    assert 'id="browser-phone"' in doc.body
    assert 'href="#browser-phone"' in doc.body
    assert "Включить телефон" in doc.body
    # Названия полей в вики — те же, что менеджер увидит в профиле пользователя.
    fields = StaffVpbxProfileForm.base_fields
    assert str(fields["uis_webrtc_token"].label) in doc.body
    assert str(fields["clear_uis_webrtc_token"].label) in doc.body

    # Каждое сообщение окна из кода описано в «Если не работает» (новое сообщение без вики не проходит).
    window_js = Path(__file__).resolve().parents[1] / "static/admin/js/hoocon-softphone-window.js"
    # source-lint: сообщения окна живут только в этом файле; обходим их все, а не выбираем по одному.
    errors_block = window_js.read_text(encoding="utf-8").split("const ERRORS = {", 1)[1].split("};", 1)[0]
    messages = re.findall(r'"([^"]+)"', errors_block)
    assert len(messages) >= 7
    for message in messages:
        lead = message.split(". ", 1)[0].rstrip(".")
        assert lead in doc.body, lead

    guide = WikiDocument.objects.get(slug="admin-3-0-manager-guide")
    _body, changelog = guide.body.split('id="changelog"', 1)
    assert 'id="changelog-browser-phone"' in changelog
    assert changelog.index("changelog-uis-lines") < changelog.index("changelog-browser-phone")
    assert changelog.index("changelog-browser-phone") < changelog.index("changelog-uis-call-order")
    row = changelog.split('id="changelog-browser-phone"', 1)[1].split("</tr>", 1)[0]
    assert row.count("<td>") + row.count("<td ") == 3
    assert "Включить телефон" in row
    assert "«Телефон»" in doc.summary


@pytest.mark.django_db
def test_seed_wiki_guide_explains_manual_catalog_edits() -> None:
    """Руководство 3.0: ручные правки карточки и галочки блокировки — в каталоге и журнале."""
    from io import StringIO

    from django.core.management import call_command

    call_command("seed_wiki", stdout=StringIO())
    guide = WikiDocument.objects.get(slug="admin-3-0-manager-guide")
    assert 'id="catalog-manual"' in guide.body
    for label in ("тексты правлены вручную", "правлено вручную", "скрыто вручную"):
        assert label in guide.body
    changelog = guide.body.split('id="changelog"', 1)[1]
    assert "Пересборка карточек из мануалов" in changelog


@pytest.mark.django_db
def test_seed_wiki_guide_explains_company_member_confirmation() -> None:
    """Руководство 3.0: реквизиты компании в кабинете — только после «подтверждён менеджером»."""
    from io import StringIO

    from django.core.management import call_command

    call_command("seed_wiki", stdout=StringIO())
    guide = WikiDocument.objects.get(slug="admin-3-0-manager-guide")
    changelog = guide.body.split('id="changelog"', 1)[1]
    assert 'id="changelog-company-confirm"' in changelog
    assert "подтверждён менеджером" in changelog


@pytest.mark.django_db
def test_seed_wiki_guide_explains_company_card_contact_blocks() -> None:
    """Руководство 3.0: журнал — подсказки блоков на карточке компании."""
    from io import StringIO

    from django.core.management import call_command

    call_command("seed_wiki", stdout=StringIO())
    guide = WikiDocument.objects.get(slug="admin-3-0-manager-guide")
    changelog = guide.body.split('id="changelog"', 1)[1]
    assert 'id="changelog-company-card-hints"' in changelog
    assert "Карточки клиентов" in changelog


@pytest.mark.django_db
def test_seed_wiki_guide_explains_quote_transitions_and_mail_matching() -> None:
    """Руководство 3.0: порядок статусов КП и привязка писем только от клиента заявки."""
    from io import StringIO

    from django.core.management import call_command

    call_command("seed_wiki", stdout=StringIO())
    guide = WikiDocument.objects.get(slug="admin-3-0-manager-guide")
    changelog = guide.body.split('id="changelog"', 1)[1]
    assert 'id="changelog-quote-transitions"' in changelog
    assert "Черновик сразу в «Согласовано» не перетащить" in changelog
    assert "только письма её клиента" in changelog


@pytest.mark.django_db
def test_seed_wiki_guide_explains_staged_chat_handoff() -> None:
    """Руководство 3.0: бот не забирает передачу менеджеру через минуту."""
    from io import StringIO

    from django.core.management import call_command

    call_command("seed_wiki", stdout=StringIO())
    guide = WikiDocument.objects.get(slug="admin-3-0-manager-guide")
    changelog = guide.body.split('id="changelog"', 1)[1]
    assert 'id="changelog-chat-handoff"' in changelog
    assert "менеджеры заняты" in changelog
    assert "через 30 минут" in changelog


@pytest.mark.django_db
def test_seed_wiki_guide_explains_pdn_consent_and_kept_manual_edits() -> None:
    """Руководство 3.0: согласие 152-ФЗ в карточках; редиректы и статьи не затираются импортом."""
    from io import StringIO

    from django.core.management import call_command

    call_command("seed_wiki", stdout=StringIO())
    guide = WikiDocument.objects.get(slug="admin-3-0-manager-guide")
    changelog = guide.body.split('id="changelog"', 1)[1]
    assert 'id="changelog-pdn-consent"' in changelog
    assert "Согласие на обработку ПДн" in changelog
    assert 'id="changelog-manual-edits-kept"' in changelog
    assert "правлено вручную" in changelog
    assert changelog.index("changelog-pdn-consent") < changelog.index("changelog-chat-handoff")


@pytest.mark.django_db
def test_seed_wiki_guide_explains_chat_and_telephony_guards() -> None:
    """Руководство 3.0: одна оценка, «Передать» только менеджерам, скрытый токен вебхука UIS."""
    from io import StringIO

    from django.core.management import call_command

    call_command("seed_wiki", stdout=StringIO())
    guide = WikiDocument.objects.get(slug="admin-3-0-manager-guide")
    changelog = guide.body.split('id="changelog"', 1)[1]
    assert 'id="changelog-chat-telephony-guards"' in changelog
    assert "Оценка уже сохранена" in changelog
    assert "https://" in changelog
    assert changelog.index("changelog-chat-telephony-guards") < changelog.index("changelog-pdn-consent")
    row = changelog.split('id="changelog-chat-telephony-guards"', 1)[1].split("</tr>", 1)[0]
    assert row.count("<td>") + row.count("<td ") == 3


@pytest.mark.django_db
def test_seed_wiki_includes_year_stock_dashboard() -> None:
    """Yearly stock dashboard seed is wired in seed_wiki."""
    from io import StringIO

    from django.core.management import call_command

    out = StringIO()
    call_command("seed_wiki", stdout=out)
    doc = WikiDocument.objects.get(slug="ostatki-prodazhi-god-2025-09-2026-08")
    assert "сен 2025" in doc.title
    assert "const DATA = " in doc.body
    assert '"total_sold": 29432' in doc.body
    assert 'id="procurement"' in doc.body
    assert '"procurement":' in doc.body
    assert 'href="#forecast"' in doc.body
    assert '"forecast_rows":' in doc.body
    assert '"planning":' in doc.body
    assert "chartSeason" in doc.body
    assert "chartForecast" in doc.body


@pytest.mark.django_db
def test_seed_wiki_keeps_admin_edits_and_deactivation() -> None:
    """seed_wiki на каждом старте затирал правки вики из админки и включал выключенные страницы."""
    from io import StringIO

    from django.core.management import call_command

    call_command("seed_wiki", stdout=StringIO())
    doc = WikiDocument.objects.get(slug="novosystem-telephony-guide")
    assert doc.seed_hash
    doc.body = "<p>Правка менеджера</p>"
    doc.is_active = False
    doc.save()

    out = StringIO()
    call_command("seed_wiki", stdout=out)
    doc.refresh_from_db()
    assert doc.body == "<p>Правка менеджера</p>"
    assert doc.is_active is False
    assert "Skipped Wiki: novosystem-telephony-guide" in out.getvalue()

    call_command("seed_wiki", "--force", stdout=StringIO())
    doc.refresh_from_db()
    assert doc.body != "<p>Правка менеджера</p>"
    assert doc.is_active is False


@pytest.mark.django_db
def test_seed_wiki_refreshes_unedited_page_from_repo() -> None:
    """Неправленная страница обновляется из репозитория (руководство доходит до прода)."""
    from io import StringIO

    from django.core.management import call_command

    from content.management.commands.seed_wiki import body_hash

    call_command("seed_wiki", stdout=StringIO())
    doc = WikiDocument.objects.get(slug="admin-3-0-manager-guide")
    old = "<p>Старая версия из репозитория</p>"
    WikiDocument.objects.filter(pk=doc.pk).update(body=old, seed_hash=body_hash(old))

    call_command("seed_wiki", stdout=StringIO())
    doc.refresh_from_db()
    assert 'id="changelog"' in doc.body


@pytest.mark.django_db
def test_wiki_admin_save_strips_active_content_from_body() -> None:
    """Wiki save in admin sanitizes HTML before persist (Security Swarm XSS)."""
    from django.contrib.admin.sites import AdminSite
    from django.test import RequestFactory

    from content.admin import WikiDocumentAdmin
    from content.models import WikiDocument

    doc = WikiDocument.objects.create(
        slug="xss-strip-test",
        title="XSS strip",
        category="Тест",
        body="<p>safe</p><script>alert(1)</script>",
        is_active=True,
    )
    admin = WikiDocumentAdmin(WikiDocument, AdminSite())
    request = RequestFactory().get("/")
    request.user = User.objects.create_superuser(
        username="wiki-super",
        email="wiki-super@example.com",
        password="password12",
    )
    doc.body = "<p>safe</p><script>alert(1)</script>"
    admin.save_model(request, doc, form=None, change=True)
    doc.refresh_from_db()
    assert "<script" not in doc.body.casefold()
    assert "<p>safe</p>" in doc.body


@pytest.mark.django_db
def test_wiki_browse_requires_permission(client) -> None:
    """User without content.view_wikidocument cannot open Wiki browse."""
    user = User.objects.create_user(
        username="no-wiki",
        email="no-wiki@example.com",
        password="password12",
        is_staff=True,
    )
    client.force_login(user)
    url = reverse("admin:content_wikidocument_browse")
    response = client.get(url)
    assert response.status_code == 403


@pytest.mark.django_db
def test_seed_wiki_guide_explains_lead_contact_verification() -> None:
    """Руководство 3.0: заявка с сайта видна в кабинете после «в работу», КП или галочки."""
    from io import StringIO

    from django.core.management import call_command

    call_command("seed_wiki", stdout=StringIO())
    guide = WikiDocument.objects.get(slug="admin-3-0-manager-guide")
    changelog = guide.body.split('id="changelog"', 1)[1]
    assert 'id="changelog-contact-verified"' in changelog
    assert "контакт подтверждён" in changelog


@pytest.mark.django_db
def test_seed_wiki_guide_explains_contact_verified_only_visibility() -> None:
    """Руководство 3.0: «в работу» и ответ в чате больше не открывают кабинет — только подтверждённый контакт."""
    from io import StringIO

    from django.core.management import call_command

    call_command("seed_wiki", stdout=StringIO())
    guide = WikiDocument.objects.get(slug="admin-3-0-manager-guide")
    body, changelog = guide.body.split('id="changelog"', 1)
    assert 'id="contact-verified"' in body
    assert "Заявка, которую он только что отправил, уже лежит в его кабинете" not in body
    assert 'id="changelog-contact-verified-only"' in changelog
    assert changelog.index("changelog-contact-verified-only") < changelog.index("changelog-chat-telephony-guards")
    row = changelog.split('id="changelog-contact-verified-only"', 1)[1].split("</tr>", 1)[0]
    assert row.count("<td>") + row.count("<td ") == 3
    assert 'href="#contact-verified"' in row


@pytest.mark.django_db
def test_seed_wiki_admin_toggles_leave_checkboxes_for_rows_and_token() -> None:
    """Переключатели заменили галочки полей; выбор строк и удаление токена остались галочками."""
    from io import StringIO

    from django.core.management import call_command

    call_command("seed_wiki", stdout=StringIO())
    guide = WikiDocument.objects.get(slug="admin-3-0-manager-guide")
    changelog = guide.body.split('id="changelog"', 1)[1]
    assert changelog.index("changelog-email-send-once") < changelog.index("changelog-email-queue")
    assert changelog.index("changelog-email-queue") < changelog.index("changelog-admin-toggles")
    assert changelog.index("changelog-admin-toggles") < changelog.index("changelog-tech-support")
    row = changelog.split('id="changelog-admin-toggles"', 1)[1].split("</tr>", 1)[0]
    assert "снимают права" not in row
    assert "удалении токена телефона" in row
    assert "списках групп и прав" in row
    assert "Черновик" in row
    assert "Отправить сразу" in row
    assert "Подтверждён" in row
    assert "Рабочий день / Выходной" in row
    assert "Из мануала / Правлены вручную" in row
    assert "Только закреплённые" in row


@pytest.mark.django_db
def test_seed_wiki_admin_section_is_called_leads() -> None:
    """Журнал хранит историю названий раздела: «Лиды» → «Заявки»; в основном тексте — «Заявки»."""
    from io import StringIO

    from django.core.management import call_command

    call_command("seed_wiki", stdout=StringIO())
    guide = WikiDocument.objects.get(slug="admin-3-0-manager-guide")
    assert "«Работа» → «Лиды»" in guide.body
    assert "В кабинете клиента по-прежнему «Заявки»" in guide.body
    changelog = guide.body.split('id="changelog"', 1)[1]
    assert changelog.index("changelog-leads-label") < changelog.index("changelog-stock-movement")
    assert 'id="changelog-leads-to-zayavki-done"' in guide.body
    assert changelog.index("changelog-leads-to-zayavki-done") < changelog.index("changelog-leads-label")
    main = guide.body.split('id="changelog"', 1)[0]
    import re as _re

    assert not _re.search(r"\bлид(?:а|у|ом|е|ы|ов|ам|ами|ах)?\b", main, _re.IGNORECASE)


@pytest.mark.django_db
def test_seed_wiki_lead_taken_mail_in_guide_and_changelog() -> None:
    """Руководство и журнал объясняют второе письмо noreply после «Взять»."""
    from io import StringIO

    from django.core.management import call_command

    call_command("seed_wiki", stdout=StringIO())
    guide = WikiDocument.objects.get(slug="admin-3-0-manager-guide")
    main, changelog = guide.body.split('id="changelog"', 1)
    assert "Если заявка пришла письмом на sales" in main
    assert "второе письмо от noreply" in main
    assert 'id="changelog-lead-taken-mail"' in changelog
    assert changelog.index("changelog-lead-taken-mail") < changelog.index("changelog-leads-to-zayavki-done")
    taken_row = changelog.split('id="changelog-lead-taken-mail"', 1)[1].split("</tr>", 1)[0]
    assert "уже в работе" in taken_row
    assert "noreply" in taken_row


@pytest.mark.django_db
def test_seed_wiki_stock_movement_cards_on_sku_page() -> None:
    """Журнал и раздел каталога описывают карточки движения остатков на «Артикулах»."""
    from io import StringIO

    from django.core.management import call_command

    call_command("seed_wiki", stdout=StringIO())
    guide = WikiDocument.objects.get(slug="admin-3-0-manager-guide")
    body, changelog = guide.body.split('id="changelog"', 1)
    assert 'id="catalog-stock-movement"' in body
    assert "по выгрузкам" in body
    assert "своих клиентов" in body
    assert "без движения" in body.lower() or "Без движения" in body
    assert "не заменяет снимок склада" in body
    assert changelog.index("changelog-short-stock-file") < changelog.index("changelog-sku-order-scope")
    assert changelog.index("changelog-sku-order-scope") < changelog.index("changelog-stock-snapshots")
    assert changelog.index("changelog-stock-snapshots") < changelog.index("changelog-leads-label")
    assert changelog.index("changelog-stock-movement") < changelog.index("changelog-email-send-once")
    row = changelog.split('id="changelog-stock-movement"', 1)[1].split("</tr>", 1)[0]
    assert "1, 3, 6 и 12" in row
    assert "Отменённые" in row


@pytest.mark.django_db
def test_seed_wiki_retires_mango_guide() -> None:
    """Старая страница АТС не в сиде: если она осталась включённой, seed_wiki её выключает."""
    from io import StringIO

    from django.core.management import call_command

    from content.management.commands.seed_wiki import WIKI_SEEDS

    WikiDocument.objects.create(
        slug="mango-telephony-guide",
        title="Телефония Mango · звонки из CRM",
        body="<p>Mango</p>",
        is_active=True,
    )
    call_command("seed_wiki", stdout=StringIO())
    guide = WikiDocument.objects.get(slug="mango-telephony-guide")
    assert guide.is_active is False
    assert "Mango" not in guide.title
    assert "Mango" not in guide.body
    assert "mango-telephony-guide" not in {str(seed["slug"]) for seed in WIKI_SEEDS}
    manager = WikiDocument.objects.get(slug="admin-3-0-manager-guide")
    assert "Mango" not in manager.body


@pytest.mark.django_db
def test_seed_wiki_today_board_is_the_managers_own_queue() -> None:
    """Руководство: «Сегодня» без чужих звонков, чужая карточка без новой строки, импорт с листа «Клиенты»."""
    from io import StringIO

    from django.core.management import call_command

    call_command("seed_wiki", stdout=StringIO())
    guide = WikiDocument.objects.get(slug="admin-3-0-manager-guide")
    body, changelog = guide.body.split('id="changelog"', 1)
    assert "Чужой плановый звонок на панель не попадает" in body
    assert "в списке её нет" in body
    assert 'id="changelog-firm-directory-scope"' in changelog
    assert 'id="changelog-manager-name-links"' in changelog
    assert "Лист «Пример» не попадает в базу" in body
    assert "Исходящий звонок" in body
    assert changelog.index("changelog-outbound-softphone") < changelog.index("changelog-today-own-queue")
    assert changelog.index("changelog-today-own-queue") < changelog.index("changelog-company-list-view")
    row = changelog.split('id="changelog-today-own-queue"', 1)[1].split("</tr>", 1)[0]
    assert "25.10.2026" in row
    assert "лист «Клиенты»" in row


@pytest.mark.django_db
def test_seed_wiki_says_support_bot_does_not_answer_clients() -> None:
    """Руководство: бот чата не отвечает клиенту, вне часов остаётся автоответ."""
    from io import StringIO

    from django.core.management import call_command

    call_command("seed_wiki", stdout=StringIO())
    guide = WikiDocument.objects.get(slug="admin-3-0-manager-guide")
    body, changelog = guide.body.split('id="changelog"', 1)
    assert "бот клиенту не отвечает" in body
    assert 'id="changelog-quote-issued-email"' in changelog
    assert changelog.index("changelog-quote-issued-email") < changelog.index("changelog-leads-wall-sort")
    assert 'id="changelog-leads-wall-sort"' in changelog
    assert changelog.index("changelog-leads-wall-sort") < changelog.index("changelog-imap-folder")
    assert changelog.index("changelog-imap-folder") < changelog.index("changelog-quote-sku-code")
    assert changelog.index("changelog-quote-sku-code") < changelog.index("changelog-client-manual-quote")
    assert changelog.index("changelog-client-manual-quote") < changelog.index("changelog-client-manual-rows")
    sku_code_row = changelog.split('id="changelog-quote-sku-code"', 1)[1].split("</tr>", 1)[0]
    assert "код артикула" in sku_code_row
    assert changelog.index("changelog-client-manual-rows") < changelog.index("changelog-quote-letter")
    quote_add_row = changelog.split('id="changelog-client-manual-quote"', 1)[1].split("</tr>", 1)[0]
    assert "внутри КП" in quote_add_row
    assert changelog.index("changelog-quote-letter") < changelog.index("changelog-lead-pool")
    manual_row = changelog.split('id="changelog-client-manual-rows"', 1)[1].split("</tr>", 1)[0]
    assert "Добавить ещё один" in manual_row
    assert "З-ГГММДД" in manual_row
    assert changelog.index("changelog-lead-pool") < changelog.index("changelog-support-bot-off")
    quote_row = changelog.split('id="changelog-quote-letter"', 1)[1].split("</tr>", 1)[0]
    assert "26.10.2026" in quote_row
    assert "включает НДС" in quote_row
    assert "не оферта" in quote_row
    assert changelog.index("changelog-support-bot-off") < changelog.index("changelog-outbound-softphone")
    row = changelog.split('id="changelog-support-bot-off"', 1)[1].split("</tr>", 1)[0]
    assert "26.10.2026" in row
    assert "больше не отвечает клиенту" in row


@pytest.mark.django_db
def test_seed_wiki_says_mailbox_takes_requests_not_every_letter() -> None:
    """Руководство: из ящика по умолчанию забираются заявки и запросы КП, не вся папка."""
    from io import StringIO

    from django.core.management import call_command

    call_command("seed_wiki", stdout=StringIO())
    guide = WikiDocument.objects.get(slug="admin-3-0-manager-guide")
    body, changelog = guide.body.split('id="changelog"', 1)
    assert "Какие письма забирать" in body
    assert "формы стоят вместе" in body
    assert 'id="changelog-forms-before-calls"' in changelog
    assert "Обычная переписка" in changelog
    row = changelog.split('id="changelog-imap-intake"', 1)[1].split("</tr>", 1)[0]
    assert "17.11.2026" in row
    assert "Вся папка" in row


@pytest.mark.django_db
def test_manager_guide_describes_my_day() -> None:
    """Журнал обновлений рассказывает про «Мой день» и стоит выше старых записей."""
    from io import StringIO

    from django.core.management import call_command

    call_command("seed_wiki", stdout=StringIO())
    doc = WikiDocument.objects.get(slug="admin-3-0-manager-guide")
    assert 'id="changelog-my-day"' in doc.body
    assert doc.body.index("changelog-my-day") < doc.body.index("changelog-quote-lead-items")
    row = doc.body.split('id="changelog-my-day"', 1)[1].split("</tr>", 1)[0]
    assert "Мой день" in row
    assert "Следующий шаг" in row


@pytest.mark.django_db
def test_manager_guide_explains_how_to_issue_a_quote() -> None:
    """Журнал называет кнопку «Выдать клиенту», а не только статус."""
    from io import StringIO

    from django.core.management import call_command

    call_command("seed_wiki", stdout=StringIO())
    doc = WikiDocument.objects.get(slug="admin-3-0-manager-guide")
    row = doc.body.split('id="changelog-quote-issue-button"', 1)[1].split("</tr>", 1)[0]
    assert "Выдать клиенту" in row
    assert "вручную" in row


@pytest.mark.django_db
def test_manager_guide_describes_the_call_result() -> None:
    """Журнал объясняет блок «Итог звонка» и что делает каждый вариант."""
    from io import StringIO

    from django.core.management import call_command

    call_command("seed_wiki", stdout=StringIO())
    doc = WikiDocument.objects.get(slug="admin-3-0-manager-guide")
    row = doc.body.split('id="changelog-call-result"', 1)[1].split("</tr>", 1)[0]
    assert "Записать итог" in row
    assert "Не дозвонился" in row


@pytest.mark.django_db
def test_manager_guide_describes_lead_and_person_panels() -> None:
    """Журнал описывает верхние блоки заявки и карточки человека."""
    from io import StringIO

    from django.core.management import call_command

    call_command("seed_wiki", stdout=StringIO())
    doc = WikiDocument.objects.get(slug="admin-3-0-manager-guide")
    row = doc.body.split('id="changelog-lead-person-panels"', 1)[1].split("</tr>", 1)[0]
    assert "Что делать сейчас" in row
    assert "Закрыть заявку" in row


@pytest.mark.django_db
def test_manager_guide_describes_list_tabs() -> None:
    """Журнал называет вкладки над списками заявок, клиентов и КП."""
    from io import StringIO

    from django.core.management import call_command

    call_command("seed_wiki", stdout=StringIO())
    doc = WikiDocument.objects.get(slug="admin-3-0-manager-guide")
    row = doc.body.split('id="changelog-list-tabs"', 1)[1].split("</tr>", 1)[0]
    assert "Мои в работе" in row
    assert "Пора вернуться" in row
    assert "Ждут ответа" in row


@pytest.mark.django_db
def test_manager_guide_describes_chat_quote_form_and_lists() -> None:
    """Журнал называет новые кнопки чата и формы КП."""
    from io import StringIO

    from django.core.management import call_command

    call_command("seed_wiki", stdout=StringIO())
    doc = WikiDocument.objects.get(slug="admin-3-0-manager-guide")
    row = doc.body.split('id="changelog-chat-quote-form-lists"', 1)[1].split("</tr>", 1)[0]
    assert "Взять диалог" in row
    assert "Клиент согласился" in row


@pytest.mark.django_db
def test_manager_guide_tells_where_letters_and_orders_are() -> None:
    """Журнал отвечает, где менеджеру смотреть письма и заказы клиента."""
    from io import StringIO

    from django.core.management import call_command

    call_command("seed_wiki", stdout=StringIO())
    doc = WikiDocument.objects.get(slug="admin-3-0-manager-guide")
    row = doc.body.split('id="changelog-orders-letters-view"', 1)[1].split("</tr>", 1)[0]
    assert "Письма" in row
    assert "Заказы" in row


@pytest.mark.django_db
def test_manager_guide_describes_finish_and_moved_dates() -> None:
    """Журнал называет кнопку «Завершить» и перенос просроченного звонка."""
    from io import StringIO

    from django.core.management import call_command

    call_command("seed_wiki", stdout=StringIO())
    doc = WikiDocument.objects.get(slug="admin-3-0-manager-guide")
    row = doc.body.split('id="changelog-workspace-finish"', 1)[1].split("</tr>", 1)[0]
    assert "Завершить" in row
    assert "1С" in row


@pytest.mark.django_db
def test_seed_wiki_full_stock_upload_zeroes_absent_articles() -> None:
    """Журнал и раздел каталога объясняют обнуление отсутствующих в полной выгрузке."""
    from io import StringIO

    from django.core.management import call_command

    call_command("seed_wiki", stdout=StringIO())
    guide = WikiDocument.objects.get(slug="admin-3-0-manager-guide")
    body, changelog = guide.body.split('id="changelog"', 1)
    assert 'id="changelog-uis-two-managers"' in changelog
    assert changelog.index("changelog-uis-two-managers") < changelog.index("changelog-stock-absent-zero")
    uis_row = changelog.split('id="changelog-uis-two-managers"', 1)[1].split("</tr>", 1)[0]
    assert "Кирилл" in uis_row and "Виктория" in uis_row
    assert "204" in uis_row and "205" in uis_row
    assert 'id="changelog-stock-absent-zero"' in changelog
    assert changelog.index("changelog-stock-absent-zero") < changelog.index("changelog-company-intake-guard")
    row = changelog.split('id="changelog-stock-absent-zero"', 1)[1].split("</tr>", 1)[0]
    assert "обнуляет остаток" in row
    assert "которых в файле нет" in body

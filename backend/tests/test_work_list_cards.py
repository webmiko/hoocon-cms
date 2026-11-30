"""Semantic work cards replace database-shaped rows in CRM lists."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import Client as HttpClient
from django.urls import reverse
from django.utils import timezone

from accounts.roles import GROUP_MANAGER
from accounts.services import ensure_staff_groups
from cabinet.models import Order, OrderStatus
from crm.models import Client, Company, Quote, QuoteStatus
from crm.work_lists import build_work_cards
from leads.models import Lead
from supportchat.models import Conversation, ConversationStatus

User = get_user_model()


def _manager(name: str) -> User:
    ensure_staff_groups()
    user = User.objects.create_user(username=name, email=f"{name}@example.com", password="password12", is_staff=True)
    user.groups.add(Group.objects.get(name=GROUP_MANAGER))
    return user


def _card(cards: list[Any]) -> Any:
    assert len(cards) == 1
    return cards[0]


def _labels(card: Any) -> list[str]:
    return [chip.label for chip in card.chips]


@pytest.mark.django_db
def test_free_lead_card_has_one_primary_take_action() -> None:
    manager = _manager("wl-lead")
    lead = Lead.objects.create(
        name="Иван",
        company="Котельная",
        email="ivan@example.com",
        phone="+7 900 111-22-33",
        message="Нужны приводы для дымососа",
        status=Lead.LeadStatus.NEW,
    )

    card = _card(build_work_cards([lead], "lead", manager))

    assert card.title == "Иван, Котельная"
    assert "Форма сайта" in _labels(card)
    assert "Нужны приводы" in card.text
    assert card.primary_label == "Взять в работу"
    assert card.primary_post is True
    assert card.secondary_url == reverse("admin:leads_lead_change", args=[lead.pk])
    tel = [chip for chip in card.chips if chip.url.startswith("tel:")]
    assert tel and tel[0].url == "tel:+79001112233"
    assert tel[0].label == "+7 900 111-22-33"


@pytest.mark.django_db
def test_company_card_puts_the_overdue_next_step_before_the_fields() -> None:
    manager = _manager("wl-company")
    company = Company.objects.create(
        name="Приводснаб",
        city="Нижний Новгород",
        assignee=manager,
        next_contact_at=timezone.now() - timedelta(days=2),
    )

    card = _card(build_work_cards([company], "company", manager))

    assert card.title == "Приводснаб"
    assert "Пора вернуться" in card.subtitle
    assert card.waiting == "2 дн."
    assert card.urgent is True
    assert card.primary_label == "Открыть"


@pytest.mark.django_db
def test_free_conversation_card_is_a_take_task_with_client_words() -> None:
    manager = _manager("wl-chat")
    chat = Conversation.objects.create(
        channel="web",
        external_user_id="visitor-card",
        display_name="Нико",
        status=ConversationStatus.OPEN,
        staff_unread_count=3,
        last_message_at=timezone.now(),
    )
    chat._last_body = "Есть возвратный механизм?"

    card = _card(build_work_cards([chat], "conversation", manager))

    assert card.title == "Нико"
    assert card.text == "Есть возвратный механизм?"
    assert "непрочитано: 3" in _labels(card)
    assert card.primary_label == "Взять диалог"
    assert card.primary_post is True


@pytest.mark.django_db
def test_quote_card_says_the_next_step_not_the_database_status() -> None:
    manager = _manager("wl-quote")
    person = Client.objects.create(name="Ольга", email="olga@example.com", assignee=manager)
    quote = Quote.objects.create(client=person, status=QuoteStatus.DRAFT)

    card = _card(build_work_cards([quote], "quote", manager))

    assert card.title.startswith("КП-")
    assert "Ольга" in card.title
    assert "Проверьте и выдайте клиенту" in card.subtitle
    assert card.primary_label == "Открыть КП"


@pytest.mark.django_db
def test_order_card_shows_delivery_progress_as_work_state() -> None:
    manager = _manager("wl-order")
    person = Client.objects.create(name="Иван", email="order@example.com", assignee=manager)
    order = Order.objects.create(
        client=person,
        number="З-101",
        status=OrderStatus.READY,
        progress=90,
        planned_ship_date=timezone.localdate() + timedelta(days=2),
    )

    card = _card(build_work_cards([order], "order", manager))

    assert card.title == "З-101 · Иван"
    assert "Готов" in _labels(card)
    assert "90%" in card.subtitle
    assert "отгрузка" in card.subtitle.lower()


@pytest.mark.django_db
def test_leads_list_renders_workspace_cards_not_field_rows() -> None:
    manager = _manager("wl-page")
    Lead.objects.create(
        name="Мария",
        company="Арктика",
        email="maria@example.com",
        message="Нужны клапаны",
        status=Lead.LeadStatus.NEW,
    )
    http = HttpClient()
    http.force_login(manager)

    html = http.get(reverse("admin:leads_lead_changelist")).content.decode()

    assert 'class="hoocon-wl__cards"' in html
    assert "Мария, Арктика" in html
    assert "Взять в работу" in html
    assert "Выберите запись" not in html


@pytest.mark.django_db
def test_rma_card_new_case_is_an_urgent_first_reaction() -> None:
    from cabinet.models import RmaCase, RmaStatus

    manager = _manager("wl-rma")
    person = Client.objects.create(name="Пётр", email="rma@example.com", assignee=manager)
    case = RmaCase.objects.create(
        client=person,
        subject="Привод не держит момент",
        serial_number="SN-778",
        status=RmaStatus.NEW,
    )

    card = _card(build_work_cards([case], "rmacase", manager))

    assert "Привод не держит момент" in card.title
    assert "разберите" in card.subtitle
    assert card.urgent is True
    assert card.primary_label == "Разобрать"
    assert "с/н SN-778" in _labels(card)


@pytest.mark.django_db
def test_orders_and_rma_lists_render_work_cards() -> None:
    from cabinet.models import RmaCase

    manager = _manager("wl-pages")
    person = Client.objects.create(name="Светлана", email="s@example.com", assignee=manager)
    Order.objects.create(client=person, number="З-777", status=OrderStatus.IN_PRODUCTION, progress=40)
    RmaCase.objects.create(client=person, subject="Шум в редукторе")
    http = HttpClient()
    http.force_login(manager)

    orders_html = http.get(reverse("admin:cabinet_order_changelist")).content.decode()
    rma_html = http.get(reverse("admin:cabinet_rmacase_changelist")).content.decode()

    assert 'class="hoocon-wl__cards"' in orders_html
    assert "З-777 · Светлана" in orders_html
    assert "готовность 40%" in orders_html
    assert 'class="hoocon-wl__cards"' in rma_html
    assert "Шум в редукторе" in rma_html


@pytest.mark.django_db
def test_card_post_buttons_hit_real_workspace_endpoints() -> None:
    """The «Взять в работу» button posts to the same endpoint as «Мой день»."""
    manager = _manager("wl-post")
    lead = Lead.objects.create(
        name="Константин",
        email="k@example.com",
        status=Lead.LeadStatus.NEW,
    )
    http = HttpClient()
    http.force_login(manager)

    html = http.get(reverse("admin:leads_lead_changelist")).content.decode()
    take_url = reverse("crm-workspace-take-lead", args=[lead.pk])
    assert f'data-hoocon-post-action="{take_url}"' in html

    response = http.post(take_url)
    assert response.status_code == 302
    lead.refresh_from_db()
    assert lead.assignee == manager
    assert lead.status == Lead.LeadStatus.IN_PROGRESS


@pytest.mark.django_db
def test_bulk_action_checkboxes_keep_working_in_card_mode() -> None:
    """Mass actions stay available: each card carries the action-select input."""
    manager = _manager("wl-bulk")
    lead = Lead.objects.create(name="Bulk", email="bulk@example.com", status=Lead.LeadStatus.NEW)
    http = HttpClient()
    http.force_login(manager)

    html = http.get(reverse("admin:leads_lead_changelist")).content.decode()

    assert f'name="_selected_action" value="{lead.pk}"' in html
    assert 'id="hoocon-cards-select-all"' in html


@pytest.mark.django_db
def test_company_card_shows_stop_labels_and_do_not_call_is_never_urgent() -> None:
    """A firm flagged «Не звонить» must not be pushed as an urgent call."""
    from crm.models import WorkLabel

    manager = _manager("wl-labels")
    flag, _created = WorkLabel.objects.get_or_create(code="do_not_call", defaults={"name": "Не звонить"})
    prepaid, _created = WorkLabel.objects.get_or_create(code="prepaid_only", defaults={"name": "Только предоплата"})
    company = Company.objects.create(
        name="Стоп-фирма",
        next_contact_at=timezone.now() - timedelta(days=3),
    )
    company.work_labels.add(flag, prepaid)
    normal = Company.objects.create(
        name="Обычная фирма",
        next_contact_at=timezone.now() - timedelta(days=3),
    )

    card = _card(build_work_cards([company], "company", manager))
    labels = _labels(card)
    assert "Не звонить" in labels
    assert "Только предоплата" in labels
    danger = [chip.label for chip in card.chips if "danger" in chip.cls]
    assert "Не звонить" in danger
    assert card.urgent is False
    assert card.subtitle != "Пора вернуться к клиенту"
    assert card.waiting == ""

    plain = _card(build_work_cards([normal], "company", manager))
    assert plain.urgent is True
    assert plain.subtitle == "Пора вернуться к клиенту"


@pytest.mark.django_db
def test_client_card_phone_is_tel_link_and_shows_assignee() -> None:
    """The phone on the card is dialable, and the owner is visible in shared lists."""
    manager = _manager("wl-contact")
    person = Client.objects.create(
        name="Пётр",
        email="petr@example.com",
        phone="+7 (916) 930-50-67",
        assignee=manager,
    )

    card = _card(build_work_cards([person], "client", manager))

    tel = [chip for chip in card.chips if chip.url.startswith("tel:")]
    assert tel, "phone chip must be a tel: link"
    assert tel[0].url == "tel:+79169305067"
    mailto = [chip for chip in card.chips if chip.url.startswith("mailto:")]
    assert mailto and mailto[0].url == "mailto:petr@example.com"
    assert any(_person_label_text(manager) == chip.label for chip in card.chips)


def _person_label_text(user: Any) -> str:
    return user.get_full_name() or user.get_username()


@pytest.mark.django_db
def test_take_lead_conflict_returns_to_next_list_url() -> None:
    """A lost race from the list goes back to the list, not to «Мой день».

    Single-threaded race is unreachable for a plain manager (a colleague's
    lead is scoped out to 404), so the losing side here is the admin group,
    which sees all leads but still must not steal one.
    """
    from accounts.roles import GROUP_ADMIN

    owner = _manager("wl-take-owner")
    head = User.objects.create_user(
        username="wl-take-head", email="wl-take-head@example.com", password="password12", is_staff=True
    )
    head.groups.add(Group.objects.get(name=GROUP_ADMIN))
    lead = Lead.objects.create(
        name="Гонка",
        email="race@example.com",
        message="x",
        status=Lead.LeadStatus.IN_PROGRESS,
        assignee=owner,
    )
    client = HttpClient()
    client.force_login(head)
    url = reverse("crm-workspace-take-lead", args=[lead.pk])

    resp = client.post(url, {"next": "/admin/leads/lead/?view=wall"})
    assert resp.status_code == 302
    assert resp["Location"] == "/admin/leads/lead/?view=wall"
    lead.refresh_from_db()
    assert lead.assignee_id == owner.pk

    # An external next is dropped — no open redirect, including scheme-relative.
    resp = client.post(url, {"next": "https://evil.example.com/x"})
    assert resp.status_code == 302
    assert "evil.example.com" not in resp["Location"]
    resp = client.post(url, {"next": "//evil.example.com/x"})
    assert resp.status_code == 302
    assert "evil.example.com" not in resp["Location"]

    # A free lead is still taken and opened, next does not hijack success.
    free = Lead.objects.create(name="Свободная", email="free@example.com", message="x", status=Lead.LeadStatus.NEW)
    resp = client.post(reverse("crm-workspace-take-lead", args=[free.pk]), {"next": "/admin/leads/lead/"})
    assert resp.status_code == 302
    assert resp["Location"].endswith(f"/admin/leads/lead/{free.pk}/change/")


@pytest.mark.django_db
def test_take_chat_owned_by_colleague_returns_to_next() -> None:
    """Losing a dialog to a colleague must not open their dialog."""
    manager = _manager("wl-chat-next")
    colleague = _manager("wl-chat-coll")
    conv = Conversation.objects.create(
        channel="web",
        external_user_id="sess-next",
        status=ConversationStatus.OPEN,
        assignee=colleague,
    )
    client = HttpClient()
    client.force_login(manager)
    resp = client.post(
        reverse("crm-workspace-take-chat", args=[conv.pk]),
        {"next": "/admin/supportchat/conversation/"},
    )
    assert resp.status_code == 302
    assert resp["Location"] == "/admin/supportchat/conversation/"


@pytest.mark.django_db
def test_list_view_session_keys_are_per_section() -> None:
    """Rows in contacts must not flip orders into rows."""
    from django.test import RequestFactory

    from crm.admin.list_view import remember_list_view

    factory = RequestFactory()
    request = factory.get("/admin/crm/client/?view=rows")
    request.session = {}
    ctx = remember_list_view(request, "client")
    assert ctx["hoocon_list_view"] == "rows"

    other = factory.get("/admin/cabinet/order/")
    other.session = request.session
    ctx2 = remember_list_view(other, "order")
    assert ctx2["hoocon_list_view"] == "cards"


@pytest.mark.django_db
def test_leads_rows_mode_exposes_list_view_attribute_for_table_js() -> None:
    """The tables JS keys on data-hoocon-list-view; leads must emit it in rows mode."""
    manager = _manager("wl-rows-attr")
    Lead.objects.create(name="R", email="r@example.com", message="x", status=Lead.LeadStatus.NEW)
    client = HttpClient()
    client.force_login(manager)
    html = client.get("/admin/leads/lead/?view=rows").content.decode()
    assert "dataset.hooconListView" in html
    assert '"rows"' in html


@pytest.mark.django_db
def test_lead_card_names_the_other_manager() -> None:
    """A lead someone else owns shows their name, not an anonymous «у коллеги»."""
    me = _manager("wl-mine")
    other = _manager("wl-other")
    other.first_name = "Ольга"
    other.last_name = "Смирнова"
    other.save(update_fields=["first_name", "last_name"])
    lead = Lead.objects.create(
        name="Чужая",
        email="other-lead@example.com",
        status=Lead.LeadStatus.IN_PROGRESS,
        assignee=other,
    )

    card = _card(build_work_cards([lead], "lead", me))

    assert "Ольга Смирнова" in _labels(card)
    assert "у коллеги" not in _labels(card)


@pytest.mark.django_db
def test_order_rma_and_chat_lists_set_the_rows_css_key() -> None:
    """Rows CSS is gated on data-hoocon-list-view. These lists must set it."""
    manager = _manager("wl-dataset")
    http = HttpClient()
    http.force_login(manager)
    for url in (
        reverse("admin:cabinet_order_changelist"),
        reverse("admin:cabinet_rmacase_changelist"),
        reverse("admin:supportchat_conversation_changelist"),
    ):
        html = http.get(url).content.decode()
        assert "dataset.hooconListView" in html, url


@pytest.mark.django_db
def test_company_list_does_not_look_up_the_assignee_per_card() -> None:
    """The company card reads assignee; that must be one join, not a query per row."""
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    manager = _manager("wl-join")
    for index in range(4):
        Company.objects.create(name=f"Фирма {index}", assignee=manager, city="Казань")
    http = HttpClient()
    http.force_login(manager)

    with CaptureQueriesContext(connection) as ctx:
        response = http.get(reverse("admin:crm_company_changelist"))
    assert response.status_code == 200
    point_lookups = [
        query["sql"]
        for query in ctx.captured_queries
        if "auth_user" in query["sql"].lower()
        and " where " in query["sql"].lower()
        and " in (" not in query["sql"].lower()
    ]
    assert len(point_lookups) < 4

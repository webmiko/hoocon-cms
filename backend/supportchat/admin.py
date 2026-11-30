"""Admin for support conversations, messages, and schedule."""

from __future__ import annotations

from typing import Any

from django.contrib import admin, messages
from django.contrib.admin import SimpleListFilter
from django.db.models import Exists, F, OuterRef, QuerySet
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import path, reverse
from django.utils import timezone
from django.utils.html import format_html
from unfold.admin import ModelAdmin, TabularInline

from config.admin_mixins import OpenChangeLinkMixin
from config.admin_toggle import LabeledToggleMixin
from supportchat.models import (
    Conversation,
    ConversationStatus,
    FaqItem,
    Message,
    MessageDirection,
    ReplyTemplate,
    SupportSchedule,
    SupportScheduleDay,
    SupportScheduleInterval,
)
from supportchat.presentation import (
    conversation_party_label,
    message_attachment_is_image,
    message_sender_name,
    staff_public_name,
)
from supportchat.rating import request_client_rating
from supportchat.services import (
    SupportChatError,
    add_staff_note,
    add_staff_reply,
    count_staff_unread,
    delete_unlinked_conversation,
)
from supportchat.staff_actions import active_reply_templates, assign_conversation


def _admin_attachment_url(msg: Message) -> str:
    """Staff-facing attachment URL (private storage — not MEDIA)."""
    if not msg.attachment:
        return ""
    from supportchat.attachments import message_attachment_url

    return message_attachment_url(msg)


def _serialize_admin_messages(qs: QuerySet[Message]) -> list[dict[str, Any]]:
    """Serialize message rows for Admin messenger template / poll JSON."""
    rows: list[dict[str, Any]] = []
    for msg in qs:
        local = timezone.localtime(msg.created_at)
        sender = message_sender_name(msg, staff_view=True)
        if msg.direction == MessageDirection.NOTE:
            sender = f"Заметка · {sender}"
        rows.append(
            {
                "id": msg.pk,
                "direction": msg.direction,
                "body": msg.body,
                "sender_name": sender,
                "attachment_url": _admin_attachment_url(msg),
                "attachment_name": msg.attachment_name,
                "attachment_is_image": message_attachment_is_image(msg),
                "outside_hours": msg.outside_hours,
                "created_at_iso": msg.created_at.isoformat(),
                "created_at_label": local.strftime("%d.%m.%Y %H:%M"),
            },
        )
    return rows


def _chat_messages_for_admin(
    conversation: Conversation,
    *,
    after_id: int | None = None,
) -> list[dict[str, Any]]:
    """Serialize messages for the messenger template (admin-only)."""
    qs = conversation.messages.select_related(
        "author",
        "conversation",
        "conversation__assignee",
        "conversation__client",
        "conversation__lead",
    ).order_by("created_at", "id")
    if after_id is not None:
        qs = qs.filter(id__gt=after_id)
    return _serialize_admin_messages(qs)


class AwaitingManagerFilter(SimpleListFilter):
    """Эскалированные диалоги без единого ответа менеджера."""

    title = "ожидание менеджера"
    parameter_name = "awaiting_manager"

    def lookups(self, request: HttpRequest, model_admin: Any) -> list[tuple[str, str]]:
        return [("yes", "Ждут ответа менеджера")]

    def queryset(self, request: HttpRequest, queryset: QuerySet[Conversation]) -> QuerySet[Conversation]:
        from supportchat.models import MessageDirection

        if self.value() != "yes":
            return queryset
        manager_replied = Message.objects.filter(
            conversation=OuterRef("pk"),
            direction=MessageDirection.OUTBOUND,
            author__isnull=False,
            created_at__gte=OuterRef("ai_escalated_at"),
        )
        return queryset.filter(
            status=ConversationStatus.OPEN,
            ai_escalated_at__isnull=False,
        ).exclude(Exists(manager_replied))


class UnreadFilter(SimpleListFilter):
    """Dialogs with messages nobody has read yet."""

    title = "непрочитанные"
    parameter_name = "unread"

    def lookups(self, request: HttpRequest, model_admin: Any) -> list[tuple[str, str]]:
        return [("yes", "Есть непрочитанные")]

    def queryset(self, request: HttpRequest, queryset: QuerySet[Conversation]) -> QuerySet[Conversation]:
        if self.value() == "yes":
            return queryset.filter(status=ConversationStatus.OPEN, staff_unread_count__gt=0)
        return queryset


class HasMessagesFilter(SimpleListFilter):
    """Скрывает/показывает сессии без единого сообщения."""

    title = "сообщения"
    parameter_name = "has_messages"

    def lookups(self, request: HttpRequest, model_admin: Any) -> list[tuple[str, str]]:
        return [("yes", "С сообщениями"), ("no", "Пустые")]

    def queryset(self, request: HttpRequest, queryset: QuerySet[Conversation]) -> QuerySet[Conversation]:
        has_messages = Exists(Message.objects.filter(conversation=OuterRef("pk")))
        if self.value() == "yes":
            return queryset.filter(has_messages)
        if self.value() == "no":
            return queryset.exclude(has_messages)
        return queryset


@admin.register(Conversation)
class ConversationAdmin(LabeledToggleMixin, OpenChangeLinkMixin, ModelAdmin):
    """Unified support inbox with messenger change view."""

    toggle_labels = {"contact_verified": ("Не подтверждён", "Подтверждён")}

    list_display = (
        "unread_badge",
        "channel_badge",
        "party_label",
        "contact_email",
        "status",
        "assignee",
        "rating",
        "last_message_at",
        "last_preview",
    )
    list_display_links = ("party_label", "contact_email")
    list_filter = ("channel", "status", "assignee", UnreadFilter, AwaitingManagerFilter, HasMessagesFilter)
    search_fields = (
        "display_name",
        "contact_email",
        "external_user_id",
        "client__name",
        "client__company",
        "client__phone",
        "lead__name",
        "lead__company",
        "lead__phone",
    )
    readonly_fields = (
        "channel",
        "external_user_id",
        "page_url",
        "rating",
        "rated_at",
        "last_message_at",
        "staff_unread_count",
        "created_at",
        "updated_at",
        "pdn_consent_at",
        "pdn_policy_version",
    )
    autocomplete_fields = ("assignee", "client", "lead")
    # Messages render in the messenger template (not a tabular inline).
    inlines = ()
    # Сначала непрочитанные (staff_unread_count), затем свежесть; пустые сессии — вниз.
    ordering = (
        "-staff_unread_count",
        F("last_message_at").desc(nulls_last=True),
        "-id",
    )
    change_form_template = "admin/supportchat/conversation/change_form.html"
    change_list_template = "admin/supportchat/conversation/change_list.html"
    list_before_template = "admin/includes/hoocon_page_memo.html"
    actions = ("action_mark_read", "action_close", "action_delete_unlinked")

    fieldsets = (
        (
            "Карточка диалога",
            {
                "fields": (
                    "channel",
                    "external_user_id",
                    "status",
                    "display_name",
                    "contact_email",
                    "page_url",
                    "assignee",
                ),
            },
        ),
        (
            "CRM",
            {
                "fields": ("client", "contact_verified", "lead", "pdn_consent_at", "pdn_policy_version"),
                "classes": ("collapse",),
            },
        ),
        (
            "Метаданные",
            {
                "fields": (
                    "staff_unread_count",
                    "rating",
                    "rated_at",
                    "last_message_at",
                    "created_at",
                    "updated_at",
                ),
                "classes": ("collapse",),
            },
        ),
    )

    def get_ordering(self, request: HttpRequest | None) -> tuple[Any, ...]:
        """Inbox default: unread first; column header sort uses ``?o=``."""
        if request is None:
            return self.ordering
        if request.GET.get("o"):
            return ()
        match = getattr(request, "resolver_match", None)
        url_name = getattr(match, "url_name", "") or ""
        if url_name == "supportchat_conversation_changelist":
            return self.ordering
        return ("-last_message_at", "-id")

    def get_queryset(self, request: HttpRequest) -> QuerySet[Conversation]:
        from django.db.models import OuterRef, Subquery

        last_msg = Message.objects.filter(conversation_id=OuterRef("pk")).order_by(
            "-created_at",
            "-id",
        )
        return (
            super()
            .get_queryset(request)
            .select_related("assignee", "client", "lead")
            .annotate(
                _last_body=Subquery(last_msg.values("body")[:1]),
                _last_direction=Subquery(last_msg.values("direction")[:1]),
            )
        )

    @admin.display(description="Собеседник")
    def party_label(self, obj: Conversation) -> str:
        label = conversation_party_label(obj)
        initial = (label[:1] or "?").upper()
        return format_html(
            '<span class="hoocon-inbox-avatar hoocon-inbox-avatar--{}" aria-hidden="true">'
            "{}</span>"
            '<span class="hoocon-inbox-name">{}</span>',
            obj.channel,
            initial,
            label,
        )

    @admin.display(description="Непрочитано", ordering="staff_unread_count")
    def unread_badge(self, obj: Conversation) -> str:
        if obj.staff_unread_count <= 0:
            return format_html(
                '<span class="hoocon-inbox-unread hoocon-inbox-unread--empty">{}</span>',
                "—",
            )
        return format_html(
            '<span class="hoocon-inbox-unread">{}</span>',
            obj.staff_unread_count,
        )

    @admin.display(description="Канал", ordering="channel")
    def channel_badge(self, obj: Conversation) -> str:
        label = obj.get_channel_display()
        return format_html(
            '<span class="hoocon-channel-badge hoocon-channel-badge--{}">{}</span>',
            obj.channel,
            label,
        )

    @admin.display(description="Последнее")
    def last_preview(self, obj: Conversation) -> str:
        body = getattr(obj, "_last_body", None)
        direction = getattr(obj, "_last_direction", None) or "none"
        if not body:
            return format_html(
                '<span class="hoocon-inbox-preview hoocon-inbox-preview--empty">{}</span>',
                "Нет сообщений",
            )
        text = str(body).replace("\n", " ").strip()
        if len(text) > 56:
            text = text[:55].rstrip() + "…"
        # Desktop keeps arrows; phone CSS hides them via .hoocon-inbox-preview.
        prefix = "← " if direction == "inbound" else "→ "
        return format_html(
            '<span class="hoocon-inbox-preview hoocon-inbox-preview--{}">'
            '<span class="hoocon-inbox-preview__dir">{}</span>{}</span>',
            direction,
            prefix,
            text,
        )

    def get_urls(self) -> list[Any]:
        urls = super().get_urls()
        custom = [
            path(
                "unread-count/",
                self.admin_site.admin_view(self.unread_count_view),
                name="supportchat_conversation_unread_count",
            ),
            path(
                "<path:object_id>/messages/",
                self.admin_site.admin_view(self.messages_poll_view),
                name="supportchat_conversation_messages_poll",
            ),
            path(
                "<path:object_id>/reply/",
                self.admin_site.admin_view(self.reply_view),
                name="supportchat_conversation_reply",
            ),
            path(
                "<path:object_id>/delete-chat/",
                self.admin_site.admin_view(self.delete_chat_view),
                name="supportchat_conversation_delete_chat",
            ),
        ]
        return custom + urls

    def unread_count_view(self, request: HttpRequest) -> JsonResponse:
        if not request.user.has_perm("supportchat.view_conversation"):
            return JsonResponse({"count": 0})
        response = JsonResponse({"count": count_staff_unread()})
        response["Cache-Control"] = "no-store"
        return response

    def messages_poll_view(self, request: HttpRequest, object_id: str) -> JsonResponse:
        """GET JSON messages newer than ?after= for live Admin messenger."""
        if not request.user.has_perm("supportchat.view_conversation"):
            return JsonResponse({"messages": []}, status=403)
        conversation = get_object_or_404(
            Conversation.objects.select_related("assignee"),
            pk=object_id,
        )
        from config.query_int import query_int

        after_id = query_int(request.GET.get("after")) or 0
        payload = _chat_messages_for_admin(conversation, after_id=after_id)
        # Read-only poll — do not clear unread on GET (change_view marks read).
        response = JsonResponse({"messages": payload})
        response["Cache-Control"] = "no-store"
        return response

    def reply_view(self, request: HttpRequest, object_id: str) -> HttpResponse:
        change_url = reverse("admin:supportchat_conversation_change", args=[object_id])
        change_url = f"{change_url}#hoocon-messenger"
        if request.method != "POST":
            return HttpResponseRedirect(change_url)
        if not request.user.has_perm("supportchat.change_conversation"):
            messages.error(request, "Недостаточно прав для ответа.")
            return HttpResponseRedirect(change_url)
        conversation = get_object_or_404(Conversation, pk=object_id)
        body = (request.POST.get("reply_body") or "").strip()
        user = request.user
        if not user.is_authenticated:
            messages.error(request, "Недостаточно прав для ответа.")
            return HttpResponseRedirect(change_url)
        is_note = bool(request.POST.get("is_note"))
        try:
            if is_note:
                add_staff_note(conversation, body, author=user)
                messages.success(request, "Заметка сохранена (клиенту не видна).")
                return HttpResponseRedirect(change_url)
            msg = add_staff_reply(conversation, body, author=user)
        except SupportChatError as exc:
            messages.error(request, str(exc))
            return HttpResponseRedirect(change_url)
        from supportchat.tasks import deliver_outbound_message

        deliver_outbound_message.delay(msg.pk)
        messages.success(request, "Ответ отправлен.")
        return HttpResponseRedirect(change_url)

    def delete_chat_view(self, request: HttpRequest, object_id: str) -> HttpResponse:
        """POST: hard-delete unlinked conversation (same rule as staff API)."""
        changelist = reverse("admin:supportchat_conversation_changelist")
        change_url = reverse("admin:supportchat_conversation_change", args=[object_id])
        if request.method != "POST":
            return HttpResponseRedirect(change_url)
        if not request.user.has_perm("supportchat.delete_conversation"):
            messages.error(request, "Недостаточно прав для удаления диалога.")
            return HttpResponseRedirect(change_url)
        conversation = get_object_or_404(Conversation, pk=object_id)
        try:
            delete_unlinked_conversation(conversation)
        except SupportChatError as exc:
            messages.error(request, str(exc))
            return HttpResponseRedirect(change_url)
        messages.success(request, "Диалог удалён.")
        return HttpResponseRedirect(changelist)

    def change_view(
        self,
        request: HttpRequest,
        object_id: str,
        form_url: str = "",
        extra_context: dict[str, Any] | None = None,
    ) -> HttpResponse:
        extra = dict(extra_context or {})
        conversation = get_object_or_404(
            Conversation.objects.select_related("assignee", "client", "lead"),
            pk=object_id,
        )
        from supportchat.gigachat.busy_followup import clear_staff_unread_allowed

        if (
            conversation.staff_unread_count
            and request.user.has_perm("supportchat.change_conversation")
            and clear_staff_unread_allowed(conversation)
        ):
            conversation.staff_unread_count = 0
            conversation.save(update_fields=["staff_unread_count", "updated_at"])
        extra["reply_url"] = reverse(
            "admin:supportchat_conversation_reply",
            args=[object_id],
        )
        extra["messages_poll_url"] = reverse(
            "admin:supportchat_conversation_messages_poll",
            args=[object_id],
        )
        extra["delete_chat_url"] = reverse(
            "admin:supportchat_conversation_delete_chat",
            args=[object_id],
        )
        extra["chat_deletable"] = conversation.client_id is None and request.user.has_perm(
            "supportchat.delete_conversation"
        )
        chat_messages = _chat_messages_for_admin(conversation)
        extra["chat_messages"] = chat_messages
        extra["chat_last_message_id"] = chat_messages[-1]["id"] if chat_messages else 0
        party = conversation_party_label(conversation)
        extra["chat_party_label"] = party
        extra["chat_client_initial"] = (party[:1] or "?").upper()
        extra["chat_assignee_name"] = staff_public_name(conversation.assignee)
        extra["reply_templates"] = active_reply_templates()
        from crm.chat_card import build_chat_card

        extra["chat_card"] = build_chat_card(conversation, request.user)
        return super().change_view(request, object_id, form_url, extra)

    def get_list_display(self, request: HttpRequest) -> tuple[Any, ...]:
        """The client rating column is for the head of sales, not for the daily inbox."""
        from accounts.roles import staff_sees_all_leads

        columns = tuple(super().get_list_display(request))
        if staff_sees_all_leads(request.user):
            return columns
        return tuple(name for name in columns if name != "rating")

    def get_list_filter(self, request: HttpRequest) -> list[Any]:
        """A manager filters by channel, status and unread; the tabs cover «мои»."""
        from accounts.roles import staff_sees_all_leads

        filters = list(super().get_list_filter(request))
        if staff_sees_all_leads(request.user):
            return filters
        return [item for item in filters if item != "assignee"]

    def changelist_view(
        self,
        request: HttpRequest,
        extra_context: dict[str, Any] | None = None,
    ) -> HttpResponse:
        from django.db.models import Avg, Count

        extra = dict(extra_context or {})
        stats = Conversation.objects.filter(rating__isnull=False).aggregate(
            avg=Avg("rating"),
            count=Count("id"),
        )
        if stats["count"]:
            extra["rating_stats"] = {
                "count": stats["count"],
                "avg": round(float(stats["avg"]), 1),
            }
        from crm.admin.list_view import remember_list_view

        extra.update(remember_list_view(request, "conversation"))
        extra["hoocon_tabs"] = self._list_tabs(request)
        return super().changelist_view(request, extra)

    def _list_tabs(self, request: HttpRequest) -> list[Any]:
        """«Непрочитанные / Ждут менеджера / Мои / Закрытые» above the inbox."""
        from django.db.models import Q

        from crm.list_tabs import TabSpec, build_list_tabs

        waiting = Exists(
            Message.objects.filter(
                conversation=OuterRef("pk"),
                direction=MessageDirection.OUTBOUND,
                author__isnull=False,
                created_at__gte=OuterRef("ai_escalated_at"),
            ),
        )
        specs = [
            TabSpec("Все", hint="Все диалоги"),
            TabSpec(
                "Непрочитанные",
                {"unread": "yes"},
                Q(status=ConversationStatus.OPEN, staff_unread_count__gt=0),
                "Клиент написал, а вы ещё не открывали",
            ),
            TabSpec(
                "Ждут менеджера",
                {"awaiting_manager": "yes"},
                Q(status=ConversationStatus.OPEN, ai_escalated_at__isnull=False) & ~Q(waiting),
                "Бот передал диалог, ответа человека ещё нет",
            ),
            TabSpec(
                "Мои",
                {"assignee__id__exact": str(request.user.pk)},
                Q(assignee_id=request.user.pk),
                "Диалоги, которые ведёте вы",
            ),
            TabSpec("Закрытые", {"status__exact": "closed"}, Q(status=ConversationStatus.CLOSED), "Вопрос решён"),
        ]
        return build_list_tabs(request.GET, self.get_queryset(request), specs)

    def save_model(
        self,
        request: HttpRequest,
        obj: Conversation,
        form: Any,
        change: bool,
    ) -> None:
        if "client" in (form.changed_data or []) and obj.client_id:
            obj.contact_verified = True
        super().save_model(request, obj, form, change)
        if change and "assignee" in (form.changed_data or []):
            assign_conversation(obj, obj.assignee, actor=request.user if request.user.is_authenticated else None)
        if change and "status" in (form.changed_data or []) and obj.status == ConversationStatus.CLOSED:
            request_client_rating(obj)

    @admin.action(description="Отметить прочитанными", permissions=("change",))
    def action_mark_read(
        self,
        request: HttpRequest,
        queryset: QuerySet[Conversation],
    ) -> None:
        from django.db.models import Exists, OuterRef, Q

        from supportchat.gigachat.busy_followup import staff_acknowledgement_pending
        from supportchat.models import Message, MessageDirection

        manager_replied = Message.objects.filter(
            conversation=OuterRef("pk"),
            direction=MessageDirection.OUTBOUND,
            author__isnull=False,
            created_at__gte=OuterRef("ai_escalated_at"),
        )
        eligible = queryset.filter(
            Q(ai_escalated_at__isnull=True) | Exists(manager_replied),
        )
        updated = eligible.update(staff_unread_count=0)
        skipped = sum(1 for conv in queryset if staff_acknowledgement_pending(conv))
        if skipped:
            self.message_user(
                request,
                f"Прочитано: {updated}. Ожидают ответа менеджера (не сброшено): {skipped}.",
            )
        else:
            self.message_user(request, f"Прочитано: {updated}")

    @admin.action(description="Закрыть диалоги", permissions=("change",))
    def action_close(
        self,
        request: HttpRequest,
        queryset: QuerySet[Conversation],
    ) -> None:
        # Re-evaluating ``queryset`` after update() would hit a «status=open»
        # filter from the changelist and return nothing.
        pks = list(queryset.exclude(status=ConversationStatus.CLOSED).values_list("pk", flat=True))
        updated = Conversation.objects.filter(pk__in=pks).update(status=ConversationStatus.CLOSED)
        for conv in Conversation.objects.filter(pk__in=pks):
            request_client_rating(conv)
        self.message_user(request, f"Закрыто: {updated}")

    @admin.action(description="Удалить (без CRM)", permissions=("delete",))
    def action_delete_unlinked(
        self,
        request: HttpRequest,
        queryset: QuerySet[Conversation],
    ) -> None:
        if not request.user.has_perm("supportchat.delete_conversation"):
            self.message_user(request, "Недостаточно прав для удаления.", level=messages.ERROR)
            return
        deleted = 0
        blocked = 0
        for conv in queryset:
            try:
                delete_unlinked_conversation(conv)
                deleted += 1
            except SupportChatError:
                blocked += 1
        if deleted:
            self.message_user(request, f"Удалено: {deleted}")
        if blocked:
            self.message_user(
                request,
                f"Пропущено (привязаны к CRM): {blocked}",
                level=messages.WARNING,
            )


class SupportScheduleIntervalInline(TabularInline):
    model = SupportScheduleInterval
    extra = 1
    fields = ("start_time", "end_time")


class SupportScheduleDayInline(LabeledToggleMixin, TabularInline):
    model = SupportScheduleDay
    extra = 0
    toggle_labels = {"is_closed": ("Рабочий день", "Выходной")}
    fields = ("weekday", "is_closed")
    show_change_link = True
    # Intervals edited on day change — keep day list simple.
    max_num = 7


@admin.register(SupportScheduleDay)
class SupportScheduleDayAdmin(LabeledToggleMixin, ModelAdmin):
    toggle_labels = {"is_closed": ("Рабочий день", "Выходной")}
    list_display = ("__str__", "weekday", "is_closed", "schedule")
    list_filter = ("is_closed", "weekday")
    inlines = (SupportScheduleIntervalInline,)
    ordering = ("weekday",)


@admin.register(SupportSchedule)
class SupportScheduleAdmin(ModelAdmin):
    list_display = ("__str__", "timezone", "updated_at")
    inlines = (SupportScheduleDayInline,)
    fields = ("timezone", "auto_reply_outside_hours", "updated_at")
    readonly_fields = ("updated_at",)

    def has_add_permission(self, request: HttpRequest) -> bool:
        return not SupportSchedule.objects.exists()

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    def changelist_view(
        self,
        request: HttpRequest,
        extra_context: dict[str, Any] | None = None,
    ) -> HttpResponse:
        schedule = SupportSchedule.load()
        return redirect(
            reverse("admin:supportchat_supportschedule_change", args=[schedule.pk]),
        )


@admin.register(FaqItem)
class FaqItemAdmin(ModelAdmin):
    """Вопросы-ответы для быстрых кнопок виджета чата на сайте."""

    list_display = (
        "question",
        "question_short",
        "order",
        "answer",
        "is_active",
        "show_in_chat",
        "show_on_home",
    )
    list_display_links = ("question",)
    list_editable = ("order", "is_active", "show_in_chat", "show_on_home")
    list_filter = ("is_active", "show_in_chat", "show_on_home")
    search_fields = ("question", "answer")
    ordering = ("order", "id")
    fieldsets = (
        (
            None,
            {
                "fields": (
                    "question",
                    "question_short",
                    "answer",
                    "order",
                    "is_active",
                    "show_in_chat",
                    "show_on_home",
                ),
            },
        ),
    )


@admin.register(ReplyTemplate)
class ReplyTemplateAdmin(ModelAdmin):
    """Canned replies for the Admin composer and ``/t`` messenger command."""

    list_display = ("slug", "title", "order", "is_active")
    list_display_links = ("slug", "title")
    list_editable = ("order", "is_active")
    list_filter = ("is_active",)
    search_fields = ("slug", "title", "body")
    ordering = ("order", "id")


@admin.register(Message)
class MessageAdmin(ModelAdmin):
    """Optional message list for debugging (staff)."""

    list_display = (
        "id",
        "conversation",
        "direction",
        "outside_hours",
        "created_at",
        "short_body",
    )
    list_select_related = ("conversation",)
    list_filter = ("direction", "outside_hours", "conversation__channel")
    search_fields = ("body", "external_message_id")
    readonly_fields = (
        "conversation",
        "direction",
        "body",
        "external_message_id",
        "author",
        "outside_hours",
        "raw_payload",
        "created_at",
    )

    @admin.display(description="текст")
    def short_body(self, obj: Message) -> str:
        return obj.body[:80]

    def has_add_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    def has_module_permission(self, request: HttpRequest) -> bool:
        """Hide raw webhook payloads from the sidebar except for superusers."""
        return bool(request.user and request.user.is_superuser)

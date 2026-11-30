"""Render semantic work cards in CRM changelists."""

from __future__ import annotations

from typing import Any

from django import template

from crm.work_lists import build_work_cards

register = template.Library()


@register.inclusion_tag("admin/includes/hoocon_work_cards.html", takes_context=True)
def hoocon_work_cards(context: template.Context, objects: Any, kind: str) -> dict[str, Any]:
    """Build cards from the current page queryset of the changelist.

    ``objects`` is ``cl.result_list`` — the same page Django would render
    as table rows, so pagination, filters and scoping are unchanged.
    """
    request = context.get("request")
    user = getattr(request, "user", None)
    cards = build_work_cards(list(objects), kind, user) if user is not None else []
    cl = context.get("cl")
    show_selection = False
    if cl is not None and request is not None:
        show_selection = bool(cl.model_admin.get_actions(request))
    return {
        "cards": cards,
        "show_selection": show_selection,
        "STATIC_VERSION": context.get("STATIC_VERSION", ""),
        # The shared empty-state include needs the changelist context.
        "cl": cl,
        "has_add_permission": context.get("has_add_permission"),
        "is_popup": context.get("is_popup"),
        "to_field": context.get("to_field"),
    }

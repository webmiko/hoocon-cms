"""Requisites of the legal unit a person belongs to.

A company card holds the head office. A branch holds its own name, INN and
address. The quote letter and the cabinet read this helper, so both show
the same party.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import cast

from crm.models import Client, Company, CompanyBranch


@dataclass(frozen=True)
class PartyRequisites:
    """Name and requisites printed for one client."""

    name: str
    inn: str
    legal_address: str
    phone: str
    email: str
    website: str


def party_requisites(client: Client) -> PartyRequisites:
    """Return branch requisites when the person is on a branch of their firm.

    A branch link that points at another firm is ignored: the company card
    stays the source of requisites.
    """
    org = cast("Company | None", client.company_ref) if client.company_ref_id else None
    branch = _branch_of(client, org)
    if branch is not None:
        return PartyRequisites(
            name=(branch.name or "").strip(),
            inn=(branch.inn or "").strip(),
            legal_address=(branch.legal_address or "").strip(),
            phone=(branch.phone or "").strip(),
            email=(branch.email or "").strip(),
            website=((org.website if org is not None else "") or "").strip(),
        )
    name = (
        ((org.name if org is not None else "") or "").strip()
        or (client.company or "").strip()
        or (client.name or "").strip()
        or client.email
    )
    return PartyRequisites(
        name=name,
        inn=((org.inn if org is not None else "") or "").strip(),
        legal_address=((org.legal_address if org is not None else "") or "").strip(),
        phone=((org.phone if org is not None else "") or "").strip(),
        email=((org.email if org is not None else "") or "").strip(),
        website=((org.website if org is not None else "") or "").strip(),
    )


def _branch_of(client: Client, org: Company | None) -> CompanyBranch | None:
    """Branch of this person, only when it belongs to the linked company."""
    if not client.branch_id:
        return None
    branch = cast("CompanyBranch | None", client.branch)
    if branch is None:
        return None
    if org is not None and branch.company_id != org.pk:
        return None
    if org is None:
        return None
    return branch

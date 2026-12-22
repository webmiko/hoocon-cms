"""Decide whether a new firm is already in CRM, or only looks like one.

Same INN, phone or email means the company is already there. A similar
name with a different INN and different contacts is not enough to merge:
the manager chooses a separate company or a branch.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import cast

from crm.models import Client, Company, CompanyBranch
from crm.phones import split_phone_numbers
from crm.telephony import normalize_phone_digits
from crm.work_labels import loose_company_key
from leads.services import normalize_company_label

FOREIGN_BRANCH_ERROR = (
    "Найденная компания закреплена за коллегой — добавить филиал может ответственный или администратор. "
    "Выберите «Отдельная компания» или обратитесь к администратору."
)
FOREIGN_EXISTS_ERROR = "Компания уже есть и закреплена за коллегой — обратитесь к администратору."
SAME_KEY_ERROR = (
    "Карточка с точно таким же названием уже есть — уточните название "
    "(например, добавьте город), чтобы создать отдельную компанию."
)

_GENERIC_TOKENS = frozenset(
    {
        "климат",
        "вентиляция",
        "системы",
        "система",
        "технологии",
        "сервис",
        "группа",
        "групп",
        "завод",
        "компания",
        "инжиниринг",
        "решения",
        "проект",
        "регион",
        "торг",
        "трейд",
    },
)


@dataclass(frozen=True)
class CompanyMatch:
    """One existing firm that the new card may be duplicating."""

    company: Company
    reason: str
    branch: CompanyBranch | None = None


@dataclass(frozen=True)
class IntakeCheck:
    """Result of checking a firm before it is created."""

    kind: str
    match: CompanyMatch | None = None

    @property
    def exists(self) -> bool:
        return self.kind == "exists"

    @property
    def needs_choice(self) -> bool:
        return self.kind == "ask"


class CompanyIntakeIndex:
    """In-memory copy of every firm card: one query batch, then zero SQL per check."""

    def __init__(self) -> None:
        self._by_inn: dict[str, tuple[Company, CompanyBranch | None]] = {}
        self._by_company_phone: dict[str, tuple[Company, CompanyBranch | None]] = {}
        self._by_company_email: dict[str, tuple[Company, CompanyBranch | None]] = {}
        self._by_client_phone: dict[str, Company] = {}
        self._by_client_email: dict[str, Company] = {}
        self._by_company_key: dict[str, Company] = {}
        self._by_loose_name: dict[str, list[Company]] = {}
        self._entries: dict[int, tuple[Company, str, frozenset[str]]] = {}
        self._org_inns: dict[int, set[str]] = {}

    @classmethod
    def from_db(cls) -> CompanyIntakeIndex:
        """Load every company once and copy the matchable fields into memory."""
        index = cls()
        for org in Company.objects.all().prefetch_related("branches", "phones", "clients"):
            index._load_company(org)
        return index

    def _load_company(self, org: Company) -> None:
        self.register_company(org)
        for branch in org.branches.all():
            self.register_branch(org, branch)
        for person in org.clients.all():
            self.register_client(org, person)
        for row in org.phones.all():
            for digits in _phone_set(row.phone_digits or row.number):
                self._by_company_phone.setdefault(digits, (org, None))

    def register_company(self, org: Company) -> None:
        """Index (or refresh) the head-office fields of one firm card."""
        loose = loose_company_key(org.name)
        bucket = self._by_loose_name.setdefault(loose, []) if loose else []
        if loose and all(other.pk != org.pk for other in bucket):
            bucket.append(org)
        if org.company_key:
            self._by_company_key[org.company_key] = org
        inn = _inn_digits(org.inn)
        if inn:
            self._by_inn.setdefault(inn, (org, None))
            self._org_inns.setdefault(org.pk or 0, set()).add(inn)
        else:
            self._org_inns.setdefault(org.pk or 0, set())
        for digits in _phone_set(org.phone):
            self._by_company_phone.setdefault(digits, (org, None))
        for email in _email_set(org.email):
            self._by_company_email.setdefault(email, (org, None))
        self._entries[org.pk or 0] = (org, loose, frozenset(_distinct_tokens(loose)))

    def register_branch(self, org: Company, branch: CompanyBranch) -> None:
        """Index one branch under its firm: INN, phone and email point at the pair."""
        inn = _inn_digits(branch.inn)
        if inn:
            self._by_inn.setdefault(inn, (org, branch))
            self._org_inns.setdefault(org.pk or 0, set()).add(inn)
        for digits in _phone_set(branch.phone):
            self._by_company_phone.setdefault(digits, (org, branch))
        for email in _email_set(branch.email):
            self._by_company_email.setdefault(email, (org, branch))

    def register_client(self, org: Company, client: Client) -> None:
        """Index a person's own phone and email — they only raise a question."""
        for digits in _phone_set(client.phone_digits or client.phone):
            self._by_client_phone.setdefault(digits, org)
        for email in _email_set(client.email):
            self._by_client_email.setdefault(email, org)

    def companies(self) -> list[Company]:
        """Every indexed firm card, in first-seen order."""
        return [entry[0] for entry in self._entries.values()]

    def check(self, *, name: str, inn: str = "", phone: str = "", email: str = "") -> IntakeCheck:
        """Classify a firm that someone is about to add, without touching the DB."""
        incoming_inn = _inn_digits(inn)
        incoming_phones = _phone_set(phone)
        incoming_emails = _email_set(email)

        if incoming_inn and incoming_inn in self._by_inn:
            org, branch = self._by_inn[incoming_inn]
            return IntakeCheck("exists", CompanyMatch(org, "inn", branch))

        for digits in incoming_phones:
            hit = self._by_company_phone.get(digits)
            if hit is not None:
                return IntakeCheck("exists", CompanyMatch(hit[0], "contact", hit[1]))
        for mail in incoming_emails:
            hit = self._by_company_email.get(mail)
            if hit is not None:
                return IntakeCheck("exists", CompanyMatch(hit[0], "contact", hit[1]))

        incoming_key = normalize_company_label(name)
        if incoming_key and incoming_key in self._by_company_key:
            return IntakeCheck("exists", CompanyMatch(self._by_company_key[incoming_key], "name"))

        incoming_loose = loose_company_key(name)
        if len(incoming_loose) >= 3 and incoming_loose in self._by_loose_name:
            org = self._by_loose_name[incoming_loose][0]
            if incoming_inn and self._org_inns.get(org.pk or 0) and incoming_inn not in self._org_inns[org.pk or 0]:
                return IntakeCheck("ask", CompanyMatch(org, "name"))
            return IntakeCheck("exists", CompanyMatch(org, "name"))

        if len(incoming_loose) >= 4:
            incoming_tokens = frozenset(_distinct_tokens(incoming_loose))
            best: Company | None = None
            best_score = 0
            for org, loose, other_tokens in self._entries.values():
                score = _name_score(incoming_loose, loose, incoming_tokens, other_tokens)
                if score > best_score:
                    best = org
                    best_score = score
            if best is not None and best_score > 0:
                return IntakeCheck("ask", CompanyMatch(best, "name"))

        for digits in incoming_phones:
            person_org = self._by_client_phone.get(digits)
            if person_org is not None:
                return IntakeCheck("ask", CompanyMatch(person_org, "person_contact"))
        for mail in incoming_emails:
            person_org = self._by_client_email.get(mail)
            if person_org is not None:
                return IntakeCheck("ask", CompanyMatch(person_org, "person_contact"))

        return IntakeCheck("new")


def check_company_intake(
    *,
    name: str,
    inn: str = "",
    phone: str = "",
    email: str = "",
    index: CompanyIntakeIndex | None = None,
) -> IntakeCheck:
    """Classify a firm that someone is about to add.

    ``exists`` — INN, phone or email already belong to a card, or the name
    matches and nothing contradicts it.
    ``ask`` — the name is similar, but INN and contacts point elsewhere.
    ``new`` — no close card.

    A single form check runs a few targeted indexed queries; batch callers
    (Excel import) pass a shared :class:`CompanyIntakeIndex` instead.
    """
    if index is not None:
        return index.check(name=name, inn=inn, phone=phone, email=email)
    return _check_company_intake_targeted(name=name, inn=inn, phone=phone, email=email)


def _check_company_intake_targeted(*, name: str, inn: str, phone: str, email: str) -> IntakeCheck:
    """One-off intake check with narrow indexed queries, not a full-table scan."""
    incoming_inn = _inn_digits(inn)
    incoming_phones = _phone_set(phone)
    incoming_emails = _email_set(email)

    if incoming_inn:
        org = Company.objects.filter(inn=incoming_inn).first()
        if org is not None:
            return IntakeCheck("exists", CompanyMatch(org, "inn"))
        branch = CompanyBranch.objects.select_related("company").filter(inn=incoming_inn).first()
        if branch is not None:
            return IntakeCheck("exists", CompanyMatch(cast("Company", branch.company), "inn", branch))

    if incoming_phones:
        from crm.models import CompanyPhone

        row = CompanyPhone.objects.select_related("company").filter(phone_digits__in=incoming_phones).first()
        if row is not None:
            return IntakeCheck("exists", CompanyMatch(cast("Company", row.company), "contact"))
        for org in Company.objects.exclude(phone="").only("pk", "name", "phone"):
            if incoming_phones & _phone_set(org.phone):
                full = Company.objects.get(pk=org.pk)
                return IntakeCheck("exists", CompanyMatch(full, "contact"))
        for branch in CompanyBranch.objects.exclude(phone="").select_related("company"):
            if incoming_phones & _phone_set(branch.phone):
                return IntakeCheck("exists", CompanyMatch(cast("Company", branch.company), "contact", branch))
    if incoming_emails:
        for org in Company.objects.exclude(email="").only("pk", "name", "email"):
            if incoming_emails & _email_set(org.email):
                full = Company.objects.get(pk=org.pk)
                return IntakeCheck("exists", CompanyMatch(full, "contact"))
        for branch in CompanyBranch.objects.exclude(email="").select_related("company"):
            if incoming_emails & _email_set(branch.email):
                return IntakeCheck("exists", CompanyMatch(cast("Company", branch.company), "contact", branch))

    incoming_key = normalize_company_label(name)
    if incoming_key:
        org = Company.objects.filter(company_key=incoming_key).first()
        if org is not None:
            return IntakeCheck("exists", CompanyMatch(org, "name"))

    incoming_loose = loose_company_key(name)
    rows = list(Company.objects.values_list("pk", "name"))
    if len(incoming_loose) >= 3:
        exact = [(pk, label) for pk, label in rows if loose_company_key(label) == incoming_loose]
        if exact:
            org = Company.objects.get(pk=exact[0][0])
            if incoming_inn:
                known = {_inn_digits(org.inn)} - {""}
                branch_inns = CompanyBranch.objects.filter(company=org).values_list("inn", flat=True)
                known |= {digits for digits in (_inn_digits(raw) for raw in branch_inns) if digits}
                if known and incoming_inn not in known:
                    return IntakeCheck("ask", CompanyMatch(org, "name"))
            return IntakeCheck("exists", CompanyMatch(org, "name"))

    if len(incoming_loose) >= 4:
        incoming_tokens = frozenset(_distinct_tokens(incoming_loose))
        best_pk = 0
        best_score = 0
        for pk, label in rows:
            loose = loose_company_key(label)
            score = _name_score(incoming_loose, loose, incoming_tokens, frozenset(_distinct_tokens(loose)))
            if score > best_score:
                best_pk = pk
                best_score = score
        if best_pk and best_score > 0:
            return IntakeCheck("ask", CompanyMatch(Company.objects.get(pk=best_pk), "name"))

    if incoming_phones:
        person = (
            Client.objects.select_related("company_ref")
            .filter(phone_digits__in=incoming_phones, company_ref__isnull=False)
            .first()
        )
        if person is not None and person.company_ref is not None:
            return IntakeCheck("ask", CompanyMatch(cast("Company", person.company_ref), "person_contact"))
    if incoming_emails:
        person = (
            Client.objects.select_related("company_ref")
            .filter(email__in=incoming_emails, company_ref__isnull=False)
            .first()
        )
        if person is not None and person.company_ref is not None:
            return IntakeCheck("ask", CompanyMatch(cast("Company", person.company_ref), "person_contact"))

    return IntakeCheck("new")


def exists_message(match: CompanyMatch, *, can_open: bool) -> str:
    """Manager-facing sentence: the firm is already in the list."""
    if not can_open:
        return "Уже есть такая компания."
    if match.branch is not None:
        return f"Уже есть такая компания: «{match.company.name}», филиал «{match.branch.name}»."
    return f"Уже есть такая компания: «{match.company.name}»."


def ask_message(match: CompanyMatch, *, can_open: bool) -> str:
    """Ask whether a look-alike name is a new firm or a branch."""
    if match.reason == "person_contact":
        if can_open:
            return (
                f"Телефон или почта уже встречаются у контакта в «{match.company.name}», "
                "но сама фирма другая. Это отдельная компания или филиал?"
            )
        return (
            "Телефон или почта уже встречаются у контакта в компании коллеги. "
            "Если это отдельная компания — выберите «Отдельная компания», иначе обратитесь к администратору."
        )
    if can_open:
        return f"Похоже на «{match.company.name}», но ИНН и контакты другие. Это отдельная компания или филиал?"
    return (
        "Похожая компания уже закреплена за коллегой. Если это отдельная компания — "
        "выберите «Отдельная компания», иначе обратитесь к администратору."
    )


def _name_score(left: str, right: str, left_tokens: frozenset[str], right_tokens: frozenset[str]) -> int:
    if not left or not right:
        return 0
    if left == right:
        return 100
    shorter, longer = (left, right) if len(left) <= len(right) else (right, left)
    if len(shorter) >= 6 and shorter in longer:
        return 80
    shared = left_tokens & right_tokens
    if not shared:
        return 0
    return 40 + max(len(token) for token in shared)


def _distinct_tokens(loose: str) -> set[str]:
    return {token for token in loose.split() if len(token) >= 5 and token not in _GENERIC_TOKENS}


def _phone_set(raw: str) -> set[str]:
    found: set[str] = set()
    for number in split_phone_numbers(raw or ""):
        digits = normalize_phone_digits(number)
        if len(digits) >= 10:
            found.add(digits)
    if not found:
        digits = normalize_phone_digits(raw or "")
        if len(digits) >= 10:
            found.add(digits)
    return found


def _email_set(raw: str) -> set[str]:
    found: set[str] = set()
    for chunk in (raw or "").replace(",", ";").split(";"):
        email = chunk.strip().casefold()
        if "@" in email:
            found.add(email)
    return found


def _inn_digits(raw: str) -> str:
    digits = "".join(ch for ch in (raw or "") if ch.isdigit())
    if len(digits) in (10, 12):
        return digits
    return ""


def viewer_may_open(user: object, company: Company) -> bool:
    """Whether this staff user may see the matched company card."""
    from crm.services import scope_company_directory_for_manager

    if user is None or not getattr(user, "is_authenticated", False):
        return False
    return scope_company_directory_for_manager(Company.objects.filter(pk=company.pk), user).exists()


def allowed_company_ids(user: object) -> set[int] | None:
    """Pks of every firm this staff user may open, in one query.

    ``None`` means unrestricted (no viewer, admin, analyst) — the caller
    then skips the membership test entirely.
    """
    from accounts.roles import staff_sees_all_leads
    from crm.services import scope_company_directory_for_manager

    if user is None or staff_sees_all_leads(user):
        return None
    if not getattr(user, "is_authenticated", False):
        return set()
    return set(scope_company_directory_for_manager(Company.objects.all(), user).values_list("pk", flat=True))


def _can_open_id(company_id: int | None, allowed_ids: set[int] | None) -> bool:
    """Membership test against a prefetched ``allowed_company_ids`` set."""
    if company_id is None:
        return False
    return allowed_ids is None or company_id in allowed_ids


def attach_branch_from_intake(
    parent: Company,
    *,
    name: str,
    inn: str = "",
    legal_address: str = "",
    phone: str = "",
    email: str = "",
    city: str = "",
) -> CompanyBranch:
    """Create the branch, or return the one that already has this name.

    An existing branch keeps its filled fields; blank ones are completed
    from the incoming card.
    """
    clean_name = " ".join((name or "").split()) or parent.name
    branch, created = CompanyBranch.objects.get_or_create(
        company=parent,
        name=clean_name,
        defaults={
            "inn": _inn_digits(inn),
            "legal_address": (legal_address or "").strip(),
            "phone": (phone or "").strip(),
            "email": (email or "").strip(),
            "city": (city or "").strip(),
        },
    )
    if not created:
        incoming = {
            "inn": _inn_digits(inn),
            "legal_address": (legal_address or "").strip(),
            "phone": (phone or "").strip(),
            "email": (email or "").strip(),
            "city": (city or "").strip(),
        }
        updated: list[str] = []
        for field_name, value in incoming.items():
            if value and not getattr(branch, field_name):
                setattr(branch, field_name, value)
                updated.append(field_name)
        if updated:
            branch.save(update_fields=[*updated, "updated_at"])
    return branch

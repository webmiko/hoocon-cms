#!/usr/bin/env bash
# Pre-commit checkup — обязательная проверка перед коммитом (Hoocon CMS).
# Backend: ruff, format, mypy, pytest, pip-audit, секреты, длина строк, hotspots,
# ревью diff (баги / стандарты БЗ / security).
# Выход: 0 — чисто, 1 — есть проблемы.
set -euo pipefail

ROOT="$(git rev-parse --show-toplevel 2>/dev/null || echo ".")"
cd "$ROOT"

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

PASS=0
FAIL=0

ok() { echo -e "${GREEN}✓ $1${NC}"; PASS=$((PASS + 1)); }
fail() { echo -e "${RED}✗ $1${NC}"; FAIL=$((FAIL + 1)); }
warn() { echo -e "${YELLOW}⚠ $1${NC}"; }

BACKEND="$ROOT/backend"
# PostgreSQL only — локально: docker compose up -d db (см. .env.example).

echo "══════════════════════════════════════════════════"
echo "  Pre-commit checkup (hoocon-cms)"
echo "══════════════════════════════════════════════════"
echo ""

if [ ! -f "$BACKEND/pyproject.toml" ]; then
  fail "backend/pyproject.toml не найден"
  echo "Результат: $FAIL failed"
  exit 1
fi

# ── 1. Ruff check ────────────────────────────────────────────
if (cd "$BACKEND" && poetry run ruff check .) >/dev/null 2>&1; then
  ok "ruff check — чисто"
else
  fail "ruff check — ошибки (cd backend && poetry run ruff check .)"
fi

# ── 2. Ruff format ───────────────────────────────────────────
if (cd "$BACKEND" && poetry run ruff format --check .) >/dev/null 2>&1; then
  ok "ruff format — чисто"
else
  fail "ruff format — нужен формат (cd backend && poetry run ruff format .)"
fi

# ── 3. mypy ──────────────────────────────────────────────────
if (cd "$BACKEND" && poetry run mypy config leads crm catalog content accounts analytics cabinet redirects search sitesettings social staff_api staffrequests supportchat webpush manage.py) >/dev/null 2>&1; then
  ok "mypy — чисто"
else
  fail "mypy — ошибки типов (cd backend && poetry run mypy config leads crm catalog content accounts analytics cabinet redirects search sitesettings social staff_api staffrequests supportchat webpush manage.py)"
fi

# ── 4. pytest + coverage (общий порог в pyproject + пороги по приложениям) ───
# Порог — сторож на измеряемом коде; не писать тесты ради процента (см. БЗ §0.8).
# Align with CI: eager Celery so Activity/Telegram on_commit never hits live Redis.
set +e
(cd "$BACKEND" && CELERY_TASK_ALWAYS_EAGER=true poetry run pytest -q \
  --cov --cov-report=term-missing:skip-covered \
  && poetry run python ../scripts/check-coverage-floors.py)
PYTEST_CODE=$?
set -e
if [ "$PYTEST_CODE" -eq 0 ]; then
  ok "pytest — тесты прошли (coverage: общий порог и пороги приложений)"
elif [ "$PYTEST_CODE" -eq 5 ]; then
  warn "pytest — тестов пока нет (exit 5); после catalog — обязательны"
  ok "pytest — каркас без тестов принят"
else
  fail "pytest — ошибки или coverage ниже порога (cd backend && poetry run pytest -q --cov && poetry run python ../scripts/check-coverage-floors.py)"
fi

# ── 4б. Red-first: изменённые тесты красные на коде из HEAD ───
set +e
RED_FIRST_OUT=$(python3 "$ROOT/scripts/check-red-first.py" 2>&1)
RED_FIRST_CODE=$?
set -e
if [ "$RED_FIRST_CODE" -eq 0 ]; then
  ok "Red-first — ${RED_FIRST_OUT%%$'\n'*}"
else
  fail "Red-first — тесты не ловят изменение:"$'\n'"$RED_FIRST_OUT"
fi

# ── 5. pip-audit ─────────────────────────────────────────────
# PyPI advisory API иногда таймаутится; OSV — запасной сервис (тот же --strict).
# 2026-12-22: CVE-2026-137940 — SIGFPE в PIL.ImageMath (pillow 13.0.0, фикс-версии ещё нет;
# ImageMath в проекте не используется). Убрать флаг после выхода pillow > 13.0.0.
PIP_AUDIT_FLAGS=(--strict --ignore-vuln CVE-2026-137940)
if (cd "$BACKEND" && poetry run pip-audit "${PIP_AUDIT_FLAGS[@]}") >/dev/null 2>&1 \
  || (cd "$BACKEND" && poetry run pip-audit "${PIP_AUDIT_FLAGS[@]}" --vulnerability-service osv) >/dev/null 2>&1; then
  ok "pip-audit — нет уязвимостей"
else
  fail "pip-audit — есть уязвимости (cd backend && poetry run pip-audit --strict)"
fi

# ── 6. Diff / staging ────────────────────────────────────────
STAGED=$(git diff --cached --name-only 2>/dev/null || true)
if [ -z "$STAGED" ]; then
  STAGED=$(git diff --name-only 2>/dev/null || true)
fi

PY_FILES=""
if [ -n "$STAGED" ]; then
  FORBIDDEN=$(echo "$STAGED" | grep -E '(^|/)\.env$|(^|/)\.env\.[^/]+$|db\.sqlite3$|\.sqlite3$|(^|/)media/|(^|/)\.venv/' || true)
  FORBIDDEN=$(echo "$FORBIDDEN" | grep -vE '\.env\.example$|\.env\.template$' || true)
  if [ -z "$FORBIDDEN" ]; then
    ok "Нет запрещённых файлов в diff"
  else
    fail "Запрещённые файлы в diff: $FORBIDDEN"
  fi

  PY_FILES=$(echo "$STAGED" | grep -E '\.py$' || true)
  if [ -n "$PY_FILES" ]; then
    # shellcheck disable=SC2086
    # Ignore fixture markers like password="test-pass-not-secret" in tests.
    SECRETS=$(
      echo "$PY_FILES" | xargs grep -nE \
        '(sk_live_|sk_test_|SECRET_KEY\s*=\s*["\x27][^"\x27]{16,}|password\s*=\s*["\x27][^"\x27]{8,}|EMAIL_HOST_PASSWORD\s*=\s*["\x27][^"\x27]+)' \
        2>/dev/null \
        | grep -vE 'not-secret|change-me|ci-secret|ci-db-password|password12' \
        | cut -d: -f1 \
        | sort -u \
        || true
    )
    if [ -z "$SECRETS" ]; then
      ok "Нет хардкоженных секретов в .py"
    else
      fail "Возможные секреты в: $SECRETS"
    fi
  fi
else
  ok "Нет изменений для проверки файлов"
fi

# ── 7. Строки > 119 в добавленных .py ────────────────────────
if [ -n "$PY_FILES" ]; then
  LONG_LINES=""
  for f in $PY_FILES; do
    if [ -f "$f" ]; then
      ADDED_LONG=$(
        git diff --unified=0 -- "$f" 2>/dev/null | (cd "$BACKEND" && poetry run python -c '
import sys
path = sys.argv[1]
out = []
for raw in sys.stdin:
    if not raw.startswith("+") or raw.startswith("+++"):
        continue
    text = raw[1:].rstrip("\n")
    if len(text) > 119:
        out.append(f"{path}: {len(text)} chars")
if out:
    print("\n".join(out))
' "$f") || true
      )
      if [ -n "$ADDED_LONG" ]; then
        LONG_LINES="${LONG_LINES}${ADDED_LONG}"$'\n'
      fi
    fi
  done
  if [ -z "$LONG_LINES" ]; then
    ok "Добавленные строки ≤ 119 символов"
  else
    fail "Добавленные строки > 119 символов:"$'\n'"$LONG_LINES"
  fi
fi

# ── 8. print() вне tests/ (не CLI scripts/) ───────────────────
if [ -n "$PY_FILES" ]; then
  NON_TEST_PY=$(echo "$PY_FILES" | grep -vE '(^|/)tests/|(^|/)scripts/' || true)
  if [ -n "$NON_TEST_PY" ]; then
    # shellcheck disable=SC2086
    PRINTS=$(echo "$NON_TEST_PY" | xargs grep -lE '^\s*print\(' 2>/dev/null | grep -v '__pycache__' || true)
    if [ -z "$PRINTS" ]; then
      ok "Нет print() вне tests/"
    else
      fail "print() найден (используй logger): $PRINTS"
    fi
  else
    ok "Нет print() вне tests/"
  fi
fi

# ── 9. .env не в staging ─────────────────────────────────────
if git diff --cached --name-only 2>/dev/null | grep -qxE '\.env' 2>/dev/null; then
  fail ".env в staging — НЕ коммить"
else
  ok ".env не в staging"
fi

# ── 10. Security hotspots (Hoocon) ───────────────────────────
if [ -x "$ROOT/scripts/security-hotspot-check.sh" ]; then
  set +e
  HOTSPOT_OUT=$("$ROOT/scripts/security-hotspot-check.sh" 2>&1)
  HOTSPOT_OK=$?
  set -e
  if [ "$HOTSPOT_OK" -eq 0 ]; then
    ok "Security hotspots — RFQ/PII/цены/CSP"
  else
    fail "Security hotspots:"$'\n'"$HOTSPOT_OUT"
  fi
else
  warn "scripts/security-hotspot-check.sh отсутствует или не executable"
fi

# ── 11. Ревью diff: баги · БЗ · безопасность ─────────────────
REVIEW_PY="$ROOT/scripts/diff-quality-review.py"
if [ -f "$REVIEW_PY" ]; then
  set +e
  REVIEW_OUT=$(python3 "$REVIEW_PY" 2>&1)
  REVIEW_OK=$?
  set -e
  if [ "$REVIEW_OK" -eq 0 ]; then
    ok "Ревью diff — баги / стандарты БЗ / security"
  else
    fail "Ревью diff (баги/БЗ/security):"$'\n'"$REVIEW_OUT"
  fi
else
  fail "scripts/diff-quality-review.py отсутствует"
fi

# ── 12. Frontend lint (если менялся frontend/) ───────────────
FE_CHANGED=$(echo "$STAGED" | grep -E '^frontend/' || true)
if [ -n "$FE_CHANGED" ] && [ -f "$ROOT/frontend/package.json" ]; then
  if (cd "$ROOT/frontend" && npm run lint) >/dev/null 2>&1; then
    ok "frontend lint — чисто"
  else
    fail "frontend lint — ошибки (cd frontend && npm run lint)"
  fi
  if (cd "$ROOT/frontend" && npm test) >/dev/null 2>&1; then
    ok "frontend test (vitest) — чисто"
  else
    fail "frontend test — ошибки (cd frontend && npm test)"
  fi
fi

# ── 13. Граница доверия: нужно независимое ревью ─────────────
TRUST_RE='^(backend/(accounts|cabinet|social|staff_api|webpush)/|backend/crm/admin/|backend/leads/admin\.py|backend/config/(admin_otp|settings)\.py|backend/supportchat/(views|serializers)\.py|backend/Dockerfile|backend/\.dockerignore|docker-compose[^/]*\.yml|deploy/nginx/|scripts/(deploy[^/]*|ssh-trust)\.sh|\.github/workflows/)'
TRUST_CHANGED=$(echo "$STAGED" | grep -E "$TRUST_RE" || true)
if [ -n "$TRUST_CHANGED" ]; then
  warn "Граница доверия — до коммита ревью другой моделью (security-review / bugbot):"
  echo "$TRUST_CHANGED" | sed 's/^/    /'
fi

# ── Итог ─────────────────────────────────────────────────────
echo ""
echo "══════════════════════════════════════════════════"
echo -e "  Результат: ${GREEN}$PASS passed${NC}, ${RED}$FAIL failed${NC}"
echo "══════════════════════════════════════════════════"

if [ "$FAIL" -gt 0 ]; then
  exit 1
fi
exit 0

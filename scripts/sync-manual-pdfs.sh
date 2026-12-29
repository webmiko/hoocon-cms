#!/usr/bin/env bash
# Проверить и залить локальные PDF инструкций и паспортов на прод и привязать к SKU.
#
# Шаг 1 (fail-closed): локальная сверка PDF (verify_manual_pdfs) с материализацией
#   ровно проверенных байт и .verify-manifest.json в приватный временный staging-каталог
#   (без TOCTOU против живого Яндекс.Диска). Неразбираемые PDF, симлинки, чужие файлы,
#   неодобренные инструкции и новые расхождения ТТХ блокируют публикацию.
# Шаг 2: rsync -rptz --delay-updates заливает ТОЛЬКО staging-каталог (без -l и --delete,
#   под удалённым flock, с очисткой остатков .~tmp~) в WWW_MANUALS на VPS.
# Шаг 3: attach_manual_pdfs --manifest повторно проверяет каждый файл по sha256 и канону
#   внутри web-контейнера под PostgreSQL advisory lock и обновляет ProductFile.
#   Удалённые локально PDF с сайта НЕ снимаются.
#
# Usage:
#   ./scripts/sync-manual-pdfs.sh                   # проверить, залить и привязать
#   ./scripts/sync-manual-pdfs.sh --verify-only     # только проверка и отчёт (без SSH/rsync)
#   ./scripts/sync-manual-pdfs.sh --dry-run         # локальная проверка + read-only attach --dry-run
#   ./scripts/sync-manual-pdfs.sh --if-changed      # для launchd: тихо выйти, если не менялось
#   ./scripts/sync-manual-pdfs.sh --strict          # игнорировать legacy sha256 allowlist
#   ./scripts/sync-manual-pdfs.sh --report-json F   # сохранить машиночитаемый JSON-отчёт в F
#
# Env / .local/deploy.env:
#   SSH_HOST=hoocon-prod  DEPLOY_PATH=/opt/hoocon
#   MANUALS_DIR=<repo>/_инструкции-pdf  WWW_MANUALS=/var/www/hoocon/manuals-src
#   MANUALS_SETTLE_SEC=60 — не заливать, пока файлы ещё пишутся (Яндекс.Диск, рендер)
#   MANUALS_ALLOWLIST=<path> — переопределить путь к sha256 allowlist JSON паспортов
#   MANUALS_INSTRUCTIONS_MANIFEST=<path> — переопределить манифест одобренных инструкций
#   MANUALS_PASSPORTS_MANIFEST=<path> — переопределить манифест одобренных паспортов
#   MANUALS_PYTHON=<path> — переопределить Python для verify_manual_pdfs
set -euo pipefail

SCRIPT_ABS="$(cd "$(dirname "$0")" && pwd)/$(basename "$0")"
ROOT="$(cd "$(dirname "${SCRIPT_ABS}")/.." && pwd)"
cd "${ROOT}"

ORIG_ARGS=("$@")
DRY_RUN=0
IF_CHANGED=0
VERIFY_ONLY=0
STRICT=0
REPORT_JSON=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run) DRY_RUN=1 ;;
    --if-changed) IF_CHANGED=1 ;;
    --verify-only) VERIFY_ONLY=1 ;;
    --strict) STRICT=1 ;;
    --report-json)
      shift
      [[ $# -gt 0 ]] || { echo "Missing value for --report-json" >&2; exit 2; }
      REPORT_JSON="$1"
      ;;
    -h|--help) sed -n '2,29p' "${SCRIPT_ABS}"; exit 0 ;;
    *) echo "Unknown flag: $1" >&2; exit 2 ;;
  esac
  shift
done

_CALLER_VARS=(
  SSH_HOST
  DEPLOY_PATH
  WWW_MANUALS
  MANUALS_DIR
  MANUALS_SETTLE_SEC
  MANUALS_STATE_DIR
  MANUALS_ALLOWLIST
  MANUALS_INSTRUCTIONS_MANIFEST
  MANUALS_PASSPORTS_MANIFEST
  MANUALS_PYTHON
)
_SAVED_SET=()
_SAVED_VAL=()
for _v in "${_CALLER_VARS[@]}"; do
  if [[ -n "${!_v:-}" ]]; then
    _SAVED_SET+=("${_v}")
    _SAVED_VAL+=("${!_v}")
  fi
done

_DEPLOY_ENV="${MANUALS_DEPLOY_ENV_FILE:-${ROOT}/.local/deploy.env}"
if [[ -f "${_DEPLOY_ENV}" ]]; then
  # shellcheck disable=SC1090
  set -a
  source "${_DEPLOY_ENV}"
  set +a
fi

if [[ ${#_SAVED_SET[@]} -gt 0 ]]; then
  for _i in "${!_SAVED_SET[@]}"; do
    export "${_SAVED_SET[_i]}=${_SAVED_VAL[_i]}"
  done
fi

SSH_HOST="${SSH_HOST:-hoocon-prod}"
DEPLOY_PATH="${DEPLOY_PATH:-/opt/hoocon}"
WWW_MANUALS="${WWW_MANUALS:-/var/www/hoocon/manuals-src}"
MANUALS_DIR="${MANUALS_DIR:-${ROOT}/_инструкции-pdf}"
MANUALS_SETTLE_SEC="${MANUALS_SETTLE_SEC:-60}"
STATE_DIR="${MANUALS_STATE_DIR:-${ROOT}/.local}"
STAMP="${STATE_DIR}/manual-pdfs.sync-stamp"
LOCK="${STATE_DIR}/manual-pdfs.sync.lock"
REPORT_FILE="${REPORT_JSON:-${STATE_DIR}/manual-pdfs.verify-report.json}"
SUBDIRS=("RU" "EN" "паспорт изделия")
SSH_OPTS=(
  -o BatchMode=yes
  -o ConnectTimeout=15
  -o ServerAliveInterval=15
  -o ServerAliveCountMax=3
)

log() { echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*"; }

notify() {
  [[ "${IF_CHANGED}" -eq 1 ]] && command -v osascript >/dev/null || return 0
  osascript \
    -e 'on run argv' \
    -e 'display notification (item 1 of argv) with title "Hoocon: мануалы"' \
    -e 'end run' \
    "$1" || true
}

resolve_python() {
  if [[ -n "${MANUALS_PYTHON:-}" ]]; then
    if [[ -x "${MANUALS_PYTHON}" ]]; then
      echo "${MANUALS_PYTHON}"
      return 0
    fi
    log "ERROR: MANUALS_PYTHON не исполняем: ${MANUALS_PYTHON}" >&2
    return 1
  fi
  if [[ -x "${ROOT}/backend/.venv/bin/python" ]]; then
    echo "${ROOT}/backend/.venv/bin/python"
    return 0
  fi
  log "ERROR: не найден ${ROOT}/backend/.venv/bin/python для verify_manual_pdfs (fail-closed)" >&2
  return 1
}

compute_digest() {
  python3 - "${SRC}" "${SUBDIRS[@]}" <<'PY'
import hashlib
import os
import sys
import time

root, subdirs = sys.argv[1], sys.argv[2:]
digest = hashlib.sha256()
newest = 0.0
has_entries = False

for name in sorted(os.listdir(root)):
    if name in {".DS_Store", "Thumbs.db", ".verify-manifest.json"} or name in subdirs:
        continue
    if name.lower().endswith(".pdf"):
        path = os.path.join(root, name)
        st = os.lstat(path)
        digest.update(f"ROOT:{name}\0{st.st_mode}\0{st.st_size}\0{st.st_mtime_ns}\n".encode())
        newest = max(newest, st.st_mtime)
        has_entries = True

for sub in subdirs:
    sub_root = os.path.join(root, sub)
    if not os.path.exists(sub_root) and not os.path.islink(sub_root):
        continue
    if os.path.islink(sub_root):
        st = os.lstat(sub_root)
        digest.update(f"LINK:{sub}\0{st.st_mode}\0{st.st_mtime_ns}\n".encode())
        newest = max(newest, st.st_mtime)
        has_entries = True
        continue
    is_passport = sub == "паспорт изделия"
    for dirpath, dirnames, files in os.walk(sub_root, followlinks=False):
        dirnames.sort()
        for name in sorted(dirnames):
            dpath = os.path.join(dirpath, name)
            if os.path.islink(dpath):
                st = os.lstat(dpath)
                rel = os.path.relpath(dpath, root)
                digest.update(f"DLINK:{rel}\0{st.st_mode}\0{st.st_mtime_ns}\n".encode())
                newest = max(newest, st.st_mtime)
                has_entries = True
        for name in sorted(files):
            if name in {".DS_Store", "Thumbs.db"}:
                continue
            path = os.path.join(dirpath, name)
            is_link = os.path.islink(path)
            if not is_passport and not is_link and not name.lower().endswith(".pdf"):
                continue
            st = os.lstat(path)
            rel = os.path.relpath(path, root)
            digest.update(f"{rel}\0{st.st_mode}\0{st.st_size}\0{st.st_mtime_ns}\n".encode())
            newest = max(newest, st.st_mtime)
            has_entries = True

if not has_entries:
    print(digest.hexdigest(), "empty")
else:
    age = int(time.time() - newest)
    print(digest.hexdigest(), age)
PY
}

# Kernel-atomic exclusive lock via fcntl.flock: bash itself inherits the open locked FD
# via execvpe so there is no separate parent process to kill and zero stale locks on SIGKILL.
if [[ "${_MANUALS_LOCK_HELD:-0}" != "1" ]]; then
  mkdir -p "${STATE_DIR}"
  exec python3 - "${LOCK}" "${IF_CHANGED}" "${SCRIPT_ABS}" "${ORIG_ARGS[@]+"${ORIG_ARGS[@]}"}" <<'PY'
import fcntl
import os
import sys

lock_path, if_changed, script, *args = sys.argv[1:]
fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
try:
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    if if_changed == "1":
        print(f"Уже идёт синхронизация ({lock_path}) — пропуск", flush=True)
        sys.exit(0)
    print(f"ERROR: уже идёт синхронизация ({lock_path})", file=sys.stderr, flush=True)
    sys.exit(75)

os.ftruncate(fd, 0)
os.write(fd, f"{os.getpid()}\n".encode())
os.set_inheritable(fd, True)
env = os.environ.copy()
env["_MANUALS_LOCK_HELD"] = "1"
os.execvpe("bash", ["bash", script, *args], env)
PY
fi

if [[ ! -d "${MANUALS_DIR}" ]]; then
  log "ERROR: нет каталога ${MANUALS_DIR}" >&2
  exit 1
fi
SRC="$(cd -P "${MANUALS_DIR}" && pwd)"

_is_safe_remote_path() {
  local p="$1"
  [[ "${p}" =~ ^/[A-Za-z0-9._/-]+$ ]] || return 1
  [[ "${p}" != *"/../"* && "${p}" != *"/.." ]] || return 1
  return 0
}

if [[ ! "${SSH_HOST}" =~ ^[A-Za-z0-9._@:-]+$ || "${SSH_HOST}" == -* ]]; then
  log "ERROR: недопустимые символы в SSH_HOST" >&2
  exit 1
fi
if ! _is_safe_remote_path "${DEPLOY_PATH}"; then
  log "ERROR: недопустимые символы в DEPLOY_PATH (требуется абсолютный путь без пробелов и спецсимволов)" >&2
  exit 1
fi
if ! _is_safe_remote_path "${WWW_MANUALS}"; then
  log "ERROR: недопустимые символы в WWW_MANUALS (требуется абсолютный путь без пробелов и спецсимволов)" >&2
  exit 1
fi

read -r DIGEST AGE < <(compute_digest)

if [[ "${IF_CHANGED}" -eq 1 && "${VERIFY_ONLY}" -eq 0 ]]; then
  if [[ -f "${STAMP}" && "$(cat "${STAMP}")" == "${DIGEST}" ]]; then
    exit 0
  fi
  if [[ "${AGE}" != "empty" ]]; then
    if (( AGE < 0 )); then
      log "PDF имеет mtime в будущем (${AGE}s) — жду стабилизации"
      exit 0
    fi
    if (( AGE < MANUALS_SETTLE_SEC )); then
      log "PDF менялись ${AGE}s назад — жду ${MANUALS_SETTLE_SEC}s тишины"
      exit 0
    fi
  fi
fi

OUT=""
STAGE_DIR=""
cleanup() {
  [[ -n "${OUT}" ]] && rm -f "${OUT}" 2>/dev/null || true
  [[ -n "${STAGE_DIR}" ]] && rm -rf "${STAGE_DIR}" 2>/dev/null || true
}

trap cleanup EXIT

OUT="$(mktemp)"
STAGE_DIR="$(mktemp -d)"

VERIFY_PYTHON="$(resolve_python)"

verify_and_stage_local() {
  local verify_args=(
    "${ROOT}/backend/manage.py"
    verify_manual_pdfs
    --dir "${SRC}"
    --report-json "${REPORT_FILE}"
  )
  if [[ "${VERIFY_ONLY}" -eq 0 && "${DRY_RUN}" -eq 0 ]]; then
    verify_args+=(--stage-dir "${STAGE_DIR}")
  fi
  if [[ "${STRICT}" -eq 1 ]]; then
    verify_args+=(--strict)
  fi
  if [[ -n "${MANUALS_ALLOWLIST:-}" ]]; then
    verify_args+=(--allowlist "${MANUALS_ALLOWLIST}")
  fi
  if [[ -n "${MANUALS_INSTRUCTIONS_MANIFEST:-}" ]]; then
    verify_args+=(--instructions-manifest "${MANUALS_INSTRUCTIONS_MANIFEST}")
  fi
  if [[ -n "${MANUALS_PASSPORTS_MANIFEST:-}" ]]; then
    verify_args+=(--passports-manifest "${MANUALS_PASSPORTS_MANIFEST}")
  fi
  log "verify_manual_pdfs (${SRC})"
  "${VERIFY_PYTHON}" "${verify_args[@]}"
}

if ! verify_and_stage_local; then
  log "ERROR: проверка PDF не пройдена — публикация заблокирована (отчёт: ${REPORT_FILE})" >&2
  notify "Ошибка проверки PDF — см. ${REPORT_FILE}"
  exit 1
fi

if [[ "${VERIFY_ONLY}" -eq 1 ]]; then
  log "verify-only: проверка пройдена (отчёт: ${REPORT_FILE})"
  exit 0
fi

# Runs as an `if` condition, where bash ignores `set -e` — every step needs `|| return`.
run() {
  local remote_lock="${WWW_MANUALS}/.sync.lock"
  local attach_flags="--skip-category"
  if [[ "${STRICT}" -eq 1 ]]; then
    attach_flags+=" --strict"
  fi

  if [[ "${DRY_RUN}" -eq 1 ]]; then
    # Read-only on VPS: no mkdir, no rsync, no remote lock file creation.
    # Remote preview inspects the existing VPS mirror; local PDFs were verified above.
    attach_flags+=" --dry-run"
    log "dry-run: локальная проверка пройдена; удалённый план по текущему зеркалу VPS (${attach_flags})"
    ssh "${SSH_OPTS[@]}" "${SSH_HOST}" bash -s <<EOF || return
set -euo pipefail
cd '${DEPLOY_PATH}'
COMPOSE=(docker compose -f docker-compose.yml -f docker-compose.hub.yml)
if ! "\${COMPOSE[@]}" exec -T web test -d /app/manuals-src/RU </dev/null; then
  echo "ERROR: web не видит /app/manuals-src — выкатить docker-compose.prod.yml с монтированием manuals-src" >&2
  exit 3
fi
if "\${COMPOSE[@]}" exec -T web test -f /app/manuals-src/.verify-manifest.json </dev/null; then
  "\${COMPOSE[@]}" exec -T web python manage.py attach_manual_pdfs --dir /app/manuals-src --manifest /app/manuals-src/.verify-manifest.json ${attach_flags} </dev/null
else
  "\${COMPOSE[@]}" exec -T web python manage.py attach_manual_pdfs --dir /app/manuals-src ${attach_flags} </dev/null
fi
EOF
    return 0
  fi

  # Ensure verified staging dir actually contains publishable files (fail-closed on empty dir).
  local staged_count
  staged_count="$(python3 -c 'import json, sys; print(len(json.load(open(sys.argv[1]))["files"]))' "${STAGE_DIR}/.verify-manifest.json")"
  if [[ "${staged_count}" -le 0 ]]; then
    log "ERROR: нет подтверждённых PDF для публикации в ${SRC} (fail-closed)" >&2
    return 1
  fi

  log "rsync ${staged_count} проверенных PDF из staging → ${SSH_HOST}:${WWW_MANUALS}"
  local remote_dirs=()
  local sub
  for sub in "${SUBDIRS[@]}"; do
    remote_dirs+=("'${WWW_MANUALS}/${sub}'")
  done
  local rsync_ssh="ssh ${SSH_OPTS[*]}"

  # Create mirror directories and clean any aborted rsync .~tmp~ leftovers under remote lock.
  ssh "${SSH_OPTS[@]}" "${SSH_HOST}" bash -s <<EOF || return
set -euo pipefail
mkdir -p ${remote_dirs[*]}
exec 9>'${remote_lock}'
flock -w 60 9
find '${WWW_MANUALS}' -name '.~tmp~' -type d -prune -exec rm -rf {} +
EOF

  # Upload ONLY the immutable private staging dir (0755/0644, no symlinks, no --delete, no --chmod).
  rsync -rptz --delay-updates \
    "--rsync-path=flock -w 60 -- '${remote_lock}' rsync" \
    -e "${rsync_ssh}" \
    "${STAGE_DIR}/" "${SSH_HOST}:${WWW_MANUALS}/" || return

  log "attach_manual_pdfs --manifest ${attach_flags}"
  ssh "${SSH_OPTS[@]}" "${SSH_HOST}" bash -s <<EOF || return
set -euo pipefail
cd '${DEPLOY_PATH}'
COMPOSE=(docker compose -f docker-compose.yml -f docker-compose.hub.yml)
if ! "\${COMPOSE[@]}" exec -T web test -d /app/manuals-src/RU </dev/null; then
  echo "ERROR: web не видит /app/manuals-src — выкатить docker-compose.prod.yml с монтированием manuals-src" >&2
  exit 3
fi
exec 9>'${remote_lock}'
flock -w 60 9
"\${COMPOSE[@]}" exec -T web python manage.py attach_manual_pdfs --dir /app/manuals-src --manifest /app/manuals-src/.verify-manifest.json ${attach_flags} </dev/null
EOF
}

if ! run 2>&1 | tee "${OUT}"; then
  log "ERROR: синхронизация не удалась" >&2
  notify "Ошибка заливки PDF — см. ~/Library/Logs/hoocon-manual-pdfs.log"
  exit 1
fi

if [[ "${DRY_RUN}" -eq 1 ]]; then
  log "dry-run: план выше, на сайте ничего не менялось"
  exit 0
fi

# Require explicit completion marker from attach_manual_pdfs before stamping success.
if ! grep -q "Manual PDFs synced\." "${OUT}"; then
  log "ERROR: attach_manual_pdfs не подтвердил завершение (нет 'Manual PDFs synced.') — отметка не поставлена" >&2
  notify "Неполный ответ attach_manual_pdfs — отметка не поставлена"
  exit 1
fi

CHANGED="$(awk '{
  for (i = 1; i <= NF; i++) {
    if ($i ~ /^(created|updated)=[0-9]+$/) { split($i, kv, "="); n += kv[2] }
  }
} END { print n + 0 }' "${OUT}")"

echo "${DIGEST}" > "${STAMP}"
log "Готово: обновлено/создано PDF на сайте — ${CHANGED}"
if (( CHANGED > 0 )); then
  notify "На сайте обновлено PDF: ${CHANGED}"
fi

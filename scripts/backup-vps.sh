#!/usr/bin/env bash
# Backup Postgres + media + private_media on the VPS host (run via cron on hoocon-prod).
# Spec: docs/infra-reg-ru.md § backups; ПЛАН Iter 5.
#
# Usage (on VPS):
#   /opt/hoocon/scripts/backup-vps.sh
# Or from laptop:
#   ssh hoocon-prod '/opt/hoocon/scripts/backup-vps.sh'
#
# Env overrides:
#   DEPLOY_PATH=/opt/hoocon  BACKUP_ROOT=...  RETENTION_DAYS=3  MEDIA_PATH=...  PRIVATE_MEDIA_PATH=...
set -euo pipefail

DEPLOY_PATH="${DEPLOY_PATH:-/opt/hoocon}"
BACKUP_ROOT="${BACKUP_ROOT:-${DEPLOY_PATH}/backups}"
BACKUP_ENV_FILE="${BACKUP_ENV_FILE:-${DEPLOY_PATH}/.env.backup}"
MEDIA_PATH="${MEDIA_PATH:-/var/www/hoocon/media}"
PRIVATE_MEDIA_PATH="${PRIVATE_MEDIA_PATH:-/var/www/hoocon/private_media}"
RETENTION_DAYS="${RETENTION_DAYS:-7}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
DEST="${BACKUP_ROOT}/${STAMP}"

cd "${DEPLOY_PATH}"
test -f .env || { echo "ERROR: ${DEPLOY_PATH}/.env missing" >&2; exit 1; }
# Never `source .env`: one unquoted value with a space aborts the script.
# shellcheck disable=SC1091
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib-env.sh"
DB_USER="${DB_USER:-$(hoocon_env_get .env DB_USER hoocon)}"
DB_NAME="${DB_NAME:-$(hoocon_env_get .env DB_NAME hoocon)}"

mkdir -p "${DEST}"
echo "==> backup ${STAMP} → ${DEST}"

echo "==> pg_dump"
(
  umask 077
  docker compose exec -T db \
    pg_dump -U "${DB_USER}" -d "${DB_NAME}" --no-owner --no-acl -Fc \
    > "${DEST}/hoocon.dump"
)
chmod 600 "${DEST}/hoocon.dump"
ls -lh "${DEST}/hoocon.dump"

# With an S3 bucket configured, media is copied incrementally by
# backup-offsite.sh; a nightly 12 GB local tar (x3 kept) only eats the disk.
if ! S3_BUCKET="$(hoocon_backup_env_get "${BACKUP_ENV_FILE}" "${DEPLOY_PATH}/.env" S3_BACKUP_BUCKET)"; then
  exit 1
fi
if [[ -n "${S3_BUCKET}" ]]; then
  echo "==> media tar skipped (S3_BACKUP_BUCKET set; media goes off-site)"
elif [[ -d "${MEDIA_PATH}" ]]; then
  echo "==> media tar (${MEDIA_PATH})"
  tar -C "$(dirname "${MEDIA_PATH}")" -czf "${DEST}/media.tar.gz" \
    "$(basename "${MEDIA_PATH}")"
  ls -lh "${DEST}/media.tar.gz"
else
  echo "WARN: media path missing (${MEDIA_PATH}); skip media" >&2
fi

# Call recordings, client documents, mail/chat attachments, RMA photos.
if [[ -d "${PRIVATE_MEDIA_PATH}" ]]; then
  echo "==> private media tar (${PRIVATE_MEDIA_PATH})"
  (
    umask 077
    tar -C "$(dirname "${PRIVATE_MEDIA_PATH}")" -czf "${DEST}/private_media.tar.gz" \
      "$(basename "${PRIVATE_MEDIA_PATH}")"
  )
  chmod 600 "${DEST}/private_media.tar.gz"
  ls -lh "${DEST}/private_media.tar.gz"
else
  echo "WARN: private media path missing (${PRIVATE_MEDIA_PATH}); skip" >&2
fi

echo "${STAMP}" > "${DEST}/COMPLETED"

# Off-site copy (S3). A failure must not discard the finished local backup:
# the run stays COMPLETED, lacks OFFSITE_OK, and monitor-health.sh alerts.
BACKUP_ENV_FILE="${BACKUP_ENV_FILE}" "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/backup-offsite.sh" "${DEST}" \
  || echo "WARN: offsite copy failed; local backup kept" >&2

# shellcheck disable=SC1091
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/backup-retention.sh"
echo "==> prune backups older than ${RETENTION_DAYS} days (keep newest complete)"
hoocon_prune_backups "${BACKUP_ROOT}" "${RETENTION_DAYS}" 3

echo "Backup finished: ${DEST}"

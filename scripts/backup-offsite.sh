#!/usr/bin/env bash
# Copy the newest local backup to an S3-compatible bucket (off the VPS).
# Called by backup-vps.sh after COMPLETED is written; also runnable by hand:
#   /opt/hoocon/scripts/backup-offsite.sh [BACKUP_DIR]
#
# Config (canonical: /opt/hoocon/.env.backup — 0600 root:root, host-only,
# never exposed to app containers; .env is a legacy fallback, read as text, never sourced):
#   S3_BACKUP_BUCKET            required; empty → script exits 0 and does nothing
#   S3_BACKUP_ACCESS_KEY_ID / S3_BACKUP_SECRET_ACCESS_KEY / S3_BACKUP_CRYPT_PASSWORD
#                               required when S3_BACKUP_BUCKET is non-empty
#   S3_BACKUP_ENDPOINT          optional (Reg.ru: panel → «Хранилище S3» → «Подключение»; bare host is fine)
#   S3_BACKUP_CRYPT_SALT        optional rclone crypt password2
#   S3_BACKUP_REGION            optional
#   S3_BACKUP_PREFIX            optional, default "hoocon"
#
# Uploaded:  db-crypt/<STAMP>/hoocon.dump + private_media.tar.gz
#            (encrypted via rclone crypt: filenames and data)
#            media/ (public catalog: `copy`, incremental, unencrypted,
#                    never deletes remote files)
# Retention is enforced by the S3 bucket lifecycle policy; the VPS key has no delete permission.
# Runs rclone from a pinned container image: nothing to install on the host.
# On success writes <backup dir>/OFFSITE_OK, which monitor-health.sh checks.
set -euo pipefail

DEPLOY_PATH="${DEPLOY_PATH:-/opt/hoocon}"
BACKUP_ROOT="${BACKUP_ROOT:-${DEPLOY_PATH}/backups}"
MEDIA_PATH="${MEDIA_PATH:-/var/www/hoocon/media}"
RCLONE_IMAGE="${RCLONE_IMAGE:-rclone/rclone:1.76.0}"
ENV_FILE="${ENV_FILE:-${DEPLOY_PATH}/.env}"
BACKUP_ENV_FILE="${BACKUP_ENV_FILE:-$(dirname "${ENV_FILE}")/.env.backup}"

# shellcheck disable=SC1091
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib-env.sh"

get() { hoocon_backup_env_get "${BACKUP_ENV_FILE}" "${ENV_FILE}" "$1" "${2:-}"; }

if ! BUCKET="$(get S3_BACKUP_BUCKET)"; then
  exit 1
fi
if [[ -z "${BUCKET}" ]]; then
  echo "offsite: S3_BACKUP_BUCKET not set, skipping" >&2
  exit 0
fi
if [[ -f "${BACKUP_ENV_FILE}" ]]; then
  backup_env_perm="$(ls -ld "${BACKUP_ENV_FILE}" | awk '{print substr($1, 5, 6)}')"
  if [[ "${backup_env_perm}" != "------" ]]; then
    echo "WARN: offsite: ${BACKUP_ENV_FILE} permissions too open (expected 0600)" >&2
  fi
fi
if [[ "${ENV_FILE}" != "${BACKUP_ENV_FILE}" && -f "${ENV_FILE}" ]]; then
  env_secret="$(hoocon_env_get "${ENV_FILE}" S3_BACKUP_SECRET_ACCESS_KEY)"
  env_crypt="$(hoocon_env_get "${ENV_FILE}" S3_BACKUP_CRYPT_PASSWORD)"
  env_salt="$(hoocon_env_get "${ENV_FILE}" S3_BACKUP_CRYPT_SALT)"
  if [[ -n "${env_secret//[[:space:]]/}" || -n "${env_crypt//[[:space:]]/}" || -n "${env_salt//[[:space:]]/}" ]]; then
    echo "WARN: offsite: backup secrets found in ${ENV_FILE}" \
      "(exposed to app containers via docker-compose env_file);" \
      "move S3_BACKUP_* to root-only ${BACKUP_ENV_FILE} (chmod 600)" >&2
  fi
fi

PREFIX="$(get S3_BACKUP_PREFIX hoocon)"
while [[ "${PREFIX}" == /* ]]; do PREFIX="${PREFIX#/}"; done
while [[ "${PREFIX}" == */ ]]; do PREFIX="${PREFIX%/}"; done
if [[ -n "${PREFIX}" ]]; then
  REMOTE_BASE="OFFSITE:${BUCKET}/${PREFIX}"
  DISPLAY_BASE="${BUCKET}/${PREFIX}"
else
  REMOTE_BASE="OFFSITE:${BUCKET}"
  DISPLAY_BASE="${BUCKET}"
fi

for required in S3_BACKUP_ACCESS_KEY_ID S3_BACKUP_SECRET_ACCESS_KEY S3_BACKUP_CRYPT_PASSWORD; do
  val="$(get "${required}")"
  [[ -n "${val//[[:space:]]/}" ]] || {
    echo "offsite: ${required} missing in ${BACKUP_ENV_FILE} / ${ENV_FILE}" >&2
    exit 1
  }
done

DIR="${1:-}"
if [[ -z "${DIR}" ]]; then
  DIR="$(ls -1dt "${BACKUP_ROOT}"/*/ 2>/dev/null | head -n 1 || true)"
  DIR="${DIR%/}"
fi
[[ -n "${DIR}" && -d "${DIR}" && -f "${DIR}/COMPLETED" ]] || {
  echo "offsite: no COMPLETED backup to upload" >&2
  exit 1
}
DIR="$(cd "${DIR}" && pwd -P)"
[[ -s "${DIR}/hoocon.dump" ]] || { echo "offsite: ${DIR}/hoocon.dump missing or empty" >&2; exit 1; }
if [[ -d "${MEDIA_PATH}" ]]; then
  MEDIA_PATH="$(cd "${MEDIA_PATH}" && pwd -P)"
fi
STAMP="$(basename "${DIR}")"

# Reg.ru shows the endpoint as a bare host; rclone needs a scheme.
ENDPOINT="$(get S3_BACKUP_ENDPOINT)"
if [[ -n "${ENDPOINT}" && "${ENDPOINT}" != *://* ]]; then
  ENDPOINT="https://${ENDPOINT}"
fi
REGION="$(get S3_BACKUP_REGION)"

obscure_secret() {
  local raw="$1" obscured
  if ! obscured="$(printf '%s\n' "${raw}" | docker run --rm -i "${RCLONE_IMAGE}" obscure -)"; then
    echo "offsite: rclone obscure failed" >&2
    return 1
  fi
  obscured="${obscured%$'\r'}"
  if [[ -z "${obscured}" || "${obscured}" == *$'\n'* || "${obscured}" == *[[:space:]]* ]]; then
    echo "offsite: rclone obscure returned invalid output" >&2
    return 1
  fi
  printf '%s' "${obscured}"
}

if ! CRYPT_PASSWORD_OBSCURED="$(obscure_secret "$(get S3_BACKUP_CRYPT_PASSWORD)")"; then
  exit 1
fi
CRYPT_SALT="$(get S3_BACKUP_CRYPT_SALT)"
CRYPT_SALT_OBSCURED=""
if [[ -n "${CRYPT_SALT//[[:space:]]/}" ]]; then
  if ! CRYPT_SALT_OBSCURED="$(obscure_secret "${CRYPT_SALT}")"; then
    exit 1
  fi
fi

# A mode-600 config file, mounted read-only. docker -e would put the secret
# on the host process list for anyone who can read /proc/*/cmdline.
CONF="$(mktemp "${TMPDIR:-/tmp}/hoocon-rclone.XXXXXX")"
chmod 600 "${CONF}"
trap 'rm -f "${CONF}"' EXIT
{
  printf '%s\n' "[OFFSITE]"
  printf '%s\n' "type = s3"
  printf '%s\n' "provider = Other"
  printf '%s\n' "endpoint = ${ENDPOINT}"
  printf '%s\n' "access_key_id = $(get S3_BACKUP_ACCESS_KEY_ID)"
  printf '%s\n' "secret_access_key = $(get S3_BACKUP_SECRET_ACCESS_KEY)"
  printf '%s\n' "no_check_bucket = true"
  if [[ -n "${REGION}" ]]; then
    printf '%s\n' "region = ${REGION}"
  fi
  printf '\n'
  printf '%s\n' "[OFFSITE_CRYPT]"
  printf '%s\n' "type = crypt"
  printf '%s\n' "remote = ${REMOTE_BASE}/db-crypt"
  printf '%s\n' "filename_encryption = standard"
  printf '%s\n' "directory_name_encryption = true"
  printf '%s\n' "password = ${CRYPT_PASSWORD_OBSCURED}"
  if [[ -n "${CRYPT_SALT_OBSCURED}" ]]; then
    printf '%s\n' "password2 = ${CRYPT_SALT_OBSCURED}"
  fi
} > "${CONF}"
chmod 600 "${CONF}"

rclone() {
  docker run --rm \
    -v "${CONF}:/config/rclone/rclone.conf:ro" \
    -v "${DIR}:/backup:ro" -v "${MEDIA_PATH}:/media:ro" \
    "${RCLONE_IMAGE}" "$@"
}

echo "==> offsite: db + private media (encrypted) → ${DISPLAY_BASE}/db-crypt/${STAMP}"
rclone copy /backup "OFFSITE_CRYPT:${STAMP}" \
  --include 'hoocon.dump' --include 'private_media.tar.gz' --s3-no-check-bucket
if [[ -d "${MEDIA_PATH}" ]]; then
  echo "==> offsite: media (incremental copy)"
  rclone copy /media "${REMOTE_BASE}/media" --s3-no-check-bucket --transfers 4
fi

# Retention is enforced by S3 bucket lifecycle policy; the VPS key has no delete permission.
echo "${STAMP}" > "${DIR}/OFFSITE_OK"
echo "offsite finished: ${STAMP}"

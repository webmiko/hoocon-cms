# Чеклист безопасности прода (hoocon.ru)

Раз в релиз и при смене `.env` на VPS. Код-защита уже в репо —
этот файл про то, что включается **только конфигом/операциями**,
иначе защита молча выключена.

## 1. Админка: OTP / passkey (CFG-1)

В `/opt/hoocon/.env` на VPS должно быть включено хотя бы одно:

```bash
ADMIN_EMAIL_OTP_ENABLED=True     # одноразовый код на почту
ADMIN_PASSKEY_ENABLED=True       # WebAuthn-ключ
```

- [ ] Проверить `grep -E 'ADMIN_(EMAIL_OTP|PASSKEY)_ENABLED' .env` — не `False`
- [ ] Вход в `/admin/` реально требует второй фактор (smoke под своим пользователем)
- [ ] `AXES_FAILURE_LIMIT=5` активен — смотреть `django-axes` блокировки в логах
      (`docker compose logs web | grep -i axes`), ложные блокировки снимать из админки

## 2. Staff API (мобильное CRM) (CFG-2)

```bash
STAFF_API_ENABLED=False   # включать ТОЛЬКО если мобильное приложение в работе
```

При `STAFF_API_ENABLED=False` эндпоинты отдают 404 — это норма, не поломка.

- [ ] `STAFF_API_ENABLED` выключен, если мобильный клиент не используется
- [ ] Если включён: `STAFF_API_TOKEN_TTL_DAYS` ≤ 90, токены — hashed (уже в коде)
- [ ] Ротация: раз в квартал перевыпустить токены сотрудникам
      (старый отзывается автоматически), при увольнении — отозвать немедленно
- [ ] Утечка токена = полный доступ к мобильной CRM → инцидент-процедура:
      удалить `StaffAuthToken` сотрудника в админке

## 3. Бэкапы вне VPS (CFG-3)

`scripts/backup-vps.sh` создаёт `hoocon.dump` и `private_media.tar.gz` сразу с
правами `0600` (`umask 077`, без окна `0644`) в `${DEPLOY_PATH}/backups/`.
`scripts/backup-offsite.sh` шифрует оба файла через `rclone crypt` в
`<prefix>/db-crypt/<STAMP>/` и fail-closed требует `S3_BACKUP_CRYPT_PASSWORD`.

- [ ] Nightly `backup-vps.sh` по cron (03:00 UTC, `deploy/cron/hoocon-vps.cron`)
- [ ] Все `S3_BACKUP_*` (S3 key + crypt password/salt) лежат в root-only
      `/opt/hoocon/.env.backup` (`0600`), не в `/opt/hoocon/.env`, который
      `docker-compose.prod.yml` пробрасывает в `web`/`celery`; офлайн-копия пароля —
      в менеджере паролей владельца
- [ ] Старый S3-ключ отозван; для `backup-writer` проверен `AccessDenied` на delete,
      чтение legacy `<prefix>/db/*` и изменение lifecycle
- [ ] Bucket Policy ограничивает VPS key объектами `<prefix>/db-crypt/*` и
      `<prefix>/media/*`, явно запрещает `GetObject`/`GetObjectVersion` на
      `<prefix>/db/*` и запрещает удаление и изменение политики/ACL
- [ ] В бакете включено versioning; lifecycle содержит и `Expiration`, и
      `NoncurrentVersionExpiration`; через 33–35 дней `list-object-versions`
      подтверждает 0 версий под `<prefix>/db/`
- [ ] В свежем backup-каталоге есть `OFFSITE_OK`; restore drill раз в квартал по
      `deploy/ops/backups-restore.md`, включая расшифровку офлайн-паролем

## 4. Ограничения и лимиты (зафиксировано в коде)

Сверить, что в `.env` не переопределено на слабые значения:

- [ ] `SUPPORT_ATTACHMENT_MAX_FILES` не выкручен выше default 20
      (env-настройка, `int` в settings.py); per-IP scope `support_attachment`
      — 20/day в `DEFAULT_THROTTLE_RATES`
- [ ] Throttle-рейты в `settings.DEFAULT_THROTTLE_RATES` не ослаблены в `.env`
- [ ] `DEBUG=False`, `SECRET_KEY` — не дефолт/не из репо

## 5. Входящая почта CRM (M1-остаток, осознанно принят)

`crm/imap_fetch.py` пишет EMAIL-активность на карточку по `From:` — заголовок
подделывается без аутентификации на приёме. Код-гейт намеренно не ставится:
это фидельная запись реально полученного письма, блокировка = отключение
логирования почты в CRM.

- [ ] На почтовом ящике CRM-ящика включён reject по SPF/DKIM/DMARC
      (не «mark as spam»), в идеале DMARC p=reject на hoocon.ru
- [ ] Менеджеры знают: текст EMAIL-активности — untrusted, как и любое письмо

## 6. После выката security-фиксов

- [ ] `post-deploy-checklist.md` пройден
- [ ] Лог-аномалии за сутки: всплески 429 на `/api/leads/`, `/api/support/`
      (абьюз продолжался?). 404 на `GET /api/quotes/reply/` — ожидаемо для
      запросов без заголовка; старые письма работают, т.к. SPA переносит
      `?t=`/`#t=` из URL в `X-Quote-Token` на клиенте.

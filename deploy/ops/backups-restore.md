# Бэкапы и восстановление (VPS)

Канон для nightly-бэкапов: `scripts/backup-vps.sh`, cron в
`deploy/cron/hoocon-vps.cron` (03:00 UTC). Off-site копия —
`scripts/backup-offsite.sh` в S3 Рег.облака.

## Что бэкапится

Локально в `${DEPLOY_PATH}/backups/<STAMP>/` на VPS:

- `hoocon.dump` — Postgres dump в custom format, режим `0600` с момента создания;
- `private_media.tar.gz` — звонки, документы клиентов, вложения почты/чата, фото RMA,
  режим `0600` с момента создания;
- `media.tar.gz` — только если `S3_BACKUP_BUCKET` пустой. При настроенном S3 публичный
  каталог не дублируется в локальный tar, чтобы не забивать диск.

Off-site в бакете при заданном `S3_BACKUP_PREFIX` (по умолчанию `hoocon`):

- `<prefix>/db-crypt/<STAMP>/hoocon.dump` и `private_media.tar.gz` — данные и имена
  файлов зашифрованы `rclone crypt` ключом `S3_BACKUP_CRYPT_PASSWORD`;
- `<prefix>/media/` — публичный каталог товаров, инкрементальный `copy` без шифрования.

`backup-offsite.sh` не выполняет `rclone delete`: у VPS-ключа нет прав на удаление,
ротация старых копий делегирована lifecycle-политике бакета.

## Настройка бакета Reg.ru Cloud S3

### 1. Бакет и отдельный VPS-ключ

Раздел сверен с живой конфигурацией, применённой 24.12.2026.

1. Создайте бакет в панели Рег.облака (S3 endpoint `https://s3.regru.cloud`) с доступом «По ключам».
2. Ключи в Рег.облаке — это «наборы ключей»: Хранилище S3 → «Ключи доступа» →
   «Создать набор ключей». Создайте отдельный набор `backup-writer` только для VPS.
   Access key ID виден сразу, secret раскрывается кнопкой рядом со строкой
   Secret access key в параметрах набора.
3. Привяжите Bucket Policy. Два факта о модели Рег.облака, подтверждённые эмпирически:

   - Principal ключа: `arn:aws:iam:::user/<ACCOUNT-UUID>:<KEYPAIR-UUID>` — без имени
     региона/аккаунта в привычном AWS-виде. `<ACCOUNT-UUID>` одинаков для всех наборов
     ключей аккаунта (виден в параметрах набора), `<KEYPAIR-UUID>` различает наборы.
     Точную строку проще всего прочитать из готовой политики: создайте первое правило
     через редактор панели (бакет → «Политика доступа» → «Добавить правило»), затем
     заберите JSON через `aws s3api get-bucket-policy` и используйте его как шаблон.
   - **Семантика по умолчанию — allow, а не AWS-like deny.** Пока действие явно не
     запрещено Deny-правилом, оно доступно любому ключу: после добавления одного
     Allow-правила ключ по-прежнему мог удалять объекты и читать всё подряд.
     Поэтому Allow-правила сами по себе ни от чего не защищают — вся защита
     строится на явных Deny-правилах. Неявной блокировки других ключей при
     появлении политики тоже нет: owner-ключ продолжает работать без своего
     Allow-правила.

   `<PREFIX>` по умолчанию равен `hoocon` и обязан совпадать с `S3_BACKUP_PREFIX`.
   Применённая политика (Principal сокращён до `<WRITER_PRINCIPAL>`):

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "backup-writer-write",
      "Effect": "Allow",
      "Principal": {
        "AWS": [
          "<WRITER_PRINCIPAL>"
        ]
      },
      "Action": [
        "s3:GetObject",
        "s3:AbortMultipartUpload",
        "s3:PutObject",
        "s3:ListMultipartUploadParts"
      ],
      "Resource": [
        "arn:aws:s3:::<BUCKET>/<PREFIX>/db-crypt/*",
        "arn:aws:s3:::<BUCKET>/<PREFIX>/media/*"
      ],
      "Condition": {}
    },
    {
      "Sid": "backup-writer-deny-dangerous",
      "Effect": "Deny",
      "Principal": {
        "AWS": [
          "<WRITER_PRINCIPAL>"
        ]
      },
      "Action": [
        "s3:DeleteObject",
        "s3:DeleteObjectVersion",
        "s3:DeleteBucket",
        "s3:DeleteBucketWebsite",
        "s3:DeleteBucketPolicy",
        "s3:PutBucketPolicy",
        "s3:PutLifecycleConfiguration",
        "s3:PutBucketVersioning",
        "s3:PutBucketAcl",
        "s3:PutObjectAcl",
        "s3:PutObjectVersionAcl",
        "s3:PutAccelerateConfiguration",
        "s3:PutBucketCORS",
        "s3:PutBucketLogging",
        "s3:PutBucketNotification",
        "s3:PutBucketTagging",
        "s3:PutBucketWebsite",
        "s3:RestoreObject"
      ],
      "Resource": [
        "arn:aws:s3:::<BUCKET>",
        "arn:aws:s3:::<BUCKET>/*"
      ],
      "Condition": {}
    },
    {
      "Sid": "backup-writer-deny-legacy-db-read",
      "Effect": "Deny",
      "Principal": {
        "AWS": [
          "<WRITER_PRINCIPAL>"
        ]
      },
      "Action": [
        "s3:GetObject",
        "s3:GetObjectVersion"
      ],
      "Resource": "arn:aws:s3:::<BUCKET>/<PREFIX>/db/*",
      "Condition": {}
    }
  ]
}
```

Политику можно собрать правило за правилом в редакторе панели либо применить одним
документом через `aws s3api put-bucket-policy --policy file://...` — оба пути
проверены, формат одинаков. Правило `backup-writer-write` при default-allow семантике
формально избыточно, но самодокументирует намерение и страхует на случай смены
семантики провайдера. Защиту несут два Deny-правила: они закрывают удаление объектов
и версий, изменение политики/lifecycle/versioning/ACL (включая попытку приостановить
versioning) и чтение legacy-копий `<PREFIX>/db/*`.

Чего политика не закрывает осознанно: `ListBucket` на весь бакет (нужен rclone для
инкрементальной копии media; имена legacy-объектов — только timestamp'ы, а имена
в `db-crypt/` зашифрованы) и перезапись существующих объектов в `db-crypt/` —
перезапись не страшна, потому что versioning хранит прежнюю версию, а удалять
версии ключу запрещено.

### 2. Версионирование бакета

Настройте AWS CLI через интерактивные `aws configure --profile regru-admin` и
`aws configure --profile regru-writer`; не используйте `export AWS_SECRET_ACCESS_KEY=...`
в shell history. В командах ниже передавайте соответственно `--profile regru-admin`
или `--profile regru-writer`.

Включите versioning с admin-ключом владельца (не с VPS-ключом), чтобы случайная или
злонамеренная перезапись не уничтожала предыдущую версию бэкапа:

```bash
aws s3api put-bucket-versioning \
  --profile regru-admin \
  --bucket <BUCKET> \
  --endpoint-url https://s3.regru.cloud \
  --versioning-configuration Status=Enabled
```

Проверено 24.12.2026: versioning включается и работает — перезапись объекта
создаёт новую версию, `list-object-versions` возвращает версии и delete markers,
`delete-object --version-id` удаляет их точечно.

### 3. Lifecycle на 30 дней

`<PREFIX>` по умолчанию равен `hoocon` и обязан совпадать с `S3_BACKUP_PREFIX` во всех
правилах и командах ниже. Если в `.env.backup` задан другой префикс, сначала замените
`<PREFIX>` в файле политики и в командах.

Нужны правила для актуальных зашифрованных копий `<PREFIX>/db-crypt/` и для старых
нешифрованных копий `<PREFIX>/db/`, если они уже были записаны прошлой версией скрипта.
Для `<PREFIX>/media/` нельзя включать `Expiration`: это живой инкрементальный каталог,
а не нарезка по датам. Но noncurrent versions перезаписанных media-файлов тоже нужно
очищать отдельным правилом.

Важно: на versioned bucket один только `Expiration.Days` не удаляет данные окончательно.
Он создаёт delete marker для текущей версии, а noncurrent versions остаются навсегда —
включая старые нешифрованные dump с PII в `<PREFIX>/db/`. Поэтому в правилах обязательно
нужны и `Expiration`, и `NoncurrentVersionExpiration`.

`lifecycle.json`:

```json
{
  "Rules": [
    {
      "ID": "expire-encrypted-db-backups-30d",
      "Status": "Enabled",
      "Filter": {
        "Prefix": "<PREFIX>/db-crypt/"
      },
      "Expiration": {
        "Days": 30
      },
      "NoncurrentVersionExpiration": {
        "NoncurrentDays": 30
      },
      "AbortIncompleteMultipartUpload": {
        "DaysAfterInitiation": 7
      }
    },
    {
      "ID": "expire-legacy-db-backups-30d",
      "Status": "Enabled",
      "Filter": {
        "Prefix": "<PREFIX>/db/"
      },
      "Expiration": {
        "Days": 30
      },
      "NoncurrentVersionExpiration": {
        "NoncurrentDays": 1
      },
      "AbortIncompleteMultipartUpload": {
        "DaysAfterInitiation": 7
      }
    },
    {
      "ID": "cleanup-expired-delete-markers",
      "Status": "Enabled",
      "Filter": {
        "Prefix": "<PREFIX>/"
      },
      "Expiration": {
        "ExpiredObjectDeleteMarker": true
      }
    },
    {
      "ID": "expire-media-noncurrent-30d",
      "Status": "Enabled",
      "Filter": {
        "Prefix": "<PREFIX>/media/"
      },
      "NoncurrentVersionExpiration": {
        "NoncurrentDays": 30
      },
      "AbortIncompleteMultipartUpload": {
        "DaysAfterInitiation": 7
      }
    }
  ]
}
```

Применить и проверить:

```bash
aws s3api put-bucket-lifecycle-configuration \
  --profile regru-admin \
  --bucket <BUCKET> \
  --endpoint-url https://s3.regru.cloud \
  --lifecycle-configuration file://lifecycle.json

aws s3api get-bucket-lifecycle-configuration \
  --profile regru-admin \
  --bucket <BUCKET> \
  --endpoint-url https://s3.regru.cloud
```

Проверено 24.12.2026: lifecycle с `Expiration`, `NoncurrentVersionExpiration`,
`AbortIncompleteMultipartUpload` и `ExpiredObjectDeleteMarker` принимается API и
реально действует — PUT нового объекта в `<PREFIX>/db-crypt/` возвращает заголовок
`Expiration: expiry-date=..., rule-id="expire-encrypted-db-backups-30d"` уже в момент
загрузки. Object Lock публично не задокументирован и не используется. Если при
перенастройке lifecycle или `NoncurrentVersionExpiration` вернёт unsupported,
раз в месяц вручную запускайте
очистку с ноутбука владельца admin-ключом (этот ключ никогда не хранится на VPS).
`OFFSITE_ADMIN` здесь — временный S3 remote в `rclone.conf` на ноутбуке владельца,
настроенный по шаблону `[OFFSITE]` из шага 1 восстановления с admin-ключом:

```bash
rclone delete OFFSITE_ADMIN:<BUCKET>/<PREFIX>/db-crypt --min-age 30d --s3-no-check-bucket
rclone delete OFFSITE_ADMIN:<BUCKET>/<PREFIX>/db --min-age 30d --s3-no-check-bucket
```

На versioned bucket после этого очищайте noncurrent versions и delete markers:

```bash
rclone backend cleanup-hidden OFFSITE_ADMIN:<BUCKET>/<PREFIX>/db-crypt
rclone backend cleanup-hidden OFFSITE_ADMIN:<BUCKET>/<PREFIX>/db
```

Если `cleanup-hidden` unsupported, удаляйте версии вручную через
`aws s3api list-object-versions` + `aws s3api delete-object --version-id`.
Через 33–35 дней проверьте, что версий legacy нешифрованных dump не осталось
(`Days: 30` + `NoncurrentDays: 1` + асинхронный lifecycle sweep S3):

```bash
aws s3api list-object-versions \
  --profile regru-admin \
  --bucket <BUCKET> \
  --prefix <PREFIX>/db/ \
  --endpoint-url https://s3.regru.cloud
```

В выводе для `<PREFIX>/db/` должно быть 0 версий и delete markers. Для `<PREFIX>/db-crypt/`
noncurrent versions могут сохраняться суммарно до ~60 дней (`30 + 30` дней плюс
асинхронный sweep). Lifecycle удаляет копии строго по возрасту и не знает, успешно ли
работают новые nightly backups. Поэтому `monitor-health.sh` с `REQUIRE_OFFSITE=1` и
Telegram-оповещениями обязан оставаться активным: иначе за 30 дней молчаливых сбоев
истекут все off-site копии.

### 4. Пароль шифрования и файл `/opt/hoocon/.env.backup`

Сгенерируйте пароль и при желании отдельный salt:

```bash
openssl rand -base64 32
openssl rand -base64 32
```

На production VPS все `S3_BACKUP_*` храните в отдельном host-only файле
`/opt/hoocon/.env.backup`, а не в `/opt/hoocon/.env`. Создайте файл сразу с владельцем
`root:root` и режимом `0600`, затем откройте его в редакторе и вставьте значения там —
не вводите живые секреты через `cat > ... <<EOF` в интерактивном shell, чтобы они не
остались в `.bash_history`:

```bash
install -o root -g root -m 600 /dev/null /opt/hoocon/.env.backup
nano /opt/hoocon/.env.backup
```

Шаблон содержимого:

```dotenv
S3_BACKUP_BUCKET=<BUCKET>
S3_BACKUP_ENDPOINT=s3.regru.cloud
S3_BACKUP_ACCESS_KEY_ID=<BACKUP_WRITER_ACCESS_KEY>
S3_BACKUP_SECRET_ACCESS_KEY=<BACKUP_WRITER_SECRET_KEY>
S3_BACKUP_CRYPT_PASSWORD=<первая строка>
# S3_BACKUP_CRYPT_SALT=<вторая строка>
# S3_BACKUP_PREFIX=hoocon
```

Не добавляйте inline-комментарии `#` и trailing spaces на строках секретов:
`lib-env.sh` читает значение как текст и сохранит их как часть секрета.

`docker-compose.prod.yml` загружает `/opt/hoocon/.env` через `env_file` в контейнеры
`web`, `celery_worker` и `celery_beat`; поэтому S3-ключ и пароль шифрования в `.env`
становятся доступны процессу приложения. `/opt/hoocon/.env.backup` в контейнеры не
пробрасывается и читается только backup-скриптами на хосте. Хранение в `.env` оставлено
как legacy fallback: скрипт работает, но пишет предупреждение в stderr.

Офлайн-копию пароля и salt сохраните в менеджере паролей владельца вне VPS. Без них
зашифрованный off-site бэкап восстановить нельзя; утечка этих значений даёт доступ
к содержимому старых бэкапов, поэтому они не пересылаются в открытом виде.

### 5. Переход с прошлой версии (разово при выкатке)

Выполнен 24.12.2026: `.env.backup` создан, старый ключ отозван, negative-тесты пройдены,
`.env.pre-m2-backup` удалён. Раздел сохранён как процедура на случай перестройки контура.

1. Ужать права на локальные dump, пока их не удалил локальный retention:

   ```bash
   chmod 600 /opt/hoocon/backups/*/hoocon.dump
   ```

2. Выпустить новый ключ `backup-writer` по разделу 1, записать новые credentials и новый
   `S3_BACKUP_CRYPT_PASSWORD` в `/opt/hoocon/.env.backup` (`0600 root:root`), удалить все
   старые строки `S3_BACKUP_*` из `/opt/hoocon/.env` и пересоздать контейнеры точно той же
   compose-командой, что использует `scripts/deploy-remote.sh`:

   ```bash
   cd /opt/hoocon
   docker compose -f docker-compose.yml -f docker-compose.hub.yml \
     up -d --no-build web celery_worker celery_beat
   ```

   Пересоздание контейнеров обязательно: иначе старые S3-переменные остаются
   в environment уже запущенных процессов.

3. Запустить ручной тестовый бэкап с новым ключом `backup-writer` и `.env.backup`,
   затем проверить, что в свежем каталоге появился `OFFSITE_OK`:

   ```bash
   /opt/hoocon/scripts/backup-vps.sh
   ls /opt/hoocon/backups/*/OFFSITE_OK
   ```

4. Только после успешного `OFFSITE_OK` отозвать/удалить СТАРЫЙ S3-ключ в панели Reg.ru.
   У него были права на удаление, и он уже попадал в environment `web`/`celery` через `.env`;
   просто убрать его из файла недостаточно.

5. Выполнить negative verification новым ключом `backup-writer`: все три команды обязаны
   вернуть `AccessDenied`. Внимание: Reg.ru отвечает на отказ XML с пустым элементом
   `<Message></Message>`, на котором aws cli падает с криптичным
   `argument of type 'NoneType' is not a container or iterable` — это и есть признак
   отказа. Для явного статуса добавьте `--debug` и проверьте строку
   `"DELETE/GET/PUT ..." 403` и `<Code>AccessDenied</Code>` в теле ответа:

   ```bash
   aws s3api delete-object \
     --profile regru-writer \
     --bucket <BUCKET> \
     --key <PREFIX>/db-crypt/<TEST_KEY> \
     --endpoint-url https://s3.regru.cloud

   aws s3api get-object \
     --profile regru-writer \
     --bucket <BUCKET> \
     --key <PREFIX>/db/<LEGACY_KEY> \
     /tmp/denied-test \
     --endpoint-url https://s3.regru.cloud

   aws s3api put-bucket-lifecycle-configuration \
     --profile regru-writer \
     --bucket <BUCKET> \
     --lifecycle-configuration file://lifecycle.json \
     --endpoint-url https://s3.regru.cloud
   ```

## Ручной бэкап

```bash
ssh hoocon-prod '/opt/hoocon/scripts/backup-vps.sh'
```

Успешный локальный прогон создаёт `COMPLETED`. Успешная off-site выгрузка добавляет
`OFFSITE_OK`; его проверяют `monitor-health.sh` и `check-backup-fresh.sh`.

## Восстановление из локального бэкапа VPS

1. Остановить web/celery, чтобы они не писали в БД.
2. Выбрать каталог `/opt/hoocon/backups/YYYYMMDDTHHMMSSZ/` с `COMPLETED`.
3. Восстановить Postgres:

   ```bash
   cd /opt/hoocon
   docker compose -f docker-compose.yml -f docker-compose.hub.yml \
     exec -T db sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists --no-owner --no-acl' \
     < /opt/hoocon/backups/YYYYMMDDTHHMMSSZ/hoocon.dump
   ```

4. Распаковать private media:

   ```bash
   mkdir -p /var/www/hoocon/private_media
   tar -C /var/www/hoocon -xzf /opt/hoocon/backups/YYYYMMDDTHHMMSSZ/private_media.tar.gz
   chown -R 1000:1000 /var/www/hoocon/private_media
   chmod 750 /var/www/hoocon/private_media
   ```

5. Поднять web/celery, проверить `/api/health/` и выборочно SKU в Admin.

## Восстановление при полной потере VPS

Работать можно двумя способами:

- прямо на чистом целевом VPS — шаги 1–2 выполняются там и снапшот скачивается сразу
  в `/root/restore/`;
- на ноутбуке владельца — шаги 1–2 выполняются локально в `./restore/`, затем каталог
  копируется по шифрованному каналу в `/root/restore/` на VPS.

В обоих вариантах шаги 3–5 завершаются на целевом VPS и читают один и тот же каталог
`/root/restore/`. Нужны read/admin S3-ключ владельца и офлайн-копия
`S3_BACKUP_CRYPT_PASSWORD` (плюс `S3_BACKUP_CRYPT_SALT`, если задан).
Для шагов 1–2 нужен `rclone` на ноутбуке/host; на чистом VPS его можно запускать
pinned-образом `rclone/rclone:1.76.0`, монтируя `"${CONF}":/config/rclone/rclone.conf:ro`.

1. Создайте временный `rclone.conf` с режимом `0600`. Все секреты вводите интерактивно
   через `read -s`, а пароль передавайте в `rclone obscure -` только через stdin — так
   они не попадают в `.bash_history` или argv:

   ```bash
   printf '%s' "S3_ACCESS_KEY: "; read -r -s S3_ACCESS_KEY; echo
   printf '%s' "S3_SECRET_KEY: "; read -r -s S3_SECRET_KEY; echo
   printf '%s' "S3_BACKUP_CRYPT_PASSWORD: "; read -r -s CRYPT_PASSWORD; echo
   CRYPT_PASSWORD_OBSCURED="$(printf '%s\n' "${CRYPT_PASSWORD}" | rclone obscure -)"
   printf '%s' "S3_BACKUP_CRYPT_SALT (можно пусто): "; read -r -s CRYPT_SALT; echo
   CRYPT_SALT_OBSCURED=""
   if [[ -n "${CRYPT_SALT}" ]]; then
     CRYPT_SALT_OBSCURED="$(printf '%s\n' "${CRYPT_SALT}" | rclone obscure -)"
   fi

   CONF="$(mktemp)"
   chmod 600 "${CONF}"
   {
     printf '%s\n' "[OFFSITE]"
     printf '%s\n' "type = s3"
     printf '%s\n' "provider = Other"
     printf '%s\n' "endpoint = https://s3.regru.cloud"
     printf '%s\n' "access_key_id = ${S3_ACCESS_KEY}"
     printf '%s\n' "secret_access_key = ${S3_SECRET_KEY}"
     printf '%s\n' "no_check_bucket = true"
     printf '\n'
     printf '%s\n' "[OFFSITE_CRYPT]"
     printf '%s\n' "type = crypt"
     printf '%s\n' "remote = OFFSITE:<BUCKET>/<PREFIX>/db-crypt"
     printf '%s\n' "filename_encryption = standard"
     printf '%s\n' "directory_name_encryption = true"
     printf '%s\n' "password = ${CRYPT_PASSWORD_OBSCURED}"
     if [[ -n "${CRYPT_SALT_OBSCURED}" ]]; then
       printf '%s\n' "password2 = ${CRYPT_SALT_OBSCURED}"
     fi
   } > "${CONF}"
   export RCLONE_CONFIG="${CONF}"
   ```

2. Посмотрите доступные снимки и скачайте нужный; файлы не должны создаваться как `0644`.

   Вариант А — прямо на целевом VPS:

   ```bash
   rclone lsd OFFSITE_CRYPT:
   install -d -m 700 /root/restore
   (umask 077 && rclone copy OFFSITE_CRYPT:<STAMP> /root/restore/)
   ```

   Вариант Б — на ноутбуке владельца, затем шифрованная передача на VPS:

   ```bash
   rclone lsd OFFSITE_CRYPT:
   install -d -m 700 ./restore
   (umask 077 && rclone copy OFFSITE_CRYPT:<STAMP> ./restore/)
   rsync -a -e ssh ./restore/ hoocon-prod:/root/restore/
   ```

   В `/root/restore/` на VPS должны появиться расшифрованные `hoocon.dump` и
   `private_media.tar.gz`.

3. На целевом VPS разверните чистый стенд по обычной инструкции деплоя, остановите
   web/celery и восстановите БД точно prod compose-командой:

   ```bash
   cd /opt/hoocon
   docker compose -f docker-compose.yml -f docker-compose.hub.yml \
     exec -T db sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists --no-owner --no-acl' \
     < /root/restore/hoocon.dump
   ```

4. На целевом VPS восстановите private media:

   ```bash
   mkdir -p /var/www/hoocon/private_media
   tar -C /var/www/hoocon -xzf /root/restore/private_media.tar.gz
   chown -R 1000:1000 /var/www/hoocon/private_media
   chmod 750 /var/www/hoocon/private_media
   ```

5. Восстановите публичный каталог из нешифрованной инкрементальной копии. Если работа идёт
   прямо на целевом VPS и `${RCLONE_CONFIG}` указывает на временный конфиг с шага 1:

   ```bash
   rclone copy OFFSITE:<BUCKET>/<PREFIX>/media /var/www/hoocon/media \
     --s3-no-check-bucket --transfers 4
   ```

   Если шаги 1–2 выполнялись на ноутбуке, скачайте media локально тем же конфигом и передайте
   на VPS по SSH:

   ```bash
   rclone copy OFFSITE:<BUCKET>/<PREFIX>/media ./restore-media \
     --s3-no-check-bucket --transfers 4
   rsync -a -e ssh ./restore-media/ hoocon-prod:/var/www/hoocon/media/
   ```

   В обоих вариантах на VPS выдайте каталог пользователю контейнеров (`user: 1000:1000`),
   чтобы `web`/`celery` могли писать upload:

   ```bash
   chown -R 1000:1000 /var/www/hoocon/media
   ```

6. Проверьте `/api/health/`, вход в админку, карточки товаров и доступ к файлам из CRM.

7. Удалите временный конфиг и расшифрованные файлы. На VPS обязательно удалите
   `/root/restore/`; если использовался ноутбук, удалите также локальные `./restore/` и
   `./restore-media/` после проверки:

   ```bash
   rm -f "${CONF}"
   rm -rf /root/restore/ ./restore/ ./restore-media/
   unset CRYPT_PASSWORD CRYPT_SALT CRYPT_PASSWORD_OBSCURED CRYPT_SALT_OBSCURED
   unset S3_ACCESS_KEY S3_SECRET_KEY RCLONE_CONFIG CONF
   ```

## Проверка раз в квартал

- [ ] Ручной бэкап завершился (`COMPLETED` в каталоге)
- [ ] В свежем каталоге есть `OFFSITE_OK` и `check-backup-fresh.sh` проходит с `REQUIRE_OFFSITE=1`
- [ ] Restore drill локального `hoocon.dump` на копии/staging (не на live prod без окна)
- [ ] Drill расшифровки off-site копии на ноутбуке владельца по офлайн-паролю:
      `rclone lsd` видит `<STAMP>`, `rclone copy` возвращает читаемые файлы
- [ ] Lifecycle бакета активен для `<PREFIX>/db-crypt/` и `<PREFIX>/db/`, включая
      `NoncurrentVersionExpiration`; через 33–35 дней под `<PREFIX>/db/` не остаётся версий
- [ ] Retention на VPS удаляет локальные каталоги старше 7 дней

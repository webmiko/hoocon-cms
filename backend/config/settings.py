"""Django settings for Hoocon CMS."""

from __future__ import annotations

import json
import os
from pathlib import Path
from urllib.parse import urlparse

from django.core.exceptions import ImproperlyConfigured
from django.urls import reverse_lazy
from django.utils.translation import gettext_lazy as _
from dotenv import load_dotenv

from config.media_hotlink import build_media_hotlink_hosts
from config.release import RELEASE_VERSION, unfold_environment_badge
from config.static_urls import versioned_static

# Load project-root .env; do not call load_dotenv() twice (avoid CWD-anchored
# overrides pulling in an unexpected file).
load_dotenv(Path(__file__).resolve().parent.parent.parent / ".env")

BASE_DIR = Path(__file__).resolve().parent.parent


def _env_bool(name: str, *, default: bool) -> bool:
    """Read env var as bool; return default if unset or unrecognized."""
    raw = os.getenv(name, "").lower()
    if raw in ("true", "1", "yes"):
        return True
    if raw in ("false", "0", "no"):
        return False
    return default


SECRET_KEY = os.getenv(
    "DJANGO_SECRET_KEY",
    "django-insecure-change-me-in-local-env-only",
)
# Fernet key (urlsafe base64, 32 bytes) for staff mailbox passwords at rest.
# Empty → derived from SECRET_KEY; rotating SECRET_KEY then needs re-entry.
MAILBOX_ENCRYPTION_KEY = os.getenv("MAILBOX_ENCRYPTION_KEY", "")
# Fail closed: require explicit DJANGO_DEBUG=True for local; prod omits it.
DEBUG = _env_bool("DJANGO_DEBUG", default=False)

# Local QA: show CMS items with published_at in the future (articles/news).
# Prod must keep False so staggered go-live stays hidden until the date.
CONTENT_SHOW_SCHEDULED = _env_bool("CONTENT_SHOW_SCHEDULED", default=False)

if not DEBUG and (not SECRET_KEY or SECRET_KEY.startswith("django-insecure")):
    raise ImproperlyConfigured(
        "Set DJANGO_SECRET_KEY in the environment when DJANGO_DEBUG=False",
    )

if DEBUG and SECRET_KEY.startswith("django-insecure"):
    import warnings

    warnings.warn(
        "DJANGO_SECRET_KEY is the insecure default — set a real key before any shared env.",
        UserWarning,
        stacklevel=1,
    )

ALLOWED_HOSTS = [
    host.strip()
    for host in os.getenv("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,testserver").split(",")
    if host.strip()
]

# Prod hardening (enable via env on VPS; see docs/security-baseline.md).
if not DEBUG:
    SECURE_SSL_REDIRECT = _env_bool("DJANGO_SECURE_SSL_REDIRECT", default=True)
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SESSION_COOKIE_SAMESITE = "Lax"
    CSRF_COOKIE_SAMESITE = "Lax"
    SECURE_REFERRER_POLICY = "same-origin"
    SECURE_CONTENT_TYPE_NOSNIFF = True
    X_FRAME_OPTIONS = "DENY"
    SECURE_HSTS_SECONDS = int(os.getenv("DJANGO_SECURE_HSTS_SECONDS", "31536000"))
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = _env_bool("DJANGO_SECURE_HSTS_PRELOAD", default=True)
    # COOP needs a trustworthy origin (HTTPS). On http://IP the browser ignores
    # the header and Lighthouse logs a console error. Default off until TLS;
    # then set DJANGO_SECURE_CROSS_ORIGIN_OPENER_POLICY=same-origin.
    _coop = os.getenv("DJANGO_SECURE_CROSS_ORIGIN_OPENER_POLICY", "none").strip()
    SECURE_CROSS_ORIGIN_OPENER_POLICY = None if _coop.lower() in ("", "none", "off") else _coop
    if _env_bool("DJANGO_BEHIND_HTTPS_PROXY", default=True):
        SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

DEV_VITE_ORIGINS = "http://localhost:5173,http://127.0.0.1:5173,http://localhost:5174,http://127.0.0.1:5174"


def origins_from_env(name: str, *, debug: bool) -> list[str]:
    """Comma-separated origins from ``name``; Vite dev origins only as a DEBUG default.

    Fail closed: prod without the variable trusts no extra origin instead of
    localhost (same-origin requests still pass Django's CSRF origin check).
    """
    raw = os.getenv(name)
    if raw is None:
        raw = DEV_VITE_ORIGINS if debug else ""
    return [origin.strip() for origin in raw.split(",") if origin.strip()]


CORS_ALLOWED_ORIGINS = origins_from_env("CORS_ALLOWED_ORIGINS", debug=DEBUG)
CORS_ALLOW_CREDENTIALS = False

# Trusted origins for CSRF (admin login POST from SPA dev server / prod domain).
# Spec: security-baseline §CORS/CSRF; ПЛАН §6 Iter 4 — F8.
CSRF_TRUSTED_ORIGINS = origins_from_env("CSRF_TRUSTED_ORIGINS", debug=DEBUG)

# Hotlink: foreign <img src="https://ours/media/..."> gets 403 (Referer allowlist).
# Empty Referer allowed (direct tab, mail PDF). Prod nginx mirrors this — see
# deploy/nginx/hoocon.conf. Disable with MEDIA_HOTLINK_ENABLED=false.
MEDIA_HOTLINK_ENABLED = _env_bool("MEDIA_HOTLINK_ENABLED", default=True)
MEDIA_HOTLINK_ALLOW_EMPTY_REFERER = _env_bool(
    "MEDIA_HOTLINK_ALLOW_EMPTY_REFERER",
    default=True,
)
_MEDIA_HOTLINK_EXTRA = [host.strip() for host in os.getenv("MEDIA_HOTLINK_EXTRA_HOSTS", "").split(",") if host.strip()]
MEDIA_HOTLINK_ALLOWED_HOSTS = build_media_hotlink_hosts(
    allowed_hosts=ALLOWED_HOSTS,
    cors_origins=[*CORS_ALLOWED_ORIGINS, *CSRF_TRUSTED_ORIGINS],
    extra_hosts=_MEDIA_HOTLINK_EXTRA,
)

INSTALLED_APPS = [
    # django-unfold must precede django.contrib.admin (template/override order).
    "unfold",
    "unfold.contrib.filters",
    "unfold.contrib.forms",
    "unfold.contrib.inlines",
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.postgres",
    "corsheaders",
    "django_filters",
    "django_celery_beat",
    "drf_spectacular",
    "rest_framework",
    # Brute-force protection for admin login (ПЛАН §6 Iter 1).
    "axes",
    # Project apps (с итерации 1)
    "accounts.apps.AccountsConfig",
    "cabinet.apps.CabinetConfig",
    "redirects.apps.RedirectsConfig",
    "sitesettings",
    "catalog.apps.CatalogConfig",
    "content",
    "leads",
    "crm.apps.CrmConfig",
    "search",
    "social",
    "supportchat.apps.SupportchatConfig",
    "webpush.apps.WebpushConfig",
    "analytics.apps.AnalyticsConfig",
    "staff_api.apps.StaffApiConfig",
    "staffrequests.apps.StaffRequestsConfig",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
]
if DEBUG:
    MIDDLEWARE.append("django.middleware.gzip.GZipMiddleware")
MIDDLEWARE.extend(
    [
        "corsheaders.middleware.CorsMiddleware",
        "whitenoise.middleware.WhiteNoiseMiddleware",
        # Block foreign-site <img>/<embed> of /media/ (DEBUG media + any proxied path).
        "config.media_hotlink_middleware.MediaHotlinkMiddleware",
        # SEO redirects before CommonMiddleware so typo/legacy paths never hit views.
        "redirects.middleware.RedirectMiddleware",
        "django.contrib.sessions.middleware.SessionMiddleware",
        "django.middleware.locale.LocaleMiddleware",
        "django.middleware.common.CommonMiddleware",
        "django.middleware.csrf.CsrfViewMiddleware",
        "django.contrib.auth.middleware.AuthenticationMiddleware",
        "axes.middleware.AxesMiddleware",
        "django.contrib.messages.middleware.MessageMiddleware",
        "django.middleware.clickjacking.XFrameOptionsMiddleware",
        # Phase 0 bot-load: short Redis/LocMem cache for catalog GET JSON
        # (before CSP so cached responses still get CSP headers).
        "catalog.middleware.CatalogHttpCacheMiddleware",
        "config.csp_middleware.CspMiddleware",
        "config.middleware.ops_telegram_alert.OpsTelegramAlertMiddleware",
        # After the alert middleware so a rejected NUL becomes 400 and
        # does not page Telegram (process_exception runs last-first).
        "config.middleware.bad_input.RejectNulMiddleware",
    ],
)

OPS_TELEGRAM_CHAT_IDS = [item.strip() for item in os.getenv("OPS_TELEGRAM_CHAT_IDS", "").split(",") if item.strip()]
OPS_ALERT_DEDUP_SECONDS = int(os.getenv("OPS_ALERT_DEDUP_SECONDS", "900"))

# django-axes: brute-force protection for admin login.
# Spec: docs/security-baseline.md §3.2; ПЛАН §6 Iter 1.
# Lock out an IP after N failed logins within the reset window.
AXES_FAILURE_LIMIT = int(os.getenv("AXES_FAILURE_LIMIT", "5"))
AXES_COOLOFF_TIME = int(os.getenv("AXES_COOLOFF_TIME", "1"))  # hours
AXES_LOCKOUT_PARAMETERS = [["ip_address"]]
AXES_RESET_ON_SUCCESS = True
AXES_VERBOSE = _env_bool("DJANGO_DEBUG", default=False)
# AccessAttempt.post_data keeps the raw form; mask every one-time secret.
AXES_SENSITIVE_PARAMETERS = ["otp_code", "recovery_code", "code", "csrfmiddlewaretoken"]
# Superuser recovery codes: misses per login before a lock (config.admin_otp).
ADMIN_RECOVERY_MAX_FAILS = int(os.getenv("ADMIN_RECOVERY_MAX_FAILS", "5"))
ADMIN_RECOVERY_LOCK_SECONDS = int(os.getenv("ADMIN_RECOVERY_LOCK_SECONDS", "900"))
# Proxies that append to X-Forwarded-For (host nginx). Shared by axes,
# DRF throttles and OTP quotas via config.client_ip.
TRUSTED_PROXY_HOPS = int(os.getenv("TRUSTED_PROXY_HOPS", "1"))
AXES_CLIENT_IP_CALLABLE = "config.client_ip.client_rate_key"
AUTHENTICATION_BACKENDS = [
    "axes.backends.AxesStandaloneBackend",
    "django.contrib.auth.backends.ModelBackend",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "config.context_processors.static_version",
                "config.context_processors.release_info",
                "config.context_processors.new_leads_sticker",
                "config.context_processors.phone_settings_nav",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"


def resolve_default_database() -> dict[str, dict[str, str]]:
    """Build Django DATABASES for PostgreSQL (only supported engine).

    Raises:
        ImproperlyConfigured: when DB_NAME is missing — no SQLite fallback.
    """
    db_name = os.getenv("DB_NAME", "").strip()
    if not db_name:
        raise ImproperlyConfigured(
            "DB_NAME is required. Hoocon CMS uses PostgreSQL only — set DB_NAME, "
            "DB_USER, DB_PASSWORD, DB_HOST, and DB_PORT in .env. "
            "Local: docker compose up -d db",
        )
    return {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": db_name,
            "USER": os.getenv("DB_USER", "hoocon"),
            "PASSWORD": os.getenv("DB_PASSWORD", ""),
            "HOST": os.getenv("DB_HOST", "127.0.0.1"),
            "PORT": os.getenv("DB_PORT", "5434"),
        },
    }


DATABASES = resolve_default_database()

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "ru-ru"
# Only Russian is offered. LocaleMiddleware otherwise follows the browser
# Accept-Language, and an English browser leaves Unfold chrome in English
# next to hardcoded Russian model names («Add another клиента»).
LANGUAGES = [
    ("ru", "Русский"),
]
TIME_ZONE = "Europe/Moscow"
USE_I18N = True
USE_TZ = True
LOCALE_PATHS = [BASE_DIR / "locale"]

# After staff auth (incl. Admin Email OTP) land in Admin, not Django's
# default /accounts/profile/ (SPA shell → empty page on :8000).
LOGIN_REDIRECT_URL = "/admin/"
LOGOUT_REDIRECT_URL = "/admin/login/"

STATIC_URL = "/static/"
STATIC_ROOT = str(BASE_DIR / "staticfiles")
STATICFILES_DIRS = [BASE_DIR / "static"]
# Dev: WhiteNoise must use Django finders so STATICFILES_DIRS (admin theme) works.
WHITENOISE_USE_FINDERS = DEBUG
WHITENOISE_AUTOREFRESH = DEBUG
MEDIA_URL = "/media/"
MEDIA_ROOT = str(BASE_DIR / "media")
# Staff-only files (вложения писем CRM и др.): не отдаётся nginx /media/,
# скачивание только через Admin-вьюхи с проверкой скоупа.
PRIVATE_MEDIA_ROOT = str(BASE_DIR / "private_media")

# Optional deploy SHA for admin CSS/JS cache-bust (?v=); empty → mtime in DEBUG.
BUILD_SHA = os.getenv("BUILD_SHA", "").strip()

# ── django-unfold Admin UI (Hoocon brand on Unfold) ─
# Primary scale around brand #dc1313 / hover #b01010 (frontend tokens.css).
_UNFOLD_PRIMARY = {
    "50": "#fef2f2",
    "100": "#fee2e2",
    "200": "#fecaca",
    "300": "#fca5a5",
    "400": "#f87171",
    "500": "#dc1313",
    "600": "#b01010",
    "700": "#8f0d0d",
    "800": "#6e0a0a",
    "900": "#4d0707",
    "950": "#2c0404",
}

# Neutral gray scale (Unfold default base uses blue-tinted oklch ~hue 260).
_UNFOLD_BASE = {
    "50": "#f3f4f7",
    "100": "#ececf1",
    "200": "#e2e3e8",
    "300": "#cfd0d6",
    "400": "#a8aab4",
    "500": "#6f7179",
    "600": "#56585f",
    "700": "#3f4147",
    "800": "#2a2b30",
    "900": "#17181c",
    "950": "#0f0f10",
}

UNFOLD = {
    "BORDER_RADIUS": "0.75rem",
    "SITE_TITLE": _("HOOCON CMS"),
    "SITE_HEADER": _("Hoocon"),
    "SITE_SUBHEADER": _("Панель управления"),
    "SITE_URL": "/",
    # Release badge next to branding (e.g. «v0.0.3 beta»). Tuple — not a string.
    "ENVIRONMENT": unfold_environment_badge(),
    # Distinct Admin PWA / home-screen icons (gray + ADMIN; not the public site).
    "SITE_FAVICONS": [
        {
            "href": lambda _r: versioned_static("admin/img/pwa-admin-192.png"),
            "rel": "icon",
            "sizes": "192x192",
            "type": "image/png",
        },
        {
            "href": lambda _r: versioned_static("admin/img/pwa-admin-512.png"),
            "rel": "icon",
            "sizes": "512x512",
            "type": "image/png",
        },
        {
            "href": lambda _r: versioned_static("admin/img/apple-touch-admin.png"),
            "rel": "apple-touch-icon",
            "sizes": "180x180",
            "type": "image/png",
        },
        {
            "href": reverse_lazy("admin-pwa-manifest"),
            "rel": "manifest",
            "type": "application/manifest+json",
        },
    ],
    "COLORS": {
        "base": _UNFOLD_BASE,
        "primary": _UNFOLD_PRIMARY,
    },
    "STYLES": [
        "config.unfold_callbacks.unfold_extras_css",
        "config.unfold_callbacks.admin_phone_css",
        "config.unfold_callbacks.os27_css",
        "config.unfold_callbacks.workspace_css",
    ],
    "SCRIPTS": [
        "config.unfold_callbacks.admin_live_badges_js",
        "config.unfold_callbacks.admin_tables_js",
        "config.unfold_callbacks.admin_submit_menu_js",
        "config.unfold_callbacks.admin_phone_shell_js",
        "config.unfold_callbacks.admin_phone_settings_js",
        "config.unfold_callbacks.admin_desktop_settings_js",
        "config.unfold_callbacks.admin_softphone_js",
        "config.unfold_callbacks.admin_permissions_picker_js",
    ],
    "DASHBOARD_CALLBACK": "config.unfold_callbacks.dashboard_callback",
    # Ctrl+K / Cmd+K command palette: record search via each admin's
    # search_fields (permission-scoped) + recently visited pages history.
    # Whitelist keeps heavy/technical models (axes logs, messages) out.
    "COMMAND": {
        "search_models": [
            "leads.lead",
            "supportchat.conversation",
            "crm.client",
            "crm.activity",
            "crm.emailmessage",
            "catalog.sku",
            "catalog.product",
            "catalog.category",
            "content.article",
            "content.news",
            "content.page",
            "content.wikidocument",
            "crm.quote",
            "cabinet.order",
            "crm.call",
        ],
        "show_history": True,
    },
    "SIDEBAR": {
        "show_search": True,
        "show_all_applications": True,
        "navigation": [
            {
                "title": _("Навигация"),
                "separator": True,
                "items": [
                    {
                        "title": _("Панель"),
                        "icon": "dashboard",
                        "link": reverse_lazy("admin:index"),
                    },
                    {
                        "title": _("Заявки"),
                        "icon": "inbox",
                        "link": reverse_lazy("admin:leads_lead_changelist"),
                        "badge": "config.unfold_callbacks.badge_new_leads",
                        "badge_variant": "danger",
                        "badge_style": "solid",
                        "permission": "config.unfold_callbacks.perm_view_lead",
                    },
                    {
                        "title": _("Сообщения"),
                        "icon": "chat",
                        "link": reverse_lazy(
                            "admin:supportchat_conversation_changelist",
                        ),
                        "badge": "config.unfold_callbacks.badge_support_unread",
                        "badge_variant": "danger",
                        "badge_style": "solid",
                        "permission": "config.unfold_callbacks.perm_view_conversation",
                    },
                    {
                        "title": _("FAQ чата"),
                        "icon": "quiz",
                        "link": reverse_lazy(
                            "admin:supportchat_faqitem_changelist",
                        ),
                        "permission": "config.unfold_callbacks.perm_view_faqitem",
                    },
                    {
                        "title": _("Веб-уведомления"),
                        "icon": "notifications",
                        "link": reverse_lazy(
                            "admin:webpush_pushsubscription_changelist",
                        ),
                        "permission": "config.unfold_callbacks.perm_view_webpush",
                    },
                    {
                        "title": _("Клиенты"),
                        "icon": "groups",
                        "link": reverse_lazy("admin:crm_company_changelist"),
                        "permission": "config.unfold_callbacks.perm_view_company",
                    },
                    {
                        "title": _("Техподдержка"),
                        "icon": "assignment",
                        "link": reverse_lazy("admin:staffrequests_staffrequest_changelist"),
                        "permission": "staffrequests.widget.menu_visible",
                    },
                    {
                        "title": _("Артикулы"),
                        "icon": "inventory_2",
                        "link": reverse_lazy("admin:catalog_sku_changelist"),
                        "permission": "config.unfold_callbacks.perm_view_sku",
                    },
                    {
                        "title": _("Аналитика сайта"),
                        "icon": "monitoring",
                        "link": reverse_lazy(
                            "admin:analytics_pagedailystat_stats",
                        ),
                        "permission": "config.unfold_callbacks.perm_view_analytics",
                    },
                    {
                        "title": _("Вики"),
                        "icon": "menu_book",
                        "link": reverse_lazy(
                            "admin:content_wikidocument_browse",
                        ),
                        "permission": "config.unfold_callbacks.perm_view_wikidocument",
                    },
                    {
                        "title": _("Настройки сайта"),
                        "icon": "settings",
                        "link": reverse_lazy(
                            "admin:sitesettings_sitesettings_changelist",
                        ),
                        "permission": "config.unfold_callbacks.perm_view_sitesettings",
                    },
                ],
            },
        ],
    },
}

# ── SEO / SPA shell (БЗ SEO-индексация-SPA.md) ───────────────────────
SITE_URL = os.getenv("SITE_URL", "https://hoocon.ru").rstrip("/")
_SPA_DEFAULT = str(BASE_DIR.parent / "frontend" / "dist" / "index.html")
SPA_INDEX_HTML = os.getenv("SPA_INDEX_HTML", _SPA_DEFAULT)

# Analytics (fallback if SiteSettings IDs empty; SPA prefers /api/settings/public/).
# Analytics counters (public IDs — not secrets). Admin SiteSettings overrides env.
# Defaults = production counters so CSP / SPA work without empty Admin.
YANDEX_METRIKA_ID = os.getenv("YANDEX_METRIKA_ID", "73321399").strip()
GA4_MEASUREMENT_ID = os.getenv("GA4_MEASUREMENT_ID", "G-DLRV7BZ5JP").strip()

# Social bots (secrets — never expose via API; chat IDs live in SiteSettings Admin).
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
VK_ACCESS_TOKEN = os.getenv("VK_ACCESS_TOKEN", "").strip()
# VK Callback API (сообщения сообщества → support-чат). Секрет и строка
# подтверждения — из Управление → Работа с API → Callback.
VK_CALLBACK_SECRET = os.getenv("VK_CALLBACK_SECRET", "").strip()
VK_CALLBACK_CONFIRMATION = os.getenv("VK_CALLBACK_CONFIRMATION", "").strip()
# Короткое имя сообщества для vk.me/… в виджете поддержки (без vk.com/).
VK_COMMUNITY_SCREEN_NAME = os.getenv("VK_COMMUNITY_SCREEN_NAME", "hoocon_russia").strip().lstrip("@")
# Опциональные пути к обложкам VK: приветствие в ЛС и обложка сообщества.
VK_WELCOME_PHOTO_PATH = os.getenv("VK_WELCOME_PHOTO_PATH", "").strip()
VK_COMMUNITY_COVER_PATH = os.getenv("VK_COMMUNITY_COVER_PATH", "").strip()
# GigaChat API (support assistant; secrets — never expose via public API).
GIGACHAT_CREDENTIALS = os.getenv("GIGACHAT_CREDENTIALS", "").strip()
GIGACHAT_SCOPE = os.getenv("GIGACHAT_SCOPE", "GIGACHAT_API_PERS").strip()
GIGACHAT_MODEL = os.getenv("GIGACHAT_MODEL", "GigaChat-2").strip()
# Verified against certifi + certs/ Russian Trusted CA; false only for debugging.
GIGACHAT_VERIFY_SSL = _env_bool("GIGACHAT_VERIFY_SSL", default=True)
# triage — приветствие и передача менеджеру; full — ответы из gigachat_kb.txt
GIGACHAT_MODE = os.getenv("GIGACHAT_MODE", "triage").strip().casefold()
SUPPORT_ESCALATION_BUSY_FOLLOWUP_SECONDS = int(
    os.getenv("SUPPORT_ESCALATION_BUSY_FOLLOWUP_SECONDS", "300"),
)
# Hard cap of stored files per support conversation (audit M2 disk bound).
SUPPORT_ATTACHMENT_MAX_FILES = int(os.getenv("SUPPORT_ATTACHMENT_MAX_FILES", "20"))
# Client media from MAX/VK/Telegram: per-file size cap and files per message.
SUPPORT_MESSENGER_MEDIA_MAX_BYTES = int(
    os.getenv("SUPPORT_MESSENGER_MEDIA_MAX_BYTES", str(50 * 1024 * 1024)),
)
SUPPORT_MESSENGER_MEDIA_MAX_PER_MESSAGE = int(
    os.getenv("SUPPORT_MESSENGER_MEDIA_MAX_PER_MESSAGE", "10"),
)
# Total download budget for one messenger message (bounds worker RAM).
SUPPORT_MESSENGER_MEDIA_MAX_TOTAL_BYTES = int(
    os.getenv("SUPPORT_MESSENGER_MEDIA_MAX_TOTAL_BYTES", str(100 * 1024 * 1024)),
)
# Extra MAX attachment CDN host suffixes (comma-separated, e.g. ".example.ru");
# the built-in list lives in social.max_http.
MAX_ATTACHMENT_EXTRA_HOSTS = tuple(
    part.strip().lower() for part in os.getenv("MAX_ATTACHMENT_EXTRA_HOSTS", "").split(",") if part.strip()
)
# Менеджер уже вёл диалог и не ответил клиенту за N секунд — бот подхватывает.
SUPPORT_MANAGER_REPLY_TIMEOUT_SECONDS = int(
    os.getenv("SUPPORT_MANAGER_REPLY_TIMEOUT_SECONDS", "45"),
)
# Бот передал чат, а его никто не взял за N минут — бот возвращается
# (не раньше, чем клиенту предложено «оставьте email»).
SUPPORT_AI_RESUME_STALE_MINUTES = int(os.getenv("SUPPORT_AI_RESUME_STALE_MINUTES", "30"))

# Редакция политики ПДн, под которой ставится согласие (лид, кабинет, чат).
# Меняйте при новой редакции /privacy — старые согласия хранят свою версию.
PDN_POLICY_VERSION = os.getenv("PDN_POLICY_VERSION", "2026-10-09").strip() or "2026-10-09"

MAX_BOT_TOKEN = os.getenv("MAX_BOT_TOKEN", "").strip()
MAX_WEBHOOK_SECRET = os.getenv("MAX_WEBHOOK_SECRET", "").strip()
MAX_BOT_USERNAME = os.getenv("MAX_BOT_USERNAME", "id5024199634_bot").strip().lstrip("@")
MAX_CHANNEL_USERNAME = os.getenv("MAX_CHANNEL_USERNAME", "id5024199634_biz").strip().lstrip("@")
# Telegram inbound webhook (setWebhook secret_token). Empty = webhook rejects all.
TELEGRAM_WEBHOOK_SECRET = os.getenv("TELEGRAM_WEBHOOK_SECRET", "").strip()
# Public deep-link username for 1:1 bot chat in the support widget.
# Default matches production bot; set empty to hide the chip.
TELEGRAM_BOT_USERNAME = os.getenv("TELEGRAM_BOT_USERNAME", "HooconMsk_bot").strip()
# Public channel for footer / bot menu (t.me/<name>); default official Hoocon channel.
TELEGRAM_CHANNEL_USERNAME = (
    os.getenv(
        "TELEGRAM_CHANNEL_USERNAME",
        "hoocon_moscow",
    )
    .strip()
    .lstrip("@")
)
# /start cover: local file path preferred; else public HTTPS URL for Telegram.
TELEGRAM_WELCOME_PHOTO_PATH = os.getenv("TELEGRAM_WELCOME_PHOTO_PATH", "").strip()
TELEGRAM_WELCOME_PHOTO_URL = os.getenv(
    "TELEGRAM_WELCOME_PHOTO_URL",
    "https://hoocon-telegram-api.npok9.workers.dev/welcome.jpg",
).strip()
# Outbound Bot API base (Cloudflare Worker reverse proxy when VPS cannot reach
# api.telegram.org). Example: https://hoocon-telegram-api.npok9.workers.dev
TELEGRAM_API_BASE = os.getenv("TELEGRAM_API_BASE", "").strip().rstrip("/")
# Optional HTTP(S) proxy for Telegram only (overrides HTTPS_PROXY for Bot API).
TELEGRAM_PROXY_URL = os.getenv("TELEGRAM_PROXY_URL", "").strip()

# Web Push (VAPID). Generate: poetry run vapid --gen && set env on VPS.
WEBPUSH_VAPID_PUBLIC_KEY = os.getenv("WEBPUSH_VAPID_PUBLIC_KEY", "").strip()
WEBPUSH_VAPID_PRIVATE_KEY = os.getenv("WEBPUSH_VAPID_PRIVATE_KEY", "").strip()
WEBPUSH_VAPID_SUBJECT = os.getenv(
    "WEBPUSH_VAPID_SUBJECT",
    "mailto:noreply@hoocon.ru",
).strip()

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

REST_FRAMEWORK = {
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework.authentication.SessionAuthentication",
    ],
    "DEFAULT_FILTER_BACKENDS": ["django_filters.rest_framework.DjangoFilterBackend"],
    "DEFAULT_PAGINATION_CLASS": "config.pagination.DefaultPagination",
    "PAGE_SIZE": 20,
    "NUM_PROXIES": TRUSTED_PROXY_HOPS,
    "DEFAULT_THROTTLE_CLASSES": [
        "rest_framework.throttling.AnonRateThrottle",
        "rest_framework.throttling.UserRateThrottle",
        "rest_framework.throttling.ScopedRateThrottle",
    ],
    "DEFAULT_THROTTLE_RATES": {
        "anon": "120/min",
        "user": "240/min",
        "lead_create": "10/hour",
        # POST start/send only — keep tight against spam.
        "support_message": "60/hour",
        # File uploads bound stored bytes per IP (audit M2: ≤ ~200MB/day).
        "support_attachment": "20/day",
        # GET poll every ~4s needs headroom (15/min); separate from POST scope.
        "support_poll": "120/minute",
        "support_faq": "60/minute",
        # Header autocomplete fires per keystroke (debounced); own bucket
        # so shared-office IPs don't exhaust the anon 120/min API budget.
        "search_suggest": "240/min",
        "webpush_subscribe": "30/hour",
        # First-party SPA pageviews (essential); per-IP, headroom for SPA navigations.
        "analytics_hit": "120/min",
        # Telegram retries bursts; keep generous but bounded per IP.
        "telegram_webhook": "120/min",
        "max_webhook": "120/min",
        "vk_webhook": "120/min",
        # Mango шлёт серию событий на вызов (appeared→connected→disconnected).
        "mango_webhook": "120/min",
        "novosystem_webhook": "120/min",
        "staff_otp": "30/hour",
        # Client cabinet: register/login/OTP (per IP) and RFQ-repeat (per session).
        "client_auth": "30/hour",
        "client_repeat": "10/min",
        # Whole-cabinet documents ZIP (heavy: reads every file).
        "client_zip": "10/hour",
        # Public family ZIP. Same weight as the cabinet archive.
        "docs_zip": "10/hour",
        # Public quote accept/revise links from the client email.
        "quote_reply": "30/hour",
    },
}

SPECTACULAR_SETTINGS = {
    "TITLE": "Hoocon CMS API",
    "DESCRIPTION": "B2B catalog and content API for Hoocon HVAC actuators.",
    "VERSION": RELEASE_VERSION,
}

CELERY_BROKER_URL = os.getenv("CELERY_BROKER_URL", "redis://127.0.0.1:6381/0")
CELERY_RESULT_BACKEND = os.getenv("CELERY_RESULT_BACKEND", "redis://127.0.0.1:6381/1")
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_SERIALIZER = "json"
CELERY_RESULT_SERIALIZER = "json"
CELERY_TIMEZONE = TIME_ZONE
CELERY_TASK_ALWAYS_EAGER = _env_bool("CELERY_TASK_ALWAYS_EAGER", default=False)
CELERY_BEAT_SCHEDULER = "django_celery_beat.schedulers:DatabaseScheduler"
# Hung SMTP/IMAP/HTTP must not pin a worker (concurrency 2 → OTP and chat stall).
CELERY_TASK_SOFT_TIME_LIMIT = int(os.getenv("CELERY_TASK_SOFT_TIME_LIMIT", "300"))
CELERY_TASK_TIME_LIMIT = int(os.getenv("CELERY_TASK_TIME_LIMIT", "360"))

# Shared cache for DRF throttles (LocMem is per-worker — weak under Gunicorn).
# Set DJANGO_CACHE_URL=locmem:// in CI (no Redis). Prod: redis://…/2 or omit for default.
_cache_url = os.getenv("DJANGO_CACHE_URL", "").strip()
if _cache_url in {"locmem", "locmem://", "memory"}:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": "hoocon-default",
        },
    }
elif not _cache_url and not DEBUG:
    # Prod default: Redis DB 2 (broker 0, results 1).
    _cache_url = os.getenv("CELERY_BROKER_URL", "redis://127.0.0.1:6381/0")
    if _cache_url.endswith("/0"):
        _cache_url = f"{_cache_url[:-2]}/2"
    elif "/0?" in _cache_url:
        _cache_url = _cache_url.replace("/0?", "/2?", 1)
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.redis.RedisCache",
            "LOCATION": _cache_url,
        },
    }
elif _cache_url:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.redis.RedisCache",
            "LOCATION": _cache_url,
        },
    }

# Phase 0 bot-load: short GET cache for /api/catalog/{categories,facets,skus}.
# 0 disables. Invalidate on SiteSettings save (prices); else TTL staleness OK.
CATALOG_HTTP_CACHE_SECONDS = int(os.getenv("CATALOG_HTTP_CACHE_SECONDS", "30"))
CATALOG_HTTP_CACHE_MAX_BYTES = int(
    os.getenv("CATALOG_HTTP_CACHE_MAX_BYTES", str(1_048_576)),
)

# ── Email (SMTP Яндекс 360 on prod; see docs/infra-reg-ru.md) ────────
EMAIL_HOST = os.getenv("EMAIL_HOST", "")
EMAIL_PORT = int(os.getenv("EMAIL_PORT", "465"))
EMAIL_HOST_USER = os.getenv("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.getenv("EMAIL_HOST_PASSWORD", "")
EMAIL_USE_SSL = _env_bool("EMAIL_USE_SSL", default=True)
EMAIL_USE_TLS = _env_bool("EMAIL_USE_TLS", default=False)
EMAIL_BACKEND = os.getenv(
    "EMAIL_BACKEND",
    "django.core.mail.backends.smtp.EmailBackend",
)
EMAIL_TIMEOUT = int(os.getenv("EMAIL_TIMEOUT", "30"))
DEFAULT_FROM_EMAIL = os.getenv("DEFAULT_FROM_EMAIL", "webmaster@localhost")
LEAD_NOTIFY_EMAIL = os.getenv("LEAD_NOTIFY_EMAIL", "")
# Подписи менеджеров в ответах CRM (staff User не хранит телефон):
# {"mailbox@hoocon.ru": {"name": …, "company": …, "phone": …}}. Env — JSON.
MANAGER_SIGNATURE_CONTACTS: dict[str, dict[str, str]] = json.loads(
    os.getenv("MANAGER_SIGNATURE_CONTACTS_JSON", "").strip() or "null"
) or {
    "assistant@hoocon.ru": {"name": "Людмила", "company": 'ООО "ХОГОН"', "phone": "+7(995)780-70-18"},
}

# Inbound CRM mail (IMAP poll by beat task ``crm.fetch_inbound_email``).
# Яндекс 360: пароль приложения ящика (webhook у них нет — только IMAP).
IMAP_ENABLED = _env_bool("IMAP_ENABLED", default=False)
IMAP_HOST = os.getenv("IMAP_HOST", "imap.yandex.ru").strip()
IMAP_PORT = int(os.getenv("IMAP_PORT", "993"))
IMAP_USER = os.getenv("IMAP_USER", "").strip()
IMAP_PASSWORD = os.getenv("IMAP_PASSWORD", "")
IMAP_FOLDER = os.getenv("IMAP_FOLDER", "INBOX").strip() or "INBOX"
IMAP_USE_SSL = _env_bool("IMAP_USE_SSL", default=True)
IMAP_FETCH_LIMIT = int(os.getenv("IMAP_FETCH_LIMIT", "50"))
IMAP_TIMEOUT = int(os.getenv("IMAP_TIMEOUT", "30"))

# Mango VPBX (IP-телефония): ключи из ЛК Mango Office → события на
# /api/telephony/mango/events/ + исходящие команды (callback, записи).
# Пусто — webhook отвечает 403, команды не отправляются.
MANGO_VPBX_API_KEY = os.getenv("MANGO_VPBX_API_KEY", "").strip()
MANGO_VPBX_API_SALT = os.getenv("MANGO_VPBX_API_SALT", "").strip()
# Альтернативный click-to-call без полного API: URL «исходящего звонка
# через вебхук» из ЛК Mango (Интеграции → Вебхуки). Плейсхолдеры: {ext}, {num}.
MANGO_CALLBACK_WEBHOOK_URL = os.getenv("MANGO_CALLBACK_WEBHOOK_URL", "").strip()

# Admin Email OTP (passwordless staff login). Spec: docs/security-baseline.md.
# Prod: ADMIN_EMAIL_OTP_ENABLED=true + ALLOWED_EMAILS (SMTP required).
# ALLOWED_EMAILS: comma list of addresses and/or domains (@hoocon.ru / *@hoocon.ru).
ADMIN_EMAIL_OTP_ENABLED = _env_bool("ADMIN_EMAIL_OTP_ENABLED", default=False)
ADMIN_EMAIL_OTP_TTL_SECONDS = int(os.getenv("ADMIN_EMAIL_OTP_TTL_SECONDS", "300"))
ADMIN_EMAIL_OTP_MAX_ATTEMPTS = int(os.getenv("ADMIN_EMAIL_OTP_MAX_ATTEMPTS", "5"))
ADMIN_EMAIL_OTP_RESEND_COOLDOWN_SECONDS = int(
    os.getenv("ADMIN_EMAIL_OTP_RESEND_COOLDOWN_SECONDS", "60"),
)
# Comma-separated; empty = any active staff (local/CI). Prod example: @hoocon.ru
ADMIN_EMAIL_OTP_ALLOWED_EMAILS = os.getenv("ADMIN_EMAIL_OTP_ALLOWED_EMAILS", "")
ADMIN_EMAIL_OTP_REQUEST_LIMIT = int(os.getenv("ADMIN_EMAIL_OTP_REQUEST_LIMIT", "5"))
ADMIN_EMAIL_OTP_REQUEST_WINDOW_SECONDS = int(
    os.getenv("ADMIN_EMAIL_OTP_REQUEST_WINDOW_SECONDS", "600"),
)
# Per account, not per IP. Shared by admin login, the staff app and the cabinet:
# a new address must not mint another 6-digit code or another set of guesses.
ADMIN_EMAIL_OTP_ACCOUNT_REQUEST_LIMIT = int(
    os.getenv("ADMIN_EMAIL_OTP_ACCOUNT_REQUEST_LIMIT", "20"),
)
ADMIN_EMAIL_OTP_ACCOUNT_REQUEST_WINDOW_SECONDS = int(
    os.getenv("ADMIN_EMAIL_OTP_ACCOUNT_REQUEST_WINDOW_SECONDS", "86400"),
)
ADMIN_EMAIL_OTP_ACCOUNT_VERIFY_LIMIT = int(
    os.getenv("ADMIN_EMAIL_OTP_ACCOUNT_VERIFY_LIMIT", "50"),
)
ADMIN_EMAIL_OTP_ACCOUNT_VERIFY_WINDOW_SECONDS = int(
    os.getenv("ADMIN_EMAIL_OTP_ACCOUNT_VERIFY_WINDOW_SECONDS", "3600"),
)

# Admin WebAuthn passkeys (Touch ID / Google Password Manager). Spec: plan passkey.
# Prod: ADMIN_PASSKEY_ENABLED=true + RP_ID=hoocon.ru + ORIGIN=https://hoocon.ru
# Local: RP_ID=localhost, ORIGIN=http://127.0.0.1:8000 (or Vite proxy origin).
ADMIN_PASSKEY_ENABLED = _env_bool("ADMIN_PASSKEY_ENABLED", default=False)
ADMIN_PASSKEY_RP_NAME = os.getenv("ADMIN_PASSKEY_RP_NAME", "HOOCON CMS").strip() or "HOOCON CMS"
_passkey_site_host = (urlparse(SITE_URL).hostname or "").strip()
_passkey_default_rp = _passkey_site_host or ("localhost" if DEBUG else "hoocon.ru")
ADMIN_PASSKEY_RP_ID = os.getenv("ADMIN_PASSKEY_RP_ID", _passkey_default_rp).strip() or _passkey_default_rp
ADMIN_PASSKEY_ORIGIN = os.getenv("ADMIN_PASSKEY_ORIGIN", SITE_URL).strip().rstrip("/") or SITE_URL
ADMIN_PASSKEY_CHALLENGE_TTL_SECONDS = int(
    os.getenv("ADMIN_PASSKEY_CHALLENGE_TTL_SECONDS", "300"),
)

# Client cabinet auth (ЛК-0): session login by password or email OTP.
# OTP scope uses the shared helpers with CLIENT_OTP_* prefix (prod-tunable).
CLIENT_OTP_TTL_SECONDS = int(os.getenv("CLIENT_OTP_TTL_SECONDS", "300"))
CLIENT_OTP_MAX_ATTEMPTS = int(os.getenv("CLIENT_OTP_MAX_ATTEMPTS", "5"))
CLIENT_OTP_RESEND_COOLDOWN_SECONDS = int(os.getenv("CLIENT_OTP_RESEND_COOLDOWN_SECONDS", "60"))
CLIENT_OTP_REQUEST_LIMIT = int(os.getenv("CLIENT_OTP_REQUEST_LIMIT", "20"))
CLIENT_OTP_REQUEST_WINDOW_SECONDS = int(os.getenv("CLIENT_OTP_REQUEST_WINDOW_SECONDS", "3600"))
# Yandex ID OAuth (ЛК-0 mode C) — отдельная итерация, модель SocialAccount готова.
YANDEX_OAUTH_ENABLED = _env_bool("YANDEX_OAUTH_ENABLED", default=False)
YANDEX_OAUTH_CLIENT_ID = os.getenv("YANDEX_OAUTH_CLIENT_ID", "").strip()
YANDEX_OAUTH_CLIENT_SECRET = os.getenv("YANDEX_OAUTH_CLIENT_SECRET", "")
YANDEX_OAUTH_REDIRECT_URI = os.getenv("YANDEX_OAUTH_REDIRECT_URI", "").strip()
# CABINET_SHOW_PRICES=false → цены/суммы не отдаются в /api/account/* (решение 2026-10).
CABINET_SHOW_PRICES = _env_bool("CABINET_SHOW_PRICES", default=False)

# Staff mobile API (Flutter manager app). Internal distribution only.
STAFF_API_ENABLED = _env_bool("STAFF_API_ENABLED", default=False)
STAFF_API_TOKEN_TTL_DAYS = int(os.getenv("STAFF_API_TOKEN_TTL_DAYS", "90"))
# FCM HTTP v1: Firebase service-account key (file path or inline JSON).
FCM_SERVICE_ACCOUNT_FILE = os.getenv("FCM_SERVICE_ACCOUNT_FILE", "").strip()
FCM_SERVICE_ACCOUNT_JSON = os.getenv("FCM_SERVICE_ACCOUNT_JSON", "").strip()

# ── Logging (PII-safe: never log full phone/email; see security-baseline §3.2) ─
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {
        "require_debug_false": {
            "()": "django.utils.log.RequireDebugFalse",
        },
    },
    "formatters": {
        "verbose": {
            "format": "{asctime} {levelname} {name} {message}",
            "style": "{",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "verbose",
        },
    },
    "root": {
        "handlers": ["console"],
        "level": os.getenv("DJANGO_LOG_LEVEL", "INFO"),
    },
    "loggers": {
        "django": {
            "handlers": ["console"],
            "level": "INFO",
            "propagate": False,
        },
        "celery": {
            "handlers": ["console"],
            "level": "INFO",
            "propagate": False,
        },
        "hoocon": {
            "handlers": ["console"],
            "level": "DEBUG" if DEBUG else "INFO",
            "propagate": False,
        },
    },
}

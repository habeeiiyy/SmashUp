import ast
from datetime import timedelta
import importlib.util
import os
from pathlib import Path
import sys
from urllib.parse import parse_qs, unquote, urlparse

from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent

env_file = os.getenv("ENV_FILE", "").strip()
load_dotenv(Path(env_file) if env_file else (BASE_DIR / ".env"))


def _env_str(name: str, default: str = "") -> str:
    val = os.getenv(name)
    if val is None or not val.strip():
        return default
    return val.strip()


def _env_bool(name: str, default: bool = False) -> bool:
    val = os.getenv(name)
    if val is None or not val.strip():
        return default
    normalized = val.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ImproperlyConfigured(f"Invalid boolean value for {name}: {val!r}")


def _env_int(name: str, default: int) -> int:
    val = os.getenv(name)
    if val is None or not val.strip():
        return default
    try:
        return int(val.strip())
    except ValueError as exc:
        raise ImproperlyConfigured(f"Invalid integer value for {name}: {val!r}") from exc


def _env_float(name: str, default: float) -> float:
    val = os.getenv(name)
    if val is None or not val.strip():
        return default
    try:
        return float(val.strip())
    except ValueError as exc:
        raise ImproperlyConfigured(f"Invalid float value for {name}: {val!r}") from exc


def _env_list(name: str, default: list[str] | None = None) -> list[str]:
    val = os.getenv(name)
    if val is None or not val.strip():
        return list(default) if default is not None else []
    raw = val.strip()
    if raw.startswith("[") and raw.endswith("]"):
        try:
            parsed = ast.literal_eval(raw)
        except (ValueError, SyntaxError):
            parsed = None
        if isinstance(parsed, (list, tuple)):
            return [str(item).strip() for item in parsed if str(item).strip()]
    return [
        cleaned
        for item in raw.split(",")
        if (cleaned := item.strip().strip("'\""))
    ]


IS_TESTING = (
    (len(sys.argv) > 1 and sys.argv[1] == "test")
    or "pytest" in sys.modules
)

DJANGO_ENV = _env_str("DJANGO_ENV", "production").lower()
DEBUG = _env_bool("DEBUG", default=(DJANGO_ENV in {"development", "dev", "local"}))

SECRET_KEY = _env_str("SECRET_KEY")
if not SECRET_KEY:
    if DEBUG or IS_TESTING:
        SECRET_KEY = "django-insecure-local-development-only-change-me"
    else:
        raise ImproperlyConfigured(
            "SECRET_KEY environment variable must be set when DEBUG is False."
        )

ALLOWED_HOSTS = _env_list(
    "ALLOWED_HOSTS",
    default=["127.0.0.1", "localhost"] if DEBUG else [],
)

CSRF_TRUSTED_ORIGINS = _env_list("CSRF_TRUSTED_ORIGINS")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "rest_framework_simplejwt.token_blacklist",
    "django_filters",
    "corsheaders",
    "accounts",
    "companies",
    "django_celery_beat",
]

HAS_WHITENOISE = importlib.util.find_spec("whitenoise") is not None
USE_WHITENOISE = _env_bool("USE_WHITENOISE", default=HAS_WHITENOISE)
if USE_WHITENOISE and not HAS_WHITENOISE:
    raise ImproperlyConfigured(
        "USE_WHITENOISE is enabled, but the 'whitenoise' package is not installed."
    )

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    *(["whitenoise.middleware.WhiteNoiseMiddleware"] if USE_WHITENOISE else []),
    "django.contrib.sessions.middleware.SessionMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"


def _build_database_config() -> dict:
    conn_max_age = _env_int("DB_CONN_MAX_AGE", default=0 if DEBUG else 60)
    conn_health_checks = _env_bool("DB_CONN_HEALTH_CHECKS", default=True)
    ssl_mode = _env_str("DB_SSL_MODE")

    database_url = _env_str("DATABASE_URL")
    if database_url:
        parsed = urlparse(database_url)
        scheme = parsed.scheme.lower()
        if scheme in {"postgres", "postgresql"}:
            config = {
                "ENGINE": "django.db.backends.postgresql",
                "NAME": unquote(parsed.path.lstrip("/")),
                "USER": unquote(parsed.username or ""),
                "PASSWORD": unquote(parsed.password or ""),
                "HOST": parsed.hostname or "",
                "PORT": str(parsed.port or "5432"),
                "CONN_MAX_AGE": conn_max_age,
                "CONN_HEALTH_CHECKS": conn_health_checks,
            }
            url_ssl_mode = parse_qs(parsed.query).get("sslmode", [""])[0].strip()
            effective_ssl_mode = ssl_mode or url_ssl_mode
            if effective_ssl_mode:
                config["OPTIONS"] = {"sslmode": effective_ssl_mode}
            return config

        if scheme == "sqlite":
            db_path = parsed.path
            if db_path.startswith("//"):
                name = db_path[1:]
            elif db_path.startswith("/") and len(db_path) > 1:
                name = str(BASE_DIR / db_path.lstrip("/"))
            else:
                name = str(BASE_DIR / "db.sqlite3")
            return {
                "ENGINE": "django.db.backends.sqlite3",
                "NAME": name,
            }

        raise ImproperlyConfigured(f"Unsupported DATABASE_URL scheme: {scheme!r}")

    db_engine = _env_str("DB_ENGINE", "django.db.backends.postgresql")
    if db_engine == "django.db.backends.sqlite3":
        return {
            "ENGINE": db_engine,
            "NAME": _env_str("DB_NAME") or str(BASE_DIR / "db.sqlite3"),
        }

    config = {
        "ENGINE": db_engine,
        "NAME": _env_str("DB_NAME"),
        "USER": _env_str("DB_USER"),
        "PASSWORD": os.getenv("DB_PASSWORD", ""),
        "HOST": _env_str("DB_HOST", "127.0.0.1"),
        "PORT": _env_str("DB_PORT", "5432"),
        "CONN_MAX_AGE": conn_max_age,
        "CONN_HEALTH_CHECKS": conn_health_checks,
    }
    if ssl_mode:
        config["OPTIONS"] = {"sslmode": ssl_mode}
    return config


DATABASES = {
    "default": _build_database_config(),
}

CACHE_URL = _env_str("CACHE_URL") or _env_str("REDIS_URL")
if CACHE_URL.startswith(("redis://", "rediss://")):
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.redis.RedisCache",
            "LOCATION": CACHE_URL,
        }
    }
else:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": _env_str("CACHE_LOCATION", "smashup-default"),
        }
    }

AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.CommonPasswordValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.NumericPasswordValidator",
    },
]

LANGUAGE_CODE = _env_str("LANGUAGE_CODE", "en-us")
TIME_ZONE = _env_str("TIME_ZONE", "UTC")
USE_I18N = True
USE_TZ = True

STATIC_URL = _env_str("STATIC_URL", "/static/")
if not STATIC_URL.endswith("/"):
    STATIC_URL += "/"

FRONTEND_BUILD_DIR = Path(
    _env_str("FRONTEND_BUILD_DIR", str(BASE_DIR.parent / "frontend" / "build"))
)
STATICFILES_DIRS = [
    path
    for path in (
        BASE_DIR / "static",
        FRONTEND_BUILD_DIR,
    )
    if path.exists()
]
STATIC_ROOT = Path(_env_str("STATIC_ROOT", str(BASE_DIR / "staticfiles")))

MEDIA_ROOT = Path(_env_str("MEDIA_ROOT", str(BASE_DIR / "media")))
MEDIA_URL = _env_str("MEDIA_URL", "/media/")
if not MEDIA_URL.endswith("/"):
    MEDIA_URL += "/"

SERVE_MEDIA_FILES = _env_bool("SERVE_MEDIA_FILES", default=DEBUG)

STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": (
            "whitenoise.storage.CompressedStaticFilesStorage"
            if (USE_WHITENOISE and not DEBUG)
            else "django.contrib.staticfiles.storage.StaticFilesStorage"
        ),
    },
}
if USE_WHITENOISE and FRONTEND_BUILD_DIR.exists():
    WHITENOISE_ROOT = FRONTEND_BUILD_DIR

# Production HTTP, proxy, and cookie security settings
SECURE_SSL_REDIRECT = _env_bool(
    "SECURE_SSL_REDIRECT",
    default=(not DEBUG and not IS_TESTING),
)
SESSION_COOKIE_SECURE = _env_bool(
    "SESSION_COOKIE_SECURE",
    default=(not DEBUG and not IS_TESTING),
)
CSRF_COOKIE_SECURE = _env_bool(
    "CSRF_COOKIE_SECURE",
    default=(not DEBUG and not IS_TESTING),
)
SESSION_COOKIE_HTTPONLY = _env_bool("SESSION_COOKIE_HTTPONLY", default=True)
CSRF_COOKIE_HTTPONLY = _env_bool("CSRF_COOKIE_HTTPONLY", default=False)
SESSION_COOKIE_SAMESITE = _env_str("SESSION_COOKIE_SAMESITE", "Lax")
CSRF_COOKIE_SAMESITE = _env_str("CSRF_COOKIE_SAMESITE", "Lax")

SECURE_HSTS_SECONDS = _env_int(
    "SECURE_HSTS_SECONDS",
    default=31536000 if not DEBUG else 0,
)
SECURE_HSTS_INCLUDE_SUBDOMAINS = _env_bool(
    "SECURE_HSTS_INCLUDE_SUBDOMAINS",
    default=(not DEBUG and SECURE_HSTS_SECONDS > 0),
)
SECURE_HSTS_PRELOAD = _env_bool(
    "SECURE_HSTS_PRELOAD",
    default=(not DEBUG and SECURE_HSTS_SECONDS > 0),
)
SECURE_CONTENT_TYPE_NOSNIFF = _env_bool("SECURE_CONTENT_TYPE_NOSNIFF", default=True)
SECURE_REFERRER_POLICY = _env_str(
    "SECURE_REFERRER_POLICY",
    "strict-origin-when-cross-origin",
)
X_FRAME_OPTIONS = _env_str("X_FRAME_OPTIONS", "DENY")

USE_X_FORWARDED_HOST = _env_bool("USE_X_FORWARDED_HOST", default=(not DEBUG))
if _env_bool("USE_X_FORWARDED_PROTO", default=(not DEBUG)):
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

# DRF & JWT Configuration
DRF_ENABLE_BROWSABLE_API = _env_bool("DRF_ENABLE_BROWSABLE_API", default=DEBUG)
_DRF_RENDERERS = ["rest_framework.renderers.JSONRenderer"]
if DRF_ENABLE_BROWSABLE_API:
    _DRF_RENDERERS.append("rest_framework.renderers.BrowsableAPIRenderer")

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": (
        "rest_framework_simplejwt.authentication.JWTAuthentication",
        "rest_framework.authentication.SessionAuthentication",
    ),
    "DEFAULT_PERMISSION_CLASSES": (
        "rest_framework.permissions.IsAuthenticated",
    ),
    "DEFAULT_RENDERER_CLASSES": tuple(_DRF_RENDERERS),
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.PageNumberPagination",
    "PAGE_SIZE": _env_int("DRF_PAGE_SIZE", 20),
    "DEFAULT_FILTER_BACKENDS": (
        "django_filters.rest_framework.DjangoFilterBackend",
        "rest_framework.filters.SearchFilter",
        "rest_framework.filters.OrderingFilter",
    ),
    "DEFAULT_THROTTLE_CLASSES": (
        "rest_framework.throttling.AnonRateThrottle",
        "rest_framework.throttling.UserRateThrottle",
    ),
    "DEFAULT_THROTTLE_RATES": {
        "anon": _env_str("DRF_THROTTLE_ANON", "100/hour"),
        "user": _env_str("DRF_THROTTLE_USER", "1000/hour"),
    },
}

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(
        minutes=_env_int("JWT_ACCESS_TOKEN_LIFETIME_MINUTES", 60)
    ),
    "REFRESH_TOKEN_LIFETIME": timedelta(
        days=_env_int("JWT_REFRESH_TOKEN_LIFETIME_DAYS", 1)
    ),
    "ROTATE_REFRESH_TOKENS": _env_bool("JWT_ROTATE_REFRESH_TOKENS", default=False),
    "BLACKLIST_AFTER_ROTATION": _env_bool(
        "JWT_BLACKLIST_AFTER_ROTATION", default=False
    ),
    "ALGORITHM": _env_str("JWT_ALGORITHM", "HS256"),
    "SIGNING_KEY": _env_str("JWT_SIGNING_KEY") or SECRET_KEY,
}

# CORS Configuration
CORS_ALLOWED_ORIGINS = _env_list("CORS_ALLOWED_ORIGINS")
CORS_ALLOWED_ORIGIN_REGEXES = _env_list("CORS_ALLOWED_ORIGIN_REGEXES")
CORS_ALLOW_ALL_ORIGINS = _env_bool(
    "CORS_ALLOW_ALL_ORIGINS",
    default=(DEBUG and not CORS_ALLOWED_ORIGINS and not CORS_ALLOWED_ORIGIN_REGEXES),
)
CORS_ALLOW_CREDENTIALS = _env_bool("CORS_ALLOW_CREDENTIALS", default=True)

# Email Configuration
EMAIL_BACKEND = _env_str(
    "EMAIL_BACKEND",
    (
        "django.core.mail.backends.console.EmailBackend"
        if DEBUG
        else "django.core.mail.backends.smtp.EmailBackend"
    ),
)
EMAIL_HOST = _env_str("EMAIL_HOST", "localhost")
EMAIL_PORT = _env_int("EMAIL_PORT", 587)
EMAIL_HOST_USER = _env_str("EMAIL_HOST_USER")
EMAIL_HOST_PASSWORD = os.getenv("EMAIL_HOST_PASSWORD", "")
EMAIL_USE_SSL = _env_bool("EMAIL_USE_SSL", default=False)
EMAIL_USE_TLS = _env_bool("EMAIL_USE_TLS", default=(not EMAIL_USE_SSL))
DEFAULT_FROM_EMAIL = _env_str("DEFAULT_FROM_EMAIL", "noreply@smashup.local")

# Celery Configuration
CELERY_BROKER_URL = _env_str(
    "CELERY_BROKER_URL",
    "amqp://smashup:smashup@localhost:5672/smashup" if DEBUG else "",
)
CELERY_RESULT_BACKEND = _env_str("CELERY_RESULT_BACKEND", "rpc://")
CELERY_RESULT_EXPIRES = _env_int("CELERY_RESULT_EXPIRES", 3600)
CELERY_ACCEPT_CONTENT = _env_list("CELERY_ACCEPT_CONTENT", ["json"])
CELERY_TASK_SERIALIZER = _env_str("CELERY_TASK_SERIALIZER", "json")
CELERY_RESULT_SERIALIZER = _env_str("CELERY_RESULT_SERIALIZER", "json")
CELERY_TIMEZONE = _env_str("CELERY_TIMEZONE", TIME_ZONE)
CELERY_TASK_TRACK_STARTED = _env_bool("CELERY_TASK_TRACK_STARTED", True)
CELERY_TASK_SOFT_TIME_LIMIT = _env_int("CELERY_TASK_SOFT_TIME_LIMIT", 300)
CELERY_TASK_TIME_LIMIT = _env_int("CELERY_TASK_TIME_LIMIT", 360)
CELERY_TASK_ACKS_LATE = _env_bool("CELERY_TASK_ACKS_LATE", True)
CELERY_WORKER_PREFETCH_MULTIPLIER = _env_int("CELERY_WORKER_PREFETCH_MULTIPLIER", 1)
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = _env_bool(
    "CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP",
    True,
)
CELERY_BROKER_HEARTBEAT = _env_int("CELERY_BROKER_HEARTBEAT", 30)
CELERY_TASK_ALWAYS_EAGER = _env_bool("CELERY_TASK_ALWAYS_EAGER", False)

# Enrichment & Logo Resolution
LOGO_DEV_PUBLISHABLE_KEY = _env_str("LOGO_DEV_PUBLISHABLE_KEY")
BRANDFETCH_CLIENT_ID = _env_str("BRANDFETCH_CLIENT_ID")
FASTAPI_ENRICHMENT_URL = _env_str("FASTAPI_ENRICHMENT_URL")
LOGO_HTTP_TIMEOUT_SECONDS = _env_float("LOGO_HTTP_TIMEOUT_SECONDS", 5.0)
LOGO_MAX_RETRIES = _env_int("LOGO_MAX_RETRIES", 2)
LOGO_MAX_HTML_BYTES = _env_int("LOGO_MAX_HTML_BYTES", 512 * 1024)
LOGO_MAX_IMAGE_BYTES = _env_int("LOGO_MAX_IMAGE_BYTES", 2 * 1024 * 1024)

# Logging Configuration
LOG_LEVEL = _env_str("LOG_LEVEL", "DEBUG" if DEBUG else "INFO").upper()
DJANGO_LOG_LEVEL = _env_str("DJANGO_LOG_LEVEL", "INFO").upper()
CELERY_LOG_LEVEL = _env_str("CELERY_LOG_LEVEL", LOG_LEVEL).upper()

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "standard": {
            "format": "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "standard",
        },
    },
    "root": {
        "handlers": ["console"],
        "level": LOG_LEVEL,
    },
    "loggers": {
        "django": {
            "handlers": ["console"],
            "level": DJANGO_LOG_LEVEL,
            "propagate": False,
        },
        "django.request": {
            "handlers": ["console"],
            "level": "WARNING" if not DEBUG else "INFO",
            "propagate": False,
        },
        "celery": {
            "handlers": ["console"],
            "level": CELERY_LOG_LEVEL,
            "propagate": False,
        },
    },
}

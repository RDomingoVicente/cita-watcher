"""Configuración del CMS (etapa 2; docs/tareas/etapa-2-cms.md).

Principios que se aplican aquí:

- El CMS nunca habla con ICP. Lee la base y escribe solo con cita_watcher.datos.
- Rol propio `cita_cms` (migración 0013). Las tablas de Django van en el esquema `cms`
  (search_path del rol: cms, public); las del motor las mandan sus migraciones SQL.
- Datos personales: el informe de errores de Django está desactivado (sin ADMINS, sin
  correo, sin DEBUG) y los logs no llevan el cuerpo de las peticiones.
- Secretos solo por variables de entorno.
"""

from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _bool(nombre: str, por_defecto: bool) -> bool:
    valor = os.environ.get(nombre)
    if valor is None or valor == "":
        return por_defecto
    return valor.strip().lower() in ("1", "true", "si", "sí", "yes")


SECRET_KEY = os.environ["CMS_SECRET_KEY"]
DEBUG = False  # nunca: la página de error de Django enseña variables y la petición
# El CMS escucha solo en la IP del tailnet (compose); aquí, los nombres con que se le llama.
ALLOWED_HOSTS = ["127.0.0.1", "localhost", *filter(None, os.environ.get("CMS_HOSTS", "").split(","))]

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "panel",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "panel.seguridad.CabecerasSeguridad",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.auth.middleware.LoginRequiredMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "cms.urls"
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
                "panel.contexto.marco",
            ],
        },
    },
]
ASGI_APPLICATION = "cms.asgi.application"

# Misma base que el motor, con el rol cita_cms. CONN_MAX_AGE = 0: con ASGI y vistas
# síncronas, Django recomienda no reutilizar conexiones entre peticiones.
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ.get("PGDATABASE", "cita"),
        "HOST": os.environ.get("PGHOST", "db"),
        "PORT": os.environ.get("PGPORT", ""),
        "USER": os.environ.get("CMS_PGUSER", "cita_cms"),
        "PASSWORD": os.environ.get("CITA_CMS_PASSWORD", ""),
        "CONN_MAX_AGE": 0,
        "OPTIONS": {"application_name": "cita-cms"},
    }
}
DEFAULT_AUTO_FIELD = "django.db.models.AutoField"

# --- Sesión y cookies -------------------------------------------------------------------
# Siempre por https (certificado de Tailscale, como ntfy y noVNC). Solo para probar en
# local por http://127.0.0.1 se puede poner CMS_COOKIES_SEGURAS=0.
COOKIES_SEGURAS = _bool("CMS_COOKIES_SEGURAS", True)
SESSION_COOKIE_SECURE = COOKIES_SEGURAS
CSRF_COOKIE_SECURE = COOKIES_SEGURAS
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Strict"
CSRF_COOKIE_SAMESITE = "Strict"
SESSION_COOKIE_NAME = "cita_sesion"
CSRF_COOKIE_NAME = "cita_csrf"
# Caducidad: 12 h desde la última petición (se renueva con cada una) y al cerrar el
# navegador. Ajustable con CMS_SESION_HORAS.
SESSION_COOKIE_AGE = int(float(os.environ.get("CMS_SESION_HORAS", "12")) * 3600)
SESSION_SAVE_EVERY_REQUEST = True
SESSION_EXPIRE_AT_BROWSER_CLOSE = True
CSRF_TRUSTED_ORIGINS = [f"https://{h}" for h in ALLOWED_HOSTS if h]

SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
SECURE_CROSS_ORIGIN_OPENER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"

LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "panel:busquedas"
LOGOUT_REDIRECT_URL = "login"
# Un solo usuario (decisión del 29/11/2026): sin registro ni cambio de contraseña aquí.
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 8}},
]

LANGUAGE_CODE = "es-es"
TIME_ZONE = "Europe/Madrid"  # solo presentación; en la base, timestamptz (UTC)
USE_I18N = True
USE_TZ = True

# Estáticos: los sirve el propio CMS (panel.vistas.estatico), sin collectstatic.
ESTATICOS = BASE_DIR / "panel" / "estatico"

# --- Logs -------------------------------------------------------------------------------
# Sin ADMINS ni AdminEmailHandler: un error nunca sale por correo con la petición. A
# stderr, solo nivel, módulo y mensaje (las excepciones con su traza, sin variables).
ADMINS: list[tuple[str, str]] = []
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"simple": {"format": "%(asctime)s %(levelname)s %(name)s: %(message)s"}},
    "handlers": {"stderr": {"class": "logging.StreamHandler", "formatter": "simple"}},
    "root": {"handlers": ["stderr"], "level": "INFO"},
    "loggers": {
        "django": {"handlers": ["stderr"], "level": "WARNING", "propagate": False},
        # El 4xx de Django escribe la ruta con su query (filtros: nunca datos personales).
        "django.request": {"handlers": ["stderr"], "level": "ERROR", "propagate": False},
        "django.security": {"handlers": ["stderr"], "level": "WARNING", "propagate": False},
    },
}

TEST_RUNNER = "panel.tests.runner.RunnerCita"

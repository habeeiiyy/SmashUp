import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, override_settings

from config import settings as project_settings

BACKEND_DIR = Path(__file__).resolve().parent.parent


class EnvSettingsTests(SimpleTestCase):
    def _eval_settings_in_subprocess(self, env_overrides: dict[str, str]):
        env = os.environ.copy()
        for key in list(env.keys()):
            if key.startswith(
                (
                    "DJANGO_",
                    "DEBUG",
                    "SECRET_KEY",
                    "ALLOWED_HOSTS",
                    "CSRF_",
                    "CORS_",
                    "DB_",
                    "DATABASE_URL",
                    "SECURE_",
                    "SESSION_COOKIE_",
                    "USE_X_FORWARDED_",
                    "CELERY_",
                    "REDIS_URL",
                    "CACHE_URL",
                    "DRF_",
                    "JWT_",
                    "EMAIL_",
                    "STATIC_",
                    "MEDIA_",
                    "FRONTEND_BUILD_DIR",
                    "USE_WHITENOISE",
                    "SERVE_MEDIA_FILES",
                    "LOG_",
                )
            ):
                env.pop(key, None)
        env["ENV_FILE"] = str(BACKEND_DIR / ".nonexistent.env")
        env.update(env_overrides)

        script = (
            "import json, config.settings as s; "
            "print(json.dumps({"
            "'debug': s.DEBUG, "
            "'allowed_hosts': s.ALLOWED_HOSTS, "
            "'csrf_trusted_origins': s.CSRF_TRUSTED_ORIGINS, "
            "'cors_allow_all': s.CORS_ALLOW_ALL_ORIGINS, "
            "'cors_allowed': s.CORS_ALLOWED_ORIGINS, "
            "'ssl_redirect': s.SECURE_SSL_REDIRECT, "
            "'session_cookie_secure': s.SESSION_COOKIE_SECURE, "
            "'csrf_cookie_secure': s.CSRF_COOKIE_SECURE, "
            "'hsts_seconds': s.SECURE_HSTS_SECONDS, "
            "'proxy_ssl_header': getattr(s, 'SECURE_PROXY_SSL_HEADER', None), "
            "'drf_renderers': s.REST_FRAMEWORK['DEFAULT_RENDERER_CLASSES'], "
            "'db': s.DATABASES['default'], "
            "'celery_broker': s.CELERY_BROKER_URL, "
            "'celery_accept_content': s.CELERY_ACCEPT_CONTENT"
            "}))"
        )
        return subprocess.run(
            [sys.executable, "-c", script],
            cwd=str(BACKEND_DIR),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_production_defaults_require_secret_key(self):
        proc = self._eval_settings_in_subprocess({})
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("ImproperlyConfigured", proc.stderr)
        self.assertIn("SECRET_KEY", proc.stderr)

    def test_production_env_configuration(self):
        proc = self._eval_settings_in_subprocess(
            {
                "SECRET_KEY": "x" * 64,
                "ALLOWED_HOSTS": "api.smashup.io, app.smashup.io",
                "CSRF_TRUSTED_ORIGINS": "https://api.smashup.io,https://app.smashup.io",
                "CORS_ALLOWED_ORIGINS": "https://app.smashup.io",
                "DATABASE_URL": "postgres://produser:p%40ss%2Fword@db.internal:5433/smashup_prod?sslmode=require",
                "CELERY_BROKER_URL": "amqps://mq:secret@rabbit.internal:5671/smashup",
                "CELERY_ACCEPT_CONTENT": "['json']",
            }
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)

        self.assertFalse(data["debug"])
        self.assertEqual(data["celery_accept_content"], ["json"])
        self.assertEqual(data["allowed_hosts"], ["api.smashup.io", "app.smashup.io"])
        self.assertEqual(
            data["csrf_trusted_origins"],
            ["https://api.smashup.io", "https://app.smashup.io"],
        )
        self.assertFalse(data["cors_allow_all"])
        self.assertEqual(data["cors_allowed"], ["https://app.smashup.io"])
        self.assertTrue(data["ssl_redirect"])
        self.assertTrue(data["session_cookie_secure"])
        self.assertTrue(data["csrf_cookie_secure"])
        self.assertEqual(data["hsts_seconds"], 31536000)
        self.assertEqual(
            data["proxy_ssl_header"],
            ["HTTP_X_FORWARDED_PROTO", "https"],
        )
        self.assertEqual(
            data["drf_renderers"],
            ["rest_framework.renderers.JSONRenderer"],
        )
        self.assertEqual(data["db"]["ENGINE"], "django.db.backends.postgresql")
        self.assertEqual(data["db"]["NAME"], "smashup_prod")
        self.assertEqual(data["db"]["USER"], "produser")
        self.assertEqual(data["db"]["PASSWORD"], "p@ss/word")
        self.assertEqual(data["db"]["HOST"], "db.internal")
        self.assertEqual(data["db"]["PORT"], "5433")
        self.assertEqual(data["db"]["CONN_MAX_AGE"], 60)
        self.assertTrue(data["db"]["CONN_HEALTH_CHECKS"])
        self.assertEqual(data["db"]["OPTIONS"], {"sslmode": "require"})
        self.assertEqual(
            data["celery_broker"],
            "amqps://mq:secret@rabbit.internal:5671/smashup",
        )

    def test_development_env_configuration(self):
        proc = self._eval_settings_in_subprocess({"DEBUG": "True"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)

        self.assertTrue(data["debug"])
        self.assertEqual(data["allowed_hosts"], ["127.0.0.1", "localhost"])
        self.assertTrue(data["cors_allow_all"])
        self.assertFalse(data["ssl_redirect"])
        self.assertFalse(data["session_cookie_secure"])
        self.assertFalse(data["csrf_cookie_secure"])
        self.assertEqual(data["hsts_seconds"], 0)
        self.assertIn(
            "rest_framework.renderers.BrowsableAPIRenderer",
            data["drf_renderers"],
        )

    def test_env_helpers_handle_invalid_values(self):
        orig = os.environ.get("TEST_BOOL_VAL")
        try:
            os.environ["TEST_BOOL_VAL"] = "not-a-bool"
            with self.assertRaises(ImproperlyConfigured):
                project_settings._env_bool("TEST_BOOL_VAL", False)

            os.environ["TEST_INT_VAL"] = "abc"
            with self.assertRaises(ImproperlyConfigured):
                project_settings._env_int("TEST_INT_VAL", 10)
        finally:
            if orig is None:
                os.environ.pop("TEST_BOOL_VAL", None)
            else:
                os.environ["TEST_BOOL_VAL"] = orig
            os.environ.pop("TEST_INT_VAL", None)


class RoutingAndHealthTests(SimpleTestCase):
    def test_health_check_allows_unauthenticated_requests(self):
        resp = self.client.get("/api/health/")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"status": "ok"})

    def test_spa_and_built_assets_are_served(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            build_dir = Path(tmpdir)
            (build_dir / "assets").mkdir()
            (build_dir / "index.html").write_text(
                "<!doctype html><html><body>SmashUp App</body></html>",
                encoding="utf-8",
            )
            (build_dir / "favicon.svg").write_text(
                "<svg></svg>",
                encoding="utf-8",
            )
            (build_dir / "assets" / "app.js").write_text(
                "console.log('ok');",
                encoding="utf-8",
            )

            with override_settings(FRONTEND_BUILD_DIR=build_dir):
                home_resp = self.client.get("/")
                self.assertEqual(home_resp.status_code, 200)
                self.assertIn(b"SmashUp App", home_resp.content)

                spa_resp = self.client.get("/companies")
                self.assertEqual(spa_resp.status_code, 200)
                self.assertIn(b"SmashUp App", spa_resp.content)

                asset_resp = self.client.get("/assets/app.js")
                self.assertEqual(asset_resp.status_code, 200)
                asset_body = b"".join(asset_resp.streaming_content)
                self.assertEqual(asset_body, b"console.log('ok');")

                favicon_resp = self.client.get("/favicon.svg")
                self.assertEqual(favicon_resp.status_code, 200)
                favicon_body = b"".join(favicon_resp.streaming_content)
                self.assertEqual(favicon_body, b"<svg></svg>")

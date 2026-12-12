from pathlib import Path

from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.http import HttpResponse, JsonResponse
from django.urls import include, path, re_path
from django.views.static import serve
from rest_framework_simplejwt.views import (
    TokenObtainPairView,
    TokenRefreshView,
    TokenVerifyView,
)


def _frontend_build_dir() -> Path:
    frontend_dir = getattr(settings, "FRONTEND_BUILD_DIR", None)
    if frontend_dir and (Path(frontend_dir) / "index.html").exists():
        return Path(frontend_dir)
    return Path(settings.STATIC_ROOT)


def health_check(request):
    """Lightweight liveness check endpoint for production deployments."""
    return JsonResponse({"status": "ok"})


def react_app(request):
    """Serve React index.html for all non-API routes (client-side routing)."""
    build_dir = _frontend_build_dir()
    index_path = build_dir / "index.html"
    if index_path.exists():
        return HttpResponse(
            index_path.read_text(encoding="utf-8"),
            content_type="text/html",
        )
    return HttpResponse(
        "React build not found. Run npm run build in frontend/",
        status=404,
    )


def serve_frontend_asset(request, path):
    """Serve built Vite assets when Django hosts the React frontend."""
    return serve(request, path, document_root=_frontend_build_dir() / "assets")


def serve_frontend_favicon(request):
    """Serve Vite favicon.svg when Django hosts the React frontend."""
    return serve(request, "favicon.svg", document_root=_frontend_build_dir())


urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/health/", health_check, name="health-check"),
    path("api/auth/", include("accounts.urls")),
    path("api/companies/", include("companies.urls")),
    path("api/auth/token/", TokenObtainPairView.as_view(), name="token_obtain_pair"),
    path("api/auth/token/refresh/", TokenRefreshView.as_view(), name="token_refresh"),
    path("api/auth/token/verify/", TokenVerifyView.as_view(), name="token_verify"),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
elif getattr(settings, "SERVE_MEDIA_FILES", False) and not settings.MEDIA_URL.startswith(
    ("http://", "https://")
):
    media_prefix = settings.MEDIA_URL.lstrip("/")
    urlpatterns += [
        re_path(
            rf"^{media_prefix}(?P<path>.*)$",
            serve,
            {"document_root": settings.MEDIA_ROOT},
        ),
    ]

if not settings.STATIC_URL.startswith(("http://", "https://")):
    static_prefix = settings.STATIC_URL.lstrip("/")
    urlpatterns += [
        re_path(
            rf"^{static_prefix}(?P<path>.*)$",
            serve,
            {"document_root": settings.STATIC_ROOT},
        ),
    ]

urlpatterns += [
    re_path(r"^assets/(?P<path>.*)$", serve_frontend_asset),
    path("favicon.svg", serve_frontend_favicon),
    re_path(r"^(?!admin/|api/|static/|media/|assets/).*$", react_app),
]

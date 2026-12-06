from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.http import HttpResponse
from django.urls import include, path, re_path
from django.views.static import serve
from rest_framework_simplejwt.views import (
    TokenObtainPairView,
    TokenRefreshView,
    TokenVerifyView,
)


def react_app(request):
    """Serve React index.html for all non-API routes (client-side routing)."""
    build_dir = (
        settings.STATICFILES_DIRS[1]
        if len(settings.STATICFILES_DIRS) > 1
        else settings.STATIC_ROOT
    )
    index_path = build_dir / "index.html"
    if index_path.exists():
        return HttpResponse(index_path.read_text(), content_type="text/html")
    return HttpResponse(
        "React build not found. Run npm run build in frontend/",
        status=404,
    )


urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/auth/", include("accounts.urls")),
    path("api/companies/", include("companies.urls")),
    path("api/auth/token/", TokenObtainPairView.as_view(), name="token_obtain_pair"),
    path("api/auth/token/refresh/", TokenRefreshView.as_view(), name="token_refresh"),
    path("api/auth/token/verify/", TokenVerifyView.as_view(), name="token_verify"),
] + static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)

urlpatterns += [
    re_path(
        r"^static/(?P<path>.*)$",
        serve,
        {"document_root": settings.STATIC_ROOT},
    ),
    re_path(r"^(?!admin/|api/|static/|media/).*$", react_app),
]

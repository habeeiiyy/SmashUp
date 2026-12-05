from django.contrib.auth import get_user_model
from django.contrib.auth.forms import AuthenticationForm
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import RefreshToken

from .forms import RegisterationForm
from .models import Profile
from .serializers import ProfileSerializer

User = get_user_model()


def _jwt_auth_payload(user):
    refresh = RefreshToken.for_user(user)
    return {
        "access": str(refresh.access_token),
        "refresh": str(refresh),
        "user": {
            "id": user.id,
            "username": user.username,
            "email": user.email,
        },
    }


@api_view(["POST"])
@permission_classes([AllowAny])
def register_api(request):
    form = RegisterationForm(request.data)
    if form.is_valid():
        user = form.save()
        return Response(_jwt_auth_payload(user), status=status.HTTP_201_CREATED)
    errors = {field: list(field_errors) for field, field_errors in form.errors.items()}
    return Response({"errors": errors}, status=status.HTTP_400_BAD_REQUEST)


@api_view(["POST"])
@permission_classes([AllowAny])
def login_api(request):
    data = request.data.copy() if hasattr(request.data, "copy") else dict(request.data)
    identifier = (data.get("username") or data.get("email") or "").strip()

    # Allow logging in with either username or email while keeping Django's AuthenticationForm.
    if identifier and "@" in identifier:
        matched_user = User.objects.filter(email__iexact=identifier).first()
        if matched_user:
            data["username"] = matched_user.username
    elif identifier:
        data["username"] = identifier

    form = AuthenticationForm(request, data=data)
    if form.is_valid():
        user = form.get_user()
        return Response(_jwt_auth_payload(user))

    return Response(
        {"errors": {"non_field_errors": ["Invalid username or password."]}},
        status=status.HTTP_400_BAD_REQUEST,
    )


@api_view(["POST"])
@permission_classes([AllowAny])
def logout_api(request):
    refresh_token = request.data.get("refresh")
    if not refresh_token:
        return Response(
            {"detail": "Refresh token is required."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    try:
        token = RefreshToken(refresh_token)
        token.blacklist()
    except TokenError:
        return Response(
            {"detail": "Invalid or expired refresh token."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    return Response({"detail": "Logged out successfully"})


@api_view(["GET", "PUT", "PATCH"])
@permission_classes([IsAuthenticated])
def user_profile_api(request):
    profile, _ = Profile.objects.get_or_create(user=request.user)

    if request.method in ["PUT", "PATCH"]:
        serializer = ProfileSerializer(
            profile,
            data=request.data,
            partial=(request.method == "PATCH"),
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    serializer = ProfileSerializer(profile)
    return Response(serializer.data)

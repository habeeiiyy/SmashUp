from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from .forms import RegisterationForm, UpdateProfileForm
from .models import Profile


class RegistrationFormTests(TestCase):
    def test_user_can_register_without_email(self):
        form = RegisterationForm(
            data={
                "username": "user1",
                "email": "",
                "password1": "StrongPassword123!",
                "password2": "StrongPassword123!",
            }
        )
        self.assertTrue(form.is_valid())

    def test_second_user_can_register_without_email(self):
        User.objects.create_user(
            username="User1",
            password="StrongPassword123!",
        )

        form = RegisterationForm(
            data={
                "username": "User2",
                "email": "",
                "password1": "StrongPassword123!",
                "password2": "StrongPassword123!",
            }
        )

        self.assertTrue(form.is_valid(), form.errors)
        user = form.save()
        user.refresh_from_db()

        self.assertEqual(user.username, "User2")
        self.assertEqual(user.email, "")
        self.assertEqual(User.objects.filter(email="").count(), 2)


class AuthAPITests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(
            username="alice",
            email="alice@example.com",
            password="StrongPassword123!",
        )

    def test_register_api_returns_jwt_tokens(self):
        response = self.client.post(
            "/api/auth/register/",
            {
                "username": "bob",
                "email": "bob@example.com",
                "password1": "StrongPassword123!",
                "password2": "StrongPassword123!",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 201)
        self.assertIn("access", response.data)
        self.assertIn("refresh", response.data)
        self.assertEqual(response.data["user"]["username"], "bob")

    def test_login_with_username_and_email(self):
        username_resp = self.client.post(
            "/api/auth/login/",
            {"username": "alice", "password": "StrongPassword123!"},
            format="json",
        )
        self.assertEqual(username_resp.status_code, 200)
        self.assertIn("access", username_resp.data)

        email_resp = self.client.post(
            "/api/auth/login/",
            {"username": "ALICE@example.com", "password": "StrongPassword123!"},
            format="json",
        )
        self.assertEqual(email_resp.status_code, 200)
        self.assertEqual(email_resp.data["user"]["username"], "alice")

    def test_logout_blacklists_refresh_token(self):
        login_resp = self.client.post(
            "/api/auth/login/",
            {"username": "alice", "password": "StrongPassword123!"},
            format="json",
        )
        refresh_token = login_resp.data["refresh"]

        logout_resp = self.client.post(
            "/api/auth/logout/",
            {"refresh": refresh_token},
            format="json",
        )
        self.assertEqual(logout_resp.status_code, 200)

        refresh_resp = self.client.post(
            "/api/auth/token/refresh/",
            {"refresh": refresh_token},
            format="json",
        )
        self.assertEqual(refresh_resp.status_code, 401)

    def test_logout_requires_valid_refresh_token(self):
        missing_resp = self.client.post("/api/auth/logout/", {}, format="json")
        self.assertEqual(missing_resp.status_code, 400)

        invalid_resp = self.client.post(
            "/api/auth/logout/",
            {"refresh": "not-a-valid-token"},
            format="json",
        )
        self.assertEqual(invalid_resp.status_code, 400)

    def test_profile_requires_authentication(self):
        response = self.client.get("/api/auth/profile/")
        self.assertEqual(response.status_code, 401)


class ProfileUpdateTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="devuser",
            email="devuser@example.com",
            password="StrongPassword123!",
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def test_update_profile_form_fields(self):
        profile, _ = Profile.objects.get_or_create(user=self.user)
        form = UpdateProfileForm(
            data={
                "bio": "Full stack engineer",
                "position": "Tech Lead",
                "company": "Acme Corp",
            },
            instance=profile,
        )
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        profile.refresh_from_db()
        self.assertEqual(profile.bio, "Full stack engineer")
        self.assertEqual(profile.position, "Tech Lead")
        self.assertEqual(profile.company, "Acme Corp")

    def test_profile_api_patch(self):
        response = self.client.patch(
            "/api/auth/profile/",
            {
                "bio": "Loving SmashUp!",
                "position": "Backend Developer",
                "company": "Innovate Ltd",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["bio"], "Loving SmashUp!")
        self.assertEqual(response.data["position"], "Backend Developer")
        self.assertEqual(response.data["company"], "Innovate Ltd")

        self.user.profile.refresh_from_db()
        self.assertEqual(self.user.profile.bio, "Loving SmashUp!")
        self.assertEqual(self.user.profile.position, "Backend Developer")
        self.assertEqual(self.user.profile.company, "Innovate Ltd")

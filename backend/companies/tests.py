from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
import threading
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError, URLError

from celery.exceptions import Retry
from django.contrib.auth.models import User
from django.db import IntegrityError, connections, transaction
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from companies.models import Company, CompanySource, EnrichmentJob, UserCompany
from companies.services.enrichment import (
    USER_PROVIDED_SOURCE_TYPE,
    PermanentEnrichmentError,
    RetryableEnrichmentError,
    _discover_company_profile,
    _upsert_canonical_company,
    execute_enrichment_job,
)
from companies.tasks import run_company_enrichment_task
from companies.services.logo_resolver import (
    PermanentFetchError,
    TransientFetchError,
    UnsafeURLError,
    _redact_sensitive_params,
    derive_company_initials,
    resolve_logo_for_domain,
    update_company_logo,
    validate_safe_public_url,
)


def _http_404(url: str) -> HTTPError:
    return HTTPError(url=url, code=404, msg="Not Found", hdrs=None, fp=None)


@override_settings(
    LOGO_DEV_PUBLISHABLE_KEY="pk_test_dummy",
    BRANDFETCH_CLIENT_ID="",
)
class LogoResolverTests(TestCase):
    def test_1_logo_dev_successfully_returns_logo(self):
        def fake_fetch(url, **kwargs):
            if "img.logo.dev/stripe.com" in url:
                return url, "image/png", b"PNGDATA"
            raise AssertionError(f"Unexpected URL: {url}")

        with patch("companies.services.logo_resolver._http_fetch", side_effect=fake_fetch):
            result = resolve_logo_for_domain(
                company_name="Stripe",
                website="https://stripe.com",
            )

        self.assertEqual(result.logo_status, Company.LogoStatus.FOUND)
        self.assertEqual(result.logo_source, Company.LogoSource.LOGO_DEV)
        self.assertIn("https://img.logo.dev/stripe.com", result.logo_url)

    def test_2_logo_dev_missing_falls_back_to_website_metadata(self):
        html = (
            b"<html><head>"
            b'<meta property="og:image" content="/static/og-banner.png">'
            b'<link rel="apple-touch-icon" href="/assets/brand-icon.png">'
            b"</head><body>"
            b'<img class="site-logo" src="/images/company-logo.svg" alt="Acme Logo">'
            b"</body></html>"
        )

        def fake_fetch(url, *, expected_prefix, **kwargs):
            if "img.logo.dev" in url:
                raise PermanentFetchError("HTTP 404 not found")
            if url.rstrip("/") == "https://acme.com" and expected_prefix == "text/html":
                return "https://acme.com/", "text/html", html
            if url == "https://acme.com/images/company-logo.svg" and expected_prefix == "image/":
                return url, "image/svg+xml", b"<svg></svg>"
            raise PermanentFetchError(f"Unexpected fetch: {url}")

        with patch("companies.services.logo_resolver._http_fetch", side_effect=fake_fetch):
            result = resolve_logo_for_domain(
                company_name="Acme",
                website="https://acme.com",
            )

        self.assertEqual(result.logo_status, Company.LogoStatus.FOUND)
        self.assertEqual(result.logo_source, Company.LogoSource.OFFICIAL_WEBSITE)
        self.assertEqual(result.logo_url, "https://acme.com/images/company-logo.svg")

    def test_3_logo_dev_timeout_falls_back_cleanly(self):
        html = b'<html><head><link rel="apple-touch-icon" href="/apple-icon.png"></head></html>'

        def fake_fetch(url, *, expected_prefix, **kwargs):
            if "img.logo.dev" in url:
                raise TransientFetchError("Network/timeout error: timed out")
            if url.rstrip("/") == "https://slowco.com" and expected_prefix == "text/html":
                return "https://slowco.com/", "text/html", html
            if url == "https://slowco.com/apple-icon.png" and expected_prefix == "image/":
                return url, "image/png", b"ICON"
            raise PermanentFetchError(f"Not found: {url}")

        with patch("companies.services.logo_resolver._http_fetch", side_effect=fake_fetch):
            result = resolve_logo_for_domain(
                company_name="SlowCo",
                website="https://slowco.com",
            )

        self.assertEqual(result.logo_status, Company.LogoStatus.FOUND)
        self.assertEqual(result.logo_source, Company.LogoSource.OFFICIAL_WEBSITE)
        self.assertEqual(result.logo_url, "https://slowco.com/apple-icon.png")

    def test_4_official_website_metadata_resolves_relative_url(self):
        html = b'<html><head><meta property="og:image" content="../media/brand-mark.png"></head></html>'

        def fake_fetch(url, *, expected_prefix, **kwargs):
            if "img.logo.dev" in url:
                raise PermanentFetchError("HTTP 404 not found")
            if url == "https://example.org/about/" and expected_prefix == "text/html":
                return "https://example.org/about/", "text/html", html
            if url == "https://example.org/media/brand-mark.png" and expected_prefix == "image/":
                return url, "image/png", b"PNG"
            raise PermanentFetchError("Not found")

        with patch("companies.services.logo_resolver._http_fetch", side_effect=fake_fetch):
            result = resolve_logo_for_domain(
                company_name="Example",
                website="https://example.org/about/",
            )

        self.assertEqual(result.logo_status, Company.LogoStatus.FOUND)
        self.assertEqual(result.logo_source, Company.LogoSource.OFFICIAL_WEBSITE)
        self.assertEqual(result.logo_url, "https://example.org/media/brand-mark.png")

    def test_5_only_favicon_is_available(self):
        html = b"<html><head><title>Minimal Site</title></head><body>No logos</body></html>"

        def fake_fetch(url, *, expected_prefix, **kwargs):
            if "img.logo.dev" in url:
                raise PermanentFetchError("HTTP 404 not found")
            if url == "https://minimal.io/" and expected_prefix == "text/html":
                return url, "text/html", html
            if url == "https://minimal.io/favicon.ico" and expected_prefix == "image/":
                return url, "image/x-icon", b"ICO"
            raise PermanentFetchError("Not found")

        with patch("companies.services.logo_resolver._http_fetch", side_effect=fake_fetch):
            result = resolve_logo_for_domain(
                company_name="Minimal",
                website="https://minimal.io",
            )

        self.assertEqual(result.logo_status, Company.LogoStatus.FOUND)
        self.assertEqual(result.logo_source, Company.LogoSource.FAVICON)
        self.assertEqual(result.logo_url, "https://minimal.io/favicon.ico")

    def test_6_every_external_source_fails_falls_back_to_generated(self):
        def always_fail(url, **kwargs):
            raise PermanentFetchError("Unavailable")

        with patch("companies.services.logo_resolver._http_fetch", side_effect=always_fail):
            result = resolve_logo_for_domain(
                company_name="Nowhere Corp",
                website="https://nowhere.example",
            )

        self.assertEqual(result.logo_url, "")
        self.assertEqual(result.logo_source, Company.LogoSource.GENERATED)
        self.assertEqual(result.logo_status, Company.LogoStatus.NOT_FOUND)

    def test_7_company_has_no_official_website_uses_generated(self):
        result = resolve_logo_for_domain(company_name="Stealth Startup", website="", domain="")
        self.assertEqual(result.logo_url, "")
        self.assertEqual(result.logo_source, Company.LogoSource.GENERATED)
        self.assertEqual(result.logo_status, Company.LogoStatus.NOT_FOUND)

    def test_8_company_name_initials_single_and_multiple_words(self):
        self.assertEqual(derive_company_initials("Google"), "G")
        self.assertEqual(derive_company_initials("Microsoft"), "M")
        self.assertEqual(derive_company_initials("OpenAI"), "O")
        self.assertEqual(derive_company_initials("Open AI"), "OA")
        self.assertEqual(derive_company_initials("Acme Cloud Systems"), "AC")
        self.assertEqual(derive_company_initials("  "), "?")

    def test_9_previously_saved_logo_preserved_when_refresh_fails(self):
        company = Company.objects.create(
            name="Cached Co",
            normalized_name="cached co",
            website="https://cached.com",
            domain="cached.com",
            logo_url="https://cached.com/logo.png",
            logo_source=Company.LogoSource.OFFICIAL_WEBSITE,
            logo_status=Company.LogoStatus.FOUND,
        )

        with patch(
            "companies.services.logo_resolver._http_fetch",
            side_effect=TransientFetchError("Timeout during refresh"),
        ):
            result = update_company_logo(company)

        company.refresh_from_db()
        self.assertEqual(result.logo_status, Company.LogoStatus.FOUND)
        self.assertEqual(company.logo_status, Company.LogoStatus.FOUND)
        self.assertEqual(company.logo_url, "https://cached.com/logo.png")
        self.assertEqual(company.logo_source, Company.LogoSource.OFFICIAL_WEBSITE)
        self.assertIsNotNone(company.logo_last_fetched_at)

    def test_10_company_enrichment_succeeds_even_when_logo_resolver_crashes(self):
        user = User.objects.create_user(username="founder", password="StrongPassword123!")
        job = EnrichmentJob.objects.create(
            user=user,
            input_company_name="Resilient Corp",
            input_website="https://resilient.com",
        )

        with (
            patch("companies.services.enrichment.validate_safe_public_url", return_value="https://resilient.com"),
            patch(
                "companies.services.enrichment.update_company_logo",
                side_effect=RuntimeError("Logo service crashed"),
            ),
        ):
            completed_job = execute_enrichment_job(job.id)

        completed_job.refresh_from_db()
        self.assertIn(
            completed_job.status,
            [EnrichmentJob.Status.COMPLETED, EnrichmentJob.Status.COMPLETED_PARTIAL],
        )
        self.assertIsNotNone(completed_job.company)
        self.assertEqual(completed_job.company.name, "Resilient Corp")
        self.assertTrue(
            UserCompany.objects.filter(user=user, company=completed_job.company).exists()
        )

    def test_ssrf_blocks_private_and_non_http_urls(self):
        for bad_url in (
            "http://127.0.0.1/logo.png",
            "http://169.254.169.254/latest/meta-data/",
            "http://localhost:8000/logo.png",
            "file:///etc/passwd",
            "javascript:alert(1)",
        ):
            with self.assertRaises(UnsafeURLError):
                validate_safe_public_url(bad_url)

    def test_redact_sensitive_params_hides_tokens(self):
        redacted = _redact_sensitive_params(
            "https://img.logo.dev/stripe.com?token=pk_secret123&fallback=404"
        )
        self.assertNotIn("pk_secret123", redacted)
        self.assertIn("fallback=404", redacted)


class CompanyEnrichmentAPITests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="analyst", password="StrongPassword123!")
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def test_enrich_endpoint_dispatches_to_celery_and_stores_task_id(self):
        fake_async_result = MagicMock(id="celery-task-123")
        with patch(
            "companies.views.run_company_enrichment_task.delay",
            return_value=fake_async_result,
        ) as mock_delay:
            resp = self.client.post(
                "/api/companies/enrich/",
                {"company_name": "Stripe", "website": "https://stripe.com"},
                format="json",
            )

        self.assertEqual(resp.status_code, 202)
        job_id = resp.data["id"]
        mock_delay.assert_called_once_with(job_id)
        self.assertEqual(resp.data["status"], EnrichmentJob.Status.PENDING)
        self.assertEqual(resp.data["task_id"], "celery-task-123")
        self.assertIsNone(resp.data["company"])

        poll_resp = self.client.get(f"/api/companies/jobs/{job_id}/")
        self.assertEqual(poll_resp.status_code, 200)
        self.assertEqual(poll_resp.data["status"], EnrichmentJob.Status.PENDING)
        self.assertEqual(poll_resp.data["task_id"], "celery-task-123")

    def test_dispatch_failure_does_not_execute_synchronously_and_marks_job_failed(self):
        with (
            patch(
                "companies.views.run_company_enrichment_task.delay",
                side_effect=ConnectionError("RabbitMQ offline"),
            ),
            patch("companies.services.enrichment.execute_enrichment_job") as mock_execute,
        ):
            resp = self.client.post(
                "/api/companies/enrich/",
                {"company_name": "Stripe", "website": "https://stripe.com"},
                format="json",
            )

        self.assertEqual(resp.status_code, 503)
        mock_execute.assert_not_called()
        self.assertEqual(Company.objects.count(), 0)
        self.assertEqual(UserCompany.objects.count(), 0)

        job_id = resp.data["id"]
        self.assertEqual(resp.data["status"], EnrichmentJob.Status.FAILED)
        self.assertEqual(resp.data["task_id"], "")
        self.assertIn("RabbitMQ offline", resp.data["error_message"])
        self.assertIsNotNone(resp.data["completed_at"])

        job = EnrichmentJob.objects.get(pk=job_id)
        self.assertEqual(job.status, EnrichmentJob.Status.FAILED)
        self.assertIsNotNone(job.completed_at)
        self.assertIn("RabbitMQ offline", job.error_message)

        poll_resp = self.client.get(f"/api/companies/jobs/{job_id}/")
        self.assertEqual(poll_resp.status_code, 200)
        self.assertEqual(poll_resp.data["status"], EnrichmentJob.Status.FAILED)
        self.assertIn("RabbitMQ offline", poll_resp.data["error_message"])

    def test_successful_enrichment_via_celery_task_and_polling_unchanged(self):
        fake_async_result = MagicMock(id="celery-task-456")
        with patch(
            "companies.views.run_company_enrichment_task.delay",
            return_value=fake_async_result,
        ):
            resp = self.client.post(
                "/api/companies/enrich/",
                {"company_name": "Stripe", "website": "https://stripe.com"},
                format="json",
            )

        self.assertEqual(resp.status_code, 202)
        job_id = resp.data["id"]

        with (
            patch("companies.services.enrichment.validate_safe_public_url", return_value="https://stripe.com"),
            patch(
                "companies.services.logo_resolver._http_fetch",
                return_value=("https://img.logo.dev/stripe.com", "image/png", b"PNG"),
            ),
        ):
            run_company_enrichment_task.apply(args=[job_id])

        poll_resp = self.client.get(f"/api/companies/jobs/{job_id}/")
        self.assertEqual(poll_resp.status_code, 200)
        self.assertEqual(poll_resp.data["status"], EnrichmentJob.Status.COMPLETED_PARTIAL)
        self.assertEqual(poll_resp.data["company"]["name"], "Stripe")
        self.assertEqual(poll_resp.data["company"]["domain"], "stripe.com")
        self.assertEqual(poll_resp.data["company"]["logo_source"], Company.LogoSource.LOGO_DEV)
        self.assertEqual(poll_resp.data["company"]["logo_status"], Company.LogoStatus.FOUND)
        self.assertEqual(poll_resp.data["company"]["logo_initials"], "S")
        self.assertTrue(
            UserCompany.objects.filter(
                user=self.user,
                company_id=poll_resp.data["company"]["id"],
            ).exists()
        )

    def test_enrichment_reuses_canonical_company_for_multiple_users(self):
        other_user = User.objects.create_user(username="other", password="StrongPassword123!")
        existing = Company.objects.create(
            name="Stripe",
            normalized_name="stripe",
            website="https://stripe.com",
            domain="stripe.com",
            industry="Fintech",
            description="Payments infrastructure",
        )
        job = EnrichmentJob.objects.create(
            user=other_user,
            input_company_name="Stripe",
            input_website="https://stripe.com",
        )

        with (
            patch("companies.services.enrichment.validate_safe_public_url", return_value="https://stripe.com"),
            patch(
                "companies.services.logo_resolver._http_fetch",
                return_value=("https://img.logo.dev/stripe.com", "image/png", b"PNG"),
            ),
        ):
            completed_job = execute_enrichment_job(job.id)

        completed_job.refresh_from_db()
        self.assertEqual(Company.objects.filter(domain="stripe.com").count(), 1)
        self.assertEqual(completed_job.company_id, existing.id)
        existing.refresh_from_db()
        # Populated intelligence fields are preserved when fallback enrichment lacks them.
        self.assertEqual(existing.industry, "Fintech")
        self.assertEqual(existing.description, "Payments infrastructure")
        self.assertTrue(UserCompany.objects.filter(user=other_user, company=existing).exists())

    def test_enrichment_marks_failed_when_db_write_fails(self):
        job = EnrichmentJob.objects.create(
            user=self.user,
            input_company_name="BrokenWrite",
            input_website="https://brokenwrite.com",
        )
        with (
            patch("companies.services.enrichment.validate_safe_public_url", return_value="https://brokenwrite.com"),
            patch(
                "companies.services.enrichment.UserCompany.objects.get_or_create",
                side_effect=RuntimeError("Simulated DB failure"),
            ),
        ):
            failed_job = execute_enrichment_job(job.id)

        failed_job.refresh_from_db()
        self.assertEqual(failed_job.status, EnrichmentJob.Status.FAILED)
        self.assertIsNone(failed_job.company)
        self.assertFalse(Company.objects.filter(domain="brokenwrite.com").exists())


class SharedCompanyAndSavedCompanyTests(TestCase):
    def setUp(self):
        self.user_a = User.objects.create_user(username="user_a", password="StrongPassword123!")
        self.user_b = User.objects.create_user(username="user_b", password="StrongPassword123!")
        self.admin_user = User.objects.create_user(
            username="admin_user",
            password="StrongPassword123!",
            is_staff=True,
        )

        self.company_google = Company.objects.create(
            name="Google",
            normalized_name="google",
            website="https://google.com",
            domain="google.com",
            industry="Technology",
        )
        self.company_openai = Company.objects.create(
            name="OpenAI",
            normalized_name="openai",
            website="https://openai.com",
            domain="openai.com",
            industry="AI",
        )
        CompanySource.objects.create(
            company=self.company_google,
            source_url="https://google.com",
            source_type="OFFICIAL_WEBSITE",
        )

        self.anon_client = APIClient()
        self.client_a = APIClient()
        self.client_a.force_authenticate(user=self.user_a)
        self.client_b = APIClient()
        self.client_b.force_authenticate(user=self.user_b)
        self.admin_client = APIClient()
        self.admin_client.force_authenticate(user=self.admin_user)

    def test_unauthenticated_users_cannot_access_protected_endpoints(self):
        endpoints = [
            ("get", "/api/companies/"),
            ("get", "/api/companies/saved/"),
            ("get", f"/api/companies/{self.company_google.id}/"),
            ("post", f"/api/companies/{self.company_google.id}/save/"),
            ("delete", f"/api/companies/{self.company_google.id}/unsave/"),
            ("post", "/api/companies/enrich/"),
            ("get", "/api/companies/jobs/1/"),
            ("post", f"/api/companies/{self.company_google.id}/refresh-logo/"),
        ]
        for method, path in endpoints:
            resp = getattr(self.anon_client, method)(path)
            self.assertEqual(resp.status_code, 401, f"Expected 401 for {method.upper()} {path}")

    def test_authenticated_users_access_shared_directory_and_unsaved_detail(self):
        list_resp = self.client_a.get("/api/companies/")
        self.assertEqual(list_resp.status_code, 200)
        names = {item["name"] for item in list_resp.data}
        self.assertEqual(names, {"Google", "OpenAI"})

        detail_resp = self.client_b.get(f"/api/companies/{self.company_google.id}/")
        self.assertEqual(detail_resp.status_code, 200)
        self.assertEqual(detail_resp.data["name"], "Google")
        self.assertEqual(len(detail_resp.data["sources"]), 1)

    def test_save_company_prevents_duplicates_and_allows_independent_users(self):
        # User A saves Google
        save_a1 = self.client_a.post(f"/api/companies/{self.company_google.id}/save/")
        self.assertEqual(save_a1.status_code, 201)
        self.assertTrue(save_a1.data["saved"])
        self.assertTrue(save_a1.data["created"])

        # Duplicate save by User A does not create duplicate row
        save_a2 = self.client_a.post(f"/api/companies/{self.company_google.id}/save/")
        self.assertEqual(save_a2.status_code, 200)
        self.assertTrue(save_a2.data["saved"])
        self.assertFalse(save_a2.data["created"])
        self.assertEqual(
            UserCompany.objects.filter(user=self.user_a, company=self.company_google).count(),
            1,
        )

        # User B independently saves the same company
        save_b = self.client_b.post(f"/api/companies/{self.company_google.id}/save/")
        self.assertEqual(save_b.status_code, 201)
        self.assertTrue(save_b.data["created"])
        self.assertEqual(Company.objects.filter(domain="google.com").count(), 1)
        self.assertEqual(UserCompany.objects.filter(company=self.company_google).count(), 2)

    def test_saved_companies_are_strictly_isolated_per_user(self):
        UserCompany.objects.create(user=self.user_a, company=self.company_google)
        UserCompany.objects.create(user=self.user_b, company=self.company_openai)

        saved_a = self.client_a.get("/api/companies/saved/")
        self.assertEqual(saved_a.status_code, 200)
        self.assertEqual([c["name"] for c in saved_a.data], ["Google"])
        self.assertEqual(len(saved_a.data[0]["sources"]), 1)

        saved_b = self.client_b.get("/api/companies/saved/")
        self.assertEqual(saved_b.status_code, 200)
        self.assertEqual([c["name"] for c in saved_b.data], ["OpenAI"])

    def test_unsave_removes_only_current_user_link_and_preserves_company(self):
        UserCompany.objects.create(user=self.user_a, company=self.company_google)
        UserCompany.objects.create(user=self.user_b, company=self.company_google)

        unsave_a = self.client_a.delete(f"/api/companies/{self.company_google.id}/unsave/")
        self.assertEqual(unsave_a.status_code, 200)
        self.assertFalse(unsave_a.data["saved"])
        self.assertTrue(unsave_a.data["removed"])

        # Shared Company still exists, and User B's bookmark is untouched
        self.assertTrue(Company.objects.filter(pk=self.company_google.id).exists())
        self.assertFalse(UserCompany.objects.filter(user=self.user_a, company=self.company_google).exists())
        self.assertTrue(UserCompany.objects.filter(user=self.user_b, company=self.company_google).exists())

        # Graceful response when unsaving a company that is not saved
        unsave_again = self.client_a.delete(f"/api/companies/{self.company_google.id}/unsave/")
        self.assertEqual(unsave_again.status_code, 200)
        self.assertFalse(unsave_again.data["saved"])
        self.assertFalse(unsave_again.data["removed"])

    def test_user_cannot_access_another_users_enrichment_job(self):
        job_b = EnrichmentJob.objects.create(
            user=self.user_b,
            input_company_name="OpenAI",
            company=self.company_openai,
        )
        resp_a = self.client_a.get(f"/api/companies/jobs/{job_b.id}/")
        self.assertEqual(resp_a.status_code, 404)

        resp_b = self.client_b.get(f"/api/companies/jobs/{job_b.id}/")
        self.assertEqual(resp_b.status_code, 200)

    def test_nonexistent_company_returns_404(self):
        self.assertEqual(self.client_a.get("/api/companies/999999/").status_code, 404)
        self.assertEqual(self.client_a.post("/api/companies/999999/save/").status_code, 404)
        self.assertEqual(self.client_a.delete("/api/companies/999999/unsave/").status_code, 404)

    def test_refresh_logo_restricted_to_admin_users(self):
        forbidden = self.client_a.post(f"/api/companies/{self.company_google.id}/refresh-logo/")
        self.assertEqual(forbidden.status_code, 403)

        with patch(
            "companies.services.logo_resolver._http_fetch",
            return_value=("https://img.logo.dev/google.com", "image/png", b"PNG"),
        ):
            allowed = self.admin_client.post(
                f"/api/companies/{self.company_google.id}/refresh-logo/"
            )
        self.assertEqual(allowed.status_code, 200)


class WebsiteProvenanceTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="prov_user", password="StrongPassword123!")

    def test_1_and_3_company_without_website_returns_empty_and_never_guesses_dot_com(self):
        discovered = _discover_company_profile("Blue Ocean Technologies", "")
        self.assertEqual(discovered["website"], "")
        self.assertEqual(discovered["domain"], "")
        self.assertEqual(discovered["sources"], [])

        job = EnrichmentJob.objects.create(
            user=self.user,
            input_company_name="Blue Ocean Technologies",
            input_website="",
        )
        completed_job = execute_enrichment_job(job.id)
        completed_job.refresh_from_db()

        company = completed_job.company
        self.assertIsNotNone(company)
        self.assertEqual(company.website, "")
        self.assertIsNone(company.domain)
        self.assertFalse(Company.objects.filter(domain="blueoceantechnologies.com").exists())
        self.assertEqual(company.logo_source, Company.LogoSource.GENERATED)
        self.assertEqual(company.sources.count(), 0)

    def test_2_supplied_valid_website_is_normalized_correctly(self):
        with patch(
            "companies.services.enrichment.validate_safe_public_url",
            return_value="https://blueocean.io",
        ):
            discovered = _discover_company_profile(
                "Blue Ocean Technologies",
                "https://www.BlueOcean.io/about",
            )

        self.assertEqual(discovered["website"], "https://blueocean.io")
        self.assertEqual(discovered["domain"], "blueocean.io")

    def test_4_no_fabricated_official_source_is_created(self):
        job = EnrichmentJob.objects.create(
            user=self.user,
            input_company_name="Blue Ocean Technologies",
            input_website="https://www.blueocean.io/careers",
        )
        with (
            patch(
                "companies.services.enrichment.validate_safe_public_url",
                return_value="https://blueocean.io",
            ),
            patch(
                "companies.services.logo_resolver._http_fetch",
                return_value=("https://img.logo.dev/blueocean.io", "image/png", b"PNG"),
            ),
        ):
            completed_job = execute_enrichment_job(job.id)

        sources = list(completed_job.company.sources.all())
        self.assertEqual(len(sources), 1)
        self.assertEqual(sources[0].source_url, "https://blueocean.io")
        self.assertEqual(sources[0].source_type, USER_PROVIDED_SOURCE_TYPE)
        self.assertFalse(
            completed_job.company.sources.filter(source_type="OFFICIAL_WEBSITE").exists()
        )

    def test_5_existing_website_and_domain_preserved_when_incoming_values_empty(self):
        existing = Company.objects.create(
            name="Blue Ocean Technologies",
            normalized_name="blue ocean technologies",
            website="https://blueocean.io",
            domain="blueocean.io",
            industry="Software",
        )

        updated = _upsert_canonical_company(
            name="Blue Ocean Technologies",
            normalized_name="blue ocean technologies",
            website="",
            domain=None,
            profile_data={},
        )

        self.assertEqual(updated.id, existing.id)
        updated.refresh_from_db()
        self.assertEqual(updated.website, "https://blueocean.io")
        self.assertEqual(updated.domain, "blueocean.io")
        self.assertEqual(updated.industry, "Software")

    def test_6_invalid_or_unsafe_website_input_does_not_become_company_data(self):
        for bad_website in (
            "not-a-valid-url",
            "http://127.0.0.1/admin",
            "http://169.254.169.254/latest/meta-data/",
            "javascript:alert(1)",
            "file:///etc/passwd",
        ):
            job = EnrichmentJob.objects.create(
                user=self.user,
                input_company_name=f"Unsafe Test {bad_website[:10]}",
                input_website=bad_website,
            )
            completed_job = execute_enrichment_job(job.id)
            completed_job.refresh_from_db()
            company = completed_job.company
            self.assertIsNotNone(company)
            self.assertEqual(company.website, "")
            self.assertIsNone(company.domain)
            self.assertEqual(company.sources.count(), 0)


class _FakeHTTPResponse:
    def __init__(self, payload: dict, status_code: int = 200):
        self._body = json.dumps(payload).encode("utf-8")
        self.status = status_code

    def read(self) -> bytes:
        return self._body

    def getcode(self) -> int:
        return self.status

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


@override_settings(
    FASTAPI_ENRICHMENT_URL="http://fastapi.test:8001",
    LOGO_DEV_PUBLISHABLE_KEY="pk_test_dummy",
    BRANDFETCH_CLIENT_ID="",
)
class CeleryRetryAndIdempotencyTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="celery_user", password="StrongPassword123!")

    def _valid_fastapi_payload(self, name="Stripe", domain="stripe.com"):
        return {
            "name": name,
            "website": f"https://{domain}",
            "domain": domain,
            "industry": "Fintech",
            "location": "San Francisco, CA",
            "employee_count": 8000,
            "tech_stack": ["Python", "Go"],
            "hiring_status": "HIRING",
            "description": "Global payments infrastructure",
            "sources": [
                {"source_url": f"https://{domain}", "source_type": "OFFICIAL_WEBSITE"},
            ],
        }

    def test_1_temporary_fastapi_timeout_triggers_celery_retry_and_pending_state(self):
        job = EnrichmentJob.objects.create(
            user=self.user,
            input_company_name="Stripe",
            input_website="https://stripe.com",
            completed_at=timezone.now(),
        )

        with (
            patch("companies.services.enrichment.urlopen", side_effect=TimeoutError("FastAPI timed out")),
            patch.object(
                run_company_enrichment_task,
                "retry",
                side_effect=Retry("Retry scheduled"),
            ) as mock_retry,
        ):
            with self.assertRaises(Retry):
                run_company_enrichment_task.apply(args=[job.id], throw=True)

        mock_retry.assert_called_once()
        self.assertEqual(mock_retry.call_args.kwargs["countdown"], 30)
        self.assertIsInstance(mock_retry.call_args.kwargs["exc"], RetryableEnrichmentError)

        job.refresh_from_db()
        self.assertEqual(job.status, EnrichmentJob.Status.PENDING)
        self.assertEqual(job.retry_count, 1)
        self.assertIsNone(job.completed_at)
        self.assertIn("timed out", job.error_message)

    def test_2_temporary_http_503_triggers_retry(self):
        job = EnrichmentJob.objects.create(
            user=self.user,
            input_company_name="Stripe",
            input_website="https://stripe.com",
        )
        err_503 = HTTPError(
            url="http://fastapi.test:8001/enrich",
            code=503,
            msg="Service Unavailable",
            hdrs=None,
            fp=BytesIO(b"unavailable"),
        )

        with (
            patch("companies.services.enrichment.urlopen", side_effect=err_503),
            patch.object(
                run_company_enrichment_task,
                "retry",
                side_effect=Retry("Retry 503"),
            ) as mock_retry,
        ):
            with self.assertRaises(Retry):
                run_company_enrichment_task.apply(args=[job.id], throw=True)

        mock_retry.assert_called_once()
        job.refresh_from_db()
        self.assertEqual(job.status, EnrichmentJob.Status.PENDING)
        self.assertEqual(job.retry_count, 1)
        self.assertIn("503", job.error_message)

    def test_3_and_6_successful_retry_completes_job_and_records_retry_count(self):
        job = EnrichmentJob.objects.create(
            user=self.user,
            input_company_name="Stripe",
            input_website="https://stripe.com",
        )
        attempts = {"count": 0}

        def fake_urlopen(req, timeout=15):
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise URLError("Temporary connection refused")
            return _FakeHTTPResponse(self._valid_fastapi_payload())

        with (
            patch("companies.services.enrichment.urlopen", side_effect=fake_urlopen),
            patch("companies.services.enrichment.validate_safe_public_url", return_value="https://stripe.com"),
            patch(
                "companies.services.logo_resolver._http_fetch",
                return_value=("https://img.logo.dev/stripe.com", "image/png", b"PNG"),
            ),
        ):
            result = run_company_enrichment_task.apply(args=[job.id])

        self.assertEqual(attempts["count"], 2)
        self.assertEqual(result.result["status"], EnrichmentJob.Status.COMPLETED)

        job.refresh_from_db()
        self.assertEqual(job.status, EnrichmentJob.Status.COMPLETED)
        self.assertEqual(job.retry_count, 1)
        self.assertIsNotNone(job.completed_at)
        self.assertIsNone(job.error_message)
        self.assertEqual(job.company.industry, "Fintech")

    def test_4_exhausting_two_retries_marks_job_failed(self):
        job = EnrichmentJob.objects.create(
            user=self.user,
            input_company_name="Stripe",
            input_website="https://stripe.com",
        )
        attempts = {"count": 0}

        def always_502(req, timeout=15):
            attempts["count"] += 1
            raise HTTPError(
                url="http://fastapi.test:8001/enrich",
                code=502,
                msg="Bad Gateway",
                hdrs=None,
                fp=BytesIO(b"bad gateway"),
            )

        with patch("companies.services.enrichment.urlopen", side_effect=always_502):
            result = run_company_enrichment_task.apply(args=[job.id])

        # Original execution + 2 retries = 3 total attempts
        self.assertEqual(attempts["count"], 3)
        self.assertEqual(result.result["status"], EnrichmentJob.Status.FAILED)

        job.refresh_from_db()
        self.assertEqual(job.status, EnrichmentJob.Status.FAILED)
        self.assertEqual(job.retry_count, 2)
        self.assertIsNotNone(job.completed_at)
        self.assertIn("502", job.error_message)

    def test_5_permanent_errors_do_not_trigger_retries(self):
        for idx, effect in enumerate(
            [
                HTTPError("http://fastapi.test:8001/enrich", 400, "Bad Request", None, BytesIO(b"bad")),
                HTTPError("http://fastapi.test:8001/enrich", 401, "Unauthorized", None, BytesIO(b"unauth")),
                MagicMock(
                    __enter__=lambda s: MagicMock(status=200, read=lambda: b"not-json"),
                    __exit__=lambda *a: False,
                ),
            ]
        ):
            job = EnrichmentJob.objects.create(
                user=self.user,
                input_company_name=f"PermCo{idx}",
                input_website="",
            )
            calls = {"count": 0}

            def fake_urlopen(req, timeout=15, _effect=effect):
                calls["count"] += 1
                if isinstance(_effect, Exception):
                    raise _effect
                return _effect

            with (
                patch("companies.services.enrichment.urlopen", side_effect=fake_urlopen),
                patch.object(run_company_enrichment_task, "retry") as mock_retry,
            ):
                result = run_company_enrichment_task.apply(args=[job.id])

            self.assertEqual(calls["count"], 1)
            mock_retry.assert_not_called()
            self.assertEqual(result.result["status"], EnrichmentJob.Status.FAILED)

            job.refresh_from_db()
            self.assertEqual(job.status, EnrichmentJob.Status.FAILED)
            self.assertEqual(job.retry_count, 0)
            self.assertIsNotNone(job.completed_at)
            self.assertTrue(bool(job.error_message))

    def test_7_and_8_retrying_creates_no_duplicate_sources_or_user_companies(self):
        existing_company = Company.objects.create(
            name="Stripe",
            normalized_name="stripe",
            website="https://stripe.com",
            domain="stripe.com",
        )
        CompanySource.objects.create(
            company=existing_company,
            source_url="https://stripe.com",
            source_type="USER_PROVIDED",
        )
        UserCompany.objects.create(user=self.user, company=existing_company)

        job = EnrichmentJob.objects.create(
            user=self.user,
            input_company_name="Stripe",
            input_website="https://stripe.com",
        )
        attempts = {"count": 0}

        def retry_once(req, timeout=15):
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise TimeoutError("Temporary timeout")
            return _FakeHTTPResponse(self._valid_fastapi_payload())

        with (
            patch("companies.services.enrichment.urlopen", side_effect=retry_once),
            patch("companies.services.enrichment.validate_safe_public_url", return_value="https://stripe.com"),
            patch(
                "companies.services.logo_resolver._http_fetch",
                return_value=("https://img.logo.dev/stripe.com", "image/png", b"PNG"),
            ),
        ):
            run_company_enrichment_task.apply(args=[job.id])

        self.assertEqual(Company.objects.filter(domain="stripe.com").count(), 1)
        self.assertEqual(
            CompanySource.objects.filter(company=existing_company, source_url="https://stripe.com").count(),
            1,
        )
        # UserCompany has no duplicate, and source_type upgrades cleanly to OFFICIAL_WEBSITE
        self.assertEqual(
            UserCompany.objects.filter(user=self.user, company=existing_company).count(),
            1,
        )
        self.assertEqual(
            CompanySource.objects.get(company=existing_company, source_url="https://stripe.com").source_type,
            "OFFICIAL_WEBSITE",
        )

    @override_settings(FASTAPI_ENRICHMENT_URL="")
    def test_9_local_fallback_works_when_fastapi_not_configured(self):
        job = EnrichmentJob.objects.create(
            user=self.user,
            input_company_name="Notion",
            input_website="https://notion.so",
        )

        with (
            patch("companies.services.enrichment.validate_safe_public_url", return_value="https://notion.so"),
            patch(
                "companies.services.logo_resolver._http_fetch",
                return_value=("https://img.logo.dev/notion.so", "image/png", b"PNG"),
            ),
        ):
            result = run_company_enrichment_task.apply(args=[job.id])

        self.assertEqual(result.result["status"], EnrichmentJob.Status.COMPLETED_PARTIAL)
        job.refresh_from_db()
        self.assertEqual(job.company.domain, "notion.so")
        self.assertEqual(job.retry_count, 0)

    def test_10_logo_resolver_failure_does_not_fail_or_retry_enrichment(self):
        job = EnrichmentJob.objects.create(
            user=self.user,
            input_company_name="Stripe",
            input_website="https://stripe.com",
        )

        with (
            patch(
                "companies.services.enrichment.urlopen",
                return_value=_FakeHTTPResponse(self._valid_fastapi_payload()),
            ),
            patch("companies.services.enrichment.validate_safe_public_url", return_value="https://stripe.com"),
            patch(
                "companies.services.enrichment.update_company_logo",
                side_effect=RuntimeError("Logo CDN crashed"),
            ),
            patch.object(run_company_enrichment_task, "retry") as mock_retry,
        ):
            result = run_company_enrichment_task.apply(args=[job.id])

        mock_retry.assert_not_called()
        self.assertEqual(result.result["status"], EnrichmentJob.Status.COMPLETED)
        job.refresh_from_db()
        self.assertEqual(job.status, EnrichmentJob.Status.COMPLETED)
        self.assertEqual(job.retry_count, 0)

    @override_settings(FASTAPI_ENRICHMENT_URL="")
    def test_duplicate_task_execution_is_idempotent(self):
        job = EnrichmentJob.objects.create(
            user=self.user,
            input_company_name="Idempotent Co",
            input_website="https://idempotent.io",
        )

        with (
            patch("companies.services.enrichment.validate_safe_public_url", return_value="https://idempotent.io"),
            patch(
                "companies.services.logo_resolver._http_fetch",
                return_value=("https://img.logo.dev/idempotent.io", "image/png", b"PNG"),
            ),
        ):
            first = run_company_enrichment_task.apply(args=[job.id])
            second = run_company_enrichment_task.apply(args=[job.id])

        self.assertEqual(first.result["status"], EnrichmentJob.Status.COMPLETED_PARTIAL)
        self.assertEqual(second.result["status"], EnrichmentJob.Status.COMPLETED_PARTIAL)
        self.assertEqual(Company.objects.filter(domain="idempotent.io").count(), 1)
        company = Company.objects.get(domain="idempotent.io")
        self.assertEqual(
            CompanySource.objects.filter(company=company, source_url="https://idempotent.io").count(),
            1,
        )
        self.assertEqual(
            UserCompany.objects.filter(user=self.user, company=company).count(),
            1,
        )

    def test_unexpected_error_in_celery_task_marks_job_failed_not_stuck(self):
        job = EnrichmentJob.objects.create(
            user=self.user,
            input_company_name="CrashCo",
            status=EnrichmentJob.Status.RUNNING,
        )

        with (
            patch("companies.tasks.execute_enrichment_job", side_effect=RuntimeError("Unexpected crash")),
            patch.object(run_company_enrichment_task, "retry") as mock_retry,
        ):
            result = run_company_enrichment_task.apply(args=[job.id])

        mock_retry.assert_not_called()
        self.assertEqual(result.result["status"], EnrichmentJob.Status.FAILED)
        job.refresh_from_db()
        self.assertEqual(job.status, EnrichmentJob.Status.FAILED)
        self.assertIsNotNone(job.completed_at)
        self.assertIn("Unexpected crash", job.error_message)

    def test_upsert_recovers_from_integrity_error_race_and_preserves_data(self):
        existing = Company.objects.create(
            name="Race Co",
            normalized_name="race co",
            website="https://race.io",
            domain="race.io",
            industry="FinTech",
            description="Already enriched",
        )

        # Simulate stale pre-insert read returning None so Company.objects.create hits real PostgreSQL IntegrityError.
        real_select_for_update = Company.objects.select_for_update

        def stale_first_lookup(*args, **kwargs):
            qs = real_select_for_update(*args, **kwargs)
            if not getattr(stale_first_lookup, "called", False):
                stale_first_lookup.called = True
                return Company.objects.none()
            return qs

        with (
            transaction.atomic(),
            patch.object(Company.objects, "select_for_update", side_effect=stale_first_lookup),
        ):
            resolved = _upsert_canonical_company(
                name="Race Co",
                normalized_name="race co",
                website="https://race.io",
                domain="race.io",
                profile_data={},
            )

        self.assertEqual(resolved.id, existing.id)
        self.assertEqual(Company.objects.filter(domain="race.io").count(), 1)
        resolved.refresh_from_db()
        self.assertEqual(resolved.industry, "FinTech")
        self.assertEqual(resolved.description, "Already enriched")


@override_settings(
    FASTAPI_ENRICHMENT_URL="",
    LOGO_DEV_PUBLISHABLE_KEY="pk_test_dummy",
    BRANDFETCH_CLIENT_ID="",
)
class ConcurrentEnrichmentTransactionTests(TransactionTestCase):
    def test_concurrent_enrichment_creates_one_canonical_company(self):
        user_a = User.objects.create_user(username="worker_a", password="StrongPassword123!")
        user_b = User.objects.create_user(username="worker_b", password="StrongPassword123!")
        job_a = EnrichmentJob.objects.create(
            user=user_a,
            input_company_name="Concurrent Co",
            input_website="https://concurrent.com",
        )
        job_b = EnrichmentJob.objects.create(
            user=user_b,
            input_company_name="Concurrent Co",
            input_website="https://concurrent.com",
        )

        def run_job(job_id: int):
            try:
                return execute_enrichment_job(job_id)
            finally:
                connections.close_all()

        with (
            patch("companies.services.enrichment.validate_safe_public_url", return_value="https://concurrent.com"),
            patch(
                "companies.services.logo_resolver._http_fetch",
                return_value=("https://img.logo.dev/concurrent.com", "image/png", b"PNG"),
            ),
        ):
            with ThreadPoolExecutor(max_workers=2) as executor:
                fut_a = executor.submit(run_job, job_a.id)
                fut_b = executor.submit(run_job, job_b.id)
                res_a = fut_a.result()
                res_b = fut_b.result()

        self.assertEqual(res_a.status, EnrichmentJob.Status.COMPLETED_PARTIAL)
        self.assertEqual(res_b.status, EnrichmentJob.Status.COMPLETED_PARTIAL)
        self.assertEqual(Company.objects.filter(domain="concurrent.com").count(), 1)

        company = Company.objects.get(domain="concurrent.com")
        self.assertEqual(res_a.company_id, company.id)
        self.assertEqual(res_b.company_id, company.id)
        self.assertEqual(
            CompanySource.objects.filter(company=company, source_url="https://concurrent.com").count(),
            1,
        )
        self.assertEqual(UserCompany.objects.filter(company=company).count(), 2)
        self.assertTrue(UserCompany.objects.filter(user=user_a, company=company).exists())
        self.assertTrue(UserCompany.objects.filter(user=user_b, company=company).exists())

    def test_concurrent_domainless_enrichment_creates_one_canonical_company(self):
        user_a = User.objects.create_user(username="stealth_a", password="StrongPassword123!")
        user_b = User.objects.create_user(username="stealth_b", password="StrongPassword123!")
        job_a = EnrichmentJob.objects.create(
            user=user_a,
            input_company_name="Concurrent Stealth",
            input_website="",
        )
        job_b = EnrichmentJob.objects.create(
            user=user_b,
            input_company_name="Concurrent Stealth",
            input_website="",
        )

        barrier = threading.Barrier(2)

        def run_job(job_id: int):
            try:
                barrier.wait(timeout=5)
                return execute_enrichment_job(job_id)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            fut_a = executor.submit(run_job, job_a.id)
            fut_b = executor.submit(run_job, job_b.id)
            res_a = fut_a.result()
            res_b = fut_b.result()

        self.assertEqual(res_a.status, EnrichmentJob.Status.COMPLETED_PARTIAL)
        self.assertEqual(res_b.status, EnrichmentJob.Status.COMPLETED_PARTIAL)
        self.assertEqual(
            Company.objects.filter(normalized_name="concurrent stealth", domain__isnull=True).count(),
            1,
        )

        company = Company.objects.get(normalized_name="concurrent stealth", domain__isnull=True)
        self.assertIsNone(company.domain)
        self.assertEqual(company.website, "")
        self.assertEqual(res_a.company_id, company.id)
        self.assertEqual(res_b.company_id, company.id)
        self.assertEqual(UserCompany.objects.filter(company=company).count(), 2)


class DomainlessCompanyUpsertTests(TestCase):
    def test_create_company_without_domain(self):
        with transaction.atomic():
            company = _upsert_canonical_company(
                name="Stealth Alpha",
                normalized_name="stealth alpha",
                website="",
                domain=None,
                profile_data={"industry": "AI"},
            )

        self.assertIsNone(company.domain)
        self.assertEqual(company.website, "")
        self.assertEqual(company.industry, "AI")
        self.assertEqual(Company.objects.filter(normalized_name="stealth alpha").count(), 1)

    def test_reuse_existing_domainless_company_and_preserve_data(self):
        with transaction.atomic():
            first = _upsert_canonical_company(
                name="Stealth Beta",
                normalized_name="stealth beta",
                website="",
                domain=None,
                profile_data={"industry": "FinTech", "description": "Initial"},
            )
            second = _upsert_canonical_company(
                name="Stealth Beta",
                normalized_name="stealth beta",
                website="",
                domain=None,
                profile_data={"location": "London"},
            )

        self.assertEqual(first.id, second.id)
        self.assertEqual(Company.objects.filter(normalized_name="stealth beta").count(), 1)
        second.refresh_from_db()
        self.assertEqual(second.industry, "FinTech")
        self.assertEqual(second.description, "Initial")
        self.assertEqual(second.location, "London")

    def test_create_two_domainless_companies_with_different_normalized_names(self):
        with transaction.atomic():
            c1 = _upsert_canonical_company(
                name="Alpha Labs",
                normalized_name="alpha labs",
                website="",
                domain=None,
                profile_data={},
            )
            c2 = _upsert_canonical_company(
                name="Beta Labs",
                normalized_name="beta labs",
                website="",
                domain=None,
                profile_data={},
            )

        self.assertNotEqual(c1.id, c2.id)
        self.assertEqual(Company.objects.filter(domain__isnull=True).count(), 2)

    def test_db_constraint_prevents_duplicate_domainless_companies(self):
        Company.objects.create(
            name="Acme",
            normalized_name="acme",
            website="",
            domain=None,
        )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Company.objects.create(
                    name="Acme Duplicate",
                    normalized_name="acme",
                    website="",
                    domain=None,
                )

    def test_companies_with_different_domains_can_share_normalized_name(self):
        c1 = Company.objects.create(
            name="Acme",
            normalized_name="acme",
            website="https://acme.com",
            domain="acme.com",
        )
        c2 = Company.objects.create(
            name="Acme",
            normalized_name="acme",
            website="https://acme.io",
            domain="acme.io",
        )

        self.assertNotEqual(c1.id, c2.id)
        self.assertEqual(Company.objects.filter(normalized_name="acme").count(), 2)

    def test_upsert_recovers_from_integrity_error_in_domainless_branch(self):
        existing = Company.objects.create(
            name="Stealth Race",
            normalized_name="stealth race",
            website="",
            domain=None,
            industry="Robotics",
        )

        real_select_for_update = Company.objects.select_for_update

        def stale_first_lookup(*args, **kwargs):
            qs = real_select_for_update(*args, **kwargs)
            if not getattr(stale_first_lookup, "called", False):
                stale_first_lookup.called = True
                return Company.objects.none()
            return qs

        with (
            transaction.atomic(),
            patch.object(Company.objects, "select_for_update", side_effect=stale_first_lookup),
        ):
            resolved = _upsert_canonical_company(
                name="Stealth Race",
                normalized_name="stealth race",
                website="",
                domain=None,
                profile_data={"location": "Boston"},
            )

        self.assertEqual(resolved.id, existing.id)
        self.assertEqual(
            Company.objects.filter(normalized_name="stealth race", domain__isnull=True).count(),
            1,
        )
        resolved.refresh_from_db()
        self.assertEqual(resolved.industry, "Robotics")
        self.assertEqual(resolved.location, "Boston")

    def test_upsert_reraises_unrelated_integrity_error_in_domainless_branch(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                _upsert_canonical_company(
                    name=None,  # violates NOT NULL constraint on Company.name
                    normalized_name="nonexistent-stealth",
                    website="",
                    domain=None,
                    profile_data={},
                )

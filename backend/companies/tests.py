from io import StringIO
from unittest.mock import patch
from urllib.error import HTTPError

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from companies.models import Company, EnrichmentJob, UserCompany
from companies.services.enrichment import execute_enrichment_job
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

    def test_enrich_endpoint_and_polling(self):
        with (
            patch(
                "companies.views.run_company_enrichment_task.delay",
                side_effect=ConnectionError("RabbitMQ offline in test"),
            ),
            patch("companies.services.enrichment.validate_safe_public_url", return_value="https://stripe.com"),
            patch(
                "companies.services.logo_resolver._http_fetch",
                return_value=("https://img.logo.dev/stripe.com", "image/png", b"PNG"),
            ),
        ):
            resp = self.client.post(
                "/api/companies/enrich/",
                {"company_name": "Stripe", "website": "https://stripe.com"},
                format="json",
            )

        self.assertEqual(resp.status_code, 202)
        job_id = resp.data["id"]
        self.assertEqual(resp.data["company"]["name"], "Stripe")
        self.assertEqual(resp.data["company"]["logo_source"], Company.LogoSource.LOGO_DEV)
        self.assertEqual(resp.data["company"]["logo_status"], Company.LogoStatus.FOUND)
        self.assertEqual(resp.data["company"]["logo_initials"], "S")

        poll_resp = self.client.get(f"/api/companies/jobs/{job_id}/")
        self.assertEqual(poll_resp.status_code, 200)
        self.assertEqual(poll_resp.data["company"]["domain"], "stripe.com")

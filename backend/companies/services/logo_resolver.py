from dataclasses import dataclass
from html.parser import HTMLParser
import ipaddress
import logging
import re
import socket
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

from django.conf import settings
from django.utils import timezone

from companies.models import Company

logger = logging.getLogger(__name__)

DOMAIN_PATTERN = re.compile(
    r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$"
)
BLOCKED_HOSTNAMES = {"localhost", "localhost.localdomain", "metadata.google.internal"}
BLOCKED_IMAGE_KEYWORDS = (
    "banner",
    "hero",
    "promo",
    "advertisement",
    "ads",
    "pixel",
    "tracking",
    "spacer",
    "spinner",
    "loading",
    "screenshot",
    "wallpaper",
)
LOGO_POSITIVE_KEYWORDS = ("logo", "brand", "wordmark", "logomark")
USER_AGENT = "SmashUpCompanyIntelligence/1.0 (+https://github.com/habee/SmashUp)"


class UnsafeURLError(ValueError):
    """Raised when a URL fails scheme, domain, or SSRF IP validation."""


class TransientFetchError(RuntimeError):
    """Raised on timeouts or 5xx responses eligible for limited retries."""


class PermanentFetchError(RuntimeError):
    """Raised on 404, 429 rate-limit, invalid content-type, or size violations."""


@dataclass(frozen=True)
class LogoResolutionResult:
    logo_url: str
    logo_source: str
    logo_status: str
    reason: str = ""


def _log_failure(layer: str, target: str, reason: str) -> None:
    safe_target = _redact_sensitive_params(target)
    message = f"[LogoResolver:{layer}] failed for '{safe_target}': {reason}"
    logger.debug(message)
    print(message)


def _redact_sensitive_params(url: str) -> str:
    """Mask API tokens or client IDs before writing URLs to logs or console."""
    if not url or "?" not in url:
        return url
    parsed = urlparse(url)
    redacted_query = []
    for key, val in parse_qsl(parsed.query, keep_blank_values=True):
        if key.lower() in {"token", "key", "api_key", "apikey", "c", "client_id"}:
            redacted_query.append((key, "REDACTED"))
        else:
            redacted_query.append((key, val))
    return urlunparse(parsed._replace(query=urlencode(redacted_query)))


def derive_company_initials(company_name: str) -> str:
    """Derive 1-2 uppercase initials from a company name for final avatar fallback."""
    cleaned = re.sub(r"[^A-Za-z0-9\s]", " ", (company_name or "").strip())
    words = [word for word in cleaned.split() if word]
    if not words:
        return "?"
    if len(words) == 1:
        return words[0][0].upper()
    return f"{words[0][0]}{words[1][0]}".upper()


def normalize_verified_domain(website_or_domain: str) -> str:
    """Extract and validate a public hostname from a URL or bare domain."""
    raw = (website_or_domain or "").strip()
    if not raw:
        return ""
    candidate = raw if "://" in raw else f"https://{raw}"
    parsed = urlparse(candidate)
    if parsed.scheme not in {"http", "https"} or parsed.username or parsed.password:
        return ""
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if host.startswith("www."):
        host = host[4:]
    if not host or host in BLOCKED_HOSTNAMES:
        return ""
    try:
        ipaddress.ip_address(host)
        # Reject raw IP literals as official company domains.
        return ""
    except ValueError:
        pass
    if not DOMAIN_PATTERN.match(host):
        return ""
    return host


def _ensure_public_ip(ip_str: str) -> None:
    ip_obj = ipaddress.ip_address(ip_str)
    if (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_reserved
        or ip_obj.is_multicast
        or ip_obj.is_unspecified
        or not ip_obj.is_global
    ):
        raise UnsafeURLError(f"Blocked non-public IP address: {ip_str}")


def validate_safe_public_url(url: str) -> str:
    """Validate HTTP(S) URL and block SSRF targets including private DNS resolutions."""
    parsed = urlparse((url or "").strip())
    if parsed.scheme not in {"http", "https"}:
        raise UnsafeURLError(f"Unsupported URL scheme: {parsed.scheme!r}")
    if parsed.username or parsed.password:
        raise UnsafeURLError("Credentials inside URL are not allowed")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise UnsafeURLError("Missing hostname")
    if (
        host in BLOCKED_HOSTNAMES
        or host.endswith(".local")
        or host.endswith(".internal")
        or host.endswith(".localhost")
    ):
        raise UnsafeURLError(f"Blocked internal hostname: {host}")

    try:
        ipaddress.ip_address(host)
    except ValueError:
        try:
            addr_info = socket.getaddrinfo(host, parsed.port or 443, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise UnsafeURLError(f"DNS lookup failed for {host}: {exc}") from exc
        if not addr_info:
            raise UnsafeURLError(f"No DNS records for {host}")
        for entry in addr_info:
            resolved_ip = entry[4][0]
            _ensure_public_ip(resolved_ip)
    else:
        _ensure_public_ip(host)

    return parsed.geturl()


class _SafeRedirectHandler(HTTPRedirectHandler):
    """Validates every HTTP redirect location against SSRF rules before following."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        validate_safe_public_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _read_bounded_response(response, max_bytes: int) -> bytes:
    content_length = response.headers.get("Content-Length")
    if content_length:
        try:
            if int(content_length) > max_bytes:
                raise PermanentFetchError(
                    f"Response Content-Length {content_length} exceeds limit {max_bytes}"
                )
        except ValueError:
            pass
    data = response.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise PermanentFetchError(f"Response body exceeded max limit of {max_bytes} bytes")
    return data


def _http_fetch(
    url: str,
    *,
    expected_prefix: str,
    max_bytes: int,
    timeout: float | None = None,
    max_retries: int | None = None,
) -> tuple[str, str, bytes]:
    """Fetch a public URL with SSRF checks, timeouts, bounded reads, and limited retries."""
    validate_safe_public_url(url)
    timeout_val = timeout if timeout is not None else getattr(settings, "LOGO_HTTP_TIMEOUT_SECONDS", 5.0)
    retries_val = max_retries if max_retries is not None else getattr(settings, "LOGO_MAX_RETRIES", 2)

    opener = build_opener(_SafeRedirectHandler())
    last_error: Exception | None = None

    for attempt in range(retries_val):
        req = Request(url, headers={"User-Agent": USER_AGENT}, method="GET")
        try:
            with opener.open(req, timeout=timeout_val) as resp:
                status_code = getattr(resp, "status", resp.getcode())
                if status_code == 429:
                    raise PermanentFetchError("HTTP 429 rate limit exceeded")
                if status_code >= 500:
                    raise TransientFetchError(f"HTTP {status_code} server error")
                if status_code != 200:
                    raise PermanentFetchError(f"Unexpected HTTP status {status_code}")

                content_type = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                if expected_prefix == "image/":
                    if not content_type.startswith("image/"):
                        raise PermanentFetchError(f"Invalid image Content-Type: {content_type!r}")
                elif expected_prefix == "text/html":
                    if content_type not in {"text/html", "application/xhtml+xml"}:
                        raise PermanentFetchError(f"Expected HTML Content-Type, got {content_type!r}")

                body = _read_bounded_response(resp, max_bytes)
                if not body:
                    raise PermanentFetchError("Empty response body")
                final_url = resp.geturl() or url
                return final_url, content_type, body
        except HTTPError as exc:
            if exc.code == 404:
                raise PermanentFetchError("HTTP 404 not found") from exc
            if exc.code == 429:
                raise PermanentFetchError("HTTP 429 rate limit exceeded") from exc
            if exc.code >= 500:
                last_error = TransientFetchError(f"HTTP {exc.code} server error")
            else:
                raise PermanentFetchError(f"HTTP {exc.code} client error") from exc
        except (TimeoutError, socket.timeout, URLError) as exc:
            last_error = TransientFetchError(f"Network/timeout error: {exc}")

        if attempt + 1 < retries_val:
            continue

    raise last_error or TransientFetchError("Request failed after retries")


def _verify_image_url(url: str) -> str:
    max_img_bytes = getattr(settings, "LOGO_MAX_IMAGE_BYTES", 2 * 1024 * 1024)
    final_url, _, _ = _http_fetch(
        url,
        expected_prefix="image/",
        max_bytes=max_img_bytes,
    )
    return final_url


class _MetadataLogoParser(HTMLParser):
    """Extracts candidate logo and icon URLs from company HTML safely."""

    def __init__(self):
        super().__init__()
        self.candidates: list[tuple[int, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k.lower(): (v or "").strip() for k, v in attrs if k}
        tag_lower = tag.lower()

        if tag_lower == "link":
            rel = attr_map.get("rel", "").lower()
            href = attr_map.get("href", "")
            if not href:
                return
            if "apple-touch-icon" in rel:
                self.candidates.append((2, href))
            elif "icon" in rel:
                # Prefer SVG/PNG icons in metadata over plain .ico
                priority = 3 if (".svg" in href.lower() or ".png" in href.lower()) else 5
                self.candidates.append((priority, href))

        elif tag_lower == "meta":
            key = (attr_map.get("property") or attr_map.get("name") or "").lower()
            content = attr_map.get("content", "")
            if not content:
                return
            if key in {"og:image", "og:image:url", "twitter:image", "msapplication-tileimage"}:
                lowered = content.lower()
                if any(bad in lowered for bad in BLOCKED_IMAGE_KEYWORDS):
                    return
                priority = 2 if any(good in lowered for good in LOGO_POSITIVE_KEYWORDS) else 4
                self.candidates.append((priority, content))

        elif tag_lower == "img":
            src = attr_map.get("src", "")
            if not src or src.startswith("data:"):
                return
            combined = " ".join(
                [
                    src,
                    attr_map.get("alt", ""),
                    attr_map.get("class", ""),
                    attr_map.get("id", ""),
                ]
            ).lower()
            if any(bad in combined for bad in BLOCKED_IMAGE_KEYWORDS):
                return
            if any(good in combined for good in LOGO_POSITIVE_KEYWORDS):
                self.candidates.append((1, src))


def _try_logo_dev(domain: str) -> LogoResolutionResult | None:
    publishable_key = getattr(settings, "LOGO_DEV_PUBLISHABLE_KEY", "").strip()
    if not publishable_key:
        _log_failure("LOGO_DEV", domain, "LOGO_DEV_PUBLISHABLE_KEY is not configured")
        return None

    # Use fallback=404 so Logo.dev returns 404 when no real company logo exists,
    # allowing our fallback chain to check website metadata and favicons.
    url = f"https://img.logo.dev/{domain}?token={publishable_key}&fallback=404"
    try:
        _verify_image_url(url)
        return LogoResolutionResult(
            logo_url=url,
            logo_source=Company.LogoSource.LOGO_DEV,
            logo_status=Company.LogoStatus.FOUND,
        )
    except Exception as exc:
        _log_failure("LOGO_DEV", url, str(exc))
        return None


def _try_official_website_metadata(domain: str, website: str = "") -> LogoResolutionResult | None:
    target_url = (website or "").strip() or f"https://{domain}/"
    if "://" not in target_url:
        target_url = f"https://{target_url}"

    max_html_bytes = getattr(settings, "LOGO_MAX_HTML_BYTES", 512 * 1024)
    try:
        final_page_url, _, html_bytes = _http_fetch(
            target_url,
            expected_prefix="text/html",
            max_bytes=max_html_bytes,
        )
    except Exception as exc:
        _log_failure("OFFICIAL_WEBSITE", target_url, str(exc))
        return None

    parser = _MetadataLogoParser()
    try:
        parser.feed(html_bytes.decode("utf-8", errors="replace"))
        parser.close()
    except Exception as exc:
        _log_failure("OFFICIAL_WEBSITE", final_page_url, f"HTML parse failure: {exc}")
        return None

    seen: set[str] = set()
    sorted_candidates = sorted(parser.candidates, key=lambda item: item[0])
    for _, raw_candidate in sorted_candidates:
        resolved = urljoin(final_page_url, raw_candidate)
        if resolved in seen:
            continue
        seen.add(resolved)
        try:
            verified_url = _verify_image_url(resolved)
            return LogoResolutionResult(
                logo_url=verified_url,
                logo_source=Company.LogoSource.OFFICIAL_WEBSITE,
                logo_status=Company.LogoStatus.FOUND,
            )
        except Exception as exc:
            _log_failure("OFFICIAL_WEBSITE_ASSET", resolved, str(exc))

    _log_failure("OFFICIAL_WEBSITE", final_page_url, "No usable logo asset found in metadata")
    return None


def _try_favicon_fallback(domain: str, website: str = "") -> LogoResolutionResult | None:
    base = (website or "").strip() or f"https://{domain}"
    if "://" not in base:
        base = f"https://{base}"
    parsed = urlparse(base)
    direct_favicon = f"{parsed.scheme or 'https'}://{parsed.netloc or domain}/favicon.ico"
    google_favicon = f"https://www.google.com/s2/favicons?domain={domain}&sz=128"

    for candidate in (direct_favicon, google_favicon):
        try:
            verified_url = _verify_image_url(candidate)
            return LogoResolutionResult(
                logo_url=verified_url,
                logo_source=Company.LogoSource.FAVICON,
                logo_status=Company.LogoStatus.FOUND,
            )
        except Exception as exc:
            _log_failure("FAVICON", candidate, str(exc))

    return None


def _try_alternative_provider(domain: str) -> LogoResolutionResult | None:
    client_id = getattr(settings, "BRANDFETCH_CLIENT_ID", "").strip()
    if not client_id:
        _log_failure(
            "ALTERNATIVE_PROVIDER",
            domain,
            "BRANDFETCH_CLIENT_ID not configured (optional Layer 4 skipped)",
        )
        return None

    url = f"https://cdn.brandfetch.io/{domain}/w/400/h/400?c={client_id}"
    try:
        _verify_image_url(url)
        return LogoResolutionResult(
            logo_url=url,
            logo_source=Company.LogoSource.ALTERNATIVE_PROVIDER,
            logo_status=Company.LogoStatus.FOUND,
        )
    except Exception as exc:
        _log_failure("ALTERNATIVE_PROVIDER", url, str(exc))
        return None


def resolve_logo_for_domain(*, company_name: str, website: str = "", domain: str = "") -> LogoResolutionResult:
    """Resolve a company logo across Layers 1-5 without ever raising an unhandled error."""
    verified_domain = normalize_verified_domain(domain or website)
    if not verified_domain:
        _log_failure("DOMAIN_VERIFICATION", website or company_name, "No verified official domain")
        return LogoResolutionResult(
            logo_url="",
            logo_source=Company.LogoSource.GENERATED,
            logo_status=Company.LogoStatus.NOT_FOUND,
            reason="Missing or invalid official domain",
        )

    for resolver_fn in (
        lambda: _try_logo_dev(verified_domain),
        lambda: _try_official_website_metadata(verified_domain, website),
        lambda: _try_favicon_fallback(verified_domain, website),
        lambda: _try_alternative_provider(verified_domain),
    ):
        try:
            result = resolver_fn()
            if result is not None:
                return result
        except Exception as exc:
            _log_failure("UNEXPECTED", verified_domain, str(exc))

    _log_failure("ALL_PROVIDERS", verified_domain, "All external logo layers failed; using initials")
    return LogoResolutionResult(
        logo_url="",
        logo_source=Company.LogoSource.GENERATED,
        logo_status=Company.LogoStatus.NOT_FOUND,
        reason="All external providers failed",
    )


def update_company_logo(company: Company) -> LogoResolutionResult:
    """Resolve and persist company logo metadata while protecting previously valid logos."""
    now = timezone.now()
    had_valid_logo = (
        company.logo_status == Company.LogoStatus.FOUND and bool(company.logo_url)
    )

    result = resolve_logo_for_domain(
        company_name=company.name,
        website=company.website,
        domain=company.domain or "",
    )

    if result.logo_status == Company.LogoStatus.FOUND and result.logo_url:
        company.logo_url = result.logo_url
        company.logo_source = result.logo_source
        company.logo_status = Company.LogoStatus.FOUND
        company.logo_last_fetched_at = now
        company.save(
            update_fields=[
                "logo_url",
                "logo_source",
                "logo_status",
                "logo_last_fetched_at",
                "updated_at",
            ]
        )
        return result

    if had_valid_logo:
        _log_failure(
            "CACHE_PRESERVED",
            company.domain or company.name,
            "Refresh did not find a new logo; preserving existing valid logo",
        )
        company.logo_last_fetched_at = now
        company.save(update_fields=["logo_last_fetched_at", "updated_at"])
        return LogoResolutionResult(
            logo_url=company.logo_url,
            logo_source=company.logo_source,
            logo_status=Company.LogoStatus.FOUND,
            reason="Preserved existing valid logo",
        )

    company.logo_url = ""
    company.logo_source = Company.LogoSource.GENERATED
    company.logo_status = result.logo_status
    company.logo_last_fetched_at = now
    company.save(
        update_fields=[
            "logo_url",
            "logo_source",
            "logo_status",
            "logo_last_fetched_at",
            "updated_at",
        ]
    )
    return result

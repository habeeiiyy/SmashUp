import json
import logging
import re
import socket
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from companies.models import Company, CompanySource, EnrichmentJob, UserCompany
from companies.services.logo_resolver import (
    normalize_verified_domain,
    update_company_logo,
    validate_safe_public_url,
)

logger = logging.getLogger(__name__)

USER_PROVIDED_SOURCE_TYPE = "USER_PROVIDED"
UNVERIFIED_SOURCE_TYPE = "UNVERIFIED"
RETRYABLE_HTTP_STATUS_CODES = {502, 503, 504}
PERMANENT_HTTP_STATUS_CODES = {400, 401, 403, 404, 422}


class RetryableEnrichmentError(Exception):
    """Temporary error (network, timeout, 502/503/504) that Celery should retry."""


class PermanentEnrichmentError(ValueError):
    """Non-retryable error (bad input, 400/401, invalid payload) that should fail immediately."""


def normalize_company_name(name: str) -> str:
    return re.sub(r"\s+", " ", (name or "").strip().lower())


def _normalize_input_website(input_website: str) -> tuple[str, str]:
    """
    Validate and normalize an explicit user-provided website.
    Never invents or guesses a domain from the company name.
    Returns (normalized_website, normalized_domain), or ("", "") if absent/invalid.
    """
    raw = (input_website or "").strip()
    if not raw:
        return "", ""

    domain = normalize_verified_domain(raw)
    if not domain:
        logger.warning("[Enrichment] Ignoring invalid website input: %r", raw)
        return "", ""

    normalized_url = f"https://{domain}"
    try:
        validate_safe_public_url(normalized_url)
    except Exception as exc:
        logger.warning("[Enrichment] Rejected unsafe website '%s': %s", normalized_url, exc)
        return "", ""

    return normalized_url, domain


def _fetch_from_fastapi(company_name: str, website: str) -> dict | None:
    """
    Call external FastAPI AI enrichment microservice when FASTAPI_ENRICHMENT_URL is set.
    Preserves local fallback (returns None) only when FastAPI is not configured.
    """
    fastapi_url = getattr(settings, "FASTAPI_ENRICHMENT_URL", "").strip()
    if not fastapi_url:
        return None

    endpoint = f"{fastapi_url.rstrip('/')}/enrich"
    payload = json.dumps({"company_name": company_name, "website": website}).encode("utf-8")
    req = Request(
        endpoint,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urlopen(req, timeout=15) as resp:
            status_code = getattr(resp, "status", resp.getcode())
            if status_code in RETRYABLE_HTTP_STATUS_CODES:
                raise RetryableEnrichmentError(
                    f"FastAPI temporary HTTP {status_code} response."
                )
            if status_code in PERMANENT_HTTP_STATUS_CODES:
                raise PermanentEnrichmentError(
                    f"FastAPI permanent HTTP {status_code} response."
                )
            if status_code != 200:
                raise PermanentEnrichmentError(
                    f"FastAPI unexpected HTTP {status_code} response."
                )
            raw_body = resp.read().decode("utf-8")
    except HTTPError as exc:
        if exc.code in RETRYABLE_HTTP_STATUS_CODES or exc.code >= 500:
            raise RetryableEnrichmentError(
                f"FastAPI temporary HTTP {exc.code} error."
            ) from exc
        raise PermanentEnrichmentError(
            f"FastAPI permanent HTTP {exc.code} error."
        ) from exc
    except (TimeoutError, socket.timeout) as exc:
        raise RetryableEnrichmentError(f"FastAPI request timed out: {exc}") from exc
    except URLError as exc:
        raise RetryableEnrichmentError(
            f"FastAPI connection error: {exc.reason}"
        ) from exc
    except ValueError as exc:
        raise PermanentEnrichmentError(
            f"Invalid FastAPI request configuration: {exc}"
        ) from exc

    try:
        data = json.loads(raw_body)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise PermanentEnrichmentError(f"FastAPI returned invalid JSON: {exc}") from exc

    if not isinstance(data, dict) or not (data.get("name") or "").strip():
        raise PermanentEnrichmentError("FastAPI returned unusable company data.")

    return data


def _discover_company_profile(company_name: str, input_website: str = "") -> dict:
    """Discover company metadata from FastAPI or validate an explicit user-provided website."""
    remote_data = _fetch_from_fastapi(company_name, input_website)
    if remote_data is not None:
        return remote_data

    website, domain = _normalize_input_website(input_website)

    return {
        "name": company_name.strip(),
        "website": website,
        "domain": domain,
        "industry": "",
        "location": "",
        "employee_count": None,
        "tech_stack": [],
        "hiring_status": "",
        "description": "",
        "sources": (
            [{"source_url": website, "source_type": USER_PROVIDED_SOURCE_TYPE}]
            if website
            else []
        ),
    }


def _compute_missing_sections(company: Company) -> list[str]:
    missing = []
    if not company.industry:
        missing.append("industry")
    if not company.location:
        missing.append("location")
    if company.employee_count is None:
        missing.append("employee_count")
    if not company.tech_stack:
        missing.append("tech_stack")
    if not company.description:
        missing.append("description")
    return missing


def _update_existing_company(
    existing: Company,
    *,
    name: str,
    normalized_name: str,
    website: str,
    domain: str | None,
    profile_data: dict,
    now,
) -> Company:
    """Update canonical Company safely without overwriting existing values with blanks."""
    existing.name = name
    existing.normalized_name = normalized_name
    if not existing.website:
        if website:
            existing.website = website
        elif domain:
            existing.website = f"https://{domain}"
    if not existing.domain and domain:
        existing.domain = domain
    for field in ("industry", "location", "hiring_status", "description"):
        val = profile_data.get(field)
        if val:
            setattr(existing, field, val)
    if profile_data.get("employee_count") is not None:
        existing.employee_count = profile_data["employee_count"]
    if profile_data.get("tech_stack"):
        existing.tech_stack = profile_data["tech_stack"]
    existing.enriched_at = now
    existing.save()
    return existing


def _upsert_canonical_company(
    *,
    name: str,
    normalized_name: str,
    website: str,
    domain: str | None,
    profile_data: dict,
) -> Company:
    """
    Create or reuse canonical Company safely under concurrent worker execution.
    Uses row-level locking and IntegrityError savepoint recovery on unique domain.
    """
    now = timezone.now()
    if domain:
        existing = Company.objects.select_for_update().filter(domain=domain).first()
        if existing is None:
            try:
                with transaction.atomic():
                    return Company.objects.create(
                        name=name,
                        normalized_name=normalized_name,
                        website=website or f"https://{domain}",
                        domain=domain,
                        industry=profile_data.get("industry", ""),
                        location=profile_data.get("location", ""),
                        employee_count=profile_data.get("employee_count"),
                        tech_stack=profile_data.get("tech_stack") or [],
                        hiring_status=profile_data.get("hiring_status", ""),
                        description=profile_data.get("description", ""),
                        enriched_at=now,
                    )
            except IntegrityError:
                existing = Company.objects.select_for_update().get(domain=domain)
        return _update_existing_company(
            existing,
            name=name,
            normalized_name=normalized_name,
            website=website,
            domain=domain,
            profile_data=profile_data,
            now=now,
        )

    existing = (
        Company.objects.select_for_update()
        .filter(normalized_name=normalized_name)
        .order_by("id")
        .first()
    )
    if existing is None:
        try:
            with transaction.atomic():
                return Company.objects.create(
                    name=name,
                    normalized_name=normalized_name,
                    website=website,
                    domain=None,
                    industry=profile_data.get("industry", ""),
                    location=profile_data.get("location", ""),
                    employee_count=profile_data.get("employee_count"),
                    tech_stack=profile_data.get("tech_stack") or [],
                    hiring_status=profile_data.get("hiring_status", ""),
                    description=profile_data.get("description", ""),
                    enriched_at=now,
                )
        except IntegrityError:
            existing = (
                Company.objects.select_for_update()
                .filter(normalized_name=normalized_name, domain__isnull=True)
                .first()
            )
            if existing is None:
                raise

    return _update_existing_company(
        existing,
        name=name,
        normalized_name=normalized_name,
        website=website,
        domain=None,
        profile_data=profile_data,
        now=now,
    )


def _create_company_sources(company: Company, job: EnrichmentJob, sources: list) -> None:
    """Persist validated CompanySource records idempotently without duplicate rows."""
    for source in sources:
        if not isinstance(source, dict):
            continue
        raw_url = (source.get("source_url") or "").strip()
        if not raw_url or not normalize_verified_domain(raw_url):
            continue
        try:
            safe_url = validate_safe_public_url(raw_url)
        except Exception as exc:
            logger.warning("[Enrichment] Skipping unsafe source URL '%s': %s", raw_url, exc)
            continue
        source_type = (source.get("source_type") or UNVERIFIED_SOURCE_TYPE).strip() or UNVERIFIED_SOURCE_TYPE
        obj = CompanySource.objects.filter(company=company, source_url=safe_url).first()
        if obj is None:
            CompanySource.objects.create(
                company=company,
                job=job,
                source_url=safe_url,
                source_type=source_type,
            )
        elif obj.source_type != "OFFICIAL_WEBSITE" and source_type == "OFFICIAL_WEBSITE":
            obj.source_type = source_type
            obj.job = job
            obj.save(update_fields=["source_type", "job"])


def execute_enrichment_job(job_id: int) -> EnrichmentJob:
    """
    Run company enrichment pipeline for an EnrichmentJob.
    Propagates RetryableEnrichmentError so Celery can retry; records permanent failures.
    """
    job = EnrichmentJob.objects.get(pk=job_id)
    if (
        job.status in {EnrichmentJob.Status.COMPLETED, EnrichmentJob.Status.COMPLETED_PARTIAL}
        and job.company_id is not None
    ):
        logger.info("Enrichment job %s already completed; skipping duplicate execution.", job.id)
        return job
    job.status = EnrichmentJob.Status.RUNNING
    job.started_at = timezone.now()
    job.completed_at = None
    job.error_message = None
    job.save(update_fields=["status", "started_at", "completed_at", "error_message"])

    try:
        if not (job.input_company_name or "").strip():
            raise PermanentEnrichmentError("Minimum viable company name is missing.")

        profile_data = _discover_company_profile(
            job.input_company_name,
            job.input_website,
        )
        name = (profile_data.get("name") or job.input_company_name).strip()
        if not name:
            raise PermanentEnrichmentError("Minimum viable company name is missing.")

        raw_website = (profile_data.get("website") or "").strip()
        website, normalized_domain = _normalize_input_website(
            raw_website or (profile_data.get("domain") or "")
        )
        domain = normalized_domain or None
        normalized_name = normalize_company_name(name)

        with transaction.atomic():
            company = _upsert_canonical_company(
                name=name,
                normalized_name=normalized_name,
                website=website,
                domain=domain,
                profile_data=profile_data,
            )
            UserCompany.objects.get_or_create(user=job.user, company=company)
            _create_company_sources(company, job, profile_data.get("sources") or [])
            job.company = company
            job.save(update_fields=["company"])

        # Logo resolution is strictly independent: errors here must never fail the enrichment job.
        try:
            update_company_logo(company)
        except Exception as logo_exc:
            msg = f"[Enrichment] Logo resolution failed unexpectedly for '{company.name}': {logo_exc}"
            logger.exception(msg)
            print(msg)

        missing = _compute_missing_sections(company)
        job.missing_sections = missing
        job.status = (
            EnrichmentJob.Status.COMPLETED_PARTIAL
            if missing
            else EnrichmentJob.Status.COMPLETED
        )
        job.completed_at = timezone.now()
        job.save(update_fields=["missing_sections", "status", "completed_at"])
        return job

    except RetryableEnrichmentError:
        raise
    except Exception as exc:
        msg = f"[Enrichment] Job {job.id} failed permanently for '{job.input_company_name}': {exc}"
        logger.exception(msg)
        print(msg)
        job.status = EnrichmentJob.Status.FAILED
        job.error_message = str(exc)
        job.completed_at = timezone.now()
        job.save(update_fields=["status", "error_message", "completed_at"])
        return job

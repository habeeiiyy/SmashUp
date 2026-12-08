import json
import logging
import re
from urllib.error import URLError
from urllib.request import Request, urlopen

from django.conf import settings
from django.db import transaction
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
    """Optionally call external FastAPI AI enrichment microservice if configured."""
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
            if resp.status == 200:
                return json.loads(resp.read().decode("utf-8"))
    except (URLError, TimeoutError, json.JSONDecodeError) as exc:
        logger.warning("[Enrichment] FastAPI service unavailable (%s); using local fallback.", exc)
    return None


def _discover_company_profile(company_name: str, input_website: str = "") -> dict:
    """Discover company metadata from FastAPI or validate an explicit user-provided website."""
    remote_data = _fetch_from_fastapi(company_name, input_website)
    if isinstance(remote_data, dict) and remote_data.get("name"):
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


def _upsert_canonical_company(
    *,
    name: str,
    normalized_name: str,
    website: str,
    domain: str | None,
    profile_data: dict,
) -> Company:
    """Create or reuse canonical Company without overwriting populated fields with blanks."""
    now = timezone.now()
    if domain:
        existing = Company.objects.filter(domain=domain).first()
    else:
        existing = Company.objects.filter(normalized_name=normalized_name).first()

    if existing is None:
        return Company.objects.create(
            name=name,
            normalized_name=normalized_name,
            website=website or (f"https://{domain}" if domain else ""),
            domain=domain,
            industry=profile_data.get("industry", ""),
            location=profile_data.get("location", ""),
            employee_count=profile_data.get("employee_count"),
            tech_stack=profile_data.get("tech_stack") or [],
            hiring_status=profile_data.get("hiring_status", ""),
            description=profile_data.get("description", ""),
            enriched_at=now,
        )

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


def _create_company_sources(company: Company, job: EnrichmentJob, sources: list) -> None:
    """Persist validated CompanySource records without inventing URLs or verification claims."""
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
        CompanySource.objects.create(
            company=company,
            job=job,
            source_url=safe_url,
            source_type=source_type,
        )


def execute_enrichment_job(job_id: int) -> EnrichmentJob:
    """Run company enrichment pipeline for an EnrichmentJob without failing on logo errors."""
    job = EnrichmentJob.objects.get(pk=job_id)
    job.status = EnrichmentJob.Status.RUNNING
    job.started_at = timezone.now()
    job.error_message = None
    job.save(update_fields=["status", "started_at", "error_message"])

    try:
        profile_data = _discover_company_profile(
            job.input_company_name,
            job.input_website,
        )
        name = (profile_data.get("name") or job.input_company_name).strip()
        if not name:
            raise ValueError("Minimum viable company name is missing.")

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

    except Exception as exc:
        msg = f"[Enrichment] Job {job.id} failed for '{job.input_company_name}': {exc}"
        logger.exception(msg)
        print(msg)
        job.status = EnrichmentJob.Status.FAILED
        job.error_message = str(exc)
        job.completed_at = timezone.now()
        job.save(update_fields=["status", "error_message", "completed_at"])
        return job

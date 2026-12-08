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


def normalize_company_name(name: str) -> str:
    return re.sub(r"\s+", " ", (name or "").strip().lower())


def _build_default_website(company_name: str, input_website: str) -> str:
    if input_website:
        domain = normalize_verified_domain(input_website)
        if domain:
            return f"https://{domain}"
    slug = re.sub(r"[^a-z0-9]", "", (company_name or "").lower())
    if slug:
        return f"https://{slug}.com"
    return ""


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
    """Discover and validate basic company metadata from FastAPI or website input."""
    remote_data = _fetch_from_fastapi(company_name, input_website)
    if isinstance(remote_data, dict) and remote_data.get("name"):
        return remote_data

    website = _build_default_website(company_name, input_website)
    domain = normalize_verified_domain(website)
    if website:
        try:
            validate_safe_public_url(website)
        except Exception as exc:
            logger.warning("[Enrichment] Website verification warning for '%s': %s", company_name, exc)
            website = ""
            domain = ""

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
        "sources": [{"source_url": website, "source_type": "OFFICIAL_WEBSITE"}] if website else [],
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

        website = (profile_data.get("website") or "").strip()
        domain = normalize_verified_domain(profile_data.get("domain") or website) or None
        normalized_name = normalize_company_name(name)

        with transaction.atomic():
            if domain:
                company, _ = Company.objects.update_or_create(
                    domain=domain,
                    defaults={
                        "name": name,
                        "normalized_name": normalized_name,
                        "website": website or f"https://{domain}",
                        "industry": profile_data.get("industry", ""),
                        "location": profile_data.get("location", ""),
                        "employee_count": profile_data.get("employee_count"),
                        "tech_stack": profile_data.get("tech_stack") or [],
                        "hiring_status": profile_data.get("hiring_status", ""),
                        "description": profile_data.get("description", ""),
                        "enriched_at": timezone.now(),
                    },
                )
            else:
                company = Company.objects.filter(normalized_name=normalized_name).first()
                if company is None:
                    company = Company.objects.create(
                        name=name,
                        normalized_name=normalized_name,
                        website="",
                        domain=None,
                        industry=profile_data.get("industry", ""),
                        location=profile_data.get("location", ""),
                        employee_count=profile_data.get("employee_count"),
                        tech_stack=profile_data.get("tech_stack") or [],
                        hiring_status=profile_data.get("hiring_status", ""),
                        description=profile_data.get("description", ""),
                        enriched_at=timezone.now(),
                    )
                else:
                    company.name = name
                    company.enriched_at = timezone.now()
                    company.save()

            UserCompany.objects.get_or_create(user=job.user, company=company)

            for source in profile_data.get("sources") or []:
                source_url = source.get("source_url")
                if source_url:
                    CompanySource.objects.create(
                        company=company,
                        job=job,
                        source_url=source_url,
                        source_type=source.get("source_type", "OFFICIAL_WEBSITE"),
                    )

        # Logo resolution is strictly independent: errors here must never fail the enrichment job.
        try:
            update_company_logo(company)
        except Exception as logo_exc:
            msg = f"[Enrichment] Logo resolution failed unexpectedly for '{company.name}': {logo_exc}"
            logger.exception(msg)
            print(msg)

        missing = _compute_missing_sections(company)
        job.company = company
        job.missing_sections = missing
        job.status = (
            EnrichmentJob.Status.COMPLETED_PARTIAL
            if missing
            else EnrichmentJob.Status.COMPLETED
        )
        job.completed_at = timezone.now()
        job.save(update_fields=["company", "missing_sections", "status", "completed_at"])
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

import logging

from celery import shared_task

from companies.services.enrichment import execute_enrichment_job

logger = logging.getLogger(__name__)


@shared_task(
    bind=True,
    max_retries=2,
    default_retry_delay=30,
    acks_late=True,
)
def run_company_enrichment_task(self, enrichment_job_id: int):
    logger.info("Running enrichment task for job_id=%s", enrichment_job_id)
    job = execute_enrichment_job(enrichment_job_id)
    return {
        "job_id": job.id,
        "status": job.status,
        "company_id": job.company_id,
    }

import logging

from celery import shared_task
from celery.exceptions import MaxRetriesExceededError
from django.utils import timezone

from companies.models import EnrichmentJob
from companies.services.enrichment import (
    RetryableEnrichmentError,
    execute_enrichment_job,
)

logger = logging.getLogger(__name__)


def _mark_job_pending_for_retry(job_id: int, *, retry_count: int, error_message: str) -> None:
    EnrichmentJob.objects.filter(pk=job_id).update(
        status=EnrichmentJob.Status.PENDING,
        retry_count=retry_count,
        completed_at=None,
        error_message=error_message,
    )


def _mark_job_failed(job_id: int, *, retry_count: int, error_message: str) -> None:
    EnrichmentJob.objects.filter(pk=job_id).update(
        status=EnrichmentJob.Status.FAILED,
        retry_count=retry_count,
        completed_at=timezone.now(),
        error_message=error_message,
    )


@shared_task(
    bind=True,
    max_retries=2,
    default_retry_delay=30,
    acks_late=True,
)
def run_company_enrichment_task(self, enrichment_job_id: int):
    current_retries = getattr(self.request, "retries", 0) or 0
    logger.info(
        "Running enrichment task for job_id=%s (attempt %s/%s)",
        enrichment_job_id,
        current_retries + 1,
        self.max_retries + 1,
    )

    try:
        job = execute_enrichment_job(enrichment_job_id)
        return {
            "job_id": job.id,
            "status": job.status,
            "company_id": job.company_id,
            "retry_count": job.retry_count,
        }
    except RetryableEnrichmentError as exc:
        if current_retries >= self.max_retries:
            logger.error(
                "Enrichment job %s exhausted all %s retries and failed: %s",
                enrichment_job_id,
                self.max_retries,
                exc,
            )
            _mark_job_failed(
                enrichment_job_id,
                retry_count=current_retries,
                error_message=str(exc),
            )
            return {
                "job_id": enrichment_job_id,
                "status": EnrichmentJob.Status.FAILED,
                "error_message": str(exc),
                "retry_count": current_retries,
            }

        next_retry = current_retries + 1
        _mark_job_pending_for_retry(
            enrichment_job_id,
            retry_count=next_retry,
            error_message=str(exc),
        )
        logger.warning(
            "Enrichment job %s failed with retryable error (%s). Scheduling retry %s/%s in 30s.",
            enrichment_job_id,
            exc,
            next_retry,
            self.max_retries,
        )
        try:
            raise self.retry(exc=exc, countdown=30)
        except MaxRetriesExceededError:
            _mark_job_failed(
                enrichment_job_id,
                retry_count=current_retries,
                error_message=str(exc),
            )
            return {
                "job_id": enrichment_job_id,
                "status": EnrichmentJob.Status.FAILED,
                "error_message": str(exc),
                "retry_count": current_retries,
            }
    except Exception as exc:
        logger.exception(
            "Enrichment job %s failed with unexpected unrecoverable error: %s",
            enrichment_job_id,
            exc,
        )
        _mark_job_failed(
            enrichment_job_id,
            retry_count=current_retries,
            error_message=str(exc),
        )
        return {
            "job_id": enrichment_job_id,
            "status": EnrichmentJob.Status.FAILED,
            "error_message": str(exc),
            "retry_count": current_retries,
        }

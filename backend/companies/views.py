import logging

from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from companies.models import Company, EnrichmentJob
from companies.serializers import (
    CompanySerializer,
    EnrichmentJobSerializer,
    EnrichmentRequestSerializer,
)
from companies.services.enrichment import execute_enrichment_job
from companies.services.logo_resolver import update_company_logo
from companies.tasks import run_company_enrichment_task

logger = logging.getLogger(__name__)


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def enrich_company_api(request):
    serializer = EnrichmentRequestSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)

    job = EnrichmentJob.objects.create(
        user=request.user,
        input_company_name=serializer.validated_data["company_name"].strip(),
        input_website=serializer.validated_data.get("website", "").strip(),
        status=EnrichmentJob.Status.PENDING,
    )

    try:
        async_result = run_company_enrichment_task.delay(job.id)
        job.task_id = str(getattr(async_result, "id", "") or "")
        job.save(update_fields=["task_id"])
    except Exception as exc:
        logger.warning(
            "[EnrichmentAPI] Celery broker unavailable (%s); running job %s synchronously.",
            exc,
            job.id,
        )
        print(f"[EnrichmentAPI] Celery broker unavailable ({exc}); running job {job.id} inline.")
        job = execute_enrichment_job(job.id)

    return Response(EnrichmentJobSerializer(job).data, status=status.HTTP_202_ACCEPTED)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def enrichment_job_detail_api(request, job_id: int):
    job = get_object_or_404(EnrichmentJob, pk=job_id, user=request.user)
    return Response(EnrichmentJobSerializer(job).data)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def company_list_api(request):
    companies = Company.objects.filter(
        saved_by_users__user=request.user
    ).prefetch_related("sources").distinct()
    return Response(CompanySerializer(companies, many=True).data)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def company_detail_api(request, company_id: int):
    company = get_object_or_404(Company.objects.filter(
        saved_by_users__user=request.user
    ).prefetch_related("sources"),pk=company_id)
    return Response(CompanySerializer(company).data)


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def refresh_company_logo_api(request, company_id: int):
    company = get_object_or_404(Company, pk=company_id)
    update_company_logo(company)
    company.refresh_from_db()
    return Response(CompanySerializer(company).data)

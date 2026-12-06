from rest_framework import serializers

from companies.models import Company, CompanySource, EnrichmentJob
from companies.services.logo_resolver import derive_company_initials


class CompanySourceSerializer(serializers.ModelSerializer):
    class Meta:
        model = CompanySource
        fields = ["id", "source_url", "source_type", "retrieved_at"]


class CompanySerializer(serializers.ModelSerializer):
    logo_initials = serializers.SerializerMethodField()
    sources = CompanySourceSerializer(many=True, read_only=True)

    class Meta:
        model = Company
        fields = [
            "id",
            "name",
            "normalized_name",
            "website",
            "domain",
            "industry",
            "location",
            "employee_count",
            "tech_stack",
            "hiring_status",
            "description",
            "logo_url",
            "logo_source",
            "logo_status",
            "logo_last_fetched_at",
            "logo_initials",
            "sources",
            "enriched_at",
            "created_at",
            "updated_at",
        ]

    def get_logo_initials(self, obj: Company) -> str:
        return derive_company_initials(obj.name)


class EnrichmentRequestSerializer(serializers.Serializer):
    company_name = serializers.CharField(max_length=255, required=True, allow_blank=False)
    website = serializers.URLField(max_length=500, required=False, allow_blank=True, default="")


class EnrichmentJobSerializer(serializers.ModelSerializer):
    company = CompanySerializer(read_only=True)

    class Meta:
        model = EnrichmentJob
        fields = [
            "id",
            "status",
            "input_company_name",
            "input_website",
            "task_id",
            "error_message",
            "missing_sections",
            "retry_count",
            "company",
            "created_at",
            "started_at",
            "completed_at",
        ]

from django.conf import settings
from django.db import models
from django.db.models import Q


class Company(models.Model):
    """Stores enriched company intelligence and independent logo resolution metadata."""

    class LogoSource(models.TextChoices):
        LOGO_DEV = "LOGO_DEV", "Logo.dev"
        OFFICIAL_WEBSITE = "OFFICIAL_WEBSITE", "Official Website"
        FAVICON = "FAVICON", "Favicon"
        ALTERNATIVE_PROVIDER = "ALTERNATIVE_PROVIDER", "Alternative Provider"
        GENERATED = "GENERATED", "Generated Initials"

    class LogoStatus(models.TextChoices):
        FOUND = "FOUND", "Found"
        NOT_FOUND = "NOT_FOUND", "Not Found"
        FAILED = "FAILED", "Failed"

    name = models.CharField(max_length=255)
    normalized_name = models.CharField(max_length=255, db_index=True)
    website = models.URLField(max_length=500, blank=True, default="")
    domain = models.CharField(max_length=255, unique=True, null=True, blank=True)
    industry = models.CharField(max_length=255, blank=True, default="")
    location = models.CharField(max_length=255, blank=True, default="")
    employee_count = models.PositiveIntegerField(null=True, blank=True)
    tech_stack = models.JSONField(default=list, blank=True)
    hiring_status = models.CharField(max_length=64, blank=True, default="")
    description = models.TextField(blank=True, default="")

    logo_url = models.URLField(max_length=500, blank=True, default="")
    logo_source = models.CharField(
        max_length=32,
        choices=LogoSource.choices,
        blank=True,
        default="",
    )
    logo_status = models.CharField(
        max_length=16,
        choices=LogoStatus.choices,
        default=LogoStatus.NOT_FOUND,
    )
    logo_last_fetched_at = models.DateTimeField(null=True, blank=True)

    enriched_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["normalized_name"],
                condition=Q(domain__isnull=True),
                name="unique_domainless_normalized_name",
            )
        ]

    def __str__(self):
        return self.name


class EnrichmentJob(models.Model):
    """Tracks asynchronous company research and enrichment executions."""

    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending"
        RUNNING = "RUNNING", "Running"
        COMPLETED = "COMPLETED", "Completed"
        COMPLETED_PARTIAL = "COMPLETED_PARTIAL", "Completed Partial"
        FAILED = "FAILED", "Failed"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="enrichment_jobs",
    )
    company = models.ForeignKey(
        Company,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="enrichment_jobs",
    )
    status = models.CharField(
        max_length=32,
        choices=Status.choices,
        default=Status.PENDING,
    )
    input_company_name = models.CharField(max_length=255)
    input_website = models.URLField(max_length=500, blank=True, default="")
    task_id = models.CharField(max_length=255, blank=True, default="")
    error_message = models.TextField(null=True, blank=True)
    missing_sections = models.JSONField(default=list, blank=True)
    retry_count = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    timeout_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.input_company_name} ({self.status})"


class CompanySource(models.Model):
    """Stores verified source evidence discovered during enrichment."""

    company = models.ForeignKey(
        Company,
        on_delete=models.CASCADE,
        related_name="sources",
    )
    job = models.ForeignKey(
        EnrichmentJob,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="sources",
    )
    source_url = models.URLField(max_length=500)
    source_type = models.CharField(max_length=64)
    retrieved_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-retrieved_at"]

    def __str__(self):
        return f"{self.company.name} - {self.source_type}"


class UserCompany(models.Model):
    """Bookmarks linking users to saved companies."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="saved_companies",
    )
    company = models.ForeignKey(
        Company,
        on_delete=models.CASCADE,
        related_name="saved_by_users",
    )
    saved_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "company"],
                name="unique_user_company",
            )
        ]

    def __str__(self):
        return f"{self.user_id} -> {self.company_id}"

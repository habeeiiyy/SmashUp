from django.contrib import admin

from .models import Company, CompanySource, EnrichmentJob, UserCompany

admin.site.register(Company)
admin.site.register(EnrichmentJob)
admin.site.register(CompanySource)
admin.site.register(UserCompany)

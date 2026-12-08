from django.urls import path

from . import views

urlpatterns = [
    path("", views.company_list_api, name="company-list"),
    path("saved/", views.saved_companies_api, name="company-saved-list"),
    path("enrich/", views.enrich_company_api, name="company-enrich"),
    path("jobs/<int:job_id>/", views.enrichment_job_detail_api, name="enrichment-job-detail"),
    path("<int:company_id>/", views.company_detail_api, name="company-detail"),
    path("<int:company_id>/save/", views.save_company_api, name="company-save"),
    path("<int:company_id>/unsave/", views.unsave_company_api, name="company-unsave"),
    path("<int:company_id>/refresh-logo/", views.refresh_company_logo_api, name="company-refresh-logo"),
]

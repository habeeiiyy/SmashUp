import logging

from celery import shared_task

logger = logging.getLogger(__name__)


@shared_task(
    bind=True,
    max_retries=3,
    default_retry_delay=60,
    acks_late=True,
)
def notify_project_created(self, project_id):
    from projects.models import Project

    try:
        project = Project.objects.select_related("owner").get(id=project_id)
    except Project.DoesNotExist:
        logger.warning(
            "notify_project_created: project %s does not exist, skipping.", project_id
        )
        return {"skipped": "project_not_found", "project_id": project_id}

    logger.info(
        "notify_project_created: project '%s' (code %s) created by %s",
        project.name,
        project.code,
        project.owner.username,
    )

    return {
        "status": "notified",
        "project_id": project.id,
        "project_code": project.code,
        "owner": project.owner.username,
    }

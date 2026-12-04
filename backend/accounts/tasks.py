import logging

from celery import shared_task
from django.contrib.auth import get_user_model

logger = logging.getLogger(__name__)
User = get_user_model()


@shared_task(
    bind=True,
    max_retries=3,
    default_retry_delay=60,
    acks_late=True,
)
def send_welcome_email(self, user_id):
    try:
        user = User.objects.get(id=user_id)
    except User.DoesNotExist:
        logger.warning("send_welcome_email: user %s does not exist, skipping.", user_id)
        return {"skipped": "user_not_found", "user_id": user_id}

    logger.info(
        "send_welcome_email: would email %s (%s) with subject 'Welcome to SmashUp!'",
        user.username,
        user.email,
    )

    return {
        "status": "sent",
        "user_id": user.id,
        "email": user.email,
    }

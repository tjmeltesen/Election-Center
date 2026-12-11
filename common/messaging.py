"""Email and SMS gateway messaging helpers."""

import logging

from django.conf import settings
from django.core.mail import send_mail

from common.validators import CARRIER_DOMAINS

logger = logging.getLogger(__name__)


def send_email_safe(to: str, subject: str, body: str) -> bool:
    """Send email via Django mail backend; never raise to caller."""
    try:
        sender = getattr(settings, "EMAIL_HOST_USER", "") or "noreply@elections.local"
        send_mail(subject, body, sender, [to], fail_silently=False)
        return True
    except Exception:
        logger.error("Email delivery failed", exc_info=False)
        return False


def send_sms_safe(phone: str, carrier: str, subject: str, body: str) -> bool:
    """Send SMS via carrier email gateway; never raise to caller."""
    domain = CARRIER_DOMAINS.get(carrier)
    if not domain or not phone:
        return False
    return send_email_safe(f"{phone}{domain}", subject, body)

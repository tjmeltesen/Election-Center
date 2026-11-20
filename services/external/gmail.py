"""Email delivery with credential-safe diagnostics."""

from services.logger import get_logger
from .messaging.components.base import Email
from .messaging.emailService import EmailService

logger = get_logger("services.gmail")


class GmailService(EmailService):
    def send_email(self, email: Email) -> None:
        try:
            super().send_email(email)
            logger.log_delivery_event("Gmail", email.to, "SENT")
        except Exception as error:
            error_type = type(error).__name__
            logger.error("Email sending failed error_type=%s", error_type, private=True)
            logger.log_delivery_event("Gmail", email.to, "FAILED", error_type)
            raise

"""SMS gateway delivery with recovery-code-safe diagnostics."""

from services.logger import get_logger
from .messaging.smsService import SMSService
from .messaging.components.base import SMS

logger = get_logger("services.phone")


class PhoneService(SMSService):
    def send_sms(self, sms: SMS) -> None:
        try:
            super().send_sms(sms)
            logger.log_delivery_event(
                "SMS", sms.to, "SENT", f"Carrier: {sms.carrier.name}"
            )
        except Exception as error:
            error_type = type(error).__name__
            logger.error("SMS sending failed error_type=%s", error_type, private=True)
            logger.log_delivery_event("SMS", sms.to, "FAILED", error_type)
            raise

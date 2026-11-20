"""Compose SMS gateway email and reuse the bounded SMTP transport."""

from email.message import EmailMessage

from .components.base import SMS, ServiceAccount, SMTPProtocol
from .emailService import send_smtp_message


class SMSService:
    def __init__(self) -> None:
        self.service_account = ServiceAccount()
        self.smtp_protocol = SMTPProtocol()

    def _build_message(self, sms: SMS) -> EmailMessage:
        message = EmailMessage()

        message["From"] = self.service_account.sender_email
        message["To"] = sms.to_address_for_sms
        message["Subject"] = sms.subject
        message.set_content(sms.body)
        return message

    def send_sms(self, sms: SMS) -> None:
        message = self._build_message(sms)
        send_smtp_message(message, self.service_account, self.smtp_protocol)

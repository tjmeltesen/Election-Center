from .components.base import SMS, ServiceAccount, SMTPProtocol
from email.message import EmailMessage
import smtplib

# Abstract base class for SMS services
class SMSService:
    def __init__(self) -> None: # Constructor for the SMS service, takes in the SMS object and constructs the service account and SMTP protocol objects
        self.service_account = ServiceAccount()
        self.smtp_protocol = SMTPProtocol()
    def _build_message(self, sms: SMS) -> EmailMessage: # Build the message to be sent
        message = EmailMessage()

        message["From"] = self.service_account.sender_email
        message["To"] = sms.to_address_for_sms # Converts to the appropriate address for the SMS service
        message["Subject"] = sms.subject
        message.set_content(sms.body)
        return message
    def send_sms(self, sms: SMS ) -> None: # Send the message via SMTP
        message = self._build_message(sms)
        with smtplib.SMTP(self.smtp_protocol.smtp_host, self.smtp_protocol.smtp_port) as server:
            server.starttls()
            server.login(self.service_account.sender_email, self.service_account.app_password)
            server.send_message(message)

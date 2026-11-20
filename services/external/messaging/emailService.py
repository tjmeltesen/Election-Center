"""SMTP message construction and bounded delivery shared by email and SMS."""

from email.message import EmailMessage
import smtplib
from .components.base import Email, ServiceAccount, SMTPProtocol

SMTP_TIMEOUT_SECONDS = 10.0


class EmailService:
    def __init__(self) -> None:
        self.service_account = ServiceAccount()
        self.smtp_protocol = SMTPProtocol()

    def _build_message(self, email: Email) -> EmailMessage:
        message = EmailMessage()

        message["From"] = self.service_account.sender_email
        message["To"] = email.to
        message["Subject"] = email.subject
        message.set_content(email.body)
        return message

    def send_email(self, email: Email) -> None:
        message = self._build_message(email)
        send_smtp_message(message, self.service_account, self.smtp_protocol)


def send_smtp_message(
    message: EmailMessage, account: ServiceAccount, protocol: SMTPProtocol
) -> None:
    """Submit one composed message without leaving network waits unbounded."""
    with smtplib.SMTP(
        protocol.smtp_host, protocol.smtp_port, timeout=SMTP_TIMEOUT_SECONDS
    ) as server:
        server.starttls()
        server.login(account.sender_email, account.app_password)
        server.send_message(message)

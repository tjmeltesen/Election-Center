from email.message import EmailMessage
import smtplib
from .components.base import Email, ServiceAccount, SMTPProtocol



class EmailService:
    def __init__(self) -> None: # Constructor for the Email service, takes in the Email object and constructs the service account and SMTP protocol objects
        self.service_account = ServiceAccount()
        self.smtp_protocol = SMTPProtocol()
    def _build_message(self, email: Email) -> EmailMessage: # Build the message to be sent via Email
        message = EmailMessage()

        message["From"] = self.service_account.sender_email
        message["To"] = email.to
        message["Subject"] = email.subject
        message.set_content(email.body)
        return message

    def send_email(self, email: Email) -> None: # Most email services talk via smtp protocol so this can be generalized and used for all email services
        message = self._build_message(email)
        with smtplib.SMTP(self.smtp_protocol.smtp_host, self.smtp_protocol.smtp_port) as server:
            server.starttls()
            server.login(self.service_account.sender_email, self.service_account.app_password)
            server.send_message(message)

    



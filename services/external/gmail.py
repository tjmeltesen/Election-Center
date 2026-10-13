from .messaging.components.base import Email
from .messaging.emailService import EmailService


class GmailService(EmailService): # Abstraction of the Email service for a specific provider 
    def __init__(self) -> None:
        super().__init__()
    def send_email(self, email: Email) -> None: # Send the message via the Email service
        try:
            super().send_email(email)
        except Exception as e:
            print(f"Error sending email: {e}")
            raise e

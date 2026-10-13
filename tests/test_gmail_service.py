from unittest.mock import patch

from services.external import Email, GmailService


@patch.object(GmailService, "send_email")
def test_gmail_service_sends_email(send_email):
    email = Email("recipient@example.com", "Password reset", "Reset link")
    service = GmailService()

    service.send_email(email)

    send_email.assert_called_once_with(email)

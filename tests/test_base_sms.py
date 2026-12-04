from unittest.mock import patch

import pytest

from services.external import Carrier, SMS
from services.external.messaging.components.base import (
    Email,
    ServiceAccount,
    SMTPProtocol,
)
from services.external.messaging.emailService import EmailService
from services.external.messaging.smsService import SMSService


def test_build_sms_creates_carrier_address() -> None:
    sms = SMS.build_sms(
        to="3195550123",
        body="Remember to vote.",
        subject="Election reminder",
        carrier="Verizon",
    )

    assert sms.to == "3195550123"
    assert sms.body == "Remember to vote."
    assert sms.subject == "Election reminder"
    assert sms.carrier is Carrier.VERIZON
    assert sms.to_address_for_sms == "3195550123@vtext.com"


def test_build_sms_rejects_unknown_carrier() -> None:
    with pytest.raises(KeyError):
        SMS.build_sms("3195550123", "Test message", "Test", "unknown")


@pytest.mark.parametrize("use_sms", [False, True])
def test_email_and_sms_use_bounded_authenticated_transport(use_sms: bool) -> None:
    service = SMSService() if use_sms else EmailService()
    service.service_account = ServiceAccount("sender@example.com", "smtp-secret")
    service.smtp_protocol = SMTPProtocol("smtp.example.com", 2525)
    with patch("services.external.messaging.emailService.smtplib.SMTP") as smtp:
        if isinstance(service, SMSService):
            service.send_sms(
                SMS.build_sms("3195550123", "Message", "Subject", "Verizon")
            )
            recipient = "3195550123@vtext.com"
        else:
            service.send_email(Email("owner@example.com", "Subject", "Message"))
            recipient = "owner@example.com"
    assert smtp.call_args.args == ("smtp.example.com", 2525)
    assert smtp.call_args.kwargs["timeout"] > 0
    server = smtp.return_value.__enter__.return_value
    server.starttls.assert_called_once_with()
    server.login.assert_called_once_with("sender@example.com", "smtp-secret")
    assert server.send_message.call_args.args[0]["To"] == recipient

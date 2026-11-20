from dataclasses import fields
from unittest import mock

from services.external import Email
from services.external.messaging.components.base import ServiceAccount, SMTPProtocol


def test_build_email_creates_email_with_supplied_values():
    email = Email.build_email(
        to="recipient@example.com",
        subject="Election reminder",
        body="Remember to vote.",
    )

    assert isinstance(email, Email)
    assert email.to == "recipient@example.com"
    assert email.subject == "Election reminder"
    assert email.body == "Remember to vote."


def test_messaging_configuration_reads_environment_for_each_instance() -> None:
    with mock.patch.dict(
        "os.environ",
        {
            "email_service_email": ' "sender@example.com" ',
            "email_service_password": ' "first-secret" ',
            "smtp_host": ' "smtp.example.com" ',
            "smtp_port": ' "2525" ',
        },
    ):
        account = ServiceAccount()
        protocol = SMTPProtocol()
        with mock.patch.dict(
            "os.environ",
            {
                "email_service_email": "next@example.com",
                "email_service_password": "next-secret",
                "smtp_port": "465",
            },
        ):
            next_account = ServiceAccount()
            next_protocol = SMTPProtocol()

    assert account.sender_email == "sender@example.com"
    assert account.app_password == "first-secret"
    assert protocol.smtp_host == "smtp.example.com"
    assert protocol.smtp_port == 2525
    assert next_account.sender_email == "next@example.com"
    assert next_account.app_password == "next-secret"
    assert next_protocol.smtp_port == 465
    assert "first-secret" not in repr(account)
    assert {item.name for item in fields(account)} == {"sender_email", "app_password"}
    assert {item.name for item in fields(protocol)} == {"smtp_host", "smtp_port"}


def test_messaging_configuration_supports_explicit_dataclass_values() -> None:
    account = ServiceAccount(
        sender_email="override@example.com", app_password="private"
    )
    protocol = SMTPProtocol(smtp_host="localhost", smtp_port=1025)

    assert account.sender_email == "override@example.com"
    assert account.app_password == "private"
    assert "private" not in repr(account)
    assert protocol.smtp_host == "localhost"
    assert protocol.smtp_port == 1025

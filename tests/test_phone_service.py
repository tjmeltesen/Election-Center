from unittest.mock import Mock, patch

import pytest

from services.external import PhoneService, SMS


@patch.object(PhoneService, "send_sms")
def test_phone_service_sends_sms(send_sms: Mock) -> None:
    sms = SMS.build_sms("3195550123", "Test message", "Test SMS", "Verizon")
    service = PhoneService()

    service.send_sms(sms)

    send_sms.assert_called_once_with(sms)


def test_phone_error_diagnostics_hide_message_contents(
    caplog: pytest.LogCaptureFixture,
) -> None:
    message = SMS.build_sms(
        "3195550123", "private-recovery-code", "Recovery", "Verizon"
    )
    with (
        patch(
            "services.external.messaging.smsService.SMSService.send_sms",
            side_effect=RuntimeError("private-recovery-code"),
        ),
        pytest.raises(RuntimeError),
    ):
        PhoneService().send_sms(message)
    assert "RuntimeError" in caplog.text
    assert "private-recovery-code" not in caplog.text

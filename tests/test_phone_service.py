from unittest.mock import patch
from services.external import SMS, PhoneService


@patch.object(PhoneService, "send_sms")
def test_phone_service_sends_sms(send_sms):
    sms = SMS.build_sms("3195550123", "Test message", "Test SMS", "Verizon")
    service = PhoneService()

    service.send_sms(sms)

    send_sms.assert_called_once_with(sms)

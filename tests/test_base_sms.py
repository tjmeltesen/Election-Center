import pytest

from services.external import SMS, Carrier


def test_build_sms_creates_carrier_address():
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


def test_build_sms_rejects_unknown_carrier():
    with pytest.raises(KeyError):
        SMS.build_sms("3195550123", "Test message", "Test", "unknown")

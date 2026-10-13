from services.external import SMS, PhoneService

if __name__ == "__main__":
    try:
        sms = SMS.build_sms(to="1234567890", body="This is a test email for SWF 2026", subject="Test SMS", carrier="Verizon")
        phone_service = PhoneService()
        phone_service.send_sms(sms)
        print("Phone message sent successfully")
    except Exception as e:
        print(f"Error sending SMS: {e}")
        raise e

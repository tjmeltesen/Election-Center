from services.external import Email, SMS, GmailService, PhoneService


def send_recovery_email(email: str, code: str) -> None:
    message = Email.build_email(
        to=email,
        subject="Password Recovery",
        body=f"You requested a password change. Please enter the code to reset your password: {code}",
    )
    GmailService().send_email(message)


def send_recovery_sms(phone: str, carrier: str, code: str) -> None:
    message = SMS.build_sms(
        to=phone,
        body=f"You requested a password change. Please enter the code to reset your password: {code}",
        subject="Password Recovery",
        carrier=carrier,
    )
    PhoneService().send_sms(message)

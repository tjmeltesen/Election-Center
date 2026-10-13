
from services.external import Email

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

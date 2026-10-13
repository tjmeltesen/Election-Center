from services.external import GmailService, Email
from controllers.recovery import submit_recovery

if __name__ == "__main__":
    try:
        #email = Email.build_email(to="example@gmail.com", subject="Test Email", body="This is a test email for SWF 2026")
        #gmail_service = GmailService()
        #gmail_service.send_email(email)
        #submit_recovery("tjmeltesen@gmail.com")
        #submit_recovery("5157452306", "Verizon")
        print("Email sent successfully")
    except Exception as e:
        print(f"Error sending email: {e}")
        raise e
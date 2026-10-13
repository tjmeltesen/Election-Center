
from .messaging.smsService import SMSService
from .messaging.components.base import SMS


class PhoneService(SMSService): # Implementation and Abstraction of the SMS service for a specific provider (Provider being the same as the gmail service)
    def __init__(self) -> None:
        super().__init__()
    def send_sms(self, sms: SMS) -> None: # Send the message via the SMS service
        try:
            super().send_sms(sms)
        except Exception as e:
            print(f"Error sending SMS: {e}")
            raise e

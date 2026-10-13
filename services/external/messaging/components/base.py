from __future__ import annotations
from enum import Enum
from dataclasses import dataclass
import os
from dotenv import load_dotenv
load_dotenv()   

#===============================================================================================================
# Email Class
@dataclass
class Email:
    to: str
    subject: str
    body: str

    @classmethod 
    def build_email(cls, to: str, subject: str, body: str) -> Email:
        return cls(to=to, subject=subject, body=body)


#===============================================================================================================
# SMS Class and Carrier Enum
class Carrier(Enum):
    # Carrier = SMS Domain
    AT_T = "@txt.att.net"
    VERIZON = "@vtext.com"
    T_MOBILE = "@tmomail.net"
    SPRINT = "@://sprintpcs.com"
    US_CELLULAR = "@email.uscc.net"
    
    # Additional major US carriers
    BOOST_MOBILE = "@://myboostmobile.com"
    CRICKET = "@sms.cricketwireless.net"
    METRO_PCS = "@mymetropcs.com"
    XFINITY_MOBILE = "@vtext.com"
    REPUBLIC_WIRELESS = "@://republicwireless.com"
    GOOGLE_FI = "@://google.com"



@dataclass
class SMS:
    to: str
    body: str
    subject: str
    carrier: Carrier

    @classmethod
    def build_sms(cls, to: str, body: str, subject: str, carrier: str) -> SMS:
        carrier = Carrier[carrier.upper()]
        return cls(to=to, body=body, subject=subject, carrier=carrier)

    @property
    def to_address_for_sms(self) -> str:
        return f"{self.to}{self.carrier.value}"



#===============================================================================================================
# Constructor Classes for guarding against the need to pass in the environment variables directly
@dataclass
class ServiceAccount:
    sender_email = os.getenv("email_service_email")
    app_password = os.getenv("email_service_password")

@dataclass
class SMTPProtocol:
    smtp_host = os.getenv("smtp_host")
    smtp_port = os.getenv("smtp_port")

#===============================================================================================================
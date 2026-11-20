from __future__ import annotations
from enum import Enum
from dataclasses import dataclass, field
import os
from pathlib import Path
from dotenv import load_dotenv

ENV_FILE = Path(__file__).resolve().parent.parent.parent.parent.parent / ".env"
load_dotenv(ENV_FILE)
load_dotenv()


def _environment_value(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip(" \"'")


@dataclass
class Email:
    to: str
    subject: str
    body: str = field(repr=False)

    @classmethod
    def build_email(cls, to: str, subject: str, body: str) -> Email:
        return cls(to=to, subject=subject, body=body)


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
    body: str = field(repr=False)
    subject: str
    carrier: Carrier

    @classmethod
    def build_sms(cls, to: str, body: str, subject: str, carrier: str) -> SMS:
        normalized_carrier = (
            (carrier or "")
            .strip()
            .upper()
            .replace("&", "_")
            .replace("-", "_")
            .replace(" ", "_")
        )
        if normalized_carrier in Carrier.__members__:
            carrier_enum = Carrier[normalized_carrier]
        else:
            matching_carrier = None
            for carrier_name in Carrier.__members__:
                if (
                    carrier_name in normalized_carrier
                    or normalized_carrier in carrier_name
                ):
                    matching_carrier = Carrier[carrier_name]
                    break
            if matching_carrier is None:
                raise KeyError(f"Unknown carrier: {carrier}")
            carrier_enum = matching_carrier
        return cls(to=to, body=body, subject=subject, carrier=carrier_enum)

    @property
    def to_address_for_sms(self) -> str:
        return f"{self.to}{self.carrier.value}"


@dataclass
class ServiceAccount:
    sender_email: str = field(
        default_factory=lambda: _environment_value("email_service_email")
    )
    app_password: str = field(
        default_factory=lambda: _environment_value("email_service_password"), repr=False
    )


@dataclass
class SMTPProtocol:
    smtp_host: str = field(
        default_factory=lambda: _environment_value("smtp_host", "smtp.gmail.com")
    )
    smtp_port: int = field(
        default_factory=lambda: int(_environment_value("smtp_port", "587"))
    )

from dataclasses import dataclass
from typing import Optional

# General Response class for all controllers
@dataclass
class Response:
    status: int = 200
    body: bytes = b""
    location: Optional[str] = None
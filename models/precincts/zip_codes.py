"""ZIP+4 parsing and range formatting shared by coverage and voter addresses."""

import re
from dataclasses import dataclass

from models.precincts.errors import PrecinctError

_ZIP_PLUS4 = re.compile(r"([0-9]{5})-?([0-9]{4})")
_PLUS4 = re.compile(r"[0-9]{4}")


@dataclass(frozen=True)
class ZipRange:
    """An inclusive run of ZIP+4 add-on codes inside one five-digit ZIP."""

    zip_code: str
    first: str
    last: str

    @property
    def size(self) -> int:
        return int(self.last) - int(self.first) + 1

    def codes(self) -> list[str]:
        return [f"{code:04d}" for code in range(int(self.first), int(self.last) + 1)]

    def __str__(self) -> str:
        start = f"{self.zip_code}-{self.first}"
        return start if self.first == self.last else f"{start} to {self.last}"


def parse_zip_plus4(text: str, field: str = "zip_start") -> tuple[str, str]:
    """Split ``52242-1234`` (hyphen optional) or raise a field error (UC01-A1)."""
    match = _ZIP_PLUS4.fullmatch((text or "").strip())
    if match is None:
        raise PrecinctError({field: "Enter a ZIP+4 such as 52242-1234"})
    return match.group(1), match.group(2)


def parse_zip_range(start: str, end: str = "") -> ZipRange:
    """Parse one code, or a range whose end is a ZIP+4 or a four-digit add-on."""
    zip_code, first = parse_zip_plus4(start, "zip_start")
    end = (end or "").strip()
    if not end:
        return ZipRange(zip_code, first, first)
    if _PLUS4.fullmatch(end):
        last = end
    else:
        end_zip, last = parse_zip_plus4(end, "zip_end")
        if end_zip != zip_code:
            raise PrecinctError(
                {"zip_end": "A range must stay within one five-digit ZIP"}
            )
    if int(last) < int(first):
        raise PrecinctError({"zip_end": "The range end must not precede its start"})
    return ZipRange(zip_code, first, last)


def compress(codes: list[tuple[str, str]]) -> list[ZipRange]:
    """Collapse sorted (zip, add-on) pairs into consecutive display ranges."""
    ranges: list[ZipRange] = []
    for zip_code, plus4 in sorted(codes):
        if (
            ranges
            and ranges[-1].zip_code == zip_code
            and int(ranges[-1].last) + 1 == int(plus4)
        ):
            ranges[-1] = ZipRange(zip_code, ranges[-1].first, plus4)
        else:
            ranges.append(ZipRange(zip_code, plus4, plus4))
    return ranges

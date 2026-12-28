"""Which spreadsheet columns we never store: switch ports (DATA), management
ports (MGMT) and IP addresses, judged by the header alone.

The portal applies the same rule in the browser; both are held to
portal/src/lib/fixtures/sensitiveHeaders.json.
"""

import re
from typing import Literal

_IP_WORDS = {"ip", "ips", "ipv4", "ipv6"}
_CONTROLLERS = ("idrac", "ilo", "ipmi", "bmc")   # out-of-band management cards
_DATA = re.compile(r"data\d*")
_CENTER = re.compile(r"(center|centre)\d*")
_MANAGEMENT = re.compile(r"mgmt.*|management\d*")


def sensitive_kind(header: str) -> Literal["ip", "data", "mgmt"] | None:
    words = re.sub(r"[^a-z0-9]+", " ", header.lower()).split()
    # IP first, so that "MGMT IP" and "DATA 1 IP" are IP columns
    if any(w in _IP_WORDS or w.startswith(_CONTROLLERS) for w in words):
        return "ip"
    for word, following in zip(words, [*words[1:], ""], strict=True):
        if _DATA.fullmatch(word) and not _CENTER.fullmatch(following):
            return "data"
    if any(_MANAGEMENT.fullmatch(w) for w in words):
        return "mgmt"
    return None

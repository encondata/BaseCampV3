"""Which spreadsheet columns we never store: switch ports (DATA), management
ports (MGMT) and IP addresses, judged by the header alone.

The portal applies the same rule in the browser; both are held to
portal/src/lib/fixtures/sensitiveHeaders.json.
"""

import re
from typing import Literal

_IP = re.compile(r"ip(s|v4|v6)?\d*")
_CONTROLLERS = ("idrac", "ilo", "ipmi", "bmc")   # out-of-band management cards
_DATA = re.compile(r"data\d*")
_CENTER = re.compile(r"(center|centre)\d*")
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")   # HostIP -> Host IP


def _words(header: str) -> list[str]:
    return re.sub(r"[^a-z0-9]+", " ", header.lower()).split()


def _is_ip(word: str) -> bool:
    return bool(_IP.fullmatch(word)) or word.startswith((*_CONTROLLERS, "ipaddr"))


def _is_data(words: list[str]) -> bool:
    following = [*words[1:], ""]
    return any(w.startswith("dataport")
               or (_DATA.fullmatch(w) and not _CENTER.fullmatch(following[i]))
               for i, w in enumerate(words))


def sensitive_kind(header: str) -> Literal["ip", "data", "mgmt"] | None:
    # judged as written and with run-together names split: splitting alone
    # would break iDRAC and iLO
    forms = [_words(header), _words(_CAMEL.sub(" ", header))]
    # IP first, so that "MGMT IP" and "DATA 1 IP" are IP columns
    if any(_is_ip(w) for words in forms for w in words):
        return "ip"
    if any(_is_data(words) for words in forms):
        return "data"
    if any(w.startswith(("mgmt", "management")) for words in forms for w in words):
        return "mgmt"
    return None

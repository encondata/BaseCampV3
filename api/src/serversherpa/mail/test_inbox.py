"""The test inbox switch (Developer › System Config › Email): while it is on,
every outgoing email goes to one test address instead of the real recipient.
The `email` section of system_config holds it, and mail/delivery.py reads it
as each email is sent, so it also covers mail that was already queued."""

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from serversherpa.system.config_store import read_section

SECTION = "email"


@dataclass(frozen=True)
class TestInbox:
    __test__ = False    # not a test class, whatever pytest makes of the name

    enabled: bool
    address: str


async def read_test_inbox(db: AsyncSession) -> TestInbox:
    cfg = await read_section(db, SECTION)
    # only an explicit false sends to real people; a stored null does not
    return TestInbox(enabled=cfg["test_inbox_enabled"] is not False,
                     address=(cfg["test_inbox_address"] or "").strip())


def redirected_subject(to_address: str, subject: str) -> str:
    """The subject in the test inbox: who the email was meant for, first."""
    return f"[To: {to_address}] {subject}"

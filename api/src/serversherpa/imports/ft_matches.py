"""The From-To column matches a move remembers (`initiatives.ft_matches`), so
that the client's next version imports the same way:

    {"columns": {<key>: {"header": str, "target": <field> | None, "stripped": True}},
     "last_targets": [<field>, ...] | None, "sheet": str | None,
     "header_row": int | None, "saved_at": ISO time, "saved_by": person id}

A key is the client's header as the match step shows it, lower-cased; a field
is one of parsing.CANONICAL, and None is a column the person skipped. Columns
spelled like ours match themselves and are listed only when a person chose
something else. "stripped" is there only on a skipped column that was left out
of the uploaded file (DATA, MGMT, IP): the portal keeps it out of later
versions too, whatever it looks like then, until a person matches it.
last_targets, sheet and header_row describe the latest raw version. Column
names and choices only, never a cell's value.

The portal sends a version's matches with the file (the uploads' `ft` field,
schemas.FtUploadIn). They are saved with the job that checks it: on the move,
or on a Create-a-move-in-steps draft until its move exists.
"""

import uuid
from datetime import datetime

from pydantic import ValidationError

from serversherpa.api.schemas import FtUploadIn
from serversherpa.imports.parsing import HEADER_MAP, ImportFileError


def read_field(ft: str | None) -> FtUploadIn | None:
    """An upload's `ft` field. The refusal is only a code: what was sent, and
    the parser's error that quotes it, can hold what we never keep."""
    if ft is None:
        return None
    try:
        return FtUploadIn.model_validate_json(ft)
    except ValidationError:
        raise ImportFileError("invalid_ft") from None


def job_options(sent: FtUploadIn | None) -> dict:
    """What move_assets.rows_from_file reads from the job's options to keep
    the client's own row numbers and column names."""
    if sent is None:
        return {}
    return {"header_row": sent.header_row, "ft_names": sent.names}


def merge(saved: dict | None, new: dict, *, person_id: uuid.UUID, now: datetime) -> dict:
    """The saved matches with a version's joined to them, as a new object.

    The version's columns replace saved ones with the same key, but a skipped
    one stays "stripped" if it was: Convert Raw F-T sends its version without
    knowing the saved matches. The other saved columns stay, for a later
    version that has them again, with two exceptions. One whose target is
    another column's now is dropped: a column listed here, or one spelled like
    ours, which shows only in last_targets. And one spelled like ours is
    dropped when its own field is filled by no listed column: it was set back
    to match itself. A file in our own template (last_targets None) says
    nothing about the latest raw version, so that part stays."""
    saved = saved or {}
    before = saved.get("columns", {})
    columns = {key: {**column, "stripped": True}
               if column["target"] is None and before.get(key, {}).get("stripped") else column
               for key, column in new["columns"].items()}
    listed = {column["target"] for column in columns.values() if column["target"]}
    filled = set(new["last_targets"] or ())
    kept = {key: column for key, column in before.items()
            if key not in columns
            and column["target"] not in listed | filled
            and HEADER_MAP.get(key) not in filled - listed}
    latest = saved if new["last_targets"] is None else new
    return {"columns": {**kept, **columns},
            "last_targets": latest.get("last_targets"),
            "sheet": latest.get("sheet"),
            "header_row": latest.get("header_row"),
            "saved_at": now.isoformat(), "saved_by": str(person_id)}

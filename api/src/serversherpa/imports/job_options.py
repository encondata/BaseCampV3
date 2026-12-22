"""What the import worker writes for itself into import_jobs.options, beside
the choices a person made. Both keys belong to one run of one job, so
`without_worker_keys` drops them wherever a person starts another run or a
job's options are copied to a new job, and before a job is sent to the
portal.

- generated_serials ({str(row number): serial}): the serials given to rows
  that had none, used again when an interrupted run starts over.
- requeues (int): how many times the run was put back in the queue after its
  worker stopped.

No imports here: api/schemas.py reads this, and the rest of the package
imports api/schemas.py."""

GENERATED_SERIALS = "generated_serials"
REQUEUES = "requeues"
WORKER_KEYS = (GENERATED_SERIALS, REQUEUES)


def without_worker_keys(options: dict | None) -> dict:
    return {k: v for k, v in (options or {}).items() if k not in WORKER_KEYS}

"""Deployment pipeline (spec Section 2). Besides Update and Reset it runs the
snapshot modes: Reset (or a first deploy) that restores a snapshot, Restore
backup, Roll back, and Take snapshot, a job that leaves the environment as
it is. A deployment that publishes adds steps 12–14 (DNS records, proxy
hosts, smoke test), which run in Sirdar through a Publisher instead of a
playbook; a publish job is only those. Delete environment (teardown) runs
15–17 and, when they succeed, deletes the environment's row. A VM
environment's deployment (vm; on Proxmox or ESXi) adds the VM steps, run by
a Provisioner: 0 Prepare VM before the host steps (the SSH host is prepared
after it, once the VM has an address), 0 Restore VM snapshot alone, and 15
Destroy VM. A DigitalOcean environment's deployment (cloud) runs its own
plans (steps.plan_for(cloud=True)); its steps 0, 14 and 18 go through the
same provisioner seam, its host steps run on the slot's droplet, and Reset,
Restore backup and Roll back are refused (the managed database is shared by
both slots). A LAN Blue/Green environment's deployment (vm and bluegreen)
runs steps.plan_for(bluegreen=True): the host steps on the slot's app VM,
7 Prepare data VM on the data VM (data_target), 14 lan_switch through the
Publisher; the same modes are refused there (both app VMs share the data VM).
Its step 6 starts on the data VM too (that VM's pg_hba.conf, _data_hba_request)
before the app VM dumps.

One asyncio task per running deployment, registered in _tasks; each task
uses its own database sessions. Steps run in plan order through a Runner,
and the first failure stops the deployment (later steps become not_run).
Retry is a new deployment whose earlier steps are skipped. The partial
unique index deployments_one_running allows one running deployment per
environment. Shutdown cancels running tasks (they end "interrupted"); at
startup, deployments a previous process left running are marked the same.
Sirdar runs one process: _tasks is the whole truth about live runs.

Logs are redacted (every secret value this run knows becomes [redacted])
before they are kept, and only a step's last LOG_LIMIT characters are
stored. Ansible prints values JSON-encoded, so each secret's JSON-escaped
form is redacted as well. Exception text never reaches a log or the
database.

Runners call on_output from a worker thread: it only appends to a
lock-guarded _LogBuffer, never touching the event loop or a session; a
task on the loop saves the buffer every FLUSH_SECONDS."""

import asyncio
import base64
import json
import logging
import threading
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import PurePosixPath

from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from sirdar_api.config import Settings, get_settings
from sirdar_api.db.engine import get_sessionmaker
from sirdar_api.db.models import (
    Deployment,
    DeploymentStep,
    DoResource,
    DoSlot,
    Environment,
    EnvironmentSecret,
    EnvironmentService,
    ManagedRecord,
    Snapshot,
    VmSlot,
)
from sirdar_api.deploy import (
    ConnectFailed,
    certs,
    cleanup,
    do_envs,
    do_provision,
    envfile,
    environments,
    esxi_provision,
    first_admins,
    home,
    integrations,
    known_hosts,
    lan_slots,
    provision,
    publish,
    smoke,
    snapshots,
    spaces,
    ssh,
    targets,
    terraform,
    vault,
    vms,
    vmsteps,
)
from sirdar_api.deploy import apps as app_rules
from sirdar_api.deploy.redact import Redactor
from sirdar_api.deploy.runner import (
    CANCEL_GRACE_SECONDS,
    AnsibleRunner,
    ControlDir,
    Runner,
    RunnerDirUnwritable,
    RunRequest,
    RunResult,
    RunTarget,
)
from sirdar_api.deploy.steps import (
    REMOVING_MODES,
    STEPS_BY_KEY,
    StepDef,
    plan_for,
    timeout_of,
)
from sirdar_api.services.audit import audit

log = logging.getLogger(__name__)

LOG_LIMIT = 256 * 1024          # characters kept per step: the tail
FLUSH_SECONDS = 2.0             # how often a running step's log is saved
MIN_MEMORY_MB = 1800            # "2 GB" as the kernel reports it
RETRYABLE_STATUSES = ("failed", "cancelled", "interrupted")
# Jobs that leave the environment's status, commit and image tag as they are.
KEEPS_STATUS = ("snapshot", "publish", "renew")
# App shutdown waits this long: a cancelled runner may take its full grace
# to stop and still write its outcome before the engine is disposed.
SHUTDOWN_SECONDS = CANCEL_GRACE_SECONDS + 5
INTERRUPTED = "Sirdar stopped while this deployment was running."
CANCELLED = "Canceled."
UNEXPECTED = "Sirdar couldn't run this step."
FIRST_ADMIN_UNREADABLE = ("Sirdar can't read the first admin's password with the current "
                          "SIRDAR_SECRETS_KEY. Set it again on the environment's Settings tab, "
                          "then retry.")
KEPT_DUMP = "Keeping the pre-deploy backup from the first attempt"
# Step 20's log ends with this on success: the one font no seed can fetch.
SEED_FONT_NOTE = ("Zebra's TT0003M_.TTF isn't seeded: upload it by hand in the portal "
                  "(Label builder › Fonts).\n")
# Force delete: a step that fails is skipped; the last step's log ends with
# what may be left behind.
FORCE_CARRIED_ON = "Force delete skipped it and carried on.\n"
FORCE_SKIPPED = "Step {number} ({name}) {why}. " + FORCE_CARRIED_ON
FORCE_LEFT_BEHIND = ("Force delete: Sirdar removed {name} from its records. These may be left "
                     "behind; clean them up by hand:\n")
# Never skipped, forced or not: a DNS record left at an address that is gone
# (a destroyed load balancer or VM) could be claimed by someone else, and
# Cloudflare doesn't need the environment to answer. Its failure keeps the
# environment and every record for a retry; on DigitalOcean 17 runs before
# 18, so nothing is destroyed first.
FORCE_NEVER_SKIPPED = ("undns",)
FORCE_DNS_NOTE = ("Force delete never skips removing DNS records: a record left pointing at a "
                  "removed address could be taken over. Fix the problem (Cloudflare), then "
                  "retry.")
FORCE_NOTHING_LEFT = "Force delete: no step failed, so nothing should be left behind.\n"
_RECORD_LABELS = {"dns_record": "DNS record", "proxy_host": "Proxy host",
                  "certificate": "Certificate", "switchyard_host": "Switchyard host"}
_DO_LABELS = {"vpc": "VPC", "load_balancer": "load balancer", "spaces_key": "Spaces key",
              "bucket": "Spaces bucket"}
_VM_LABELS = {targets.PROXMOX_TARGET: "Proxmox", targets.ESXI_TARGET: "ESXi"}
RUNNER_DIR_UNWRITABLE = ("Sirdar can't write its runner folder (SIRDAR_RUNNER_DIR). It must "
                         "be owned by uid 10001 with mode 700.")

_tasks: dict[uuid.UUID, asyncio.Task] = {}
_cancel_requested: set[uuid.UUID] = set()
# A first go-live Update's id -> the Update of the other side it started.
_follow_ups: dict[uuid.UUID, uuid.UUID] = {}


class DeployInProgress(Exception):
    """Another deployment of this environment is running."""


# Modes a DigitalOcean environment doesn't offer: the managed database is
# shared by both slots, so each would change the live slot too (Roll back is
# "Activate the other slot"), and there is no VM snapshot.
NOT_ON_DIGITALOCEAN = ("reset", "restore_dump", "rollback", "vm_restore")


class NotSupportedOnDigitalOcean(Exception):
    """The mode isn't offered on DigitalOcean (routes answer 409 `code`)."""

    code = "not_supported_on_digitalocean"

    def __init__(self, mode: str):
        super().__init__(self.code)
        self.mode = mode


class NotSupportedOnBlueGreen(Exception):
    """Both app VMs share the data VM: the mode would change the live one too
    (routes answer 409 `code`)."""

    code = "not_supported_on_bluegreen"

    def __init__(self, mode: str):
        super().__init__(self.code)
        self.mode = mode


NO_COMMIT = ("This deployment has no commit yet (step 0 resolves it on the VM), so Sirdar "
             "won't run the host steps. Retry from step 0 (Prepare VM).")
NO_COMMIT_ACTIVATE = ("This Activate names no commit, so Sirdar won't check or switch to the "
                      "slot. Deploy to the slot, then activate it again.")


class PrepareError(Exception):
    """The run can't start. `reason` is our own copy, shown in the log."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def make_runner(settings: Settings) -> Runner:
    """The runner every deployment uses (tests replace this function)."""
    return AnsibleRunner(settings.runner_dir)


def make_publisher(settings: Settings) -> publish.Publisher:
    """What runs steps 12–14 and 16–17 (tests replace this function)."""
    return publish.HttpPublisher()


def make_terraform(settings: Settings) -> terraform.TerraformRunner:
    return terraform.SubprocessTerraform(settings.terraform_binary)


def make_provisioner(settings: Settings) -> provision.Provisioner:
    """What runs a VM environment's VM steps (tests replace this function)."""
    return vmsteps.HostProvisioner(
        proxmox=provision.ProxmoxProvisioner(terraform_runner=make_terraform(settings),
                                             settings=settings),
        esxi=esxi_provision.EsxiProvisioner(settings=settings),
        digitalocean=do_provision.DoProvisioner(settings=settings))


async def sweep_runs() -> int:
    """Startup: remove every run folder a crash or kill left behind, whatever
    its age. No run is live yet (recover_orphans has just closed them), so
    the age cutoff that guards prepare()'s sweep isn't needed here, and the
    secrets in those folders don't wait it out. Runners without a
    sweep_stale have nothing on disk."""
    sweep = getattr(make_runner(get_settings()), "sweep_stale", None)
    if sweep is None:
        return 0
    return await asyncio.to_thread(sweep, 0)


async def sweep_snapshots() -> int:
    """Startup: remove the half-written files a crashed upload or bundle
    write left in SIRDAR_SNAPSHOTS_DIR (an upload's may hold plaintext keys)."""
    return await asyncio.to_thread(snapshots.sweep_incoming, get_settings())


def _redaction_values(values) -> list[str]:
    """Each secret plus its JSON-escaped form (quotes, backslashes and line
    breaks as ansible prints them) when that differs."""
    out: list[str] = []
    for value in values:
        if not value:
            continue
        out.append(value)
        for escaped in (json.dumps(value)[1:-1],
                        json.dumps(value, ensure_ascii=False)[1:-1]):
            if escaped not in out:
                out.append(escaped)
    return out


def _now() -> datetime:
    return datetime.now(UTC)


def restores(mode: str, snapshot_id: uuid.UUID | None) -> bool:
    """Whether a deployment restores a snapshot (Reset with one, or the first
    deploy of an environment created from one). A snapshot job also points
    at a snapshot, but takes it."""
    return snapshot_id is not None and mode in ("update", "reset")


def takes_snapshot(dep: Deployment) -> bool:
    """A DigitalOcean or LAN Blue/Green Delete that saves a snapshot first
    (step 11)."""
    return (dep.mode == "teardown" and (dep.cloud or dep.bluegreen)
            and dep.snapshot_id is not None)


def smokes(mode: str, slot: str | None) -> bool:
    """Activate smoke-tests its slot before the switch; Deactivate (no slot)
    has nothing to test."""
    return not (mode == "activate" and slot is None)


def _exports_now(dep: Deployment) -> bool:
    """The deployment runs Take snapshot itself (not skipped by a retry)."""
    return dep.mode == "snapshot" or (takes_snapshot(dep)
                                      and dep.start_step <= STEPS_BY_KEY["export"].number)


def plan_of(dep: Deployment) -> list[StepDef]:
    return plan_for(dep.mode, restore=restores(dep.mode, dep.snapshot_id), publish=dep.publish,
                    vm=dep.vm, cloud=dep.cloud, go_live=dep.go_live,
                    snapshot=takes_snapshot(dep), smoke=smokes(dep.mode, dep.slot),
                    first_admin=dep.first_admin, bluegreen=dep.bluegreen,
                    seed=dep.seed_content)


# ---- records -----------------------------------------------------------------

async def create_deployment(db: AsyncSession, env: Environment, *, mode: str, git_ref: str,
                            sha: str, actor_id: uuid.UUID | None,
                            start_step: int | None = None,
                            retry_of: uuid.UUID | None = None,
                            snapshot_id: uuid.UUID | None = None,
                            restore_dump: str | None = None,
                            publish: bool = False, vm: bool = False,
                            take_vm_snapshot: bool = False,
                            vm_snapshot: str | None = None, cloud: bool = False,
                            slot: str | None = None, go_live: bool = False,
                            first_admin: bool = False,
                            bluegreen: bool = False,
                            seed_content: bool = False, force: bool = False) -> Deployment:
    """Add a running deployment and its step rows. The caller commits, then
    calls launch(). start_step None means the plan's first step (1, or 12
    for a publish job, 15 for a teardown). Raises DeployInProgress (only the
    insert is rolled back, through a savepoint: the caller's session and
    objects stay usable), or ValueError when start_step isn't a step of this
    mode's plan (or the mode can't publish). Snapshot, publish and renew jobs
    leave the environment's status alone; a teardown marks it deleting.

    cloud: a DigitalOcean environment's deployment (it must match the
    environment's target); `slot` is the slot it deploys, snapshots or
    switches to, and `go_live` ends it with 14 Switch traffic (always, for
    activate). A cloud teardown with a snapshot takes it first (step 11).
    Raises NotSupportedOnDigitalOcean for Reset, Restore backup, Roll back
    and Restore VM snapshot there.

    first_admin: its plan has step 19 Create the first admin (an Update that
    starts empty or restores a recipe-built seed). Dropped when the
    environment's first admin is already done (or gone), so a retry after
    step 19 succeeded doesn't plan it again.

    bluegreen: a LAN Blue/Green environment's deployment (it must match
    lan_slots.is_bluegreen, except a publish job: the ordinary 12–14). Slots
    as on DigitalOcean; NotSupportedOnBlueGreen for the same four modes; it
    never takes a VM snapshot (take_vm_snapshot is dropped). An Update or
    Activate names its slot (DoEnvError slot_required), and any slot given is
    orange or purple (slot_invalid).

    seed_content: its plan ends with step 20 Seed starter content (an Update
    that starts empty, or the one that turns Learning on).

    force: a Force delete (teardown only, never with a snapshot): every step
    runs, a step that fails is skipped, and the environment goes anyway."""
    if force and (mode != "teardown" or snapshot_id is not None):
        raise ValueError("only a Delete without a snapshot is forced")
    on_do = env.target_id == targets.DO_TARGET
    if on_do and mode in NOT_ON_DIGITALOCEAN:
        raise NotSupportedOnDigitalOcean(mode)
    if cloud != on_do:
        raise ValueError("cloud must be set exactly for a DigitalOcean environment")
    on_bg = lan_slots.is_bluegreen(env)
    if on_bg and mode in NOT_ON_DIGITALOCEAN:
        raise NotSupportedOnBlueGreen(mode)
    if bluegreen != (on_bg and mode != "publish"):
        raise ValueError("bluegreen must be set exactly for a LAN Blue/Green deployment")
    if bluegreen:
        take_vm_snapshot = False            # the other slot is the way back
        if slot is None and mode in ("update", "activate"):
            raise do_envs.DoEnvError("slot_required")
        if slot is not None and slot not in lan_slots.SLOTS:
            raise do_envs.DoEnvError("slot_invalid", slot=slot)
        await _check_switch(db, env, mode=mode, slot=slot, start_step=start_step,
                            retry_of=retry_of)
    go_live = go_live or mode == "activate"
    if cloud or bluegreen:
        await _check_slots(db, env, mode=mode, slot=slot, snapshot_id=snapshot_id,
                           retry_of=retry_of)
    if first_admin and mode == "update" and not await first_admins.pending(db, env.id):
        first_admin = False
    taking_on_delete = mode == "teardown" and (cloud or bluegreen) and snapshot_id is not None
    plan = plan_for(mode, restore=restores(mode, snapshot_id), publish=publish, vm=vm,
                    cloud=cloud, go_live=go_live, snapshot=taking_on_delete,
                    smoke=smokes(mode, slot), first_admin=first_admin, bluegreen=bluegreen,
                    seed=seed_content)
    if start_step is None:
        start_step = plan[0].number
    if start_step not in {step.number for step in plan}:
        raise ValueError(f"start_step {start_step} isn't a step of the {mode} plan")
    if snapshot_id is not None:
        # Lock the snapshot row until the caller commits, and re-check it in
        # this transaction: a concurrent delete (which locks it too) then
        # either finishes first (we refuse) or sees our running deployment.
        # populate_existing: read the locked row, not a stale identity-map copy.
        snap = await db.scalar(select(Snapshot).where(Snapshot.id == snapshot_id)
                               .with_for_update()
                               .execution_options(populate_existing=True))
        if snap is None:
            raise snapshots.SnapshotError("snapshot_not_found")
        if first_admin and restores(mode, snapshot_id) and snap.origin != "recipe":
            raise ValueError("a restored snapshot already holds its users")
        export = STEPS_BY_KEY["export"].number
        taking = mode == "snapshot" or (taking_on_delete and start_step <= export)
        wanted = "pending" if taking else "ready"
        if snap.status != wanted:
            raise snapshots.SnapshotError("snapshot_not_ready")
    previous_sha, dump_path = env.current_sha, None
    # The apps Render config writes into the host's .env (Deployment.apps).
    apps: list[str] | None = list(env.apps)
    if retry_of is not None:
        # A retry carries on its chain's first attempt: the commit to roll back
        # to and the pre-deploy dump taken before anything changed (a later
        # dump may already be post-migration).
        parent = await db.get(Deployment, retry_of)
        if parent is not None:
            previous_sha, dump_path = parent.previous_sha, parent.dump_path
            # ...and its VM snapshot from before anything changed (step 0 keeps it).
            if vm_snapshot is None:
                vm_snapshot = parent.vm_snapshot
            # ...and, starting after Render config, the .env it wrote.
            if any(step.key == "render" for step in plan) \
                    and start_step > STEPS_BY_KEY["render"].number:
                apps = parent.apps
    dep = Deployment(environment_id=env.id, mode=mode, git_ref=git_ref, sha=sha,
                     status="running", start_step=start_step, retry_of=retry_of,
                     previous_sha=previous_sha, actor_id=actor_id,
                     snapshot_id=snapshot_id, restore_dump=restore_dump,
                     dump_path=dump_path, publish=publish, vm=vm,
                     take_vm_snapshot=take_vm_snapshot, vm_snapshot=vm_snapshot,
                     cloud=cloud, slot=slot, go_live=go_live, first_admin=first_admin,
                     bluegreen=bluegreen, seed_content=seed_content, force=force,
                     apps=apps)
    try:
        async with db.begin_nested():
            db.add(dep)
            await db.flush()
    except IntegrityError as e:
        if "deployments_one_running" in str(e.orig):
            raise DeployInProgress() from None
        raise
    for step in plan:
        db.add(DeploymentStep(deployment_id=dep.id, number=step.number, key=step.key,
                              name=step.name,
                              status="skipped" if step.number < start_step else "pending"))
    if mode in REMOVING_MODES:
        env.status, env.updated_at = "deleting", _now()
    elif mode not in KEEPS_STATUS:
        env.status, env.updated_at = "deploying", _now()
    await db.flush()
    return dep


async def _check_switch(db: AsyncSession, env: Environment, *, mode: str, slot: str | None,
                        start_step: int | None, retry_of: uuid.UUID | None) -> None:
    """LAN Blue/Green: while the latest Switch traffic didn't end cleanly,
    NPM may point at its slot (lan_slots.unresolved_switch), so nothing may
    rebuild a slot (DoEnvError switch_unresolved). Allowed: an Activate of
    that slot or of the live one, and a retry of an Update from 14 Switch
    traffic to that slot: each ends with NPM on a known slot."""
    if mode not in ("update", "activate"):
        return
    stuck = await lan_slots.unresolved_switch(db, env.id)
    if stuck is None:
        return
    if mode == "activate" and slot in (stuck, env.active_slot):
        return
    switch = STEPS_BY_KEY["lan_switch"].number
    if mode == "update" and retry_of is not None and start_step == switch and slot == stuck:
        return
    raise do_envs.DoEnvError("switch_unresolved", slot=stuck)


async def _check_slots(db: AsyncSession, env: Environment, *, mode: str, slot: str | None,
                       snapshot_id: uuid.UUID | None, retry_of: uuid.UUID | None) -> None:
    """DigitalOcean's and LAN Blue/Green's own refusals (do_envs.DoEnvError;
    do_slots or vm_slots):
    - slot_not_deployed: Activate of a slot that has never run a deploy (no
      commit to make the environment's);
    - seed_not_allowed: an Update that restores a snapshot (seeds) once any
      slot has run a deploy or anything is live. The managed database is
      shared by both slots: seeding again would wipe it. A retry of the
      seeding deploy itself is allowed while nothing is live."""
    rows = (await do_envs.slots_of(db, env.id) if env.target_id == targets.DO_TARGET
            else await lan_slots.slots_of(db, env.id))
    if mode == "activate" and slot is not None:
        row = rows.get(slot)
        if row is None or not row.sha:
            raise do_envs.DoEnvError("slot_not_deployed", slot=slot)
    if mode == "update" and restores(mode, snapshot_id):
        deployed = sum(1 for r in rows.values() if r.sha)
        live = env.active_slot is not None or env.current_sha is not None
        parent = await db.get(Deployment, retry_of) if retry_of is not None else None
        same_seed = (parent is not None and parent.mode == "update"
                     and parent.snapshot_id == snapshot_id)
        if live or (deployed and not same_seed):
            raise do_envs.DoEnvError("seed_not_allowed")


# ---- task registry -------------------------------------------------------------

def launch(deployment_id: uuid.UUID) -> asyncio.Task:
    task = asyncio.create_task(_run(deployment_id), name=f"deployment-{deployment_id}")
    _tasks[deployment_id] = task

    def done(t: asyncio.Task) -> None:
        _tasks.pop(deployment_id, None)
        _cancel_requested.discard(deployment_id)
        if not t.cancelled() and t.exception() is not None:
            log.error("deployment %s task crashed: %s", deployment_id,
                      type(t.exception()).__name__)

    task.add_done_callback(done)
    return task


def is_active(deployment_id: uuid.UUID) -> bool:
    return deployment_id in _tasks


async def wait(deployment_id: uuid.UUID, timeout: float = 30.0) -> None:
    """Wait for a deployment's task, then for the other side's Update it
    started (a first go-live: _start_other_side), if any."""
    task = _tasks.get(deployment_id)
    if task is not None:
        await asyncio.wait({task}, timeout=timeout)
    follow_up = _tasks.get(_follow_ups.get(deployment_id))
    if follow_up is not None:
        await asyncio.wait({follow_up}, timeout=timeout)


def request_cancel(deployment_id: uuid.UUID) -> bool:
    """Cancel a deployment running in this process; False when none is."""
    task = _tasks.get(deployment_id)
    if task is None:
        return False
    _cancel_requested.add(deployment_id)
    return task.cancel()


async def shutdown(timeout: float = 10.0) -> None:
    """App shutdown: stop every run; each records itself interrupted."""
    tasks = list(_tasks.values())
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.wait(tasks, timeout=timeout)


async def recover_orphans() -> int:
    """Mark deployments left running by a previous process as interrupted."""
    async with get_sessionmaker()() as s:
        query = select(Deployment.id).where(Deployment.status == "running")
        if _tasks:
            query = query.where(Deployment.id.not_in(list(_tasks)))
        ids = list(await s.scalars(query))
        if not ids:
            return 0
        now = _now()
        await s.execute(update(DeploymentStep)
                        .where(DeploymentStep.deployment_id.in_(ids),
                               DeploymentStep.status == "running")
                        .values(status="interrupted", finished_at=now))
        await s.execute(update(DeploymentStep)
                        .where(DeploymentStep.deployment_id.in_(ids),
                               DeploymentStep.status == "pending")
                        .values(status="not_run"))
        await s.execute(update(Environment)
                        .where(Environment.id.in_(select(Deployment.environment_id)
                                                  .where(Deployment.id.in_(ids))),
                               Environment.status.in_(("deploying", "deleting")))
                        .values(status="failed", updated_at=now))
        taken = list(await s.scalars(select(Deployment.snapshot_id).where(
            Deployment.id.in_(ids),
            or_(Deployment.mode == "snapshot",
                and_(Deployment.mode == "teardown",
                     or_(Deployment.cloud, Deployment.bluegreen))),
            Deployment.snapshot_id.is_not(None))))
        if taken:
            await s.execute(update(Snapshot).where(Snapshot.id.in_(taken),
                                                   Snapshot.status == "pending")
                            .values(status="failed"))
        await s.execute(update(Deployment).where(Deployment.id.in_(ids))
                        .values(status="interrupted", finished_at=now, error=INTERRUPTED))
        await s.commit()
    settings = get_settings()
    for snapshot_id in taken:
        snapshots.discard_fetched(settings, snapshot_id)
    return len(ids)


async def close_orphan(deployment_id: uuid.UUID) -> None:
    """Cancel a running deployment that has no task in this process."""
    async with get_sessionmaker()() as s:
        dep = await s.get(Deployment, deployment_id)
        if dep is None or dep.status != "running":
            return
        env_id = dep.environment_id
        running = await s.scalar(select(DeploymentStep.number).where(
            DeploymentStep.deployment_id == deployment_id, DeploymentStep.status == "running"))
    await _close(deployment_id, env_id, running, step_status="cancelled",
                 dep_status="cancelled", error=CANCELLED)


async def _close(deployment_id: uuid.UUID, env_id: uuid.UUID, step_number: int | None, *,
                 step_status: str, dep_status: str, error: str, failed_step: int | None = None,
                 append_log: str = "") -> None:
    """End a deployment that didn't succeed, in a fresh session (the run's own
    session may be mid-transaction or cancelled). A snapshot job's (or a
    DigitalOcean or LAN Blue/Green Delete's) pending snapshot becomes failed (and its
    half-fetched bundle goes); any mode but a snapshot, publish or renew job
    leaves the environment failed."""
    now = _now()
    taken: uuid.UUID | None = None
    async with get_sessionmaker()() as s:
        mode, snapshot_id, cloud, bluegreen = (await s.execute(
            select(Deployment.mode, Deployment.snapshot_id, Deployment.cloud,
                   Deployment.bluegreen)
            .where(Deployment.id == deployment_id))).one()
        if step_number is not None:
            values: dict = {"status": step_status, "finished_at": now}
            if append_log:
                values["log"] = DeploymentStep.log + append_log
            await s.execute(update(DeploymentStep)
                            .where(DeploymentStep.deployment_id == deployment_id,
                                   DeploymentStep.number == step_number)
                            .values(**values))
        await s.execute(update(DeploymentStep)
                        .where(DeploymentStep.deployment_id == deployment_id,
                               DeploymentStep.status == "pending")
                        .values(status="not_run"))
        await s.execute(update(Deployment).where(Deployment.id == deployment_id)
                        .values(status=dep_status, finished_at=now, error=error,
                                failed_step=failed_step))
        if (mode == "snapshot" or (mode == "teardown" and (cloud or bluegreen))) \
                and snapshot_id is not None:
            taken = snapshot_id
            await s.execute(update(Snapshot).where(Snapshot.id == snapshot_id,
                                                   Snapshot.status == "pending")
                            .values(status="failed"))
        if mode not in KEEPS_STATUS:
            # a snapshot, publish or renew job leaves the environment as it was
            await s.execute(update(Environment).where(Environment.id == env_id)
                            .values(status="failed", updated_at=now))
        await s.commit()
    snapshots.discard_fetched(get_settings(), taken)


# ---- logs ----------------------------------------------------------------------

class _LogBuffer:
    """A step's output, redacted as it arrives (from the runner's thread)."""

    def __init__(self, redactor: Redactor):
        self._redact = redactor
        self._parts: list[str] = []
        self._size = 0
        self._lock = threading.Lock()
        self.version = 0

    def append(self, text: str) -> None:
        clean = self._redact(text)
        with self._lock:
            self._parts.append(clean)
            self._size += len(clean)
            self.version += 1
            if self._size > 2 * LOG_LIMIT:
                kept = "".join(self._parts)[-LOG_LIMIT:]
                self._parts, self._size = [kept], len(kept)

    def text(self) -> str:
        with self._lock:
            joined = "".join(self._parts)
        return self._redact(joined)[-LOG_LIMIT:]


def _step_buffer(ctx: "_Context", step: DeploymentStep) -> _LogBuffer:
    """A step's log buffer, starting with what the step's row already holds
    (the note _start_other_side puts at the top of the first step)."""
    buffer = _LogBuffer(ctx.redactor)
    if step.log:
        buffer.append(step.log)
    return buffer


async def _save_log(step_id: uuid.UUID, text: str) -> None:
    async with get_sessionmaker()() as s:
        await s.execute(update(DeploymentStep).where(DeploymentStep.id == step_id)
                        .values(log=text))
        await s.commit()


async def _flush_loop(step_id: uuid.UUID, buffer: _LogBuffer) -> None:
    seen = 0
    while True:
        await asyncio.sleep(FLUSH_SECONDS)
        if buffer.version != seen:
            seen = buffer.version
            try:
                await _save_log(step_id, buffer.text())
            # The next flush (or the final save) retries.
            except Exception as e:  # noqa: BLE001
                log.warning("couldn't save a running step's log: %s", type(e).__name__)
                seen = -1


# ---- running -------------------------------------------------------------------

@dataclass(frozen=True)
class _Context:
    target: RunTarget | None                   # None when no step runs on the host
    common: dict = field(repr=False)
    env_file_b64: str = field(repr=False)
    redactor: Redactor = field(repr=False)
    # An environment that has deployed before has a database worth keeping:
    # its pre-deploy dump must happen (dump.yml fails rather than skip it).
    dump_required: bool = False
    # It restores a snapshot: the dump refuses a database that exists but
    # isn't running (the restore would drop it unbacked).
    restores_snapshot: bool = False
    # Extra vars of the snapshot steps (restore, restore_dump, export).
    step_vars: dict = field(default_factory=dict, repr=False)
    # The restored snapshot's pepper and TOTP key: stored as the
    # environment's own once Restore snapshot succeeds.
    snapshot_keys: dict = field(default_factory=dict, repr=False)
    # Steps 12–14 and 16–17: credentials and the public services.
    publishing: publish.PublishContext | None = field(default=None, repr=False)
    # Steps 0 and 15 of a VM environment: its VM and the host's credentials.
    vm: vmsteps.VmContext | None = field(default=None, repr=False)
    # The values `redactor` hides: step 19 adds the first admin's password.
    redact_values: tuple[str, ...] = field(default=(), repr=False)
    # LAN Blue/Green Update: step 7 runs on the data VM with its own .env
    # (and step 6 starts there: _data_hba_request).
    data_target: RunTarget | None = field(default=None, repr=False)
    data_env_b64: str = field(default="", repr=False)

    def target_for(self, step_key: str) -> RunTarget | None:
        return self.data_target if step_key == "data_vm" else self.target

    def vars_for(self, step_key: str) -> dict:
        if step_key == "render":
            return {**self.common, "env_file_b64": self.env_file_b64}
        if step_key == "dump":
            return {**self.common, "dump_required": self.dump_required,
                    "restores_snapshot": self.restores_snapshot,
                    **self.step_vars.get("dump", {})}
        if step_key == "data_vm":
            return {**self.common, **self.step_vars.get("data_vm", {}),
                    "data_env_b64": self.data_env_b64}
        return {**self.common, **self.step_vars.get(step_key, {})}


async def _load_secrets(db: AsyncSession, env_id: uuid.UUID,
                        settings: Settings) -> dict[str, str]:
    rows = await db.scalars(select(EnvironmentSecret)
                            .where(EnvironmentSecret.environment_id == env_id))
    try:
        return {row.key: vault.decrypt(settings, row.value_enc) for row in rows}
    except vault.SecretsKeyMissing:
        raise PrepareError("SIRDAR_SECRETS_KEY isn't set, so Sirdar can't read this "
                           "environment's secrets.") from None
    except vault.SecretUnreadable:
        raise PrepareError("This environment's secrets don't open with the current "
                           "SIRDAR_SECRETS_KEY.") from None


async def _run_target(db: AsyncSession, cfg) -> tuple[RunTarget, str | None]:
    """The pinned host key and the client key of a host: its RunTarget and
    the private key's text (to redact). PrepareError when either is missing.
    Inside a deployment's pool the key check is its login: the connection
    stays open for the steps, so no separate connection fetches the key."""
    pool = ssh.current_pool.get()
    try:
        if pool is not None:
            _, pinned = await pool.connection(cfg, db)
        else:
            pinned = await ssh.pinned_host_key(db, cfg.host, cfg.port)
    except ssh.HostKeyUnknown:
        raise PrepareError(f"Sirdar doesn't trust {cfg.host}:{cfg.port} yet. Trust its host "
                           "key on the Deploy page, then retry.") from None
    except ssh.HostKeyMismatch:
        raise PrepareError(f"The host key of {cfg.host}:{cfg.port} changed. Check the server, "
                           "forget the old key and trust the new one, then retry.") from None
    except ConnectFailed as e:
        raise PrepareError(e.reason) from None
    try:
        client_key = await ssh.load_client_key(cfg)
    except ConnectFailed as e:
        raise PrepareError(e.reason) from None
    private_key = client_key.export_private_key("openssh").decode() if client_key else None
    target = RunTarget(
        host=cfg.host, port=cfg.port, user=cfg.user,
        known_hosts_line=known_hosts.openssh_line(cfg.host, cfg.port, pinned.public_key),
        host_key_algorithms=known_hosts.host_key_algorithms(pinned.key_type),
        password=cfg.password, private_key=private_key,
        become_password=cfg.sudo_password or cfg.password, fingerprint=pinned.fingerprint)
    return target, private_key


VM_KEY_UNREADABLE = ("Sirdar can't read its key for this environment's VM with the current "
                     "SIRDAR_SECRETS_KEY.")


@dataclass(frozen=True)
class AppEnv:
    """An environment's app .env (what step 4 writes) and the secret values
    its slot keys added (for the redactor)."""
    text: str = field(repr=False)
    extra_secrets: tuple[str, ...] = field(default=(), repr=False)


async def _env_inputs(db: AsyncSession, env: Environment, settings: Settings
                      ) -> tuple[list[EnvironmentService], dict[str, int], dict[str, str]]:
    """The environment's service rows, its ports and its stored secrets."""
    service_rows = list(await db.scalars(select(EnvironmentService)
                                         .where(EnvironmentService.environment_id == env.id)))
    ports = {**envfile.DEFAULT_PORTS, **{r.service: r.port for r in service_rows}}
    return service_rows, ports, await _load_secrets(db, env.id, settings)


async def render_app_env(db: AsyncSession, env: Environment, settings: Settings, *, sha: str,
                         slot: str | None, cloud: bool, bluegreen: bool, slot_keys: bool = True,
                         ports: dict[str, int] | None = None,
                         secrets: dict[str, str] | None = None) -> AppEnv:
    """The app .env for `sha`: the stored secrets, the apps and mail, the
    Switchyard STACK_HOSTS_IP and, with slot_keys, a DigitalOcean slot's or
    a LAN Blue/Green app VM's keys. The pipeline passes the ports and the
    secrets it already holds (a snapshot restore's keys among them); the
    .env download leaves them out and they are read here. PrepareError
    carries our own copy."""
    if ports is None or secrets is None:
        _, ports, secrets = await _env_inputs(db, env, settings)
    found: list[str] = []
    # every render (Update, Reset, Restore backup, Roll back; any target)
    # carries the apps and mail, and the devices secrets while it runs
    try:
        extra: dict[str, str] = app_rules.env_extra(env, secrets)
    except app_rules.AppsError as e:
        raise PrepareError("Sirdar couldn't write this environment's .env: missing secrets: "
                           f"{', '.join(e.extra['missing'])}.") from None
    god_mode = settings.god_mode_words.get_secret_value()
    if god_mode:
        if not envfile.SECRET_VALUE_RE.fullmatch(god_mode):
            raise PrepareError("SIRDAR_GOD_MODE_WORDS has a character the .env can't hold: "
                               "use letters, digits and commas, no spaces or quotes.")
        extra[envfile.GOD_MODE_KEY] = god_mode
        found.append(god_mode)
    if env.proxy == "switchyard":
        # Switchyard isn't at the proxy IP on the LAN: inside the containers the
        # public names go to the public IP, as visitors' do (the router sends
        # 443 on to Switchyard).
        cloudflare = await integrations.load_cloudflare(db, settings)
        if cloudflare is not None:
            extra["STACK_HOSTS_IP"] = cloudflare.public_ip
    if cloud and slot_keys:
        try:
            cloud_extra, cloud_secrets = await do_envs.env_extra(db, settings, env, slot,
                                                                 secrets)
            extra |= cloud_extra
        except do_envs.DoEnvError as e:
            missing_keys = e.extra.get("missing") or []
            if missing_keys == ["renewal token"]:  # the account's, not something step 0 builds
                raise PrepareError("The DigitalOcean account has no renewal token (the token "
                                   "droplets renew their certificate with). Add it in Settings "
                                   "› Integrations, then retry.") from None
            missing = ", ".join(missing_keys)
            tail = (" Add the account's renewal token in Settings › Integrations too."
                    if "renewal token" in missing_keys else "")
            raise PrepareError(f"This environment isn't fully built yet (missing: {missing}). "
                               f"Retry from step 0 (Prepare DigitalOcean).{tail}") from None
        except (vault.SecretsKeyMissing, vault.SecretUnreadable):
            raise PrepareError("Sirdar can't read this environment's DigitalOcean secrets "
                               "with the current SIRDAR_SECRETS_KEY.") from None
        found += cloud_secrets
    if bluegreen and slot_keys:
        try:
            lan_extra, lan_secrets = await lan_slots.env_extra(db, env, secrets)
            extra |= lan_extra
        except do_envs.DoEnvError:
            raise PrepareError("This environment's data VM isn't recorded. Retry from step 0 "
                               "(Prepare VM).") from None
        found += lan_secrets
    try:
        text = envfile.render_env(envfile.EnvConfig(
            name=env.name, domain=env.base_domain, image_tag=envfile.image_tag(sha),
            proxy_ip=env.proxy_ip, bind_ip=env.bind_ip, ports=ports,
            keep_dumps=env.keep_dumps, spaces_bucket=env.spaces_bucket,
            log_level=env.log_level, api_mode=envfile.api_mode(env.type), secrets=secrets,
            extra=extra))
    except envfile.RenderError as e:
        raise PrepareError(f"Sirdar couldn't write this environment's .env: {e.reason}.") \
            from None
    return AppEnv(text=text, extra_secrets=tuple(found))


class EnvFileNotDeployed(Exception):
    """The environment has never deployed: no commit names its image."""


async def current_env_file(db: AsyncSession, env: Environment, settings: Settings) -> str:
    """The app .env the environment runs now, for the .env download: its
    commit (current_sha) and today's record. DigitalOcean and LAN Blue/Green
    render the active slot's (the first slot's while none is active), with
    its own keys, as that slot's Update wrote them. EnvFileNotDeployed
    without a commit; PrepareError (our copy) when it can't be built."""
    if not env.current_sha:
        raise EnvFileNotDeployed
    cloud = env.target_id == targets.DO_TARGET
    bluegreen = lan_slots.is_bluegreen(env)
    slot = None
    if cloud or bluegreen:
        slot = env.active_slot or (env.slots[0] if env.slots else None)
        if slot is None:
            raise EnvFileNotDeployed
    app_env = await render_app_env(db, env, settings, sha=env.current_sha, slot=slot,
                                   cloud=cloud, bluegreen=bluegreen)
    return app_env.text


async def _prepare(db: AsyncSession, env: Environment, dep: Deployment, settings: Settings, *,
                   needs_host: bool = True, more_secrets: tuple[str, ...] = ()) -> _Context:
    """Everything the steps need. Without host steps (a publish job, or a
    retry of only steps 12–14 or 16–17) there is no target to connect to:
    only the redactor is built. more_secrets: the integration credentials."""
    if not needs_host:
        return _Context(target=None, common={"env_name": env.name}, env_file_b64="",
                        redactor=Redactor(_redaction_values(more_secrets)))
    if not dep.sha and dep.mode not in REMOVING_MODES:   # the .env names the commit's image
        raise PrepareError(NO_COMMIT_ACTIVATE if dep.mode == "activate" else NO_COMMIT)
    try:
        # DigitalOcean and LAN Blue/Green: the slot this deployment works on
        # (an Update targets the idle slot), not the active one.
        cfg = await vms.host_config(db, settings, env,
                                    slot=dep.slot if (dep.cloud or dep.bluegreen) else None)
    except (vault.SecretsKeyMissing, vault.SecretUnreadable):
        raise PrepareError(VM_KEY_UNREADABLE) from None
    if cfg is None and targets.is_built_target(env.target_id):
        if env.target_id == targets.DO_TARGET:
            raise PrepareError("This environment's droplet has no address yet. Retry from "
                               "step 0 (Prepare DigitalOcean).")
        if dep.bluegreen and dep.slot:
            raise PrepareError(f"This environment's {dep.slot} VM has no address yet. Retry "
                               "from step 0 (Prepare VM).")
        if dep.bluegreen:
            raise PrepareError("This environment's app VM has no address yet. Retry from "
                               "step 0 (Prepare VM).")
        raise PrepareError("This environment's VM has no address yet. Retry from step 0 "
                           "(Prepare VM).")
    if cfg is None:
        raise PrepareError("This environment's SSH target isn't configured any more. "
                           "Pick another target, then retry.")
    target, private_key = await _run_target(db, cfg)
    if "devices" in env.apps:
        # Devices turned on before Sirdar made its secrets: make the missing
        # ones now (a stored one is never replaced). The caller commits them
        # with this context, before any step writes the .env.
        try:
            await environments.ensure_devices_secrets(db, settings, env)
        except environments.EnvError as e:
            if e.code != "secrets_key_missing":
                raise
            raise PrepareError("SIRDAR_SECRETS_KEY isn't set, so Sirdar can't make this "
                               "environment's devices secrets.") from None
    service_rows, ports, secrets = await _env_inputs(db, env, settings)
    step_vars, snapshot_keys, extra_secrets = await _snapshot_vars(db, env, dep, settings,
                                                                   secrets, ports=ports)
    secrets = {**secrets, **snapshot_keys}
    if dep.cloud:
        # Read again here, not only at the start: step 0 may have just made
        # the Spaces secret and the doadmin password.
        extra_secrets = [*extra_secrets, *await do_envs.secret_values(db, settings, env)]
    # Only Update renders a DigitalOcean or Blue/Green slot's own keys.
    app_env = await render_app_env(db, env, settings, sha=dep.sha, slot=dep.slot,
                                   cloud=dep.cloud, bluegreen=dep.bluegreen,
                                   slot_keys=dep.mode == "update", ports=ports,
                                   secrets=secrets)
    extra_secrets = [*extra_secrets, *app_env.extra_secrets]
    data_target: RunTarget | None = None
    data_b64, data_key = "", None
    if dep.bluegreen and dep.mode == "update":       # only Update renders .env
        try:
            data_cfg = await vms.host_config(db, settings, env, role=vms.DATA)
        except (vault.SecretsKeyMissing, vault.SecretUnreadable):
            raise PrepareError(VM_KEY_UNREADABLE) from None
        if data_cfg is None:
            raise PrepareError("This environment's data VM has no address yet. Retry from "
                               "step 0 (Prepare VM).")
        data_target, data_key = await _run_target(db, data_cfg)
        machines = await vms.machines(db, env)
        try:
            data_text = envfile.render_data_env(envfile.DataEnvConfig(
                name=env.name, domain=env.base_domain, bind_ip=env.bind_ip,
                spaces_port=ports["spaces"], mailpit_port=ports["mailpit"],
                keep_dumps=env.keep_dumps, spaces_bucket=env.spaces_bucket,
                db_port=lan_slots.DB_PORT, allow=tuple(lan_slots.app_ips(machines)),
                secrets=secrets))
        except envfile.RenderError as e:
            raise PrepareError(f"Sirdar couldn't write this environment's .env: {e.reason}.") \
                from None
        data_b64 = base64.b64encode(data_text.encode()).decode()
        step_vars["data_vm"] = await lan_slots.data_vars(db, env, ports)
    if dep.bluegreen:
        # The first deploy builds the shared database: nothing to dump yet.
        step_vars["dump"] = {"data_new": not await lan_slots.ran(db, env)}
    # Step 20: the Learning space only where the learning site and the wiki run.
    step_vars["seed"] = {"seed_learning": "learn" in env.apps and "wiki" in env.apps}
    # Step 13: with Learning off, refuse a slot whose commit predates hiding
    # it (Activate runs no render).
    step_vars["slot_smoke"] = {"env_apps": list(env.apps or ())}
    env_b64 = base64.b64encode(app_env.text.encode()).decode()
    folder = envfile.env_dir(env.name)
    if dep.bluegreen:
        # The slot smoke test's names, each at its own port on the app VM
        # (no Caddy); spaces lives on the data VM.
        # (no home: the app VM has no redirect; NPM makes it)
        hosts = [{"service": r.service, "hostname": r.hostname,
                  "path": smoke.PATHS.get(r.service, "/"), "port": r.port}
                 for r in service_rows if r.hostname and r.service not in ("spaces", home.HOME)
                 and app_rules.is_public(env, r.service)]
    elif dep.cloud:
        # no spaces (objects live in Spaces; Caddy has no route for it)
        hosts = [{"service": s, "hostname": f"{s}.{env.base_domain}",
                  "path": smoke.PATHS.get(s, "/")} for s in certs.PUBLIC_SERVICES
                 if app_rules.is_public(env, s)]
    else:
        hosts = []
    common = {"env_name": env.name, "env_dir": folder, "repo_url": settings.deploy_repo_url,
              "sha": dep.sha, "ss_stack": f"{folder}/repo/deploy/stack/ss-stack",
              "min_disk_gb": ssh.MIN_DISK_GB, "min_memory_mb": MIN_MEMORY_MB,
              "external_data": dep.cloud or dep.bluegreen, "block_metadata": dep.cloud,
              "public_hosts": hosts}
    redact_values = tuple(_redaction_values([*secrets.values(), env_b64, cfg.password,
                                             cfg.passphrase, cfg.sudo_password, private_key,
                                             data_b64, data_key,
                                             *extra_secrets, *more_secrets]))
    return _Context(target=target, common=common, env_file_b64=env_b64,
                    redactor=Redactor(redact_values), redact_values=redact_values,
                    dump_required=env.current_sha is not None,
                    restores_snapshot=restores(dep.mode, dep.snapshot_id), step_vars=step_vars,
                    snapshot_keys=snapshot_keys, data_target=data_target,
                    data_env_b64=data_b64)


async def _with_first_admin(db: AsyncSession, settings: Settings, env_id: uuid.UUID,
                            ctx: _Context) -> _Context:
    """Step 19's vars (the typed password only there) and a redactor that
    hides that password too. vault errors propagate."""
    admin_vars, admin_secrets = await first_admins.step_vars(db, settings, env_id)
    values = (*ctx.redact_values, *_redaction_values(admin_secrets))
    return replace(ctx, step_vars={**ctx.step_vars, "first_admin": admin_vars},
                   redactor=Redactor(values), redact_values=values)


def _without_first_admin(ctx: _Context, kept_values: tuple[str, ...]) -> _Context:
    """Step 19 is over: its vars and the plaintext in the redaction list go.
    The compiled redactor stays as it is, so it still masks the password in
    anything a later step prints."""
    return replace(ctx, step_vars={k: v for k, v in ctx.step_vars.items()
                                   if k != "first_admin"},
                   redact_values=kept_values)


async def _snapshot_vars(db: AsyncSession, env: Environment, dep: Deployment,
                         settings: Settings, secrets: dict[str, str], *,
                         ports: dict[str, int] | None = None
                         ) -> tuple[dict, dict[str, str], list[str]]:
    """(per-step vars, the restored snapshot's keys, more values to redact)."""
    step_vars: dict[str, dict] = {}
    keys: dict[str, str] = {}
    extra: list[str] = []
    snap = await db.get(Snapshot, dep.snapshot_id) if dep.snapshot_id else None
    try:
        if restores(dep.mode, dep.snapshot_id):
            if snap is None or snap.status != "ready":
                raise PrepareError("The snapshot this deployment restores is gone. Start a "
                                   "new deployment.")
            keys = await asyncio.to_thread(snapshots.read_keys, settings, snap)
            step_vars["restore"] = {
                "bundle_path": str(snapshots.bundle_path(settings, snap)),
                "bundle_tool": snapshots.BUNDLE_TOOL,
                "snapshot_revision": snap.alembic_revision,
                "api_image": f"serversherpa-api:{envfile.image_tag(dep.sha)}"}
            # Reset data refuses a too-new snapshot before it wipes anything.
            step_vars["reset"] = {"snapshot_revision": snap.alembic_revision}
        if _exports_now(dep):
            if snap is None or snap.status != "pending":
                raise PrepareError("This snapshot job's record is gone. Take the snapshot "
                                   "again.")
            await asyncio.to_thread(snapshots.ensure_dirs, settings)
            token = snapshots.encrypt_keys(settings, secrets)
            token_b64 = base64.b64encode(token).decode()
            extra += [token.decode(), token_b64]
            image_tag = env.image_tag
            if dep.cloud or dep.bluegreen:
                # Each droplet (app VM) runs its own image: the slot's, not
                # the environment's (the active slot's, or none).
                slot = dep.slot or env.active_slot or (env.slots[0] if env.slots else None)
                row = await db.get(DoSlot if dep.cloud else VmSlot, (env.id, slot),
                                   populate_existing=True) if slot else None
                image_tag = row.image_tag if row is not None else None
                if not image_tag:
                    raise PrepareError(f"The {slot or 'environment'} slot has never run a "
                                       "deploy, so there is no image to take the snapshot "
                                       "with. Pick a deployed slot, or delete without a "
                                       "snapshot.")
            step_vars["export"] = {
                "snapshot_dest": str(snapshots.fetched_path(settings, snap.id)),
                "bundle_tool": snapshots.BUNDLE_TOOL, "keys_enc_b64": token_b64,
                "api_image": f"serversherpa-api:{image_tag}",
                "spaces_bucket": env.spaces_bucket}
    except snapshots.SnapshotError as e:
        raise PrepareError(e.reason) from None
    if dep.restore_dump:
        step_vars["restore_dump"] = {"dump_name": dep.restore_dump}
    if dep.cloud:
        # The managed database and the Spaces bucket (the secret comes from
        # the droplet's .env).
        row = await do_envs.get(db, env.id)
        if row is not None:
            external = {"external_data": True, "spaces_endpoint": spaces.endpoint(row.region),
                        "spaces_key_id": row.spaces_key_id or "", "spaces_region": row.region}
            for key in ("export", "restore"):
                if key in step_vars:
                    step_vars[key] |= external
    elif dep.bluegreen and ("export" in step_vars or "restore" in step_vars):
        # The data VM's database (the app VM's .env) and its object storage,
        # reached directly on the LAN (the app VMs are allowed in).
        spaces_port = (ports or envfile.DEFAULT_PORTS)["spaces"]
        host = lan_slots.data_ip(await vms.machines(db, env))
        external = {"external_data": True, "spaces_endpoint": f"http://{host}:{spaces_port}",
                    "spaces_key_id": "serversherpa", "spaces_region": "us-east-1"}
        for key in ("export", "restore"):
            if key in step_vars:
                step_vars[key] |= external
    return step_vars, keys, extra


async def _keep_snapshot_keys(db: AsyncSession, env_id: uuid.UUID, settings: Settings,
                              keys: dict[str, str]) -> None:
    """After a restore the environment runs on the snapshot's pepper and TOTP
    key: store them as its own, so later deploys render them."""
    for key, value in keys.items():
        row = await db.get(EnvironmentSecret, (env_id, key))
        if row is None:
            db.add(EnvironmentSecret(environment_id=env_id, key=key,
                                     value_enc=vault.encrypt(settings, value)))
        else:
            row.value_enc, row.updated_at = vault.encrypt(settings, value), _now()


IN_PLACE_NOTE = "The droplet already runs the new commit; retry {step}."


def _ran_in_place(env: Environment, dep: Deployment, key: str) -> bool:
    """A one-slot DigitalOcean Update that failed after up (its slot smoke
    test, Switch traffic or Seed starter content): the only droplet already
    runs the new commit."""
    return (dep.cloud and dep.mode == "update" and dep.slot is not None
            and len(env.slots or ()) == 1 and key in ("slot_smoke", "go_live", "seed"))


async def _prepare_forced(db: AsyncSession, env: Environment, dep: Deployment,
                          settings: Settings, runs: set[str], first: DeploymentStep):
    """A forced Delete's contexts. Each kind of step whose context can't be
    built (the host doesn't answer, credentials that can't be read) is
    skipped later, with the reason, instead of failing the run. The SSH
    connection _prepare opens is the host steps' reachability probe: an
    unreachable host costs its connect timeout and retries (about two
    minutes), never a playbook's 30-minute timeout."""
    unavailable: dict[str, str] = {}
    publishing = vm_ctx = None
    if "python" in runs:
        try:
            publishing = await publish.prepare(db, env, settings)
        except publish.PublishError as e:
            unavailable["python"] = e.reason
    if publishing is not None and dep.bluegreen:
        publishing = replace(publishing, slot=dep.slot)
    if "vm" in runs:
        try:
            vm_ctx = await vmsteps.prepare(db, env, dep, settings)
        except vmsteps.VmPrepareError as e:
            unavailable["vm"] = e.reason
    more = (*(publishing.secret_values if publishing else ()),
            *(vm_ctx.secret_values if vm_ctx else ()))
    if dep.cloud:
        more = (*more, *await do_envs.secret_values(db, settings, env))
    ctx = None
    if "ansible" in runs and STEPS_BY_KEY[first.key].runs != "vm":
        try:
            ctx = await _prepare(db, env, dep, settings, more_secrets=more)
        except PrepareError as e:
            unavailable["ansible"] = e.reason
    if ctx is None:
        ctx = await _prepare(db, env, dep, settings, needs_host=False, more_secrets=more)
    return publishing, vm_ctx, ctx, more, unavailable


async def _force_skip(db: AsyncSession, step: DeploymentStep, text: str) -> None:
    """A forced Delete's failed step: its log says it was skipped."""
    step.status, step.finished_at = "failed", _now()
    await db.execute(update(DeploymentStep).where(DeploymentStep.id == step.id)
                     .values(log=DeploymentStep.log + text))
    await db.commit()


async def _skipped_in_chain(db: AsyncSession, dep: Deployment) -> list[tuple[int, str, str]]:
    """The steps a forced Delete and the attempts it retries left skipped:
    walked oldest first, each step's last outcome counts (a retry that ran
    a skipped step again drops it). In a forced Delete that got this far,
    a failed step is one that was skipped."""
    chain: list[uuid.UUID] = []
    at: uuid.UUID | None = dep.id
    while at is not None and at not in chain:
        chain.append(at)
        at = await db.scalar(select(Deployment.retry_of).where(Deployment.id == at))
    last: dict[int, tuple[str, str, str]] = {}
    for dep_id in reversed(chain):
        rows = await db.execute(select(DeploymentStep.number, DeploymentStep.key,
                                       DeploymentStep.name, DeploymentStep.status)
                                .where(DeploymentStep.deployment_id == dep_id,
                                       DeploymentStep.status.in_(("succeeded", "failed"))))
        for number, key, name, status in rows:
            last[number] = (key, name, status)
    return [(number, key, name) for number, (key, name, status) in sorted(last.items())
            if status == "failed"]


async def _force_finish(db: AsyncSession, env: Environment, dep: Deployment,
                        steps: list[DeploymentStep],
                        skipped: list[tuple[int, str, str]]) -> list[str]:
    """What a forced Delete may leave behind: every skipped step (of its
    retry chain too; `skipped` is this attempt's, kept for callers), every
    record Sirdar made and still holds (a removal that failed), the VMs of
    a Destroy VM that was skipped, and every DigitalOcean resource still
    recorded. They end the last step's log (committed before the
    environment goes) and the audit row; the DigitalOcean rows are
    forgotten, so the environment can go."""
    skipped = await _skipped_in_chain(db, dep)
    left = [f"Step {number} ({name}) was skipped." for number, _, name in skipped]
    records = list(await db.scalars(select(ManagedRecord).where(
        ManagedRecord.environment_id == env.id, ManagedRecord.origin == "created")))
    kinds = list(_RECORD_LABELS)
    records.sort(key=lambda r: (kinds.index(r.kind) if r.kind in kinds else len(kinds), r.name))
    left += [f"{_RECORD_LABELS.get(r.kind, r.kind)} {r.name}" for r in records]
    if any(key == "destroy" for _, key, _ in skipped):
        label = _VM_LABELS.get(env.target_id, "")
        left += [f"{label} VM {m.name}".lstrip() for m in await vms.machines(db, env)
                 if vms.stage(m) != "none"]
    resources = await db.scalars(select(DoResource).where(DoResource.environment_id == env.id)
                                 .order_by(DoResource.kind, DoResource.name))
    left += [f"DigitalOcean {_DO_LABELS.get(r.kind, r.kind)} {r.name}" for r in resources]
    text = (FORCE_LEFT_BEHIND.format(name=env.name) + "".join(f"- {line}\n" for line in left)
            if left else FORCE_NOTHING_LEFT)
    await db.execute(update(DeploymentStep).where(DeploymentStep.id == steps[-1].id)
                     .values(log=DeploymentStep.log + text))
    await db.commit()
    # do_resources is ON DELETE RESTRICT; each row went into the list above.
    await db.execute(delete(DoResource).where(DoResource.environment_id == env.id))
    return left


async def _seeded_failed(deployment_id: uuid.UUID, env_id: uuid.UUID) -> None:
    """Step 20 runs last, after the stack is up and traffic moved: when it
    fails the environment records the commit it serves as a success would
    (do_envs/lan_slots.after_success, or the plain current_sha), so a later
    Update takes its pre-deploy dump. Its status stays failed, and Retry
    runs step 20 again."""
    async with get_sessionmaker()() as s:
        dep = await s.get(Deployment, deployment_id)
        env = await s.get(Environment, env_id)
        if dep is None or env is None:
            return
        status = env.status
        if dep.cloud or dep.bluegreen:
            try:
                await (do_envs if dep.cloud else lan_slots).after_success(s, env, dep)
            except do_envs.DoEnvError as e:
                # The slot emptied meanwhile: nothing to record. The
                # deployment stays failed, closed once.
                log.warning("deployment %s: step 20 failed and %s", deployment_id, e.code)
                return
        else:
            env.current_sha, env.image_tag = dep.sha, envfile.image_tag(dep.sha)
        env.status, env.updated_at = status, _now()
        await s.commit()


async def _serving(env_id: uuid.UUID, sha: str) -> None:
    """The environment's commit is the one its only droplet runs."""
    async with get_sessionmaker()() as s:
        await s.execute(update(Environment).where(Environment.id == env_id)
                        .values(current_sha=sha, image_tag=envfile.image_tag(sha),
                                updated_at=_now()))
        await s.commit()


def _failure_reason(step: DeploymentStep, result: RunResult, *,
                    bluegreen: bool = False) -> str:
    if result.status == "timeout":
        minutes = timeout_of(step.key, bluegreen=bluegreen) // 60
        return f"Step {step.number} ({step.name}) timed out after {minutes} minutes."
    return f"Step {step.number} ({step.name}) failed. See its log."


async def _mark_running(db: AsyncSession, step: DeploymentStep) -> None:
    step.status, step.started_at = "running", _now()
    await db.commit()


# LAN Blue/Green step 6, first on the data VM: dump.yml with data_hba (this
# commit's ss-stack hba). An Update to an older commit ran that commit's
# ss-stack data (step 7), which may have written pg_hba.conf without the
# devices database's lines; this run puts them back before the slot's app VM
# dumps that database, while step 7 still comes after the dump. The step
# numbers stay as they are, so "Retry from step N" means what it did.
DATA_HBA_STEP = "dump_hba"
DATA_HBA_TIMEOUT = 10 * 60
DATA_HBA_FIRST = "On the data VM first: its pg_hba.conf, as this commit's ss-stack writes it.\n"
DATA_HBA_THEN = "Then the dump, on the app VM.\n"


def _data_hba_request(ctx: _Context, step: DeploymentStep,
                      control_dir: ControlDir | None) -> RunRequest | None:
    """The data VM's part of a Blue/Green Update's step 6, or None: not
    Blue/Green, or a data VM this deploy builds (no dump, no checkout yet)."""
    if step.key != "dump" or ctx.data_target is None:
        return None
    if ctx.step_vars.get("dump", {}).get("data_new", True):
        return None
    return RunRequest(step=DATA_HBA_STEP, playbook=STEPS_BY_KEY["dump"].playbook,
                      target=ctx.data_target, timeout=DATA_HBA_TIMEOUT,
                      extravars={**ctx.common, "data_hba": True}, control_dir=control_dir)


async def _run_step(runner: Runner, ctx: _Context, step: DeploymentStep, *,
                    control_dir: ControlDir | None = None) -> RunResult:
    definition = STEPS_BY_KEY[step.key]
    buffer = _step_buffer(ctx, step)
    flusher = asyncio.create_task(_flush_loop(step.id, buffer))
    try:
        first = _data_hba_request(ctx, step, control_dir)
        if first is not None:
            buffer.append(DATA_HBA_FIRST)
            result = await runner.run(first, buffer.append)
            if result.status != "successful":
                return result
            buffer.append(DATA_HBA_THEN)
        return await runner.run(
            RunRequest(step=step.key, playbook=definition.playbook,
                       target=ctx.target_for(step.key),
                       timeout=definition.timeout, extravars=ctx.vars_for(step.key),
                       control_dir=control_dir),
            buffer.append)
    except asyncio.CancelledError:
        raise
    except RunnerDirUnwritable:
        log.error("deploy step %s couldn't write the runner folder", step.key)
        buffer.append(RUNNER_DIR_UNWRITABLE + "\n")
        return RunResult(status="failed", rc=-1)
    # A failed step, never the exception text.
    except Exception as e:  # noqa: BLE001
        log.error("deploy step %s couldn't run: %s", step.key, type(e).__name__)
        buffer.append(UNEXPECTED + "\n")
        return RunResult(status="failed", rc=-1)
    finally:
        flusher.cancel()
        with suppress(asyncio.CancelledError):
            await flusher
        await _save_log(step.id, buffer.text())


async def _run_python_step(publisher: publish.Publisher, ctx: _Context,
                           step: DeploymentStep) -> RunResult:
    """A step that runs in Sirdar: the same log handling as a playbook. A
    StepFailed reason ends the log; any other error shows only our copy.
    Cancel (and shutdown's interrupt) propagates like an Ansible step's."""
    definition = STEPS_BY_KEY[step.key]
    buffer = _step_buffer(ctx, step)
    flusher = asyncio.create_task(_flush_loop(step.id, buffer))
    try:
        await asyncio.wait_for(publisher.run(step.key, ctx.publishing, buffer.append),
                               definition.timeout)
        return RunResult(status="successful", rc=0)
    except asyncio.CancelledError:
        raise
    except TimeoutError:
        return RunResult(status="timeout", rc=-1)
    except publish.StepFailed as e:
        buffer.append(e.reason + "\n")
        return RunResult(status="failed", rc=1)
    # A failed step, never the exception text.
    except Exception as e:  # noqa: BLE001
        log.error("deploy step %s couldn't run: %s", step.key, type(e).__name__)
        buffer.append(UNEXPECTED + "\n")
        return RunResult(status="failed", rc=-1)
    finally:
        flusher.cancel()
        with suppress(asyncio.CancelledError):
            await flusher
        await _save_log(step.id, buffer.text())


async def _run_vm_step(provisioner: provision.Provisioner, ctx: _Context,
                       step: DeploymentStep, *, timeout: int | None = None) -> RunResult:
    """Step 0 or 15 of a VM environment, in Sirdar: a publish step's log
    handling, plus what step 0 found out (the resolved commit, the VM
    snapshot) in the result's data. timeout: the step's own by default."""
    definition = STEPS_BY_KEY[step.key]
    buffer = _step_buffer(ctx, step)
    flusher = asyncio.create_task(_flush_loop(step.id, buffer))
    try:
        outcome = await asyncio.wait_for(provisioner.run(step.key, ctx.vm, buffer.append),
                                         timeout or definition.timeout)
        return RunResult(status="successful", rc=0,
                         data={"sha": outcome.sha, "vm_snapshot": outcome.vm_snapshot})
    except asyncio.CancelledError:
        raise
    except TimeoutError:
        return RunResult(status="timeout", rc=-1)
    except publish.StepFailed as e:
        buffer.append(e.reason + "\n")
        return RunResult(status="failed", rc=1)
    # A failed step, never the exception text.
    except Exception as e:  # noqa: BLE001
        log.error("deploy step %s couldn't run: %s", step.key, type(e).__name__)
        buffer.append(UNEXPECTED + "\n")
        return RunResult(status="failed", rc=-1)
    finally:
        flusher.cancel()
        with suppress(asyncio.CancelledError):
            await flusher
        await _save_log(step.id, buffer.text())


@asynccontextmanager
async def _connections(deployment_id: uuid.UUID) -> AsyncIterator[ControlDir | None]:
    """What a deployment holds open: one SSH pool (run_command and the key
    checks share its connections) and one control folder (each host's
    Ansible runs share one SSH connection). Both close when the deployment
    ends, however it ends. A folder that can't be made only costs sharing."""
    async with ssh.SshPool() as pool:
        with ssh.using_pool(pool):
            try:
                # Not awaited: a cancel here would skip _run's handler.
                control = ControlDir.open()
            except OSError:
                log.warning("deployment %s runs Ansible without a shared SSH connection",
                            deployment_id)
                control = None
            try:
                yield control
            finally:
                if control is not None:
                    await asyncio.to_thread(control.close)


async def _run(deployment_id: uuid.UUID) -> None:
    current: int | None = None                 # number of the step in progress
    env_id: uuid.UUID | None = None
    # Force delete: the kinds of step that can't start (and why), and the
    # steps skipped, as (number, key, name).
    unavailable: dict[str, str] = {}
    skipped: list[tuple[int, str, str]] = []
    succeeded = False
    # The connections close after the step work and its cleanup, before the
    # database session.
    async with get_sessionmaker()() as db, _connections(deployment_id) as control_dir:
        try:
            dep = await db.get(Deployment, deployment_id)
            env = await db.get(Environment, dep.environment_id)
            env_id = env.id
            steps = list(await db.scalars(
                select(DeploymentStep).where(DeploymentStep.deployment_id == deployment_id)
                .order_by(DeploymentStep.number)))
            todo = [s for s in steps if s.status == "pending"]
            if todo:
                settings = get_settings()
                current = todo[0].number
                await _mark_running(db, todo[0])
                runs = {STEPS_BY_KEY[s.key].runs for s in todo}
                try:
                    if dep.force:
                        publishing, vm_ctx, ctx, more, unavailable = await _prepare_forced(
                            db, env, dep, settings, runs, todo[0])
                        blocked = next((s for s in todo if s.key in FORCE_NEVER_SKIPPED
                                        and STEPS_BY_KEY[s.key].runs in unavailable), None)
                        if blocked is not None:
                            # DNS can't be removed, so nothing is removed before it
                            # (a VM or droplet destroyed first would free its address).
                            why = unavailable[STEPS_BY_KEY[blocked.key].runs]
                            if todo[0].id != blocked.id:
                                todo[0].status, todo[0].started_at = "pending", None
                            current = blocked.number
                            await db.commit()
                            await _close(deployment_id, env_id, current, step_status="failed",
                                         dep_status="failed", error=f"{why} {FORCE_DNS_NOTE}",
                                         failed_step=current,
                                         append_log=f"{why}\n{FORCE_DNS_NOTE}\n")
                            return
                    else:
                        publishing = (await publish.prepare(db, env, settings)
                                      if "python" in runs else None)
                        if publishing is not None and dep.bluegreen:
                            # 14 Switch traffic moves the proxy hosts to this slot.
                            publishing = replace(publishing, slot=dep.slot)
                        vm_ctx = (await vmsteps.prepare(db, env, dep, settings)
                                  if "vm" in runs else None)
                        more = (*(publishing.secret_values if publishing else ()),
                                *(vm_ctx.secret_values if vm_ctx else ()))
                        if dep.cloud:
                            # The renewal token, Spaces secret, doadmin password and
                            # ACME key aren't all in the DigitalOcean context.
                            more = (*more, *await do_envs.secret_values(db, settings, env))
                        # Step 0 first: the SSH host is prepared once the VM is up.
                        host_now = "ansible" in runs and STEPS_BY_KEY[todo[0].key].runs != "vm"
                        ctx = await _prepare(db, env, dep, settings, needs_host=host_now,
                                             more_secrets=more)
                except (PrepareError, publish.PublishError, vmsteps.VmPrepareError) as e:
                    await db.rollback()
                    await _close(deployment_id, env_id, current, step_status="failed",
                                 dep_status="failed", error=e.reason, failed_step=current,
                                 append_log=e.reason + "\n")
                    return
                # End _prepare's read transaction: step 1 must not hold a
                # connection idle in a transaction for its whole timeout.
                ctx = replace(ctx, publishing=publishing, vm=vm_ctx)
                await db.commit()
                runner = make_runner(settings)
                publisher = make_publisher(settings)
                provisioner = make_provisioner(settings) if vm_ctx is not None else None
                for step in todo:
                    current = step.number
                    if step.status != "running":
                        await _mark_running(db, step)
                    runs_on = STEPS_BY_KEY[step.key].runs
                    if runs_on in unavailable and step.key in FORCE_NEVER_SKIPPED:
                        reason = f"{unavailable[runs_on]} {FORCE_DNS_NOTE}"
                        await db.rollback()
                        await _close(deployment_id, env_id, current, step_status="failed",
                                     dep_status="failed", error=reason, failed_step=current,
                                     append_log=f"{unavailable[runs_on]}\n{FORCE_DNS_NOTE}\n")
                        return
                    if runs_on in unavailable:
                        # Force delete: this kind of step can't start (the host
                        # didn't answer, or its credentials can't be read).
                        await _force_skip(db, step, unavailable[runs_on] + "\n"
                                          + FORCE_SKIPPED.format(number=step.number,
                                                                 name=step.name,
                                                                 why="couldn't start"))
                        skipped.append((step.number, step.key, step.name))
                        continue
                    if runs_on == "ansible" and ctx.target is None:
                        try:
                            host = await _prepare(db, env, dep, settings, more_secrets=more)
                        except PrepareError as e:
                            if dep.force:
                                unavailable["ansible"] = e.reason
                                await _force_skip(db, step, e.reason + "\n" + FORCE_SKIPPED
                                                  .format(number=step.number, name=step.name,
                                                          why="couldn't start"))
                                skipped.append((step.number, step.key, step.name))
                                continue
                            await db.rollback()
                            await _close(deployment_id, env_id, current, step_status="failed",
                                         dep_status="failed", error=e.reason,
                                         failed_step=current, append_log=e.reason + "\n")
                            return
                        ctx = replace(host, publishing=ctx.publishing, vm=ctx.vm)
                        await db.commit()
                    if step.key == "dump" and dep.dump_path:
                        # Never replace the chain's first pre-deploy dump.
                        name = PurePosixPath(dep.dump_path).name
                        await _save_log(step.id, f"{KEPT_DUMP}: {name}\n")
                        step.status, step.finished_at = "succeeded", _now()
                        await db.commit()
                        continue
                    if step.key == "first_admin":
                        if not await first_admins.pending(db, env.id):
                            # Done by an earlier attempt (or the record was removed).
                            await _save_log(step.id, first_admins.ALREADY_CREATED)
                            step.status, step.finished_at = "succeeded", _now()
                            await db.commit()
                            continue
                        # Read when the step starts: a retry uses the record as
                        # the last PUT …/first-admin left it (the route refuses
                        # a PUT while a deployment runs). A canceled step 19 may
                        # leave bootstrap-admin running on the host; a retry
                        # then sees exit 10 (it finished) or 6, never a second
                        # account.
                        kept_values = ctx.redact_values
                        try:
                            ctx = await _with_first_admin(db, settings, env.id, ctx)
                        except (vault.SecretsKeyMissing, vault.SecretUnreadable):
                            await db.rollback()
                            await _close(deployment_id, env_id, current, step_status="failed",
                                         dep_status="failed", error=FIRST_ADMIN_UNREADABLE,
                                         failed_step=current,
                                         append_log=FIRST_ADMIN_UNREADABLE + "\n")
                            return
                        await db.commit()
                    if runs_on == "python":
                        if ctx.publishing is not None:
                            # Step 0 may have moved the services to the new VM's
                            # address since the context was built.
                            ctx = replace(ctx, publishing=replace(
                                ctx.publishing, services=await publish.service_plans(db, env)))
                        result = await _run_python_step(publisher, ctx, step)
                    elif runs_on == "vm":
                        result = await _run_vm_step(
                            provisioner, ctx, step,
                            timeout=timeout_of(step.key, bluegreen=dep.bluegreen))
                    else:
                        result = await _run_step(runner, ctx, step, control_dir=control_dir)
                    if step.key == "first_admin":
                        # Whatever the result: later steps (12–14) get no
                        # password; the redactor still hides it.
                        ctx = _without_first_admin(ctx, kept_values)
                    if step.key == "slot_smoke" and dep.slot:
                        await (do_envs.set_slot if dep.cloud else lan_slots.set_slot)(
                            env.id, dep.slot, last_check_ok=result.status == "successful",
                            last_check_at=_now())
                    admin_rc = (first_admins.exit_code(result.data)
                                if step.key == "first_admin" else None)
                    if admin_rc is not None and admin_rc not in first_admins.DONE_CODES \
                            and result.status == "successful":
                        # Only 0 and 10 count; anything else keeps the password.
                        result = replace(result, status="failed")
                    if result.status != "successful" and dep.force \
                            and step.key not in FORCE_NEVER_SKIPPED:
                        # Force delete: say so and carry on with the next step.
                        reason = _failure_reason(step, result, bluegreen=dep.bluegreen)
                        await _force_skip(db, step, reason.removesuffix(" See its log.")
                                          .removesuffix(".") + ". " + FORCE_CARRIED_ON)
                        skipped.append((step.number, step.key, step.name))
                        continue
                    if result.status != "successful":
                        # Before the rollback, which may expire `step`: reloading
                        # it would need a greenlet.
                        reason = _failure_reason(step, result, bluegreen=dep.bluegreen)
                        in_place = _ran_in_place(env, dep, step.key)
                        seeding = step.key == "seed"
                        sha = dep.sha
                        note = IN_PLACE_NOTE.format(step=step.name) if in_place else ""
                        if admin_rc is not None and admin_rc >= 0:
                            # Our copy for bootstrap-admin's exit code; the
                            # record stays pending (PUT …/first-admin, Retry).
                            # No code reported (-1): the step failed before it.
                            note = first_admins.refusal(admin_rc)
                        if dep.force:              # a step Force delete never skips
                            note = FORCE_DNS_NOTE
                        await db.rollback()
                        await _close(deployment_id, env_id, current, step_status="failed",
                                     dep_status="failed",
                                     error=f"{reason} {note}" if note else reason,
                                     failed_step=current,
                                     append_log=note + "\n" if note else "")
                        if in_place:
                            await _serving(env_id, sha)
                        if seeding:
                            await _seeded_failed(deployment_id, env_id)
                        return
                    step.status, step.finished_at = "succeeded", _now()
                    if step.key == "up" and "learn" in env.apps \
                            and env.learning_locked_at is None:
                        # Learning runs here now and writes its data: it stays
                        # on (committed with the step).
                        env.learning_locked_at = _now()
                    if step.key in ("provision", "do_prepare"):
                        # The commit step 0 resolved on the VM, and its VM snapshot.
                        if result.data.get("sha"):
                            dep.sha = result.data["sha"]
                        if result.data.get("vm_snapshot"):
                            dep.vm_snapshot = result.data["vm_snapshot"]
                    elif step.key == "up" and dep.slot and (dep.cloud or dep.bluegreen):
                        # The slot runs this commit now, whatever comes after.
                        row = await db.get(DoSlot if dep.cloud else VmSlot, (env.id, dep.slot),
                                           populate_existing=True)
                        if row is not None:
                            row.sha, row.image_tag = dep.sha, envfile.image_tag(dep.sha)
                            row.updated_at = _now()
                    elif step.key in ("go_live", "lan_switch"):
                        # The load balancer (NPM) points at the slot now (None:
                        # Deactivate).
                        env.active_slot = dep.slot
                    elif step.key == "dump":
                        dep.dump_path = result.data.get("dump_path") or None
                    elif step.key == "first_admin":
                        if admin_rc == first_admins.EXISTS:
                            row = await first_admins.get(db, env.id)
                            # In this session: a second one would wait on the
                            # step row this transaction has locked.
                            await db.execute(
                                update(DeploymentStep).where(DeploymentStep.id == step.id)
                                .values(log=DeploymentStep.log + first_admins.EXISTS_NOTE
                                        .format(email=row.email if row else "the first admin")))
                        # Cleared in the same commit as the step's success.
                        await first_admins.mark_done(db, env.id)
                    elif step.key == "seed":
                        await db.execute(
                            update(DeploymentStep).where(DeploymentStep.id == step.id)
                            .values(log=DeploymentStep.log + SEED_FONT_NOTE))
                    elif step.key == "restore":
                        await _keep_snapshot_keys(db, env.id, settings, ctx.snapshot_keys)
                    elif step.key == "export":
                        try:
                            stored = await asyncio.to_thread(snapshots.ingest_fetched,
                                                             settings, dep.snapshot_id)
                        except snapshots.SnapshotError as e:
                            reason = f"Step {step.number} ({step.name}) failed: {e.reason}"
                            await db.rollback()
                            await _close(deployment_id, env_id, current, step_status="failed",
                                         dep_status="failed", error=reason,
                                         failed_step=current, append_log=reason + "\n")
                            return
                        snapshots.mark_ready(await db.get(Snapshot, dep.snapshot_id), stored)
                    await db.commit()
            current = None
            now = _now()
            dep.status, dep.finished_at = "succeeded", now
            if dep.mode in REMOVING_MODES and dep.cloud and not dep.force:
                left = await db.scalar(select(func.count()).select_from(DoResource)
                                       .where(DoResource.environment_id == env.id))
                if left:
                    # do_resources is ON DELETE RESTRICT, and each row is
                    # something on DigitalOcean that still costs money.
                    destroy = STEPS_BY_KEY["do_destroy"]
                    reason = (f"Sirdar still records {left} DigitalOcean resource"
                              f"{'' if left == 1 else 's'} for this environment, so it kept "
                              f"the environment. Retry from step {destroy.number} "
                              f"({destroy.name}).")
                    await db.rollback()
                    await _close(deployment_id, env_id, destroy.number, step_status="failed",
                                 dep_status="failed", error=reason,
                                 failed_step=destroy.number, append_log=reason + "\n")
                    return
            if dep.mode == "teardown":
                # Its deployments, steps, services, secrets and managed
                # records go with it (ON DELETE CASCADE); the audit row stays.
                changes = {"environment": env.name, "deployment": str(dep.id)}
                if dep.force:
                    left_behind = await _force_finish(db, env, dep, steps, skipped)
                    changes |= {"force": True, "left_behind": left_behind}
                audit(db, actor_id=dep.actor_id, action="deploy.environment_delete",
                      entity_type="environment", entity_id=env.name, changes=changes)
                await db.delete(env)
            elif dep.mode == "cleanup":
                # Delete's steps removed what the deploys built; the
                # environment and its settings stay, as never deployed.
                # A failure inside reset ends the deployment with no failed
                # step (not retryable): a fresh Clean up, still offered, is the way out.
                await cleanup.reset(db, get_settings(), env, actor_id=dep.actor_id)
                audit(db, actor_id=dep.actor_id, action="deploy.environment_cleanup",
                      entity_type="environment", entity_id=env.name,
                      changes={"environment": env.name, "deployment": str(dep.id)})
                env.status = "new"
            elif (dep.cloud or dep.bluegreen) and dep.mode in ("update", "activate"):
                try:
                    await (do_envs if dep.cloud else lan_slots).after_success(db, env, dep)
                except do_envs.DoEnvError:
                    # create_deployment refuses this; a slot emptied meanwhile
                    reason = (f"The {dep.slot} slot has never run a deploy, so Sirdar can't "
                              "make its commit the environment's. Deploy to it first.")
                    await db.rollback()
                    await _close(deployment_id, env_id, None, step_status="failed",
                                 dep_status="failed", error=reason)
                    return
            elif dep.mode not in KEEPS_STATUS:
                env.current_sha, env.image_tag = dep.sha, envfile.image_tag(dep.sha)
                env.status, env.updated_at = "ready", now
            await db.commit()
            succeeded = True
        except asyncio.CancelledError:
            status = "cancelled" if deployment_id in _cancel_requested else "interrupted"
            with suppress(Exception):
                await db.rollback()
            if env_id is not None:
                await _close(deployment_id, env_id, current, step_status=status,
                             dep_status=status,
                             error=CANCELLED if status == "cancelled" else INTERRUPTED)
            raise
        # Record the failure, never its text.
        except Exception as e:  # noqa: BLE001
            log.error("deployment %s stopped by %s", deployment_id, type(e).__name__)
            with suppress(Exception):
                await db.rollback()
            if env_id is not None:
                await _close(deployment_id, env_id, current, step_status="failed",
                             dep_status="failed", error=UNEXPECTED, failed_step=current)
    if succeeded:
        # After A's success is committed and its session closed: nothing
        # here may change A's outcome.
        try:
            await _start_other_side(deployment_id)
        except Exception as e:  # noqa: BLE001
            log.warning("deployment %s: didn't start the other side: %s", deployment_id,
                        type(e).__name__)


FOLLOW_UP_NOTE = ("Sirdar started this deploy after {slot} went live: the first deploy puts "
                  "the same commit on both sides.\n")


async def _start_other_side(deployment_id: uuid.UUID) -> uuid.UUID | None:
    """A/B environment, first go-live: once an Update that went live
    succeeded and the other slot has never had a release, start a separate
    Update of the other slot with the same commit that stays idle (no seed
    restore, first admin or starter content: the shared database has them).
    Returns its id, or None when nothing started (a refusal is logged).
    The other side's own success starts nothing: this side has a release."""
    async with get_sessionmaker()() as db:
        dep = await db.get(Deployment, deployment_id, populate_existing=True)
        if dep is None or dep.status != "succeeded" or dep.mode != "update" \
                or not (dep.cloud or dep.bluegreen) or not dep.go_live or not dep.slot:
            return None
        env = await db.get(Environment, dep.environment_id, populate_existing=True)
        slots = list(env.slots or ()) if env is not None else []
        if len(slots) != 2 or dep.slot not in slots:
            return None
        other = next(s for s in slots if s != dep.slot)
        row = await db.get(DoSlot if dep.cloud else VmSlot, (env.id, other),
                           populate_existing=True)
        if row is not None and row.sha:
            return None
        if not dep.sha:
            log.warning("deployment %s: didn't start the %s side: %s", deployment_id, other,
                        "no resolved commit")
            return None
        # Read now: a refusal rolls the session back. The commit is the ref:
        # DigitalOcean's step 0 resolves git_ref again, and a branch may have
        # moved since this side resolved it (as Add slot does). The routes'
        # production lock and retiring check aren't taken: this side never
        # goes live, and the Update that just went live passed them.
        env_name, slot, sha, actor_id = env.name, dep.slot, dep.sha, dep.actor_id
        git_ref = sha
        publish_, cloud, bluegreen = dep.publish, dep.cloud, dep.bluegreen
        try:
            follow = await create_deployment(db, env, mode="update", git_ref=git_ref, sha=sha,
                                             actor_id=actor_id, publish=publish_, vm=dep.vm,
                                             cloud=cloud, bluegreen=bluegreen, slot=other,
                                             go_live=False)
        except (DeployInProgress, do_envs.DoEnvError, NotSupportedOnDigitalOcean,
                NotSupportedOnBlueGreen, ValueError) as e:
            await db.rollback()
            log.warning("deployment %s: didn't start the %s side: %s", deployment_id, other,
                        getattr(e, "code", None) or type(e).__name__)
            return None
        first = await db.scalar(select(DeploymentStep).where(
            DeploymentStep.deployment_id == follow.id, DeploymentStep.status == "pending")
            .order_by(DeploymentStep.number).limit(1))
        if first is not None:
            first.log = FOLLOW_UP_NOTE.format(slot=slot)
        changes: dict = {"environment": env_name, "mode": "update", "git_ref": git_ref,
                         "sha": sha, "slot": other, "go_live": False,
                         "follows": str(deployment_id)}
        if publish_:
            changes["publish"] = True
        audit(db, actor_id=actor_id, action="deploy.deployment_start", entity_type="deployment",
              entity_id=str(follow.id), changes=changes)
        await db.commit()
        # No await between the commit and launch, as in the routes' _launch:
        # a cancel in between would find no task to stop.
        _follow_ups[deployment_id] = follow.id
        launch(follow.id)
        return follow.id

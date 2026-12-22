"""reports/child_pdf.py: a report's PDF printed in a child process that a timeout or a canceled
wait really stops, whatever the child is doing: working, still being sent its page, or halfway
through its answer.

No test here races a timeout: starting Python takes a second or many, as the machine is busy. A
test waits until the child is where it should be, and only then lets the time pass (`time_passes`).
What it waits for has HANG_SECONDS, which is only there to end a test that would never end."""

import asyncio
import base64
import io
import multiprocessing
import os
import random
import signal
import struct
import subprocess
import time
from pathlib import Path

import pytest
from PIL import Image

from serversherpa.reports import child_pdf
from serversherpa.reports.child_pdf import RenderFailed, render_html_in_child, run_in_child

# far more than a pipe holds (64 KB), as a page with its images in it is
BIG = "x" * 30_000_000
TIMEOUT = 60
HANG_SECONDS = 120
TIMED_OUT = r"^the PDF took longer than 60s$"


# ── what the children run ────────────────────────────────────────────


def _sleep_forever(conn, pid_file, *_page):
    Path(pid_file).write_text(str(os.getpid()))
    time.sleep(3600)


def _end(conn, how):
    """Ends without a word: a crash, or the system out of memory."""
    if how == "killed":
        os.kill(os.getpid(), signal.SIGKILL)
    os._exit(1)


def _half_an_answer(conn, pid_file, then):
    os.write(conn.fileno(), struct.pack("!i", 1_000_000) + b"%PDF" * 100)
    if then == "die":
        os._exit(1)
    _sleep_forever(conn, pid_file)


def _raise(conn):
    child_pdf._print_html(conn, None)               # not a page: WeasyPrint refuses it


def _seconds_left(conn):
    conn.send(("ok", str(signal.alarm(0)).encode()))


def _length(conn, *page):
    conn.send(("ok", str([len(p) for p in page]).encode()))


# ── helpers ──────────────────────────────────────────────────────────


def _gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


def time_passes(monkeypatch, seconds: float) -> None:
    """The event loop's clock moves on: whatever it was to do within `seconds` is due now."""
    loop = asyncio.get_running_loop()
    now = loop.time
    monkeypatch.setattr(loop, "time", lambda: now() + seconds)


async def _stopped(waiting: asyncio.Task, how: str, monkeypatch) -> None:
    """Stop the wait for the child, by its own timeout or by canceling it."""
    if how == "timeout":
        time_passes(monkeypatch, TIMEOUT + 1)
        with pytest.raises(TimeoutError, match=TIMED_OUT):
            await asyncio.wait_for(waiting, HANG_SECONDS)
    else:
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(waiting, HANG_SECONDS)


async def _pid(pid_file: Path) -> int:
    async with asyncio.timeout(HANG_SECONDS):
        while not (pid_file.exists() and pid_file.read_text()):
            await asyncio.sleep(0.01)
    return int(pid_file.read_text())


async def _started() -> int:
    """The child's pid as soon as the system has it: Python is still starting in it, so nothing
    has read its arguments yet. (multiprocessing lists a child only once start() has returned.)"""
    async with asyncio.timeout(HANG_SECONDS):
        while True:
            for line in subprocess.check_output(["ps", "-axo", "pid=,ppid=,command="],
                                                text=True).splitlines():
                pid, parent, command = line.split(None, 2)
                if int(parent) == os.getpid() and "spawn_main" in command:
                    return int(pid)
            await asyncio.sleep(0.001)


# ── stopping it ──────────────────────────────────────────────────────


@pytest.mark.parametrize("how", ["timeout", "cancel"])
async def test_a_slow_render_is_killed(tmp_path, monkeypatch, how):
    waiting = asyncio.create_task(run_in_child(
        _sleep_forever, (str(tmp_path / "pid"),), timeout=TIMEOUT, name="slow"))
    pid = await _pid(tmp_path / "pid")
    await _stopped(waiting, how, monkeypatch)
    assert _gone(pid)
    assert multiprocessing.active_children() == []


async def test_canceling_while_the_child_starts_kills_it(tmp_path, monkeypatch):
    waiting = asyncio.create_task(run_in_child(
        _sleep_forever, (str(tmp_path / "pid"),), timeout=TIMEOUT, name="new"))
    pid = await _started()
    await _stopped(waiting, "cancel", monkeypatch)
    assert _gone(pid)


@pytest.mark.parametrize("how", ["timeout", "cancel"])
async def test_a_child_that_never_reads_its_page_can_be_stopped(tmp_path, monkeypatch, how):
    """The parent is blocked on a full pipe."""
    waiting = asyncio.create_task(run_in_child(
        _sleep_forever, (str(tmp_path / "pid"), BIG), timeout=TIMEOUT, name="stuck"))
    pid = await _started()
    os.kill(pid, signal.SIGSTOP)
    await asyncio.sleep(0.3)
    await _stopped(waiting, how, monkeypatch)
    assert _gone(pid)


@pytest.mark.parametrize("how", ["timeout", "cancel"])
async def test_a_child_that_stalls_halfway_through_its_answer_can_be_stopped(
        tmp_path, monkeypatch, how):
    waiting = asyncio.create_task(run_in_child(
        _half_an_answer, (str(tmp_path / "pid"), "stall"), timeout=TIMEOUT, name="half"))
    pid = await _pid(tmp_path / "pid")
    await asyncio.sleep(0.2)
    await _stopped(waiting, how, monkeypatch)
    assert _gone(pid)


async def test_the_child_has_its_own_deadline(monkeypatch):
    """So it outlives a worker that is killed outright by little."""
    # far apart, so that neither can be missing: the alarm runs while the child starts
    monkeypatch.setattr(child_pdf, "CHILD_GRACE_SECONDS", 10_000)
    left = int(await run_in_child(_seconds_left, (), timeout=1_000, name="alarm"))
    assert 11_000 - HANG_SECONDS < left <= 11_000


def test_the_child_stops_itself_at_its_deadline():
    """Its deadline runs before it has its arguments: here they never come."""
    ctx = multiprocessing.get_context("spawn")
    _answer, conn = ctx.Pipe(duplex=False)
    args_from, _args_to = ctx.Pipe(duplex=False)
    child = ctx.Process(target=child_pdf._child_main, args=(conn, 1, _sleep_forever, args_from),
                        daemon=True)
    child.start()
    child.join(HANG_SECONDS)
    assert child.exitcode == -signal.SIGALRM


# ── a child that dies ────────────────────────────────────────────────


@pytest.mark.parametrize(("how", "code"), [("crash", 1), ("killed", -9)])
async def test_a_child_that_dies_is_render_failed(how, code):
    with pytest.raises(RenderFailed, match=rf"^the PDF renderer stopped \(exit code {code}\)$"):
        await run_in_child(_end, (how,), timeout=HANG_SECONDS, name="dies")
    assert multiprocessing.active_children() == []


async def test_a_child_that_dies_while_it_is_sent_its_page_is_render_failed(tmp_path):
    waiting = asyncio.create_task(run_in_child(
        _sleep_forever, (str(tmp_path / "pid"), BIG), timeout=TIMEOUT, name="dies-early"))
    os.kill(await _started(), signal.SIGKILL)
    with pytest.raises(RenderFailed, match=r"^the PDF renderer stopped \(exit code -9\)$"):
        await asyncio.wait_for(waiting, HANG_SECONDS)


async def test_a_child_that_dies_halfway_through_its_answer_is_render_failed(tmp_path):
    with pytest.raises(RenderFailed, match=r"^the PDF renderer stopped \(exit code 1\)$"):
        await run_in_child(_half_an_answer, (str(tmp_path / "pid"), "die"), timeout=HANG_SECONDS,
                           name="dies-late")


async def test_an_error_in_the_child_is_render_failed_with_its_text():
    with pytest.raises(RenderFailed, match=r"^\w+: ") as failed:
        await run_in_child(_raise, (), timeout=HANG_SECONDS, name="raises")
    # and where it happened, for the log
    [note] = failed.value.__notes__
    assert "Traceback" in note and "in _raise" in note


# ── printing ─────────────────────────────────────────────────────────


async def test_the_child_gets_its_arguments_whole():
    assert await run_in_child(_length, (BIG, "", "é"), timeout=HANG_SECONDS, name="args") == (
        f"[{len(BIG)}, 0, 1]".encode())


async def test_html_becomes_a_pdf():
    """A page with a photo in it: megabytes there, megabytes back, and nothing blocks."""
    noise = Image.frombytes("RGB", (1500, 1500), random.Random(7).randbytes(1500 * 1500 * 3))
    png = io.BytesIO()
    noise.save(png, "PNG")
    page = ("<style>@page { size: A5 } img { width: 100% } p { break-before: page }</style>"
            f'<img src="data:image/png;base64,{base64.b64encode(png.getvalue()).decode()}">'
            "<p>Page two</p>")
    assert len(page) > 8_000_000
    pdf = await render_html_in_child(page, timeout=300)
    assert pdf.startswith(b"%PDF") and pdf.rstrip().endswith(b"%%EOF")
    assert len(pdf) > 5_000_000                                     # the photo is in it
    assert multiprocessing.active_children() == []

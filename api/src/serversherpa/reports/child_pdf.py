"""A report's PDF, printed in a child process that can be stopped.

Printing is synchronous CPU work. In a thread nothing can stop it: the run is failed at its
timeout while the thread goes on using CPU and memory. So the report worker prints in a spawned
child and only waits for it. The worker's own timeout cancels that wait, and the child is killed;
a child the system kills (out of memory) fails the run, and the worker lives on.

The child also has a deadline of its own (SIGALRM at the timeout plus a grace), so it can't
outlive a SIGKILLed worker by long. Its memory has no cap of its own (an RLIMIT_AS would need a
memory number nobody has set).

A page with its images in it can be tens of megabytes, far more than a pipe holds, so sending it
and reading the PDF back both block. Both happen in a thread (`_exchange`), never on the event
loop, and killing the child is what ends that thread: the child has the only other copy of each
pipe's far end. That is also why the arguments have a pipe of their own. `Process.start()` would
write them too, but it keeps the end the child reads from open meanwhile, so a child that died
halfway would leave it blocked for good."""

import asyncio
import multiprocessing
import traceback

# what the child's own deadline allows past the parent's timeout
CHILD_GRACE_SECONDS = 5


class RenderFailed(RuntimeError):
    """The child stopped without a PDF: it raised, or it died."""


def _child_main(conn, deadline_seconds: int, target, args_from) -> None:
    """The child: arm its own deadline (SIGALRM's default action ends the
    process), read its arguments, then do `target`'s work. An error is the
    parent's to report: its text, and the traceback for the log."""
    import signal
    if hasattr(signal, "alarm"):
        signal.alarm(max(1, deadline_seconds))
    try:
        with args_from:
            args = args_from.recv()
        target(conn, *args)
    except BaseException as exc:
        conn.send(("error", f"{type(exc).__name__}: {exc}", traceback.format_exc()))
    finally:
        conn.close()


def _exchange(args_to, answer_from, args: tuple):
    """Send the child its arguments and wait for its answer, or None when
    it died first. Blocks, so it runs in a thread. It closes both connections
    itself: closing one from outside while it is blocked on it isn't safe."""
    with args_to, answer_from:
        try:
            args_to.send(args)
            return answer_from.recv()
        except (EOFError, OSError):        # a pipe that ends early: nobody at the far end
            return None


async def run_in_child(target, args: tuple, *, timeout: float, name: str) -> bytes:
    """What `target(conn, *args)` sends back as `("ok", bytes)`, from a
    spawned child process that is killed after `timeout` seconds
    (TimeoutError) or when this wait is canceled (the worker's own
    timeout). RenderFailed when `target` raises, with the error's text (and
    its traceback as a note, which the log prints), or when the child dies."""
    ctx = multiprocessing.get_context("spawn")
    args_from, args_to = ctx.Pipe(duplex=False)
    answer_from, conn = ctx.Pipe(duplex=False)
    child = ctx.Process(target=_child_main, name=name, daemon=True,
                        args=(conn, int(timeout) + CHILD_GRACE_SECONDS, target, args_from))
    with args_from, conn:                  # the child's ends: it has its own copies
        # not in a thread: with so little to send it takes milliseconds, and
        # there is never a child that a canceled wait doesn't know of
        child.start()
    try:
        exchange = asyncio.get_running_loop().run_in_executor(
            None, _exchange, args_to, answer_from, args)
        await asyncio.wait({exchange}, timeout=timeout)
        if not exchange.done():
            raise TimeoutError(f"the PDF took longer than {timeout:g}s")
        answer = exchange.result()
        if answer is None:
            child.join(5)
            raise RenderFailed(f"the PDF renderer stopped (exit code {child.exitcode})")
    finally:
        if child.is_alive():
            child.kill()
        child.join(5)
    if answer[0] != "ok":
        _, text, trace = answer
        failed = RenderFailed(text)
        failed.add_note(f"In the child process:\n{trace}")
        raise failed
    return answer[1]


def _print_html(conn, html: str) -> None:
    """The child's whole job for a report whose HTML is already made.
    WeasyPrint gets the page and nothing else, as `move_report.render` calls
    it: no base URL, its own fetcher."""
    from weasyprint import HTML
    conn.send(("ok", HTML(string=html).write_pdf()))


async def render_html_in_child(html: str, *, timeout: float = 300.0) -> bytes:
    """`html` as a PDF, printed in a child process (see `run_in_child`)."""
    return await run_in_child(_print_html, (html,), timeout=timeout, name="report-pdf")

"""Signal handling that works on both Linux and Windows.

On Linux the asyncio loop installs real signal handlers. On Windows
``add_signal_handler`` is unsupported, so a plain ``signal.signal`` handler
sets the event through ``call_soon_threadsafe`` instead.
"""

from __future__ import annotations

import asyncio
import contextlib
import signal
from collections.abc import Callable


def install_stop_handlers(stop_event: asyncio.Event) -> Callable[[], None]:
    """Arrange for SIGINT/SIGTERM to set ``stop_event``.

    Returns a callable that restores the previous handlers.
    """
    loop = asyncio.get_running_loop()
    previous: dict[signal.Signals, object] = {}

    def _set_from_signal() -> None:
        loop.call_soon_threadsafe(stop_event.set)

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError, RuntimeError:
            try:
                previous[sig] = signal.getsignal(sig)
                signal.signal(sig, lambda *_: _set_from_signal())
            except ValueError:
                # Not running in the main thread; signals cannot be captured.
                pass
        else:
            previous[sig] = None

    def restore() -> None:
        for sig, old in previous.items():
            with contextlib.suppress(NotImplementedError, RuntimeError, ValueError):
                if old is None:
                    loop.remove_signal_handler(sig)
                else:
                    signal.signal(sig, old)  # type: ignore[arg-type]

    return restore

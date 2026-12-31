#!/usr/bin/env python3
"""
SPECTRA — Shared BLE Asyncio Event-Loop Base
Provides a daemon asyncio event loop thread, thread-safe coroutine execution,
and deadlock-safe shutdown for synchronous bleak-backed BLE transports
(Jura Smart Connect and Nivona BLE).

Imports cleanly even when `bleak` is not installed (headless / test environments).
"""

from __future__ import annotations

import asyncio
import threading
from typing import Any, Callable, Optional

try:
    from bleak import BleakClient, BleakScanner
    HAS_BLEAK = True
except ImportError:
    BleakClient = None  # type: ignore[assignment]
    BleakScanner = None  # type: ignore[assignment]
    HAS_BLEAK = False


class BleAsyncLoopMixin:
    """
    Mixin managing a private daemon asyncio event loop thread for synchronous
    BLE connection wrappers.

    Subclasses set `_loop_thread_name` / `_loop_label` and call:
      - `self._init_ble_loop()` in `__init__`
      - `self._start_loop()` before running async connect logic
      - `self._run_coro(coro, timeout=...)` for synchronous GATT calls
      - `self._close_ble_session(pre_disconnect=...)` in `close()`
    """

    _loop_thread_name: str = "spectra-ble"
    _loop_label: str = "BLE"

    def _init_ble_loop(self) -> None:
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._client: Any = None
        self._io_lock = threading.Lock()

    def _start_loop(
        self,
        thread_name: Optional[str] = None,
        ready_timeout: float = 3.0,
    ) -> asyncio.AbstractEventLoop:
        """Start (or reuse) the private daemon asyncio event loop thread."""
        if (
            self._loop is not None
            and not self._loop.is_closed()
            and self._thread is not None
            and self._thread.is_alive()
        ):
            return self._loop

        loop = asyncio.new_event_loop()
        self._loop = loop
        ready = threading.Event()

        def _loop_runner() -> None:
            asyncio.set_event_loop(loop)
            ready.set()
            try:
                loop.run_forever()
            finally:
                try:
                    if not loop.is_closed():
                        loop.close()
                except Exception:
                    pass

        name = thread_name or getattr(self, "_loop_thread_name", "spectra-ble")
        self._thread = threading.Thread(target=_loop_runner, name=name, daemon=True)
        self._thread.start()
        ready.wait(timeout=ready_timeout)
        return loop

    def _run_coro(self, coro: Any, timeout: Optional[float] = None) -> Any:
        """Run a coroutine on the background BLE event loop thread and wait for its result."""
        loop = getattr(self, "_loop", None)
        label = getattr(self, "_loop_label", "BLE")
        if loop is None or loop.is_closed():
            if hasattr(coro, "close"):
                try:
                    coro.close()
                except Exception:
                    pass
            raise RuntimeError(f"{label} event loop is closed")

        thread = getattr(self, "_thread", None)
        if thread is not None and threading.current_thread() is thread:
            if hasattr(coro, "close"):
                try:
                    coro.close()
                except Exception:
                    pass
            raise RuntimeError(
                f"Cannot call _run_coro synchronously from inside the {label} event loop thread"
            )

        fut = asyncio.run_coroutine_threadsafe(coro, loop)
        effective_timeout = timeout if timeout is not None else (getattr(self, "timeout", 10.0) + 5.0)
        return fut.result(timeout=effective_timeout)

    def _disconnect_client(self, timeout: float = 4.0) -> None:
        """Best-effort disconnect of the underlying bleak client without deadlocking."""
        client = getattr(self, "_client", None)
        loop = getattr(self, "_loop", None)
        thread = getattr(self, "_thread", None)
        if client is not None and loop is not None and not loop.is_closed():
            async def _disc() -> None:
                if client.is_connected:
                    await client.disconnect()

            try:
                if thread is not None and threading.current_thread() is thread:
                    loop.create_task(_disc())
                else:
                    self._run_coro(_disc(), timeout=timeout)
            except Exception:
                pass
        self._client = None

    def _stop_loop(self, join_timeout: float = 2.0) -> None:
        """Stop and close the background event loop thread without deadlocking on self-join."""
        loop = getattr(self, "_loop", None)
        thread = getattr(self, "_thread", None)
        on_loop_thread = thread is not None and threading.current_thread() is thread

        if loop is not None and not loop.is_closed():
            try:
                if on_loop_thread:
                    loop.stop()
                else:
                    loop.call_soon_threadsafe(loop.stop)
            except Exception:
                pass

        if thread is not None and thread.is_alive() and not on_loop_thread:
            thread.join(timeout=join_timeout)

        if loop is not None and not loop.is_closed() and not loop.is_running():
            try:
                loop.close()
            except Exception:
                pass

        self._loop = None
        self._thread = None

    def _close_ble_session(
        self,
        pre_disconnect: Optional[Callable[[], None]] = None,
        lock_timeout: float = 2.0,
    ) -> None:
        """Acquire `_io_lock` (best-effort), run optional cleanup hook, disconnect client, and stop loop."""
        io_lock = getattr(self, "_io_lock", None)
        thread = getattr(self, "_thread", None)
        on_loop_thread = thread is not None and threading.current_thread() is thread
        acquired = False
        if io_lock is not None and not on_loop_thread:
            acquired = io_lock.acquire(timeout=lock_timeout)
        try:
            if pre_disconnect is not None:
                try:
                    pre_disconnect()
                except Exception:
                    pass
            self._disconnect_client()
            self._stop_loop()
        finally:
            if acquired and io_lock is not None:
                io_lock.release()


BaseBleConnection = BleAsyncLoopMixin

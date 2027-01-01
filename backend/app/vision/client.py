"""The server's side of the process a model runs in (see worker.py).

It is started by the first request, does one request at a time, and is closed
when nothing was asked of it for IDLE seconds, which gives its memory back.
"""
from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import json
import logging
import os
import struct
import sys

log = logging.getLogger("tgdrive.vision")

#: What worker.py needs that the app doesn't otherwise (requirements-search.txt).
PACKAGES = ("numpy", "onnxruntime", "tokenizers")
IDLE = 120.0
#: Seconds one request may take. The first one also loads the model.
PATIENCE = 180.0
WORKER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "worker.py")


class WorkerError(Exception):
    """The model couldn't answer."""


def missing_packages(packages: tuple[str, ...] = PACKAGES) -> list[str]:
    return [p for p in packages if importlib.util.find_spec(p) is None]


class Worker:
    def __init__(self, threads: int = 0, idle: float = IDLE, program: str = WORKER):
        self.threads = threads or max(1, (os.cpu_count() or 2) // 2)
        self.idle = idle
        self.program = program
        self._lock = asyncio.Lock()
        self._process: asyncio.subprocess.Process | None = None
        self._files: dict[str, str] | None = None
        self._timer: asyncio.TimerHandle | None = None
        self._closing: set[asyncio.Task] = set()

    @property
    def running(self) -> bool:
        return self._process is not None and self._process.returncode is None

    async def ask(self, files: dict[str, str], op: str, parts: list[bytes]) -> tuple[list[int], bytes]:
        """The indexes of the parts that couldn't be read, and what worker.py
        answers (vectors as float32 bytes, mostly), from the model in `files`;
        with none, it compares pictures. Raises WorkerError."""
        async with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            done = False
            try:
                if self.running and self._files != files:
                    await self._close()
                if not self.running:
                    await self._start(files)
                reply, data = await asyncio.wait_for(self._exchange(op, parts), PATIENCE)
                done = True
            except asyncio.TimeoutError:
                raise WorkerError("the model took too long") from None
            except (OSError, asyncio.IncompleteReadError):
                code = await self._ended()
                raise WorkerError("the model stopped, probably for want of memory" if code in (-9, 137)
                                  else f"the model stopped (code {code}); see the server's log") from None
            finally:
                if not done:   # part-way through an exchange, cancelled or not, it can't be used again
                    self._kill()
                else:
                    self._timer = asyncio.get_running_loop().call_later(self.idle, self._idle)
        if not reply["ok"]:
            raise WorkerError(reply["error"])
        return reply["bad"], data

    async def _start(self, files: dict[str, str]) -> None:
        # Nothing of the server's settings: the bot's token is among them.
        env = {k: v for k, v in os.environ.items() if not k.startswith(("TG_", "TGDRIVE_"))}
        # ONNX Runtime tells Microsoft of its use, unless this is set before it is loaded.
        env["ORT_DISABLE_TELEMETRY"] = "1"
        config = json.dumps({"files": files, "threads": self.threads})
        # -P: its own folder isn't searched for modules, so app/vision/models.py can't pass for another's.
        self._process = await asyncio.create_subprocess_exec(
            sys.executable, "-P", self.program, config, env=env,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
        self._files = files

    async def _exchange(self, op: str, parts: list[bytes]) -> tuple[dict, bytes]:
        process = self._process
        head = json.dumps({"op": op, "sizes": [len(p) for p in parts]}).encode()
        process.stdin.write(b"".join([struct.pack(">I", len(head)), head, *parts]))
        await process.stdin.drain()
        read = process.stdout.readexactly
        reply = json.loads(await read(struct.unpack(">I", await read(4))[0]))
        return reply, await read(reply["sizes"][0])

    async def _ended(self) -> int | None:
        with contextlib.suppress(asyncio.TimeoutError):
            return await asyncio.wait_for(self._process.wait(), 5) if self._process else None

    def _kill(self) -> None:
        process, self._process = self._process, None
        if process is not None and process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            self._later(process.wait())

    def _idle(self) -> None:
        self._timer = None
        if not self._lock.locked():
            self._later(self.close())

    def _later(self, coro) -> None:
        task = asyncio.ensure_future(coro)
        self._closing.add(task)
        task.add_done_callback(self._closing.discard)

    async def _close(self) -> None:
        process, self._process = self._process, None
        if process is None or process.returncode is not None:
            return
        process.stdin.close()   # it ends by itself
        try:
            await asyncio.wait_for(process.wait(), 5)
        except asyncio.TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()

    async def close(self) -> None:
        async with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            await self._close()

    async def stop(self) -> None:
        await self.close()
        if self._closing:
            await asyncio.gather(*self._closing, return_exceptions=True)

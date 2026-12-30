"""The upload line every device shares.

A big file is sent alone, whichever device chose it (the server sends
several of its chunks at once). Small files, which the server packs
together, go a few at a time, but never alongside a big one. Each browser
tab reports its uploads here about once a second and gets back everyone's,
so every device shows the same list, and decides from it when its next file
may start (see mayStart in the UI's uploads.tsx): a file chosen on one
device waits behind the files another device is sending.

The server only keeps the line: the bytes still come from the tab that has
the file. A tab that stops reporting (closed, or its device asleep) leaves
the line after `idle_seconds`; anything it had started stays on the server
as an unfinished upload, ready to resume.
"""
from __future__ import annotations

import secrets
import time
from dataclasses import dataclass

#: Still going: these hold everyone behind them.
ACTIVE = frozenset({"queued", "uploading", "finishing", "retrying", "offline"})


@dataclass
class _Entry:
    client: str
    data: dict
    rev: int
    cancel: bool = False
    paused: bool = False   # waiting, and passed over until resumed


class UploadQueue:
    def __init__(self, idle_seconds: float = 60, clock=time.monotonic):
        self.idle_seconds = idle_seconds
        self._clock = clock
        #: Changes on every restart, so a tab knows to report everything again.
        self.epoch = secrets.token_hex(8)
        self._entries: dict[str, _Entry] = {}
        self._order: list[str] = []
        self._seen: dict[str, float] = {}
        self._rev = 0
        self._order_rev = 0

    def sync(self, client: str, items: list[dict], removed: list[int], cancel: list[str],
             epoch: str | None, since: int) -> dict:
        """Takes the tab's changed `items` and the ids it has `removed`, and
        asks the tabs that own the `cancel` keys to stop those. Returns what
        changed since revision `since`, and the whole line's order (as keys)
        if that changed. `resend` asks the tab to report every item again."""
        self._sweep()
        resend = client not in self._seen or epoch != self.epoch
        if epoch != self.epoch:
            since = 0
        self._seen[client] = self._clock()

        for item_id in removed:
            self._remove(f"{client}:{item_id}")
        for data in items:
            self._put(client, data)
        for key in cancel:
            self.cancel(key)

        return {
            "epoch": self.epoch,
            "rev": self._rev,
            "resend": resend,
            "items": [self._out(k) for k in self._order if self._entries[k].rev > since],
            "order": list(self._order) if self._order_rev > since else None,
        }

    def cancel(self, key: str) -> bool:
        """Asks the tab sending it to stop it. Whether it was still going."""
        entry = self._entries.get(key)
        if entry is None or entry.data["status"] not in ACTIVE:
            return False
        if not entry.cancel:
            entry.cancel = True
            entry.rev = self._bump()
        return True

    def pause(self, key: str, paused: bool) -> bool:
        """Has the line pass over a waiting file, or not any more. Whether it was waiting."""
        entry = self._entries.get(key)
        if entry is None or entry.data["status"] != "queued":
            return False
        if entry.paused != paused:
            entry.paused = paused
            entry.rev = self._bump()
        return True

    def first(self, key: str) -> bool:
        """Moves a waiting file to the front of those waiting: it goes next."""
        entry = self._entries.get(key)
        if entry is None or entry.data["status"] != "queued":
            return False
        self._order.remove(key)
        at = next((i for i, k in enumerate(self._order) if self._entries[k].data["status"] == "queued"),
                  len(self._order))
        self._order.insert(at, key)
        self._order_rev = self._bump()
        return True

    def entries(self) -> list[dict]:
        """Every file in the line, front first, as its tab reported it."""
        self._sweep()
        return [self._out(k) for k in self._order]

    def left(self) -> int:
        """Bytes still to be stored of the files in the line, those paused or cut off left out."""
        self._sweep()
        return sum(max(0, e.data.get("size", 0) - e.data.get("stored", 0)) for e in self._entries.values()
                   if e.data["status"] in ACTIVE and e.data["status"] != "offline" and not e.paused)

    def debug_stats(self) -> dict:
        """How many files in the line are in each state, and how many tabs report; changes nothing."""
        states: dict[str, int] = {}
        for key in self._order:
            status = self._entries[key].data["status"]
            states[status] = states.get(status, 0) + 1
        return {"states": states, "tabs": len(self._seen)}

    def leave(self, client: str) -> None:
        """The tab is closing: let whoever is next go now."""
        self._seen.pop(client, None)
        self._drop_client(client)

    def _put(self, client: str, data: dict) -> None:
        key = f"{client}:{data['id']}"
        entry = self._entries.get(key)
        if entry is None:
            entry = self._entries[key] = _Entry(client, data, 0)
            if data["status"] in ACTIVE and data["status"] != "queued":
                # Already sending (its tab was away and came back): it keeps
                # its turn rather than going behind files that are waiting.
                at = next((i for i, k in enumerate(self._order)
                           if self._entries[k].data["status"] == "queued"), len(self._order))
                self._order.insert(at, key)
            else:
                self._order.append(key)
            self._order_rev = self._bump()
        else:
            if data["status"] == "queued" and entry.data["status"] not in ACTIVE:
                # Retried or resumed: back of the line.
                self._order.remove(key)
                self._order.append(key)
                self._order_rev = self._bump()
            entry.data = data
            if data["status"] not in ACTIVE:
                entry.cancel = False
            if data["status"] != "queued":
                entry.paused = False   # it had started already
        entry.rev = self._bump()

    def _remove(self, key: str) -> None:
        if self._entries.pop(key, None) is not None:
            self._order.remove(key)
            self._order_rev = self._bump()

    def _drop_client(self, client: str) -> None:
        keys = [k for k in self._order if self._entries[k].client == client]
        if keys:
            for k in keys:
                del self._entries[k]
            self._order = [k for k in self._order if k in self._entries]
            self._order_rev = self._bump()

    def _sweep(self) -> None:
        now = self._clock()
        for client in [c for c, t in self._seen.items() if now - t > self.idle_seconds]:
            del self._seen[client]
            self._drop_client(client)

    def _out(self, key: str) -> dict:
        entry = self._entries[key]
        return {**entry.data, "key": key, "client": entry.client, "cancel": entry.cancel, "paused": entry.paused}

    def _bump(self) -> int:
        self._rev += 1
        return self._rev

"""The stored replies of the Responses API (--responses-store-mib), in memory only and shared by every model.

A record holds one turn: the input its request sent, the reply, and the id of the reply it continued. A conversation is a
chain of them, so each turn costs its own size and not the whole history again. Continuing one puts the chain's items
before the new input, which then takes the path of a client that had sent them all.

Everything is kept as JSON bytes, so the budget counts what is held and no record shares a dict with a running request.
An owner is the digest of the caller's API key, "" on a server without one. Another owner's id is unknown, as a wrong one.
"""
from __future__ import annotations

import json
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from functools import partial

from serve.api.response_events import CALL_ITEMS
from serve.api.responses import ResponsesError
from serve.handler_body import _size_text
from serve.handler_chat import json_bytes

KEPT_S = 3600.0             # a reply is dropped this long after it was stored or last continued
RECORD_BYTES = 1024         # charged for each record beside its JSON, so tiny replies are bounded too


@dataclass
class Record:
    previous: str | None    # the reply this one continued
    input: bytes            # its request's own input items
    output: bytes           # the reply's output items
    head: bytes             # the reply with an empty output
    used: float

    @property
    def size(self) -> int:
        return len(self.input) + len(self.output) + len(self.head) + RECORD_BYTES


class ResponseStore:
    """Least recently used first out. Using a reply moves its chain to the end with the first turn last, so a turn always
    leaves before the ones it needs."""
    clock = staticmethod(time.monotonic)                # tests set it

    def __init__(self, max_bytes: int, max_input: int):
        """`max_bytes`: of all records. `max_input`: of a continued conversation with its new input, the bytes one request
        body may have."""
        self.max_bytes, self.max_input = max_bytes, max_input
        self.records: OrderedDict[tuple[str, str], Record] = OrderedDict()
        self.bytes = 0
        self.lock = threading.Lock()
        self.noted = False                              # the log has said that a reply did not fit

    # --- call these with the lock held
    def _drop(self, key) -> None:
        self.bytes -= self.records.pop(key).size

    def _expire(self) -> None:
        """Records are in the order of their last use, so the expired ones are the first."""
        end = self.clock() - KEPT_S
        while self.records and next(iter(self.records.values())).used <= end:
            self._drop(next(iter(self.records)))

    def _chain(self, owner: str, rid: str | None) -> list[tuple[str, str]] | None:
        """The keys of a reply and all it continued, newest first; None when one of them is gone."""
        keys = []
        while rid is not None:
            keys.append((owner, rid))
            record = self.records.get(keys[-1])
            if record is None:
                return None
            rid = record.previous
        return keys

    def _touch(self, keys) -> None:
        now = self.clock()
        for key in keys:
            self.records[key].used = now
            self.records.move_to_end(key)

    # --- the routes
    def get(self, owner: str, rid: str) -> dict | None:
        """A reply as its request got it, or None."""
        with self.lock:
            self._expire()
            record = self.records.get((owner, rid))
        return None if record is None else {**json.loads(record.head), "output": json.loads(record.output)}

    def delete(self, owner: str, rid: str) -> bool:
        """Drop one reply. Later turns stay readable, but what they continued is gone and they cannot be continued."""
        with self.lock:
            self._expire()
            found = (owner, rid) in self.records
            if found:
                self._drop((owner, rid))
        return found

    def _history(self, owner: str, rid: str, new: int) -> list:
        """The items of a reply's conversation, oldest first, for a request whose own input has `new` bytes."""
        with self.lock:
            self._expire()
            chain = self._chain(owner, rid)
            if chain is None:
                raise ResponsesError(f"previous response {rid[:80]!r} not found: it or one it continues is unknown, deleted, expired or "
                                     "dropped for room; send the whole conversation in input", "previous_response_id", "previous_response_not_found")
            records = [self.records[key] for key in reversed(chain)]
            if sum(len(r.input) + len(r.output) for r in records) + new > self.max_input:     # before any of it is parsed
                raise ResponsesError(f"the stored conversation with this input is larger than {_size_text(self.max_input)}",
                                     "previous_response_id", status=413)
            self._touch(chain)
        items = []
        for r in records:
            items += json.loads(r.input)
            # a call that was cut off may hold half its arguments, and nothing ran it
            items += [o for o in json.loads(r.output) if not (o["type"] in CALL_ITEMS and o["status"] == "incomplete")]
        return items

    def expand(self, owner: str, req: dict):
        """-> (the request with the conversation it continues in its input, how many items that put before its own, the call that
        stores its reply or None). The call takes the reply and says whether it was kept."""
        previous, store, items = req.get("previous_response_id"), req.get("store"), req.get("input")
        if previous is not None and not isinstance(previous, str):
            raise ResponsesError("previous_response_id must be a string", "previous_response_id")
        if store is not None and not isinstance(store, bool):
            raise ResponsesError("store must be true or false", "store")
        if isinstance(items, str):
            items = [{"type": "message", "role": "user", "content": items}]
        if not isinstance(items, list):
            return req, 0, None                         # refused with the input's own error
        given = json_bytes(items)
        history = [] if previous is None else self._history(owner, previous, len(given))
        keep = None if store is False else partial(self._put, owner, previous, given)
        return {**req, "input": history + items}, len(history), keep

    def _put(self, owner: str, previous: str | None, given: bytes, response: dict) -> bool:
        record = Record(previous, given, json_bytes(response["output"]), json_bytes({**response, "output": []}), 0.0)
        key = (owner, response["id"])
        with self.lock:
            self._expire()
            chain = self._chain(owner, previous)
            if chain is None:                           # deleted or dropped while this reply ran
                return False
            need = record.size + sum(self.records[k].size for k in chain)
            fits = need <= self.max_bytes
            if fits:
                self._touch(chain)
                while self.bytes + record.size > self.max_bytes:
                    self._drop(next(iter(self.records)))
                self.records[key] = record
                self.bytes += record.size
                self._touch([key, *chain])
            note = not fits and not self.noted
            self.noted = self.noted or note
        if note:
            print(f"[server] warning: a conversation of {_size_text(need)} does not fit in --responses-store-mib "
                  f"{self.max_bytes >> 20}: its last reply was not stored", flush=True)
        return fits

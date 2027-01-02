"""Bounded, process-local Responses history. Callers supply the authenticated request scope."""
from __future__ import annotations

import copy
import json
import threading
import time
from collections import OrderedDict

from serve.api.responses import ResponsesError


class ResponseStore:
    def __init__(self, max_bytes: int, max_entries: int = 1024, ttl: float = 3600):
        self.max_bytes, self.max_entries, self.ttl = max_bytes, max_entries, ttl
        self.entries = OrderedDict()
        self.bytes = 0
        self.lock = threading.RLock()

    def _drop(self, key):
        entry = self.entries.pop(key)
        self.bytes -= entry[0]

    def _expire(self):
        now = time.monotonic()
        for key, entry in list(self.entries.items()):
            if now - entry[1] >= self.ttl:
                self._drop(key)

    def get(self, scope, rid):
        with self.lock:
            self._expire()
            entry = self.entries.get((scope, rid))
            if entry is None:
                raise ResponsesError("response not found or expired", "previous_response_id", "not_found", 404)
            return copy.deepcopy(entry[2])

    def delete(self, scope, rid):
        with self.lock:
            self.get(scope, rid)
            self._drop((scope, rid))
        return {"id": rid, "object": "response.deleted", "deleted": True}

    def prepare(self, scope, req):
        """Replay only input/output history; instructions and tool declarations belong to this request."""
        req = copy.deepcopy(req)
        previous = req.get("previous_response_id")
        if previous is not None and (not isinstance(previous, str) or not previous):
            raise ResponsesError("previous_response_id must be a non-empty string", "previous_response_id")
        if "store" in req and not isinstance(req["store"], bool):
            raise ResponsesError("store must be a boolean", "store")
        history = self.get(scope, previous)["history"] if previous else []
        items = req.get("input")
        if isinstance(items, str):
            items = [{"role": "user", "content": items}]
        if not isinstance(items, list):
            raise ResponsesError("input must be a string or an array", "input")
        req["input"] = history + items
        req["_response_history"] = copy.deepcopy(req["input"])
        req["_response_store"] = req.get("store", True)
        return req

    def put(self, scope, req, response):
        if not req.get("_response_store") or response.get("status") not in ("completed", "incomplete"):
            return
        value = {"response": copy.deepcopy(response), "history": req["_response_history"] + copy.deepcopy(response["output"])}
        size = len(json.dumps(value, ensure_ascii=False).encode("utf-8"))
        with self.lock:
            self._expire()
            if size > self.max_bytes:
                return
            key = (scope, response["id"])
            if key in self.entries:
                self._drop(key)
            while self.entries and (self.bytes + size > self.max_bytes or len(self.entries) >= self.max_entries):
                self._drop(next(iter(self.entries)))
            self.entries[key] = (size, time.monotonic(), value)
            self.bytes += size

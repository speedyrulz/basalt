"""A hold on one model: its new requests wait while an owner has work that needs the model idle, and its Service can be
exchanged for another one meanwhile.

  * `hold_model` starts it, with an owner and a reason that everyone refused meanwhile is told. One hold at a time.
  * A request counts itself in (`enter`) before anything of it is read with the model's settings and out (`exit`) at its end, so
    what came before the hold ends on the model it was read for; what comes later waits with a turn and is resolved again.
  * `claim` waits for the model to be idle and bars every swap, unload and sleep until `unclaim`: the time to end its engine
    and `replace` its Service. A load goes through the router's queue, where the claim would bar it too, so it comes after.
  * `release` lets the waiting requests go on.
"""
from __future__ import annotations

from collections import deque

from serve.adapted import base_of
from serve.engine.errors import EngineDied, GpuBusy, ModelBusy, QueueFull, ServerPaused
from serve.router_queue import FAILED, GRANTED, Turn
from serve.util.console import tagged

HOLD_POLL_S = 0.25          # a load that the router's queue did not start ends without a word to the lock


class Hold:
    def __init__(self, svc, owner: str, reason: str):
        self.svc, self.owner, self.reason = svc, owner, reason
        self.svcs = {svc}                               # the service and the ones it was exchanged for
        self.kept: deque[Turn] = deque()                # the requests that came since
        self.claiming = self.claimed = False

    @property
    def why(self) -> str:
        return f"{self.svc.model} is held by {self.owner}: {self.reason}"


class RouterHold:
    """Router's holds; Router supplies the lock, the queue and the services."""

    def may_hold(self, svc) -> None:
        """Raise why `svc` cannot be held now."""
        if self.stopping:
            raise EngineDied("the server is stopping")
        if self.paused:
            raise ServerPaused("the server is paused; POST /wake first")
        if self.slept or self._sleep_control:
            raise GpuBusy("GPU control is held; POST /wake first")
        if self.hold is not None:
            raise ModelBusy(self.hold.why)
        if base_of(svc) in self._deleting | self._deleted:
            raise ModelBusy(f"{svc.model}'s pack was deleted, or is being deleted")

    def hold_model(self, svc, owner: str, reason: str) -> Hold:
        with self.cv:
            self.may_hold(svc)
            self.hold = Hold(base_of(svc), owner, reason)
            return self.hold

    def held(self, svc) -> Hold | None:
        """The hold on `svc`'s model. Caller holds the lock."""
        return self.hold if self.hold is not None and base_of(svc) in self.hold.svcs else None

    def enter(self, svc, after: Turn | None = None) -> Turn | None:
        """Count a request in on its model. Instead a turn to wait with while the model is held, or when `svc` was exchanged
        since it was looked up: once granted, the name is looked up again, and the next turn is taken `after` this one."""
        svc = base_of(svc)
        with self.cv:
            hold = self.held(svc)
            turn = Turn(svc, holds=False, at=self.clock(), after=after)
            if svc not in self.services:
                turn.state = GRANTED
            elif hold is None or self.paused or self.stopping:      # join() refuses it
                self.inside[svc] += 1
                return None
            else:
                self.check_room(turn)
                hold.kept.append(turn)
            return turn

    def exit(self, svc) -> None:
        with self.cv:
            svc = base_of(svc)
            self.inside[svc] -= 1
            if not self.inside[svc]:
                del self.inside[svc]
            if self.hold is not None:
                self.cv.notify_all()

    def check_room(self, turn: Turn) -> None:
        """Give `turn` a place among the waiting requests; QueueFull when `max_queue` wait ahead of it already and its request
        had none before. Caller holds the lock."""
        if not turn.placed and self.max_queue and sum(t.priority <= turn.priority for t in self.waiting()) >= self.max_queue:
            self.refused["full"] += 1
            print(tagged("queue", f"full: {turn.svc.model} refused, {self.max_queue} waiting (max-queue)"), flush=True)
            raise QueueFull(f"{self.max_queue} requests are waiting already (max-queue); try again shortly")
        turn.placed = True

    def waiting(self, svc=None) -> list[Turn]:
        """The turns of waiting requests, for `svc` or for every model. Caller holds the lock."""
        queued = [t for t in self.queue if t.holds and (svc is None or t.svc is svc)]
        return queued + list(self.hold.kept) if self.hold is not None and (svc is None or self.held(svc)) else queued

    def drained(self, hold: Hold) -> bool:
        """Whether nothing runs, waits or loads on the held model. Caller holds the lock."""
        svc = hold.svc
        return not (self.inside[svc] or self.busy[svc] or any(t.svc is svc for t in self.queue)
                    or any(r.loading for r in self.replicas_for(svc)))

    def claim(self, hold: Hold, check=lambda: None) -> None:
        """Wait until the held model is idle and no swap, unload or sleep runs, then bar them. `check()`, called with the
        lock held, raises what ends the wait."""
        with self.cv:
            hold.claiming = True                        # no swap starts in front of an idle held model
            try:
                while True:
                    if self.stopping:
                        raise EngineDied("the server is stopping")
                    check()
                    if self.drained(hold) and self.swap is None and self._unloading is None:
                        break
                    self.cv.wait(HOLD_POLL_S)
            finally:
                hold.claiming = False
                self.cv.notify_all()
            hold.claimed, self._unloading = True, hold.svc

    def unclaim(self, hold: Hold) -> None:
        with self.cv:
            hold.claimed, self._unloading = False, None
            self.cv.notify_all()

    def release(self, hold: Hold) -> None:
        with self.cv:
            self.hold = None
            self._end_kept(hold, GRANTED)
            self.cv.notify_all()

    def _end_kept(self, hold: Hold, state: str, error: Exception | None = None) -> None:
        for turn in hold.kept:
            turn.state, turn.error = state, error
        hold.kept.clear()

    def fail_kept(self, error: Exception) -> None:
        """End the wait of the held model's requests: nothing will serve them. Caller holds the lock."""
        if self.hold is not None:
            self._end_kept(self.hold, FAILED, error)
            self.cv.notify_all()

    def end_engines(self, svc) -> None:
        """End every engine of the claimed `svc`, parked ones too; EngineStuck when one still runs."""
        for r in self.replicas_for(svc):
            if self.cache is not None:
                with self.park_lock:
                    if r in self.cache:
                        self._evict(r, "its settings change")
                        continue
            if r.loaded():
                r.swap_out()

    def replace(self, hold: Hold, new, replicas: list, adapted: list, file: str) -> None:
        """Put `new`, its `replicas` and its adapter entries' services in the place of the claimed service, unloaded. The
        lists are replaced whole: the status routes walk them without the lock."""
        with self.cv:
            if self.stopping:
                raise EngineDied("the server is stopping")
            old = hold.svc
            gone = self.replicas_for(old)
            pools = {s: p for s, p in self.pools.items() if s is not old}
            if len(replicas) > 1:
                pools[new] = list(replicas)
            self.pools = pools
            self.primary = {r: s for s, p in pools.items() for r in p}
            self.services = [new if s is old else s for s in self.services]
            self.adapted = [v for v in self.adapted if base_of(v) is not old] + list(adapted)
            self.engines = [r for s in self.services for r in self.replicas_for(s)]
            for book in (self.busy, self.in_flight, self.forced_in_flight, self.pool_sessions, self.pool_session_cursors,
                         self.pool_prefixes, self.active):
                for r in gone:
                    book.pop(r, None)
            self.errors.pop(id(old), None)
            if self._front is old:
                self._front = new
            for r in replicas:
                r.telemetry = getattr(self.shared, "telemetry", None)
            hold.svc = self._unloading = new
            hold.svcs.add(new)
            index = next((i for i, slot in enumerate(self.registry.slots) if slot.svc is old), None) if self.registry else None
        if index is not None:
            self.registry.replace(index, new, adapted, file)

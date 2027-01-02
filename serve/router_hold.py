"""A hold on one model, or on every model at once: new requests wait while an owner has work that needs the engines idle, and a
held model's Service can be exchanged for another one meanwhile.

  * `hold_model` starts it, with an owner and a reason that everyone refused meanwhile is told. One hold at a time.
  * A request counts itself in (`enter`) before anything of it is read with the model's settings and out (`exit`) at its end, so
    what came before the hold ends on the model it was read for; what comes later waits with a turn and is resolved again.
  * `claim` waits for the model to be idle and bars every swap, unload and sleep until `unclaim`: the time to end its engine
    and `replace` its Service. A load goes through the router's queue, where the claim would bar it too, so it comes after.
  * `hold_server` holds every model for work that needs the cards themselves. It is claimed from the start or refused: it takes
    each engine's own turn too, which an idle sleep, an unload, a resize and the load at start take past the router. Work that
    needs the cards empty ends every engine (`end_server`), and `load_ended` loads again what was loaded.
  * `release` lets the waiting requests go on, and ends a claim that is left.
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
        self.svcs = {svc}                               # the service and the ones it was exchanged for; {None}: every model
        self.turns: list = []                           # the engine turns (Service.fifo) a hold on every model has taken
        self.kept: deque[Turn] = deque()                # the requests that came since
        self.ended: list = []                           # the models `end_server` took out, least recently used first
        self.claiming = self.claimed = False

    @property
    def why(self) -> str:
        return f"{self.svc.model if self.svc is not None else 'the server'} is held by {self.owner}: {self.reason}"


class RouterHold:
    """Router's holds; Router supplies the lock, the queue and the services."""

    def may_hold(self, svc=None) -> None:
        """Raise why `svc`, or any model for None, cannot be held now."""
        if self.stopping:
            raise EngineDied("the server is stopping")
        if self.paused:
            raise ServerPaused("the server is paused; POST /wake first")
        if self.slept or self._sleep_control:
            raise GpuBusy("GPU control is held; POST /wake first")
        if self.hold is not None:
            raise ModelBusy(self.hold.why)
        if svc is not None and base_of(svc) in self._deleting | self._deleted:
            raise ModelBusy(f"{svc.model}'s pack was deleted, or is being deleted")

    def hold_model(self, svc, owner: str, reason: str) -> Hold:
        with self.cv:
            self.may_hold(svc)
            self.hold = Hold(base_of(svc), owner, reason)
            return self.hold

    def hold_server(self, owner: str, reason: str) -> Hold:
        """Hold and claim every model at once; ModelBusy when anything runs, waits, loads, sleeps or unloads, with nothing held."""
        with self.cv:
            self.may_hold()
            hold, free = Hold(None, owner, reason), self.drained(None) and self.swap is None and self._unloading is None
            for r in self.engines if free else ():
                if not (free := r.fifo.acquire(blocking=False)):
                    break
                hold.turns.append(r.fifo)
            if not free:
                self._end_turns(hold)
                raise ModelBusy("a model is loading, unloading or serving a request; try again once the server is idle")
            self.hold, hold.claimed, self._unloading = hold, True, hold
            return hold

    def held(self, svc) -> Hold | None:
        """The hold on `svc`'s model. Caller holds the lock."""
        hold = self.hold
        return hold if hold is not None and (hold.svc is None or base_of(svc) in hold.svcs) else None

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
        if self.hold is None or svc is not None and not self.held(svc):
            return queued
        return queued + [t for t in self.hold.kept if svc is None or self.hold.svc is not None or t.svc is svc]

    def drained(self, svc) -> bool:
        """Whether nothing runs, waits or loads on `svc`, or on any model for None. Caller holds the lock."""
        if svc is None:
            return not (self.inside or self.running or self.queue or any(r.loading for r in self.engines))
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
                    if self.drained(hold.svc) and self.swap is None and self._unloading is None:
                        break
                    self.cv.wait(HOLD_POLL_S)
            finally:
                hold.claiming = False
                self.cv.notify_all()
            hold.claimed, self._unloading = True, hold.svc

    def unclaim(self, hold: Hold) -> None:
        with self.cv:
            hold.claimed, self._unloading = False, None
            self._end_turns(hold)
            self.cv.notify_all()

    @staticmethod
    def _end_turns(hold: Hold) -> None:
        while hold.turns:
            hold.turns.pop().release()

    def release(self, hold: Hold) -> None:
        with self.cv:
            if hold.claimed:
                self.unclaim(hold)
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

    def end_server(self, hold: Hold) -> None:
        """End every engine under a hold on all models, parked ones too; EngineStuck when one still runs."""
        with self.cv:
            hold.ended = [s for s in self.active if any(r.loaded() for r in self.replicas_for(s))]
            for svc in hold.ended:                      # not loaded from here on, so `load_ended` or a request loads it
                del self.active[svc]
        for r in self.engines:
            if self.cache is not None:
                with self.park_lock:
                    if r in self.cache:
                        self.cache.take(r)
                        r.end(parked=True)
                        continue
            if r.loaded():
                r.end()

    def load_ended(self, hold: Hold) -> None:
        """Load the models again that `end_server` took out, before the requests that waited go on. A server paused meanwhile
        stays unloaded and paused: the first request after the pause loads its model."""
        self.unclaim(hold)
        try:
            turns = [self.preload(svc) for svc in hold.ended]
        except (ServerPaused, GpuBusy):
            return
        for turn in turns:
            self.wait(turn, None)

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

"""The store of Responses replies by itself: what it holds, in which order it lets go, and whose each reply is."""
import json
import threading
import time

import pytest

from serve.api import response_store
from serve.api.response_store import KEPT_S, RECORD_BYTES, ResponseStore
from serve.api.responses import ResponsesError, input_messages
from serve.engine.errors import QueueFull

ROOM = 1 << 20


def store_of(max_bytes=ROOM, max_input=ROOM):
    store = ResponseStore(max_bytes, max_input)
    store.now = 1000.0
    store.clock = lambda: store.now
    return store


def reply(rid, *output):
    return {"id": rid, "status": "completed", "store": True, "output": list(output)}


def text(value, role="assistant"):
    return {"type": "message", "role": role, "status": "completed", "content": [{"type": "output_text", "text": value}]}


def expand(store, owner, req):
    """One request that ends at once."""
    *result, held = store.expand(owner, req)
    store.release(held)
    return tuple(result)


def get(store, owner, rid):
    with store.reading(owner, rid) as answer:
        return answer


def turn(store, rid, previous=None, owner="a", given="hi", output="ok"):
    """Run one stored turn: whether it was kept."""
    _, _, keep = expand(store, owner, {"input": given, "previous_response_id": previous})
    return keep(reply(rid, text(output)))


def ids(store, owner="a"):
    return [rid for who, rid in store.records if who == owner]


def refused(store, owner, rid, given="more", status=400, code="previous_response_not_found"):
    with pytest.raises(ResponsesError) as e:
        expand(store, owner, {"input": given, "previous_response_id": rid})
    assert (e.value.status, e.value.code, e.value.param) == (status, code, "previous_response_id")
    return str(e.value)


def check_bytes(store):
    assert store.bytes == sum(r.size for r in store.records.values()) <= store.max_bytes


def test_a_chain_is_the_input_a_stateless_client_would_send():
    store = store_of()
    call = {"type": "function_call", "name": "read", "call_id": "c", "arguments": "{}", "status": "completed"}
    _, before, keep = expand(store, "a", {"input": "read it", "instructions": "old", "tools": [{"type": "function"}]})
    assert before == 0 and keep(reply("r1", call))
    result = {"type": "function_call_output", "call_id": "c", "output": "contents"}
    req, before, keep = expand(store, "a", {"input": [result], "instructions": "new", "previous_response_id": "r1"})
    assert before == 2 and req["input"] == [{"type": "message", "role": "user", "content": "read it"}, call, result]
    assert req["instructions"] == "new" and "tools" not in req
    assert keep(reply("r2", text("done")))
    req, before, _ = expand(store, "a", {"input": "thanks", "previous_response_id": "r2"})
    assert before == 4
    assert [m["role"] for m in input_messages(req)] == ["user", "assistant", "tool", "assistant", "user"]
    assert get(store, "a", "r2") == reply("r2", text("done"))


def test_store_false_continues_but_is_not_kept_and_bad_types_are_refused():
    store = store_of()
    assert turn(store, "r1")
    req, before, keep = expand(store, "a", {"input": "x", "previous_response_id": "r1", "store": False})
    assert before == 2 and len(req["input"]) == 3 and keep is None
    assert expand(store, "a", {"input": "x", "store": None})[2] is not None
    for field, value in (("store", "yes"), ("store", 1), ("previous_response_id", 5), ("previous_response_id", ["r1"])):
        with pytest.raises(ResponsesError) as e:
            expand(store, "a", {"input": "x", field: value})
        assert e.value.param == field and e.value.status == 400
    assert expand(store, "a", {"previous_response_id": "r1"})[2] is None     # no input: its own refusal follows


def test_another_owners_id_is_as_unknown_as_a_wrong_one():
    store = store_of()
    assert turn(store, "r1", owner="a")
    assert get(store, "b", "r1") is None and store.delete("b", "r1") is False
    assert refused(store, "b", "r1").replace("r1", "no") == refused(store, "b", "no")
    assert get(store, "a", "r1") is not None
    assert turn(store, "r1", owner="b", output="mine")          # the same id of two owners: two replies
    assert get(store, "a", "r1")["output"] == [text("ok")]
    assert store.delete("b", "r1") and get(store, "a", "r1") is not None
    check_bytes(store)


def test_the_least_recently_used_goes_first_and_a_turn_before_those_it_needs():
    one = store_of()
    turn(one, "r")
    size = one.bytes
    store = store_of(max_bytes=size * 4 + size // 2)
    assert turn(store, "a1") and turn(store, "a2", "a1") and turn(store, "a3", "a2") and turn(store, "b1")
    expand(store, "a", {"input": "x", "previous_response_id": "a2"})     # used again: b1 and a3 are now the oldest
    assert turn(store, "c1")
    assert "a3" not in ids(store) and {"a1", "a2", "b1", "c1"} == set(ids(store))
    assert turn(store, "c2", "c1")
    assert set(ids(store)) == {"a1", "a2", "c1", "c2"}
    assert turn(store, "c3", "c2")
    assert set(ids(store)) == {"a1", "c1", "c2", "c3"}                  # a2 before a1
    check_bytes(store)


def test_two_branches_share_the_reply_they_both_continue():
    store = store_of()
    assert turn(store, "r") and turn(store, "left", "r", given="L") and turn(store, "right", "r", given="R")
    for rid, said in (("left", "L"), ("right", "R")):
        req, before, _ = expand(store, "a", {"input": "x", "previous_response_id": rid})
        assert before == 4 and req["input"][2]["content"] == said
    assert store.delete("a", "left")
    assert expand(store, "a", {"input": "x", "previous_response_id": "right"})[1] == 4


def test_a_conversation_over_the_budget_is_not_kept_further_and_pushes_nothing_out(capsys):
    store = store_of(max_bytes=8000)
    assert turn(store, "other") and turn(store, "r1")
    before = dict(store.records)
    assert turn(store, "huge", given="x" * 9000) is False
    assert turn(store, "r2", "r1", output="y" * 6000) is False         # fits alone, not with what it continues
    assert dict(store.records) == before
    check_bytes(store)
    assert capsys.readouterr().out.count("was not stored") == 1


def test_many_tiny_replies_are_bounded():
    store = store_of(max_bytes=RECORD_BYTES * 10)
    for i in range(50):
        assert turn(store, f"r{i}")
    assert len(store.records) < 10
    check_bytes(store)


def test_a_reply_ends_an_hour_after_its_last_use_and_its_conversation_with_it():
    store = store_of()
    assert turn(store, "r1") and turn(store, "r2", "r1") and turn(store, "idle")
    store.now += KEPT_S - 1
    expand(store, "a", {"input": "x", "previous_response_id": "r2"})
    store.now += 1
    assert get(store, "a", "idle") is None and ids(store) == ["r2", "r1"]
    store.now += KEPT_S - 2
    assert get(store, "a", "r1") is not None                            # a read does not renew it
    store.now += 1
    assert get(store, "a", "r1") is None and store.bytes == 0
    refused(store, "a", "r2")


def test_an_idle_store_lets_go_on_time(monkeypatch):
    monkeypatch.setattr(response_store, "KEPT_S", 1.5)
    store = ResponseStore(ROOM, ROOM)
    assert turn(store, "old", given="PRIVATE")
    time.sleep(0.7)
    assert turn(store, "new")
    until = time.monotonic() + 20
    while len(store.records) == 2 and time.monotonic() < until:
        time.sleep(0.02)
    assert "old" not in ids(store)                                      # and the timer goes on for the other
    while store.timer is not None and time.monotonic() < until:
        time.sleep(0.02)
    assert store.timer is None and not store.records and store.bytes == 0


def test_an_empty_previous_id_is_not_given():
    store = store_of()
    req, before, keep = expand(store, "a", {"input": "x", "previous_response_id": ""})
    assert before == 0 and len(req["input"]) == 1 and keep(reply("r1", text("ok")))
    assert expand(store, "a", {"input": "y", "previous_response_id": "r1"})[1] == 2


def test_deleting_a_turn_ends_what_follows_also_while_it_runs():
    store = store_of()
    assert turn(store, "r1") and turn(store, "r2", "r1") and turn(store, "r3", "r2")
    _, _, keep = expand(store, "a", {"input": "x", "previous_response_id": "r3"})
    assert store.delete("a", "r2") and not store.delete("a", "r2")
    assert keep(reply("r4", text("late"))) is False
    assert get(store, "a", "r4") is None and get(store, "a", "r3") is not None
    refused(store, "a", "r3")
    check_bytes(store)


def test_the_expanded_input_has_a_limit_checked_before_it_is_parsed(monkeypatch):
    store = store_of()
    assert turn(store, "r1", given="a" * 1000) and turn(store, "r2", "r1", given="b" * 1000)
    held = sum(len(r.input) + len(r.output) for r in store.records.values())
    new = len(json.dumps([{"type": "message", "role": "user", "content": "c"}]))
    store.max_input = held + new
    req, _, _ = expand(store, "a", {"input": "c", "previous_response_id": "r2"})
    assert len(req["input"]) == 5
    monkeypatch.setattr(response_store.json, "loads", lambda *a: pytest.fail("parsed"))
    assert "larger than" in refused(store, "a", "r2", given="cc", status=413, code=None)


def test_what_open_requests_hold_together_has_a_limit(monkeypatch):
    store = store_of(max_input=10_000)
    assert turn(store, "r1", given="a" * 4000)
    ask = {"input": "x", "previous_response_id": "r1"}
    one = store.expand("a", ask)[3]
    assert 4000 < one == store.held < 5000
    two = store.expand("a", ask)[3]
    with monkeypatch.context() as m:
        m.setattr(response_store.json, "loads", lambda *a: pytest.fail("parsed"))
        for refused_one in (lambda: store.expand("a", ask), lambda: get(store, "a", "r1")):
            with pytest.raises(QueueFull):
                refused_one()
    assert store.held == one + two
    assert store.expand("a", {"input": "x" * 20_000})[3] == 0           # a request that continues nothing holds nothing
    store.release(one)
    with store.reading("a", "r1") as answer:
        assert get(store, "a", "no") is None
        assert answer["id"] == "r1" and store.held > two
    assert store.held == two
    store.release(two)

    def no_memory(*a):
        raise MemoryError
    with monkeypatch.context() as m:
        m.setattr(response_store.json, "loads", no_memory)
        for fails in (lambda: store.expand("a", ask), lambda: get(store, "a", "r1")):
            with pytest.raises(MemoryError):
                fails()
    assert store.held == 0
    store.max_input = 100                                               # a reply alone is read whatever its size
    with store.reading("a", "r1") as answer:
        assert answer["id"] == "r1" and get(store, "a", "no") is None


def test_a_call_that_was_cut_off_is_not_replayed():
    store = store_of()
    cut = {"type": "function_call", "name": "f", "call_id": "c", "arguments": '{"a', "status": "incomplete"}
    _, _, keep = expand(store, "a", {"input": "go"})
    assert keep(reply("r1", text("Looking."), cut))
    req, before, _ = expand(store, "a", {"input": "go on", "previous_response_id": "r1"})
    assert before == 2 and req["input"][1] == text("Looking.")
    assert get(store, "a", "r1")["output"][1] == cut


def test_text_with_half_an_emoji_is_stored_as_it_came():
    store = store_of()
    assert turn(store, "r1", given="half \ud83d", output="\ud83d é 世界")
    req, _, _ = expand(store, "a", {"input": "x", "previous_response_id": "r1"})
    assert req["input"][0]["content"] == "half \ud83d" and req["input"][1]["content"][0]["text"] == "\ud83d é 世界"


def test_a_stored_turn_shares_nothing_with_the_request_or_the_answer():
    store = store_of()
    items = [{"role": "user", "content": [{"type": "input_text", "text": "first"}]}]
    _, _, keep = expand(store, "a", {"input": items})
    answer = reply("r1", text("ok"))
    assert keep(answer)
    items[0]["content"][0]["text"] = answer["output"][0]["content"][0]["text"] = "changed"
    get(store, "a", "r1")["output"].clear()
    req, _, _ = expand(store, "a", {"input": "x", "previous_response_id": "r1"})
    assert "changed" not in json.dumps(req) and len(req["input"]) == 3


def test_threads_keep_the_books_straight():
    store = store_of(max_bytes=60_000)
    errors = []

    def work(name):
        try:
            previous = None
            for i in range(120):
                rid = f"{name}-{i}"
                try:
                    kept = turn(store, rid, previous, owner=name, given="g" * (i * 7 % 900))
                except ResponsesError:
                    kept = False
                previous = rid if kept and i % 9 else None
                if i % 5 == 0:
                    store.delete(name, f"{name}-{i - 3}")
                get(store, name, rid)
        except Exception as e:
            errors.append(e)
    threads = [threading.Thread(target=work, args=(f"t{n}",)) for n in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    check_bytes(store)

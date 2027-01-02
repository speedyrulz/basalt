"""CPU coverage of Responses continuation, isolation and bounded retention."""
import pytest
from serve.api.response_store import ResponseStore
from serve.api.responses import ResponsesError, input_messages


def complete(store, scope, request, rid="resp_a", output=None):
    req = store.prepare(scope, request)
    store.put(scope, req, {"id": rid, "status": "completed", "output": output or []})
    return req


def test_previous_tool_history_and_new_instructions():
    store = ResponseStore(10000)
    call = {"type": "function_call", "name": "read", "call_id": "c", "arguments": "{}"}
    complete(store, "a", {"input": "read file", "instructions": "old"}, output=[call])
    req = store.prepare("a", {"previous_response_id": "resp_a", "instructions": "new",
                              "input": [{"type": "function_call_output", "call_id": "c", "output": "contents"}]})
    messages = input_messages(req)
    assert messages[0]["content"] == "new"
    assert messages[-1]["role"] == "tool"
    assert "old" not in str(messages)
    assert "tools" not in req


def test_scope_and_store_false():
    store = ResponseStore(10000)
    complete(store, "a", {"input": "secret"})
    with pytest.raises(ResponsesError):
        store.get("b", "resp_a")
    complete(store, "a", {"input": "hidden", "store": False}, "resp_b")
    with pytest.raises(ResponsesError):
        store.get("a", "resp_b")
    assert store.delete("a", "resp_a")["deleted"]
    with pytest.raises(ResponsesError):
        store.get("a", "resp_a")


def test_bounded_and_expired():
    store = ResponseStore(10000, max_entries=1)
    complete(store, "a", {"input": "one"})
    complete(store, "a", {"input": "two"}, "resp_b")
    with pytest.raises(ResponsesError):
        store.get("a", "resp_a")
    assert len(store.entries) == 1 and store.bytes <= store.max_bytes
    store.ttl = 0
    with pytest.raises(ResponsesError):
        store.get("a", "resp_b")
    assert store.bytes == 0


def test_oversized_turn_preserves_other_histories():
    store = ResponseStore(10000)
    for scope in ("a", "b"):
        complete(store, scope, {"input": "keep"}, f"resp_{scope}")
    before = dict(store.entries)
    complete(store, "a", {"input": "x" * 20000}, "resp_large")
    assert store.entries == before
    assert store.bytes == sum(entry[0] for entry in before.values())
    assert store.prepare("a", {"previous_response_id": "resp_a", "input": "continue"})["input"][0]["content"] == "keep"
    with pytest.raises(ResponsesError) as error:
        store.prepare("a", {"previous_response_id": "resp_large", "input": "continue"})
    assert error.value.status == 404

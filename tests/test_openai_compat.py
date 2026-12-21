import json

import pytest

from app_intel.ask import TOOL_SCHEMAS, AskError
from app_intel.openai_compat import HttpError, OpenAICompatAskModel


class FakeTransport:
    """Records requests and replays scripted responses (dicts) or raises scripted errors."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []

    def __call__(self, url, headers, payload):
        self.requests.append((url, headers, json.loads(json.dumps(payload))))
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _text(content, prompt=10, completion=5):
    return {
        "choices": [{"message": {"role": "assistant", "content": content}}],
        "usage": {"prompt_tokens": prompt, "completion_tokens": completion},
    }


def _calls(*calls):
    return {
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {"id": cid, "type": "function", "function": {"name": name, "arguments": args}}
                        for cid, name, args in calls
                    ],
                }
            }
        ],
        "usage": {"prompt_tokens": 100, "completion_tokens": 20},
    }


def _model(*responses, **kwargs):
    transport = FakeTransport(*responses)
    model = OpenAICompatAskModel(
        "key-123", base_url="https://api.example.test/v1/", transport=transport, sleep=lambda _s: None, **kwargs
    )
    return model, transport


def test_session_converts_gemini_style_schemas_to_openai_tools():
    model, _ = _model()
    session = model.start_session("m", "SYSTEM", TOOL_SCHEMAS)

    assert session["messages"][0] == {"role": "system", "content": "SYSTEM"}
    tool = session["tools"][0]
    assert tool["type"] == "function"
    assert tool["function"]["name"] == TOOL_SCHEMAS[0]["name"]
    params = tool["function"]["parameters"]
    assert params["type"] == "object"
    assert params["properties"]["pattern"]["type"] == "string"


def test_text_answer_and_usage():
    model, transport = _model(_text("hello", prompt=12, completion=3))
    session = model.start_session("openai/gpt-oss-120b", "SYS", TOOL_SCHEMAS)

    turn = model.send(session, user_message="question")

    assert turn.text == "hello"
    assert turn.tool_calls == []
    assert (turn.input_tokens, turn.output_tokens) == (12, 3)
    url, headers, payload = transport.requests[0]
    assert url == "https://api.example.test/v1/chat/completions"
    assert headers["Authorization"] == "Bearer key-123"
    assert headers["User-Agent"]
    assert payload["model"] == "openai/gpt-oss-120b"
    assert payload["messages"][-1] == {"role": "user", "content": "question"}


def test_tool_calls_round_trip_with_matching_ids():
    model, transport = _model(
        _calls(("c1", "search_code", '{"pattern": "cdn"}'), ("c2", "get_manifest", "{}")),
        _text("done"),
    )
    session = model.start_session("m", "SYS", TOOL_SCHEMAS)

    first = model.send(session, user_message="q")
    assert first.tool_calls == [("search_code", {"pattern": "cdn"}), ("get_manifest", {})]

    second = model.send(session, tool_results=[("search_code", {"hits": 1}), ("get_manifest", {"perms": []})])
    assert second.text == "done"

    sent = transport.requests[1][2]["messages"]
    assistant = sent[-3]
    assert assistant["role"] == "assistant" and len(assistant["tool_calls"]) == 2
    assert sent[-2] == {"role": "tool", "tool_call_id": "c1", "content": json.dumps({"hits": 1})}
    assert sent[-1] == {"role": "tool", "tool_call_id": "c2", "content": json.dumps({"perms": []})}


def test_unparseable_tool_arguments_become_empty():
    model, _ = _model(_calls(("c1", "get_manifest", "not json")))
    session = model.start_session("m", "SYS", TOOL_SCHEMAS)

    turn = model.send(session, user_message="q")

    assert turn.tool_calls == [("get_manifest", {})]


def test_rate_limit_is_retried_then_succeeds():
    model, transport = _model(HttpError(429, "slow down", retry_after=0), _text("ok"))
    session = model.start_session("m", "SYS", TOOL_SCHEMAS)

    assert model.send(session, user_message="q").text == "ok"
    assert len(transport.requests) == 2


def test_other_http_errors_raise_ask_error_with_status():
    model, _ = _model(HttpError(401, "invalid api key"))
    session = model.start_session("m", "SYS", TOOL_SCHEMAS)

    with pytest.raises(AskError) as exc:
        model.send(session, user_message="q")
    assert "401" in str(exc.value) and "invalid api key" in str(exc.value)


def test_rate_limit_gives_up_after_retries():
    model, transport = _model(*[HttpError(429, "slow", retry_after=0) for _ in range(10)], max_retries=2)
    session = model.start_session("m", "SYS", TOOL_SCHEMAS)

    with pytest.raises(AskError) as exc:
        model.send(session, user_message="q")
    assert "429" in str(exc.value)
    assert len(transport.requests) == 3


def test_malformed_generation_is_retried():
    body = '{"error":{"code":"output_parse_failed","message":"Parsing failed."}}'
    model, transport = _model(HttpError(400, body), HttpError(400, body), _text("ok"))
    session = model.start_session("m", "SYS", TOOL_SCHEMAS)

    assert model.send(session, user_message="q").text == "ok"
    assert len(transport.requests) == 3


def test_other_400_errors_are_not_retried():
    model, transport = _model(HttpError(400, '{"error":{"code":"invalid_request_error"}}'), _text("ok"))
    session = model.start_session("m", "SYS", TOOL_SCHEMAS)

    with pytest.raises(AskError):
        model.send(session, user_message="q")
    assert len(transport.requests) == 1


def test_oversized_tool_result_is_cut():
    model, transport = _model(
        _calls(("c1", "search_code", "{}")), _text("done"), max_tool_chars=1000
    )
    session = model.start_session("m", "SYS", TOOL_SCHEMAS)
    model.send(session, user_message="q")

    model.send(session, tool_results=[("search_code", {"blob": "x" * 50_000})])

    tool_message = transport.requests[1][2]["messages"][-1]
    assert len(tool_message["content"]) < 1200
    assert "truncated" in tool_message["content"]


def test_old_tool_results_are_stubbed_when_the_request_gets_too_big():
    model, transport = _model(
        _calls(("c1", "search_code", "{}")),
        _calls(("c2", "search_code", "{}")),
        _text("done"),
        max_tool_chars=20_000,
        max_context_tokens=2500,
    )
    session = model.start_session("m", "SYS", TOOL_SCHEMAS)
    model.send(session, user_message="q")
    model.send(session, tool_results=[("search_code", {"blob": "a" * 6000})])
    model.send(session, tool_results=[("search_code", {"blob": "b" * 6000})])

    last = transport.requests[2][2]["messages"]
    tool_messages = [m for m in last if m["role"] == "tool"]
    assert "dropped" in tool_messages[0]["content"]  # oldest was stubbed
    assert "bbbb" in tool_messages[1]["content"]  # newest kept
    assert [m["tool_call_id"] for m in tool_messages] == ["c1", "c2"]


def test_rate_limit_wait_comes_from_the_error_body():
    body = '{"error":{"message":"Rate limit reached. Please try again in 20.9175s. Need more tokens?"}}'
    slept = []
    transport = FakeTransport(HttpError(429, body), HttpError(429, "Please try again in 350ms."), _text("ok"))
    model = OpenAICompatAskModel("k", transport=transport, sleep=slept.append)
    session = model.start_session("m", "SYS", TOOL_SCHEMAS)

    assert model.send(session, user_message="q").text == "ok"
    assert 20.9 <= slept[0] <= 22
    assert 0.3 <= slept[1] <= 1.5


def test_old_results_are_shortened_before_they_are_dropped():
    model, transport = _model(
        _calls(("c1", "search_code", "{}")),
        _calls(("c2", "search_code", "{}")),
        _text("done"),
        max_tool_chars=20_000,
        max_context_tokens=3300,
    )
    session = model.start_session("m", "SYS", TOOL_SCHEMAS)
    model.send(session, user_message="q")
    model.send(session, tool_results=[("search_code", {"blob": "a" * 4000})])
    model.send(session, tool_results=[("search_code", {"blob": "b" * 4000})])

    tool_messages = [m for m in transport.requests[2][2]["messages"] if m["role"] == "tool"]
    assert "aaaa" in tool_messages[0]["content"]  # head kept
    assert len(tool_messages[0]["content"]) < 1000  # but shortened
    assert len(tool_messages[1]["content"]) > 3000  # newest untouched


def test_disable_tools_removes_tools_from_later_requests():
    model, transport = _model(_text("final"))
    session = model.start_session("m", "SYS", TOOL_SCHEMAS)

    model.disable_tools(session)
    model.send(session, user_message="answer now")

    assert "tools" not in transport.requests[0][2]


def test_tool_use_failed_is_retried():
    body = '{"error":{"code":"tool_use_failed","message":"Tool choice is none, but model called a tool"}}'
    model, transport = _model(HttpError(400, body), _text("ok"))
    session = model.start_session("m", "SYS", TOOL_SCHEMAS)

    assert model.send(session, user_message="q").text == "ok"
    assert len(transport.requests) == 2

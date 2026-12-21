"""Ask backend for any OpenAI-compatible chat API (Groq, Cerebras, OpenRouter, ...)."""

import json
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

from app_intel.ask import AskError, ModelTurn

GROQ_BASE_URL = "https://api.groq.com/openai/v1"
USER_AGENT = "app-intel/0.1"  # Cloudflare-fronted APIs reject urllib's default agent.
MAX_RETRY_WAIT_SEC = 60.0


class HttpError(Exception):
    """A non-2xx response from the API."""

    def __init__(self, status: int, body: str, retry_after: float | None = None):
        super().__init__(f"HTTP {status}: {body}")
        self.status = status
        self.body = body
        self.retry_after = retry_after


Transport = Callable[[str, dict[str, str], dict[str, Any]], dict[str, Any]]


def _urllib_post(url: str, headers: dict[str, str], payload: dict[str, Any]) -> dict[str, Any]:
    request = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raw = exc.headers.get("retry-after")
        try:
            retry_after = float(raw) if raw is not None else None
        except ValueError:
            retry_after = None
        raise HttpError(exc.code, body, retry_after) from exc


def _json_schema(node: Any) -> Any:
    """Gemini-style schemas use upper-case types (`OBJECT`); JSON Schema wants lower-case."""
    if isinstance(node, dict):
        return {
            key: (value.lower() if key == "type" and isinstance(value, str) else _json_schema(value))
            for key, value in node.items()
        }
    if isinstance(node, list):
        return [_json_schema(item) for item in node]
    return node


class OpenAICompatAskModel:
    """Multi-turn tool-calling adapter over `POST {base_url}/chat/completions`."""

    def __init__(
        self,
        api_key: str,
        base_url: str = GROQ_BASE_URL,
        *,
        transport: Transport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        max_retries: int = 4,
    ):
        self._api_key = api_key
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._transport = transport or _urllib_post
        self._sleep = sleep
        self._max_retries = max_retries

    def start_session(
        self, model_name: str, system_prompt: str, tool_schemas: list[dict[str, Any]]
    ) -> dict[str, Any]:
        tools = [
            {
                "type": "function",
                "function": {
                    "name": schema["name"],
                    "description": schema["description"],
                    "parameters": _json_schema(schema.get("parameters") or {"type": "OBJECT", "properties": {}}),
                },
            }
            for schema in tool_schemas
        ]
        return {
            "model": model_name,
            "messages": [{"role": "system", "content": system_prompt}],
            "tools": tools,
            "pending_ids": [],
        }

    def send(
        self,
        session: dict[str, Any],
        user_message: str | None = None,
        tool_results: list[tuple[str, dict[str, Any]]] | None = None,
    ) -> ModelTurn:
        messages = session["messages"]
        if user_message is not None:
            messages.append({"role": "user", "content": user_message})
        if tool_results is not None:
            # Results arrive in the same order as the tool calls of the previous turn.
            ids = session["pending_ids"]
            for index, (_name, payload) in enumerate(tool_results):
                call_id = ids[index] if index < len(ids) else f"call_{index}"
                messages.append(
                    {"role": "tool", "tool_call_id": call_id, "content": json.dumps(payload, default=str)}
                )
            session["pending_ids"] = []

        body = {
            "model": session["model"],
            "messages": messages,
            "tools": session["tools"],
            "temperature": 0.1,
        }
        data = self._post(session["model"], body)

        choices = data.get("choices") or []
        message = choices[0].get("message", {}) if choices else {}
        messages.append(
            {key: value for key, value in message.items() if key in ("role", "content", "tool_calls")}
            | {"role": "assistant"}
        )

        tool_calls: list[tuple[str, dict[str, Any]]] = []
        ids: list[str] = []
        for call in message.get("tool_calls") or []:
            function = call.get("function", {})
            try:
                args = json.loads(function.get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {}
            tool_calls.append((function.get("name", ""), args if isinstance(args, dict) else {}))
            ids.append(call.get("id", f"call_{len(ids)}"))
        session["pending_ids"] = ids

        usage = data.get("usage") or {}
        text = (message.get("content") or "").strip() or None
        return ModelTurn(
            text=text,
            tool_calls=tool_calls,
            input_tokens=int(usage.get("prompt_tokens") or 0),
            output_tokens=int(usage.get("completion_tokens") or 0),
            raw_content=message,
        )

    def _post(self, model_name: str, body: dict[str, Any]) -> dict[str, Any]:
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        }
        for attempt in range(self._max_retries + 1):
            try:
                return self._transport(self._url, headers, body)
            except HttpError as exc:
                if exc.status == 429 and attempt < self._max_retries:
                    wait = exc.retry_after if exc.retry_after is not None else 2.0 * (attempt + 1)
                    self._sleep(min(wait, MAX_RETRY_WAIT_SEC))
                    continue
                raise AskError(f"API call failed ({model_name}): HTTP {exc.status}: {exc.body[:500]}") from exc
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                raise AskError(f"API call failed ({model_name}): {exc}") from exc
        raise AssertionError("unreachable")

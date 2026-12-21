"""Public Responses API adapter using a selected Sign in with ChatGPT profile."""
from __future__ import annotations

import json
import siwc
import provider

NAMESPACE = "flash"


def selected():
    return provider.setting("backend") == "ChatGPT plan (direct)"


def catalog(token):
    found = siwc.request(siwc.RESOURCE + "/models", token=token)
    return [m for m in found.get("models", []) if isinstance(m, dict)
            and m.get("visibility") == "list" and isinstance(m.get("slug"), str)
            and m["slug"]]


def models():
    token = siwc.access_token(provider.account_name())
    result = []
    for model in catalog(token):
        capabilities = ["completion", "tools"]
        if "image" in (model.get("input_modalities") or model.get("inputModalities") or []):
            capabilities.append("vision")
        result.append({"name": model["slug"], "capabilities": capabilities})
    provider.say({"models": result})


def payload(ask):
    instructions, history, opening = provider.split(ask.get("messages") or [])
    # The direct endpoint accepts all history as input items, not a Codex
    # thread. It never supplies built-in execution tools or persistent state.
    for item in history:
        if item["type"] in ("function_call", "function_call_output"):
            item["namespace"] = NAMESPACE
        elif item["type"] == "message" and item.get("role") == "assistant":
            # EasyInputMessage supports assistant text. Avoid fabricated
            # output item metadata (IDs, annotations, reasoning summaries).
            item["content"] = "".join(p.get("text", "") for p in item["content"])
    user_text = "".join(i["text"] for i in opening if i["type"] == "text")
    urls = [i["url"] for i in opening if i["type"] == "image"]
    body = {"model": str(ask.get("model") or ""), "store": False,
            "stream": True, "input": history + [provider._said("user", user_text, urls)],
            "instructions": "\n\n".join(part for part in (instructions,
                "You are the model inside Flash. You have no separate execution "
                "environment. Flash supplies the available tools and enforces "
                "its own permissions; report actual tool errors and denials.") if part)}
    tools = provider.dynamic_tools(ask.get("tools"))
    if tools:
        body["tools"] = [{"type": "namespace", "name": NAMESPACE,
                          "description": "Tools provided and executed by Flash.",
                          "tools": [{"type": "function", "name": item["name"],
                                     "description": item["description"],
                                     "parameters": item["inputSchema"], "strict": False}
                                    for item in tools]}]
    return body


def events(stream):
    """Decode Server-Sent Events, including multiple data lines per event."""
    data = []
    for line in stream:
        line = line.decode("utf-8").rstrip("\r\n")
        if not line:
            if data:
                value = "\n".join(data)
                data.clear()
                if value != "[DONE]":
                    yield json.loads(value)
        elif line.startswith("data:"):
            data.append(line[5:].lstrip(" "))
    if data:
        value = "\n".join(data)
        if value != "[DONE]":
            yield json.loads(value)


def consume(stream, ask, out):
    response = None
    streamed = False
    for event in events(stream):
        kind = event.get("type")
        if kind == "response.output_text.delta":
            out.text(str(event.get("delta") or ""))
            streamed = True
        elif kind in ("response.failed", "response.incomplete", "error"):
            failed = event.get("response") or event
            error = failed.get("error") or failed
            code = error.get("code") if isinstance(error, dict) else None
            status = {"subscription_sharing_usage_limit_exceeded": 429,
                      "subscription_sharing_user_not_eligible": 403,
                      "subscription_sharing_usage_unavailable": 503,
                      "subscription_sharing_unsupported_capability": 400}.get(code, 502)
            raise siwc.error_for(status, {"error": error})
        elif kind == "response.completed":
            response = event.get("response")
            break
    if not isinstance(response, dict) or response.get("status", "completed") != "completed":
        raise siwc.DirectError("The ChatGPT stream ended before a completed response.")
    names = {t["name"] for t in provider.dynamic_tools(ask.get("tools"))}
    for item in response.get("output") or []:
        if item.get("type") == "message" and not streamed:
            for piece in item.get("content", []):
                if piece.get("type") in ("output_text", "refusal"):
                    out.text(str(piece.get("text") or piece.get("refusal") or ""))
        if item.get("type") != "function_call":
            continue
        name = item.get("name")
        if name not in names or item.get("namespace") not in (None, NAMESPACE):
            raise siwc.DirectError("ChatGPT requested a tool that Flash did not offer.")
        try:
            arguments = json.loads(item["arguments"])
            if not isinstance(arguments, dict):
                raise ValueError()
        except (KeyError, TypeError, ValueError):
            raise siwc.DirectError("ChatGPT returned an invalid tool request.") from None
        out.calls.append({"function": {"name": name, "arguments": arguments}})
    usage = response.get("usage") or {}
    out.counts = {"prompt_eval_count": usage.get("input_tokens"),
                  "eval_count": usage.get("output_tokens")}


def chat(ask):
    token = siwc.access_token(provider.account_name())
    body = payload(ask)
    # The catalog is account-specific. Do not silently use the Codex catalog,
    # another account, or an API key if the selected model is unavailable.
    if body["model"] not in {m["slug"] for m in catalog(token)}:
        raise siwc.DirectError("This ChatGPT account does not offer that model. Pick one from the refreshed model list.", 404)
    out = provider.Out(bool(ask.get("stream")))
    with siwc.request(siwc.RESOURCE + "/responses", body=body, token=token, stream=True) as stream:
        try:
            consume(stream, ask, out)
        except (ValueError, OSError):
            raise siwc.DirectError("ChatGPT returned an interrupted or unreadable stream.") from None
    out.finish()

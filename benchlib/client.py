"""Minimal client for an OpenAI-compatible API (llama-server, llama-swap)."""
from __future__ import annotations

import collections
import json
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Callable

THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL)


@dataclass
class Completion:
    text: str = ""
    error: str | None = None
    wall_s: float = 0.0
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    prefill_tps: float | None = None   # prompt reading speed (tokens/s)
    gen_tps: float | None = None       # generation speed (tokens/s)
    finish_reason: str | None = None   # "length": answer cut off by max_tokens
    reasoning: str = ""                # reasoning separated by the server (reasoning_content)
    tool_calls: list[dict] = field(default_factory=list)   # native calls, as the API returns them
    loop: bool = False               # stopped midway: the model was going round in circles
    raw: dict = field(default_factory=dict)


# Detection of reasoning that goes round in circles: the same group of LOOP_WORDS words
# comes back LOOP_TIMES times within the last LOOP_WINDOW characters. Tuned on 345 logged
# calls: it caught 11 of the 21 answers cut off at 8192 tokens, at a third of their length
# on average, with no false alarm (a repeated "maybe the file uses `...` - no." or an
# endless list of PHP attributes).
LOOP_WORDS, LOOP_WINDOW, LOOP_TIMES, LOOP_STEPS = 6, 4000, 6, 400


def looping(text: str) -> bool:
    words = text[-LOOP_WINDOW:].split()
    groups = collections.Counter(tuple(words[i:i + LOOP_WORDS])
                                  for i in range(len(words) - LOOP_WORDS + 1))
    return bool(groups) and groups.most_common(1)[0][1] >= LOOP_TIMES


# Streaming callback: received_text(kind, chunk), kind = "reasoning" or "answer".
Receiver = Callable[[str, str], None]

# By default chat() streams as soon as a receiver is given. BENCH_STREAM=0 forces the old
# single-block call (in case a server misbehaves when streaming).
FLUX = os.environ.get("BENCH_STREAM", "1") != "0"


# Sampling settings sent with every request. Without them each server applies its own
# defaults: llama.cpp top_k 40, top_p 0.95, min_p 0.05; the Strata server, the model card
# (Qwen4 without reasoning: top_p 0.8, top_k 20, presence_penalty 1.5), which skewed the
# comparison of the two engines.
PROFILES = {
    "neutral": {"top_k": 0, "top_p": 1.0, "min_p": 0.0, "presence_penalty": 0.0,
                "frequency_penalty": 0.0, "repeat_penalty": 1.0},
    "llamacpp": {"top_k": 40, "top_p": 0.95, "min_p": 0.05, "presence_penalty": 0.0,
                 "frequency_penalty": 0.0, "repeat_penalty": 1.0},
    "qwen-no-penalty": {"top_k": 20, "top_p": 0.8, "min_p": 0.0, "presence_penalty": 0.0,
                        "frequency_penalty": 0.0, "repeat_penalty": 1.0},
}
PROFILE: dict = {}   # chosen by --sampling (bench.py run, understanding/evaluate.py); empty = server defaults


def chat(base_url: str, model: str, messages: list[dict], *, temperature: float = 0.15,
         max_tokens: int = 4096, seed: int = 1, timeout: int = 900,
         received_text: Receiver | None = None, extra: dict | None = None,
         anti_loop: bool = False) -> Completion:
    """`extra`: fields added to the request, e.g. {"chat_template_kwargs":
    {"reasoning_effort": "low"}} (llama-server applies them to this request only).
    `anti_loop`: streamed call, stopped as soon as the output goes round in circles
    (finish_reason "length", loop true)."""
    # Always streamed (unless BENCH_STREAM=0): without streaming, a call longer than
    # `timeout` s (15 min) is cut even if it is still generating.
    if FLUX:
        return _chat_stream(base_url, model, messages, temperature=temperature,
                          max_tokens=max_tokens, seed=seed, timeout=timeout,
                          received_text=received_text or (lambda kind, chunk: None), extra=extra,
                          anti_loop=anti_loop)
    payload = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "seed": seed,
        "stream": False,
    } | PROFILE | (extra or {})
    req = urllib.request.Request(
        base_url.rstrip("/") + "/chat/completions",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    out = Completion()
    start = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode())
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
        out.wall_s = time.monotonic() - start
        out.error = f"{type(exc).__name__}: {exc}"
        return out
    out.wall_s = time.monotonic() - start
    out.raw = data

    try:
        msg = data["choices"][0]["message"]
    except (KeyError, IndexError, TypeError):
        out.error = "response without choices[0].message"
        return out
    out.finish_reason = data["choices"][0].get("finish_reason")
    # Reasoning models sometimes slip their reasoning into the content.
    out.text = THINK_RE.sub("", msg.get("content") or "").strip()
    out.reasoning = msg.get("reasoning_content") or ""
    out.tool_calls = msg.get("tool_calls") or []

    usage = data.get("usage") or {}
    out.prompt_tokens = usage.get("prompt_tokens")
    out.completion_tokens = usage.get("completion_tokens")

    _measurements(out, data)
    return out


def _measurements(out: Completion, data: dict) -> None:
    """Speeds, the same streamed or single-block (last chunk / whole response)."""
    # llama-server adds a "timings" block: the only reliable measure that separates
    # prompt reading from generation.
    timings = data.get("timings") or {}
    if out.prompt_tokens is None:
        out.prompt_tokens = timings.get("prompt_n")
    if out.completion_tokens is None:
        out.completion_tokens = timings.get("predicted_n")
    out.prefill_tps = timings.get("prompt_per_second")
    out.gen_tps = timings.get("predicted_per_second")
    if out.gen_tps is None and out.completion_tokens and out.wall_s > 0:
        # Rough fallback: includes the prompt reading time.
        out.gen_tps = out.completion_tokens / out.wall_s


def _chat_stream(base_url: str, model: str, messages: list[dict], *, temperature: float,
               max_tokens: int, seed: int, timeout: int, received_text: Receiver,
               extra: dict | None = None, anti_loop: bool = False) -> Completion:
    """Same request with `stream: true`; returns the same Completion as a single-block call.

    llama-server sends "data: {...}" lines: delta.content (answer),
    delta.reasoning_content (reasoning, separated by the server), then a last chunk
    without choices carrying usage and timings, and finally "data: [DONE]"."""
    payload = {
        "model": model, "messages": messages, "temperature": temperature,
        "max_tokens": max_tokens, "seed": seed,
        "stream": True, "stream_options": {"include_usage": True},
    } | PROFILE | (extra or {})
    req = urllib.request.Request(
        base_url.rstrip("/") + "/chat/completions",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "Accept": "text/event-stream"},
    )
    out = Completion()
    chunks: list[str] = []
    reasoning: list[str] = []
    calls: dict[int, dict] = {}        # native tool calls, sent in pieces, by index
    last: dict = {}
    received_parts, size, seen = 0, 0, 0   # chunks received (~ tokens), characters, at the last check
    start = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            for raw in resp:
                line = raw.decode("utf-8", errors="replace").strip()
                if not line.startswith("data:"):
                    continue
                body_data = line[5:].strip()
                if body_data == "[DONE]":
                    break
                data = json.loads(body_data)
                if data.get("error"):
                    raise ValueError(f"server error: {data['error']}")
                if data.get("usage") or data.get("timings"):
                    last = data
                for choice in data.get("choices") or []:
                    delta = choice.get("delta") or {}
                    if delta.get("reasoning_content"):
                        reasoning.append(delta["reasoning_content"])
                        size += len(delta["reasoning_content"])
                        received_text("reasoning", delta["reasoning_content"])
                    if delta.get("content"):
                        chunks.append(delta["content"])
                        size += len(delta["content"])
                        received_text("answer", delta["content"])
                    for piece in delta.get("tool_calls") or []:
                        call = calls.setdefault(piece.get("index", len(calls)), {
                            "id": "", "type": "function", "function": {"name": "", "arguments": ""}})
                        call["id"] = piece.get("id") or call["id"]
                        func = piece.get("function") or {}
                        call["function"]["name"] = func.get("name") or call["function"]["name"]
                        call["function"]["arguments"] += func.get("arguments") or ""
                        received_text("answer", (func.get("name") or "") + (func.get("arguments") or ""))
                    if choice.get("finish_reason"):
                        out.finish_reason = choice["finish_reason"]
                    received_parts += 1
                if anti_loop and size >= seen + LOOP_STEPS:
                    seen = size
                    if looping("".join(reasoning) + "\n" + "".join(chunks)):
                        # Closing the connection stops the generation on the llama-server side.
                        out.loop, out.finish_reason = True, "length"
                        break
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, ValueError, OSError) as exc:
        out.wall_s = time.monotonic() - start
        out.error = f"{type(exc).__name__}: {exc}"
        return out
    out.wall_s = time.monotonic() - start
    out.raw = last
    out.tool_calls = [calls[i] for i in sorted(calls)]
    if not chunks and not calls and out.finish_reason is None:
        out.error = "stream with neither content nor end"
        return out
    out.text = THINK_RE.sub("", "".join(chunks)).strip()
    out.reasoning = "".join(reasoning)
    usage = last.get("usage") or {}
    out.prompt_tokens = usage.get("prompt_tokens")
    out.completion_tokens = usage.get("completion_tokens") or (received_parts if out.loop else None)
    _measurements(out, last)
    return out


def model_state(base_url: str, model: str) -> str | None:
    """State of the model on the llama-swap side ("ready", "starting"...), None if it is
    not running or if the server is not llama-swap."""
    root = base_url.rstrip("/").removesuffix("/v1")
    try:
        with urllib.request.urlopen(root + "/running", timeout=5) as resp:
            current_items = json.loads(resp.read().decode()).get("running", [])
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
        return None
    return next((m.get("state") for m in current_items if m.get("model") == model), None)


def load(base_url: str, model: str, timeout: int = 900) -> tuple[float, bool, str | None]:
    """Has llama-swap load the model before the first task, so that this time is not
    counted in the first task. Returns (duration, already loaded, error)."""
    if model_state(base_url, model) == "ready":
        return 0.0, True, None
    completion = chat(base_url, model, [{"role": "user", "content": "ok"}], temperature=0.0,
                max_tokens=1, timeout=timeout)
    return completion.wall_s, False, completion.error

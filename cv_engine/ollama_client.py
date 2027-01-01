"""Thin client for a local Ollama server with JSON-mode helpers."""
import json
import re
import time

import requests

from . import config


def _post(path, payload, timeout=None):
    url = config.OLLAMA_HOST + path
    return requests.post(url, json=payload, timeout=timeout or config.REQUEST_TIMEOUT)


def server_alive():
    try:
        requests.get(config.OLLAMA_HOST, timeout=3)
        return True
    except Exception:
        return False


def list_models():
    try:
        r = requests.get(config.OLLAMA_HOST + "/api/tags", timeout=5)
        return [m["name"] for m in r.json().get("models", [])]
    except Exception:
        return []


def ensure_model_loaded(model):
    """Warm the model so the first real call does not time out on load."""
    _post("/api/generate", {"model": model, "prompt": "", "stream": False},
          timeout=(15, 1200))


def extract_json(text):
    text = (text or "").strip()
    try:
        return json.loads(text)
    except Exception:
        pass
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    if m:
        try:
            return json.loads(m.group(1))
        except Exception:
            pass
    a, b = text.find("{"), text.rfind("}")
    if a != -1 and b > a:
        try:
            return json.loads(text[a:b + 1])
        except Exception:
            pass
    raise ValueError("No valid JSON found in model output")


def chat_json(system, user, model, max_retries=2, num_ctx=None,
              timeout=None, keep_alive=None, max_output_tokens=None):
    """Call Ollama in JSON mode and return the parsed object.

    timeout: per-request (connect, read) tuple; defaults to config.REQUEST_TIMEOUT.
    keep_alive: how long Ollama keeps the model resident ("30m", -1 for ever).
    num_ctx: context window for this call; defaults to config.NUM_CTX. Pass a
    larger window when a stage's output is big (e.g. scoring now emits a score
    and a comment per criterion).
    max_output_tokens: cap on generated tokens; defaults to config.MAX_OUTPUT_TOKENS.
    """
    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": user})
    payload = {
        "model": model,
        "messages": messages,
        "stream": False,
        "format": "json",
        "options": {
            "temperature": config.TEMPERATURE,
            "num_ctx": num_ctx or config.NUM_CTX,
            "num_predict": max_output_tokens or config.MAX_OUTPUT_TOKENS,
        },
    }
    if keep_alive:
        payload["keep_alive"] = keep_alive
    last_err = None
    for attempt in range(max_retries + 1):
        try:
            r = _post("/api/chat", payload, timeout=timeout)
            r.raise_for_status()
            content = r.json()["message"]["content"]
            return extract_json(content)
        except Exception as e:
            last_err = e
            time.sleep(1 + attempt)
    raise RuntimeError(f"LLM JSON call failed after {max_retries + 1} tries: {last_err}")


def embed(texts, model):
    """Embed a list of texts -> list of vectors via /api/embed."""
    r = _post("/api/embed", {"model": model, "input": list(texts), "truncate": True},
              timeout=(15, 600))
    r.raise_for_status()
    return r.json().get("embeddings") or []


def pull_model(name):
    """Stream `ollama pull <name>`; yields (status, completed, total) tuples."""
    r = _post("/api/pull", {"name": name}, timeout=(10, 3600))
    with r:
        for line in r.iter_lines():
            if not line:
                continue
            d = json.loads(line)
            yield (d.get("status", ""), d.get("completed", 0) or 0,
                   d.get("total", 0) or 0)

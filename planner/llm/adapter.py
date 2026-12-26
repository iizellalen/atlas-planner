"""One small adapter for an optional, free LLM: one interface (`complete`), swappable providers.

    LLM_PROVIDER=off | gemini | groq | ollama   (.env, default off)
    GEMINI_API_KEY=...   or   GROQ_API_KEY=...  (Ollama runs on this Mac: no key)
    LLM_MODEL=...        (optional; overrides Settings → `llm_models` for the provider)
    OLLAMA_URL=...       (optional; default http://localhost:11434)

Settings: `llm_models` (model name per provider), `llm_ollama_fallback` (when the hosted
provider fails or hits its free-tier limit, try local Ollama before giving up).
Each provider sets `last_error` ('' | 'rate_limit' | 'offline' | 'error') after a call,
so the app can say *why* the AI didn't answer.

Rules (your spec):
- The LLM NEVER decides hard constraints. Python builds valid plans; the LLM only
  explains, summarizes, categorizes, parses words into a *proposed* change, suggests tiny steps.
- Every answer is VALIDATED (see validate.py). Invalid -> ignored -> rule-based fallback.
- Down / no key / timeout -> returns None. The app keeps working.

Privacy: whatever you send goes to Google / Groq. Gemini's free tier may use prompts to
improve its models. Emails are only sent if you tick "email_llm", and then only the
subject + first 1000 characters.
"""

from __future__ import annotations

import json
import re
from typing import Protocol

import requests

from planner import config

# Free-tier models checked on the official docs on 2026-11-30 (also the defaults of Settings → llm_models):
# Gemini (AI Studio free tier): gemini-3.5-flash-lite (stable, fastest; or gemini-3.8-flash);
# Groq production: openai/gpt-oss-20b (good at JSON; or llama-3.1-8b-instant); Ollama: any pulled model.
DEFAULT_MODELS = {"gemini": "gemini-3.5-flash-lite", "groq": "openai/gpt-oss-20b", "ollama": "llama3.2:3b"}
TIMEOUT_S = 25
PROVIDERS = ("gemini", "groq", "ollama")


def _err(exc: Exception) -> str:
    if isinstance(exc, requests.HTTPError) and exc.response is not None and exc.response.status_code == 429:
        return "rate_limit"
    if isinstance(exc, (requests.ConnectionError, requests.Timeout)):
        return "offline"
    return "error"


class LLM(Protocol):
    name: str

    def complete(self, prompt: str, system: str = "", want_json: bool = False) -> str | None: ...


class Off:
    name = "off"
    last_error = ""

    def complete(self, prompt, system="", want_json=False):
        return None


class Gemini:
    name = "gemini"

    def __init__(self, key: str, model: str):
        self.key, self.model, self.last_error = key, model, ""

    def complete(self, prompt, system="", want_json=False):
        self.last_error = ""
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent"
        body = {"contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {"temperature": 0.2, "maxOutputTokens": 800}}
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
        if want_json:
            body["generationConfig"]["responseMimeType"] = "application/json"
        try:
            r = requests.post(url, params={"key": self.key}, json=body, timeout=TIMEOUT_S)
            r.raise_for_status()
            return r.json()["candidates"][0]["content"]["parts"][0]["text"]
        except requests.RequestException as exc:
            self.last_error = _err(exc)
            return None
        except (KeyError, IndexError, ValueError):
            self.last_error = "error"
            return None


class Groq:
    name = "groq"

    def __init__(self, key: str, model: str):
        self.key, self.model, self.last_error = key, model, ""

    def complete(self, prompt, system="", want_json=False):
        self.last_error = ""
        msgs = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
        body = {"model": self.model, "messages": msgs, "temperature": 0.2, "max_tokens": 800}
        if want_json:
            body["response_format"] = {"type": "json_object"}
        try:
            r = requests.post("https://api.groq.com/openai/v1/chat/completions",
                              headers={"Authorization": f"Bearer {self.key}"}, json=body, timeout=TIMEOUT_S)
            r.raise_for_status()
            return r.json()["choices"][0]["message"]["content"]
        except requests.RequestException as exc:
            self.last_error = _err(exc)
            return None
        except (KeyError, IndexError, ValueError):
            self.last_error = "error"
            return None


class Ollama:
    """Local model on this Mac (https://ollama.com): free, offline, nothing leaves the Mac."""

    name = "ollama"

    def __init__(self, url: str, model: str):
        self.url, self.model, self.last_error = url.rstrip("/"), model, ""

    def complete(self, prompt, system="", want_json=False):
        self.last_error = ""
        msgs = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
        body = {"model": self.model, "messages": msgs, "stream": False, "options": {"temperature": 0.2}}
        if want_json:
            body["format"] = "json"
        try:
            r = requests.post(f"{self.url}/api/chat", json=body, timeout=TIMEOUT_S * 3)  # CPU models are slow
            r.raise_for_status()
            return r.json()["message"]["content"]
        except requests.RequestException as exc:
            self.last_error = _err(exc)
            return None
        except (KeyError, ValueError):
            self.last_error = "error"
            return None


class Chain:
    """Try providers in order (e.g. Gemini, then local Ollama). `name` = the one that answered last."""

    def __init__(self, providers: list):
        self.providers = providers
        self.name = providers[0].name
        self.last_error = ""

    def complete(self, prompt, system="", want_json=False):
        for p in self.providers:
            out = p.complete(prompt, system, want_json)
            if out:
                self.name, self.last_error = p.name, ""
                return out
        self.name = self.providers[0].name
        self.last_error = self.providers[0].last_error or "error"
        return None


_override: LLM | None = None  # tests put a fake here


def set_llm(llm: LLM | None) -> None:
    global _override
    _override = llm


def _model(p: str, models: dict | None) -> str:
    return config.env("LLM_MODEL") or (models or {}).get(p) or DEFAULT_MODELS.get(p, "")


def ollama_url() -> str:
    return config.env("OLLAMA_URL") or "http://localhost:11434"


def get_llm(s=None) -> LLM:
    """The configured provider. Pass a DB session `s` to use Settings (model names, Ollama fallback)."""
    if _override is not None:
        return _override
    models, fallback = None, False
    if s is not None:
        from planner import settings

        models, fallback = settings.get(s, "llm_models"), bool(settings.get(s, "llm_ollama_fallback"))
    p = config.llm_provider()
    llm: LLM = Off()
    if p == "gemini" and config.env("GEMINI_API_KEY"):
        llm = Gemini(config.env("GEMINI_API_KEY"), _model(p, models))
    elif p == "groq" and config.env("GROQ_API_KEY"):
        llm = Groq(config.env("GROQ_API_KEY"), _model(p, models))
    elif p == "ollama":
        return Ollama(ollama_url(), _model(p, models))
    if fallback:
        local = Ollama(ollama_url(), (models or {}).get("ollama") or DEFAULT_MODELS["ollama"])
        return Chain([llm, local]) if llm.name != "off" else local
    return llm


def enabled() -> bool:
    return get_llm().name != "off"


def parse_json(text: str | None) -> dict | list | None:
    """The JSON value in a model's answer (tolerates ```json fences / chatter), or None."""
    if not text:
        return None
    m = re.search(r"[\[{].*[\]}]", text, re.S)
    try:
        return json.loads(m.group(0) if m else text)
    except (ValueError, AttributeError):
        return None


def ask_json(prompt: str, system: str = "") -> dict | list | None:
    """Ask for JSON; returns the parsed value or None (never raises)."""
    text = get_llm().complete(prompt, system, want_json=True)
    if not text:
        return None
    m = re.search(r"[\[{].*[\]}]", text, re.S)  # tolerate ```json fences / chatter
    try:
        return json.loads(m.group(0) if m else text)
    except (ValueError, AttributeError):
        return None


def ask_text(prompt: str, system: str = "", max_chars: int = 900) -> str | None:
    text = get_llm().complete(prompt, system)
    if not text:
        return None
    text = text.strip()
    return text[:max_chars] if text else None

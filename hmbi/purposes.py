"""AI purposes (hmkit contract 1.6, spec.md §10, HMC#53): the one job HMbi uses a
language model for, and which model HMC says does it.

An app asks for a PURPOSE, never a model. HMbi declares `text.extract`
(dates, events and tasks out of a document, a page or a message). HMC's
household Models section maps it to a backend and a model and pushes the
value as a setting the app pulls (hmbi/runtime.py, contract 2.0). This module
is the app's side: what the purpose accepts, what a held value means, and what
happens while nobody holds it. The call itself goes through HMC's gateway (hmbi/llm.py): the held
value tells the app whether reading is off and which kind of backend (local or hosted) runs, never
which model to ask.

UNTIL HMC'S FIRST COPY ARRIVES the reader is local Ollama. Once HMC answers, its
value governs every ingest, from every channel, for everyone: the household
chose one model, and a per-person picker beside it would be a second answer to
the same question, so there is none (the per-person provider and model went in
2.04.0). HMC answers the declared default when nobody chose.

HOSTED MODELS OFF STILL WINS. The `hosted_llm_allowed` setting (hmbi/policy.py, set in
HMC) is this app's privacy policy. A held cloud backend with that switch off does not run:
the ingest says the model is unconfigured and why, rather than sending a
family's letters out of the house because a different page said so.

`none` IS ALWAYS ACCEPTED and takes no model (spec §10).
Reading is off, not broken: a calendar file (.ics) still imports, an item is
still entered by hand, and every channel says reading is off in HMC.

OCR IS NOT DECLARED. HMbi reads scans with Tesseract (English, German,
Russian); the household `ocr` default is PP-OCRv5 `eslav`, measured on
hmedia's pictures, not on letters and schedules. Declaring `ocr` would let HMC
swap the reader without a measurement, so it waits for one (HMC#53, as for
hmtrip).

The value is HMC's and lives in memory only (hmbi/runtime.py).
"""
from __future__ import annotations

from typing import Any, Optional

import hmbi.runtime as runtime

KEY = "ai_extract"
PURPOSE = "text.extract"
REF = f"ai/{PURPOSE}"
# The backends HMC's Models can hold for this purpose.
CHOICES = ("ollama", "openai", "anthropic", "gemini")
# The model named when a value holds a backend and no model: the name HMC shows. The call itself
# names no model, HMC picks it (hmbi/llm.py).
DEFAULT_MODELS = {"ollama": "qwen2.5:7b-instruct", "openai": "gpt-5-mini",
                  "anthropic": "claude-opus-5", "gemini": "gemini-2.5-flash"}


def _model_default(backend: str) -> str:
    return DEFAULT_MODELS[backend]


def default() -> dict:
    """What HMbi assumes with nobody holding the purpose and nobody choosing:
    local Ollama (hmbi.ingest.resolve_provider, LOCAL)."""
    return {"backend": "ollama", "model": _model_default("ollama"), "endpoint": None}


def schema_entry() -> dict:
    return {"key": KEY, "layer": "instance", "type": "purpose", "ref": REF,
            "choices": list(CHOICES), "default": default(),
            "label": "Document reader model",
            "help": "finds dates, events and tasks in documents, pages and messages",
            "group": "ai"}


def normalise(value: Any) -> dict:
    """The usable form of a purpose value, or ValueError with the reason it is not one."""
    if not isinstance(value, dict):
        raise ValueError("a purpose value is an object {backend, model, endpoint}")
    extra = sorted(set(value) - {"backend", "model", "endpoint"})
    if extra:
        raise ValueError(f"unknown field {extra[0]!r}")
    backend = value.get("backend")
    if backend == "none":
        return {"backend": "none", "model": None, "endpoint": None}
    if not isinstance(backend, str) or backend not in CHOICES:
        raise ValueError(f"backend must be one of {', '.join(CHOICES)} or none")
    model, endpoint = value.get("model"), value.get("endpoint")
    if model is not None and not isinstance(model, str):
        raise ValueError("model must be a string")
    if endpoint is not None and not isinstance(endpoint, str):
        raise ValueError("endpoint must be a string or null")
    endpoint = (endpoint or "").strip() or None
    if endpoint and not endpoint.startswith(("http://", "https://")):
        raise ValueError("endpoint must be an http(s) URL")
    if backend != "ollama":
        endpoint = None     # a cloud provider's endpoint is its own; its key is HMC's
    return {"backend": backend, "model": (model or "").strip() or _model_default(backend),
            "endpoint": endpoint}


def stored() -> Optional[dict]:
    raw = runtime.get(KEY)
    if not raw:
        return None
    try:
        return normalise(raw)
    except (ValueError, TypeError):
        return None     # not a value HMC should hold: the default is safer than failing every upload


def held() -> Optional[dict]:
    """The value HMC holds and HMbi obeys, or None before its first copy (or when the copy is
    not a valid purpose value)."""
    return stored()

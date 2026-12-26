"""Pluggable providers for reading invoice PHOTOS / scanned PDFs.

Excel, CSV and text PDFs never use a provider (deterministic parsing, no cost).
A provider only transcribes; matching, arithmetic and approval stay in our code.

Configure with environment variables (never in the database or repository):
  PHARM_OCR_PROVIDER = anthropic | none        (default: anthropic)
  ANTHROPIC_API_KEY  = ...                     (anthropic only)
  PHARM_AI_MODEL     = claude-sonnet-5-5 | claude-haiku-5-5 | ...

Adding a provider (Google Document AI, Azure Document Intelligence, a local
OCR...) = one class with `name`, `available()` and `extract()` returning an
ExtractedInvoice with per-field sources/confidences; nothing else changes.
"""
from __future__ import annotations

import os
from decimal import ROUND_HALF_UP, Decimal
from typing import Protocol

from .importers import ai_vision
from .model import ExtractedInvoice

# USD per million tokens, from the official pricing page (checked 2026-10-24).
# Used only for estimates shown to the owner; real usage is recorded per invoice.
PRICES_USD_PER_MTOK = {
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-opus-5-5": (4.0, 20.0),
}


class Provider(Protocol):
    name: str

    def available(self) -> bool: ...

    def extract(self, data: bytes, mime: str) -> ExtractedInvoice: ...


class AnthropicProvider:
    name = "anthropic"

    def __init__(self, api_key: str | None, model: str, timeout: int = 90):
        self.api_key, self.model, self.timeout = api_key, model, timeout

    def available(self) -> bool:
        return bool(self.api_key)

    def extract(self, data: bytes, mime: str) -> ExtractedInvoice:
        return ai_vision.extract(self.api_key, self.model, data, mime, self.timeout)


class NoProvider:
    """Explicitly disabled: photos must be typed in or the supplier's file used."""
    name = "none"

    def available(self) -> bool:
        return False

    def extract(self, data: bytes, mime: str) -> ExtractedInvoice:
        raise ai_vision.AIUnavailable("قراءة صور الفواتير غير مفعّلة على هذا الجهاز. استخدم ملف Excel/PDF من "
                                      "المورد أو أدخل الفاتورة يدويًا.")


def from_settings(settings) -> Provider:
    name = os.environ.get("PHARM_OCR_PROVIDER", "anthropic").strip().lower()
    if name == "none":
        return NoProvider()
    if name == "anthropic":
        return AnthropicProvider(settings.anthropic_api_key, settings.ai_model, settings.ai_timeout_s)
    raise ValueError(f"unknown PHARM_OCR_PROVIDER: {name}")


def image_tokens(width: int, height: int, long_edge: int = 2576, max_tokens: int = 4784) -> int:
    """Visual tokens per the vision docs: ceil(w/28) * ceil(h/28) after the
    image is scaled to the model's long-edge / token limit."""
    import math
    scale = min(1.0, long_edge / max(width, height))
    w, h = width * scale, height * scale
    t = math.ceil(w / 28) * math.ceil(h / 28)
    while t > max_tokens:
        scale *= 0.98
        w, h = width * scale, height * scale
        t = math.ceil(w / 28) * math.ceil(h / 28)
    return t


def estimate_cost_micros(model: str, input_tokens: int, output_tokens: int) -> int | None:
    """The read's cost in micro-dollars (1e-6 $) as a whole number — never a float.

    A price in dollars per million tokens is the same number in micro-dollars per token
    (2.00 $/Mtok = 2 micro-dollars a token), so the cost is one whole-number multiply and the
    sum of any number of reads stays exact. A REAL dollar amount rounded to 5 digits lost
    value on every cheap read and drifted in the sum (reviewer on PR 626). Rounded half-up to
    the nearest micro-dollar per read; the dollar figure the owner sees comes from this
    integer (manage.py `ai-usage`), it is not stored again."""
    p = PRICES_USD_PER_MTOK.get(model)
    if not p:
        return None
    micros = (Decimal(input_tokens) * Decimal(str(p[0]))
              + Decimal(output_tokens) * Decimal(str(p[1])))
    return int(micros.to_integral_value(rounding=ROUND_HALF_UP))

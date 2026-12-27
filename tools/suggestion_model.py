from __future__ import annotations

MODEL = "claude-sonnet-5-6"
MILLION = 1_000_000
PRICES = {"input_tokens": 2 / MILLION, "cache_creation_input_tokens": 2.5 / MILLION,
          "cache_read_input_tokens": 0.1 / MILLION, "output_tokens": 10 / MILLION}
CAP_USD = 20.0

"""Check whether configured Gemini models are available for the API key in .env."""

from __future__ import annotations

import sys

import httpx

from app.config import get_settings

MODELS_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models"


def _normalize_model_name(name: str) -> str:
    """Strip optional 'models/' prefix for comparison."""
    return name.removeprefix("models/").strip()


def main() -> int:
    """Query Gemini model listing and report availability of fast/strong models."""
    settings = get_settings()
    try:
        api_key = settings.require_gemini_api_key()
    except RuntimeError as exc:
        print(f"Configuration error: {exc}")
        return 1

    fast_model = _normalize_model_name(settings.gemini_model_fast)
    strong_model = _normalize_model_name(settings.gemini_model_strong)

    try:
        with httpx.Client(timeout=15.0) as client:
            response = client.get(
                MODELS_ENDPOINT,
                params={"pageSize": 200},
                headers={"x-goog-api-key": api_key},
            )
        if response.status_code != 200:
            print(f"Gemini API error: HTTP {response.status_code} while listing models.")
            return 1
        payload = response.json()
    except httpx.HTTPError as exc:
        print(f"Network error while querying Gemini models: {type(exc).__name__}")
        return 1
    except ValueError:
        print("Invalid JSON response from Gemini model listing endpoint.")
        return 1

    available_models = [
        _normalize_model_name(item.get("name", ""))
        for item in payload.get("models", [])
        if item.get("name")
    ]
    available_set = set(available_models)

    fast_ok = bool(fast_model) and fast_model in available_set
    strong_ok = bool(strong_model) and strong_model in available_set

    print(f"GEMINI_MODEL_FAST ({fast_model or '<unset>'}): {'available' if fast_ok else 'NOT available'}")
    print(f"GEMINI_MODEL_STRONG ({strong_model or '<unset>'}): {'available' if strong_ok else 'NOT available'}")

    if not (fast_ok and strong_ok):
        flash_candidates = [
            m for m in available_models if "flash" in m.lower()
        ]
        print("\nAvailable Flash / Flash-Lite models:")
        if flash_candidates:
            for m in sorted(flash_candidates):
                print(f"  - {m}")
        else:
            print("  (none found)")
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())

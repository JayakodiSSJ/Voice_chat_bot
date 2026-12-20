"""Create a male, Sri Lankan-sounding Gemini voice once and print its id for GEMINI_TTS_VOICE.

The prebuilt Gemini voices (default: Charon, male) speak Sinhala and English, but with a
non-Sri Lankan accent. Gemini's Voice design makes a persistent custom voice from a short
description; accent and age belong in that description, not in the per-reply style note.

Run from Backend_Agentstore (uses GEMINI_API_KEY from .env):
    python voice_tools/create_gemini_voice.py
    python voice_tools/create_gemini_voice.py --description "..." --name "My agent voice"
Then put the printed id in .env as GEMINI_TTS_VOICE=voice_... and listen to the saved sample.
Stored voices are kept for one year; a project can hold up to 200.
"""
from __future__ import annotations

import argparse
import base64
import os
import sys
from pathlib import Path

import requests
from dotenv import load_dotenv

VOICES_URL = "https://generativelanguage.googleapis.com/v1beta/voices"
DEFAULT_DESCRIPTION = (
    "A friendly Sri Lankan man in his early thirties with a warm, clear voice and a natural "
    "Sri Lankan accent, speaking Sinhala and English casually like a helpful friend."
)


def create_voice(api_key: str, *, model: str, name: str, description: str, language_code: str | None) -> dict:
    voice = {
        "model": model,
        "type": "prompted",
        "display_name": name,
        "gender": "male",
        "prompted": {"input": description},
    }
    if language_code:
        voice["language_code"] = language_code
    response = requests.post(
        VOICES_URL,
        headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
        json={"store": True, "voice": voice},
        timeout=120,
    )
    try:
        data = response.json()
    except ValueError:
        data = {"raw": response.text[:500]}
    if not response.ok:
        message = (data.get("error") or {}).get("message") if isinstance(data, dict) else None
        raise RuntimeError(f"Voice design failed ({response.status_code}): {message or data}")
    return data


def main() -> int:
    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--name", default="Sri Lankan agent voice (male)")
    parser.add_argument("--description", default=DEFAULT_DESCRIPTION)
    parser.add_argument("--model", default=os.getenv("GEMINI_TTS_MODEL", "").strip() or "gemini-3.8-flash-tts")
    parser.add_argument("--language-code", default="si-LK", help='Voice language tag; "" to leave it out')
    parser.add_argument("--sample", default="designed_voice_sample.wav", help="Where to save the preview audio")
    args = parser.parse_args()

    api_key = (os.getenv("GEMINI_API_KEY") or "").strip()
    if not api_key:
        print("GEMINI_API_KEY is not set in Backend_Agentstore/.env", file=sys.stderr)
        return 1

    try:
        data = create_voice(api_key, model=args.model, name=args.name, description=args.description,
                            language_code=args.language_code or None)
    except RuntimeError as exc:
        if not args.language_code:
            raise
        # Not every language tag may be accepted; the voice can still speak Sinhala without one.
        print(f"{exc}\nRetrying without a language code...", file=sys.stderr)
        data = create_voice(api_key, model=args.model, name=args.name, description=args.description,
                            language_code=None)

    voice = data.get("voice") if isinstance(data.get("voice"), dict) else data
    voice_id = voice.get("id") or data.get("id")
    sample = voice.get("sample_audio") or data.get("sample_audio") or {}
    if sample.get("data"):
        Path(args.sample).write_bytes(base64.b64decode(sample["data"]))
        print(f"Preview saved to {Path(args.sample).resolve()}")
    if not voice_id:
        print(f"No voice id in the response: {data}", file=sys.stderr)
        return 1
    print(f"Voice id: {voice_id}")
    print(f"Add to Backend_Agentstore/.env:  GEMINI_TTS_VOICE={voice_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Which model can this key actually reach RIGHT NOW?

    python scripts/model_probe.py

Model names get retired and new ones get overloaded, and both failures arrive as a
cascade of 404/503 that looks like broken code. This separates the two questions:

    1. does the key work at all?          -> every model fails
    2. which model is answering today?    -> some OK, some FAIL

Run it before a demo. "It worked yesterday" is not a status.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1])) 
from google import genai                  
from google.genai import errors, types    

from app.config import settings           

PING = "Reply with the single word: ok"


def _reason(exc: Exception) -> str:
    """The first sentence of the error -- the part that names the actual problem."""
    text = " ".join(str(exc).split())
    return f"{type(exc).__name__}: {text[:110]}"


def _tools_check(client, model: str) -> str:
    """Function calling is the whole point -- a model that chats but ignores tools
    will answer in prose and never search. Worth one extra request."""
    tool = types.Tool(function_declarations=[types.FunctionDeclaration(
        name="search_restaurants",
        description="Find restaurants. Call this whenever the user asks for food.",
        parameters_json_schema={"type": "object", "properties": {
            "query": {"type": "string"}}},
    )])
    try:
        resp = client.models.generate_content(
            model=model,
            contents="Find me a dosa.",
            config=types.GenerateContentConfig(
                tools=[tool],
                automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            ),
        )
        return "tools OK (called it)" if resp.function_calls else "chat only -- NO tool call"
    except errors.APIError as exc:
        return f"tools FAIL ({_reason(exc)})"


def main() -> int:
    if not settings.GEMINI_API_KEY:
        print("GEMINI_API_KEY is empty -- set it in backend/.env first.")
        return 1

    print(f"configured model : {settings.GEMINI_MODEL}")
    print(f"fallbacks        : {settings.GEMINI_MODEL_FALLBACKS or '(none)'}")

    client = genai.Client(api_key=settings.GEMINI_API_KEY)
    try:
        listed = [m.name.split("/")[-1] for m in client.models.list()]
    except Exception as exc:
        print(f"\ncannot list models -> {_reason(exc)}")
        print("that is a key/network problem, not a model problem.")
        return 1

    print(f"visible to key   : {len(listed)} models\n")

    wanted: list[str] = []
    for name in [settings.GEMINI_MODEL] + [m for m in listed if "flash" in m or "pro" in m]:
        if name and name not in wanted:
            wanted.append(name)

    working: list[str] = []
    for name in wanted[:10]:
        started = time.time()
        try:
            resp = client.models.generate_content(model=name, contents=PING)
            ms = (time.time() - started) * 1000
            print(f"  OK    {name:34} {ms:6.0f} ms  {(resp.text or '').strip()[:18]!r}")
            working.append(name)
        except errors.APIError as exc:
            print(f"  FAIL  {name:34} {_reason(exc)}")
        except Exception as exc:  
            print(f"  FAIL  {name:34} {_reason(exc)}")

    print()
    if not working:
        print("Nothing answered. The key or the project is the problem, not the model name.")
        return 1

    best = working[0]
    print(f"tools on {best}: {_tools_check(client, best)}")
    print(f"\nuse this in backend/.env:\n    GEMINI_MODEL={best}")
    if len(working) > 1:
        print(f"and keep a spare:\n    GEMINI_MODEL_FALLBACKS={working[1]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

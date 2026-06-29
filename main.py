# HK.AI throwaway — remove after 2026-08-01
"""Daily stock analysis agent entry point for HK.AI competition.

Job mode: pod starts → runs this file → exits when done. Pod-exit dance
(log.zip + status.json upload to OSS) handled by templates/deploy/entrypoint.sh,
NOT by this code.

Env loading:
  - Pod mode: platform injects env vars directly, .env file does not exist
  - Local dev: load .env if present (optional, python-dotenv)
"""
import asyncio
import os
from pathlib import Path

# Load .env for local dev. Pod has no .env file (env vars injected at container
# start by ali_acs_utils.py), so this is a no-op in production.
try:
    from dotenv import load_dotenv
    # Walk up to find .env (works from any cwd inside the project)
    for candidate in (Path.cwd() / ".env", Path(__file__).parent / ".env"):
        if candidate.exists():
            load_dotenv(candidate, override=False)
            break
except ImportError:
    pass

from pipeline import run


if __name__ == "__main__":
    asyncio.run(run())

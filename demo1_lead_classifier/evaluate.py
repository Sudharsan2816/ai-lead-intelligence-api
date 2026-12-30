"""Measure label accuracy on evals/enquiries.json with the configured LLM.

Run it before and after changing the prompt or model:

    python evaluate.py

The enquiries are invented and were labeled by the developer, so the score
compares versions. It does not predict accuracy on a real firm's enquiries.
"""

import asyncio
import json
import sys
from collections import Counter
from pathlib import Path

from app import (
    LLMNotConfiguredError,
    LLMProviderError,
    _build_user_message,
    _generate_completion,
    _parse_model_output,
)
from models import LeadInput
from prompts import PROMPT_VERSION

CASES = Path(__file__).parent / "evals" / "enquiries.json"


def load_cases() -> list[dict]:
    return json.loads(CASES.read_text(encoding="utf-8"))


async def main() -> int:
    results = Counter()
    for case in load_cases():
        message = case["input"]["message"]
        try:
            completion = await _generate_completion(
                _build_user_message(LeadInput(**case["input"]))
            )
            output = _parse_model_output(completion.text)
        except LLMNotConfiguredError as exc:
            print(exc)
            return 2
        except (LLMProviderError, ValueError) as exc:
            results["failed"] += 1
            print(f"FAILED  {message[:70]}\n        {exc}")
            continue
        correct = output.classification == case["label"]
        results["correct" if correct else "wrong"] += 1
        mark = "ok     " if correct else f"WRONG, expected {case['label']}"
        print(f"{output.classification:5} {mark} {message[:70]}")
        print(f"      {output.details.model_dump(exclude_none=True)}")
        print(f"      {output.response}\n")

    total = results.total()
    print(
        f"Prompt {PROMPT_VERSION}: {results['correct']} of {total} correct, "
        f"{results['wrong']} wrong, {results['failed']} failed"
    )
    return 0 if results["correct"] == total else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

"""
Shared utilities for safely parsing JSON responses returned by LLMs.
"""
import json
import re
from typing import Any


def parse_llm_json(raw_text: str) -> Any:
    """
    Parse JSON from an LLM response, tolerating markdown code fences,
    surrounding prose, and trailing commas before closing braces/brackets.
    Raises ValueError if the payload cannot be parsed as JSON.
    """
    if not raw_text or not isinstance(raw_text, str):
        raise ValueError("Empty or non-string LLM response.")

    cleaned = raw_text.strip()

    # Strip markdown fenced blocks such as ```json ... ``` or ``` ... ```
    fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)```", cleaned, re.IGNORECASE)
    if fence_match:
        cleaned = fence_match.group(1).strip()

    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass

    # Extract outermost JSON object or array
    obj_start = cleaned.find("{")
    obj_end = cleaned.rfind("}")
    arr_start = cleaned.find("[")
    arr_end = cleaned.rfind("]")

    candidates = []
    if obj_start != -1 and obj_end > obj_start:
        candidates.append(cleaned[obj_start:obj_end + 1])
    if arr_start != -1 and arr_end > arr_start:
        candidates.append(cleaned[arr_start:arr_end + 1])

    for candidate in candidates:
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            # Remove trailing commas before } or ]
            no_trailing = re.sub(r",\s*([}\]])", r"\1", candidate)
            try:
                return json.loads(no_trailing)
            except json.JSONDecodeError:
                continue

    # Final attempt: raise standard JSONDecodeError message as ValueError
    try:
        return json.loads(re.sub(r",\s*([}\]])", r"\1", cleaned))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Could not parse valid JSON from LLM response: {exc}") from exc

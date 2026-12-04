"""
LLMService — Routes prompts to the configured LLM provider.

Multi-key Gemini support:
  - Each agent has a dedicated Gemini key (KEY_1 to KEY_5) to spread quota.
  - If a dedicated key is not set, falls back to round-robin across all
    configured keys, then to the primary GEMINI_API_KEY.
  - Usage: LLMService.generate_response(prompt, agent_name="Developer")
"""
import itertools
import logging
import threading
import warnings
import requests

with warnings.catch_warnings():
    warnings.simplefilter("ignore", category=FutureWarning)
    warnings.filterwarnings("ignore", category=FutureWarning, message=r"(?s).*google\.generativeai.*")
    import google.generativeai as genai

warnings.filterwarnings("ignore", category=FutureWarning, message=r"(?s).*google\.generativeai.*")
from flask import current_app

logger = logging.getLogger(__name__)

# Module-level round-robin iterator (shared across requests)
_rr_cycle = None
_rr_keys: list[str] = []
_usage_local = threading.local()


def _build_key_pool(config: dict) -> list[str]:
    """Collect all non-empty Gemini keys into a deduplicated ordered list."""
    candidates = [
        config.get("GEMINI_API_KEY_1"),
        config.get("GEMINI_API_KEY_2"),
        config.get("GEMINI_API_KEY_3"),
        config.get("GEMINI_API_KEY_4"),
        config.get("GEMINI_API_KEY_5"),
        config.get("GEMINI_API_KEY"),   # primary key last (fallback)
    ]
    seen = set()
    pool = []
    for k in candidates:
        if k and k.strip() and k.strip() not in seen:
            seen.add(k.strip())
            pool.append(k.strip())
    return pool


def _get_gemini_key(config: dict, agent_name: str | None = None) -> str:
    """
    Returns the best Gemini API key for the given agent.

    Priority:
      1. Dedicated key for this agent (from GEMINI_AGENT_KEY_MAP)
      2. Round-robin across all configured keys
      3. Primary GEMINI_API_KEY
    Raises ValueError if no key is available.
    """
    global _rr_cycle, _rr_keys

    # ── 1. Per-agent dedicated key ────────────────────────────
    if agent_name:
        agent_key_map: dict = config.get("GEMINI_AGENT_KEY_MAP", {})
        env_var_name = agent_key_map.get(agent_name)
        if env_var_name:
            dedicated = config.get(env_var_name, "").strip()
            if dedicated:
                logger.debug(f"[LLMService] Agent '{agent_name}' using dedicated key {env_var_name}")
                return dedicated

    # ── 2. Round-robin pool ───────────────────────────────────
    pool = _build_key_pool(config)
    if pool:
        # Rebuild cycle only if pool changed
        if pool != _rr_keys:
            _rr_keys = pool
            _rr_cycle = itertools.cycle(pool)
            logger.info(f"[LLMService] Key pool built: {len(pool)} key(s) in rotation")
        key = next(_rr_cycle)
        logger.debug(f"[LLMService] Round-robin key selected (pool size={len(pool)})")
        return key

    raise ValueError(
        "No Gemini API key configured. Set GEMINI_API_KEY or GEMINI_API_KEY_1..5 in .env"
    )


class LLMService:

    @staticmethod
    def get_last_usage() -> dict | None:
        """Return token usage metadata recorded by the last LLM call on this thread."""
        usage = getattr(_usage_local, "last_usage", None)
        return dict(usage) if isinstance(usage, dict) else None

    @staticmethod
    def _set_last_usage(
        model: str | None,
        input_tokens: int,
        output_tokens: int,
        total_tokens: int,
        is_estimated: bool = False,
    ) -> None:
        in_tok = max(0, int(input_tokens or 0))
        out_tok = max(0, int(output_tokens or 0))
        tot_tok = max(0, int(total_tokens or 0)) or (in_tok + out_tok)
        _usage_local.last_usage = {
            "model": model or "",
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "total_tokens": tot_tok,
            "is_estimated": bool(is_estimated),
        }

    @staticmethod
    def generate_response(
        prompt: str,
        system_instruction: str | None = None,
        provider_override: str | None = None,
        agent_name: str | None = None,
        expect_json: bool = False,
        temperature: float | None = None,
    ) -> str:
        """
        Route the prompt to the appropriate LLM provider.

        Args:
            prompt:             The user/task prompt.
            system_instruction: Optional system-level instruction.
            provider_override:  Force a specific provider (overrides config).
            agent_name:         Name of the calling agent (e.g. 'Developer').
                                Used to select the dedicated Gemini key.
            expect_json:        When True (or when system_instruction demands JSON),
                                requests structured JSON output from supported providers.
            temperature:        Optional sampling temperature override.
        """
        _usage_local.last_usage = None
        if not expect_json and system_instruction and "valid json" in system_instruction.lower():
            expect_json = True

        provider = (
            provider_override
            or current_app.config.get("LLM_PROVIDER", "gemini")
        ).lower()

        if provider == "gemini":
            try:
                return LLMService._call_gemini(
                    prompt,
                    system_instruction,
                    agent_name,
                    expect_json=expect_json,
                    temperature=temperature,
                )
            except Exception as e:
                # If Gemini fails, check if local/custom LLM endpoint is available as fallback
                local_url = current_app.config.get("LLM_API_URL")
                if local_url:
                    logger.warning(f"[LLMService] Gemini failed for agent '{agent_name}' ({e}). Falling back to local LLM ({local_url})...")
                    try:
                        return LLMService._call_local(prompt, system_instruction)
                    except Exception as local_e:
                        logger.error(f"[LLMService] Local LLM fallback also failed: {local_e}")
                raise e
        elif provider in ("custom", "local"):
            return LLMService._call_local(prompt, system_instruction)
        else:
            raise ValueError(f"Unsupported LLM provider: {provider}")

    # ──────────────────────────────────────────────────────────
    # Provider implementations
    # ──────────────────────────────────────────────────────────

    @staticmethod
    def _call_gemini(
        prompt: str,
        system_instruction: str | None = None,
        agent_name: str | None = None,
        expect_json: bool = False,
        temperature: float | None = None,
    ) -> str:
        config = current_app.config
        api_key = _get_gemini_key(config, agent_name)

        genai.configure(api_key=api_key)
        preferred_model = config.get("GEMINI_MODEL", "gemini-3.1-flash-lite")
        if agent_name == "Developer" and config.get("GEMINI_DEVELOPER_MODEL"):
            preferred_model = config.get("GEMINI_DEVELOPER_MODEL").strip()
        elif agent_name == "Validator" and config.get("GEMINI_VALIDATOR_MODEL"):
            preferred_model = config.get("GEMINI_VALIDATOR_MODEL").strip()

        kwargs = {}
        if system_instruction:
            kwargs["system_instruction"] = system_instruction

        base_timeout = int(config.get("LLM_TIMEOUT", 120) or 120)
        request_timeout = max(base_timeout, 180) if agent_name in ("Developer", "RepoAnalysis") else max(base_timeout, 90)

        gen_config = {}
        if expect_json:
            gen_config["response_mime_type"] = "application/json"
            gen_config["temperature"] = 0.1 if temperature is None else temperature
        elif temperature is not None:
            gen_config["temperature"] = temperature

        candidate_models = [
            preferred_model,
            "gemini-3.1-flash-lite",
            "gemini-3.5-flash-lite",
            "gemini-flash-lite-latest",
            "gemini-3.1-flash-lite-preview",
            "gemini-3.8-flash",
            "gemini-3.6-flash",
            "gemini-3.5-flash",
        ]
        # Deduplicate candidates while keeping order
        seen_models = set()
        models_to_try = []
        for m in candidate_models:
            if m and m not in seen_models:
                seen_models.add(m)
                models_to_try.append(m)

        last_error = None
        for m_name in models_to_try:
            try:
                model = genai.GenerativeModel(m_name, **kwargs)
                try:
                    if gen_config:
                        response = model.generate_content(
                            prompt,
                            generation_config=gen_config,
                            request_options={'timeout': request_timeout}
                        )
                    else:
                        response = model.generate_content(
                            prompt,
                            request_options={'timeout': request_timeout}
                        )
                except Exception as cfg_err:
                    # Fallback without response_mime_type if a specific model rejects JSON mime config
                    if gen_config and "response_mime_type" in str(cfg_err).lower():
                        response = model.generate_content(
                            prompt,
                            request_options={'timeout': request_timeout}
                        )
                    else:
                        raise
                usage_meta = getattr(response, "usage_metadata", None)
                if usage_meta is not None:
                    in_tok = getattr(usage_meta, "prompt_token_count", 0) or 0
                    out_tok = getattr(usage_meta, "candidates_token_count", 0) or 0
                    tot_tok = getattr(usage_meta, "total_token_count", 0) or (in_tok + out_tok)
                    LLMService._set_last_usage(
                        model=m_name,
                        input_tokens=in_tok,
                        output_tokens=out_tok,
                        total_tokens=tot_tok,
                        is_estimated=False,
                    )
                else:
                    resp_text = getattr(response, "text", "") or ""
                    est_in = (len(prompt or "") + len(system_instruction or "")) // 4
                    est_out = len(resp_text) // 4
                    LLMService._set_last_usage(
                        model=m_name,
                        input_tokens=est_in,
                        output_tokens=est_out,
                        total_tokens=est_in + est_out,
                        is_estimated=True,
                    )
                return response.text
            except Exception as e:
                last_error = e
                err_msg = str(e).lower()
                if any(x in err_msg for x in ("404", "not found", "no longer available", "timeout", "deadline", "unavailable", "503", "429", "quota", "resource_exhausted")):
                    logger.warning(f"[LLMService] Model '{m_name}' failed for agent '{agent_name}' ({e}). Trying next model candidate...")
                    continue
                else:
                    logger.warning(f"[LLMService] Model '{m_name}' encountered error ({e}). Trying fallback models...")
                    continue

        logger.error(f"[LLMService] Gemini API error (agent={agent_name}): {last_error}")
        raise RuntimeError(f"Gemini API Error: {str(last_error)}")

    @staticmethod
    def _call_local(
        prompt: str,
        system_instruction: str | None = None,
    ) -> str:
        config = current_app.config
        api_url = config.get("LLM_API_URL")
        model   = config.get("LLM_MODEL")
        timeout = int(config.get("LLM_TIMEOUT", 60))

        if not api_url:
            raise ValueError("LLM_API_URL is not configured for local provider.")

        payload = {
            "model":  model,
            "prompt": f"{system_instruction}\n\n{prompt}" if system_instruction else prompt,
            "stream": False,
        }

        try:
            response = requests.post(api_url, json=payload, timeout=timeout)
            response.raise_for_status()
            data = response.json()
            text_out = data.get("response", data.get("text", str(data)))
            if isinstance(data, dict) and ("prompt_eval_count" in data or "eval_count" in data):
                in_tok = int(data.get("prompt_eval_count") or 0)
                out_tok = int(data.get("eval_count") or 0)
                LLMService._set_last_usage(
                    model=model,
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                    total_tokens=in_tok + out_tok,
                    is_estimated=False,
                )
            else:
                est_in = (len(prompt or "") + len(system_instruction or "")) // 4
                est_out = len(text_out or "") // 4
                LLMService._set_last_usage(
                    model=model,
                    input_tokens=est_in,
                    output_tokens=est_out,
                    total_tokens=est_in + est_out,
                    is_estimated=True,
                )
            return text_out
        except requests.RequestException as e:
            raise RuntimeError(f"Local LLM API Error: {str(e)}")

"""
LLMService — Multi-provider LLM router for DEVAA.

Supported providers (controlled first by `LLM_PROVIDER`):
  - `gemini`       (default; supports multi-key rotation GEMINI_API_KEY_1..5 + fallback GEMINI_API_KEY)
  - `openai`       (OpenAI or OpenAI-compatible Chat Completions via OPENAI_BASE_URL)
  - `claude`       (Anthropic Messages API)
  - `azure_openai` (Azure OpenAI deployment endpoint)
  - `ollama` | `local` | `custom` (normalized Ollama /api/chat with /api/generate fallback)
"""
import base64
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

_rr_cycle = None
_rr_keys: list[str] = []
_usage_local = threading.local()


def normalize_ollama_urls(api_url: str | None) -> tuple[str, str, str]:
    """
    Normalize a local/Ollama URL into `(base_url, chat_url, generate_url)`.
    Handles base URLs (`http://localhost:11434`), `/api/chat`, and legacy `/api/generate`.
    """
    raw = (api_url or "").strip().rstrip("/")
    if not raw:
        return "", "", ""
    lower = raw.lower()
    if lower.endswith("/api/generate"):
        base = raw[:-len("/api/generate")].rstrip("/")
    elif lower.endswith("/api/chat"):
        base = raw[:-len("/api/chat")].rstrip("/")
    elif lower.endswith("/api"):
        base = raw[:-len("/api")].rstrip("/")
    else:
        base = raw
    return base, f"{base}/api/chat", f"{base}/api/generate"


def _get_config() -> dict:
    """Safely fetch Flask app config or fall back to Config class attributes."""
    try:
        return current_app.config
    except RuntimeError:
        from app.config.settings import Config
        return {k: getattr(Config, k) for k in dir(Config) if k.isupper()}


def _build_key_pool(config: dict) -> list[str]:
    candidates = [
        config.get("GEMINI_API_KEY_1"),
        config.get("GEMINI_API_KEY_2"),
        config.get("GEMINI_API_KEY_3"),
        config.get("GEMINI_API_KEY_4"),
        config.get("GEMINI_API_KEY_5"),
        config.get("GEMINI_API_KEY"),
    ]
    seen = set()
    pool = []
    for k in candidates:
        if k and str(k).strip() and str(k).strip() not in seen:
            seen.add(str(k).strip())
            pool.append(str(k).strip())
    return pool


def _get_gemini_key(config: dict, agent_name: str | None = None) -> str:
    global _rr_cycle, _rr_keys

    if agent_name:
        agent_key_map: dict = config.get("GEMINI_AGENT_KEY_MAP", {})
        env_var_name = agent_key_map.get(agent_name)
        if env_var_name:
            dedicated = str(config.get(env_var_name) or "").strip()
            if dedicated:
                logger.debug(f"[LLMService] Agent '{agent_name}' using dedicated key {env_var_name}")
                return dedicated

    pool = _build_key_pool(config)
    if pool:
        if pool != _rr_keys:
            _rr_keys = pool
            _rr_cycle = itertools.cycle(pool)
            logger.info(f"[LLMService] Key pool built: {len(pool)} key(s) in rotation")
        key = next(_rr_cycle)
        return key

    raise ValueError(
        "No Gemini API key configured. Set GEMINI_API_KEY or GEMINI_API_KEY_1..5 in .env"
    )


class LLMService:

    @staticmethod
    def get_last_usage() -> dict | None:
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
        Route the prompt to the configured LLM provider.
        Checks `LLM_PROVIDER` first so saved keys for other providers
        never override an explicit selection (such as `LLM_PROVIDER=ollama`).
        """
        _usage_local.last_usage = None
        if not expect_json and system_instruction and "valid json" in system_instruction.lower():
            expect_json = True

        config = _get_config()
        provider = (
            provider_override
            or config.get("LLM_PROVIDER")
            or "gemini"
        ).strip().lower()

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
                local_url = config.get("LLM_API_URL")
                if local_url:
                    logger.warning(
                        f"[LLMService] Gemini failed for agent '{agent_name}' ({e}). "
                        f"Falling back to local LLM ({local_url})..."
                    )
                    try:
                        return LLMService._call_local(
                            prompt,
                            system_instruction,
                            expect_json=expect_json,
                            temperature=temperature,
                        )
                    except Exception as local_e:
                        logger.error(f"[LLMService] Local LLM fallback also failed: {local_e}")
                raise e

        if provider == "openai":
            return LLMService._call_openai(
                prompt,
                system_instruction,
                expect_json=expect_json,
                temperature=temperature,
            )

        if provider in ("claude", "anthropic"):
            return LLMService._call_claude(
                prompt,
                system_instruction,
                temperature=temperature,
            )

        if provider == "azure_openai":
            return LLMService._call_azure_openai(
                prompt,
                system_instruction,
                expect_json=expect_json,
                temperature=temperature,
            )

        if provider in ("ollama", "custom", "local"):
            return LLMService._call_local(
                prompt,
                system_instruction,
                expect_json=expect_json,
                temperature=temperature,
            )

        raise ValueError(f"Unsupported LLM provider: {provider}")

    @staticmethod
    def generate_with_image(
        prompt: str,
        image_data: bytes,
        mime_type: str = "image/png",
        agent_name: str | None = None,
    ) -> str:
        config = _get_config()
        provider = (config.get("LLM_PROVIDER") or "gemini").strip().lower()
        b64 = base64.b64encode(image_data).decode("ascii")

        if provider == "gemini":
            api_key = _get_gemini_key(config, agent_name)
            genai.configure(api_key=api_key)
            model_name = config.get("GEMINI_MODEL", "gemini-3.1-flash-lite")
            model = genai.GenerativeModel(model_name)
            resp = model.generate_content([
                prompt,
                {"mime_type": mime_type or "image/png", "data": b64},
            ])
            return getattr(resp, "text", "") or ""

        if provider == "openai":
            api_key = (config.get("OPENAI_API_KEY") or "").strip()
            if not api_key:
                raise ValueError("OPENAI_API_KEY is not configured.")
            base_url = (config.get("OPENAI_BASE_URL") or "https://api.openai.com/v1").strip().rstrip("/")
            model_name = config.get("OPENAI_MODEL", "gpt-4o-mini")
            resp = requests.post(
                f"{base_url}/chat/completions",
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json={
                    "model": model_name,
                    "messages": [{
                        "role": "user",
                        "content": [
                            {"type": "text", "text": prompt},
                            {"type": "image_url", "image_url": {"url": f"data:{mime_type};base64,{b64}"}},
                        ],
                    }],
                },
                timeout=int(config.get("LLM_TIMEOUT", 120) or 120),
            )
            resp.raise_for_status()
            data = resp.json()
            return data["choices"][0]["message"]["content"]

        return ""

    @staticmethod
    def _call_gemini(
        prompt: str,
        system_instruction: str | None = None,
        agent_name: str | None = None,
        expect_json: bool = False,
        temperature: float | None = None,
    ) -> str:
        config = _get_config()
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
                logger.warning(f"[LLMService] Model '{m_name}' failed for agent '{agent_name}' ({e}). Trying next model candidate...")
                continue

        logger.error(f"[LLMService] Gemini API error (agent={agent_name}): {last_error}")
        raise RuntimeError(f"Gemini API Error: {str(last_error)}")

    @staticmethod
    def _call_openai(
        prompt: str,
        system_instruction: str | None = None,
        expect_json: bool = False,
        temperature: float | None = None,
    ) -> str:
        config = _get_config()
        api_key = str(config.get("OPENAI_API_KEY") or "").strip()
        if not api_key:
            raise ValueError("OPENAI_API_KEY is not configured.")

        base_url = (str(config.get("OPENAI_BASE_URL") or "").strip() or "https://api.openai.com/v1").rstrip("/")
        model = str(config.get("OPENAI_MODEL") or "gpt-4o-mini").strip()
        timeout = int(config.get("LLM_TIMEOUT", 120) or 120)

        messages = []
        if system_instruction:
            messages.append({"role": "system", "content": system_instruction})
        messages.append({"role": "user", "content": prompt})

        payload: dict = {"model": model, "messages": messages}
        if expect_json:
            payload["response_format"] = {"type": "json_object"}
            payload["temperature"] = 0.1 if temperature is None else temperature
        elif temperature is not None:
            payload["temperature"] = temperature

        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        url = f"{base_url}/chat/completions"
        try:
            resp = requests.post(url, headers=headers, json=payload, timeout=timeout)
            if resp.status_code == 400 and expect_json and "response_format" in resp.text.lower():
                payload.pop("response_format", None)
                resp = requests.post(url, headers=headers, json=payload, timeout=timeout)
            resp.raise_for_status()
            data = resp.json()
            text_out = data["choices"][0]["message"]["content"]
            usage = data.get("usage") or {}
            if usage:
                LLMService._set_last_usage(
                    model=data.get("model") or model,
                    input_tokens=usage.get("prompt_tokens", 0),
                    output_tokens=usage.get("completion_tokens", 0),
                    total_tokens=usage.get("total_tokens", 0),
                    is_estimated=False,
                )
            else:
                est_in = (len(prompt or "") + len(system_instruction or "")) // 4
                est_out = len(text_out or "") // 4
                LLMService._set_last_usage(model, est_in, est_out, est_in + est_out, is_estimated=True)
            return text_out
        except (requests.RequestException, KeyError, IndexError, ValueError) as e:
            raise RuntimeError(f"OpenAI API Error: {e}")

    @staticmethod
    def _call_claude(
        prompt: str,
        system_instruction: str | None = None,
        temperature: float | None = None,
    ) -> str:
        config = _get_config()
        api_key = str(config.get("ANTHROPIC_API_KEY") or "").strip()
        if not api_key:
            raise ValueError("ANTHROPIC_API_KEY is not configured.")

        model = str(config.get("ANTHROPIC_MODEL") or "claude-3-5-sonnet-20241022").strip()
        timeout = int(config.get("LLM_TIMEOUT", 120) or 120)

        payload: dict = {
            "model": model,
            "max_tokens": int(config.get("ANTHROPIC_MAX_TOKENS", 4096) or 4096),
            "messages": [{"role": "user", "content": prompt}],
        }
        if system_instruction:
            payload["system"] = system_instruction
        if temperature is not None:
            payload["temperature"] = temperature

        headers = {
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        }
        try:
            resp = requests.post("https://api.anthropic.com/v1/messages", headers=headers, json=payload, timeout=timeout)
            resp.raise_for_status()
            data = resp.json()
            blocks = data.get("content") or []
            text_out = "".join(b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text")
            usage = data.get("usage") or {}
            if usage:
                in_tok = int(usage.get("input_tokens") or 0)
                out_tok = int(usage.get("output_tokens") or 0)
                LLMService._set_last_usage(data.get("model") or model, in_tok, out_tok, in_tok + out_tok, is_estimated=False)
            else:
                est_in = (len(prompt or "") + len(system_instruction or "")) // 4
                est_out = len(text_out or "") // 4
                LLMService._set_last_usage(model, est_in, est_out, est_in + est_out, is_estimated=True)
            return text_out
        except (requests.RequestException, KeyError, ValueError) as e:
            raise RuntimeError(f"Anthropic Claude API Error: {e}")

    @staticmethod
    def _call_azure_openai(
        prompt: str,
        system_instruction: str | None = None,
        expect_json: bool = False,
        temperature: float | None = None,
    ) -> str:
        config = _get_config()
        api_key = str(config.get("AZURE_OPENAI_API_KEY") or "").strip()
        endpoint = str(config.get("AZURE_OPENAI_ENDPOINT") or "").strip().rstrip("/")
        deployment = str(config.get("AZURE_OPENAI_DEPLOYMENT") or "gpt-4o").strip()
        api_version = str(config.get("AZURE_OPENAI_API_VERSION") or "2024-02-01").strip()
        timeout = int(config.get("LLM_TIMEOUT", 120) or 120)

        if not api_key or not endpoint:
            raise ValueError("AZURE_OPENAI_API_KEY and AZURE_OPENAI_ENDPOINT must be configured.")

        messages = []
        if system_instruction:
            messages.append({"role": "system", "content": system_instruction})
        messages.append({"role": "user", "content": prompt})

        payload: dict = {"messages": messages}
        if expect_json:
            payload["response_format"] = {"type": "json_object"}
            payload["temperature"] = 0.1 if temperature is None else temperature
        elif temperature is not None:
            payload["temperature"] = temperature

        url = f"{endpoint}/openai/deployments/{deployment}/chat/completions?api-version={api_version}"
        headers = {"api-key": api_key, "Content-Type": "application/json"}
        try:
            resp = requests.post(url, headers=headers, json=payload, timeout=timeout)
            resp.raise_for_status()
            data = resp.json()
            text_out = data["choices"][0]["message"]["content"]
            usage = data.get("usage") or {}
            if usage:
                LLMService._set_last_usage(
                    deployment,
                    usage.get("prompt_tokens", 0),
                    usage.get("completion_tokens", 0),
                    usage.get("total_tokens", 0),
                    is_estimated=False,
                )
            else:
                est_in = (len(prompt or "") + len(system_instruction or "")) // 4
                est_out = len(text_out or "") // 4
                LLMService._set_last_usage(deployment, est_in, est_out, est_in + est_out, is_estimated=True)
            return text_out
        except (requests.RequestException, KeyError, IndexError, ValueError) as e:
            raise RuntimeError(f"Azure OpenAI API Error: {e}")

    @staticmethod
    def _call_local(
        prompt: str,
        system_instruction: str | None = None,
        expect_json: bool = False,
        temperature: float | None = None,
        api_url_override: str | None = None,
        model_override: str | None = None,
        timeout_override: int | None = None,
    ) -> str:
        config = _get_config()
        api_url = (api_url_override or config.get("LLM_API_URL") or "").strip()
        model = (model_override or config.get("LLM_MODEL") or "").strip()
        timeout = int(timeout_override or config.get("LLM_TIMEOUT", 60) or 60)

        if not api_url:
            raise ValueError("LLM_API_URL is not configured for Ollama/local provider.")

        _, chat_url, generate_url = normalize_ollama_urls(api_url)
        messages = []
        if system_instruction:
            messages.append({"role": "system", "content": system_instruction})
        messages.append({"role": "user", "content": prompt})

        chat_payload: dict = {"model": model, "messages": messages, "stream": False}
        if expect_json:
            chat_payload["format"] = "json"
        if temperature is not None:
            chat_payload["options"] = {"temperature": temperature}

        def _extract_text_and_record_usage(data: dict) -> str:
            if isinstance(data, dict):
                msg = data.get("message")
                if isinstance(msg, dict) and msg.get("content") is not None:
                    text_out = str(msg.get("content"))
                else:
                    text_out = str(data.get("response", data.get("text", data)))
            else:
                text_out = str(data)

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

        try:
            chat_resp = requests.post(chat_url, json=chat_payload, timeout=timeout)
            if chat_resp.status_code in (404, 405):
                raise requests.HTTPError(f"HTTP {chat_resp.status_code} on {chat_url}", response=chat_resp)
            chat_resp.raise_for_status()
            return _extract_text_and_record_usage(chat_resp.json())
        except requests.RequestException as chat_err:
            logger.debug(f"[LLMService] Ollama /api/chat failed ({chat_err}); falling back to {generate_url}...")
            gen_payload: dict = {
                "model": model,
                "prompt": f"{system_instruction}\n\n{prompt}" if system_instruction else prompt,
                "stream": False,
            }
            if expect_json:
                gen_payload["format"] = "json"
            if temperature is not None:
                gen_payload["options"] = {"temperature": temperature}
            try:
                gen_resp = requests.post(generate_url, json=gen_payload, timeout=timeout)
                gen_resp.raise_for_status()
                return _extract_text_and_record_usage(gen_resp.json())
            except requests.RequestException as gen_err:
                raise RuntimeError(f"Local LLM API Error: {gen_err}")

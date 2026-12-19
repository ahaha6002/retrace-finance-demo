"""LLM 호출 계층 — Gemini(REST) / OpenAI 호환 API. 키가 없으면 예외를 올리고,
상위(engine)가 사전 생성 답변 또는 규칙 기반 답변으로 폴백한다.

원칙
- 응답은 반드시 JSON (response_mime_type / response_format=json_object).
- temperature 0.2 고정, 재현성을 위해 프롬프트 해시로 응답을 캐시한다.
- 키는 코드에 쓰지 않는다. 사이드바 입력 또는 환경변수에서만 받는다.
- 모델명을 비워 두면 기본 모델을 쓰고, 그 모델이 HTTP 404(폐기·미지원)면
  /models 목록에서 지금 계정으로 쓸 수 있는 모델을 자동 선택해 재시도한다.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

BASE = Path(__file__).parent
LLM_CACHE = BASE / "cache" / "llm"
LLM_CACHE.mkdir(parents=True, exist_ok=True)

PROMPT_VERSION = "judge-v2"

DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
DEFAULT_OPENAI_MODEL = "gpt-4o-mini"
GEMINI_MODELS_URL = "https://generativelanguage.googleapis.com/v1beta/models"

# (provider, 정규화한 base_url, api_key 지문) -> 자동 해석한 모델명 (프로세스 내 캐시)
AUTO_MODEL_CACHE: dict[tuple[str, str, str], str] = {}


class LLMError(RuntimeError):
    pass


class _HTTPStatusError(LLMError):
    """HTTP 비-200 응답을 상태 코드와 함께 올린다(404 자동 모델 재시도 판단용)."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def _cache_path(prompt: str, model: str) -> Path:
    h = hashlib.sha256(f"{PROMPT_VERSION}|{model}|{prompt}".encode()).hexdigest()[:16]
    return LLM_CACHE / f"{h}.json"


def _api_key_fingerprint(api_key: str) -> str:
    return hashlib.sha256((api_key or "").encode("utf-8")).hexdigest()[:16]


def _normalize_base_url(base_url: str) -> str:
    base = (base_url or "").strip().rstrip("/")
    if base.endswith("/chat/completions"):
        base = base[:-len("/chat/completions")]
    return base


def _openai_base(base_url: str) -> str:
    return _normalize_base_url(base_url) or "https://api.openai.com/v1"


def _auto_model_cache_key(provider: str, base_url: str, api_key: str) -> tuple[str, str, str]:
    return (provider, _normalize_base_url(base_url), _api_key_fingerprint(api_key))


def _default_model(provider: str) -> str:
    return DEFAULT_GEMINI_MODEL if provider == "gemini" else DEFAULT_OPENAI_MODEL


def list_gemini_models(api_key: str, timeout: int = 15) -> list[str]:
    """GET /v1beta/models → generateContent 를 지원하는 모델 이름 목록(실패 시 [])."""
    try:
        import requests
        r = requests.get(GEMINI_MODELS_URL, params={"key": api_key}, timeout=timeout)
        if getattr(r, "status_code", 0) != 200:
            return []
        data = r.json()
    except Exception:
        return []
    if not isinstance(data, dict):
        return []
    out: list[str] = []
    for m in data.get("models") or []:
        if not isinstance(m, dict):
            continue
        methods = m.get("supportedGenerationMethods") or []
        if "generateContent" not in methods:
            continue
        name = str(m.get("name") or "")
        if name.startswith("models/"):
            name = name[len("models/"):]
        name = name.strip()
        if name and name not in out:
            out.append(name)
    return out


_GEMINI_NON_CHAT_TOKENS = ("embedding", "-tts", "native-audio", "-audio", "imagen", "veo")


def _gemini_version(name: str) -> float:
    m = re.search(r"gemini-(\d+(?:\.\d+)?)", name.lower())
    return float(m.group(1)) if m else 0.0


def pick_gemini_model(models: list[str]) -> str:
    """flash-lite → flash → 그 외 gemini 순, 같은 등급에서는 최신 버전을 고른다."""
    cands = [str(m).strip() for m in models if str(m).strip()]
    gem = [m for m in cands if "gemini" in m.lower()
           and not any(tok in m.lower() for tok in _GEMINI_NON_CHAT_TOKENS)]
    if not gem:
        gem = cands
    if not gem:
        return ""

    def rank(name: str):
        low = name.lower()
        if "flash-lite" in low:
            tier = 0
        elif "flash" in low:
            tier = 1
        else:
            tier = 2
        unstable = 1 if ("preview" in low or "-exp" in low or "experimental" in low) else 0
        return (tier, -_gemini_version(low), unstable, low)

    return sorted(gem, key=rank)[0]


_OPENAI_NON_CHAT_TOKENS = ("embed", "whisper", "tts", "dall-e", "moderation", "audio", "image", "rerank")


def list_openai_models(api_key: str, base_url: str = "", timeout: int = 15) -> list[str]:
    """GET {base}/models → 모델 id 목록(실패 시 []). OpenAI 호환·로컬 Ollama 공용."""
    try:
        import requests
        url = _openai_base(base_url) + "/models"
        r = requests.get(url, headers={"Authorization": f"Bearer {api_key}"}, timeout=timeout)
        if getattr(r, "status_code", 0) != 200:
            return []
        data = r.json()
    except Exception:
        return []
    out: list[str] = []
    if isinstance(data, dict):
        for item in data.get("data") or []:
            if isinstance(item, dict):
                mid = item.get("id") or item.get("name")
                if mid:
                    mid = str(mid)
                    if mid not in out:
                        out.append(mid)
        for item in data.get("models") or []:
            if isinstance(item, dict):
                mid = item.get("id") or item.get("name") or item.get("model")
                if mid:
                    mid = str(mid)
                    if mid not in out:
                        out.append(mid)
            elif isinstance(item, str) and item not in out:
                out.append(item)
    return out


def pick_openai_model(models: list[str]) -> str:
    """gpt-4o-mini → gpt-4 → gpt- → 목록 첫 모델 순으로 고른다."""
    cands = [str(m).strip() for m in models if str(m).strip()]
    chat = [m for m in cands if not any(tok in m.lower() for tok in _OPENAI_NON_CHAT_TOKENS)]
    if not chat:
        chat = cands
    if not chat:
        return ""

    def rank(item):
        i, name = item
        low = name.lower()
        if low == "gpt-4o-mini":
            tier = 0
        elif low.startswith("gpt-4o-mini"):
            tier = 1
        elif "gpt-4" in low:
            tier = 2
        elif low.startswith("gpt-"):
            tier = 3
        else:
            tier = 4
        return (tier, i)

    return min(enumerate(chat), key=rank)[1]


def _resolve_auto_model(provider: str, api_key: str, base_url: str = "",
                        timeout: int = 15, exclude: str = "") -> str:
    """기본 모델이 404 일 때 /models 목록에서 대체 모델을 고른다(없으면 '')."""
    if provider == "gemini":
        models = list_gemini_models(api_key, timeout=timeout)
        return pick_gemini_model([m for m in models if m != exclude])
    models = list_openai_models(api_key, base_url=base_url, timeout=timeout)
    return pick_openai_model([m for m in models if m != exclude])


def parse_json(text: str) -> dict:
    """코드펜스·군더더기가 섞여도 JSON 객체만 뽑아낸다."""
    t = (text or "").strip()
    if t.startswith("```"):
        t = t.split("```")[1]
        t = t[4:] if t.lower().startswith("json") else t
    start, end = t.find("{"), t.rfind("}")
    if start < 0 or end < 0:
        raise LLMError("응답에서 JSON 을 찾지 못했습니다")
    return json.loads(t[start:end + 1])


def _generate_text(provider: str, api_key: str, model: str, base_url: str,
                   prompt: str, timeout: int) -> str:
    """한 번의 생성 요청. 비-200 은 _HTTPStatusError(상태 코드 포함)로 올린다."""
    import requests

    if provider == "gemini":
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        body = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0.2,
                "responseMimeType": "application/json",
                "maxOutputTokens": 4096,
            },
        }
        r = requests.post(url, params={"key": api_key}, json=body, timeout=timeout)
        if r.status_code != 200:
            raise _HTTPStatusError(f"Gemini HTTP {r.status_code}: {r.text[:200]}", r.status_code)
        data = r.json()
        text = ""
        for cand in data.get("candidates", []):
            for part in cand.get("content", {}).get("parts", []):
                text += part.get("text", "")
        return text

    base = _openai_base(base_url) + "/chat/completions"
    body = {
        "model": model,
        "temperature": 0.2,
        "response_format": {"type": "json_object"},
        "messages": [{"role": "user", "content": prompt}],
    }
    r = requests.post(base, json=body, timeout=timeout,
                      headers={"Authorization": f"Bearer {api_key}"})
    if r.status_code != 200:
        raise _HTTPStatusError(f"OpenAI 호환 HTTP {r.status_code}: {r.text[:200]}", r.status_code)
    return r.json()["choices"][0]["message"]["content"]


def call_json(prompt: str, provider: str = "gemini", api_key: str = "",
              model: str = "", base_url: str = "", timeout: int = 60,
              use_cache: bool = True) -> tuple[dict, dict]:
    """(응답 dict, 메타). provider: gemini | openai

    model 을 비워 두면 기본 모델을 쓰고, 그 모델이 HTTP 404(폐기·미지원)면
    /models 목록에서 쓸 수 있는 모델을 자동 선택해 한 번 더 시도한다.
    """
    provider = (provider or "gemini").lower()
    if not api_key:
        raise LLMError("API 키가 없습니다")
    model = (model or "").strip()
    explicit = bool(model)
    auto_key = _auto_model_cache_key(provider, base_url, api_key)
    if not explicit:
        model = AUTO_MODEL_CACHE.get(auto_key) or _default_model(provider)

    def _cached_result(m: str):
        if not use_cache:
            return None
        p = _cache_path(prompt, f"{provider}:{m}")
        if p.exists():
            return json.loads(p.read_text(encoding="utf-8")), {
                "cached": True, "model": m, "provider": provider}
        return None

    hit = _cached_result(model)
    if hit is not None:
        return hit

    meta = {"cached": False, "model": model, "provider": provider, "prompt_version": PROMPT_VERSION}
    try:
        try:
            text = _generate_text(provider, api_key, model, base_url, prompt, timeout)
        except _HTTPStatusError as exc:
            if explicit or exc.status != 404:
                raise LLMError(str(exc)) from exc
            resolved = _resolve_auto_model(provider, api_key, base_url, timeout, exclude=model)
            if not resolved:
                raise LLMError(str(exc)) from exc
            AUTO_MODEL_CACHE[auto_key] = resolved
            model = resolved
            meta["model"] = model
            hit = _cached_result(model)
            if hit is not None:
                return hit
            text = _generate_text(provider, api_key, model, base_url, prompt, timeout)
        out = parse_json(text)
    except LLMError:
        raise
    except Exception as exc:
        raise LLMError(f"{type(exc).__name__}: {exc}") from exc

    if use_cache:
        _cache_path(prompt, f"{provider}:{model}").write_text(
            json.dumps(out, ensure_ascii=False), encoding="utf-8")
    return out, meta


def _http_error_message(r) -> str:
    """HTTP 오류 응답 JSON 에서 error.message 를 꺼낸다(없으면 '')."""
    try:
        data = r.json()
    except Exception:
        return ""
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict):
            return str(err.get("message") or "")
        if isinstance(err, str):
            return err
        if data.get("message"):
            return str(data.get("message"))
    return ""


def test_connection(provider: str, api_key: str, model: str = "",
                    base_url: str = "", timeout: int = 15,
                    lang: str = "ja") -> dict:
    """경량 연결 테스트 — 작은 요청 1회로 키·모델·엔드포인트를 확인한다.

    예외를 던지지 않고 항상 {"ok", "provider", "model", "message"} 를 돌려준다.
    api_key 는 호출부에서 이미 해결한 값(사이드바 입력 또는 key_from_env)을 넘긴다.
    model 이 비어 있고 기본 모델이 404 면 /models 에서 대체 모델을 자동 선택한다.
    """
    provider = (provider or "none").strip().lower()
    ja = lang != "ko"
    model = (model or "").strip()
    api_key = (api_key or "").strip()
    if provider in ("", "none"):
        return {"ok": False, "provider": "none", "model": model,
                "message": "プロバイダーを選択してください" if ja else "제공자를 선택해 주세요"}
    if not api_key:
        return {"ok": False, "provider": provider, "model": model,
                "message": "APIキーが入力されていません" if ja else "API 키가 입력되지 않았습니다"}
    if provider not in ("gemini", "openai"):
        return {"ok": False, "provider": provider, "model": model,
                "message": (f"不明なプロバイダーです: {provider}" if ja
                            else f"알 수 없는 제공자입니다: {provider}")}

    explicit = bool(model)
    auto_key = _auto_model_cache_key(provider, base_url, api_key)
    if not model:
        model = AUTO_MODEL_CACHE.get(auto_key) or _default_model(provider)

    try:
        import requests

        def _attempt(m: str) -> str:
            if provider == "gemini":
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent"
                body = {
                    "contents": [{"parts": [{"text": "Reply with OK"}]}],
                    "generationConfig": {"maxOutputTokens": 8, "temperature": 0.0},
                }
                r = requests.post(url, params={"key": api_key}, json=body, timeout=timeout)
                if r.status_code != 200:
                    err = _http_error_message(r) or (r.text or "")[:180]
                    raise _HTTPStatusError(f"Gemini HTTP {r.status_code}: {err}", r.status_code)
                text = ""
                try:
                    data = r.json()
                    for cand in data.get("candidates", []):
                        for part in cand.get("content", {}).get("parts", []):
                            text += part.get("text", "")
                except Exception:
                    text = ""
                return text.strip() or "OK"

            base = _openai_base(base_url) + "/chat/completions"
            body = {
                "model": m,
                "temperature": 0.0,
                "max_tokens": 8,
                "messages": [{"role": "user", "content": "Reply with OK"}],
            }
            r = requests.post(base, json=body, timeout=timeout,
                              headers={"Authorization": f"Bearer {api_key}"})
            if r.status_code != 200:
                err = _http_error_message(r) or (r.text or "")[:180]
                raise _HTTPStatusError(f"OpenAI HTTP {r.status_code}: {err}", r.status_code)
            text = ""
            try:
                text = r.json()["choices"][0]["message"]["content"]
            except Exception:
                text = ""
            return str(text or "").strip() or "OK"

        try:
            message = _attempt(model)
        except _HTTPStatusError as exc:
            if explicit or exc.status != 404:
                return {"ok": False, "provider": provider, "model": model, "message": str(exc)}
            resolved = _resolve_auto_model(provider, api_key, base_url, timeout, exclude=model)
            if not resolved:
                return {"ok": False, "provider": provider, "model": model, "message": str(exc)}
            AUTO_MODEL_CACHE[auto_key] = resolved
            model = resolved
            try:
                message = _attempt(model)
            except _HTTPStatusError as exc2:
                return {"ok": False, "provider": provider, "model": model, "message": str(exc2)}
        return {"ok": True, "provider": provider, "model": model, "message": message}
    except Exception as exc:
        return {"ok": False, "provider": provider, "model": model,
                "message": f"{type(exc).__name__}: {exc}"}


def key_from_env(provider: str) -> str:
    if provider == "gemini":
        return os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or ""
    return os.environ.get("OPENAI_API_KEY") or ""

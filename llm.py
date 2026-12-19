"""LLM 호출 계층 — Gemini(REST) / OpenAI 호환 API. 키가 없으면 예외를 올리고,
상위(engine)가 사전 생성 답변 또는 규칙 기반 답변으로 폴백한다.

원칙
- 응답은 반드시 JSON (response_mime_type / response_format=json_object).
- temperature 0.2 고정, 재현성을 위해 프롬프트 해시로 응답을 캐시한다.
- 키는 코드에 쓰지 않는다. 사이드바 입력 또는 환경변수에서만 받는다.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

BASE = Path(__file__).parent
LLM_CACHE = BASE / "cache" / "llm"
LLM_CACHE.mkdir(parents=True, exist_ok=True)

PROMPT_VERSION = "judge-v2"


class LLMError(RuntimeError):
    pass


def _cache_path(prompt: str, model: str) -> Path:
    h = hashlib.sha256(f"{PROMPT_VERSION}|{model}|{prompt}".encode()).hexdigest()[:16]
    return LLM_CACHE / f"{h}.json"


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


def call_json(prompt: str, provider: str = "gemini", api_key: str = "",
              model: str = "", base_url: str = "", timeout: int = 60,
              use_cache: bool = True) -> tuple[dict, dict]:
    """(응답 dict, 메타). provider: gemini | openai"""
    provider = (provider or "gemini").lower()
    if not api_key:
        raise LLMError("API 키가 없습니다")
    model = model or ("gemini-3.5-flash-lite" if provider == "gemini" else "gpt-4o-mini")
    if use_cache:
        p = _cache_path(prompt, f"{provider}:{model}")
        if p.exists():
            return json.loads(p.read_text(encoding="utf-8")), {"cached": True, "model": model, "provider": provider}

    import requests

    meta = {"cached": False, "model": model, "provider": provider, "prompt_version": PROMPT_VERSION}
    try:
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
                raise LLMError(f"Gemini HTTP {r.status_code}: {r.text[:200]}")
            data = r.json()
            text = ""
            for cand in data.get("candidates", []):
                for part in cand.get("content", {}).get("parts", []):
                    text += part.get("text", "")
            out = parse_json(text)
        else:
            base = (base_url or "https://api.openai.com/v1").rstrip("/")
            if not base.endswith("/chat/completions"):
                base = base + "/chat/completions"
            body = {
                "model": model,
                "temperature": 0.2,
                "response_format": {"type": "json_object"},
                "messages": [{"role": "user", "content": prompt}],
            }
            r = requests.post(base, json=body, timeout=timeout,
                              headers={"Authorization": f"Bearer {api_key}"})
            if r.status_code != 200:
                raise LLMError(f"OpenAI 호환 HTTP {r.status_code}: {r.text[:200]}")
            text = r.json()["choices"][0]["message"]["content"]
            out = parse_json(text)
    except LLMError:
        raise
    except Exception as exc:
        raise LLMError(f"{type(exc).__name__}: {exc}") from exc

    if use_cache:
        _cache_path(prompt, f"{provider}:{model}").write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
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
    if provider == "gemini":
        model = model or "gemini-3.5-flash-lite"
    else:
        model = model or "gpt-4o-mini"
    try:
        import requests

        if provider == "gemini":
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            body = {
                "contents": [{"parts": [{"text": "Reply with OK"}]}],
                "generationConfig": {"maxOutputTokens": 8, "temperature": 0.0},
            }
            r = requests.post(url, params={"key": api_key}, json=body, timeout=timeout)
            if r.status_code != 200:
                err = _http_error_message(r) or (r.text or "")[:180]
                return {"ok": False, "provider": provider, "model": model,
                        "message": f"Gemini HTTP {r.status_code}: {err}"}
            text = ""
            try:
                data = r.json()
                for cand in data.get("candidates", []):
                    for part in cand.get("content", {}).get("parts", []):
                        text += part.get("text", "")
            except Exception:
                text = ""
            return {"ok": True, "provider": provider, "model": model,
                    "message": text.strip() or "OK"}

        base = (base_url or "https://api.openai.com/v1").rstrip("/")
        if not base.endswith("/chat/completions"):
            base = base + "/chat/completions"
        body = {
            "model": model,
            "temperature": 0.0,
            "max_tokens": 8,
            "messages": [{"role": "user", "content": "Reply with OK"}],
        }
        r = requests.post(base, json=body, timeout=timeout,
                          headers={"Authorization": f"Bearer {api_key}"})
        if r.status_code != 200:
            err = _http_error_message(r) or (r.text or "")[:180]
            return {"ok": False, "provider": provider, "model": model,
                    "message": f"OpenAI HTTP {r.status_code}: {err}"}
        text = ""
        try:
            data = r.json()
            text = data["choices"][0]["message"]["content"]
        except Exception:
            text = ""
        return {"ok": True, "provider": provider, "model": model,
                "message": str(text or "").strip() or "OK"}
    except Exception as exc:
        return {"ok": False, "provider": provider, "model": model,
                "message": f"{type(exc).__name__}: {exc}"}


def key_from_env(provider: str) -> str:
    if provider == "gemini":
        return os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or ""
    return os.environ.get("OPENAI_API_KEY") or ""

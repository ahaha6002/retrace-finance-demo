"""Retrace 엔진 — 수집된 근거만으로 판정하고, 기계적으로 검증한다 (UI 없음).

파이프라인 (Grounded-First)
  1 가격 → 2 사실계산·상대분해 → 3 자료검색(EDGAR/GDELT) → 4 근거표 정규화(≤30건)
  → 5 사전 스코어(규칙 등급) → 6 구조화 판정(JSON, temp 0.2, 근거 id 필수)
  → 7 기계 검증(실재 id·구간·수치·URL·출처유형·재현성) → 표시

세 가지 라벨
  근거 사실  : 자료 본문에 적힌 숫자·사실 (그대로 인용 + 원문 링크)
  해석       : AI의 인과 읽기 (LLM 판정·문장)
  미검증 가설: 자료에 뒷받침이 없는 추측 (본문과 분리해 격리)

두 축
  축A 인과 가능성: High / Mid / Low  ← 날짜 근접·1차자료·독립 2매체로 기계적으로 상한을 정한다
  축B 근거 유형  : 공시 / 보도 / 시장데이터
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

import analysis
import llm as llm_mod
import sources
from sources import BASE, EVIDENCE, LogEntry

KST = timezone(timedelta(hours=9))

TYPE_LABEL = {"disclosure": "공시", "news": "보도", "market": "시장데이터"}
TYPE_LABEL_JA = {"disclosure": "開示", "news": "報道", "market": "市場データ"}
TIER_LABEL = {"high": "High", "mid": "Mid", "low": "Low"}
TIER_ORDER = {"low": 0, "mid": 1, "high": 2}
# 라벨 3종의 내부 키(한국어 정규값). 화면 표시만 언어별로 바꾸고, 검증 로직은 이 값을 그대로 쓴다.
LABEL_FACT, LABEL_INTERP, LABEL_HYP = "근거 사실", "해석", "미검증 가설"

# 표시용 번역(내부 키는 바꾸지 않는다)
LABEL_JA = {LABEL_FACT: "根拠事実", LABEL_INTERP: "解釈", LABEL_HYP: "未検証仮説"}
_LABEL_ALIASES = {
    LABEL_FACT: LABEL_FACT, LABEL_INTERP: LABEL_INTERP, LABEL_HYP: LABEL_HYP,
    "根拠事実": LABEL_FACT, "根拠 事実": LABEL_FACT, "根拠の事実": LABEL_FACT,
    "事実": LABEL_FACT, "fact": LABEL_FACT, "evidence_fact": LABEL_FACT,
    "解釈": LABEL_INTERP, "interpretation": LABEL_INTERP,
    "未検証仮説": LABEL_HYP, "未検証の仮説": LABEL_HYP, "hypothesis": LABEL_HYP,
}


def type_label(t: str, lang: str = "ko") -> str:
    """근거 유형(공시/보도/시장데이터)의 표시 라벨."""
    return (TYPE_LABEL_JA if lang == "ja" else TYPE_LABEL).get(t, t)


def label_label(label: str, lang: str = "ko") -> str:
    """라벨 3종(근거 사실/해석/미검증 가설)의 표시 라벨. 내부 키는 그대로 돌려준다."""
    if lang == "ja":
        return LABEL_JA.get(label, label)
    return label


def normalize_label(value) -> str | None:
    """일본어·영어 별칭이 섞여 와도 라벨을 내부 키(한국어 정규값)로 맞춘다."""
    if value is None:
        return None
    return _LABEL_ALIASES.get(str(value).strip())


DISCLOSURE_CONFIRMED = "확인됨"
DISCLOSURE_ABSENT = "해당 기간 공시 없음 (Absence of Proof)"
DISCLOSURE_PENDING = "판정 보류"
DISCLOSURE_LABEL_JA = {
    DISCLOSURE_CONFIRMED: "確認済み",
    DISCLOSURE_ABSENT: "該当期間の開示なし (Absence of Proof)",
    DISCLOSURE_PENDING: "判定保留",
}


def disclosure_label(state: str, lang: str = "ko") -> str:
    """공시 상태(내부 상수값)의 표시 라벨."""
    return DISCLOSURE_LABEL_JA.get(state, state) if lang == "ja" else state


VERDICT_LABEL_JA = {
    "지지": "支持", "부분적으로 지지": "一部支持",
    "지지하지 않음": "支持しない", "판단 근거 부족": "判断材料不足",
}


def verdict_label(verdict: str, lang: str = "ko") -> str:
    return VERDICT_LABEL_JA.get(verdict, verdict) if lang == "ja" else verdict


VERDICT_EMOJI = {"지지": "🟢", "부분적으로 지지": "🟡", "지지하지 않음": "🔴"}

SOURCE_JA = {"로컬계산": "ローカル計算", "사전 수집": "事前収集"}
STATUS_JA = {"ok": "ok", "cache": "キャッシュ", "empty": "0件", "error": "エラー", "skipped": "スキップ"}


def localize_source(source: str, lang: str = "ko") -> str:
    return SOURCE_JA.get(source, source) if lang == "ja" else source


def localize_status(status: str, lang: str = "ko") -> str:
    return STATUS_JA.get(status, status) if lang == "ja" else status


def localize_est(est: str, lang: str = "ko") -> str:
    """β 추정 창 문자열(… (252거래일))의 표시 언어 전환."""
    if lang == "ja" and est:
        return str(est).replace("거래일", "営業日").replace("불가", "不可")
    return est


def ev_field(e: dict, key: str, lang: str = "ko") -> str:
    """근거 항목의 표시 필드. ja 이고 번역 필드(title_ja 등)가 있으면 그쪽을 쓴다."""
    if lang == "ja":
        v = e.get(f"{key}_ja")
        if v:
            return str(v)
    return str(e.get(key, "") or "")


def _day_value(v) -> date | None:
    """날짜 값(ISO 문자열·datetime·date·Timestamp)을 date 로 안전하게 파싱한다."""
    if v is None:
        return None
    s = str(v).strip()[:10]
    try:
        return date.fromisoformat(s)
    except Exception:
        return None


def selection_window(sel) -> tuple[date | None, date | None]:
    """차트 선택 상태(plotly on_select)에서 (시작일, 종료일)을 꺼낸다.

    1) points 가 2점 이상이면 그 x 값들의 최소·최대 날짜를 쓴다.
    2) points 가 없거나 부족하면 selection['box'] 의 x 범위([x0, x1])를 쓴다.
       선 위를 지나지 않고 빈 곳을 가로로 드래그해도 기간을 잡을 수 있다.
    x0·x1 은 ISO 문자열·날짜 문자열·datetime 모두 str(x)[:10] 으로 잘라 파싱한다.
    """
    if not sel:
        return None, None
    try:
        selection = sel.get("selection") if hasattr(sel, "get") else sel["selection"]
    except Exception:
        return None, None
    if not selection:
        return None, None

    def pair(values) -> tuple[date | None, date | None]:
        days = sorted(d for d in (_day_value(v) for v in values) if d is not None)
        if len(days) >= 2 and days[0] < days[-1]:
            return days[0], days[-1]
        return None, None

    try:
        points = list(selection.get("points") or [])
    except Exception:
        points = []
    if len(points) >= 2:
        xs = []
        for p in points:
            try:
                xs.append(p.get("x") if hasattr(p, "get") else p["x"])
            except Exception:
                continue
        d0, d1 = pair(xs)
        if d0 and d1:
            return d0, d1

    try:
        boxes = selection.get("box") or []
    except Exception:
        boxes = []
    if isinstance(boxes, dict):
        boxes = [boxes]
    for bx in boxes:
        try:
            xr = bx.get("x") if hasattr(bx, "get") else None
            if xr is None and hasattr(bx, "get"):
                rng = bx.get("range")
                if isinstance(rng, dict):
                    xr = rng.get("x")
                if xr is None and (bx.get("x0") is not None or bx.get("x1") is not None):
                    xr = [bx.get("x0"), bx.get("x1")]
        except Exception:
            xr = None
        if xr is None:
            continue
        if not isinstance(xr, (list, tuple)):
            xr = [xr]
        d0, d1 = pair(list(xr))
        if d0 and d1:
            return d0, d1
    return None, None

# 업종 프록시: yfinance 의 sector 명 → 셀렉트 섹터 ETF
SECTOR_ETF = {
    "Technology": "XLK", "Information Technology": "XLK",
    "Consumer Cyclical": "XLY", "Consumer Discretionary": "XLY",
    "Consumer Defensive": "XLP", "Consumer Staples": "XLP",
    "Financial Services": "XLF", "Financials": "XLF",
    "Healthcare": "XLV", "Health Care": "XLV",
    "Energy": "XLE", "Industrials": "XLI", "Basic Materials": "XLB",
    "Materials": "XLB", "Communication Services": "XLC",
    "Utilities": "XLU", "Real Estate": "XLRE",
}
TICKER_SECTOR_ETF = {
    "NVDA": "SOXX", "AMD": "SOXX", "AVGO": "SOXX", "INTC": "SOXX", "TSM": "SOXX",
    "MU": "SOXX", "QCOM": "SOXX", "ASML": "SOXX", "ARM": "SOXX", "AMAT": "SOXX",
    "TSLA": "XLY", "AMZN": "XLY", "HD": "XLY", "MCD": "XLY", "NKE": "XLY",
    "AAPL": "XLK", "MSFT": "XLK", "ORCL": "XLK", "CRM": "XLK", "ADBE": "XLK",
    "GOOGL": "XLC", "GOOG": "XLC", "META": "XLC", "NFLX": "XLC", "DIS": "XLC",
    "JPM": "XLF", "BAC": "XLF", "GS": "XLF", "V": "XLF", "MA": "XLF",
    "XOM": "XLE", "CVX": "XLE", "LLY": "XLV", "UNH": "XLV", "PFE": "XLV",
    "WMT": "XLP", "PG": "XLP", "KO": "XLP", "PEP": "XLP", "CAT": "XLI",
    "BA": "XLI", "GE": "XLI", "LIN": "XLB", "NEE": "XLU", "AMT": "XLRE",
}

CATEGORY_KO = {
    "earnings": "실적", "macro": "금리·매크로", "regulation": "규제",
    "competition": "경쟁·신제품", "product": "제품", "sector": "업종 동조",
    "market": "시장 전체", "other": "기타",
}
CATEGORY_JA = {
    "earnings": "決算", "macro": "金利・マクロ", "regulation": "規制",
    "competition": "競合・新製品", "product": "製品", "sector": "業種連動",
    "market": "市場全体", "other": "その他",
}


def category_label(cat: str, lang: str = "ko") -> str:
    table = CATEGORY_JA if lang == "ja" else CATEGORY_KO
    return table.get(cat, cat)


# 한국어·일본어 키워드 사전. 라틴 문자 키는 _has_key 가 단어 경계로 찾는다.
CATEGORY_KEYS = {
    "earnings": ["실적", "실적발표", "어닝", "분기", "매출", "영업이익", "가이던스", "earnings",
                 "results", "quarterly", "revenue", "guidance", "eps", "決算", "業績",
                 "四半期", "決算発表", "営業利益", "純利益", "売上", "利益", "ガイダンス"],
    "macro": ["금리", "cpi", "fomc", "연준", "인플레", "물가", "고용", "관세", "환율", "interest",
              "inflation", "federal reserve", "the fed", "rate", "rates", "yield", "tariff", "jobs",
              "金利", "インフレ", "利上げ", "利下げ", "物価", "雇用", "関税", "為替", "FRB",
              "連邦準備", "利回り", "米国債"],
    "regulation": ["규제", "수출", "제재", "반독점", "법안", "regulation", "export control",
                   "antitrust", "ban", "restriction", "規制", "制裁", "輸出規制", "輸出管理",
                   "独占禁止", "法案"],
    "competition": ["경쟁", "경쟁사", "중국", "신모델", "deepseek", "competitor", "rival",
                    "china", "openai", "競合", "中国", "ライバル", "競争", "新モデル", "ai",
                    "ディープシーク"],
    "product": ["신제품", "출시", "제품", "발표회", "launch", "product", "unveil", "製品",
                "新製品", "発売", "発表会", "ローンチ"],
    "sector": ["업종", "반도체", "동조", "동반", "sector", "chip", "semiconductor", "業種",
               "半導体", "連動", "同調", "業界", "セクター"],
    "market": ["시장", "지수", "나스닥", "s&p", "다우", "전체", "market", "index", "nasdaq",
               "dow", "市場", "指数", "ナスダック", "ダウ", "平均株価"],
}

# 데모용 프리셋(사전 수집 근거 + 사전 생성 답변). 캐시가 이 역할을 한다.
PRESETS = {
    "NVDA_2025-01": {
        "ticker": "NVDA", "start": "2025-01-13", "end": "2025-02-07",
        "market": "^IXIC", "sector": "SOXX", "label": "NVIDIA · AI·반도체 동반 급락",
        "label_ja": "NVIDIA · AI・半導体の連動急落",
    },
    "TSLA_2024-10": {
        "ticker": "TSLA", "start": "2024-10-18", "end": "2024-10-28",
        "market": "^IXIC", "sector": "XLY", "label": "Tesla · 3분기 실적 다음 날 급등",
        "label_ja": "Tesla · 第3四半期決算の翌日に急騰",
    },
}

ABSTAIN_MARKET_SHARE = 0.8   # 시장 요인 80% 이상 → 개별 재료 탐색 불필요
ABSTAIN_MAX_OFFSET = 10      # 근거가 모두 ±10일 밖이면 보류
MAX_EVIDENCE = 30


# ================================================================ 근거
def preset_path(case_id: str) -> Path | None:
    for p in EVIDENCE.glob("*.json"):
        try:
            if json.loads(p.read_text(encoding="utf-8")).get("case_id") == case_id:
                return p
        except Exception:
            continue
    return None


def load_preset(case_id: str) -> dict | None:
    p = preset_path(case_id)
    return json.loads(p.read_text(encoding="utf-8")) if p else None


def preset_for(ticker: str, start: str, end: str) -> dict | None:
    for cid in PRESETS:
        c = load_preset(cid)
        if c and c["ticker"] == ticker and c["window"] == [start, end]:
            return c
    return None


def _has_key(text: str, key: str) -> bool:
    """라틴 문자 키는 단어 경계로, 한글·한자는 부분 문자열로 찾는다.
    (예: 'rate' 가 'corporate' 안에서 걸리는 오탐을 막는다)"""
    k = key.lower()
    if re.fullmatch(r"[a-z0-9&.\- ]+", k):
        return re.search(rf"(?<![a-z0-9]){re.escape(k)}(?![a-z0-9])", text) is not None
    return k in text


def classify(e: dict) -> set[str]:
    """근거 1건의 주제 분류(키워드 사전). 가설 대조와 Q&A 범위 판정에 쓴다."""
    text = " ".join(str(e.get(k, "")) for k in ("title", "snippet", "publisher")).lower()
    text += " " + " ".join(e.get("items") or [])
    cats = set()
    for cat, keys in CATEGORY_KEYS.items():
        if any(_has_key(text, k) for k in keys):
            cats.add(cat)
    if e.get("type") == "market":
        cats.add("market")
    if "2.02" in (e.get("items") or []):
        cats.add("earnings")
    if "8.01" in (e.get("items") or []):
        cats.add("regulation")
    return cats or {"other"}


def market_item(stats: dict, decomp: dict, ticker: str, bench: str, sector: str | None) -> dict:
    """최대 변동일 시장 내부 사실 — 계산값이므로 링크가 없다(링크 없음도 표시한다).

    snippet(한국어)은 검증 코퍼스로 쓰고, 일본어 표시용 snippet_ja 를 함께 만든다(숫자는 동일).
    """
    day = (decomp or {}).get("day") or {}

    def parts(lang: str) -> list[str]:
        ja = lang == "ja"
        ps = [f"{stats['big_day']} {ticker} {stats['big_ret']:+.2f}%"]
        if "bench_big_ret" in stats:
            ps.append(f"{bench} {stats['bench_big_ret']:+.2f}%")
        if "sector_big_ret" in stats and sector:
            ps.append((f"業種プロキシ {sector} " if ja else f"업종 프록시 {sector} ")
                      + f"{stats['sector_big_ret']:+.2f}%")
        if stats.get("big_vol_ratio"):
            ps.append((f"出来高は20日平均の {stats['big_vol_ratio']}倍" if ja
                       else f"거래량 20일 평균의 {stats['big_vol_ratio']}배"))
        if day:
            ps.append((f"分解: 市場 {day['mkt']:+.1f}pt / 業種 {day['sec']:+.1f}pt / 企業固有 {day['specific']:+.1f}pt"
                       if ja else
                       f"분해: 시장 {day['mkt']:+.1f}pt / 업종 {day['sec']:+.1f}pt / 기업고유 {day['specific']:+.1f}pt"))
            share = (decomp or {}).get("day_share") or {}
            if share:
                ps.append((f"全体への寄与比率: 市場 {share['mkt']*100:.0f}%, 業種 {share['sec']*100:.0f}%, "
                           f"企業固有 {share['specific']*100:.0f}%" if ja else
                           f"전체 기여 비중: 시장 {share['mkt']*100:.0f}%, 업종 {share['sec']*100:.0f}%, "
                           f"기업고유 {share['specific']*100:.0f}%"))
        return ps

    return {
        "id": "M1", "date": stats["big_day"], "type": "market",
        "publisher": "Yahoo Finance 일별 종가(계산)",
        "publisher_ja": "Yahoo Finance 日次終値（計算）",
        "title": f"최대 변동일 ({stats['big_day']}) 시장 내부 (종목·업종·지수·거래량·상대분해)",
        "title_ja": f"最大変動日 ({stats['big_day']}) の市場内部（銘柄・業種・指数・出来高・相対分解）",
        "snippet": "; ".join(parts("ko")) + ".",
        "snippet_ja": "; ".join(parts("ja")) + ".",
        "url": "", "origin": "local",
        "categories": {"market", "sector"},
    }


def _norm_title(t: str) -> str:
    return re.sub(r"[^a-z0-9가-힣ぁ-んァ-ン一-龥]", "", (t or "").lower())[:60]


def normalize_evidence(raw_items: list[dict], prefix: str, origin: str) -> list[dict]:
    out = []
    for i, e in enumerate(raw_items, 1):
        item = dict(e)
        item.setdefault("id", f"{prefix}{i}")
        item["origin"] = origin
        item["categories"] = classify(item)
        item.setdefault("url", "")
        out.append(item)
    return out


def disclosure_items(events: list[dict], origin: str) -> list[dict]:
    items = []
    for i, ev in enumerate(events, 1):
        text = ev.get("text") or ""
        snippet = text[:400] if text else (
            f"filingDate={ev['date']} form={ev['form']} items={','.join(ev['items']) or '없음'} "
            f"accession={ev['accession']}"
        )
        snippet_ja = text[:400] if text else (
            f"filingDate={ev['date']} form={ev['form']} items={','.join(ev['items']) or 'なし'} "
            f"accession={ev['accession']}"
        )
        items.append({
            "id": f"D{i}", "date": ev["date"], "type": "disclosure",
            "publisher": f"SEC EDGAR (Form {ev['form']})",
            "title": ev["title"], "title_ja": ev.get("title_ja", ""),
            "snippet": snippet, "snippet_ja": snippet_ja, "url": ev["url"],
            "items": ev["items"], "form": ev["form"],
            "categories": set(),
            "origin": origin,
        })
    for it in items:
        it["categories"] = classify(it)
    return items


def news_items(articles: list[dict], origin: str, start: str, end: str) -> list[dict]:
    items, seen = [], set()
    for a in articles:
        d = a.get("date", "")
        if not d or not (start <= d <= end):
            continue
        key = (a.get("url") or "") or _norm_title(a.get("title", ""))
        if key in seen:
            continue
        seen.add(key)
        items.append({
            "id": "", "date": d, "type": "news",
            "publisher": a.get("domain", ""),
            "title": (a.get("title") or "").strip(),
            "snippet": f"{(a.get('title') or '').strip()} — {a.get('domain','')} "
                       f"(GDELT 수집 {a.get('seen','')})",
            "snippet_ja": f"{(a.get('title') or '').strip()} — {a.get('domain','')} "
                          f"(GDELT 収集 {a.get('seen','')})",
            "url": a.get("url", ""), "origin": origin, "categories": set(),
        })
    items.sort(key=lambda x: x["date"])
    for i, it in enumerate(items, 1):
        it["id"] = f"N{i}"
        it["categories"] = classify(it)
    return items


def _dedupe(items: list[dict]) -> list[dict]:
    out, urls, titles = [], set(), set()
    for e in items:
        u = (e.get("url") or "").strip()
        t = _norm_title(e.get("title", ""))
        if (u and u in urls) or (t and t in titles):
            continue
        if u:
            urls.add(u)
        if t:
            titles.add(t)
        out.append(e)
    return out


def _within(e: dict, start: str, end: str) -> bool:
    return bool(e.get("date")) and start <= e["date"] <= end


# ================================================================ 등급(축A) 규칙
def rules_tier(e: dict, items: list[dict], focus_day: str) -> str:
    """기계적 상한. High = 변동일과 날짜가 일치하는 1차자료 또는 독립 2매체 보도."""
    if not e.get("date"):
        return "low"
    off = abs((pd.Timestamp(e["date"]) - pd.Timestamp(focus_day)).days)
    if e["type"] == "disclosure":
        if off <= 1:
            return "high"
        if off <= 3:
            return "mid"
        return "low"
    if e["type"] == "news":
        if off == 0:
            pubs = {x.get("publisher", "") for x in items
                    if x["type"] == "news" and x.get("date") == focus_day and x.get("publisher")}
            return "high" if len(pubs) >= 2 else "mid"
        return "mid" if off <= 3 else "low"
    return "mid"  # market


def tier_of_ids(ids: list[str], items: list[dict], focus_day: str) -> str:
    by = {e["id"]: e for e in items}
    tiers = [rules_tier(by[i], items, focus_day) for i in ids if i in by]
    if not tiers:
        return "low"
    return max(tiers, key=lambda t: TIER_ORDER[t])


def dominant_type(ids: list[str], items: list[dict]) -> str:
    by = {e["id"]: e for e in items}
    types = [by[i]["type"] for i in ids if i in by]
    if not types:
        return "news"
    # 공시 > 보도 > 시장데이터 순으로 대표 유형을 정한다
    for t in ("disclosure", "news", "market"):
        if t in types:
            return t
    return types[0]


# ================================================================ 분석 조립
@dataclass
class Analysis:
    ticker: str
    company: str
    start: str
    end: str
    focus_day: str
    market_ticker: str
    sector_ticker: str | None
    stats: dict
    betas: dict
    decomp: dict
    pins: list
    items: list
    logs: list
    disclosure_state: str
    disclosure_note: str
    abstain: dict | None
    preset: dict | None
    prices: pd.DataFrame = field(repr=False)
    market: pd.DataFrame = field(repr=False)
    sector: pd.DataFrame | None = field(default=None, repr=False)
    mkt_share: float = 0.0
    disclosure_note_ja: str = ""

    def by_id(self) -> dict[str, dict]:
        return {e["id"]: e for e in self.items}

    def evidence_for_llm(self) -> list[dict]:
        return self.items

    def as_manifest(self) -> dict:
        return {
            "ticker": self.ticker, "company": self.company,
            "window": [self.start, self.end], "focus_day": self.focus_day,
            "beta_window": (self.decomp or {}).get("est_window"),
            "market": self.market_ticker, "sector": self.sector_ticker,
            "n_evidence": len(self.items),
            "evidence_ids": [e["id"] for e in self.items],
            "disclosure_state": self.disclosure_state,
            "fetched_at": sources.now_iso(),
        }


def resolve_company(ticker: str, allow_network: bool) -> tuple[str, str | None]:
    """(회사명, 업종). yfinance info 는 느리므로 캐시한다."""
    path = sources.CACHE / f"meta_{ticker.replace('^','IDX_')}.json"
    if path.exists():
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
            return d.get("name") or ticker, d.get("sector")
        except Exception:
            pass
    if allow_network:
        try:
            import yfinance as yf

            info = yf.Ticker(ticker).info or {}
            name = info.get("longName") or info.get("shortName") or ticker
            sector = info.get("sector")
            path.write_text(json.dumps({"name": name, "sector": sector}), encoding="utf-8")
            return name, sector
        except Exception:
            pass
    return ticker, None


def build_analysis(ticker: str, start: str, end: str, market: str = "^IXIC",
                   sector: str | None = None, allow_network: bool = False,
                   use_preset: bool = True) -> Analysis:
    ticker = ticker.upper().strip()
    logs: list[LogEntry] = []
    preset = preset_for(ticker, start, end) if use_preset else None
    if preset:
        market = preset.get("benchmark") or market
        sector = preset.get("sector_proxy") or sector or TICKER_SECTOR_ETF.get(ticker)

    # 1) 가격 ------------------------------------------------------------
    prices = sources.load_prices(ticker, allow_network)
    span = (prices.index[0].strftime("%Y-%m-%d"), prices.index[-1].strftime("%Y-%m-%d"))
    logs.append(LogEntry(source="yfinance", query=f"{ticker} 일별 OHLCV", status="ok",
                         n=len(prices), note=f"가격 캐시 {span[0]}~{span[1]}",
                         query_ja=f"{ticker} 日次OHLCV", note_ja=f"価格キャッシュ {span[0]}~{span[1]}"))
    end = min(end, span[1])
    start = max(start, span[0])
    if start >= end:
        raise ValueError(f"{ticker}: 구간이 데이터 범위를 벗어났습니다 ({span[0]}~{span[1]})")

    mkt_df = sources.load_prices(market, allow_network)
    logs.append(LogEntry(source="yfinance", query=f"{market} 일별 종가", status="ok",
                         n=len(mkt_df), note="지수 프록시",
                         query_ja=f"{market} 日次終値", note_ja="指数プロキシ"))
    sec_df = None
    if sector:
        try:
            sec_df = sources.load_prices(sector, allow_network)
            logs.append(LogEntry(source="yfinance", query=f"{sector} 일별 종가", status="ok",
                                 n=len(sec_df), note="업종 프록시 ETF",
                                 query_ja=f"{sector} 日次終値", note_ja="業種プロキシETF"))
        except Exception as exc:
            bad_sector = sector
            sec_df = None
            sector = None   # 데이터를 못 읽었으면 업종 없음으로 두고(자동 선택 재시도 가능) 일관되게 처리한다
            logs.append(LogEntry(source="yfinance", query=f"{bad_sector} 일별 종가", status="error",
                                 note=f"업종 프록시 없음: {type(exc).__name__}",
                                 query_ja=f"{bad_sector} 日次終値",
                                 note_ja=f"業種プロキシなし: {type(exc).__name__}"))

    # 2) 사실·분해 -------------------------------------------------------
    stats = analysis.window_stats(prices, mkt_df, sec_df, start, end)
    if not stats:
        raise ValueError("거래일이 2일 미만입니다. 구간을 넓혀 주세요.")
    focus_day = preset.get("focus_day") if preset and preset.get("focus_day") in prices.index.strftime("%Y-%m-%d") else stats["big_day"]
    if focus_day not in set(prices.index.strftime("%Y-%m-%d")):
        focus_day = stats["big_day"]
    betas = analysis.estimate_betas(prices, mkt_df, sec_df, asof=stats["start"])
    decomp = analysis.decompose(prices, mkt_df, sec_df, betas, start, end)
    if decomp and decomp.get("day", {}).get("date"):
        focus_day = decomp["day"]["date"]
    pins = analysis.event_pins(prices, start, end)
    logs.append(LogEntry(source="로컬계산", query=f"구간 사실·β·상대분해 ({start}~{end})",
                         status="ok", n=stats["n_days"],
                         note=f"β 추정 {decomp.get('est_window','불가')}",
                         query_ja=f"期間の事実・β・相対分解 ({start}~{end})",
                         note_ja=f"β推定 {localize_est(decomp.get('est_window','불가'), 'ja')}"))

    # 3~4) 근거 수집 -----------------------------------------------------
    company, yf_sector = (preset["company"], None) if preset else resolve_company(ticker, allow_network)
    if sector is None and not preset:
        guess = TICKER_SECTOR_ETF.get(ticker) or SECTOR_ETF.get((yf_sector or "").strip())
        if guess and guess != market:
            try:
                sec_df = sources.load_prices(guess, allow_network)
                sector = guess
                # 업종 ETF를 뒤늦게 붙였으면 구간 사실(업종 등락률)부터 다시 계산한다
                stats = analysis.window_stats(prices, mkt_df, sec_df, start, end) or stats
                betas = analysis.estimate_betas(prices, mkt_df, sec_df, asof=stats["start"])
                decomp = analysis.decompose(prices, mkt_df, sec_df, betas, start, end)
                if decomp.get("day", {}).get("date"):
                    focus_day = decomp["day"]["date"]
                for lg in logs:
                    if lg.source == "로컬계산":
                        lg.note = f"β 추정 {decomp.get('est_window','불가')}"
                        lg.note_ja = f"β推定 {localize_est(decomp.get('est_window','불가'), 'ja')}"
                logs.append(LogEntry(source="yfinance", query=f"{guess} 일별 종가", status="ok",
                                     n=len(sec_df), note=f"업종 프록시 자동 선택 ({yf_sector or ticker})",
                                     query_ja=f"{guess} 日次終値",
                                     note_ja=f"業種プロキシを自動選択 ({yf_sector or ticker})"))
            except Exception:
                sec_df = None
                sector = None

    items: list[dict] = []
    # (a) 사전 수집 근거(프리셋) — id 를 고정해 사전 생성 답변이 그대로 검증되게 한다
    if preset:
        base = [e for e in preset["evidence"]]
        items += normalize_evidence(base, "E", "preset")
        logs.append(LogEntry(source="사전 수집", query=f"{preset['case_id']} 근거 {len(base)}건",
                             status="cache", n=len(base),
                             note="GDELT/EDGAR 로 수집해 검수한 근거(캐시)",
                             query_ja=f"{preset['case_id']} 根拠 {len(base)}件",
                             note_ja="GDELT/EDGARで収集し検収した根拠（キャッシュ）"))

    # (b) 공시: EDGAR 라이브(또는 캐시)
    cik = sources.ticker_to_cik(ticker, allow_network)
    disclosure_state, disclosure_note = DISCLOSURE_PENDING, "CIK 미확인 — EDGAR 조회 불가"
    disclosure_note_ja = "CIK 未確認 — EDGAR照会不可"
    if cik is None:
        logs.append(LogEntry(source="SEC EDGAR", query=f"CIK 조회 ({ticker})", status="error",
                             note="company_tickers.json 에서 티커를 찾지 못함(미국 상장 아님 또는 캐시 없음)",
                             query_ja=f"CIK照会 ({ticker})",
                             note_ja="company_tickers.json でティッカーが見つからない（米国上場でない、またはキャッシュなし）"))
    else:
        events, log = sources.edgar_events(cik, start, end, allow_network)
        logs.append(log)
        live_disc = disclosure_items(events, "live" if log.status == "ok" else "cache")
        items += live_disc
        n_disc = len([e for e in _dedupe(items) if e["type"] == "disclosure"])
        if n_disc:
            disclosure_state = DISCLOSURE_CONFIRMED
            disclosure_note = f"구간 내 공시 {n_disc}건 (EDGAR CIK {cik})"
            disclosure_note_ja = f"期間内の開示 {n_disc}件 (EDGAR CIK {cik})"
        elif log.status in ("ok", "cache", "empty"):
            disclosure_state = DISCLOSURE_ABSENT
            disclosure_note = (f"EDGAR CIK {cik} · filingDate {start}~{end} · 주요 공시 0건 "
                               f"(8-K/10-Q/10-K 등만 집계)")
            disclosure_note_ja = (f"EDGAR CIK {cik} · filingDate {start}~{end} · 主要開示 0件 "
                                  f"（8-K/10-Q/10-K 等のみ集計）")
        else:
            disclosure_state = DISCLOSURE_PENDING
            disclosure_note = f"EDGAR 조회 실패({log.note}) — 없음이라고 단정하지 않음"
            disclosure_note_ja = (f"EDGAR照会失敗（{log.note_ja or log.note}） — "
                                  f"ないとは断定しません")
    if cik is None and any(e["type"] == "disclosure" for e in items):
        disclosure_state = DISCLOSURE_CONFIRMED
        disclosure_note = ("사전 수집 근거(EDGAR)에 구간 내 공시가 있습니다 — "
                           "CIK 자동 조회는 실패해 라이브 재확인은 못 했습니다")
        disclosure_note_ja = ("事前収集の根拠（EDGAR）に期間内の開示があります — "
                              "CIKの自動照会は失敗し、ライブでの再確認はできていません")

    # (c) 보도: GDELT 라이브(또는 캐시)
    short = re.sub(r"\b(Inc\.?|Corp\.?|Corporation|Co\.?|Ltd\.?|plc|Holdings?)\b", "",
                   company, flags=re.I).strip(" ,.")
    query = f'"{short or ticker}" sourcelang:english'
    arts, glog = sources.gdelt_articles(query, start, end, allow_network)
    logs.append(glog)
    items += news_items(arts, "live" if glog.status == "ok" else "cache", start, end)

    items = _dedupe([e for e in items if _within(e, start, end)])
    # 정렬: 공시 먼저, 그다음 변동일 근접 순
    items.sort(key=lambda e: (0 if e["type"] == "disclosure" else 1,
                              abs((pd.Timestamp(e["date"]) - pd.Timestamp(focus_day)).days)))
    items = items[:MAX_EVIDENCE - 1]
    # id 재부여(프리셋 id 는 유지)
    counter = {"disclosure": 0, "news": 0}
    for e in items:
        if e["origin"] == "preset" and e["id"].startswith(("E", "T")):
            continue
        counter[e["type"]] = counter.get(e["type"], 0) + 1
        e["id"] = ("D" if e["type"] == "disclosure" else "N") + str(counter[e["type"]])
    items.append(market_item(stats, decomp, ticker, market, sector or ""))

    # 5) 사전 스코어 = 규칙 등급
    for e in items:
        e["rule_tier"] = rules_tier(e, items, focus_day)

    market_share = 0.0
    if decomp.get("day"):
        tot = sum(abs(decomp["day"][k]) for k in ("mkt", "sec", "specific")) or 1.0
        market_share = abs(decomp["day"]["mkt"]) / tot
    abstain = decide_abstain(items, stats, decomp, focus_day, market_share)

    return Analysis(
        ticker=ticker, company=company, start=stats["start"], end=stats["end"],
        focus_day=focus_day, market_ticker=market, sector_ticker=sector,
        stats=stats, betas=betas, decomp=decomp, pins=pins, items=items, logs=logs,
        disclosure_state=disclosure_state, disclosure_note=disclosure_note,
        abstain=abstain, preset=preset, prices=prices, market=mkt_df, sector=sec_df,
        mkt_share=market_share, disclosure_note_ja=disclosure_note_ja,
    )


def decide_abstain(items: list[dict], stats: dict, decomp: dict, focus_day: str,
                   market_share: float) -> dict | None:
    """설명을 만들지 않는 조건. 침묵도 정답으로 설계한다."""
    disc = [e for e in items if e["type"] == "disclosure"]
    news = [e for e in items if e["type"] == "news"]
    offsets = [abs((pd.Timestamp(e["date"]) - pd.Timestamp(focus_day)).days)
               for e in items if e["type"] != "market"]
    big_day = stats.get("big_day") or focus_day
    if market_share >= ABSTAIN_MARKET_SHARE:
        return {"kind": "market_explains", "share": round(market_share, 3),
                "text": (f"최대 변동일 ({big_day}) 변동의 {market_share * 100:.0f}%가 시장 요인으로 설명됩니다. "
                         f"개별 재료를 찾을 필요가 낮은 구간입니다."),
                "text_ja": (f"最大変動日 ({big_day}) の変動のうち {market_share * 100:.0f}% が市場要因で説明されます。 "
                            f"個別材料を探す必要が低い期間です。")}
    if not disc and len(news) < 2:
        return {"kind": "abstain", "share": round(market_share, 3),
                "text": ("1차 공시 0건, 보도 2건 미만 — 근거 부족으로 판정을 보류합니다. "
                         "억지로 원인을 만들지 않습니다."),
                "text_ja": ("一次開示 0件、報道 2件未満 — 根拠不足のため判定を保留します。 "
                            "無理に原因を作りません。")}
    if offsets and min(offsets) > ABSTAIN_MAX_OFFSET:
        return {"kind": "abstain", "share": round(market_share, 3),
                "text": (f"수집된 근거가 모두 최대 변동일 ({focus_day})에서 ±{ABSTAIN_MAX_OFFSET}일 밖입니다. "
                         "이 구간은 판정을 보류합니다."),
                "text_ja": (f"収集した根拠がすべて最大変動日 ({focus_day}) から ±{ABSTAIN_MAX_OFFSET}日 外です。 "
                            "この期間は判定を保留します。")}
    return None


# ================================================================ 프롬프트
PROMPT_V2 = """너는 주가 변동 요인을 정리하는 리서처다. 아래 규칙을 반드시 지켜라.

1. [근거]에 있는 항목만 사용한다. 근거에 없는 사실·수치·사건·링크를 쓰지 마라.
2. 각 주장에는 evidence_ids 로 근거 id 를 붙인다. 근거가 없으면 주장하지 말고
   unverified_hypotheses 에 넣어라.
3. tier 는 인과 가능성(high=직접 촉매, mid=간접·업종 동조, low=시장·정책 배경)이다.
   근거 유형(공시/보도/시장데이터)은 tier 에 섞지 말고, 인용한 근거의 type 으로만 드러내라.
4. label 은 문장마다 하나: "근거 사실"(자료 본문에 있는 숫자·사실) /
   "해석"(인과의 읽기) / "미검증 가설"(자료에 뒷받침 없음).
   label 이 "근거 사실"이면 그 문장의 모든 숫자가 인용한 근거의 snippet 에 그대로 있어야 한다.
5. 날짜는 [분석 구간] 안의 것만 쓴다. 구간 밖 사건을 원인으로 쓰지 마라.
6. 확실하지 않으면 caveat 에 적는다. 모르면 "없음"이라고 쓴다. 추측으로 채우지 마라.
7. 매수·매도 추천, 목표주가, 예측은 쓰지 않는다.
8. 각 카드에는 link_reason 을 1~2문장으로 쓴다 — 인용한 근거가 어떤 경로·논리로 그날의 값 움직임과
   관련될 수 있는지(예: '공시 내용 → 실적 기대 변화 → 주가 반영'). 근거에 없는 사실·수치·날짜·
   인과를 단정하지 말고, '가능성이 있다' 수준의 경로 설명만 쓴다. 경로를 지지하는 근거가 없으면
   빈 문자열로 둔다.

[출력 언어] 한국어 (ko) — claim·caveat·link_reason·unverified_hypotheses·abstain_reason 을 한국어로 쓰고,
label 은 위 4번의 내부값(한국어)을 그대로 쓴다.

[분석 구간] {start} ~ {end}  최대 변동일 ({focus_day})
[종목] {company} ({ticker})   [시장] {market}   [업종 프록시] {sector}
[가격·분해 사실] {stats}
[상대분해] {decomp}
[공시 확인 상태] {disclosure_state} — {disclosure_note}
[근거]
{evidence}

아래 JSON 만 출력:
{{"high":[{{"claim":"","evidence_ids":[],"label":"해석","caveat":null,"confidence":0.0,"link_reason":""}}],
 "mid":[], "low":[],
 "unverified_hypotheses":[""],
 "abstain_reason": null}}
"""

PROMPT_V2_JA = """あなたは株価変動の要因を整理するリサーチャーだ。次のルールを必ず守れ。

1. [根拠] にある項目だけを使う。根拠にない事実・数値・出来事・リンクを書くな。
2. 各主張には evidence_ids で根拠IDを付ける。根拠がないなら主張せず
   unverified_hypotheses に入れろ。
3. tier は因果の可能性（high=直接の触媒、mid=間接・業種連動、low=市場・政策の背景）だ。
   根拠の種類（開示/報道/市場データ）は tier に混ぜず、引用した根拠の type だけで示せ。
4. label は文ごとに1つ。値は必ず次の内部値のいずれかをそのまま使え（翻訳するな）:
   "근거 사실"（資料本文の数値・事実）/ "해석"（因果の読み）/ "미검증 가설"（資料の裏づけなし）。
   label が "근거 사실" なら、その文の数値はすべて引用した根拠の snippet にそのままあること。
5. 日付は [分析期間] の中のものだけを使い、YYYY-MM-DD 形式で書く。期間外の出来事を原因にするな。
6. 確かでなければ caveat に書く。わからなければ「なし」と書く。推測で埋めるな。
7. 売買の推奨、目標株価、予測は書くな。
8. 各カードには link_reason を1〜2文で書け — 引用した根拠がどの経路・論理でその日の値動きと
   関連し得るか（例：「開示内容 → 業績期待の変化 → 株価への反映」）。根拠にない事実・数値・日付・
   因果を断定せず、「可能性がある」水準の経路説明だけを書け。経路を支える根拠がなければ
   空文字列にしろ。

[出力言語] 日本語 (ja) — claim·caveat·link_reason·unverified_hypotheses·abstain_reason は自然な日本語で書く。
label だけは上記 4 番の内部値（韓国語）をそのまま使う。

[分析期間] {start} ~ {end}  最大変動日 ({focus_day})
[銘柄] {company} ({ticker})   [市場] {market}   [業種プロキシ] {sector}
[価格・分解の事実] {stats}
[相対分解] {decomp}
[開示確認状態] {disclosure_state} — {disclosure_note}
[根拠]
{evidence}

次の JSON だけを出力:
{{"high":[{{"claim":"","evidence_ids":[],"label":"해석","caveat":null,"confidence":0.0,"link_reason":""}}],
 "mid":[], "low":[],
 "unverified_hypotheses":[""],
 "abstain_reason": null}}
"""


def build_prompt(a: Analysis, lang: str = "ko") -> str:
    """판정용 프롬프트. lang='ja' 면 일본어 출력을 지시한다(프롬프트가 달라져 LLM 캐시도 언어별로 분리된다)."""
    ja = lang == "ja"
    ev = "\n".join(
        f"- id={e['id']} | {e['date']} | {e['type']} | {ev_field(e, 'publisher', lang)} | {ev_field(e, 'title', lang)}\n"
        f"  {ev_field(e, 'snippet', lang)[:600]}"
        for e in a.items
    )
    template = PROMPT_V2_JA if ja else PROMPT_V2
    return template.format(
        start=a.start, end=a.end, focus_day=a.focus_day,
        company=a.company, ticker=a.ticker,
        market=a.market_ticker, sector=a.sector_ticker or ("なし" if ja else "없음"),
        stats=json.dumps({k: v for k, v in a.stats.items()}, ensure_ascii=False),
        decomp=json.dumps({k: v for k, v in (a.decomp or {}).items()
                           if k in ("day", "day_share", "window", "beta_mkt", "beta_sec", "est_window")},
                          ensure_ascii=False),
        disclosure_state=disclosure_label(a.disclosure_state, lang),
        disclosure_note=(a.disclosure_note_ja or a.disclosure_note) if ja else a.disclosure_note,
        evidence=ev,
    )


# ================================================================ 규칙 기반 답변(LLM 없이)
def _decomp_link_reason(a: "Analysis", lang: str = "ko") -> str:
    """상대분해(M1) 카드용 관련 포인트 — 가장 큰 몫의 요인이 어떤 경로로 값움직임을 설명하는지."""
    ja = lang == "ja"
    share = (a.decomp or {}).get("day_share") or {}
    if not share:
        return ""
    top = max(("mkt", "sec", "specific"), key=lambda k: share.get(k, 0.0))
    pct = share.get(top, 0.0) * 100
    if top == "specific":
        return (f"市場・業種の共通要因を除いた後に残る企業固有の寄与が全体の {pct:.0f}% で最も大きいです。市場・業種全体の流れよりも、この企業に固有の材料が当日の変動を説明する主な経路だという意味です。"
                if ja else
                f"시장·업종 공통 요인을 빼고 남은 기업고유 몫이 전체의 {pct:.0f}%로 가장 큽니다. 시장·업종 전체의 흐름보다 이 기업에만 작용한 재료가 당일 변동을 설명하는 주 경로라는 뜻입니다.")
    if top == "sec":
        return (f"業種要因の寄与が全体の {pct:.0f}% で最も大きく、同じ業種全体がそろって動いた流れが当日の変動を説明する主な経路です。"
                if ja else
                f"업종 요인 기여가 전체의 {pct:.0f}%로 가장 커서, 업종 전체가 함께 움직인 흐름이 당일 변동을 설명하는 주 경로입니다.")
    return (f"市場要因の寄与が全体の {pct:.0f}% で最も大きく、個別材料よりも市場全体の流れが当日の変動を説明する主な経路です。"
            if ja else
            f"시장 요인 기여가 전체의 {pct:.0f}%로 가장 커서, 개별 재료보다 시장 전체의 흐름이 당일 변동을 설명하는 주 경로입니다.")


def rules_answer(a: Analysis, lang: str = "ko") -> dict:
    """LLM 없이, 근거만으로 카드를 만든다. 문장은 인용 위주(사실)와 해석을 구분."""
    ja = lang == "ja"
    items = a.items
    focus = a.focus_day
    answer = {"high": [], "mid": [], "low": [], "unverified_hypotheses": [],
              "abstain_reason": None}
    disc = [e for e in items if e["type"] == "disclosure"]
    news = [e for e in items if e["type"] == "news"]
    mkt = [e for e in items if e["type"] == "market"]
    used: set[str] = set()

    for e in disc:
        off = abs((pd.Timestamp(e["date"]) - pd.Timestamp(focus)).days)
        tier = rules_tier(e, items, focus)
        answer[tier].append({
            "claim": ((f"{e['date']} 開示: " if ja else f"{e['date']} 공시: ") + ev_field(e, "title", lang)),
            "evidence_ids": [e["id"]], "label": LABEL_FACT,
            "caveat": (((f"変動日と{off}日の差 — 時期の一致は断定しません。" if ja
                         else f"변동일과 {off}일 차이 — 시점 일치 여부는 단정하지 않습니다."))
                       if off else None),
            "confidence": 0.8 if off <= 1 else 0.5,
            "link_reason": (
                "開示された事実が業績・見通し・規制などの企業ファンダメンタルズ指標を変え、その再評価が株価に反映される経路です。変動日との日付の差が要確認ポイントです。"
                if ja else
                "공시된 사실이 실적·전망·규제 같은 기업 펀더멘털 지표를 바꾸고, 그 재평가가 주가에 반영되는 경로입니다. 변동일과의 날짜 차이가 핵심 점검 포인트입니다."),
        })
        used.add(e["id"])

    same_day = [e for e in news if e["date"] == focus]
    if same_day:
        ids = [e["id"] for e in same_day][:4]
        head = (f"変動日の報道 {len(same_day)}件: " if ja else f"변동일 보도 {len(same_day)}건: ")
        answer[rules_tier(same_day[0], items, focus)].append({
            "claim": head + " / ".join(
                f"{e.get('publisher','')} — {ev_field(e, 'title', lang)}" for e in same_day[:3]),
            "evidence_ids": ids, "label": LABEL_FACT, "caveat": None, "confidence": 0.6,
            "link_reason": (
                "変動日当日の報道が出来事を市場に伝え、投資家がその内容を価格に反映する経路です。複数媒体が同じ日に同じ出来事を扱ったかが信頼度の要です。"
                if ja else
                "변동일 당일 보도가 해당 사건을 시장에 전달하고, 투자자들이 그 내용을 가격에 반영하는 경로입니다. 여러 매체가 같은 날 같은 사건을 다뤘는지가 신뢰도의 핵심입니다."),
        })
        used.update(ids)
    near = [e for e in news if e["date"] != focus
            and abs((pd.Timestamp(e["date"]) - pd.Timestamp(focus)).days) <= 3]
    if near:
        ids = [e["id"] for e in near][:3]
        head = ("変動日±3日の報道: " if ja else "변동일 ±3일 보도: ")
        answer["mid"].append({
            "claim": head + " / ".join(f"{e['date']} {ev_field(e, 'title', lang)}" for e in near[:3]),
            "evidence_ids": ids, "label": LABEL_FACT, "caveat": None, "confidence": 0.45,
            "link_reason": (
                "変動日近くの報道が出来事の背景・前兆として働き、変動日当日の売買判断につながった可能性のある経路です。"
                if ja else
                "변동일과 가까운 날의 보도가 사건의 배경이나 전조로 작용해, 변동일 당일의 매매 판단으로 이어졌을 수 있는 경로입니다."),
        })
        used.update(ids)

    if mkt and a.decomp.get("day"):
        d = a.decomp["day"]
        share = a.decomp.get("day_share", {})
        bd = d.get("date", a.focus_day)
        if ja:
            claim = (f"最大変動日 ({bd}) の変動 {d['total']:+.2f}% を相対分解すると、市場 {d['mkt']:+.1f}pt"
                     f"（{share.get('mkt',0)*100:.0f}%）、業種 {d['sec']:+.1f}pt"
                     f"（{share.get('sec',0)*100:.0f}%）、企業固有 {d['specific']:+.1f}pt"
                     f"（{share.get('specific',0)*100:.0f}%）です。")
        else:
            claim = (f"최대 변동일 ({bd}) 변동 {d['total']:+.2f}%를 상대분해하면 시장 {d['mkt']:+.1f}pt"
                     f"({share.get('mkt',0)*100:.0f}%), 업종 {d['sec']:+.1f}pt"
                     f"({share.get('sec',0)*100:.0f}%), 기업고유 {d['specific']:+.1f}pt"
                     f"({share.get('specific',0)*100:.0f}%)입니다.")
        answer["low"].append({
            "claim": claim,
            "evidence_ids": ["M1"], "label": LABEL_FACT,
            "caveat": None, "confidence": 0.7,
            "link_reason": _decomp_link_reason(a, lang),
        })
        used.add("M1")

    unused_disc = [e for e in disc if e["id"] not in used]
    _ = unused_disc
    if a.abstain:
        answer["abstain_reason"] = (a.abstain.get("text_ja") or a.abstain["text"]) if ja else a.abstain["text"]
    if not any(answer[t] for t in ("high", "mid", "low")):
        answer["unverified_hypotheses"].append(
            "この期間で原因を裏づける資料は見つかりませんでした（資料なし）。" if ja else
            "이 구간에서 원인을 뒷받침하는 자료를 찾지 못했습니다(자료 없음).")
    return answer


# ================================================================ 검증
_DATE_PATTERNS = [
    re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)"),
    re.compile(r"(\d{4})년\s*(\d{1,2})월\s*(\d{1,2})일"),
    re.compile(r"(?<![\d/])(\d{1,2})/(\d{1,2})(?![\d/])"),
    re.compile(r"(\d{1,2})월\s*(\d{1,2})일"),
    re.compile(r"(\d{1,2})\s*월\s*(\d{1,2})\s*일"),
    # 일본어 표기: 2025年1月27日 / 1月27日
    re.compile(r"(\d{4})年\s*(\d{1,2})月\s*(\d{1,2})日"),
    re.compile(r"(\d{1,2})月\s*(\d{1,2})日"),
]
_NUM_RE = re.compile(r"[-+]?\d[\d,]*\.?\d*")
# "2주 전" 처럼 시간·개수를 세는 작은 정수는 수치 대조에서 제외한다(파생 표현). 일본어 단위도 동일.
_COUNTER_UNITS = "주일년월개명곳건시간회배분초" + "週日年ヶ月倍件回社株個"


def _dates_in(text: str, default_year: int) -> list[str]:
    out = []
    for pat in _DATE_PATTERNS:
        for m in pat.finditer(text):
            g = m.groups()
            try:
                if len(g) == 3:
                    d = f"{int(g[0]):04d}-{int(g[1]):02d}-{int(g[2]):02d}"
                else:
                    d = f"{default_year:04d}-{int(g[0]):02d}-{int(g[1]):02d}"
            except Exception:
                continue
            if d not in out:
                out.append(d)
    return out


def _date_candidates(text: str, default_year: int) -> list[tuple[str, bool]]:
    """(YYYY-MM-DD, 연도가 명시됐는지). 연도 없는 표현은 default_year 기준으로 해석한다."""
    out: list[tuple[str, bool]] = []
    for pat in _DATE_PATTERNS:
        for m in pat.finditer(text):
            g = m.groups()
            try:
                if len(g) == 3:
                    d = f"{int(g[0]):04d}-{int(g[1]):02d}-{int(g[2]):02d}"
                    has_year = True
                else:
                    d = f"{default_year:04d}-{int(g[0]):02d}-{int(g[1]):02d}"
                    has_year = False
            except Exception:
                continue
            out.append((d, has_year))
    return out


def _strip_dates(text: str) -> str:
    for pat in _DATE_PATTERNS:
        text = pat.sub(" ", text)
    return text


def _expand_units(text: str) -> str:
    """'3만5,100' 같은 한국어·일본어 단위 표현을 숫자로 펼친다(수치 대조용)."""
    def _compound(m, unit: float) -> str:
        base = float(m.group(1)) * unit
        rest = m.group(2)
        return f"{base + (float(rest.replace(',', '')) if rest else 0):.0f}"

    text = re.sub(r"(\d+(?:\.\d+)?)\s*만\s*(\d[\d,]*)?", lambda m: _compound(m, 10000), text)
    text = re.sub(r"(\d+(?:\.\d+)?)\s*억\s*(\d[\d,]*)?", lambda m: _compound(m, 100000000), text)
    # 일본어: 万 / 億 (예: 3万5,100ドル / 27億ドル)
    text = re.sub(r"(\d+(?:\.\d+)?)\s*万\s*(\d[\d,]*)?", lambda m: _compound(m, 10000), text)
    return re.sub(r"(\d+(?:\.\d+)?)\s*億\s*(\d[\d,]*)?", lambda m: _compound(m, 100000000), text)


def _num_values(text: str) -> list[float]:
    """본문에서 수치를 뽑아 float 목록으로. B/M/K/T 접미사는 배수로 펼친다."""
    stripped = _strip_dates(_expand_units(text))
    mult = {"B": 1e9, "M": 1e6, "K": 1e3, "T": 1e12}
    out: list[float] = []
    for m in _NUM_RE.finditer(stripped):
        raw = m.group(0).replace(",", "").strip(".")
        if raw in ("", "-", "+"):
            continue
        try:
            v = float(raw)
        except ValueError:
            continue
        out.append(abs(v))
        nxt = stripped[m.end():m.end() + 1]
        if nxt in mult:
            out.append(abs(v) * mult[nxt])
    return out


def _numbers(text: str) -> list[str]:
    out = []
    stripped = _strip_dates(_expand_units(text))
    for m in _NUM_RE.finditer(stripped):
        raw = m.group(0).replace(",", "").strip(".")
        if raw in ("", "-", "+"):
            continue
        nxt = stripped[m.end():m.end() + 1]
        if nxt in _COUNTER_UNITS:
            try:
                if float(raw).is_integer() and abs(float(raw)) < 10:
                    continue
            except ValueError:
                pass
        out.append(raw)
    return out


def _num_supported(num: str, corpus: str) -> bool:
    """수치 대조. 반올림·부호·단위(억/만/B) 차이를 흡수한다."""
    try:
        v = abs(float(num))
    except ValueError:
        return True
    digits = num.replace(".", "").replace("-", "").replace("+", "")
    for cv in _num_values(corpus):
        if abs(cv - v) <= max(0.05, v * 0.005):
            return True
        if abs(cv * 10 - v) <= max(0.05, v * 0.005) or abs(cv / 10 - v) <= max(0.05, v * 0.005):
            return True
    corpus_digits = {str(int(x)) if x.is_integer() else str(x) for x in _num_values(corpus)}
    corpus_digits |= {str(x).replace(".", "") for x in _num_values(corpus)}
    if digits in corpus_digits:
        return True
    return False


def check_numbers(claim: str, corpus: str) -> list[str]:
    return [n for n in _numbers(claim) if not _num_supported(n, corpus)]


def check_dates(claim: str, start: str, end: str, default_year: int) -> tuple[list[str], list[str]]:
    """(hard 위반, 구간 인접 경고).

    연도가 없는 날짜(예: '1月3日')는 default_year 뿐 아니라 다음 해로도 해석해 본다.
    기간이 해를 넘길 때(예: 2024-12-20 ~ 2025-01-10) '1월 3일'이 기간 안으로 들어오기 때문이다.
    """
    hard, near = [], []
    seen: set[str] = set()
    for d0, has_year in _date_candidates(claim, default_year):
        cands = [d0]
        if not has_year:
            y = int(d0[:4])
            cands = [d0, f"{y + 1:04d}{d0[4:]}"]
        if any(start <= d <= end for d in cands):
            continue
        best = None
        for d in cands:
            off_start = (pd.Timestamp(start) - pd.Timestamp(d)).days
            off_end = (pd.Timestamp(d) - pd.Timestamp(end)).days
            gap = max(off_start, off_end)
            if best is None or gap < best[1]:
                best = (d, gap)
        d, gap = best
        if d in seen:
            continue
        seen.add(d)
        if gap <= 7:
            near.append(d)
        else:
            hard.append(d)
    return hard, near


def check_type_confusion(claim: str, ids: list[str], by: dict[str, dict],
                         lang: str = "ko") -> str | None:
    types = {by[i]["type"] for i in ids if i in by}
    disclosure_words = ("공시", "8-K", "10-Q", "10-K", "EDGAR", "8K", "開示")
    news_words = ("보도", "기사", "언론", "뉴스", "報道", "記事", "ニュース")
    if any(w in claim for w in disclosure_words) and "disclosure" not in types:
        return ("出所種別の混同の疑い: 引用した根拠に開示がないのに開示と表現" if lang == "ja"
                else "출처 유형 혼동 의심: 인용 근거에 공시가 없는데 공시라고 표현")
    if any(w in claim for w in news_words) and types == {"disclosure"}:
        return ("出所種別の混同の疑い: 引用した根拠が開示なのに報道と表現" if lang == "ja"
                else "출처 유형 혼동 의심: 인용 근거가 공시인데 보도라고 표현")
    return None


def validate_answer(answer: dict, a: Analysis, url_check: dict[str, str] | None = None,
                    lang: str = "ko") -> dict:
    """6종 기계 검증. 반환값은 화면이 그대로 그린다.

    lang 은 검증 결과 문장(거부 사유·경고)의 표시 언어만 바꿀 뿐, 판정 기준과 내부 키는 같다.
    """
    ja = lang == "ja"
    by = a.by_id()
    valid = set(by)
    start, end = a.start, a.end
    year = int(start[:4])
    kept = {"high": [], "mid": [], "low": []}
    rejected, warnings = [], []
    extra_hyps: list[str] = []
    output_hyps: list[str] = []
    hyp_note = ("（根拠 {ids} を引用したがラベルが未検証仮説）" if ja
                else " (근거 {ids} 를 인용했지만 라벨이 미검증 가설)")

    for tier in ("high", "mid", "low"):
        for item in answer.get(tier, []) or []:
            claim = str(item.get("claim", "")).strip()
            ids = [str(i) for i in (item.get("evidence_ids") or [])]
            rec = {"tier": tier, "claim": claim}

            # (1) 실재 id
            bad = [i for i in ids if i not in valid]
            if bad or not ids:
                if ja:
                    reason = "実在しない根拠ID" if bad else "根拠IDなし"
                else:
                    reason = "실재하지 않는 근거 id" if bad else "근거 id 없음"
                rejected.append({**rec, "reason": reason, "bad_ids": bad})
                continue
            # (2) 구간 밖 날짜
            hard, near = check_dates(claim, start, end, year)
            if hard:
                rejected.append({**rec, "reason": (f"期間外の日付を引用 {hard}" if ja
                                                    else f"구간 밖 날짜 인용 {hard}")})
                continue
            corpus = " ".join(f"{by[i].get('title','')} {by[i].get('snippet','')}" for i in ids)
            warn = []
            if near:
                warn.append(f"期間に近い日付 {near}" if ja else f"구간 인접 날짜 {near}")
            # (3) 수치 대조
            missing = check_numbers(claim, corpus)
            # label 은 내부 키(한국어 정규값)로 맞춘다. 일본어 별칭도 받아 준다.
            label = normalize_label(item.get("label")) or LABEL_INTERP
            if missing:
                warn.append((f"根拠本文にない数値 {missing[:4]}" if ja
                             else f"근거 본문에 없는 수치 {missing[:4]}"))
                if label == LABEL_FACT:
                    label = LABEL_INTERP
                    warn.append("'根拠事実' → '解釈' に格下げ" if ja
                                else "'근거 사실' → '해석' 으로 하향")
            if label not in (LABEL_FACT, LABEL_INTERP, LABEL_HYP):
                label = LABEL_INTERP
            if label == LABEL_HYP:
                extra_hyps.append(f"{claim}" + hyp_note.format(ids=",".join(ids)))
                output_hyps.append(f"{claim}" + hyp_note.format(ids=",".join(ids)))
                continue
            # (5) 출처 유형 혼동
            conf = check_type_confusion(claim, ids, by, lang=lang)
            if conf:
                warn.append(conf)
            # (4) URL 실재(선택)
            if url_check:
                dead = [i for i in ids if by[i].get("url") and url_check.get(by[i]["url"]) == "missing"]
                if dead:
                    warn.append(f"リンク 404 {dead}" if ja else f"링크 404 {dead}")
                blocked = [i for i in ids if url_check.get(by[i].get("url", "")) == "blocked"]
                if blocked and not dead:
                    warn.append((f"リンク確認不可（ブロック/拒否） {blocked}" if ja
                                 else f"リンク 확인 불가(차단/거부) {blocked}"))

            # (6) 관련 포인트(link_reason) — claim 과 같은 규칙을 조용히 적용한다.
            #     구간 밖 날짜·근거 본문에 없는 수치는 표시하지 않는다(카드 자체는 버리지 않음).
            lr_raw = str(item.get("link_reason") or "").strip()
            lr_out = None
            if lr_raw:
                lr_hard, _lr_near = check_dates(lr_raw, start, end, year)
                calc = by.get("M1")
                lr_corpus = corpus + (" " + f"{calc.get('title','')} {calc.get('snippet','')}" if calc else "")
                lr_missing = check_numbers(lr_raw, lr_corpus)
                if lr_hard:
                    warn.append((f"関連ポイントに期間外の日付 {lr_hard} → 表示省略" if ja
                                 else f"관련 포인트에 구간 밖 날짜 {lr_hard} → 표시 생략"))
                elif lr_missing:
                    warn.append((f"関連ポイントに根拠本文にない数値 {lr_missing[:4]} → 表示省略" if ja
                                 else f"관련 포인트에 근거 본문에 없는 수치 {lr_missing[:4]} → 표시 생략"))
                else:
                    lr_out = lr_raw
                    lr_conf = check_type_confusion(lr_raw, ids, by, lang=lang)
                    if lr_conf:
                        warn.append(lr_conf)

            rule = tier_of_ids(ids, a.items, a.focus_day)
            final = tier if TIER_ORDER[tier] <= TIER_ORDER[rule] else rule
            if final != tier:
                warn.append((f"ルール上限を適用: {TIER_LABEL[tier]} → {TIER_LABEL[final]}" if ja
                             else f"규칙 상한 적용: {TIER_LABEL[tier]} → {TIER_LABEL[final]}"))
            out = {
                "claim": claim, "evidence_ids": ids, "label": label,
                "caveat": item.get("caveat"), "confidence": item.get("confidence"),
                "link_reason": lr_out,
                "tier": final, "llm_tier": tier, "rule_tier": rule,
                "type": dominant_type(ids, a.items), "warnings": warn,
            }
            kept[final].append(out)
            warnings += [f"{ids[0]}: {w}" for w in warn]

    hyps = ([str(h).strip() for h in (answer.get("unverified_hypotheses") or []) if str(h).strip()]
            + output_hyps)
    cited = {i for t in ("high", "mid", "low") for it in kept[t] for i in it["evidence_ids"]}
    return {
        "answer": {**kept, "unverified_hypotheses": hyps},
        "rejected": rejected,
        "warnings": warnings,
        "n_evidence": len(a.items), "n_cited": len(cited),
        "n_rejected": len(rejected), "n_warnings": len(warnings),
        "ok": not rejected,
        "abstain_reason": answer.get("abstain_reason"),
        "label_counts": {
            LABEL_FACT: sum(1 for t in ("high", "mid", "low") for it in kept[t] if it["label"] == LABEL_FACT),
            LABEL_INTERP: sum(1 for t in ("high", "mid", "low") for it in kept[t] if it["label"] == LABEL_INTERP),
            LABEL_HYP: len(hyps),
        },
    }


def url_health(items: list[dict], timeout: int = 6) -> dict[str, str]:
    """링크 상태 확인 → ok / blocked / missing / error. 404·410 만 '없는 링크'로 본다."""
    import requests

    out: dict[str, str] = {}
    for e in items:
        u = e.get("url") or ""
        if not u.startswith("http"):
            continue
        try:
            r = requests.head(u, timeout=timeout, allow_redirects=True,
                              headers={"User-Agent": sources.UA})
            if r.status_code >= 400:
                r = requests.get(u, timeout=timeout, allow_redirects=True,
                                 headers={"User-Agent": sources.UA}, stream=True)
            if r.status_code < 400:
                out[u] = "ok"
            elif r.status_code in (401, 403, 405, 429):
                out[u] = "blocked"
            else:
                out[u] = "missing"
        except Exception:
            out[u] = "error"
    return out


def _health_for(a: Analysis, url_check, allow_network: bool) -> dict[str, str] | None:
    """링크 상태: 미리 계산된 dict 가 있으면 그대로, bool 이면 직접 확인, 아니면 생략."""
    if isinstance(url_check, dict):
        return url_check
    if url_check and allow_network:
        try:
            return url_health(a.items)
        except Exception:
            return None
    return None


# ================================================================ 판정 실행
def run_judgement(a: Analysis, provider: str = "gemini", api_key: str = "", model: str = "",
                  base_url: str = "", allow_network: bool = True,
                  prefer_cached: bool = True, url_check: bool = True,
                  lang: str = "ko") -> dict:
    """LLM → (실패 시) 사전 생성 답변 → 규칙 답변. 어느 경우든 같은 검증기를 통과한다.

    lang='ja' 면 프롬프트·사전 생성 답변(answer_cached_ja)·규칙 답변·검증 문장을 일본어로 고른다.
    """
    ja = lang == "ja"
    meta = {"mode": "rules", "model": "", "error": None, "prompt_version": llm_mod.PROMPT_VERSION}
    raw = None

    if api_key:
        try:
            raw, m = llm_mod.call_json(build_prompt(a, lang=lang), provider=provider, api_key=api_key,
                                       model=model, base_url=base_url)
            meta.update(mode="llm", model=m.get("model", model), cached=m.get("cached", False))
        except Exception as exc:
            meta["error"] = f"{type(exc).__name__}: {exc}"
            raw = None

    cached_key = "answer_cached_ja" if ja else "answer_cached"
    if raw is None and prefer_cached and a.preset and a.preset.get(cached_key):
        raw = a.preset[cached_key]
        meta.update(mode="cached", model=("事前生成の回答（デモ）" if ja else "사전 생성 답변(데모)"))
    if raw is None:
        raw = rules_answer(a, lang=lang)
        meta["mode"] = "rules"

    if a.abstain and a.abstain.get("kind") == "abstain":
        raw = {k: ([] if k in ("high", "mid", "low", "unverified_hypotheses") else raw.get(k))
               for k in ("high", "mid", "low", "unverified_hypotheses", "abstain_reason")}
        raw["abstain_reason"] = ((a.abstain.get("text_ja") or a.abstain["text"]) if ja
                                 else a.abstain["text"])

    checked = validate_answer(raw, a, _health_for(a, url_check, allow_network), lang=lang)
    checked["manifest"] = {
        **a.as_manifest(), "mode": meta["mode"], "model": meta["model"],
        "prompt_version": meta["prompt_version"], "error": meta["error"],
        "generated_at": datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S"),
    }
    checked["meta"] = meta
    return checked


# ================================================================ 가설 대조 (규칙)
def hypothesize_categories(text: str) -> set[str]:
    t = (text or "").lower()
    return {cat for cat, keys in CATEGORY_KEYS.items() if any(_has_key(t, k) for k in keys)}


def check_hypothesis(text: str, a: Analysis, lang: str = "ko") -> dict:
    """사용자 가설 vs 수집 근거. 판정은 규칙이 먼저 정한다(LLM은 문장화만).

    규칙: ① 주제가 맞는 근거의 유무·등급 ② 상대분해의 기여(시장/업종) ③ 날짜 근접.
    LLM 이 없어도 같은 결론이 나오고, 결론이 흔들리지 않는다.
    lang='ja' 면 표시 문장(explain·facts·verdict_label)만 일본어로 돌려준다.
    내부 판정값 'verdict'(지지/부분적으로 지지/지지하지 않음/판단 근거 부족)는 언어와 무관하게 그대로다.
    """
    ja = lang == "ja"
    text = (text or "").strip()
    if not text:
        v = "판단 근거 부족"
        return {"verdict": v, "verdict_label": verdict_label(v, lang),
                "categories": [], "category_labels": [], "support": [], "counter": [],
                "facts": ["仮説が空です。" if ja else "가설이 비어 있습니다."],
                "explain": ("検証する仮説を入力してください。" if ja
                            else "검증할 가설을 적어 주세요."),
                "support_items": [], "counter_items": []}
    cats = hypothesize_categories(text)
    by = a.by_id()
    share = (a.decomp or {}).get("day_share", {})
    day = (a.decomp or {}).get("day") or {}

    strong: list[str] = []
    partial: list[str] = []
    counter: list[str] = []
    facts: list[str] = []

    def add(bucket: list[str], eid: str) -> None:
        if eid not in bucket:
            bucket.append(eid)

    # ① 주제가 맞는 근거 (시장·업종 가설은 상대분해가 판단하고, 자료는 기업 고유 주제에만 붙인다)
    topic_cats = cats - {"market", "sector"}
    matched = [e for e in a.items if e["type"] != "market" and (topic_cats & e["categories"])]
    matched.sort(key=lambda e: (-TIER_ORDER[e["rule_tier"]],
                                abs((pd.Timestamp(e["date"]) - pd.Timestamp(a.focus_day)).days)))
    for e in matched[:4]:
        (strong if e["rule_tier"] == "high" else partial).append(e["id"])
        facts.append(f"{e['date']} {type_label(e['type'], lang)} — {ev_field(e, 'title', lang)}")
    company_specific = bool(cats & {"earnings", "regulation", "competition", "product", "other"})
    if company_specific and not matched:
        facts.append("仮説のテーマに合う根拠をこの期間で見つけられませんでした。" if ja
                     else "가설의 주제와 맞는 근거를 이 구간에서 찾지 못했습니다.")

    # ② 상대분해가 주는 지지/반증
    has_decomp = bool(share and day)
    mkt = share.get("mkt", 0.0)
    sec = share.get("sec", 0.0)
    if "market" in cats:
        if not has_decomp:
            facts.append(("仮説のテーマは市場全体ですが、β推定のデータが不足して相対分解を計算できないため、数字で確認できません。" if ja
                          else "가설의 주제는 시장 전체지만, β 추정 데이터가 부족해 상대분해를 계산할 수 없어 숫자로 확인하지 못했습니다."))
        elif mkt >= 0.5:
            add(strong, "M1")
            facts.append((f"市場要因の寄与 {day.get('mkt', 0):+.1f}pt（全体の {mkt * 100:.0f}%）— 市場仮説と方向が一致します。" if ja
                          else f"시장 요인 기여 {day.get('mkt', 0):+.1f}pt (전체의 {mkt * 100:.0f}%) — 시장 가설과 방향이 맞습니다."))
        elif mkt >= 0.3:
            add(partial, "M1")
            facts.append((f"市場要因の寄与 {day.get('mkt', 0):+.1f}pt（全体の {mkt * 100:.0f}%）— 一部しか説明できません。" if ja
                          else f"시장 요인 기여 {day.get('mkt', 0):+.1f}pt (전체의 {mkt * 100:.0f}%) — 일부만 설명됩니다."))
        else:
            add(counter, "M1")
            facts.append((f"反証: 市場要因の寄与は {day.get('mkt', 0):+.1f}pt で、全体の {mkt * 100:.0f}% にすぎません。" if ja
                          else f"반증: 시장 요인 기여는 {day.get('mkt', 0):+.1f}pt 로 전체의 {mkt * 100:.0f}%뿐입니다."))
    if "sector" in cats:
        sec_ret = a.stats.get("sector_big_ret")
        has_sector = bool((a.decomp or {}).get("sector")) and sec_ret is not None
        if not has_decomp:
            facts.append(("仮説のテーマは業種ですが、β推定のデータが不足して相対分解を計算できないため、数字で確認できません。" if ja
                          else "가설의 주제는 업종이지만, β 추정 데이터가 부족해 상대분해를 계산할 수 없어 숫자로 확인하지 못했습니다."))
        elif not has_sector:
            facts.append(("業種プロキシのデータがないため、業種連動の仮説は数字で確認できません。" if ja
                          else "업종 프록시 데이터가 없어 업종 동조 가설을 숫자로 확인하지 못했습니다."))
        elif sec >= 0.3:
            add(strong, "M1")
            facts.append((f"業種要因の寄与 {day.get('sec', 0):+.1f}pt（全体の {sec * 100:.0f}%）— 業種連動が確認されます。" if ja
                          else f"업종 요인 기여 {day.get('sec', 0):+.1f}pt (전체의 {sec * 100:.0f}%) — 업종 동조가 확인됩니다."))
        elif abs(sec_ret) >= 2:
            add(partial, "M1")
            if ja:
                facts.append(f"最大変動日 ({day.get('date', a.focus_day)}) に業種プロキシ {a.sector_ticker} も {sec_ret:+.2f}% 動きました。ただし業種要因の寄与は "
                             f"{day.get('sec', 0):+.1f}pt（全体の {sec * 100:.0f}%）で、銘柄の変動をすべて説明するには至りません。")
            else:
                facts.append(f"최대 변동일 ({day.get('date', a.focus_day)})에 업종 프록시 {a.sector_ticker}도 {sec_ret:+.2f}% 움직였습니다. 다만 업종 요인 기여는 "
                             f"{day.get('sec', 0):+.1f}pt(전체의 {sec * 100:.0f}%)로, 종목 변동을 다 설명하지는 못합니다.")
            add(counter, "M1")
        else:
            add(counter, "M1")
            facts.append("反証: 業種もほとんど動いていません。" if ja
                         else "반증: 업종도 거의 움직이지 않았습니다.")
    if company_specific and has_decomp and mkt >= 0.6:
        add(counter, "M1")
        bd = day.get("date", a.focus_day)
        facts.append((f"反証: 最大変動日 ({bd}) の変動の {mkt * 100:.0f}% が市場要因です。企業固有の材料だけでは説明しにくいです。" if ja
                      else f"반증: 최대 변동일 ({bd}) 변동의 {mkt * 100:.0f}%가 시장 요인입니다. 기업 고유 재료만으로 설명하기 어렵습니다."))

    if not cats:
        verdict = "판단 근거 부족"
        explain = ("仮説の中に検証できる主張（決算・金利・規制・競合・業種・市場など）が見つかりませんでした。 "
                   "何をなぜそう見たかを一文で書けば、根拠と照合します。" if ja else
                   "가설에서 검증 가능한 주장(실적·금리·규제·경쟁·업종·시장 등)을 찾지 못했습니다. "
                   "무엇을 왜 그렇게 봤는지 한 문장으로 적으면 근거와 대조합니다.")
    elif counter and not (strong or partial):
        verdict = "지지하지 않음"
        explain = ("収集した事実が仮説とは逆の方向を示しています（下の反証を参照）。" if ja
                   else "수집된 사실이 가설과 반대 방향을 가리킵니다(아래 반증 참조).")
    elif strong and counter:
        verdict = "부분적으로 지지"
        explain = ("仮説を裏づける根拠と反対の事実が併存しています。結論は反証側も合わせて読む必要があります。" if ja
                   else "가설을 뒷받침하는 근거와 반대되는 사실이 함께 있습니다. 결론은 반증 쪽을 함께 읽어야 합니다.")
    elif strong:
        verdict = "지지"
        explain = ("変動日と日付が一致する一次根拠が仮説のテーマと一致しています。" if ja
                   else "변동일과 날짜가 맞는 1차 근거가 가설의 주제와 일치합니다.")
    elif partial and not counter:
        verdict = "부분적으로 지지"
        explain = ("テーマに合う根拠はありますが、日付・強さが決定的ではありません。" if ja
                   else "주제가 맞는 근거는 있으나 날짜·강도가 결정적이지 않습니다.")
    elif partial and counter:
        verdict = "부분적으로 지지"
        explain = ("一部の根拠は合っていますが、反証も併存しています。" if ja
                   else "일부 근거는 맞지만, 반증도 함께 있습니다.")
    else:
        verdict = "판단 근거 부족"
        explain = ("テーマに合う根拠がこの期間にありません。結論を作りません。" if ja
                   else "주제에 맞는 근거가 이 구간에 없습니다. 결론을 만들지 않습니다.")

    support = [i for i in strong + partial if i in by]
    counter = [i for i in counter if i in by]

    def view(i: str) -> dict:
        e = by[i]
        return {"id": i, "title": ev_field(e, "title", lang), "date": e["date"],
                "type": e["type"], "url": e.get("url", "")}

    ordered = sorted(cats)
    return {
        "verdict": verdict, "verdict_label": verdict_label(verdict, lang),
        "categories": ordered, "category_labels": [category_label(c, lang) for c in ordered],
        "support": support, "counter": counter, "facts": facts, "explain": explain,
        "support_items": [view(i) for i in support],
        "counter_items": [view(i) for i in counter],
    }


# ================================================================ 문맥 Q&A (근거 고정)
BOUNDARY_WORDS = ("예측", "오를", "내릴", "사야", "팔아야", "추천", "목표가", "목표주가",
                  "내일", "앞으로", "전망", "predict", "forecast", "should i buy", "buy or sell",
                  # 일본어: 예측·매매 추천·미래 질문은 경계로 거부한다
                  "予測", "予想", "見通し", "上がる", "下がる", "上がります", "下がります",
                  "上昇します", "下落します", "買う", "買い", "売る", "売り", "推奨",
                  "目標株価", "目標価格", "目標値", "明日", "今後", "将来", "来週", "来月",
                  "これから", "どうなる")
QA_STOP = set("이 그 저 것 수 어떻게 왜 뭐 뭔지 어디 언제 인가 입니까 습니까 의 를 을 은 는 가 에서 하고 인지 "
              "the a an is are was were what why how when where did does do of in on for to and".split())


def _tokens(text: str) -> set[str]:
    """검색 토큰. 일본어 가나(ひらがな)는 조사·어미가 대부분이라 잘라 내고 한자·가타카나·라틴·한글만 남긴다."""
    toks = re.findall(r"[a-z0-9]{2,}|[가-힣]{2,}|[ァ-ンー]{2,}|[一-龥]{2,}", (text or "").lower())
    return {t for t in toks if t not in QA_STOP}


def _overlap(qt: set[str], et: set[str]) -> int:
    """한국어는 조사가 붙어 토큰이 어긋난다 → 부분 문자열 포함으로 센다."""
    hits = 0
    for q in qt:
        for e in et:
            if q in e or e in q:
                hits += 1
                break
    return hits


SECTOR_WORDS = ("업종", "동종", "경쟁사", "반도체", "동료", "sector", "peer",
                "業種", "同業", "業界", "セクター", "競合他社", "ライバル")

DECOMP_WORDS = ("기업고유", "기업 고유", "분해", "베타", "기여도", "비중",
                "企業固有", "企業 固有", "分解", "ベータ", "β", "寄与", "貢献", "比率", "構成比",
                "要因分解", "内訳", "固有要因")

DISCLOSURE_Q_WORDS = ("공시", "실적", "EDGAR", "8-K", "決算", "業績", "開示", "適時開示", "10-Q", "10-K", "有報")

# 기간의 값 움직임·원인을 묻는 일반 표현(일본어·한국어). 과거 구간의 등락과 이유를 묻는 질문을 받는다.
CAUSE_TREND_WORDS = (
    # 日本語: 期間中の値動き・原因を尋ねる表現
    "なぜ", "どうして", "なんで", "理由", "原因", "背景",
    "上がった", "上がり", "上昇", "急騰", "下がった", "下がり", "下落", "急落",
    "動き", "推移", "流れ", "へこ", "続落", "続伸",
    # 日本語: 一般的な値動き表現（落ちた・急変・暴落 なども期間の原因を聞く表現として受ける）
    "落ち", "落ちた", "落ちて", "下げ", "値下がり", "値上がり",
    "急変", "暴落", "暴騰", "反発", "調整", "低迷", "回復", "急変動",
    # 韓国語
    "왜", "이유", "원인", "배경", "올랐", "오르", "상승", "급등",
    "내렸", "내리", "하락", "급락", "움직", "흐름", "추이",
    # 韓国語: 一般的な値動き表現
    "떨어", "떨어진", "떨어졌", "폭락", "폭등", "반등", "조정", "회복", "부진", "급변",
)

# 이 구간의 종목·근거와 무관한 '명확한 외부 자산·다른 주제'만 골라내는 블록 목록.
# (허용 목록 방식이 아니라 차단 목록 방식이므로, 일반적인 값 움직임 표현이 범위 밖으로 오판되지 않는다)
_OUT_OF_TOPIC_ASSETS = (
    # 암호자산
    "비트코인", "이더리움", "리플", "도지코인", "도지", "코인", "알트코인", "솔라나", "스테이블코인",
    "ビットコイン", "イーサリアム", "リップル", "ドージコイン", "ドージ", "コイン", "ソラナ",
    "仮想通貨", "暗号資産", "暗号通貨", "ステーブルコイン",
    "bitcoin", "btc", "ethereum", "eth", "xrp", "doge", "solana", "crypto", "cryptocurrency",
    "usdt", "usdc",
    # 원자재·환율·다른 나라 지수
    "금값", "금 시세", "은값", "유가", "원유", "환율", "달러 환율", "엔화", "코스피", "코스닥", "닛케이",
    "金価格", "金相場", "銀価格", "原油", "ドル円", "為替", "日経平均", "日経",
    "kospi", "kosdaq", "nikkei", "crude", "wti", "brent", "forex",
    # 잡담·일반 지식
    "날씨", "맛집", "레시피", "요리", "여행", "영화", "음악", "스포츠", "야구", "축구", "게임", "연애", "운세",
    "天気", "レシピ", "料理", "旅行", "映画", "音楽", "スポーツ", "野球", "サッカー", "ゲーム", "恋愛", "占い",
    # 대표적인 다른 종목 이름(이 구간의 자료에 없을 때만 차단)
    "테슬라", "애플", "마이크로소프트", "구글", "아마존", "메타", "엔비디아", "토요타", "소니", "닌텐도",
    "テスラ", "アップル", "マイクロソフト", "グーグル", "アマゾン", "メタ", "エヌビディア", "トヨタ", "ソニー", "任天堂",
    "tesla", "apple", "microsoft", "google", "amazon", "nvidia", "toyota", "sony", "nintendo",
)

# 2〜5글자 대문자 티커로 보이지만 일반 약어인 것들(다른 종목으로 오판하지 않도록)
_TICKER_ABBREV = {
    "AI", "IT", "US", "UK", "EU", "UN", "ETF", "GDP", "GNI", "FED", "FOMC", "CPI", "PPI",
    "PCE", "PMI", "SEC", "FTC", "DOJ", "IPO", "CEO", "CFO", "COO", "CTO", "EPS", "ROE",
    "ROA", "PER", "PBR", "PSR", "YOY", "QOQ", "MOM", "DCF", "WACC", "USD", "KRW", "JPY",
    "EUR", "CNY", "GBP", "HKD", "TWD", "NYSE", "OTC", "ADR", "ESG", "IR", "PR", "HR",
    "OK", "VS", "PC", "OS", "UI", "UX", "GPU", "CPU", "RAM", "SSD", "HDD", "API", "SDK",
    "CLI", "LLM", "FAQ", "PDF", "URL", "HTML", "JSON", "HTTP", "REST", "SQL", "CSS", "DOM",
    "FY", "TTM", "NAV", "AUM", "EV", "VC", "PE", "PB", "MA", "Q1", "Q2", "Q3", "Q4",
}
_TICKER_RE = re.compile(r"(?<![A-Za-z0-9])[A-Z]{2,5}(?![A-Za-z0-9])")

# 현재 종목의 다른 표기(영어·일본어·한국어 회사명) — 이 종목을 가리키는 말은 다른 종목으로 보지 않는다.
_TICKER_ALIASES = {
    "NVDA": ("nvidia", "エヌビディア", "엔비디아"),
    "TSLA": ("tesla", "テスラ", "테슬라"),
    "AMD": ("amd", "アドバンスト・マイクロ", "에이엠디"),
    "AAPL": ("apple", "アップル", "애플"),
    "MSFT": ("microsoft", "マイクロソフト", "마이크로소프트"),
    "GOOGL": ("alphabet", "google", "アルファベット", "グーグル", "알파벳", "구글"),
    "AMZN": ("amazon", "アマゾン", "아마존"),
    "META": ("meta", "メタ", "메타"),
    "AVGO": ("broadcom", "ブロードコム", "브로드컴"),
    "NFLX": ("netflix", "ネットフリックス", "넷플릭스"),
    "TSM": ("tsmc", "타이완반도체"),
}


def _ticker_aliases(ticker: str) -> tuple[str, ...]:
    t = (ticker or "").upper().strip()
    if t == "GOOG":
        t = "GOOGL"
    return _TICKER_ALIASES.get(t, ())


def _qa_context_text(a: Analysis) -> str:
    """이 구간이 다루는 종목·지수·근거 본문을 하나의 소문자 문자열로 모은다."""
    parts = [a.ticker or "", a.company or "", a.market_ticker or "", a.sector_ticker or "",
             *_ticker_aliases(a.ticker)]
    for e in a.items:
        parts.append(f"{e.get('title', '')} {e.get('snippet', '')} {e.get('publisher', '')}")
    return " ".join(parts).lower()


def _term_in_text(term: str, text: str) -> bool:
    """용어가 텍스트에 있는지. 영숫자 약어는 단어 경계로, 한글·일본어는 부분 문자열로 본다."""
    t = term.lower()
    if re.fullmatch(r"[a-z0-9 ]+", t):
        return re.search(rf"(?<![a-z0-9]){re.escape(t)}(?![a-z0-9])", text) is not None
    return t in text


def _foreign_tickers(question: str, a: Analysis, ctx: str | None = None) -> list[str]:
    """질문 속 2〜5글자 대문자 티커 중 이 구간의 티커·근거 본문에 없는 것(다른 종목)."""
    ctx_text = _qa_context_text(a) if ctx is None else ctx
    out: list[str] = []
    for m in _TICKER_RE.finditer(question or ""):
        tk = m.group(0)
        if tk in _TICKER_ABBREV:
            continue
        low = tk.lower()
        if re.search(rf"(?<![a-z0-9]){re.escape(low)}(?![a-z0-9])", ctx_text):
            continue
        if tk not in out:
            out.append(tk)
    return out


def _unknown_topic_tokens(question: str, a: Analysis) -> list[str]:
    """질문에 나왔지만 이 구간의 자료·종목과 무관한 '외부 자산·다른 주제·다른 티커'만 고른다.

    허용 목록(화이트리스트)으로 모든 낯선 단어를 막으면
    'ここで一気に株価が落ちている理由は何？' 같은 자연스러운 질문까지 범위 밖이 된다.
    그래서 명확히 무관한 것(암호자산·원자재·환율·타국 지수·잡담·다른 종목 티커)만,
    그리고 그것이 현재 a.ticker / a.company / a.items 등에 없을 때만 차단한다.
    예: '비트코인은 왜 올랐어?' 의 '비트코인' 은 이 구간(종목·근거)과 무관하므로 범위 밖으로 본다.
    """
    q = (question or "").lower()
    ctx = _qa_context_text(a)
    hits: list[str] = []
    for term in _OUT_OF_TOPIC_ASSETS:
        if _term_in_text(term, q) and not _term_in_text(term, ctx):
            hits.append(term)
    hits.extend(_foreign_tickers(question, a, ctx))
    # 'ビットコイン' 안의 'コイン' 처럼 다른 hit에 포함된 중복은 줄인다
    return [h for h in dict.fromkeys(hits) if not any(h != o and h in o for o in hits)]


def _out_of_scope_reason(a: Analysis, lang: str = "ko") -> str:
    if lang == "ja":
        return (f"この期間（{a.start}〜{a.end}）に収集した資料からは答えを見つけられません。 "
                "自由な対話ではなく「この期間の根拠」に縛られた質問だけを受け付けます。")
    return (f"이 구간({a.start}~{a.end})에 수집된 자료에서 답을 찾을 수 없습니다. "
            "자유 대화가 아니라 '이 구간의 근거'에 묶인 질문만 받습니다.")


def qa_scope(question: str, a: Analysis, lang: str = "ko") -> dict:
    ja = lang == "ja"
    q = (question or "").strip()
    if not q:
        return {"in_scope": False, "kind": "empty",
                "reason": ("質問が空です。" if ja else "질문이 비어 있습니다.")}
    if any(w in q.lower() for w in BOUNDARY_WORDS):
        return {"in_scope": False, "kind": "boundary",
                "reason": (("このアプリは値動きの予測・売買の推奨・目標株価を扱いません。 "
                            "この期間に実際にあった資料と数値だけに答えられます。") if ja else
                           ("이 앱은 값의 예측·매매 추천·목표주가를 다루지 않습니다. "
                            "이 구간에 실제로 있었던 자료와 숫자만 답할 수 있습니다."))}
    # 명확히 무관한 외부 자산·다른 주제·다른 종목 티커가 질문에 있으면 범위 밖
    # (다른 종목 이름이 우연히 근거 단어와 겹쳐 '근거 있음'으로 새는 것도 막는다)
    if _unknown_topic_tokens(q, a):
        return {"in_scope": False, "kind": "out_of_scope", "reason": _out_of_scope_reason(a, lang)}
    qt = _tokens(q)
    if any(w in q for w in DECOMP_WORDS):
        return {"in_scope": True, "kind": "decomposition", "ids": ["M1"]}
    scored = []
    for e in a.items:
        hit = _overlap(qt, _tokens(f"{e['title']} {e['snippet']} {e.get('publisher','')}"))
        if hit:
            scored.append((hit, e["id"]))
    scored.sort(reverse=True)
    if scored:
        return {"in_scope": True, "kind": "evidence", "ids": [i for _, i in scored[:5]]}
    # 주제 사전으로도 잇기(조사·어미 때문에 토큰이 어긋나는 경우)
    cats = hypothesize_categories(q)
    if cats:
        ids = [e["id"] for e in a.items if e["type"] != "market" and cats & e["categories"]][:5]
        if ids:
            return {"in_scope": True, "kind": "evidence", "ids": ids}
    # 업종 질문: 상대분해 계산값(M1)과 업종 프록시 등락을 기반으로 답한다
    if any(w in q for w in SECTOR_WORDS):
        return {"in_scope": True, "kind": "evidence", "ids": ["M1"]}
    # 공시·실적 질문: 공시가 있으면 그 공시 목록으로, 없으면 공시 상태를 답한다
    if any(w in q for w in DISCLOSURE_Q_WORDS):
        disc_ids = [e["id"] for e in a.items if e["type"] == "disclosure"][:5]
        return {"in_scope": True, "kind": "evidence", "ids": disc_ids or ["M1"]}
    if qt & {"시장", "업종", "기업고유", "요인", "베타", "분해", "변동", "수익률", "거래량", "지수",
            "市場", "業種", "企業固有", "要因", "変動", "収益率", "出来高", "指数", "寄与",
            "market", "sector"} or (set(cats) & {"market", "sector"}):
        return {"in_scope": True, "kind": "decomposition", "ids": ["M1"]}
    # 기간의 원인·값 움직임을 묻는 일반 질문(무관한 외부 자산·다른 주제는 위에서 이미 걸러짐)
    if any(w in q for w in CAUSE_TREND_WORDS):
        return {"in_scope": True, "kind": "cause_summary", "ids": ["M1"]}
    return {"in_scope": False, "kind": "out_of_scope", "reason": _out_of_scope_reason(a, lang)}


def news_absence_notice(a: Analysis, lang: str = "ko") -> str:
    """보도(뉴스)가 0건일 때 화면에 띄울 1행 안내. 보도가 있으면 빈 문자열.

    GDELT(무료 보도 API)는 오래된 기간·일부 종목에서 보도를 돌려주지 못하는 일이 잦다.
    그 사실을 숨기지 않고, 공시(EDGAR) 상태와 함께 한 줄로 알려 준다.
    """
    ja = lang == "ja"
    if any(e.get("type") == "news" for e in a.items):
        return ""
    disc = a.disclosure_state
    if disc == DISCLOSURE_CONFIRMED:
        d_txt = "公式開示EDGARは確認済み" if ja else "공식 공시 EDGAR는 확인됨"
    elif disc == DISCLOSURE_ABSENT:
        d_txt = "公式開示EDGARは該当期間0件と確認済み" if ja else "공식 공시 EDGAR는 해당 기간 0건으로 확인됨"
    else:
        d_txt = "公式開示EDGARは未確認（判定保留）" if ja else "공식 공시 EDGAR는 미확인(판정 보류)"
    glog = next((l for l in a.logs if l.source == "GDELT"), None)
    st = glog.status if glog is not None else ""
    if st == "skipped":
        if ja:
            return f"ℹ️ オフライン（デモ）モードでは報道を収集しません（{d_txt}）。"
        return f"ℹ️ 오프라인(데모) 모드에서는 보도를 수집하지 않습니다({d_txt})."
    if st == "error":
        if ja:
            return ("ℹ️ 報道の収集（GDELT）に失敗したため、この期間の報道はありません"
                    f" — 理由は下の Search Log を見てください（{d_txt}）。")
        return ("ℹ️ 보도 수집(GDELT)에 실패해 이 구간의 보도가 없습니다"
                f" — 자세한 이유는 아래 Search Log 를 보세요({d_txt}).")
    if ja:
        return ("ℹ️ GDELT（無料の報道API）の仕様上、古い期間や一部の銘柄では報道を取得できない場合があります"
                f"（{d_txt}）。")
    return ("ℹ️ GDELT(무료 보도 API)의 특성상 오래된 기간이나 일부 종목은 보도를 가져오지 못할 수 있습니다"
            f"({d_txt}).")


def _window_decomposition_reading(a: Analysis) -> dict | None:
    """기간 전체 상대분해(decomp.window)만 보고 시장/업종이 주도했는지 숫자로 판정한다.

    조건: ① 세 요인 중 절댓값이 가장 큼 ② 기간 합계와 같은 방향 ③ |요인| >= |기간 합계|의 50%
          ④ |요인| >= 1.0pt
    반환: {"driver": "mkt"|"sec", "share": float, "window": {...}} 또는 None
    """
    w = (a.decomp or {}).get("window") or {}
    if not w:
        return None
    total = float(w.get("total") or 0.0)
    if abs(total) < 1e-9:
        return None
    vals = {"mkt": float(w.get("mkt") or 0.0), "sec": float(w.get("sec") or 0.0),
            "specific": float(w.get("specific") or 0.0)}
    top = max(vals, key=lambda k: abs(vals[k]))
    if top not in ("mkt", "sec"):
        return None
    v = vals[top]
    if abs(v) < 1.0 or v * total <= 0:
        return None
    share = abs(v) / abs(total)
    if share < 0.5:
        return None
    return {"driver": top, "share": share, "window": w}


def _window_decomp_sentence(a: Analysis, lang: str = "ko") -> tuple[str, dict | None]:
    """기간 전체 상대분해 문장 + (시장/업종 주도 판정). 주도가 아니면 숫자만 적는다."""
    ja = lang == "ja"
    w = (a.decomp or {}).get("window") or {}
    if not w:
        return "", None
    reading = _window_decomposition_reading(a)
    total = float(w.get("total") or 0.0)
    mkt = float(w.get("mkt") or 0.0)
    sec = float(w.get("sec") or 0.0)
    spec = float(w.get("specific") or 0.0)
    if ja:
        txt = (f"期間全体の相対分解（日次寄与の合計）は 合計 {total:+.2f}pt = "
               f"市場 {mkt:+.1f}pt · 業種 {sec:+.1f}pt · 企業固有 {spec:+.1f}pt です。")
        if reading:
            drv = "市場全体" if reading["driver"] == "mkt" else "業種全体"
            drv_lbl = "市場要因" if reading["driver"] == "mkt" else "業種要因"
            dv = mkt if reading["driver"] == "mkt" else sec
            if reading["share"] <= 1.0:
                size = f"{drv_lbl}が期間全体の変動の {reading['share'] * 100:.0f}%（{dv:+.1f}pt）を占めて最も大きいため"
            else:
                size = f"{drv_lbl}（{dv:+.1f}pt）が期間合計（{total:+.2f}pt）を上回る大きさで同じ方向に働き最も大きいため"
            txt += (f" {size}、数字の分解からは、個別ニュースではなく{drv}の動きに引っ張られた可能性が高いです。")
    else:
        txt = (f"기간 전체 상대분해(일별 기여 합)는 합계 {total:+.2f}pt = "
               f"시장 {mkt:+.1f}pt · 업종 {sec:+.1f}pt · 기업고유 {spec:+.1f}pt입니다.")
        if reading:
            drv = "시장 전체" if reading["driver"] == "mkt" else "업종 전체"
            drv_lbl = "시장 요인" if reading["driver"] == "mkt" else "업종 요인"
            dv = mkt if reading["driver"] == "mkt" else sec
            if reading["share"] <= 1.0:
                size = f"{drv_lbl}이 기간 전체 변동의 {reading['share'] * 100:.0f}%({dv:+.1f}pt)를 차지해 가장 크므로"
            else:
                size = f"{drv_lbl}({dv:+.1f}pt)이 기간 합계({total:+.2f}pt)보다 더 크게 같은 방향으로 작용해 가장 크므로"
            txt += (f" {size}, 숫자의 분해만 보면 개별 뉴스보다 {drv}의 움직임에 끌려갔을 가능성이 높습니다.")
    return txt, reading


def _rules_cause_summary(a: Analysis, lang: str = "ko") -> dict:
    """구간 전체 수익률 · 최대 변동일 상대분해 · 기간 전체 상대분해 · 수집 근거(공시 우선, 최대 4건) · 정직한 한계 문장."""
    ja = lang == "ja"
    stats = a.stats or {}
    d = (a.decomp or {}).get("day") or {}
    share = (a.decomp or {}).get("day_share") or {}
    win = float(stats.get("window_return", 0.0))
    bd = d.get("date") or a.focus_day
    big = float(d.get("total", stats.get("big_ret", 0.0)))
    top = (max(("mkt", "sec", "specific"), key=lambda k: share.get(k, 0.0))
           if share else "specific")
    if ja:
        top_label = {"mkt": "市場要因", "sec": "業種要因", "specific": "企業固有"}[top]
        summary = f"この期間（{a.start}〜{a.end}）の騰落率は {win:+.2f}% です。"
        if d:
            summary += (f" 最大変動日（{bd}）の変動は {big:+.2f}% で、相対分解は "
                        f"市場要因 {d.get('mkt', 0):+.1f}pt（{share.get('mkt', 0)*100:.0f}%）、"
                        f"業種要因 {d.get('sec', 0):+.1f}pt（{share.get('sec', 0)*100:.0f}%）、"
                        f"企業固有 {d.get('specific', 0):+.1f}pt（{share.get('specific', 0)*100:.0f}%）です。"
                        f"最も大きい部分は{top_label}です。")
        else:
            summary += f" 最大変動日（{bd}）の変動は {big:+.2f}% です。"
    else:
        top_label = {"mkt": "시장 요인", "sec": "업종 요인", "specific": "기업 고유"}[top]
        summary = f"이 구간({a.start}~{a.end})의 누적 등락률은 {win:+.2f}%입니다."
        if d:
            summary += (f" 최대 변동일({bd})의 변동은 {big:+.2f}%로, 상대분해는 "
                        f"시장 요인 {d.get('mkt', 0):+.1f}pt({share.get('mkt', 0)*100:.0f}%), "
                        f"업종 요인 {d.get('sec', 0):+.1f}pt({share.get('sec', 0)*100:.0f}%), "
                        f"기업 고유 {d.get('specific', 0):+.1f}pt({share.get('specific', 0)*100:.0f}%)입니다. "
                        f"가장 큰 부분은 {top_label}입니다.")
        else:
            summary += f" 최대 변동일({bd})의 변동은 {big:+.2f}%입니다."
    win_sentence, win_reading = _window_decomp_sentence(a, lang)
    if win_sentence:
        summary += " " + win_sentence

    # 공시를 우선하고, 그다음 최대 변동일에 가까운 보도를 최대 4건 고른다(M1 은 따로 항상 포함).
    ev = [e for e in a.items if e.get("type") in ("disclosure", "news")]
    disc = sorted((e for e in ev if e["type"] == "disclosure"),
                  key=lambda e: (abs((pd.Timestamp(e["date"]) - pd.Timestamp(a.focus_day)).days),
                                 e["date"], e["id"]))
    news = sorted((e for e in ev if e["type"] == "news"),
                  key=lambda e: (abs((pd.Timestamp(e["date"]) - pd.Timestamp(a.focus_day)).days),
                                 e["date"], e["id"]))
    picked = (disc + news)[:4]
    ids = ["M1"] + [e["id"] for e in picked]

    blocks = [summary]
    if picked:
        lines = [("この期間に収集された主な根拠:" if ja else "이 구간에서 수집된 주요 근거:")]
        lines += [f"[{e['id']}] {e['date']} · {type_label(e['type'], lang)} · {ev_field(e, 'title', lang)}"
                  for e in picked]
        blocks.append("\n".join(lines))
    else:
        blocks.append("この期間に収集された開示・報道はありません。" if ja
                      else "이 구간에서 수집된 공시·보도가 없습니다.")
    if a.abstain or not picked:
        if win_reading:
            drv = ("市場全体" if win_reading["driver"] == "mkt" else "業種全体") if ja else (
                "시장 전체" if win_reading["driver"] == "mkt" else "업종 전체")
            blocks.append((f"この期間に取得できた開示・報道は乏しいですが、上の数字の分解は{drv}の動きを指しています。"
                           "個別の出来事は根拠から特定できません。") if ja else
                          (f"이 기간에 확보한 공시·보도는 적지만, 위 숫자의 분해는 {drv}의 흐름을 가리킵니다. "
                           "개별 사건은 근거만으로 특정할 수 없습니다."))
        else:
            blocks.append(
                "この期間に取得できた開示・報道が乏しいため（または市場全体要因が大きいため）、"
                "根拠から断定できる原因は限られます。" if ja else
                "이 기간에 확보한 공시·보도가 적기 때문에(또는 시장 전체 요인이 크기 때문에) "
                "근거만으로 단정할 수 있는 원인은 제한됩니다.")
    return {"in_scope": True, "answer": "\n\n".join(blocks), "evidence_ids": ids,
            "kind": "cause_summary", "mode": "rules"}


def rules_qa(question: str, a: Analysis, lang: str = "ko") -> dict:
    ja = lang == "ja"
    scope = qa_scope(question, a, lang=lang)
    if not scope["in_scope"]:
        return {"in_scope": False, "answer": scope["reason"], "evidence_ids": [],
                "kind": scope["kind"], "mode": "rules"}
    if scope["kind"] == "cause_summary":
        out = _rules_cause_summary(a, lang=lang)
        out["scope"] = scope
        return out
    if scope["kind"] == "decomposition" and scope.get("ids") == ["M1"]:
        d = (a.decomp or {}).get("day") or {}
        share = (a.decomp or {}).get("day_share", {})
        if not d:
            # β 추정 데이터 부족으로 분해 자체를 못 한 경우 — 0pt 인 것처럼 보여 주지 않는다
            big_r = float((a.stats or {}).get("big_ret", 0.0))
            if ja:
                ans = (f"β推定に必要な営業日が不足しているため、相対分解を計算できません。"
                       f"最大変動日 ({a.focus_day}) の変動は {big_r:+.2f}% です。")
            else:
                ans = (f"β 추정에 필요한 거래일이 부족해 상대분해를 계산할 수 없습니다. "
                       f"최대 변동일({a.focus_day})의 변동은 {big_r:+.2f}%입니다.")
            return {"in_scope": True, "answer": ans, "evidence_ids": ["M1"],
                    "kind": "decomposition", "mode": "rules"}
        bd = d.get('date', a.focus_day)
        win_sentence, _ = _window_decomp_sentence(a, lang)
        if ja:
            ans = (f"最大変動日 ({bd}) の変動 {d.get('total', 0):+.2f}% は "
                   f"市場要因 {d.get('mkt', 0):+.1f}pt（{share.get('mkt', 0)*100:.0f}%）、 "
                   f"業種要因 {d.get('sec', 0):+.1f}pt（{share.get('sec', 0)*100:.0f}%）、 "
                   f"企業固有 {d.get('specific', 0):+.1f}pt（{share.get('specific', 0)*100:.0f}%）に分かれます。 "
                   f"βの推定期間は {localize_est(a.decomp.get('est_window', '—'), 'ja')} です。"
                   + (f" {win_sentence}" if win_sentence else ""))
        else:
            ans = (f"최대 변동일 ({bd}) 기준으로 변동 {d.get('total', 0):+.2f}%는 "
                   f"시장 요인 {d.get('mkt', 0):+.1f}pt({share.get('mkt', 0)*100:.0f}%), "
                   f"업종 요인 {d.get('sec', 0):+.1f}pt({share.get('sec', 0)*100:.0f}%), "
                   f"기업 고유 {d.get('specific', 0):+.1f}pt({share.get('specific', 0)*100:.0f}%)로 나뉩니다. "
                   f"β 추정 구간은 {a.decomp.get('est_window', '—')}입니다."
                   + (f" {win_sentence}" if win_sentence else ""))
        return {"in_scope": True, "answer": ans, "evidence_ids": ["M1"],
                "kind": "decomposition", "mode": "rules"}
    by = a.by_id()
    intro = []
    if any(w in question for w in SECTOR_WORDS) and a.stats.get("sector_big_ret") is not None:
        if ja:
            intro.append(f"最大変動日 ({a.focus_day}) の業種プロキシ {a.sector_ticker} は {a.stats['sector_big_ret']:+.2f}% "
                         f"動きました（銘柄 {a.stats['big_ret']:+.2f}%）。業種要因の寄与は "
                         f"{((a.decomp or {}).get('day') or {}).get('sec', 0):+.1f}pt です。")
        else:
            intro.append(f"최대 변동일 ({a.focus_day}) 업종 프록시 {a.sector_ticker}는 {a.stats['sector_big_ret']:+.2f}% "
                         f"움직였습니다(종목 {a.stats['big_ret']:+.2f}%). 업종 요인 기여는 "
                         f"{((a.decomp or {}).get('day') or {}).get('sec', 0):+.1f}pt 입니다.")
    if any(w in question for w in DISCLOSURE_Q_WORDS):
        if a.disclosure_state == DISCLOSURE_CONFIRMED:
            n_disc = len([e for e in a.items if e["type"] == "disclosure"])
            intro.append((f"この期間の主な開示: {n_disc}件（EDGAR照会）。下の根拠カードを見てください。") if ja
                         else f"이 구간의 주요 공시: {n_disc}건 (EDGAR 조회). 아래 근거 카드를 보세요.")
        else:
            if ja:
                intro.append(f"開示確認状態: {disclosure_label(a.disclosure_state, 'ja')} — "
                             f"{a.disclosure_note_ja or a.disclosure_note}")
            else:
                intro.append(f"공시 확인 상태: {a.disclosure_state} — {a.disclosure_note}")
    lines = []
    for i in scope["ids"]:
        e = by[i]
        lines.append(f"[{i}] {e['date']} · {type_label(e['type'], lang)} · {ev_field(e, 'publisher', lang)} — "
                     f"{ev_field(e, 'title', lang)}\n    {ev_field(e, 'snippet', lang)[:300]}")
    body = "\n".join(lines)
    if ja:
        head = "この期間の根拠から見つかった内容です:\n\n"
        tail = "この期間の資料から関連する文を見つけられませんでした。"
    else:
        head = "이 구간의 근거에서 찾은 내용입니다:\n\n"
        tail = "이 구간의 자료에서 관련된 문장을 찾지 못했습니다."
    answer = ("\n\n".join(intro) + ("\n\n" if intro else "")) + (head + body if body else tail)
    return {"in_scope": True, "answer": answer,
            "evidence_ids": scope["ids"], "kind": scope["kind"], "mode": "rules"}


# ---------------------------------------------------------------- Q&A LLM 프롬프트 컨텍스트
# 일별 주가 추이(타임라인)를 프롬프트에 넣을 때 최대 이만큼의 거래일만 남긴다.
QA_TIMELINE_MAX_DAYS = 90
_QA_PHASE_LABEL_JA = {"before": "最大変動日前", "on": "最大変動日", "after": "最大変動日後"}
_QA_PHASE_LABEL_KO = {"before": "최대변동일 전", "on": "최대변동일", "after": "최대변동일 후"}


def _qa_disclosure_text(a: Analysis, lang: str = "ko") -> str:
    """Q&A 프롬프트용 공시 확인 상태 + 설명(조회 범위 포함)."""
    if lang == "ja":
        return f"{disclosure_label(a.disclosure_state, 'ja')} — {a.disclosure_note_ja or a.disclosure_note}"
    return f"{a.disclosure_state} — {a.disclosure_note}"


def _qa_period_stats_text(a: Analysis, lang: str = "ko") -> str:
    """Q&A 프롬프트용 기간 전체 통계(창 수익률·벤치·업종)와 기간 전체 상대분해(decomp.window)."""
    ja = lang == "ja"
    st = a.stats or {}
    dec = a.decomp or {}
    win = dec.get("window") or {}
    sep = " ・ " if ja else " · "
    lines: list[str] = []
    head = (f"期間騰落率（前日終値比）: {float(st.get('window_return', 0.0)):+.2f}%" if ja
            else f"기간 등락률(전일 종가 대비): {float(st.get('window_return', 0.0)):+.2f}%")
    extra: list[str] = []
    if st.get("n_days"):
        extra.append(f"{st['n_days']}営業日" if ja else f"{st['n_days']}거래일")
    if st.get("close") is not None:
        extra.append(f"期間終値 {st['close']}" if ja else f"기간 종가 {st['close']}")
    if st.get("open") is not None:
        extra.append(f"期間初日始値 {st['open']}" if ja else f"기간 첫날 시가 {st['open']}")
    lines.append(head + (sep + sep.join(extra) if extra else ""))
    if st.get("bench_window_return") is not None:
        lines.append((f"市場({a.market_ticker}) 同期間騰落率: {float(st['bench_window_return']):+.2f}%" if ja
                      else f"시장({a.market_ticker}) 동기간 등락률: {float(st['bench_window_return']):+.2f}%"))
    if st.get("sector_window_return") is not None and a.sector_ticker:
        lines.append((f"業種プロキシ({a.sector_ticker}) 同期間騰落率: {float(st['sector_window_return']):+.2f}%" if ja
                      else f"업종 프록시({a.sector_ticker}) 동기간 등락률: {float(st['sector_window_return']):+.2f}%"))
    if win:
        alpha_pt = dec.get("alpha")
        alpha_txt = f" (+ α {alpha_pt:+.2f}pt)" if alpha_pt is not None else ""
        if ja:
            lines.append(
                f"期間全体の相対分解（日次寄与の単純合計）: 合計 {win.get('total', 0):+.2f}pt = "
                f"市場 {win.get('mkt', 0):+.1f}pt + 業種 {win.get('sec', 0):+.1f}pt + "
                f"企業固有 {win.get('specific', 0):+.1f}pt{alpha_txt}")
        else:
            lines.append(
                f"기간 전체 상대분해(일별 기여 단순합): 합계 {win.get('total', 0):+.2f}pt = "
                f"시장 {win.get('mkt', 0):+.1f}pt + 업종 {win.get('sec', 0):+.1f}pt + "
                f"기업고유 {win.get('specific', 0):+.1f}pt{alpha_txt}")
    if st.get("big_day"):
        parts = [f"{float(st.get('big_ret', 0.0)):+.2f}%"]
        if st.get("bench_big_ret") is not None:
            parts.append((f"市場({a.market_ticker}) {float(st['bench_big_ret']):+.2f}%" if ja
                          else f"시장({a.market_ticker}) {float(st['bench_big_ret']):+.2f}%"))
        if st.get("sector_big_ret") is not None and a.sector_ticker:
            parts.append((f"業種プロキシ({a.sector_ticker}) {float(st['sector_big_ret']):+.2f}%" if ja
                          else f"업종 프록시({a.sector_ticker}) {float(st['sector_big_ret']):+.2f}%"))
        if st.get("big_vol_ratio") is not None:
            parts.append((f"出来高20日平均の {st['big_vol_ratio']}倍" if ja
                          else f"거래량 20일 평균의 {st['big_vol_ratio']}배"))
        lines.append((f"最大変動日 {st['big_day']}: " if ja else f"최대 변동일 {st['big_day']}: ") + sep.join(parts))
    return "\n".join(lines) if lines else ("（統計なし）" if ja else "(통계 없음)")


def _qa_timeline_row(r: dict, phase_labels: dict, ja: bool) -> str:
    """타임라인 한 행: 날짜 | 구분 | 종가 | 등락률 | 거래량배수 | 갭 | 그날의 근거 ID."""
    vr = r.get("vol_ratio")
    vr_txt = "—" if vr is None else (f"{vr:.2f}倍" if ja else f"{vr:.2f}배")
    gp = r.get("gap")
    gp_txt = "—" if gp is None else f"{gp:+.2f}%"
    ids = ",".join(r.get("evidence_ids") or []) or "—"
    return (f"{r['date']} | {phase_labels.get(r.get('phase'), r.get('phase', ''))} | "
            f"{r['close']:.2f} | {r['ret']:+.2f}% | {vr_txt} | {gp_txt} | {ids}")


def _qa_timeline_indices(rows: list[dict], pins: list[dict] | None, max_days: int) -> list[int]:
    """타임라인을 max_days 이내로 줄일 때 남길 행 인덱스(오름차순).

    우선순위: 최대 변동일·근거 있는 날 → 첫날/최근일 → 급변·거래량 급증·큰 갭·핀일(변동 크기 순)
    → 남는 자리는 기간 전체에 균등하게 샘플링. 그래서 기간이 길어도 최대 변동일·핀일·최근 흐름이 빠지지 않는다.
    """
    n = len(rows)
    if n <= max_days:
        return list(range(n))
    pin_dates = {str(p.get("date") or "") for p in (pins or [])}
    chosen: list[int] = []
    seen: set[int] = set()

    def add(i: int) -> None:
        if 0 <= i < n and i not in seen and len(chosen) < max_days:
            seen.add(i)
            chosen.append(i)

    for i, r in enumerate(rows):
        if r.get("phase") == "on" or r.get("evidence_ids"):
            add(i)
    for i in list(range(0, min(3, n))) + list(range(max(0, n - 8), n)):
        add(i)

    def notable(r: dict) -> bool:
        return (abs(r.get("ret") or 0) >= 5 or (r.get("vol_ratio") or 0) >= 2
                or abs(r.get("gap") or 0) >= 3 or r.get("date") in pin_dates)

    notable_idx = sorted((i for i, r in enumerate(rows) if notable(r)),
                         key=lambda i: (-abs(rows[i].get("ret") or 0), i))
    for i in notable_idx:
        add(i)
    remaining = [i for i in range(n) if i not in seen]
    need = max_days - len(chosen)
    if need > 0 and remaining:
        if len(remaining) <= need:
            chosen.extend(remaining)
        else:
            step = len(remaining) / need
            picks = {remaining[min(len(remaining) - 1, int(k * step))] for k in range(need)}
            for i in remaining:
                if len(picks) >= need:
                    break
                picks.add(i)
            chosen.extend(picks)
    return sorted(chosen)


def _qa_timeline_text(a: Analysis, lang: str = "ko", max_days: int = QA_TIMELINE_MAX_DAYS) -> str:
    """Q&A 프롬프트용 일별 주가 추이 표. 기간이 길면 요약(생략 표시)해 max_days 이내로 맞춘다."""
    ja = lang == "ja"
    rows = (period_flow(a, lang=lang) or {}).get("timeline") or []
    if not rows:
        return "（データなし）" if ja else "(데이터 없음)"
    phase_labels = _QA_PHASE_LABEL_JA if ja else _QA_PHASE_LABEL_KO
    header = ("日付 | 区分 | 終値 | 騰落率 | 出来高倍率 | ギャップ | その日の根拠ID" if ja
              else "날짜 | 구분 | 종가 | 등락률 | 거래량배수 | 갭 | 해당일 근거ID")
    note = ("（騰落率は前日比、出来高倍率は20日平均比、ギャップは前日終値→当日始値。区分は最大変動日との前後）" if ja
            else "(등락률은 전일 대비, 거래량 배수는 20일 평균 대비, 갭은 전일 종가→당일 시가. 구분은 최대 변동일 기준 전/당일/후)")
    out = [header, note]
    prev = -1

    def skip_mark(n_skip: int, d_first: str, d_last: str, edge: str = "") -> str:
        span = d_first if d_first == d_last else (f"{d_first}〜{d_last}" if ja else f"{d_first}~{d_last}")
        if ja:
            head = {"lead": f"先頭 {n_skip}営業日省略", "tail": f"末尾 {n_skip}営業日省略"}.get(edge, f"{n_skip}営業日省略")
            return f"…（{head}: {span}）…"
        head = {"lead": f"앞 {n_skip}거래일 생략", "tail": f"끝 {n_skip}거래일 생략"}.get(edge, f"{n_skip}거래일 생략")
        return f"…({head}: {span})…"

    for i in _qa_timeline_indices(rows, a.pins, max_days):
        if i > prev + 1:
            out.append(skip_mark(i - prev - 1, rows[prev + 1]["date"], rows[i - 1]["date"],
                                 "lead" if prev < 0 else ""))
        out.append(_qa_timeline_row(rows[i], phase_labels, ja))
        prev = i
    if prev < len(rows) - 1:
        out.append(skip_mark(len(rows) - 1 - prev, rows[prev + 1]["date"], rows[-1]["date"], "tail"))
    return "\n".join(out)


QA_PROMPT = """너는 이 구간의 자료만 읽는 리서처다. 아래 [근거] 밖의 지식은 쓰지 마라.
- 미래 예측·매매 추천·다른 종목이나 무관한 잡담은 in_scope=false 로 하고 답변 대신 reason 에 이유를 써라.
- 이 구간의 주가 흐름·값 움직임·배경을 묻는 질문에는 [일별 주가 추이]·[기간 통계·상대분해]·[근거] 에서 확인되는 사실과 관련 자료를 써서 in_scope=true 로 성실히 답하라. 자료에 직접 적혀 있지 않은 부분은 "확인할 수 있는 범위에서는 ~이고, 직접적인 이유를 보여 주는 자료는 이 기간에 발견되지 않았습니다" 처럼 근거의 한계를 솔직하게 밝혀라.
- 뉴스가 0건이거나 적더라도, [기간 통계·상대분해]의 '기간 전체 상대분해'에서 시장(또는 업종) 요인이 기간 전체 변동의 과반을 차지하거나, 기업고유가 작거나 반대 방향인데 시장(업종)이 같은 방향으로 크게 움직였다면 "숫자의 분해로 볼 때 개별 뉴스가 아니라 시장 전체(또는 업종 전체)의 움직임에 끌려갔을 가능성이 높습니다"라고 숫자(기간 합계·시장/업종/기업고유 pt·비중)와 함께 명확히 해석해라. 단정하지 말고 '가능성이 높다' 수준으로 쓰고, 근거 없는 개별 사건을 지어내지 마라.
답변의 모든 문장은 evidence_ids 로 근거를 붙여라. 숫자를 쓰면 [기간 통계·상대분해]·[일별 주가 추이]·[근거] 의 값 그대로여야 한다.
주가 추이·기간 통계·상대분해를 근거로 쓸 때는 evidence_ids 에 "M1" 을 포함해도 된다. "M1" 은 이 구간의 가격·거래량·상대분해 계산값이다.

[출력 언어] 한국어 (ko) — answer·reason 을 한국어로 쓴다.

[분석 구간] {start} ~ {end}
[기간 통계·상대분해]
{period_stats}
[공시 확인 상태] {disclosure}
[일별 주가 추이]
{timeline}
[최대 변동일 상대분해] {decomp}
[근거]
{evidence}
[직전 가설] {hypothesis}
[질문] {question}

JSON 만 출력: {{"in_scope": true, "answer": "", "evidence_ids": [], "reason": ""}}"""

QA_PROMPT_JA = """あなたはこの期間の資料だけを読むリサーチャーだ。下の [根拠] の外の知識は使うな。
- 未来予測・売買の推奨・他銘柄や無関係な雑談は in_scope=false とし、回答の代わりに reason に理由を書け。
- この期間の株価推移・値動き・背景を問う質問には、[日別株価推移]・[期間統計・相対分解]・[根拠] から確認できる事実と関連資料を使って in_scope=true で誠実に答えよ。資料に直接書かれていない部分は「確認できる範囲では〜であり、直接の理由を示す資料はこの期間には見つかっていません」と正直に境界を明示せよ。
- ニュースが0件または乏しくても、[期間統計・相対分解] の「期間全体の相対分解」で市場（または業種）要因が期間全体の変動の過半を占める、または企業固有が小さく／逆方向なのに市場（業種）が同じ方向に大きく動いている場合は、「数字の分解からは、個別ニュースではなく市場全体（または業種全体）の動きに引っ張られた可能性が高い」と数字（期間合計・市場/業種/企業固有 pt・比率）とともに明確に解釈せよ。断定せず「可能性が高い」水準にし、根拠のない個別の出来事を作るな。
回答のすべての文には evidence_ids で根拠を付けろ。数値を書くなら [期間統計・相対分解]・[日別株価推移]・[根拠] の値のとおりでなければならない。
株価推移・期間統計・相対分解を根拠にする場合は evidence_ids に "M1" を含めてよい。「M1」はこの期間の価格・出来高・相対分解の計算値である。

[出力言語] 日本語 (ja) — answer と reason は自然な日本語で書く。

[分析期間] {start} ~ {end}
[期間統計・相対分解]
{period_stats}
[開示確認状態] {disclosure}
[日別株価推移]
{timeline}
[最大変動日の相対分解] {decomp}
[根拠]
{evidence}
[直前の仮説] {hypothesis}
[質問] {question}

JSON だけを出力: {{"in_scope": true, "answer": "", "evidence_ids": [], "reason": ""}}"""


def run_qa(question: str, a: Analysis, provider: str = "gemini", api_key: str = "",
           model: str = "", base_url: str = "", hypothesis: str = "",
           lang: str = "ko") -> dict:
    ja = lang == "ja"
    scope = qa_scope(question, a, lang=lang)
    # LLM 이 없으면(키 없음) 규칙 기반으로만 답한다.
    # LLM 이 연결돼 있으면 빈 질문과 명백한 경계(예측·매매 추천)만 앞에서 막고,
    # 규칙의 out_of_scope 판정은 LLM 에 넘겨 프롬프트(QA_PROMPT)의 in_scope 판정·답변 생성을 받는다.
    if not api_key or scope.get("kind") in ("empty", "boundary"):
        out = rules_qa(question, a, lang=lang)
        out["scope"] = scope
        return out
    ev = "\n".join(
        f"- id={e['id']} | {e['date']} | {e['type']} | {ev_field(e, 'title', lang)} :: "
        f"{ev_field(e, 'snippet', lang)[:400]}"
        for e in a.items)
    period_stats = _qa_period_stats_text(a, lang)
    disclosure_txt = _qa_disclosure_text(a, lang)
    timeline_txt = _qa_timeline_text(a, lang)
    template = QA_PROMPT_JA if ja else QA_PROMPT
    prompt = template.format(start=a.start, end=a.end,
                             period_stats=period_stats, disclosure=disclosure_txt,
                             timeline=timeline_txt,
                             decomp=json.dumps((a.decomp or {}).get("day", {}), ensure_ascii=False),
                             evidence=ev, hypothesis=hypothesis or ("なし" if ja else "없음"),
                             question=question)
    try:
        raw, meta = llm_mod.call_json(prompt, provider=provider, api_key=api_key,
                                      model=model, base_url=base_url)
    except Exception as exc:
        out = rules_qa(question, a, lang=lang)
        out["scope"] = scope
        out["error"] = f"{type(exc).__name__}: {exc}"
        return out
    by = a.by_id()
    ids = [i for i in (raw.get("evidence_ids") or []) if i in by]
    if not raw.get("in_scope", True):
        return {"in_scope": False,
                "answer": raw.get("reason") or ("この期間の資料では答えられません。" if ja
                                               else "이 구간의 자료로는 답할 수 없습니다."),
                "evidence_ids": [], "kind": "llm_refusal", "mode": "llm", "scope": scope,
                "meta": meta}
    ans = str(raw.get("answer", "")).strip()
    corpus = " ".join(f"{by[i]['title']} {by[i]['snippet']}" for i in ids)
    if "M1" in ids:
        # M1(계산값)을 인용하면 기간 통계·일별 추이 숫자도 검증 코퍼스에 포함한다
        corpus += " " + period_stats + " " + timeline_txt
    missing = check_numbers(ans, corpus) if ids else []
    return {"in_scope": True, "answer": ans, "evidence_ids": ids, "kind": "llm",
            "mode": "llm",
            "warnings": [((f"根拠にない数値 {missing}") if ja else f"근거에 없는 수치 {missing}")] if missing else [],
            "scope": scope, "meta": meta}


def fact_cards(a: Analysis, limit: int = 5, lang: str = "ko") -> list[dict]:
    """'근거 사실' 스트립 — 공시 본문·계산값을 그대로 인용한 문장만 모은다(LLM 미사용)."""
    out: list[dict] = []
    for e in a.items:
        if e["type"] == "disclosure":
            out.append({"text": f"{e['date']} {ev_field(e, 'title', lang)} — {ev_field(e, 'snippet', lang)[:200]}",
                        "ids": [e["id"]]})
    for e in a.items:
        if e["type"] == "market" and e.get("origin") == "local":
            out.append({"text": ev_field(e, "snippet", lang), "ids": [e["id"]]})
    return out[:limit]


def compact_evidence_ids(evs: list[dict], lang: str = "ko") -> str:
    """근거 ID 목록을 컴팩트하게 묶는다 — 같은 접두사·연속 번호는 [N1]〜[N13] 범위로 표기.

    예: N17,N16,N11..N13,N10,N7..N9,N3..N6,N2,N1,D2 → [N1]〜[N13], [N16]〜[N17], [D2]
    (접두사 순서는 처음 등장한 순서를 유지하고, 없는 번호는 범위에 넣지 않는다.)
    """
    ids = [str(e.get("id") or "") for e in evs if e.get("id")]
    if not ids:
        return ""
    order: list[str] = []
    groups: dict[str, list[int]] = {}
    others: list[str] = []
    for i in ids:
        m = re.fullmatch(r"([A-Za-z]+)(\d+)", i)
        if not m:
            others.append(i)
            continue
        pfx, num = m.group(1), int(m.group(2))
        if pfx not in groups:
            groups[pfx] = []
            order.append(pfx)
        groups[pfx].append(num)
    sep = "〜" if lang == "ja" else "~"
    parts: list[str] = []
    for pfx in order:
        nums = sorted(set(groups[pfx]))
        start = prev = nums[0]
        for n in nums[1:] + [None]:
            if n is not None and n == prev + 1:
                prev = n
                continue
            if prev > start:
                parts.append(f"[{pfx}{start}]{sep}[{pfx}{prev}]")
            else:
                parts.append(f"[{pfx}{start}]")
            if n is not None:
                start = prev = n
    parts.extend(f"[{x}]" for x in others)
    return ", ".join(parts)


# ================================================================ 기간 흐름 (차트 사실 × 근거 날짜)
def period_flow(a: Analysis, lang: str = "ko") -> dict:
    """기간 전체의 흐름(최대 변동일 전 → 당일 → 이후)을 차트 사실과 수집 근거의 날짜로만 엮는다.

    - 가격·거래량·갭·상대분해는 로컬 계산값(analysis)만 사용한다(추측 없음).
    - 근거가 없는 날의 움직임은 '기록된 공시/보도 없음'이라고 정직하게 쓰고, 인과는 단정하지 않는다.
    - 반환값의 sections[].lines 와 timeline 은 그대로 화면에 그릴 수 있는 문장·행으로 만든다(ko/ja).
      본문 줄에는 URL 을 넣지 않고, 근거는 긴 자료 줄을 나열하지 않고 컴팩트한 ID 요약
      ([E1], [E6] / [N1]〜[N13] 등 + 건수)만 표기한다. 참조한 근거 링크 목록은
      links(id·date·type·type_label·publisher·title·url·note)로 따로 돌려준다(오른쪽 URL 블록용).
    """
    ja = lang == "ja"
    df = a.prices
    sub = df.loc[a.start:a.end]
    if len(sub) < 2:
        return {"start": a.start, "end": a.end, "focus_day": a.focus_day,
                "summary": "", "sections": [], "timeline": [], "links": []}

    dates = [d.strftime("%Y-%m-%d") for d in sub.index]
    stats = a.stats or {}
    big_day = ((a.decomp or {}).get("day") or {}).get("date") or stats.get("big_day") or a.focus_day
    if big_day not in dates:
        big_day = dates[-1]
    bi = dates.index(big_day)
    win_ret = float(stats.get("window_return", 0.0))
    big_ret = float(stats.get("big_ret", 0.0))

    rets = sub["ret"].astype(float)
    vol20 = df["Volume"].rolling(20).mean().reindex(sub.index)
    prev_close_s = df["Close"].shift(1).reindex(sub.index)
    vr = sub["Volume"] / vol20
    gap = (sub["Open"] / prev_close_s - 1) * 100
    prior = df.loc[df.index < sub.index[0], "Close"]
    base_close = float(prior.iloc[-1]) if len(prior) else float(sub["Close"].iloc[0])
    prev_big_close = (float(sub["Close"].iloc[bi - 1]) if bi > 0
                      else (float(prior.iloc[-1]) if len(prior) else None))

    ev_by_date: dict[str, list[dict]] = {}
    for e in a.items:
        if e.get("origin") == "local":
            continue
        ev_by_date.setdefault(str(e.get("date") or ""), []).append(e)

    def rel_note(d: str) -> str:
        """근거 날짜와 최대 변동일의 시간 관계(사실만)."""
        d = (d or "")[:10]
        if not d:
            return ""
        if d == big_day:
            return "最大変動日当日" if ja else "최대 변동일 당일"
        if d not in dates:
            nxt = next((x for x in dates if x >= d), None)
            if nxt == big_day:
                return "休場日 — 翌営業日が最大変動日" if ja else "휴장일 — 다음 거래일이 최대 변동일"
            if nxt:
                return (f"休場日 — 翌営業日 {nxt}" if ja else f"휴장일 — 다음 거래일 {nxt}")
            return "休場日" if ja else "휴장일"
        if d < big_day:
            n = bi - dates.index(d)
            if n == 1:
                return "最大変動日の前営業日" if ja else "최대 변동일 전 거래일"
            return (f"最大変動日の {n}営業日前" if ja else f"최대 변동일 {n}거래일 전")
        n = dates.index(d) - bi
        if n == 1:
            return "最大変動日の翌営業日" if ja else "최대 변동일 다음 거래일"
        return (f"最大変動日の {n}営業日後" if ja else f"최대 변동일 {n}거래일 후")

    def ev_line(e: dict, note: str = "") -> str:
        """타임라인(보조 표)용 근거 줄 — URL 없이 근거 ID 와 제목만 남긴다."""
        tl = type_label(e["type"], lang)
        pub = ev_field(e, "publisher", lang)
        title = ev_field(e, "title", lang)
        txt = f"[{e['id']}] {e.get('date','')} · {tl}" + (f" · {pub}" if pub else "") + f" — {title}"
        if note:
            txt += (f"（{note}）" if ja else f" ({note})")
        return f"- {txt}"

    def ev_summary_line(evs: list[dict], head: str) -> str:
        """본문용 자료 요약 — 긴 자료 줄을 나열하지 않고 컴팩트한 ID 열 + 건수만 남긴다."""
        ids_txt = compact_evidence_ids(evs, lang)
        if ja:
            return f"{head} {ids_txt}（計{len(evs)}件、詳細は右の参照URL・根拠リンク）"
        return f"{head} {ids_txt}(총 {len(evs)}건, 자세한 내용은 오른쪽 참고 URL · 근거 링크)"

    def day_desc(row: dict) -> str:
        extras = []
        if row.get("gap") is not None and abs(row["gap"]) >= 1:
            extras.append((f"ギャップ {row['gap']:+.2f}%" if ja else f"갭 {row['gap']:+.2f}%"))
        if row.get("vol_ratio") is not None and row["vol_ratio"] >= 2:
            extras.append((f"出来高 20日平均の {row['vol_ratio']:.2f}倍" if ja
                           else f"거래량 20일 평균의 {row['vol_ratio']:.2f}배"))
        base = f"{row['date']} {row['ret']:+.2f}%"
        return base + (" · " + " · ".join(extras) if extras else "")

    def pick_notable(rows: list[dict], k: int = 4) -> list[dict]:
        if not rows:
            return []
        def pr(row):
            strong = (abs(row["ret"]) >= 5 or (row.get("vol_ratio") or 0) >= 2
                      or abs(row.get("gap") or 0) >= 3)
            return (0 if strong else 1, -abs(row["ret"]))
        return sorted(sorted(rows, key=pr)[:k], key=lambda x: x["date"])

    day_rows: list[dict] = []
    for i, d in enumerate(dates):
        r = float(rets.iloc[i])
        v = vr.iloc[i]
        g = gap.iloc[i]
        evs = [ev_line(e, rel_note(e.get("date", ""))) for e in ev_by_date.get(d, [])]
        day_rows.append({
            "date": d, "close": round(float(sub["Close"].iloc[i]), 2), "ret": round(r, 2),
            "vol_ratio": round(float(v), 2) if pd.notna(v) else None,
            "gap": round(float(g), 2) if pd.notna(g) else None,
            "evidence_ids": [e["id"] for e in ev_by_date.get(d, [])],
            "evidence": evs,
            "phase": "before" if d < big_day else ("on" if d == big_day else "after"),
        })

    before_rows = [x for x in day_rows if x["phase"] == "before"]
    on_row = next((x for x in day_rows if x["phase"] == "on"), None)
    after_rows = [x for x in day_rows if x["phase"] == "after"]

    before_ev = sorted([e for d_, lst in ev_by_date.items() if d_ and d_ < big_day for e in lst],
                       key=lambda e: (e.get("date", ""), e.get("id", "")))
    after_ev = sorted([e for d_, lst in ev_by_date.items() if d_ and d_ > big_day for e in lst],
                      key=lambda e: (e.get("date", ""), e.get("id", "")))

    # ① 최대 변동일 전
    before_lines: list[str] = []
    before_ret = 0.0
    if before_rows:
        before_ret = (before_rows[-1]["close"] / base_close - 1) * 100
        last_before = before_rows[-1]["date"]
        if ja:
            before_lines.append(
                f"期間開始（{a.start}）の前日終値を基準に、最大変動日の前営業日（{last_before}）まで "
                f"{len(before_rows)}営業日で {before_ret:+.2f}% 動きました。")
        else:
            before_lines.append(
                f"구간 시작({a.start}) 전일 종가 기준으로 최대 변동일 전 거래일({last_before})까지 "
                f"{len(before_rows)}거래일 동안 {before_ret:+.2f}% 움직였습니다.")
        nb = pick_notable(before_rows)
        if nb:
            before_lines.append(("目立った日: " if ja else "눈에 띄는 날: ")
                                + " / ".join(day_desc(x) for x in nb))
    else:
        before_lines.append("最大変動日が期間の最初の営業日なので、それ以前の動きはこの期間にありません。" if ja
                            else "최대 변동일이 구간의 첫 거래일이라 그 이전 움직임은 이 구간에 없습니다.")
    if before_ev:
        before_lines.append(ev_summary_line(before_ev, "この期間に収集された資料:" if ja else "이 기간에 수집된 자료:"))
    else:
        before_lines.append("この期間には収集された開示・報道がありません（チャート上の価格・出来高の事実のみ）。" if ja
                            else "이 기간에는 수집된 공시·보도가 없습니다(차트상 가격·거래량 사실만).")

    # ② 최대 변동일
    on_lines: list[str] = []
    d = (a.decomp or {}).get("day") or {}
    sh = (a.decomp or {}).get("day_share") or {}
    if on_row:
        parts = []
        if on_row.get("gap") is not None:
            parts.append(f"寄り付きギャップ {on_row['gap']:+.2f}%" if ja else f"시가 갭 {on_row['gap']:+.2f}%")
        if on_row.get("vol_ratio") is not None:
            parts.append((f"出来高は20日平均の {on_row['vol_ratio']:.2f}倍" if ja
                          else f"거래량은 20일 평균의 {on_row['vol_ratio']:.2f}배"))
        if ja:
            on_lines.append(f"最大変動日 {big_day}: 終値 {on_row['close']:.2f}、前日比 {on_row['ret']:+.2f}%。"
                            + "、".join(parts) + ("。" if parts else ""))
        else:
            on_lines.append(f"최대 변동일 {big_day}: 종가 {on_row['close']:.2f}, 전일 대비 {on_row['ret']:+.2f}%. "
                            + ", ".join(parts) + ("." if parts else ""))
        mparts = []
        if stats.get("bench_big_ret") is not None:
            mparts.append(f"{a.market_ticker} {stats['bench_big_ret']:+.2f}%")
        if stats.get("sector_big_ret") is not None and a.sector_ticker:
            mparts.append((f"業種プロキシ {a.sector_ticker} " if ja else f"업종 프록시 {a.sector_ticker} ")
                          + f"{stats['sector_big_ret']:+.2f}%")
        if mparts:
            on_lines.append(("同じ日の市場: " if ja else "같은 날 시장: ") + " · ".join(mparts))
    if d and sh:
        top = max(("mkt", "sec", "specific"), key=lambda k: sh.get(k, 0.0))
        top_label = {"mkt": "市場" if ja else "시장", "sec": "業種" if ja else "업종",
                     "specific": "企業固有" if ja else "기업고유"}[top]
        if ja:
            on_lines.append(
                f"相対分解: 市場 {d['mkt']:+.1f}pt（{sh.get('mkt', 0) * 100:.0f}%） · "
                f"業種 {d['sec']:+.1f}pt（{sh.get('sec', 0) * 100:.0f}%） · "
                f"企業固有 {d['specific']:+.1f}pt（{sh.get('specific', 0) * 100:.0f}%）— 最も大きい部分は{top_label}。")
        else:
            on_lines.append(
                f"상대분해: 시장 {d['mkt']:+.1f}pt({sh.get('mkt', 0) * 100:.0f}%) · "
                f"업종 {d['sec']:+.1f}pt({sh.get('sec', 0) * 100:.0f}%) · "
                f"기업고유 {d['specific']:+.1f}pt({sh.get('specific', 0) * 100:.0f}%) — 가장 큰 몫은 {top_label}.")
    on_ev = sorted(ev_by_date.get(big_day, []), key=lambda e: e.get("id", ""))
    if on_ev:
        on_lines.append(ev_summary_line(on_ev, "この日の資料:" if ja else "당일 자료:"))
    else:
        on_lines.append("最大変動日当日に収集された開示・報道はありません（チャート上の価格・出来高と相対分解の計算値のみ）。" if ja
                        else "최대 변동일 당일에 수집된 공시·보도가 없습니다(차트상 가격·거래량과 상대분해 계산값만).")

    # ③ 최대 변동일 후
    after_lines: list[str] = []
    after_ret = 0.0
    if after_rows:
        big_close = on_row["close"] if on_row else float(sub["Close"].iloc[bi])
        last_row = after_rows[-1]
        after_ret = (last_row["close"] / big_close - 1) * 100
        first = after_rows[0]
        if ja:
            after_lines.append(
                f"翌営業日 {day_desc(first)}。最大変動日終値（{big_close:.2f}）から期間最終日（{last_row['date']}）"
                f"終値 {last_row['close']:.2f} まで {after_ret:+.2f}% です。")
        else:
            after_lines.append(
                f"다음 거래일 {day_desc(first)}. 최대 변동일 종가({big_close:.2f})에서 구간 마지막 날"
                f"({last_row['date']}) 종가 {last_row['close']:.2f}까지 {after_ret:+.2f}%입니다.")
        up = sum(1 for x in after_rows if x["ret"] > 0)
        down = sum(1 for x in after_rows if x["ret"] < 0)
        hi = max(after_rows, key=lambda x: x["close"])
        lo = min(after_rows, key=lambda x: x["close"])
        if ja:
            after_lines.append(
                f"以降 {len(after_rows)}営業日: 上昇 {up}日・下落 {down}日、最高終値 {hi['close']:.2f}（{hi['date']}）、"
                f"最低終値 {lo['close']:.2f}（{lo['date']}）。")
        else:
            after_lines.append(
                f"이후 {len(after_rows)}거래일: 상승 {up}일·하락 {down}일, 최고 종가 {hi['close']:.2f}({hi['date']}), "
                f"최저 종가 {lo['close']:.2f}({lo['date']}).")
        nb = pick_notable(after_rows)
        if nb:
            after_lines.append(("目立った日: " if ja else "눈에 띄는 날: ")
                               + " / ".join(day_desc(x) for x in nb))
        if prev_big_close:
            vs_prev = (last_row["close"] / prev_big_close - 1) * 100
            if big_ret >= 0:
                below = sum(1 for x in after_rows if x["close"] < prev_big_close)
                if ja:
                    after_lines.append(
                        f"最大変動日前日の終値（{prev_big_close:.2f}）と比べて最終日は {vs_prev:+.2f}%、"
                        f"その後の {len(after_rows)}営業日のうち前日終値を下回った日は {below}日です。")
                else:
                    after_lines.append(
                        f"최대 변동일 전일 종가({prev_big_close:.2f}) 대비 마지막 날은 {vs_prev:+.2f}%이고, "
                        f"이후 {len(after_rows)}거래일 중 전일 종가를 밑돌았던 날은 {below}일입니다.")
            else:
                rec = next((x for x in after_rows if x["close"] >= prev_big_close), None)
                if ja:
                    if rec:
                        after_lines.append(f"最大変動日前日の終値（{prev_big_close:.2f}）は {rec['date']} に回復しました"
                                           f"（最終日基準 {vs_prev:+.2f}%）。")
                    else:
                        after_lines.append(f"最大変動日前日の終値（{prev_big_close:.2f}）は期間内に回復せず、"
                                           f"最終日は {vs_prev:+.2f}% の水準です。")
                else:
                    if rec:
                        after_lines.append(f"최대 변동일 전일 종가({prev_big_close:.2f})는 {rec['date']}에 회복했습니다"
                                           f"(마지막 날 기준 {vs_prev:+.2f}%).")
                    else:
                        after_lines.append(f"최대 변동일 전일 종가({prev_big_close:.2f})는 구간 안에 회복하지 못했고, "
                                           f"마지막 날은 그보다 {vs_prev:+.2f}% 수준입니다.")
    else:
        after_lines.append("最大変動日が期間の最後の営業日なので、その後の動きはこの期間にありません。" if ja
                           else "최대 변동일이 구간의 마지막 거래일이라 이후 움직임은 이 구간에 없습니다.")
    if after_ev:
        after_lines.append(ev_summary_line(after_ev, "この期間に収集された資料:" if ja else "이 기간에 수집된 자료:"))
    else:
        after_lines.append("最大変動日以降は収集された開示・報道がありません（チャート上の価格・出来高の事実のみ）。" if ja
                           else "최대 변동일 이후에는 수집된 공시·보도가 없습니다(차트상 가격·거래량 사실만).")

    # 구간 처음/마지막 날이 최대 변동일이면 '전' 또는 '후' 구간이 0거래일 — 0.00% 대신 '—'
    before_txt = f"{before_ret:+.2f}%" if before_rows else "—"
    after_txt = f"{after_ret:+.2f}%" if after_rows else "—"
    if ja:
        summary = (f"概要: 最大変動日の前 {before_txt} → 最大変動日 {big_ret:+.2f}% → "
                   f"その後 {after_txt} ・ 期間全体 {win_ret:+.2f}%")
        headings = ["① 最大変動日の前 — 当日までの動き",
                    f"② 最大変動日 ({big_day}) — 当日の状況",
                    "③ 最大変動日の後 — その後の動き"]
    else:
        summary = (f"요약: 최대 변동일 전 {before_txt} → 최대 변동일 {big_ret:+.2f}% → "
                   f"이후 {after_txt} · 구간 전체 {win_ret:+.2f}%")
        headings = ["① 최대 변동일 전 — 변동일까지의 움직임",
                    f"② 최대 변동일 ({big_day}) — 당일 상황",
                    "③ 최대 변동일 후 — 이후의 움직임"]
    sections = [
        {"key": "before", "heading": headings[0], "lines": before_lines, "n_days": len(before_rows)},
        {"key": "on", "heading": headings[1], "lines": on_lines, "n_days": 1},
        {"key": "after", "heading": headings[2], "lines": after_lines, "n_days": len(after_rows)},
    ]
    # 이 기간의 흐름에서 참조한 근거 링크 목록(시간순·중복 제거) — 화면의 오른쪽 URL 블록용
    links: list[dict] = []
    _seen: set[str] = set()
    for e in sorted(before_ev + on_ev + after_ev, key=lambda x: (x.get("date", ""), x.get("id", ""))):
        if e["id"] in _seen:
            continue
        _seen.add(e["id"])
        links.append({
            "id": e["id"], "date": e.get("date", ""), "type": e.get("type", ""),
            "type_label": type_label(e.get("type", ""), lang),
            "publisher": ev_field(e, "publisher", lang),
            "title": ev_field(e, "title", lang),
            "url": e.get("url") or "",
            "note": rel_note(e.get("date", "")),
        })
    return {
        "start": a.start, "end": a.end, "focus_day": big_day,
        "big_ret": round(big_ret, 2), "before_return": round(before_ret, 2),
        "after_return": round(after_ret, 2), "window_return": round(win_ret, 2),
        "summary": summary, "sections": sections, "timeline": day_rows, "links": links,
    }


def load_cases() -> dict[str, Path]:
    return {json.loads(p.read_text(encoding="utf-8"))["case_id"]: p for p in sorted(EVIDENCE.glob("*.json"))}


def load_case(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def list_cases() -> dict[str, Path]:
    return load_cases()

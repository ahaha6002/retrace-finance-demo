"""데이터 수집 계층 (네트워크). 가격(yfinance) · 공시(SEC EDGAR) · 보도(GDELT).

설계 원칙
- 모든 수집은 캐시(cache/)를 먼저 본다. 데모/오프라인 모드에서는 네트워크를 아예 건드리지 않는다.
- 수집 시도는 반드시 로그(LogEntry)로 남긴다. "무엇을 조회했는지"를 화면에 그대로 보여 주기 위해서다.
  (근거의 부재도 주장이 아니라 기계가 센 사실이어야 한다)
- 실패는 예외로 터뜨리지 않고 상태값(ok / cache / empty / error / skipped)으로 돌려준다.
  앱은 그 상태로 "확인됨 / 해당 없음 / 판정 보류"를 결정한다.
"""
from __future__ import annotations

import hashlib
import html as html_lib
import json
import re
import time
from dataclasses import dataclass, asdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

import pandas as pd

BASE = Path(__file__).parent
CACHE = BASE / "cache"
EVIDENCE = BASE / "evidence"
CACHE.mkdir(exist_ok=True)

# SEC 는 User-Agent 에 연락처를 요구한다(없으면 403).
UA = "Retrace Student Research ildo.research@example.com"
HEADERS = {"User-Agent": UA, "Accept-Encoding": "gzip, deflate"}

KST = timezone(timedelta(hours=9))


def now_iso() -> str:
    return datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S")


@dataclass
class LogEntry:
    """검색 로그 한 줄. 화면의 'Search Log' 표가 이걸 그대로 그린다."""

    source: str          # EDGAR / GDELT / yfinance / 로컬계산
    query: str           # 무엇을 조회했는지 (구간·CIK·검색어)
    status: str          # ok / cache / empty / error / skipped
    n: int = 0           # 돌려받은 건수
    note: str = ""       # 429, 0건, 캐시 사용 등
    url: str = ""
    at: str = ""
    # 일본어 화면용 표시 문장(있으면 이쪽을 보여 준다. 없으면 기존 필드 그대로)
    note_ja: str = ""
    query_ja: str = ""

    def __post_init__(self) -> None:
        # 생성 시각을 한 번만 찍어 둔다(화면을 다시 그릴 때마다 시각이 바뀌지 않도록)
        if not self.at:
            self.at = now_iso()

    def dict(self) -> dict:
        d = asdict(self)
        d["at"] = d["at"] or now_iso()
        return d


# ---------------------------------------------------------------- 가격
def _price_path(ticker: str) -> Path:
    return CACHE / f"{ticker.replace('^', 'IDX_').replace('/', '_')}.csv"


def price_available(ticker: str) -> bool:
    return _price_path(ticker).exists()


def load_prices(ticker: str, allow_network: bool = True) -> pd.DataFrame:
    """일봉 캐시. 없으면 받아서 저장한다. 실패는 PriceUnavailable 로 올린다."""
    path = _price_path(ticker)
    if not path.exists():
        if not allow_network:
            raise PriceUnavailable(ticker, "캐시 없음(오프라인 모드)")
        fetch_prices(ticker)
    df = pd.read_csv(path, index_col="date", encoding="utf-8")
    df.index = pd.to_datetime(df.index)
    df = df.sort_index()
    df["ret"] = df["Close"].pct_change() * 100
    return df


class PriceUnavailable(RuntimeError):
    def __init__(self, ticker: str, reason: str):
        super().__init__(f"{ticker}: {reason}")
        self.ticker = ticker
        self.reason = reason


def fetch_prices(ticker: str, start: str = "2022-01-01") -> pd.DataFrame:
    """yfinance 로 일봉을 받아 cache 에 저장한다(장기 캐시)."""
    import yfinance as yf

    try:
        df = yf.download(ticker, start=start, progress=False, auto_adjust=False, threads=False)
    except Exception as exc:  # 네트워크/티커 오류
        raise PriceUnavailable(ticker, f"yfinance 오류 {type(exc).__name__}") from exc
    if df is None or len(df) == 0:
        raise PriceUnavailable(ticker, "yfinance 0건(티커 확인)")
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = [c[0] for c in df.columns]
    df = df[["Open", "High", "Low", "Close", "Volume"]].dropna()
    df.index = pd.to_datetime(df.index).strftime("%Y-%m-%d")
    df.index.name = "date"
    df.round(4).to_csv(_price_path(ticker), encoding="utf-8")
    return df


def prices_span(ticker: str) -> tuple[str, str] | None:
    if not price_available(ticker):
        return None
    df = pd.read_csv(_price_path(ticker), usecols=["date"], encoding="utf-8")
    return str(df["date"].iloc[0]), str(df["date"].iloc[-1])


# ---------------------------------------------------------------- EDGAR
_MATERIAL_FORMS = {
    "8-K", "8-K/A", "10-Q", "10-K", "10-K/A", "20-F", "40-F", "6-K",
    "DEF 14A", "S-1", "S-1/A", "424B5", "SC 13D", "SC 13D/A",
}

ITEM_LABEL = {
    "1.01": "중요 계약 체결",
    "1.02": "계약 종료",
    "2.01": "자산 취득·처분 완료",
    "2.02": "실적·재무상태 발표",
    "2.03": "직접 재무 의무 발생",
    "2.05": "구조조정 비용",
    "2.06": "중요 감액",
    "3.01": "상장기준 미달 통지",
    "5.01": "지배권 변동",
    "5.02": "임원·이사 변동",
    "5.03": "정관·회계연도 변경",
    "7.01": "Regulation FD 공시",
    "8.01": "기타 주요사항",
    "9.01": "첨부 재무제표·전시물",
}
ITEM_LABEL_JA = {
    "1.01": "重要な契約の締結",
    "1.02": "契約の終了",
    "2.01": "資産の取得・売却の完了",
    "2.02": "業績・財政状態の開示",
    "2.03": "直接的な財務義務の発生",
    "2.05": "リストラ費用",
    "2.06": "重要な減損",
    "3.01": "上場基準未達の通知",
    "5.01": "支配権の変動",
    "5.02": "役員・取締役の異動",
    "5.03": "定款・会計年度の変更",
    "7.01": "Regulation FD 開示",
    "8.01": "その他の重要事項",
    "9.01": "添付財務諸表・展示物",
}


def _ticker_map_path() -> Path:
    return CACHE / "company_tickers.json"


def ticker_to_cik(ticker: str, allow_network: bool = True) -> str | None:
    """티커 -> 10자리 CIK. company_tickers.json 을 1회 받아 캐시한다."""
    path = _ticker_map_path()
    data = None
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            data = None
    if data is None and allow_network:
        import requests

        try:
            r = requests.get("https://www.sec.gov/files/company_tickers.json",
                             headers=HEADERS, timeout=15)
            if r.status_code == 200:
                data = r.json()
                path.write_text(json.dumps(data), encoding="utf-8")
        except Exception:
            data = None
    if not data:
        return None
    want = ticker.upper()
    for row in data.values():
        if str(row.get("ticker", "")).upper() == want:
            return f"{int(row['cik_str']):010d}"
    return None


def _sub_path(cik: str) -> Path:
    return CACHE / f"edgar_submissions_{cik}.json"


def edgar_submissions(cik: str, allow_network: bool = True) -> tuple[dict | None, str, str, str]:
    """submissions JSON. (data, status, note, note_ja) — status: ok / cache / error"""
    path = _sub_path(cik)
    if path.exists():
        try:
            return (json.loads(path.read_text(encoding="utf-8")), "cache",
                    f"캐시 {path.name}", f"キャッシュ {path.name}")
        except Exception:
            pass
    if not allow_network:
        return None, "error", "캐시 없음(오프라인)", "キャッシュなし（オフライン）"
    import requests

    url = f"https://data.sec.gov/submissions/CIK{cik}.json"
    try:
        r = requests.get(url, headers=HEADERS, timeout=20)
    except Exception as exc:
        return None, "error", f"접속 실패 {type(exc).__name__}", f"接続失敗 {type(exc).__name__}"
    if r.status_code != 200:
        return None, "error", f"HTTP {r.status_code}", f"HTTP {r.status_code}"
    try:
        data = r.json()
    except Exception:
        return None, "error", "JSON 아님", "JSON でない"
    path.write_text(json.dumps(data), encoding="utf-8")
    return data, "ok", "EDGAR submissions 수신", "EDGAR submissions 受信"


def _doc_cache(acc: str) -> Path:
    return CACHE / f"edgar_doc_{acc.replace('-', '')}.txt"


_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def _clean_html(html: str) -> str:
    text = re.sub(r"(?is)<(script|style).*?</\1>", " ", html)
    text = _TAG_RE.sub(" ", text)
    text = html_lib.unescape(text)
    return _WS_RE.sub(" ", text).strip()


def filing_text(url: str, acc: str, allow_network: bool = True, limit: int = 1200) -> str:
    """8-K/10-Q 본문 앞부분(태그 제거). 실패해도 조용히 빈 문자열."""
    path = _doc_cache(acc)
    if path.exists():
        return path.read_text(encoding="utf-8")[:limit]
    if not allow_network:
        return ""
    import requests

    try:
        time.sleep(0.3)  # SEC 예의: 초당 10회 미만
        r = requests.get(url, headers=HEADERS, timeout=20)
        if r.status_code != 200:
            return ""
        text = _clean_html(r.text)
        # SEC 표지(UNITED STATES SECURITIES...)를 건너뛰고 본문 첫 Item 부터 저장한다
        m = re.search(r"\bItem\s+\d\.\d\d\b", text)
        if m and m.start() > 0:
            text = text[m.start():]
        path.write_text(text[:2000], encoding="utf-8")
        return text[:limit]
    except Exception:
        return ""


def edgar_events(cik: str, start: str, end: str,
                 allow_network: bool = True) -> tuple[list[dict], LogEntry]:
    """구간 내 공시 목록. status: ok / cache / empty / error"""
    data, st, note, note_ja = edgar_submissions(cik, allow_network)
    log = LogEntry(
        source="SEC EDGAR",
        query=f"submissions/CIK{cik}.json · filingDate {start}~{end}",
        status="error" if data is None else st,
        url=f"https://data.sec.gov/submissions/CIK{cik}.json",
        note=note, note_ja=note_ja,
    )
    if data is None:
        return [], log

    recent = data.get("filings", {}).get("recent", {})
    rows = []
    n_all = len(recent.get("form", []))
    for i in range(n_all):
        fd = recent["filingDate"][i]
        if not (start <= fd <= end):
            continue
        form = recent["form"][i]
        if form not in _MATERIAL_FORMS:
            continue
        acc = recent["accessionNumber"][i]
        doc = recent["primaryDocument"][i]
        cik_int = str(int(cik))
        url = f"https://www.sec.gov/Archives/edgar/data/{cik_int}/{acc.replace('-', '')}/{doc}"
        items = recent.get("items", [""] * n_all)[i] or ""
        item_list = [x.strip() for x in items.split(",") if x.strip()]
        labels = [f"Item {it} {ITEM_LABEL.get(it, '')}".strip() for it in item_list]
        labels_ja = [f"Item {it} {ITEM_LABEL_JA.get(it, '')}".strip() for it in item_list]
        rows.append({
            "date": fd,
            "form": form,
            "items": item_list,
            "accession": acc,
            "url": url,
            "doc": doc,
            "labels": labels,
            "title": f"Form {form}" + (" · " + ", ".join(labels) if labels else ""),
            "title_ja": f"Form {form}" + (" · " + ", ".join(labels_ja) if labels_ja else ""),
            "text": "",
        })
    # 본문은 최근 10건 중 8-K/6-K(사건 공시)만 가져온다
    recent_rows = sorted(rows, key=lambda r: r["date"], reverse=True)
    fetched = 0
    for r in recent_rows:
        if r["form"] not in ("8-K", "8-K/A", "6-K"):
            continue
        if fetched >= 10:
            break
        r["text"] = filing_text(r["url"], r["accession"], allow_network)
        fetched += 1
    rows.sort(key=lambda r: r["date"])
    log.n = len(rows)
    if log.status in ("ok", "cache") and not rows:
        log.status = "empty"
        log.note = (log.note + " / " if log.note else "") + f"구간 내 주요 공시 0건 (최근 {n_all}건 기준)"
        log.note_ja = (log.note_ja + " / " if log.note_ja else "") + f"期間内の主要開示 0件（直近 {n_all}件 基準）"
    elif log.status in ("ok", "cache"):
        log.note = (log.note + " / " if log.note else "") + f"구간 내 주요 공시 {len(rows)}건"
        log.note_ja = (log.note_ja + " / " if log.note_ja else "") + f"期間内の主要開示 {len(rows)}件"
    return rows, log


# ---------------------------------------------------------------- GDELT
_gdelt_last = 0.0


def _gdelt_cache_path(query: str, start: str, end: str) -> Path:
    h = hashlib.md5(f"{query}|{start}|{end}".encode()).hexdigest()[:12]
    return CACHE / f"gdelt_{h}.json"


def gdelt_articles(query: str, start: str, end: str, allow_network: bool = True,
                   maxrecords: int = 25, retries: int = 2) -> tuple[list[dict], LogEntry]:
    """GDELT DOC 2.0 artlist. 5초당 1회 제한 → 간격 강제 + 재시도 + 캐시."""
    global _gdelt_last
    path = _gdelt_cache_path(query, start, end)
    sdt = datetime.strptime(start, "%Y-%m-%d").strftime("%Y%m%d000000")
    edt = datetime.strptime(end, "%Y-%m-%d").strftime("%Y%m%d235959")
    # 검색어의 따옴표·공백을 URL 인코딩해 보낸다(GDELT는 "회사명" 구문 검색을 받는다)
    api = ("https://api.gdeltproject.org/api/v2/doc/doc?query="
           f"{quote(query, safe='')}&mode=artlist&format=json&maxrecords={maxrecords}"
           f"&startdatetime={sdt}&enddatetime={edt}")
    log = LogEntry(source="GDELT", query=f"{query} · {start}~{end}",
                   status="skipped", url=api)

    if path.exists():
        arts = json.loads(path.read_text(encoding="utf-8")).get("articles", [])
        log.status = "cache"
        log.n = len(arts)
        log.note = f"캐시 사용 ({path.name})"
        log.note_ja = f"キャッシュ使用 ({path.name})"
        return _norm_articles(arts), log
    if not allow_network:
        log.note = "오프라인 모드 — 수집하지 않음"
        log.note_ja = "オフラインモード — 収集しません"
        return [], log

    import requests

    last_err = ""
    last_err_ja = ""
    for attempt in range(retries + 1):
        wait = 5.2 - (time.time() - _gdelt_last)
        if wait > 0:
            time.sleep(wait)
        _gdelt_last = time.time()
        try:
            r = requests.get(api, headers={"User-Agent": UA}, timeout=25)
        except Exception as exc:
            last_err = f"접속 실패 {type(exc).__name__}"
            last_err_ja = f"接続失敗 {type(exc).__name__}"
            continue
        if r.status_code == 200 and not (r.text or "").strip():
            # 200 + 빈 본문 = 해당 조건의 기사 0건(오류가 아니다)
            path.write_text(json.dumps({"articles": []}), encoding="utf-8")
            log.status = "empty"
            log.n = 0
            log.note = "0건" + (f" / 재시도 {attempt}회" if attempt else "")
            log.note_ja = "0件" + (f" / リトライ {attempt}回" if attempt else "")
            return [], log
        if r.status_code == 200 and r.text.strip().startswith("{"):
            try:
                data = r.json()
            except Exception:
                last_err = "JSON 파싱 실패"
                last_err_ja = "JSON パース失敗"
                continue
            arts = data.get("articles", []) or []
            path.write_text(json.dumps({"articles": arts}), encoding="utf-8")
            log.status = "ok" if arts else "empty"
            log.n = len(arts)
            log.note = f"{len(arts)}건" + (f" / 재시도 {attempt}회" if attempt else "")
            log.note_ja = f"{len(arts)}件" + (f" / リトライ {attempt}回" if attempt else "")
            return _norm_articles(arts), log
        if r.status_code == 429:
            last_err = "429 레이트리밋"
            last_err_ja = "429 レート制限"
            continue
        last_err = f"HTTP {r.status_code}: {r.text[:80]}"
        last_err_ja = last_err
        break
    log.status = "error"
    log.note = last_err + f" (재시도 {retries}회)"
    log.note_ja = last_err_ja + f"（リトライ {retries}回）"
    return [], log


def _norm_articles(arts: list[dict]) -> list[dict]:
    out = []
    for a in arts:
        sd = str(a.get("seendate", ""))  # 20150127T120000Z
        d = f"{sd[0:4]}-{sd[4:6]}-{sd[6:8]}" if len(sd) >= 8 else ""
        out.append({
            "date": d,
            "seen": sd,
            "title": (a.get("title") or "").strip(),
            "domain": (a.get("domain") or "").strip(),
            "url": (a.get("url") or "").strip(),
            "lang": a.get("language", ""),
        })
    return out

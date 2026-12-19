"""가격 캐시 빌더 — 네트워크가 되는 날에 한 번 실행해 두면, 데모는 오프라인으로 돌아간다.

사용법:
    python build_cache.py                 # 아래 TICKERS 전체를 장기(2022-01-01~)로 받아 cache/ 에 저장
    python build_cache.py NVDA TSLA       # 지정한 티커만
    python build_cache.py --refresh       # 이미 있는 캐시도 최신으로 덮어쓰기

시장(지수)·업종 ETF 도 함께 받으므로, 데모 중에는 네트워크 없이 차트·분해가 그대로 나온다.
"""
from __future__ import annotations

import sys
from pathlib import Path

import sources

TICKERS = [
    # 데모 기본 케이스
    "NVDA", "TSLA", "SOXX", "XLY", "XLK", "^IXIC", "^GSPC",
    # 자주 볼 만한 것들(업종 ETF 포함)
    "XLF", "XLV", "XLE", "XLI", "XLB", "XLC", "XLP", "XLU", "XLRE",
    "AAPL", "MSFT", "AMD", "AVGO", "GOOGL", "META", "AMZN",
]


def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    refresh = "--refresh" in sys.argv
    todo = args or TICKERS
    for t in todo:
        if not refresh and sources.price_available(t):
            span = sources.prices_span(t)
            print(f"cached  {t:<6} {span[0]}~{span[1]}")
            continue
        try:
            df = sources.fetch_prices(t)
            print(f"saved   {t:<6} {len(df)} rows  {df.index[0]}~{df.index[-1]}")
        except Exception as exc:
            print(f"FAILED  {t:<6} {exc}")
    (Path(__file__).parent / "cache").mkdir(exist_ok=True)


if __name__ == "__main__":
    main()

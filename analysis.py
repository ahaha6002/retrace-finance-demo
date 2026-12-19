"""값 계산만 하는 계층 — 해석은 하지 않는다(숫자만).

1) 구간 사실: 구간 수익률, 최대 변동일, 거래량 배수
2) 상대변동 분해: 시장 / 업종 / 기업고유
     r_stock = α + β_mkt·r_mkt + β_sec·r_sec_resid + ε
     r_sec_resid = r_sec − β_sec_mkt·r_mkt
   → 시장요인 = β_mkt·r_mkt, 업종요인 = β_sec·r_sec_resid, 기업고유 = 잔차
   세 기여도의 합 + α = 실제 변동 (되돌아오는지 selftest 에서 확인한다)
3) 자동 핀: ±5% 초과일, 거래량 2배 이상, 갭(시가 vs 전일 종가 1% 이상)
"""
from __future__ import annotations

import numpy as np
import pandas as pd

LOOKBACK = 252  # β 추정 창(거래일). 화면에 그대로 표시한다.


def _ret(df: pd.DataFrame) -> pd.Series:
    return df["Close"].pct_change()


def window_stats(df: pd.DataFrame, bench: pd.DataFrame | None,
                 sector: pd.DataFrame | None, start: str, end: str) -> dict:
    """선택 구간의 '사실'만. 반환값은 JSON 직렬화 가능한 dict."""
    sub = df.loc[start:end]
    if len(sub) < 2:
        return {}
    # 구간 시작 직전 종가(전일 종가) 기준으로 수익률을 계산한다
    before = df.loc[df.index < sub.index[0], "Close"]
    if len(before):
        prev_close = float(before.iloc[-1])
        win_ret = (float(sub["Close"].iloc[-1]) / prev_close - 1) * 100
    else:
        win_ret = (float(sub["Close"].iloc[-1]) / float(sub["Close"].iloc[0]) - 1) * 100

    rets = sub["ret"].dropna()
    if rets.empty:
        return {}
    big_day = rets.idxmin() if abs(rets.min()) >= abs(rets.max()) else rets.idxmax()
    big_ret = float(rets.loc[big_day])
    vol20 = df["Volume"].rolling(20).mean().loc[big_day]
    out = {
        "start": sub.index[0].strftime("%Y-%m-%d"),
        "end": sub.index[-1].strftime("%Y-%m-%d"),
        "n_days": int(len(sub)),
        "open": round(float(sub["Open"].iloc[0]), 2),
        "close": round(float(sub["Close"].iloc[-1]), 2),
        "window_return": round(float(win_ret), 2),
        "big_day": big_day.strftime("%Y-%m-%d"),
        "big_ret": round(big_ret, 2),
        "big_vol": int(sub.loc[big_day, "Volume"]),
        "big_vol_ratio": round(float(df.loc[big_day, "Volume"] / vol20), 2) if vol20 and not np.isnan(vol20) else None,
        "max_run": round(float(rets.max()), 2),
        "min_run": round(float(rets.min()), 2),
    }
    if bench is not None and big_day in bench.index:
        b_ret = bench.loc[big_day, "ret"]
        if pd.notna(b_ret):
            out["bench_big_ret"] = round(float(b_ret), 2)
        b_first = bench.loc[bench.index < sub.index[0], "Close"]
        b_slice = bench.loc[sub.index[0]:sub.index[-1], "Close"]
        if len(b_first) and len(b_slice):
            out["bench_window_return"] = round(float((float(b_slice.iloc[-1]) / float(b_first.iloc[-1]) - 1) * 100), 2)
        if "bench_big_ret" in out:
            out["excess_on_big_day"] = round(out["big_ret"] - out["bench_big_ret"], 2)
    if sector is not None and big_day in sector.index:
        s_first = sector.loc[sector.index < sub.index[0], "Close"]
        s_ret = sector.loc[big_day, "ret"]
        s_slice = sector.loc[sub.index[0]:sub.index[-1], "Close"]
        if pd.notna(s_ret):
            out["sector_big_ret"] = round(float(s_ret), 2)
        if len(s_first) and len(s_slice):
            out["sector_window_return"] = round(float((float(s_slice.iloc[-1]) / float(s_first.iloc[-1]) - 1) * 100), 2)
    return out


def estimate_betas(stock: pd.DataFrame, market: pd.DataFrame, sector: pd.DataFrame | None,
                   asof: str, lookback: int = LOOKBACK) -> dict:
    """asof(구간 시작) 이전 lookback 거래일로 β 를 추정한다. 미래 정보를 쓰지 않는다."""
    idx = stock.loc[stock.index < asof].index
    if sector is None:
        idx = idx.intersection(market.index)
    else:
        idx = idx.intersection(market.index).intersection(sector.index)
    idx = idx[-lookback:]
    rs = _ret(stock).reindex(idx)
    rm = _ret(market).reindex(idx)
    frame = pd.DataFrame({"s": rs, "m": rm})
    if sector is not None:
        frame["sec"] = _ret(sector).reindex(idx)
    frame = frame.dropna()
    n = len(frame)
    base = {
        "n": n,
        "lookback": lookback,
        "asof": asof,
        "from": frame.index[0].strftime("%Y-%m-%d") if n else None,
        "to": frame.index[-1].strftime("%Y-%m-%d") if n else None,
        "beta_mkt": None, "beta_sec": None, "alpha": None,
        "beta_sec_mkt": None, "r2": None, "reliable": False,
    }
    if n < 60:
        return base
    y = frame["s"].to_numpy()
    m = frame["m"].to_numpy()
    var_m = float(np.var(m, ddof=1))
    if var_m <= 0:
        return base
    b_sm = float(np.cov(frame["sec"], frame["m"])[0, 1] / var_m) if "sec" in frame else None
    cols = [np.ones(n), m]
    names = ["alpha", "beta_mkt"]
    if "sec" in frame:
        resid = frame["sec"].to_numpy() - b_sm * m
        cols.append(resid)
        names.append("beta_sec")
    X = np.column_stack(cols)
    coef, *_ = np.linalg.lstsq(X, y, rcond=None)
    fit = X @ coef
    ss_res = float(((y - fit) ** 2).sum())
    ss_tot = float(((y - y.mean()) ** 2).sum())
    out = dict(base)
    for name, c in zip(names, coef):
        out[name] = round(float(c), 4)
    out["beta_sec_mkt"] = round(b_sm, 4) if b_sm is not None else None
    out["r2"] = round(1 - ss_res / ss_tot, 3) if ss_tot > 0 else None
    out["reliable"] = bool(n >= 120 and (out["r2"] or 0) >= 0.15)
    return out


def decompose(stock: pd.DataFrame, market: pd.DataFrame, sector: pd.DataFrame | None,
              betas: dict, start: str, end: str) -> dict:
    """구간의 일별 기여도를 계산해 합산한다. 및 최대 변동일 하루 분해."""
    if betas.get("beta_mkt") is None:
        return {}
    idx = stock.loc[start:end].index
    if sector is None:
        idx = idx.intersection(market.index)
    else:
        idx = idx.intersection(market.index).intersection(sector.index)
    if len(idx) < 2:
        return {}
    rs = _ret(stock).reindex(idx).fillna(0.0) * 100
    rm = _ret(market).reindex(idx).fillna(0.0) * 100
    b_mkt = betas["beta_mkt"]
    alpha = betas.get("alpha") or 0.0
    out = {
        "beta_mkt": b_mkt,
        "beta_sec": betas.get("beta_sec"),
        "beta_sec_mkt": betas.get("beta_sec_mkt"),
        "alpha": round(alpha * 100, 4),
        "n_days": int(len(idx)),
        "est_window": f"{betas.get('from')} ~ {betas.get('to')} ({betas.get('n')}거래일)",
        "reliable": betas.get("reliable", False),
        "sector": bool(sector is not None),
    }
    mkt = pd.Series(b_mkt * rm, index=idx, name="mkt")
    if sector is not None and betas.get("beta_sec") is not None:
        rsec = _ret(sector).reindex(idx).fillna(0.0) * 100
        sec_resid = rsec - (betas.get("beta_sec_mkt") or 0.0) * rm
        sec = betas["beta_sec"] * sec_resid
    else:
        sec = pd.Series(0.0, index=idx, name="sec")
    total = rs
    spec = total - mkt - sec - alpha * 100
    out["window"] = {
        "total": round(float(total.sum()), 2),
        "mkt": round(float(mkt.sum()), 2),
        "sec": round(float(sec.sum()), 2),
        "specific": round(float(spec.sum()), 2),
    }
    # 하루 단위(구간 최대 변동일) 분해 — 화면 상단 밴드가 이걸 쓴다
    big = total.abs().idxmax()
    out["day"] = {
        "date": big.strftime("%Y-%m-%d"),
        "total": round(float(total.loc[big]), 2),
        "mkt": round(float(mkt.loc[big]), 2),
        "sec": round(float(sec.loc[big]), 2),
        "specific": round(float(spec.loc[big]), 2),
        "market_ret": round(float(rm.loc[big]), 2),
    }
    tot = abs(out["day"]["total"]) or 1.0
    out["day_share"] = {
        "mkt": round(abs(out["day"]["mkt"]) / tot, 3),
        "sec": round(abs(out["day"]["sec"]) / tot, 3),
        "specific": round(abs(out["day"]["specific"]) / tot, 3),
    }
    return out


def event_pins(df: pd.DataFrame, start: str, end: str, pad: int = 15) -> list[dict]:
    """±5% 초과 · 거래량 2배 · 갭 1% 이상을 차트에 핀으로 찍는다(선택 누락 방지)."""
    lo = df.index.searchsorted(pd.Timestamp(start))
    hi = df.index.searchsorted(pd.Timestamp(end))
    lo = max(0, lo - pad)
    hi = min(len(df), hi + pad + 1)
    sub = df.iloc[lo:hi].copy()
    sub["vol20"] = df["Volume"].rolling(20).mean().reindex(sub.index)
    prev_close = df["Close"].shift(1).reindex(sub.index)
    pins = []
    for d, row in sub.iterrows():
        ds = d.strftime("%Y-%m-%d")
        reasons = []
        ret_v = row["ret"]
        if pd.notna(ret_v) and abs(ret_v) >= 5:
            reasons.append(f"{ret_v:+.1f}%")
        if pd.notna(row["vol20"]) and row["vol20"] > 0 and row["Volume"] / row["vol20"] >= 2:
            reasons.append(f"거래량 {row['Volume'] / row['vol20']:.1f}배")
        if pd.notna(prev_close.loc[d]) and prev_close.loc[d] > 0 and abs(row["Open"] / prev_close.loc[d] - 1) >= 0.01:
            reasons.append("갭")
        if reasons:
            ret_out = round(float(ret_v), 2) if pd.notna(ret_v) else None
            pins.append({"date": ds, "ret": ret_out, "label": " · ".join(reasons)})
    return pins

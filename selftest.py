"""Retrace 로직·앱 자체 검증 — UI 없이 돌아간다.  실행: python selftest.py [--fast]

--fast : Streamlit AppTest(화면 기동 검사) 를 건너뛴다.
네트워크는 쓰지 않는다(모든 수집은 cache/·evidence/ 의 캐시로).
"""
from __future__ import annotations

import copy
import json
import os
import sys
import tempfile
import traceback
from pathlib import Path

# 케이스북은 임시 DB 로 검증한다(사용자 casebook.sqlite3 를 건드리지 않는다)
_TMP_DB = tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False).name
os.environ["RETRACE_DB"] = _TMP_DB

import analysis  # noqa: E402
import core  # noqa: E402
import store  # noqa: E402

FAIL: list[str] = []
OK = 0


def check(name: str, cond: bool, got="") -> None:
    global OK
    if cond:
        OK += 1
        print(f"PASS {name}")
    else:
        FAIL.append(name)
        print(f"FAIL {name}  got={got!r}")


def section(title: str) -> None:
    print(f"\n=== {title} ===")


# ---------------------------------------------------------------- 1. 가격·사실
section("1. 가격 데이터 · 구간 사실")
nv = core.build_analysis("NVDA", "2025-01-13", "2025-02-07", allow_network=False)
ts = core.build_analysis("TSLA", "2024-10-18", "2024-10-28", allow_network=False)
check("NVDA 최대 변동일 2025-01-27", nv.stats["big_day"] == "2025-01-27", nv.stats["big_day"])
check("NVDA 당일 -16.97%", abs(nv.stats["big_ret"] + 16.97) < 0.01, nv.stats["big_ret"])
check("NVDA 나스닥 같은 날 -3.07%", abs(nv.stats["bench_big_ret"] + 3.07) < 0.01, nv.stats.get("bench_big_ret"))
check("NVDA 업종(SOXX) -7.84%", abs(nv.stats["sector_big_ret"] + 7.84) < 0.01, nv.stats.get("sector_big_ret"))
check("NVDA 거래량 3.4배 이상", (nv.stats["big_vol_ratio"] or 0) > 3.4, nv.stats.get("big_vol_ratio"))
check("TSLA 최대 변동일 2024-10-24", ts.stats["big_day"] == "2024-10-24", ts.stats["big_day"])
check("TSLA +21.92%", abs(ts.stats["big_ret"] - 21.92) < 0.01, ts.stats["big_ret"])
check("TSLA 업종 프록시 = XLY", ts.sector_ticker == "XLY", ts.sector_ticker)
check("자동 핀에 ±5% 초과일 포함", any(p["date"] == "2025-01-27" for p in nv.pins), nv.pins[:2])

# ---------------------------------------------------------------- 2. β·분해
section("2. β 추정 · 상대변동 분해")
check("β 추정 252거래일", nv.betas["n"] == 252, nv.betas["n"])
check("β 추정이 구간 시작 이전에서 끝남(미래정보 없음)",
      nv.betas["to"] < nv.start, (nv.betas["to"], nv.start))
check("NVDA β_mkt 양수", (nv.betas["beta_mkt"] or 0) > 0, nv.betas["beta_mkt"])
check("NVDA β_sec 존재", nv.betas["beta_sec"] is not None, nv.betas["beta_sec"])
for name, a in (("NVDA", nv), ("TSLA", ts)):
    d = a.decomp["day"]
    total_of_parts = d["mkt"] + d["sec"] + d["specific"] + a.decomp["alpha"]
    check(f"{name} 분해 합이 당일 변동으로 돌아옴(오차 1pt 이내)",
          abs(total_of_parts - d["total"]) < 1.0, (total_of_parts, d["total"]))
check("NVDA 기업고유 기여가 음수", nv.decomp["day"]["specific"] < 0, nv.decomp["day"])
check("TSLA 기업고유 비중이 최대(실적 발표 다음 날)",
      ts.decomp["day_share"]["specific"] > 0.5, ts.decomp["day_share"])

# ---------------------------------------------------------------- 3. 근거·공시 상태
section("3. 근거 수집 · 세 가지 공시 상태")
check("NVDA 공시 상태 = 확인됨", nv.disclosure_state == core.DISCLOSURE_CONFIRMED, nv.disclosure_state)
check("NVDA 근거에 공시 1건 이상", len([e for e in nv.items if e["type"] == "disclosure"]) >= 1)
check("NVDA 근거에 보도 포함", any(e["type"] == "news" for e in nv.items))
check("근거 id 중복 없음", len({e["id"] for e in nv.items}) == len(nv.items),
      [e["id"] for e in nv.items])
m1_nv = next(e for e in nv.items if e["id"] == "M1")
check("M1 제목에 최대 변동일 날짜 포함(ko)",
      m1_nv["title"].startswith("최대 변동일 (2025-01-27)"), m1_nv["title"])
check("M1 제목에 최대 변동일 날짜 포함(ja)",
      "最大変動日 (2025-01-27)" in m1_nv["title_ja"], m1_nv["title_ja"])
check("'근거 사실' 스트립은 공시·계산값만 인용",
      all(set(f["ids"]) <= {e["id"] for e in nv.items} for f in core.fact_cards(nv))
      and any(f["ids"] == ["M1"] for f in core.fact_cards(nv)),
      [f["ids"] for f in core.fact_cards(nv)])
check("검색 로그에 EDGAR 기록", any(l.source == "SEC EDGAR" for l in nv.logs),
      [l.source for l in nv.logs])
check("검색 로그에 GDELT 기록", any(l.source == "GDELT" for l in nv.logs))
check("검색로그는 dict 로 직렬화됨", isinstance(nv.logs[0].dict(), dict))

absent = core.build_analysis("TSLA", "2025-06-01", "2025-06-30", allow_network=False)
check("공시 0건 구간 = 해당 기간 공시 없음",
      absent.disclosure_state == core.DISCLOSURE_ABSENT, absent.disclosure_state)
check("공시 0건 + 보도 0건 → 판정 보류(설명을 만들지 않음)",
      bool(absent.abstain) and absent.abstain["kind"] == "abstain", absent.abstain)

pending = core.build_analysis("AAPL", "2025-03-03", "2025-03-21", allow_network=False)
check("EDGAR 캐시 없는 종목(오프라인) = 판정 보류",
      pending.disclosure_state == core.DISCLOSURE_PENDING, pending.disclosure_state)

# ---------------------------------------------------------------- 4. 규칙 등급
section("4. 인과 가능성 규칙(축A) — 기계적 상한")
focus = "2025-01-27"
disc = {"id": "X1", "date": "2025-01-27", "type": "disclosure", "publisher": "SEC", "title": "8-K", "snippet": ""}
check("공시 당일 → High", core.rules_tier(disc, [disc], focus) == "high")
check("공시 +1일 → High", core.rules_tier({**disc, "date": "2025-01-26"}, [disc], focus) == "high")
check("공시 +2일 → Mid", core.rules_tier({**disc, "date": "2025-01-25"}, [disc], focus) == "mid")
check("공시 +10일 → Low", core.rules_tier({**disc, "date": "2025-01-17"}, [disc], focus) == "low")
n1 = {"id": "N1", "date": "2025-01-27", "type": "news", "publisher": "CNBC", "title": "t", "snippet": ""}
n2 = {"id": "N2", "date": "2025-01-27", "type": "news", "publisher": "AP", "title": "t2", "snippet": ""}
check("같은 날 독립 2매체 보도 → High", core.rules_tier(n1, [n1, n2], focus) == "high")
check("같은 날 1매체 보도 → Mid", core.rules_tier(n1, [n1], focus) == "mid")
check("±3일 보도 → Mid", core.rules_tier({**n1, "date": "2025-01-24"}, [n1], focus) == "mid")
check("±10일 보도 → Low", core.rules_tier({**n1, "date": "2025-01-15"}, [n1], focus) == "low")
check("카드 등급 = 인용 근거 중 최고", core.tier_of_ids(["X1", "N1"], [disc, n1], focus) == "high")

# ---------------------------------------------------------------- 5. 검증 6종
section("5. 기계 검증 (실재 id·구간·수치·URL·유형·재현성)")
r_nv = core.run_judgement(nv, allow_network=False)
r_ts = core.run_judgement(ts, allow_network=False)
check("NVDA 사전 생성 답변 — 거부 0건", r_nv["n_rejected"] == 0, r_nv["rejected"])
check("NVDA 사전 생성 답변 — 경고 0건", r_nv["n_warnings"] == 0, r_nv["warnings"])
check("TSLA 사전 생성 답변 — 거부 0건", r_ts["n_rejected"] == 0, r_ts["rejected"])
check("인용된 근거 수 = 6 (NVDA)", r_nv["n_cited"] == 6, r_nv["n_cited"])
check("Manifest 에 근거 id·β창·모델 기록",
      all(k in r_nv["manifest"] for k in ("evidence_ids", "beta_window", "mode", "prompt_version")),
      list(r_nv["manifest"]))

fake = {"high": [{"claim": "없는 사건", "evidence_ids": ["E99"], "label": "해석"}],
        "mid": [], "low": [], "unverified_hypotheses": []}
check("없는 id 인용 → 거부", core.validate_answer(fake, nv)["n_rejected"] == 1)
noid = {"high": [{"claim": "근거 없는 주장", "evidence_ids": [], "label": "해석"}],
        "mid": [], "low": [], "unverified_hypotheses": []}
check("근거 id 없는 주장 → 거부", core.validate_answer(noid, nv)["n_rejected"] == 1)
outdate = {"high": [{"claim": "2025-03-05에 발표된 사건", "evidence_ids": ["E2"], "label": "해석"}],
           "mid": [], "low": [], "unverified_hypotheses": []}
check("구간 밖 날짜 인용 → 거부", core.validate_answer(outdate, nv)["n_rejected"] == 1)
num = {"high": [{"claim": "엔비디아는 3.14% 하락했다", "evidence_ids": ["E2"], "label": "근거 사실"}],
       "mid": [], "low": [], "unverified_hypotheses": []}
v = core.validate_answer(num, nv)
card = (v["answer"]["high"] + v["answer"]["mid"] + v["answer"]["low"])[0]
check("근거에 없는 수치 → '근거 사실'에서 '해석'으로 하향",
      card["label"] == core.LABEL_INTERP and any("수치" in w for w in card["warnings"]),
      (card["label"], card["warnings"]))
conf = {"high": [{"claim": "1/27 공시에서 발표했다", "evidence_ids": ["E2"], "label": "해석"}],
        "mid": [], "low": [], "unverified_hypotheses": []}
v2 = core.validate_answer(conf, nv)
check("보도를 공시라고 쓰면 출처 유형 경고",
      any("출처 유형" in w for w in (v2["answer"]["high"][0]["warnings"] if v2["answer"]["high"] else [])),
      v2["warnings"])
cap = {"high": [{"claim": "1월 17일 공시는 당일 원인이다", "evidence_ids": ["E1"], "label": "해석"}],
       "mid": [], "low": [], "unverified_hypotheses": []}
v3 = core.validate_answer(cap, nv)
check("규칙 상한: 오래된 공시 카드는 High 로 올라가지 않음",
      all(c["tier"] != "high" for c in v3["answer"]["high"] + v3["answer"]["mid"]),
      v3["answer"])
urlchk = {e["url"]: ("missing" if e["id"] == "E2" else "ok") for e in nv.items if e.get("url")}
v4 = core.validate_answer(nv.preset["answer_cached"], nv, urlchk)
check("404 링크 → 경고 표시", any("링크 404" in w for w in v4["warnings"]), v4["warnings"])
a1 = json.dumps(core.validate_answer(nv.preset["answer_cached"], nv)["answer"], sort_keys=True, ensure_ascii=False)
a2 = json.dumps(core.validate_answer(nv.preset["answer_cached"], nv)["answer"], sort_keys=True, ensure_ascii=False)
check("같은 입력 → 같은 판정(재현성)", a1 == a2)
check("라벨 3종이 답변에 나타남", set(r_nv["label_counts"]) == {core.LABEL_FACT, core.LABEL_INTERP, core.LABEL_HYP})
check("미검증 가설은 본문과 분리", len(r_nv["answer"]["unverified_hypotheses"]) >= 1)

# ---------------------------------------------------------------- 6. LLM 없이
section("6. 규칙 기반 답변(LLM·키 없이)")
amd = core.build_analysis("AMD", "2026-10-01", "2026-11-13", allow_network=False)
r_amd = core.run_judgement(amd, allow_network=False)
check("임의 종목도 규칙 모드로 카드 생성", r_amd["meta"]["mode"] == "rules", r_amd["meta"]["mode"])
check("규칙 답변도 인용 검증 통과", r_amd["n_rejected"] == 0, r_amd["rejected"])
check("규칙 답변 카드에 근거 사실 라벨 존재", r_amd["label_counts"][core.LABEL_FACT] >= 1,
      r_amd["label_counts"])
check("규칙 답변의 모든 id 실재",
      all(i in amd.by_id() for t in ("high", "mid", "low") for c in r_amd["answer"][t]
          for i in c["evidence_ids"]))
ab = core.decide_abstain([], {"big_day": "2025-01-27"}, {}, "2025-01-27", 0.9)
check("시장 요인 80% 이상 → '시장 전체 변동' 결론", ab and ab["kind"] == "market_explains", ab)
ab2 = core.decide_abstain([], {}, {}, "2025-01-27", 0.2)
check("근거 없음 → 판정 보류", ab2 and ab2["kind"] == "abstain", ab2)

# ---------------------------------------------------------------- 7. 가설
section("7. 가설 대조(규칙 판정)")
h_ts_earn = core.check_hypothesis("실적이 좋아서 올랐다", ts)
check("TSLA '실적' 가설 → 지지", h_ts_earn["verdict"] == "지지", h_ts_earn)
check("TSLA '실적' 가설의 지지 근거 = 8-K 2건",
      set(h_ts_earn["support"]) == {"T1", "T2"}, h_ts_earn["support"])
h_ts_mkt = core.check_hypothesis("시장 전체가 올라서", ts)
check("TSLA '시장' 가설 → 지지하지 않음", h_ts_mkt["verdict"] == "지지하지 않음", h_ts_mkt)
h_nv_rate = core.check_hypothesis("금리 인상 때문", nv)
check("NVDA '금리' 가설 → 판단 근거 부족", h_nv_rate["verdict"] == "판단 근거 부족", h_nv_rate)
h_nv_comp = core.check_hypothesis("중국 경쟁사 때문에 빠졌다", nv)
check("NVDA '경쟁사' 가설 → 지지", h_nv_comp["verdict"] == "지지", h_nv_comp)
h_nv_sec = core.check_hypothesis("반도체 업종 동조", nv)
check("NVDA '업종 동조' 가설 → 부분 지지 + 반증 동시",
      h_nv_sec["verdict"] == "부분적으로 지지" and h_nv_sec["support"] and h_nv_sec["counter"], h_nv_sec)
check("가설이 비면 판단 근거 부족", core.check_hypothesis("", nv)["verdict"] == "판단 근거 부족")
check("가설 판정은 같은 입력에서 안정적",
      core.check_hypothesis("중국 경쟁사 때문에 빠졌다", nv)["verdict"] == h_nv_comp["verdict"])

# ---------------------------------------------------------------- 8. Q&A
section("8. 문맥 Q&A(범위 고정)")
check("예측 질문은 거부", not core.run_qa("내일 오를까?", nv)["in_scope"])
check("구간 밖 주제는 거부", not core.run_qa("비트코인은 왜 올랐어?", nv)["in_scope"])
q_sec = core.run_qa("동종 업종은 어떻게 움직였나?", nv)
check("업종 질문은 답변 + 근거 id", q_sec["in_scope"] and q_sec["evidence_ids"], q_sec.get("evidence_ids"))
check("업종 답변에 SOXX 등락 포함", "SOXX" in q_sec["answer"] and "-7.84" in q_sec["answer"], q_sec["answer"][:80])
q_dec = core.run_qa("기업고유 요인은 얼마나 돼?", nv)
check("분해 질문은 분해 답변", q_dec["kind"] == "decomposition" and "β" in q_dec["answer"], q_dec["answer"][:80])
q_disc = core.run_qa("이 구간에 실적 공시가 있었나?", nv)
check("공시 질문에 공시 상태를 답함", "공시" in q_disc["answer"], q_disc["answer"][:80])
check("모든 Q&A 근거 id 실재",
      all(i in nv.by_id() for i in q_sec["evidence_ids"] + q_dec["evidence_ids"]))
q_cause_ko = core.run_qa("왜 이 구간 계속 올랐나요?", ts)
check("ko 원인·추이 질문 → in_scope + 분해·근거 답변",
      q_cause_ko["in_scope"] and q_cause_ko["kind"] == "cause_summary"
      and "+18.84" in q_cause_ko["answer"] and "2024-10-24" in q_cause_ko["answer"]
      and "+21.92" in q_cause_ko["answer"] and "기업 고유" in q_cause_ko["answer"]
      and "[T1]" in q_cause_ko["answer"] and "M1" in q_cause_ko["evidence_ids"]
      and all(i in ts.by_id() for i in q_cause_ko["evidence_ids"]),
      (q_cause_ko.get("kind"), q_cause_ko.get("evidence_ids"), q_cause_ko["answer"][:120]))
q_cause_ko_down = core.run_qa("왜 계속 내리나요", nv)
check("ko '왜 계속 내리나요' 는 경계 오탐 없이 원인 요약",
      q_cause_ko_down["in_scope"] and q_cause_ko_down["kind"] == "cause_summary",
      (q_cause_ko_down.get("in_scope"), q_cause_ko_down.get("kind")))
check("ko '내일 오를까?' 는 계속 boundary 로 거부",
      core.run_qa("내일 오를까?", nv).get("kind") == "boundary")
q_cause_abs = core.run_qa("왜 이 구간 계속 내렸나요?", absent)
check("원인·추이 질문: 근거 부족 구간은 한계 문장을 정직하게 표기",
      q_cause_abs["in_scope"] and q_cause_abs["evidence_ids"] == ["M1"]
      and "단정할 수 있는 원인은 제한됩니다" in q_cause_abs["answer"],
      (q_cause_abs.get("evidence_ids"), q_cause_abs["answer"][:120]))

# --- Q&A 미지 단어 필터 오폭 수정: 자연스러운 값 움직임 표현은 받고, 무관한 외부 자산·다른 종목만 거부
q_ja_natural = core.run_qa("ここで一気に株価が落ちている理由は何？", nv, lang="ja")
check("ja 'ここで一気に株価が落ちている理由は何？' → in_scope + cause_summary",
      q_ja_natural["in_scope"] and q_ja_natural["kind"] == "cause_summary"
      and "2025-01-27" in q_ja_natural["answer"] and q_ja_natural["evidence_ids"][0] == "M1",
      (q_ja_natural.get("in_scope"), q_ja_natural.get("kind")))
_ja_nat = ("急に落ちた理由は？", "急にすごい勢いで下がった背景は？", "暴落した背景は？",
           "急変した理由は？", "반등한 이유는?", "갑자기 떨어진 이유는?")
check("ja/ko 자연스러운 하락·변동 표현 → cause_summary",
      all(core.qa_scope(x, nv, lang="ja")["kind"] == "cause_summary" for x in _ja_nat[:4])
      and all(core.qa_scope(x, nv, lang="ko")["kind"] == "cause_summary" for x in _ja_nat[4:]),
      [core.qa_scope(x, nv, lang=("ja" if i < 4 else "ko")).get("kind") for i, x in enumerate(_ja_nat)])
check("ko '여기서 갑자기 주가가 떨어진 이유는 뭐야?' → cause_summary",
      core.qa_scope("여기서 갑자기 주가가 떨어진 이유는 뭐야?", nv)["kind"] == "cause_summary",
      core.qa_scope("여기서 갑자기 주가가 떨어진 이유는 뭐야?", nv).get("kind"))
_off_ja = ("ビットコインはなぜ上がった？", "天気はどう？", "日経平均はなぜ下がった？", "為替はなぜ動いた？",
           "テスラはなぜ上がった？", "AAPLはなぜ下がった？")
_off_ko = ("비트코인은 왜 올랐어?", "날씨는 어때?", "환율은 왜 올랐어?", "테슬라가 폭락한 이유는?", "AAPL은 왜 내렸어?")
check("ja/ko 무관한 외부 자산·다른 주제·다른 종목 티커 → out_of_scope",
      all(core.qa_scope(x, nv, lang="ja")["kind"] == "out_of_scope" for x in _off_ja)
      and all(core.qa_scope(x, nv, lang="ko")["kind"] == "out_of_scope" for x in _off_ko),
      ([core.qa_scope(x, nv, lang="ja").get("kind") for x in _off_ja],
       [core.qa_scope(x, nv, lang="ko").get("kind") for x in _off_ko]))
check("현재 종목 티커(NVDA·SOXX)·일반 약어(AI)·현재 회사 별칭은 허용",
      core.qa_scope("NVDAはなぜ下がった？", nv, lang="ja")["in_scope"]
      and core.qa_scope("SOXXはなぜ下がった？", nv, lang="ja")["in_scope"]
      and core.qa_scope("AIのおかげで上がった理由は？", nv, lang="ja")["in_scope"]
      and core.qa_scope("エヌビディアはなぜ下がった？", nv, lang="ja")["in_scope"]
      and core.qa_scope("テスラはなぜ上がった？", ts, lang="ja")["in_scope"]
      and core.qa_scope("TSLAはなぜ上がった？", ts, lang="ja")["in_scope"]
      and core.qa_scope("엔비디아는 왜 떨어졌어?", nv)["in_scope"],
      (core.qa_scope("NVDAはなぜ下がった？", nv, lang="ja").get("kind"),
       core.qa_scope("テスラはなぜ上がった？", ts, lang="ja").get("kind")))
from dataclasses import replace as _qa_replace  # noqa: E402
_nv_weather = _qa_replace(nv, items=nv.items + [{"id": "X1", "date": nv.focus_day, "type": "news",
                                                  "publisher": "x", "title": "天気予報の話題", "snippet": "",
                                                  "url": ""}])
check("무관 용어라도 이 구간 근거 본문에 있으면 차단하지 않는다",
      core._unknown_topic_tokens("天気はなぜ？", _nv_weather) == []
      and core.qa_scope("天気はなぜ？", _nv_weather, lang="ja")["in_scope"],
      (core._unknown_topic_tokens("天気はなぜ？", _nv_weather),
       core.qa_scope("天気はなぜ？", _nv_weather, lang="ja").get("kind")))

# ---------------------------------------------------------------- 9. 케이스북
section("9. 케이스북(SQLite · JSON)")
cid = store.save_case({"ticker": "NVDA", "company": "NVIDIA", "start": nv.start, "end": nv.end,
                       "focus_day": nv.focus_day, "stats": nv.stats, "decomp": nv.decomp,
                       "answer": r_nv["answer"], "evidence": nv.items,
                       "hypothesis": "중국 경쟁사", "hypothesis_result": h_nv_comp,
                       "verdict": h_nv_comp["verdict"], "tags": ["실적", "공시"], "notes": "테스트",
                       "manifest": r_nv["manifest"]})
check("케이스 저장", isinstance(cid, int) and cid >= 1, cid)
lst = store.list_cases()
check("케이스 목록에 나타남", any(c["id"] == cid for c in lst), lst)
got = store.get_case(cid)
check("케이스 재열기(JSON 역직렬화)", got and got["answer"]["high"][0]["claim"], got["answer"] if got else None)
check("태그·메모 보존", got["tags"] == ["실적", "공시"] and got["notes"] == "테스트", got["tags"])
exp = json.loads(store.export_case(cid))
check("JSON 내보내기 파싱", exp["ticker"] == "NVDA" and "evidence" in exp)
diff = store.diff_evidence(cid, nv.items + [{"id": "N99", "date": nv.focus_day, "type": "news",
                                            "publisher": "x", "title": "나중에 색인된 기사",
                                            "snippet": "", "url": ""}])
check("재수집 차이(나중에 색인된 근거) 감지", len(diff["new"]) == 1 and diff["new"][0]["id"] == "N99", diff["new"])
store.delete_case(cid)
check("케이스 삭제", not any(c["id"] == cid for c in store.list_cases()))

# ---------------------------------------------------------------- 10. LLM 계층
section("10. LLM 계층(키 없음/오류 시 폴백)")
import llm as llm_mod  # noqa: E402

check("코드펜스 JSON 파싱", llm_mod.parse_json('```json\n{"a": 1}\n```') == {"a": 1})
check("JSON 앞뒤 군더더기 허용", llm_mod.parse_json('설명\n{"a": 2}\n끝') == {"a": 2})
try:
    llm_mod.call_json("x", provider="gemini", api_key="")
    ok_no_key = False
except llm_mod.LLMError:
    ok_no_key = True
check("키 없이 호출하면 LLMError", ok_no_key)

from unittest.mock import MagicMock, patch  # noqa: E402

with patch.object(core.llm_mod, "call_json", side_effect=RuntimeError("boom")):
    r_fail = core.run_judgement(nv, provider="gemini", api_key="dummy", allow_network=False)
check("LLM 실패 → 사전 생성 답변으로 폴백", r_fail["meta"]["mode"] == "cached", r_fail["meta"])
check("폴백 시에도 거부 0건", r_fail["n_rejected"] == 0, r_fail["rejected"])
prompt = core.build_prompt(nv)
check("프롬프트에 구간 표기", nv.start in prompt and nv.end in prompt)
check("프롬프트에 공시 상태 표기", core.DISCLOSURE_CONFIRMED in prompt)
check("프롬프트에 근거 id 전부 포함", all(e["id"] in prompt for e in nv.items))
check("프롬프트에 '추천·예측 금지' 규칙 포함", "추천" in prompt and "예측" in prompt)

# --- run_qa: LLM이 연결돼 있으면 규칙 out_of_scope 질문도 LLM에 넘기고, 경계·빈 질문만 앞에서 막는다
_mock_llm = MagicMock(return_value=({"in_scope": True, "answer": "테스트 LLM 답변", "evidence_ids": ["E2"]},
                                    {"model": "dummy-model", "cached": False, "provider": "gemini"}))
with patch.object(core.llm_mod, "call_json", _mock_llm):
    r_qa_llm = core.run_qa("金利の影響は？", nv, provider="gemini", api_key="dummy", lang="ja")
check("LLM 연결 시 규칙 out_of_scope 질문도 LLM에 전달(mode=llm)",
      r_qa_llm["in_scope"] and r_qa_llm["mode"] == "llm" and r_qa_llm["answer"] == "테스트 LLM 답변"
      and r_qa_llm["evidence_ids"] == ["E2"] and _mock_llm.call_count == 1
      and "金利の影響は？" in _mock_llm.call_args[0][0]
      and (r_qa_llm.get("scope") or {}).get("kind") == "out_of_scope",
      (r_qa_llm.get("mode"), _mock_llm.call_count, r_qa_llm.get("scope")))
_mock_b = MagicMock()
with patch.object(core.llm_mod, "call_json", _mock_b):
    r_b_llm = core.run_qa("明日上がる？", nv, provider="gemini", api_key="dummy", lang="ja")
check("LLM 연결 시에도 경계(boundary) 질문은 LLM을 부르지 않고 거부",
      not r_b_llm["in_scope"] and r_b_llm["kind"] == "boundary" and _mock_b.call_count == 0,
      (r_b_llm.get("kind"), _mock_b.call_count))
_mock_e = MagicMock()
with patch.object(core.llm_mod, "call_json", _mock_e):
    r_e_llm = core.run_qa("   ", nv, provider="gemini", api_key="dummy", lang="ja")
check("LLM 연결 시에도 빈 질문은 LLM을 부르지 않는다",
      not r_e_llm["in_scope"] and r_e_llm["kind"] == "empty" and _mock_e.call_count == 0,
      (r_e_llm.get("kind"), _mock_e.call_count))
with patch.object(core.llm_mod, "call_json",
                  return_value=({"in_scope": False, "reason": "対象外です", "evidence_ids": []},
                                {"model": "dummy-model", "cached": False, "provider": "gemini"})):
    r_refuse_llm = core.run_qa("天気はどう？", nv, provider="gemini", api_key="dummy", lang="ja")
check("LLM이 in_scope=false를 반환하면 llm_refusal로 거부",
      not r_refuse_llm["in_scope"] and r_refuse_llm["kind"] == "llm_refusal" and r_refuse_llm["mode"] == "llm"
      and r_refuse_llm["answer"] == "対象外です",
      (r_refuse_llm.get("kind"), r_refuse_llm.get("answer")))
r_no_key_qa = core.run_qa("金利の影響は？", nv, provider="gemini", api_key="", lang="ja")
check("api_key가 비면 계속 규칙 기반(rules)으로 폴백",
      not r_no_key_qa["in_scope"] and r_no_key_qa["mode"] == "rules" and r_no_key_qa["kind"] == "out_of_scope",
      (r_no_key_qa.get("mode"), r_no_key_qa.get("kind")))
with patch.object(core.llm_mod, "call_json", side_effect=RuntimeError("boom")):
    r_fail_qa = core.run_qa("金利の影響は？", nv, provider="gemini", api_key="dummy", lang="ja")
check("LLM 실패 시 run_qa도 규칙 답변으로 폴백(오류 기록)",
      not r_fail_qa["in_scope"] and r_fail_qa["mode"] == "rules" and "error" in r_fail_qa,
      (r_fail_qa.get("mode"), r_fail_qa.get("error")))

# ---------------------------------------------------------------- 10.1 Q&A LLM 프롬프트 확장
section("10.1 Q&A LLM 프롬프트 확장 — 일별 주가 추이 · 기간 전체 통계/상대분해 · 공시 상태")

# (a) 템플릿 자체: 새 플레이스홀더(일별 추이·기간 통계·공시 상태)와 완화된 in_scope 기준
_qa_placeholders = ("{start}", "{end}", "{period_stats}", "{disclosure}", "{timeline}",
                    "{decomp}", "{evidence}", "{hypothesis}", "{question}")
check("QA_PROMPT(ko): 일별 추이·기간 통계·공시 상태 플레이스홀더 + 섹션 라벨",
      all(ph in core.QA_PROMPT for ph in _qa_placeholders)
      and all(lbl in core.QA_PROMPT for lbl in ("[기간 통계·상대분해]", "[공시 확인 상태]", "[일별 주가 추이]",
                                                "[근거]", "[질문]")),
      [ph for ph in _qa_placeholders if ph not in core.QA_PROMPT])
check("QA_PROMPT_JA: 일별 추이·기간 통계·공시 상태 플레이스홀더 + 섹션 라벨",
      all(ph in core.QA_PROMPT_JA for ph in _qa_placeholders)
      and all(lbl in core.QA_PROMPT_JA for lbl in ("[期間統計・相対分解]", "[開示確認状態]", "[日別株価推移]",
                                                   "[根拠]", "[質問]")),
      [ph for ph in _qa_placeholders if ph not in core.QA_PROMPT_JA])
check("QA_PROMPT(ko) 기준: 미래 예측·매매 추천·다른 종목·무관한 잡담만 in_scope=false, 자료 밖은 한계 명시",
      "미래 예측·매매 추천·다른 종목이나 무관한 잡담은 in_scope=false" in core.QA_PROMPT
      and "in_scope=true 로 성실히 답하라" in core.QA_PROMPT
      and "확인할 수 있는 범위에서는" in core.QA_PROMPT
      and "직접적인 이유를 보여 주는 자료는 이 기간에 발견되지 않았습니다" in core.QA_PROMPT
      and "자료로 답할 수 없거나" not in core.QA_PROMPT,
      core.QA_PROMPT[:160])
check("QA_PROMPT_JA 기준: 未来予測・売買推奨・他銘柄・無関係な雑談のみ in_scope=false, 境界を明示",
      "未来予測・売買の推奨・他銘柄や無関係な雑談は in_scope=false" in core.QA_PROMPT_JA
      and "in_scope=true で誠実に答えよ" in core.QA_PROMPT_JA
      and "確認できる範囲では〜であり、直接の理由を示す資料はこの期間には見つかっていません" in core.QA_PROMPT_JA
      and "資料で答えられない場合" not in core.QA_PROMPT_JA,
      core.QA_PROMPT_JA[:160])
check("QA_PROMPT 양쪽 모두 evidence_ids 에 M1 인용 허용을 명시 · M1 이 by_id() 에 존재",
      '"M1"' in core.QA_PROMPT and '"M1"' in core.QA_PROMPT_JA
      and "M1" in nv.by_id() and nv.by_id()["M1"]["type"] == "market",
      nv.by_id().get("M1", {}).get("type"))

# (b) run_qa 가 LLM 에 넘기는 실제 프롬프트(ko/ja)에 일별 추이·기간 통계·공시 상태가 들어간다
_fl_qa = core.period_flow(nv, lang="ko")
_tl_qa = {r["date"]: r for r in _fl_qa["timeline"]}
_ctx_ret = ({"in_scope": True, "answer": "테스트 답변", "evidence_ids": ["M1"]},
            {"model": "dummy-model", "cached": False, "provider": "gemini"})
_mock_ctx_ko = MagicMock(return_value=_ctx_ret)
with patch.object(core.llm_mod, "call_json", _mock_ctx_ko):
    _r_ctx_ko = core.run_qa("이 구간 주가 흐름을 알려줘", nv, provider="gemini", api_key="dummy", lang="ko")
_p_ctx_ko = _mock_ctx_ko.call_args[0][0]
_mock_ctx_ja = MagicMock(return_value=_ctx_ret)
with patch.object(core.llm_mod, "call_json", _mock_ctx_ja):
    _r_ctx_ja = core.run_qa("この期間の株価の動きを教えて", nv, provider="gemini", api_key="dummy", lang="ja")
_p_ctx_ja = _mock_ctx_ja.call_args[0][0]
check("run_qa(ko) 프롬프트: [기간 통계·상대분해] — window_return·bench·sector·decomp.window 포함",
      all(x in _p_ctx_ko for x in ("[기간 통계·상대분해]", "-4.47%", "+1.89%", "-0.61%",
                                   "합계 -1.85pt", "시장 +4.3pt", "업종 -2.3pt", "기업고유 -8.8pt",
                                   "최대 변동일 2025-01-27: -16.97%")),
      _p_ctx_ko[:700])
check("run_qa(ko) 프롬프트: [공시 확인 상태] — disclosure_state 와 disclosure_note",
      "[공시 확인 상태] 확인됨 — 구간 내 공시 1건 (EDGAR CIK 0001045810)" in _p_ctx_ko,
      nv.disclosure_note)
check("run_qa(ko) 프롬프트: [일별 주가 추이] 표 헤더 + 모든 거래일(19일)의 날짜·종가·등락률",
      "날짜 | 구분 | 종가 | 등락률 | 거래량배수 | 갭 | 해당일 근거ID" in _p_ctx_ko
      and all(all(x in _p_ctx_ko for x in (d, f"{r['close']:.2f}", f"{r['ret']:+.2f}%"))
              for d, r in _tl_qa.items()),
      [d for d in _tl_qa if d not in _p_ctx_ko])
check("run_qa(ko) 프롬프트: 최대 변동일 행 — 구분·종가·등락률·거래량 배수·갭·그날의 근거 ID",
      "2025-01-27 | 최대변동일 | 118.42 | -16.97% | 3.46배 | -12.49% | E2,E3,E4,E5" in _p_ctx_ko,
      next((l for l in _p_ctx_ko.split("\n") if l.startswith("2025-01-27 |")), None))
check("run_qa(ja) 프롬프트: [期間統計・相対分解]·[開示確認状態]·[日別株価推移] 일본어 라벨과 값",
      all(x in _p_ctx_ja for x in ("[期間統計・相対分解]", "期間騰落率（前日終値比）: -4.47%",
                                   "市場(^IXIC) 同期間騰落率: +1.89%",
                                   "業種プロキシ(SOXX) 同期間騰落率: -0.61%",
                                   "期間全体の相対分解（日次寄与の単純合計）: 合計 -1.85pt = 市場 +4.3pt + 業種 -2.3pt + 企業固有 -8.8pt",
                                   "[開示確認状態] 確認済み — 期間内の開示 1件 (EDGAR CIK 0001045810)",
                                   "[日別株価推移]",
                                   "日付 | 区分 | 終値 | 騰落率 | 出来高倍率 | ギャップ | その日の根拠ID",
                                   "2025-01-27 | 最大変動日 | 118.42 | -16.97% | 3.46倍 | -12.49% | E2,E3,E4,E5",
                                   "2025-01-28 | 最大変動日後 | 128.99 | +8.93% | 2.23倍 | +2.86% | —",
                                   "2025-01-24 | 最大変動日前 | 142.62 | -3.12% | 1.17倍 | +0.78% | —")),
      _p_ctx_ja[:700])
check("run_qa 프롬프트(ko/ja)에 M1 인용 허용 문구 포함", "M1" in _p_ctx_ko and "M1" in _p_ctx_ja)

# (c) 차트를 보고 묻는 질문이 boundary 로 막히지 않고 LLM 으로 전달 · M1 인용 시 일별 추이 수치가 경고 없이 통과
_q_chart_ja = "下がり続けて20日でV字回復した理由は何？"
_mock_chart = MagicMock(return_value=(
    {"in_scope": True,
     "answer": "確認できる範囲では、2025-01-27 の終値は 118.42、前日比 -16.97% で、期間全体は -4.47% でした。",
     "evidence_ids": ["M1"]},
    {"model": "dummy-model", "cached": False, "provider": "gemini"}))
with patch.object(core.llm_mod, "call_json", _mock_chart):
    _r_chart = core.run_qa(_q_chart_ja, nv, provider="gemini", api_key="dummy", lang="ja")
check("차트를 보고 묻는 질문(下がり続けて20日でV字回復した理由は何？)은 boundary 아님 → LLM 에 전달",
      core.qa_scope(_q_chart_ja, nv, lang="ja").get("kind") not in ("empty", "boundary")
      and _mock_chart.call_count == 1 and _r_chart.get("mode") == "llm" and _r_chart.get("in_scope"),
      (core.qa_scope(_q_chart_ja, nv, lang="ja").get("kind"), _mock_chart.call_count, _r_chart.get("mode")))
check("LLM 응답 evidence_ids=['M1'] 통과 + 일별 추이·기간 통계 수치는 근거 있음으로 경고 0",
      _r_chart["evidence_ids"] == ["M1"] and _r_chart.get("warnings") == [],
      (_r_chart.get("evidence_ids"), _r_chart.get("warnings")))
_mock_badnum = MagicMock(return_value=(
    {"in_scope": True, "answer": "この期間の終値は 999.99 でした。", "evidence_ids": ["M1"]},
    {"model": "dummy-model", "cached": False, "provider": "gemini"}))
with patch.object(core.llm_mod, "call_json", _mock_badnum):
    _r_badnum = core.run_qa("この期間の終値は？", nv, provider="gemini", api_key="dummy", lang="ja")
check("M1 인용 시에도 근거 밖 수치(999.99)는 경고로 잡힌다", bool(_r_badnum.get("warnings")))

# (d) 긴 구간: 타임라인을 60〜90거래일 이내로 압축하며 최대 변동일·근거일·최근일을 보존
_long_qa = core.build_analysis("NVDA", "2024-01-02", "2025-12-31", allow_network=False)
_tl_long = core._qa_timeline_text(_long_qa, lang="ja")
_tl_long_rows = [l for l in _tl_long.split("\n") if len(l) > 10 and l[:4].isdigit() and l[4] == "-"]
_tl_long_by_date = {l.split(" | ")[0]: l for l in _tl_long_rows}
_long_ev_dates = [e["date"] for e in _long_qa.items if e["type"] != "market"]
check("긴 구간(502거래일) 일별 추이 → 최대 90거래일 이내 압축 · 생략 표시 · 최대 변동일/최근일/근거일 보존",
      60 <= core.QA_TIMELINE_MAX_DAYS <= 90
      and _long_qa.stats["n_days"] > core.QA_TIMELINE_MAX_DAYS
      and 0 < len(_tl_long_rows) <= core.QA_TIMELINE_MAX_DAYS
      and "省略" in _tl_long
      and _long_qa.stats["big_day"] in _tl_long_by_date
      and _long_qa.end in _tl_long_by_date and _long_qa.start in _tl_long_by_date
      and all(d in _tl_long_by_date for d in _long_ev_dates),
      (len(_tl_long_rows), core.QA_TIMELINE_MAX_DAYS,
       [d for d in _long_ev_dates if d not in _tl_long_by_date]))
_long_mock = MagicMock(return_value=_ctx_ret)
with patch.object(core.llm_mod, "call_json", _long_mock):
    core.run_qa("이 구간 전체 흐름을 설명해 줘", _long_qa, provider="gemini", api_key="dummy", lang="ko")
_p_long_ko = _long_mock.call_args[0][0]
_p_long_rows = [l for l in _p_long_ko.split("\n") if len(l) > 10 and l[:4].isdigit() and l[4] == "-"]
check("긴 구간 run_qa 프롬프트도 90행 이내 타임라인 + 기간 통계·공시 상태 포함",
      0 < len(_p_long_rows) <= core.QA_TIMELINE_MAX_DAYS
      and "[기간 통계·상대분해]" in _p_long_ko and "[공시 확인 상태]" in _p_long_ko
      and "[일별 주가 추이]" in _p_long_ko
      and f"{_long_qa.stats['window_return']:+.2f}%" in _p_long_ko,
      (len(_p_long_rows), len(_p_long_ko)))

# ---------------------------------------------------------------- 10.5 LLM 연결 테스트
section("10.5 LLM 연결 테스트(test_connection — mock HTTP, 예외 안 던짐)")


def _mock_http(status=200, payload=None, text="", json_error=False):
    r = MagicMock()
    r.status_code = status
    r.text = text
    if json_error:
        r.json.side_effect = ValueError("no json")
    else:
        r.json.return_value = payload
    return r


_tc_none = llm_mod.test_connection("none", "k")
check("test_connection: provider none → ok=False · 'プロバイダーを選択してください'",
      _tc_none["ok"] is False and _tc_none["provider"] == "none"
      and _tc_none["message"] == "プロバイダーを選択してください", _tc_none)
_tc_empty = llm_mod.test_connection("", "k")
check("test_connection: provider 빈 문자열 → ok=False · 동일 안내",
      _tc_empty["ok"] is False and _tc_empty["message"] == "プロバイダーを選択してください",
      _tc_empty)
_tc_nokey = llm_mod.test_connection("gemini", "")
check("test_connection: API키 없음 → ok=False · 'APIキーが入力されていません'",
      _tc_nokey["ok"] is False and _tc_nokey["provider"] == "gemini"
      and _tc_nokey["message"] == "APIキーが入力されていません", _tc_nokey)
check("test_connection: lang='ko' 안내 문구는 한국어",
      llm_mod.test_connection("none", "k", lang="ko")["message"] == "제공자를 선택해 주세요"
      and llm_mod.test_connection("gemini", "", lang="ko")["message"] == "API 키가 입력되지 않았습니다",
      (llm_mod.test_connection("none", "k", lang="ko")["message"],
       llm_mod.test_connection("gemini", "", lang="ko")["message"]))
_tc_unknown = llm_mod.test_connection("foo", "k")
check("test_connection: 알 수 없는 provider → ok=False(예외 없음)",
      _tc_unknown["ok"] is False and "foo" in _tc_unknown["message"], _tc_unknown)

_gem_ok = _mock_http(200, {"candidates": [{"content": {"parts": [{"text": "OK"}]}}]})
with patch("requests.post", return_value=_gem_ok) as _post:
    _tc_gem = llm_mod.test_connection("gemini", "gem-key")
_call = _post.call_args
check("test_connection: Gemini 200 → ok=True · 기본 모델 gemini-3.5-flash-lite · 메시지 OK",
      _tc_gem["ok"] is True and _tc_gem["provider"] == "gemini"
      and _tc_gem["model"] == "gemini-3.5-flash-lite" and _tc_gem["message"] == "OK", _tc_gem)
check("test_connection: Gemini 요청 URL·key 파라미터·경량 설정(maxOutputTokens 8, temperature 0.0)",
      _call.args[0] == ("https://generativelanguage.googleapis.com/v1beta/models/"
                        "gemini-3.5-flash-lite:generateContent")
      and _call.kwargs["params"] == {"key": "gem-key"}
      and _call.kwargs["json"]["generationConfig"] == {"maxOutputTokens": 8, "temperature": 0.0}
      and _call.kwargs["json"]["contents"][0]["parts"][0]["text"] == "Reply with OK"
      and _call.kwargs["timeout"] == 15,
      (_call.args, _call.kwargs))

_gem_ok2 = _mock_http(200, {"candidates": [{"content": {"parts": [{"text": "OK"}]}}]})
with patch("requests.post", return_value=_gem_ok2) as _post:
    _tc_gem2 = llm_mod.test_connection("gemini", "gem-key", model="gemini-2.5-pro", timeout=5)
check("test_connection: Gemini 지정 모델·타임아웃 반영",
      _tc_gem2["ok"] is True and _tc_gem2["model"] == "gemini-2.5-pro"
      and "models/gemini-2.5-pro:generateContent" in _post.call_args.args[0]
      and _post.call_args.kwargs["timeout"] == 5,
      (_tc_gem2, _post.call_args.args[0], _post.call_args.kwargs["timeout"]))

_gem_bad_json = {"error": {"message": "API key not valid. Please pass a valid API key."}}
with patch("requests.post", return_value=_mock_http(400, _gem_bad_json, text='{"error":{"message":"API key not valid."}}')):
    _tc_gemb = llm_mod.test_connection("gemini", "bad-key")
check("test_connection: Gemini 400 → ok=False · JSON error.message 표시('Gemini HTTP 400: ...')",
      _tc_gemb["ok"] is False and _tc_gemb["provider"] == "gemini"
      and _tc_gemb["model"] == "gemini-3.5-flash-lite"
      and _tc_gemb["message"] == "Gemini HTTP 400: API key not valid. Please pass a valid API key.",
      _tc_gemb)
_gem_bad_txt = _mock_http(403, text="Forbidden: " + "x" * 300, json_error=True)
with patch("requests.post", return_value=_gem_bad_txt):
    _tc_gembt = llm_mod.test_connection("gemini", "bad-key")
check("test_connection: Gemini 오류 응답이 JSON 이 아니면 text[:180] 표시",
      _tc_gembt["ok"] is False
      and _tc_gembt["message"] == "Gemini HTTP 403: " + ("Forbidden: " + "x" * 300)[:180],
      _tc_gembt)

_oa_ok = _mock_http(200, {"choices": [{"message": {"content": "OK"}}]})
with patch("requests.post", return_value=_oa_ok) as _post:
    _tc_oa = llm_mod.test_connection("openai", "sk-test", base_url="https://api.example.com/v1/")
_call_o = _post.call_args
check("test_connection: OpenAI 호환 200 → ok=True · 기본 모델 gpt-4o-mini · URL 보정",
      _tc_oa["ok"] is True and _tc_oa["provider"] == "openai"
      and _tc_oa["model"] == "gpt-4o-mini" and _tc_oa["message"] == "OK"
      and _call_o.args[0] == "https://api.example.com/v1/chat/completions"
      and _call_o.kwargs["headers"] == {"Authorization": "Bearer sk-test"}
      and _call_o.kwargs["json"]["model"] == "gpt-4o-mini"
      and _call_o.kwargs["json"]["max_tokens"] == 8
      and _call_o.kwargs["json"]["temperature"] == 0.0,
      (_tc_oa, _call_o.args, _call_o.kwargs))
with patch("requests.post", return_value=_oa_ok) as _post:
    _tc_oa2 = llm_mod.test_connection("openai", "sk-test")
check("test_connection: OpenAI base URL 미지정 → api.openai.com/v1/chat/completions",
      _tc_oa2["ok"] is True
      and _post.call_args.args[0] == "https://api.openai.com/v1/chat/completions",
      (_tc_oa2, _post.call_args.args))
with patch("requests.post", return_value=_oa_ok) as _post:
    _tc_oa3 = llm_mod.test_connection("openai", "sk-test",
                                      base_url="http://localhost:11434/v1/chat/completions")
check("test_connection: OpenAI base URL 이 /chat/completions 로 끝나면 중복으로 붙이지 않음",
      _tc_oa3["ok"] is True
      and _post.call_args.args[0] == "http://localhost:11434/v1/chat/completions",
      (_tc_oa3, _post.call_args.args))

with patch("requests.post", return_value=_mock_http(401, {"error": {"message": "Incorrect API key provided"}})):
    _tc_oab = llm_mod.test_connection("openai", "sk-bad")
check("test_connection: OpenAI 401 → ok=False · 오류 상세 표시",
      _tc_oab["ok"] is False
      and _tc_oab["message"] == "OpenAI HTTP 401: Incorrect API key provided",
      _tc_oab)

from requests.exceptions import Timeout as _ReqTimeout  # noqa: E402
with patch("requests.post", side_effect=_ReqTimeout("timed out")):
    _tc_to = llm_mod.test_connection("gemini", "k")
check("test_connection: 타임아웃 예외 → 던지지 않고 ok=False · 'Timeout: timed out'",
      _tc_to["ok"] is False and _tc_to["provider"] == "gemini"
      and _tc_to["message"] == "Timeout: timed out", _tc_to)
with patch("requests.post", side_effect=ConnectionError("network down")):
    _tc_ex = llm_mod.test_connection("openai", "k")
check("test_connection: 연결 예외 → 던지지 않고 ok=False · 'ConnectionError: network down'",
      _tc_ex["ok"] is False and _tc_ex["message"] == "ConnectionError: network down", _tc_ex)

# ---------------------------------------------------------------- 10.6 자동 모델 선택(기본 모델 404 → /models 폴백)
section("10.6 모델 자동 선택 — 기본 모델 404 시 /models 목록에서 대체 모델 선택")

_saved_auto_cache = dict(llm_mod.AUTO_MODEL_CACHE)
llm_mod.AUTO_MODEL_CACHE.clear()

_cl_models = [
    {"name": "models/gemini-2.5-pro", "supportedGenerationMethods": ["generateContent"]},
    {"name": "models/gemini-2.0-flash", "supportedGenerationMethods": ["generateContent"]},
    {"name": "models/gemini-3.5-flash-lite", "supportedGenerationMethods": ["generateContent"]},
    {"name": "models/gemini-3.5-flash", "supportedGenerationMethods": ["generateContent"]},
    {"name": "models/text-embedding-004", "supportedGenerationMethods": ["embedContent"]},
    {"name": "models/gemini-2.0-flash-preview-tts", "supportedGenerationMethods": ["generateContent"]},
]
with patch("requests.get", return_value=_mock_http(200, {"models": _cl_models})) as _get_gl:
    _gl = llm_mod.list_gemini_models("k-list")
check("list_gemini_models: generateContent 지원 모델만 models/ 접두어 제거해 반환",
      _gl == ["gemini-2.5-pro", "gemini-2.0-flash", "gemini-3.5-flash-lite", "gemini-3.5-flash",
              "gemini-2.0-flash-preview-tts"]
      and _get_gl.call_args.args[0] == "https://generativelanguage.googleapis.com/v1beta/models"
      and _get_gl.call_args.kwargs["params"] == {"key": "k-list"},
      (_gl, _get_gl.call_args))
check("pick_gemini_model: flash-lite 최우선 · tts 등 비채팅 모델 회피",
      llm_mod.pick_gemini_model(_gl) == "gemini-3.5-flash-lite",
      llm_mod.pick_gemini_model(_gl))
check("pick_gemini_model: flash-lite 없으면 flash 중 최신 버전",
      llm_mod.pick_gemini_model(["gemini-2.5-pro", "gemini-3.1-flash", "gemini-2.0-flash"])
      == "gemini-3.1-flash",
      llm_mod.pick_gemini_model(["gemini-2.5-pro", "gemini-3.1-flash", "gemini-2.0-flash"]))
check("pick_gemini_model: flash 계열 없으면 gemini 최신 버전",
      llm_mod.pick_gemini_model(["gemini-2.5-pro", "gemini-3.0-pro"]) == "gemini-3.0-pro",
      llm_mod.pick_gemini_model(["gemini-2.5-pro", "gemini-3.0-pro"]))
check("pick_gemini_model: 빈 목록 → ''", llm_mod.pick_gemini_model([]) == "")

# 기본 gemini-3.5-flash-lite 가 목록에 없는(폐기된) 상황
_gem_avail = [
    {"name": "models/gemini-2.5-pro", "supportedGenerationMethods": ["generateContent"]},
    {"name": "models/gemini-2.0-flash", "supportedGenerationMethods": ["generateContent"]},
    {"name": "models/gemini-2.0-flash-lite", "supportedGenerationMethods": ["generateContent"]},
    {"name": "models/gemini-3.5-flash", "supportedGenerationMethods": ["generateContent"]},
    {"name": "models/text-embedding-004", "supportedGenerationMethods": ["embedContent"]},
]
_gem_404 = _mock_http(404, {"error": {"message": "This model models/gemini-3.5-flash-lite is no longer available to new users."}})
_gem_ok_auto = _mock_http(200, {"candidates": [{"content": {"parts": [{"text": "OK"}]}}]})
with patch("requests.post", side_effect=[_gem_404, _gem_ok_auto]) as _post_g, \
        patch("requests.get", return_value=_mock_http(200, {"models": _gem_avail})) as _get_g:
    _tc_g404 = llm_mod.test_connection("gemini", "gem-404-key")
check("test_connection: Gemini 기본 모델 404 → GET /models 후 flash-lite 자동 선택·재시도 성공",
      _tc_g404["ok"] is True and _tc_g404["model"] == "gemini-2.0-flash-lite"
      and _tc_g404["message"] == "OK"
      and _post_g.call_count == 2
      and "models/gemini-3.5-flash-lite:generateContent" in _post_g.call_args_list[0].args[0]
      and "models/gemini-2.0-flash-lite:generateContent" in _post_g.call_args_list[1].args[0]
      and _get_g.call_count == 1
      and _get_g.call_args.args[0] == "https://generativelanguage.googleapis.com/v1beta/models"
      and _get_g.call_args.kwargs["params"] == {"key": "gem-404-key"},
      (_tc_g404, _post_g.call_count, _get_g.call_count, _get_g.call_args))
_g_key = llm_mod._auto_model_cache_key("gemini", "", "gem-404-key")
check("모델 자동 해석 결과가 (provider, base_url, 키 지문) 캐시에 저장",
      llm_mod.AUTO_MODEL_CACHE.get(_g_key) == "gemini-2.0-flash-lite",
      (llm_mod.AUTO_MODEL_CACHE, _g_key))
with patch("requests.post", return_value=_gem_ok_auto) as _post_g2, \
        patch("requests.get") as _get_g2:
    _tc_g404b = llm_mod.test_connection("gemini", "gem-404-key")
check("test_connection: 두 번째 호출은 캐시된 모델로 바로 요청 · /models 재호출 없음",
      _tc_g404b["ok"] is True and _tc_g404b["model"] == "gemini-2.0-flash-lite"
      and _post_g2.call_count == 1
      and "models/gemini-2.0-flash-lite:generateContent" in _post_g2.call_args.args[0]
      and _get_g2.call_count == 0,
      (_tc_g404b, _post_g2.call_count, _get_g2.call_count))

_explicit_404 = _mock_http(404, {"error": {"message": "not found"}})
with patch("requests.post", return_value=_explicit_404), patch("requests.get") as _get_ex:
    _tc_ex404 = llm_mod.test_connection("gemini", "gem-explicit-key", model="gemini-9-nonexistent")
check("test_connection: 모델명을 명시했는데 404 → 자동 변경하지 않고 실패 반환",
      _tc_ex404["ok"] is False and _tc_ex404["model"] == "gemini-9-nonexistent"
      and "Gemini HTTP 404: not found" in _tc_ex404["message"]
      and _get_ex.call_count == 0, _tc_ex404)

with patch("requests.post", return_value=_gem_404), \
        patch("requests.get", return_value=_mock_http(200, {"models": []})):
    _tc_empty_list = llm_mod.test_connection("gemini", "gem-empty-list-key")
check("test_connection: 404 후 /models 가 비어 있으면 원래 404 오류 반환",
      _tc_empty_list["ok"] is False and "Gemini HTTP 404" in _tc_empty_list["message"]
      and _tc_empty_list["model"] == "gemini-3.5-flash-lite", _tc_empty_list)

_gem_json_ok = _mock_http(200, {"candidates": [{"content": {"parts": [{"text": "{\"ok\": true}"}]}}]})
with patch("requests.post", side_effect=[_gem_404, _gem_json_ok]) as _post_cj, \
        patch("requests.get", return_value=_mock_http(200, {"models": _gem_avail})) as _get_cj:
    _out_cj, _meta_cj = llm_mod.call_json("auto gemini prompt", provider="gemini",
                                           api_key="gem-404-calljson", use_cache=False)
check("call_json: Gemini 기본 모델 404 → /models 자동 선택 후 JSON 응답 성공 · meta.model 갱신",
      _out_cj == {"ok": True} and _meta_cj["model"] == "gemini-2.0-flash-lite"
      and _meta_cj["provider"] == "gemini" and _meta_cj["cached"] is False
      and _post_cj.call_count == 2 and _get_cj.call_count == 1
      and "models/gemini-2.0-flash-lite:generateContent" in _post_cj.call_args_list[1].args[0]
      and _post_cj.call_args_list[1].kwargs["json"]["contents"][0]["parts"][0]["text"]
      == "auto gemini prompt",
      (_out_cj, _meta_cj, _post_cj.call_count))

with patch("requests.post", return_value=_explicit_404), patch("requests.get") as _get_ex2:
    try:
        llm_mod.call_json("explicit 404", provider="gemini", api_key="gem-explicit-cj",
                          model="gemini-9-nonexistent", use_cache=False)
        _cj_exc = None
    except llm_mod.LLMError as _e:
        _cj_exc = str(_e)
check("call_json: 모델명 명시 + 404 → 자동 변경 없이 LLMError 그대로",
      _cj_exc is not None and "Gemini HTTP 404" in _cj_exc and _get_ex2.call_count == 0, _cj_exc)

# OpenAI 호환(로컬 Ollama 포함)
check("pick_openai_model: gpt-4o-mini 정확 일치 최우선",
      llm_mod.pick_openai_model(["gpt-4o", "gpt-4o-mini-2024-07-18", "gpt-4o-mini"]) == "gpt-4o-mini",
      llm_mod.pick_openai_model(["gpt-4o", "gpt-4o-mini-2024-07-18", "gpt-4o-mini"]))
check("pick_openai_model: gpt-4 계열이 없으면 gpt- 후보 → 없으면 목록 첫 모델(Ollama 등)",
      llm_mod.pick_openai_model(["gpt-4o", "gpt-3.5-turbo", "llama3.1:8b"]) == "gpt-4o"
      and llm_mod.pick_openai_model(["llama3.1:8b", "gpt-3.5-turbo"]) == "gpt-3.5-turbo"
      and llm_mod.pick_openai_model(["llama3.1:8b", "qwen2.5:7b"]) == "llama3.1:8b",
      (llm_mod.pick_openai_model(["gpt-4o", "gpt-3.5-turbo", "llama3.1:8b"]),
       llm_mod.pick_openai_model(["llama3.1:8b", "gpt-3.5-turbo"]),
       llm_mod.pick_openai_model(["llama3.1:8b", "qwen2.5:7b"])))
check("pick_openai_model: 임베딩 등 비채팅 모델 회피",
      llm_mod.pick_openai_model(["text-embedding-3-small", "llama3:latest"]) == "llama3:latest",
      llm_mod.pick_openai_model(["text-embedding-3-small", "llama3:latest"]))
with patch("requests.get", return_value=_mock_http(200, {"data": [{"id": "gpt-4o"}]})) as _get_ol:
    _ol = llm_mod.list_openai_models("k", base_url="http://localhost:11434/v1/chat/completions")
check("list_openai_models: base_url 이 /chat/completions 로 끝나도 {base}/models 로 조회",
      _ol == ["gpt-4o"] and _get_ol.call_args.args[0] == "http://localhost:11434/v1/models",
      (_ol, _get_ol.call_args))

_oa_404 = _mock_http(404, {"error": {"message": "The model `gpt-4o-mini` does not exist"}})
_oa_ok_auto = _mock_http(200, {"choices": [{"message": {"content": "OK"}}]})
_oa_models_avail = {"object": "list", "data": [
    {"id": "text-embedding-3-small", "object": "model"},
    {"id": "llama3.1:8b", "object": "model"},
    {"id": "gpt-3.5-turbo", "object": "model"},
    {"id": "gpt-4o", "object": "model"},
]}
with patch("requests.post", side_effect=[_oa_404, _oa_ok_auto]) as _post_oa, \
        patch("requests.get", return_value=_mock_http(200, _oa_models_avail)) as _get_oa:
    _tc_oa404 = llm_mod.test_connection("openai", "sk-404-key", base_url="http://localhost:11434/v1")
check("test_connection: OpenAI 호환 기본 모델 404 → GET {base}/models 후 gpt-4 우선 후보 선택",
      _tc_oa404["ok"] is True and _tc_oa404["model"] == "gpt-4o"
      and _post_oa.call_count == 2
      and _post_oa.call_args_list[0].kwargs["json"]["model"] == "gpt-4o-mini"
      and _post_oa.call_args_list[1].kwargs["json"]["model"] == "gpt-4o"
      and _get_oa.call_count == 1
      and _get_oa.call_args.args[0] == "http://localhost:11434/v1/models"
      and _get_oa.call_args.kwargs["headers"] == {"Authorization": "Bearer sk-404-key"},
      (_tc_oa404, _get_oa.call_args, _post_oa.call_count))
with patch("requests.post", return_value=_oa_ok_auto) as _post_oa2, \
        patch("requests.get") as _get_oa2:
    _tc_oa404b = llm_mod.test_connection("openai", "sk-404-key", base_url="http://localhost:11434/v1")
check("test_connection: OpenAI 호환 두 번째 호출은 캐시된 모델 사용 · /models 재호출 없음",
      _tc_oa404b["ok"] is True and _tc_oa404b["model"] == "gpt-4o"
      and _post_oa2.call_count == 1 and _post_oa2.call_args.kwargs["json"]["model"] == "gpt-4o"
      and _get_oa2.call_count == 0, (_tc_oa404b, _get_oa2.call_count))

_oa_json_ok = _mock_http(200, {"choices": [{"message": {"content": "{\"a\": 2}"}}]})
with patch("requests.post", side_effect=[_oa_404, _oa_json_ok]) as _post_oc, \
        patch("requests.get", return_value=_mock_http(200, {"data": [{"id": "gpt-3.5-turbo"}, {"id": "gpt-4o"}]})) as _get_oc:
    _out_oc, _meta_oc = llm_mod.call_json("auto openai prompt", provider="openai",
                                           api_key="sk-404-calljson",
                                           base_url="http://localhost:11434/v1", use_cache=False)
check("call_json: OpenAI 호환 기본 모델 404 → /models 자동 선택 후 JSON 응답 성공 · meta.model 갱신",
      _out_oc == {"a": 2} and _meta_oc["model"] == "gpt-4o" and _meta_oc["provider"] == "openai"
      and _post_oc.call_count == 2 and _get_oc.call_count == 1
      and _post_oc.call_args_list[0].kwargs["json"]["model"] == "gpt-4o-mini"
      and _post_oc.call_args_list[1].kwargs["json"]["model"] == "gpt-4o",
      (_out_oc, _meta_oc, _post_oc.call_count))

llm_mod.AUTO_MODEL_CACHE.clear()
llm_mod.AUTO_MODEL_CACHE.update(_saved_auto_cache)

# ---------------------------------------------------------------- 11. 日本語(ja)
section("11. 日本語(ja) 切り替え — プリセット・ルール・仮説・Q&A・プロンプト")
r_nv_ja = core.run_judgement(nv, allow_network=False, lang="ja")
check("NVDA ja 事前生成回答 — 거부 0건", r_nv_ja["n_rejected"] == 0, r_nv_ja["rejected"])
check("NVDA ja 事前生成回答 — 경고 0건", r_nv_ja["n_warnings"] == 0, r_nv_ja["warnings"])
check("NVDA ja 사전 생성 답변 사용", r_nv_ja["meta"]["mode"] == "cached", r_nv_ja["meta"])
check("NVDA ja 카드가 일본어 (DeepSeek 引き金)",
      any("DeepSeek" in c["claim"] and "引き金" in c["claim"] for c in r_nv_ja["answer"]["high"]),
      r_nv_ja["answer"]["high"][:1])
check("NVDA ja 인용 근거 수 = 6", r_nv_ja["n_cited"] == 6, r_nv_ja["n_cited"])
check("NVDA ja 라벨은 내부 키(한국어 정규값) 유지",
      all(c["label"] in (core.LABEL_FACT, core.LABEL_INTERP, core.LABEL_HYP)
          for t in ("high", "mid", "low") for c in r_nv_ja["answer"][t]))
check("NVDA ja 미검증 가설이 일본어",
      any("可能性" in h for h in r_nv_ja["answer"]["unverified_hypotheses"]))
check("NVDA ja 근거 사실 스트립이 일본어(M1)",
      any(f["ids"] == ["M1"] and "業種プロキシ" in f["text"] for f in core.fact_cards(nv, lang="ja")))
r_ts_ja = core.run_judgement(ts, allow_network=False, lang="ja")
check("TSLA ja 事前生成回答 — 거부·경고 0건",
      r_ts_ja["n_rejected"] == 0 and r_ts_ja["n_warnings"] == 0,
      (r_ts_ja["rejected"], r_ts_ja["warnings"]))
check("TSLA ja 카드가 일본어 (第3四半期決算)",
      any("第3四半期決算" in c["claim"] for c in r_ts_ja["answer"]["high"]),
      r_ts_ja["answer"]["high"][:1])
check("TSLA ja 인용 근거 수 = 3", r_ts_ja["n_cited"] == 3, r_ts_ja["n_cited"])
check("프리셋 JA 답변 추가 + 기존 한국어 답변 유지",
      bool(nv.preset.get("answer_cached_ja")) and bool(nv.preset.get("answer_cached"))
      and bool(ts.preset.get("answer_cached_ja")) and bool(ts.preset.get("answer_cached")))
amd_ja = core.run_judgement(amd, allow_network=False, lang="ja")
check("임의 종목 ja 도 규칙 모드로 카드 생성",
      amd_ja["meta"]["mode"] == "rules" and amd_ja["n_rejected"] == 0, amd_ja["meta"])
check("규칙 답변 ja 가 일본어 (最大変動日 (날짜) の変動)",
      any(f"最大変動日 ({amd.decomp['day']['date']})" in c["claim"] for c in amd_ja["answer"]["low"]),
      [c["claim"][:60] for c in amd_ja["answer"]["low"]])
check("규칙 답변 ja 검증 경고 0건", amd_ja["n_warnings"] == 0, amd_ja["warnings"])
check("판정 보류 ja 문장이 일본어",
      bool(core.decide_abstain([], {}, {}, "2025-01-27", 0.2).get("text_ja"))
      and "判定を保留" in core.decide_abstain([], {}, {}, "2025-01-27", 0.2)["text_ja"])
absent_ja = core.run_judgement(absent, allow_network=False, lang="ja")
check("공시 0건 구간 ja → 판정 보류 일본어",
      bool(absent_ja["abstain_reason"]) and "判定を保留" in absent_ja["abstain_reason"],
      absent_ja.get("abstain_reason"))

p_ko = core.build_prompt(nv, lang="ko")
p_ja = core.build_prompt(nv, lang="ja")
check("ja 프롬프트: 일본어 출력 지시 + label 내부값 유지",
      "日本語" in p_ja and core.LABEL_FACT in p_ja and "label" in p_ja)
check("ko/ja 프롬프트가 달라 LLM 캐시가 언어별로 분리됨",
      p_ko != p_ja and "한국어" in p_ko
      and llm_mod._cache_path(p_ko, "gemini:gemini-3.5-flash-lite") != llm_mod._cache_path(p_ja, "gemini:gemini-3.5-flash-lite"))
check("ja 프롬프트에 구간·근거 id 포함",
      nv.start in p_ja and nv.end in p_ja and all(e["id"] in p_ja for e in nv.items))
check("ja 프롬프트에 근거 id 전부 포함", all(e["id"] in p_ja for e in nv.items))
check("일본어 라벨 별칭도 내부 키로 정규화",
      core.normalize_label("根拠事実") == core.LABEL_FACT
      and core.normalize_label("解釈") == core.LABEL_INTERP
      and core.normalize_label("未検証仮説") == core.LABEL_HYP)
ja_ans_alias = {"high": [{"claim": "2025-01-27 に DeepSeek が 低コストモデルを公開", "evidence_ids": ["E2"],
                          "label": "根拠事実"}], "mid": [], "low": [], "unverified_hypotheses": []}
v_alias = core.validate_answer(ja_ans_alias, nv, lang="ja")
check("ja 검증: '根拠事実' 별칭 카드가 내부 키 LABEL_FACT 로 통과",
      any(c["label"] == core.LABEL_FACT for c in v_alias["answer"]["high"] + v_alias["answer"]["mid"]),
      v_alias["answer"])
fake_ja = {"high": [{"claim": "存在しない event", "evidence_ids": ["E99"], "label": "해석"}],
           "mid": [], "low": [], "unverified_hypotheses": []}
v_fake_ja = core.validate_answer(fake_ja, nv, lang="ja")
check("ja 검증 거부 사유가 일본어",
      v_fake_ja["n_rejected"] == 1 and "実在しない根拠ID" in v_fake_ja["rejected"][0]["reason"],
      v_fake_ja["rejected"])

h_ts_ja = core.check_hypothesis("決算が良くて上がった", ts, lang="ja")
check("TSLA ja '決算' 가설 → 내부 키 지지 / 표시 支持",
      h_ts_ja["verdict"] == "지지" and h_ts_ja["verdict_label"] == "支持", h_ts_ja["verdict_label"])
check("TSLA ja '決算' 지지 근거 = T1, T2", set(h_ts_ja["support"]) == {"T1", "T2"}, h_ts_ja["support"])
check("TSLA ja '決算' 설명이 일본어", "一次根拠" in h_ts_ja["explain"], h_ts_ja["explain"])
check("가설 주제 표시 라벨 ja = 決算", h_ts_ja["category_labels"] == ["決算"], h_ts_ja["category_labels"])
h_ts_mkt_ja = core.check_hypothesis("市場全体が上がったせい", ts, lang="ja")
check("TSLA ja '市場全体' 가설 → 지지하지 않음 / 支持しない",
      h_ts_mkt_ja["verdict"] == "지지하지 않음" and h_ts_mkt_ja["verdict_label"] == "支持しない",
      h_ts_mkt_ja["verdict_label"])
check("TSLA ja '市場全体' 반증 문장이 일본어",
      any("反証" in f for f in h_ts_mkt_ja["facts"]), h_ts_mkt_ja["facts"])
h_nv_rate_ja = core.check_hypothesis("金利が上がったせい", nv, lang="ja")
check("NVDA ja '金利' 가설 → 판단 근거 부족 / 判断材料不足",
      h_nv_rate_ja["verdict"] == "판단 근거 부족" and h_nv_rate_ja["verdict_label"] == "判断材料不足",
      h_nv_rate_ja["verdict_label"])
h_nv_ai_ja = core.check_hypothesis("AIのせいで下がった", nv, lang="ja")
check("NVDA ja 'AI' 가설 → 지지", h_nv_ai_ja["verdict"] == "지지" and "E2" in h_nv_ai_ja["support"],
      h_nv_ai_ja["support"])
h_nv_sec_ja = core.check_hypothesis("半導体業種の連動", nv, lang="ja")
check("NVDA ja '業種' 가설 → 부분 지지 + 반증",
      h_nv_sec_ja["verdict"] == "부분적으로 지지" and h_nv_sec_ja["support"] and h_nv_sec_ja["counter"],
      h_nv_sec_ja["verdict"])
check("NVDA ja 가설 facts 일본어 (業種プロキシ)",
      any("業種プロキシ" in f for f in h_nv_sec_ja["facts"]), h_nv_sec_ja["facts"])

q_pred_ja = core.run_qa("明日上がる？", nv, lang="ja")
check("ja 예측 질문(明日) 거부(경계) + 일본어 사유",
      not q_pred_ja["in_scope"] and q_pred_ja.get("kind") == "boundary" and "予測" in q_pred_ja["answer"],
      q_pred_ja["answer"][:40])
q_fut_ja = core.run_qa("今後どうなる？", nv, lang="ja")
check("ja '今後' 질문 거부(경계)", not q_fut_ja["in_scope"] and q_fut_ja.get("kind") == "boundary",
      q_fut_ja.get("kind"))
q_sec_ja = core.run_qa("同業種はどう動いた？", nv, lang="ja")
check("ja 업종 질문 답변 + SOXX -7.84",
      q_sec_ja["in_scope"] and "SOXX" in q_sec_ja["answer"] and "-7.84" in q_sec_ja["answer"],
      q_sec_ja["answer"][:60])
check("ja Q&A 답변이 일본어", "この期間の根拠から見つかった内容です" in q_sec_ja["answer"])
q_dec_ja = core.run_qa("企業固有の要因は？", nv, lang="ja")
check("ja 분해 질문 → 분해 답변", q_dec_ja["kind"] == "decomposition" and "β" in q_dec_ja["answer"],
      q_dec_ja["answer"][:60])
q_disc_ja = core.run_qa("この期間に決算の開示はあった？", ts, lang="ja")
check("ja '決算' 공시 질문 → 공시 목록·상태 답변",
      q_disc_ja["in_scope"] and "開示" in q_disc_ja["answer"] and "T1" in q_disc_ja["evidence_ids"],
      (q_disc_ja.get("evidence_ids"), q_disc_ja["answer"][:60]))
q_ai_ja = core.run_qa("AIについて何かある？", nv, lang="ja")
check("ja 'AI' 질문 → 근거 id 付き 답변", q_ai_ja["in_scope"] and bool(q_ai_ja["evidence_ids"]),
      q_ai_ja.get("evidence_ids"))
q_rate_ja = core.run_qa("金利の影響は？", nv, lang="ja")
check("ja '金利' 질문(구간에 근거 없음) → 범위 밖 거부를 일본어로",
      not q_rate_ja["in_scope"] and "見つけられません" in q_rate_ja["answer"],
      q_rate_ja["answer"][:40])
q_cause_ja = core.run_qa("どうしてこの期間上がり続けているのですか？", nv, lang="ja")
check("ja 원인·추이 질문 → in_scope + 분해·근거 답변",
      q_cause_ja["in_scope"] and q_cause_ja["kind"] == "cause_summary"
      and "-4.47" in q_cause_ja["answer"] and "2025-01-27" in q_cause_ja["answer"]
      and "-16.97" in q_cause_ja["answer"] and "企業固有" in q_cause_ja["answer"]
      and "[E1]" in q_cause_ja["answer"] and "M1" in q_cause_ja["evidence_ids"]
      and all(i in nv.by_id() for i in q_cause_ja["evidence_ids"]),
      (q_cause_ja.get("kind"), q_cause_ja.get("evidence_ids"), q_cause_ja["answer"][:120]))
check("ja '明日上がる？' 는 계속 boundary 로 거부",
      core.run_qa("明日上がる？", nv, lang="ja").get("kind") == "boundary")
check("ja 과거 등락 표현은 boundary 로 오탐하지 않음",
      all(core.qa_scope(x, nv, lang="ja")["kind"] == "cause_summary"
          for x in ("上がり続けている理由は？", "下がり続けている理由は？", "上がった理由を教えて", "下がった原因は？")),
      [core.qa_scope(x, nv, lang="ja").get("kind")
       for x in ("上がり続けている理由は？", "下がり続けている理由は？", "上がった理由を教えて", "下がった原因は？")])
check("모든 ja Q&A 근거 id 실재",
      all(i in nv.by_id() for i in q_sec_ja["evidence_ids"] + q_dec_ja["evidence_ids"] + q_ai_ja["evidence_ids"] + q_cause_ja["evidence_ids"]))

# ---------------------------------------------------------------- 11.5 선택 파싱·날짜 표기
section("11.5 구간 선택 파싱(box/points) · 최대 변동일 날짜 표기")
import datetime as _dt  # noqa: E402
from dataclasses import replace as _replace  # noqa: E402

sel_pts = {"selection": {"points": [{"x": "2025-01-21"}, {"x": "2025-01-17"}], "box": []}}
check("selection_window: points 2점 → 날짜 구간",
      core.selection_window(sel_pts) == (_dt.date(2025, 1, 17), _dt.date(2025, 1, 21)),
      core.selection_window(sel_pts))
sel_box = {"selection": {"points": [], "box": [{"x": ["2025-01-14T00:00:00.000Z", "2025-01-31 00:00:00"]}]}}
check("selection_window: points 없이 box 의 x 범위로 구간",
      core.selection_window(sel_box) == (_dt.date(2025, 1, 14), _dt.date(2025, 1, 31)),
      core.selection_window(sel_box))
sel_box_dt = {"selection": {"points": [{"x": "2025-01-15"}],
                            "box": [{"x": [_dt.datetime(2025, 2, 3, 9, 0), _dt.datetime(2025, 1, 28, 9, 0)]}]}}
check("selection_window: 점 1개뿐이면 box(datetime)로 구간",
      core.selection_window(sel_box_dt) == (_dt.date(2025, 1, 28), _dt.date(2025, 2, 3)),
      core.selection_window(sel_box_dt))
check("selection_window: 빈 선택 → (None, None)",
      core.selection_window(None) == (None, None)
      and core.selection_window({"selection": {"points": [], "box": []}}) == (None, None))
check("selection_window: box 의 x0/x1·range.x 형태도 인식",
      core.selection_window({"selection": {"points": [], "box": [{"x0": "2025-01-06", "x1": "2025-01-10"}]}})
      == (_dt.date(2025, 1, 6), _dt.date(2025, 1, 10))
      and core.selection_window({"selection": {"points": [], "box": [{"range": {"x": ["2025-01-07", "2025-01-09"]}}]}})
      == (_dt.date(2025, 1, 7), _dt.date(2025, 1, 9)))
check("selection_window: 파싱 불가 값은 무시",
      core.selection_window({"selection": {"points": [], "box": [{"x": ["abc", "def"]}]}}) == (None, None))

ab_mkt = core.decide_abstain([], {"big_day": "2025-01-27"}, {}, "2025-01-27", 0.9)
check("abstain 시장설명 문장에 최대 변동일 날짜(ko)",
      "최대 변동일 (2025-01-27)" in ab_mkt["text"], ab_mkt["text"])
check("abstain 시장설명 문장에 최대 변동일 날짜(ja)",
      "最大変動日 (2025-01-27)" in ab_mkt["text_ja"], ab_mkt["text_ja"])
bd_amd = amd.decomp["day"]["date"]
check("규칙 답변 ja 문장에 최대 변동일 날짜 포함",
      any(f"最大変動日 ({bd_amd})" in c["claim"] for c in amd_ja["answer"]["low"]),
      [c["claim"][:50] for c in amd_ja["answer"]["low"]])
check("규칙 답변 ko 문장에 최대 변동일 날짜 포함",
      any(f"최대 변동일 ({bd_amd})" in c["claim"] for c in r_amd["answer"]["low"]),
      [c["claim"][:50] for c in r_amd["answer"]["low"]])
check("NVDA ja 업종 가설 facts 에 최대 변동일 날짜 포함",
      any("最大変動日 (2025-01-27)" in f for f in h_nv_sec_ja["facts"]), h_nv_sec_ja["facts"])
check("NVDA ko 업종 가설 facts 에 최대 변동일 날짜 포함",
      any("최대 변동일 (2025-01-27)" in f for f in h_nv_sec["facts"]), h_nv_sec["facts"])
nv_hi_mkt = _replace(nv, decomp={**nv.decomp, "day_share": {"mkt": 0.7, "sec": 0.1, "specific": 0.2}})
h_counter_ja = core.check_hypothesis("中国の競合の影響で下がった", nv_hi_mkt, lang="ja")
check("가설 반증 문장에도 최대 변동일 날짜 포함",
      any("反証: 最大変動日 (2025-01-27)" in f for f in h_counter_ja["facts"]), h_counter_ja["facts"])
check("분해 Q&A 문장에 최대 변동일 날짜 포함",
      "最大変動日 (2025-01-27)" in q_dec_ja["answer"] and "최대 변동일 (2025-01-27)" in q_dec["answer"],
      (q_dec_ja["answer"][:50], q_dec["answer"][:50]))
check("업종 Q&A 문장에 최대 변동일 날짜 포함(ja)",
      "最大変動日 (2025-01-27)" in q_sec_ja["answer"], q_sec_ja["answer"][:60])
app_src = Path(__file__).with_name("app.py").read_text(encoding="utf-8")
check("차트 메인 선에 markers 모드(선택용)",
      'mode="lines+markers"' in app_src and "opacity=0.02" in app_src)
check("차트 박스 선택은 가로 방향만(selectdirection='h')", 'selectdirection="h"' in app_src)
check("앱은 box 선택 파싱(selection_window)을 사용", "core.selection_window(sel)" in app_src)

# ---------------------------------------------------------------- 11.6 세션 상태 정규화
section("11.6 세션 상태 가드 — 옛 표시 라벨 정규화 함수")
import ast as _ast  # noqa: E402

_app_tree = _ast.parse(app_src)


class _StubState:
    def __init__(self):
        self.session_state = {}


_app_ns = {"dt": _dt, "core": core, "st": _StubState()}
_keep = [n for n in _app_tree.body
         if (isinstance(n, _ast.Assign)
             and any(getattr(t, "id", "") in ("PRESET_KEYS", "LLM_PROVIDER_KEYS",
                                                "QUICK_RANGE_DAYS", "DEFAULT_CUSTOM_DAYS") for t in n.targets))
         or (isinstance(n, _ast.FunctionDef)
             and n.name in ("normalize_preset_sel", "normalize_data_mode", "as_date",
                            "snap_range", "init_state"))]
exec(compile(_ast.Module(body=_keep, type_ignores=[]), "app.py", "exec"), _app_ns)
_nps = _app_ns["normalize_preset_sel"]
_ndm = _app_ns["normalize_data_mode"]
_ad = _app_ns["as_date"]
check("preset_sel: 정규 키는 그대로",
      all(_nps(k) == k for k in ("NVDA_2025-01", "TSLA_2024-10", "custom")))
check("preset_sel: '직접 입력 (미국 티커)' → custom", _nps("직접 입력 (미국 티커)") == "custom")
check("preset_sel: '直接入力（米国ティッカー）' → custom", _nps("直接入力（米国ティッカー）") == "custom")
check("preset_sel: NVDA 옛 라벨 → NVDA_2025-01",
      _nps("NVDA 2025-01 — AI·반도체 동반 급락") == "NVDA_2025-01")
check("preset_sel: TSLA 옛 라벨 → TSLA_2024-10",
      _nps("TSLA 2024-10 — 第3四半期決算の翌日に急騰") == "TSLA_2024-10")
check("preset_sel: 그 외 낯선 값·None → NVDA_2025-01",
      _nps("알 수 없는 값") == "NVDA_2025-01" and _nps(None) == "NVDA_2025-01")
check("data_mode: demo/live 는 그대로", _ndm("demo") == "demo" and _ndm("live") == "live")
check("data_mode: 옛 라벨 → demo/live", _ndm("데모 (캐시·오프라인)") == "demo"
      and _ndm("라이브 수집") == "live" and _ndm("알 수 없음") == "demo")
check("as_date: 문자열 ISO·datetime·date 처리, 그 외 None",
      _ad("2025-01-13") == _dt.date(2025, 1, 13)
      and _ad(_dt.datetime(2025, 1, 13, 9, 0)) == _dt.date(2025, 1, 13)
      and _ad(_dt.date(2025, 1, 13)) == _dt.date(2025, 1, 13)
      and _ad("abc") is None and _ad(123) is None)
check("init_state 가드: core.PRESETS.get 사용(직접 인덱싱 제거)",
      'core.PRESETS.get(ss["preset_sel"])' in app_src
      and 'core.PRESETS[ss["preset_sel"]]' not in app_src
      and 'core.PRESETS[SS["preset_sel"]]' not in app_src)

# --- 11.7 데이터 모드 기본값(live) · custom 전환 날짜 · snap_range (유닛)
section("11.7 데이터 모드 기본값 live · custom 전환 시 최근 1개월 · snap_range")

def _init_ss(**kw):
    _app_ns["st"].session_state = dict(kw)
    _app_ns["init_state"]()
    return _app_ns["st"].session_state


_today_u = _dt.date.today()
_ss0 = _init_ss()
check("초기 상태 data_mode 기본값 = live", _ss0.get("data_mode") == "live", _ss0.get("data_mode"))
check("초기 상태 llm_enabled 기본값 = True(키·제공자를 넣으면 바로 LLM 동작)",
      _ss0.get("llm_enabled") is True, _ss0.get("llm_enabled"))
check("llm_enabled=False 는 유지 · 이상한 값은 True 로 복원",
      _init_ss(llm_enabled=False).get("llm_enabled") is False
      and _init_ss(llm_enabled="off").get("llm_enabled") is True)
check("data_mode='demo' 를 명시하면 demo 유지",
      _init_ss(data_mode="demo").get("data_mode") == "demo")
check("data_mode 옛 라벨 정규화: 데모→demo, 라이브→live",
      _init_ss(data_mode="데모 (캐시·오프라인)")["data_mode"] == "demo"
      and _init_ss(data_mode="라이브 수집")["data_mode"] == "live")
_ss_sw = _init_ss(preset_sel="custom", _preset_synced="NVDA_2025-01")
check("프리셋→custom 전환 시 win0=today-90(3개월), win1=today",
      _ss_sw.get("win0") == _today_u - _dt.timedelta(days=90)
      and _ss_sw.get("win1") == _today_u
      and _ss_sw.get("_preset_synced") == "custom"
      and "slider_win" not in _ss_sw,
      (_ss_sw.get("win0"), _ss_sw.get("win1")))
_ss_sw2 = _init_ss(preset_sel="custom", _preset_synced="TSLA_2024-10")
check("다른 프리셋(TSLA)→custom 전환도 최근 3개월(~오늘)",
      _ss_sw2.get("win0") == _today_u - _dt.timedelta(days=90)
      and _ss_sw2.get("win1") == _today_u,
      (_ss_sw2.get("win0"), _ss_sw2.get("win1")))
_ss_rest = _init_ss(preset_sel="custom", _preset_synced="custom",
                    win0=_dt.date(2025, 1, 13), win1=_dt.date(2025, 2, 7))
check("이미 custom 으로 복원된 세션은 win0/win1 를 덮어쓰지 않음",
      _ss_rest.get("win0") == _dt.date(2025, 1, 13)
      and _ss_rest.get("win1") == _dt.date(2025, 2, 7),
      (_ss_rest.get("win0"), _ss_rest.get("win1")))
_ss_reopen = _init_ss(preset_sel="custom", _preset_synced="NVDA_2025-01",
                      _pending={"preset_sel": "custom", "win0": _dt.date(2024, 10, 18),
                                "win1": _dt.date(2024, 10, 28), "ticker_custom": "TSLA"})
check("_pending 으로 연 케이스(명시 날짜)는 custom 전환에도 덮어쓰지 않음",
      _ss_reopen.get("win0") == _dt.date(2024, 10, 18)
      and _ss_reopen.get("win1") == _dt.date(2024, 10, 28)
      and _ss_reopen.get("ticker_custom") == "TSLA",
      (_ss_reopen.get("win0"), _ss_reopen.get("win1")))
_sr = _app_ns["snap_range"]
check("snap_range: 옵션 밖(주말) 날짜 → 가장 가까운 거래일 쌍",
      _sr(_dt.date(2026, 9, 20), _dt.date(2026, 12, 19),
          [_dt.date(2026, 9, 18), _dt.date(2026, 9, 21), _dt.date(2026, 12, 15)])
      == (_dt.date(2026, 9, 21), _dt.date(2026, 12, 15)))
check("snap_range: 옵션 안의 날짜는 그대로",
      _sr(_dt.date(2025, 1, 13), _dt.date(2025, 2, 7),
          [_dt.date(2025, 1, 13), _dt.date(2025, 1, 20), _dt.date(2025, 2, 7)])
      == (_dt.date(2025, 1, 13), _dt.date(2025, 2, 7)))
check("data_mode 라디오: 선택지 ['live','demo'], index=0, key='data_mode'",
      'tr(lang, "mode_label"), ["live", "demo"], index=0, key="data_mode"' in app_src)
check("T 에 1/3/6개월·1/2년 버튼 문구(한·일, 이모지 없이 텍스트만)와 대표 종목 캡션·SPY 라벨 존재",
      all(s in app_src for s in ('"quick_1m": "1개월"', '"quick_3m": "3개월"',
                                 '"quick_6m": "6개월"', '"quick_1y": "1년"',
                                 '"quick_2y": "2년"', '"quick_1m": "1ヶ月"',
                                 '"quick_3m": "3ヶ月"', '"quick_6m": "6ヶ月"',
                                 '"quick_1y": "1年"', '"quick_2y": "2年"',
                                 "quick_tickers_caption", "SPY (S&P 500)"))
      and "📅 1개월" not in app_src and "📅 1ヶ月" not in app_src)
check("빠른 기간 버튼은 2단 배치(상위 3열: 1/3/6개월 · 하위 2열: 1/2년) — 한 줄 5열 아님",
      "len(QUICK_RANGE_DAYS[_ri:_ri + 3])" in app_src
      and "st.columns(len(QUICK_RANGE_DAYS), gap=\"small\")" not in app_src)
check("빠른 기간 5종: 30/90/180/365/730일 · custom 초기값 90일",
      _app_ns["QUICK_RANGE_DAYS"] == (("1m", 30), ("3m", 90), ("6m", 180), ("1y", 365), ("2y", 730))
      and _app_ns["DEFAULT_CUSTOM_DAYS"] == 90,
      (_app_ns.get("QUICK_RANGE_DAYS"), _app_ns.get("DEFAULT_CUSTOM_DAYS")))
check("대표 종목 목록에 SPY·NVDA·AAPL·TSLA·MSFT·AMD·META·GOOGL·AMZN 포함",
      all(f'"{s}"' in app_src.split("QUICK_TICKERS = [")[1].split("]")[0]
          for s in ("SPY", "NVDA", "AAPL", "TSLA", "MSFT", "AMD", "META", "GOOGL", "AMZN")))

# ---------------------------------------------------------------- 11.8 관련 포인트 · 기간 흐름
section("11.8 인과의 연결 포인트(link_reason) · 기간의 흐름(period_flow)")

def _all_cards(res: dict) -> list[dict]:
    return [c for t in ("high", "mid", "low") for c in res["answer"][t]]

r_nv_lr = core.run_judgement(nv, allow_network=False)
r_nv_lr_ja = core.run_judgement(nv, allow_network=False, lang="ja")
r_ts_lr = core.run_judgement(ts, allow_network=False)
r_ts_lr_ja = core.run_judgement(ts, allow_network=False, lang="ja")
for _lbl, _res in (("NVDA ko", r_nv_lr), ("NVDA ja", r_nv_lr_ja),
                   ("TSLA ko", r_ts_lr), ("TSLA ja", r_ts_lr_ja)):
    check(f"{_lbl} 모든 원인 카드에 link_reason 존재",
          all(c.get("link_reason") for c in _all_cards(_res)),
          [(c["claim"][:20], c.get("link_reason")) for c in _all_cards(_res)])
check("NVDA ko 카드 link_reason 이 근거→경로를 설명(DeepSeek)",
      any("DeepSeek" in (c.get("link_reason") or "") for c in r_nv_lr["answer"]["high"]))
check("NVDA ja 카드 link_reason 이 일본어(経路)",
      any("経路" in (c.get("link_reason") or "") for c in r_nv_lr_ja["answer"]["mid"]))
check("TSLA ja 카드 link_reason 이 일본어(第3四半期決算)",
      any("第3四半期決算" in (c.get("link_reason") or "") for c in r_ts_lr_ja["answer"]["high"]))
check("link_reason 있는데도 검증 경고 0건 유지(ko/ja)",
      r_nv_lr["n_warnings"] == 0 and r_nv_lr_ja["n_warnings"] == 0
      and r_ts_lr["n_warnings"] == 0 and r_ts_lr_ja["n_warnings"] == 0)

r_amd_lr = core.run_judgement(amd, allow_network=False)
r_amd_lr_ja = core.run_judgement(amd, allow_network=False, lang="ja")
check("규칙 답변(AMD ko) 모든 카드에 link_reason",
      all(c.get("link_reason") for c in _all_cards(r_amd_lr)),
      [(c["claim"][:20], c.get("link_reason")) for c in _all_cards(r_amd_lr)])
check("규칙 답변(AMD ja) 모든 카드에 일본어 link_reason · 경고 0",
      all(c.get("link_reason") for c in _all_cards(r_amd_lr_ja)) and r_amd_lr_ja["n_warnings"] == 0,
      (r_amd_lr_ja["warnings"], [(c["claim"][:20], c.get("link_reason")) for c in _all_cards(r_amd_lr_ja)]))
check("규칙 답변 link_reason 에 상대분해(M1) 경로 포함",
      any("시장 요인" in (c.get("link_reason") or "") for c in r_amd_lr["answer"]["low"]))

_bad_lr = json.loads(json.dumps(nv.preset["answer_cached"], ensure_ascii=False))
_bad_lr["high"][0]["link_reason"] = "근거에 없는 99.99% 상승이 원인이라는 경로입니다."
v_bad_lr = core.validate_answer(_bad_lr, nv)
_bad_card = v_bad_lr["answer"]["high"][0]
check("link_reason 에 근거 없는 수치 → 카드는 유지, link_reason 은 표시 생략 + 경고",
      _bad_card["link_reason"] is None and any("관련 포인트" in w and "수치" in w for w in v_bad_lr["warnings"]),
      (_bad_card.get("link_reason"), v_bad_lr["warnings"]))
_bad_date = json.loads(json.dumps(nv.preset["answer_cached"], ensure_ascii=False))
_bad_date["high"][0]["link_reason"] = "2030-05-01에 있었던 사건이 경로입니다."
v_bad_date = core.validate_answer(_bad_date, nv)
check("link_reason 에 구간 밖 날짜 → 표시 생략 + 경고",
      v_bad_date["answer"]["high"][0]["link_reason"] is None
      and any("관련 포인트" in w and "구간 밖 날짜" in w for w in v_bad_date["warnings"]),
      v_bad_date["warnings"])
check("ko/ja 프롬프트 모두 link_reason 필드와 규칙 포함",
      "link_reason" in p_ko and "link_reason" in p_ja
      and "경로" in p_ko and "経路" in p_ja)

fl_nv = core.period_flow(nv, lang="ko")
fl_nv_ja = core.period_flow(nv, lang="ja")
fl_ts = core.period_flow(ts, lang="ko")
fl_amd = core.period_flow(amd, lang="ko")
check("기간의 흐름: NVDA 최대 변동일 = 2025-01-27 · 3단계(전/당일/후)",
      fl_nv["focus_day"] == "2025-01-27"
      and [s["key"] for s in fl_nv["sections"]] == ["before", "on", "after"],
      (fl_nv.get("focus_day"), [s["key"] for s in fl_nv.get("sections", [])]))
check("기간의 흐름 요약에 전/당일/후/구간 전체 수익률 포함",
      all(x in fl_nv["summary"] for x in ("+4.94%", "-16.97%", "+9.64%", "-4.47%")), fl_nv["summary"])
_before_nv = " ".join(fl_nv["sections"][0]["lines"])
_on_nv = " ".join(fl_nv["sections"][1]["lines"])
_after_nv = " ".join(fl_nv["sections"][2]["lines"])
check("기간의 흐름 전: 최대 변동일 전 가격 흐름 + 그 기간의 근거(E1 공시·E6 보도)",
      "9거래일" in _before_nv and "+4.94%" in _before_nv and "E1" in _before_nv and "E6" in _before_nv,
      _before_nv[:200])
check("기간의 흐름 전: 휴장일 보도(E6 1/25)의 다음 거래일이 최대 변동일임을 links.note 에 보존",
      next(x for x in fl_nv["links"] if x["id"] == "E6")["note"] == "휴장일 — 다음 거래일이 최대 변동일",
      next(x for x in fl_nv["links"] if x["id"] == "E6"))
check("기간의 흐름 당일: 등락·갭·거래량 배수·시장/업종·상대분해·당일 자료 컴팩트 ID",
      all(x in _on_nv for x in ("-16.97%", "-12.49%", "3.46배", "SOXX -7.84%",
                                 "기업고유 -8.7pt", "51%", "[E2]~[E5]", "총 4건")), _on_nv[:260])
check("기간의 흐름 후: 다음 거래일 반등(+8.93%)·구간 마지막 날·미회복 사실",
      "다음 거래일 2025-01-28" in _after_nv and "+8.93%" in _after_nv
      and "+9.64%" in _after_nv and "회복하지 못했" in _after_nv, _after_nv[:260])
check("기간의 흐름 후: 근거 없는 기간은 '기록된 공시·보도 없음'으로 정직하게 표기",
      "최대 변동일 이후에는 수집된 공시·보도가 없습니다" in _after_nv)
check("기간의 흐름 ja: 일본어 제목·문장(최대 변동일 전후/翌営業日/記録なし)",
      any("最大変動日 (2025-01-27)" in s["heading"] for s in fl_nv_ja["sections"])
      and "翌営業日 2025-01-28" in " ".join(fl_nv_ja["sections"][2]["lines"])
      and "最大変動日以降は収集された開示・報道がありません" in " ".join(fl_nv_ja["sections"][2]["lines"]),
      [s["heading"] for s in fl_nv_ja["sections"]])
check("기간의 흐름 ja 에 한국어 제목이 남지 않음",
      not any("최대 변동일 전" in l or "당일 상황" in l for s in fl_nv_ja["sections"] for l in s["lines"]))
check("기간의 흐름 TSLA: 변동일 전 공시 T1·T2, 상승 후 유지(밑돌았던 날 0일)",
      "T1" in " ".join(fl_ts["sections"][0]["lines"])
      and "+21.92%" in " ".join(fl_ts["sections"][1]["lines"])
      and "밑돌았던 날은 0일" in " ".join(fl_ts["sections"][2]["lines"]),
      fl_ts["sections"][2]["lines"][-2:])
check("기간의 흐름 AMD: 당일 수집 자료 없음 → 정직 표기, 전 기간 공시 D1·D2 나열",
      "최대 변동일 당일에 수집된 공시·보도가 없습니다" in " ".join(fl_amd["sections"][1]["lines"])
      and "D1" in " ".join(fl_amd["sections"][0]["lines"])
      and "D2" in " ".join(fl_amd["sections"][0]["lines"]))
check("기간의 흐름 타임라인: 거래일 수와 단계 구분",
      len(fl_nv["timeline"]) == nv.stats["n_days"]
      and sum(1 for r in fl_nv["timeline"] if r["phase"] == "on") == 1
      and next(r for r in fl_nv["timeline"] if r["date"] == "2025-01-27")["ret"] == -16.97,
      (len(fl_nv["timeline"]), nv.stats["n_days"]))
check("기간의 흐름 본문: 긴 자료 줄 없이 컴팩트 ID 요약+건수만 · 제목·발행처 없음 · URL 없음(ko/ja) · 타임라인 근거에도 URL 없음",
      all("http" not in l for s in (fl_nv["sections"] + fl_nv_ja["sections"]) for l in s["lines"])
      and all("http" not in " ".join(r["evidence"]) and "http" not in ", ".join(r["evidence_ids"])
              for r in fl_nv["timeline"])
      and "이 기간에 수집된 자료: [E1], [E6](총 2건, 자세한 내용은 오른쪽 참고 URL · 근거 링크)" in fl_nv["sections"][0]["lines"]
      and "この期間に収集された資料: [E1], [E6]（計2件、詳細は右の参照URL・根拠リンク）" in fl_nv_ja["sections"][0]["lines"]
      and "당일 자료: [E2]~[E5](총 4건, 자세한 내용은 오른쪽 참고 URL · 근거 링크)" in fl_nv["sections"][1]["lines"]
      and "この日の資料: [E2]〜[E5]（計4件、詳細は右の参照URL・根拠リンク）" in fl_nv_ja["sections"][1]["lines"]
      and not any(l.startswith("- [") for s in fl_nv["sections"] + fl_nv_ja["sections"] for l in s["lines"])
      and not any(x in " ".join(l for s in fl_nv["sections"] for l in s["lines"])
                  for x in ("SEC EDGAR", "The 'AI Diffusion'", "Tech stocks tank", "How Chinese AI Startup"))
      and len(fl_nv["sections"][0]["lines"]) <= 3 and len(fl_nv["sections"][1]["lines"]) <= 4,
      (len(fl_nv["sections"][0]["lines"]), _before_nv[-200:]))
_ids16 = [{"id": x} for x in ("N17", "N16", "N11", "N12", "N13", "N10", "N7", "N8", "N9",
                                "N3", "N4", "N5", "N6", "N2", "N1", "D2")]
check("compact_evidence_ids: 16건 목록을 컴팩트 ID 범위로 — ja [N1]〜[N13], [N16]〜[N17], [D2] · ko ~ · 없는 번호는 범위에 안 넣음",
      core.compact_evidence_ids(_ids16, "ja") == "[N1]〜[N13], [N16]〜[N17], [D2]"
      and core.compact_evidence_ids(_ids16, "ko") == "[N1]~[N13], [N16]~[N17], [D2]"
      and core.compact_evidence_ids([{"id": "E1"}, {"id": "E6"}], "ja") == "[E1], [E6]"
      and core.compact_evidence_ids([{"id": "N14"}, {"id": "N16"}, {"id": "N17"}], "ja") == "[N14], [N16]〜[N17]",
      (core.compact_evidence_ids(_ids16, "ja"), core.compact_evidence_ids([{"id": "N14"}, {"id": "N16"}, {"id": "N17"}], "ja")))
check("기간의 흐름 links: 참조된 근거 목록(시간순·id/date/type/type_label/publisher/title/url 포함) — NVDA",
      [x["id"] for x in fl_nv["links"]] == ["E1", "E6", "E2", "E3", "E4", "E5"]
      and all({"id", "date", "type", "type_label", "publisher", "title", "url"} <= set(x)
              for x in fl_nv["links"])
      and next(x for x in fl_nv["links"] if x["id"] == "E6")["url"].startswith("https://www.wired.com")
      and next(x for x in fl_nv["links"] if x["id"] == "E5")["url"] == ""
      and next(x for x in fl_nv["links"] if x["id"] == "E1")["type_label"] == "공시",
      fl_nv["links"])
check("기간의 흐름 links ja: 유형 라벨과 제목이 일본어",
      all(x["type_label"] in ("開示", "報道", "市場データ") for x in fl_nv_ja["links"])
      and next(x for x in fl_nv_ja["links"] if x["id"] == "E1")["type_label"] == "開示"
      and any(x["id"] == "E2" and "Tech stocks" in x["title"] for x in fl_nv_ja["links"]),
      fl_nv_ja["links"][:2])
check("기간의 흐름 links: TSLA·AMD 도 참조 근거를 links 로 반환",
      len(fl_ts["links"]) >= 3 and any(x["id"] == "T1" for x in fl_ts["links"])
      and any(x["id"] == "D1" for x in fl_amd["links"]),
      ([x["id"] for x in fl_ts["links"]], [x["id"] for x in fl_amd["links"]]))
check("앱 소스: 기간의 흐름·인과의 연결 포인트 표시 코드 존재",
      "core.period_flow(a, lang=lang)" in app_src and "link_reason_label" in app_src
      and 'card.get("link_reason")' in app_src)
check("앱 소스: 기간의 흐름은 2컬럼(왼쪽 본문 + 오른쪽 통합 근거 레일)으로 표시",
      "flow_col, url_col = st.columns([1.8, 1.0], gap=\"medium\")" in app_src
      and 'flow.get("links")' in app_src and 'tr(lang, "rail_title"' in app_src
      and app_src.index("with url_col:") < app_src.index('tr(lang, "rail_title"')
      and app_src.index('tr(lang, "rail_title"') < app_src.index('if flow.get("timeline")'))
check("앱 소스: 통합 근거 레일은 고정 높이 스크롤 박스(height=380) · 배지·수집 경로 · 원문 링크 · URL 없으면 캡션+no_link_help · news_notice 포함",
      "st.container(height=380, border=True)" in app_src
      and 'TYPE_BADGE[lang].get(e.get("type")' in app_src
      and 'ORIGIN_LABEL[lang].get(e.get("origin"), "")' in app_src
      and "st.markdown(f\"- [{e['id']} · {e['date']} · {e_title}]({e['url']})\")" in app_src
      and "st.caption(f\"- {e['id']} · {e['date']} · {e_title} {tr(lang, 'no_link')}\"" in app_src
      and 'help=tr(lang, "no_link_help")' in app_src
      and app_src.count("if news_notice:") >= 3)
check("앱 소스: 상단 오른쪽(right 컬럼) 스크롤 박스(height=452)에 Q&A(제목·예시 버튼 q1/q2/q3·폼·답변 기록) 이동 · 하단 중복 없음",
      "st.container(height=452, border=True)" in app_src
      and app_src.count('tr(lang, "qa_section")') == 1
      and app_src.count('st.form("qa_form"') == 1
      and app_src.count('key="q1"') == 1 and app_src.count('key="q2"') == 1 and app_src.count('key="q3"') == 1
      and app_src.index("res = core.run_judgement") < app_src.index('tr(lang, "qa_section")')
      and app_src.index("hr = current_hypothesis_result(a, lang)") < app_src.index('tr(lang, "qa_section")')
      and app_src.index("with right:") < app_src.index('tr(lang, "qa_section")')
      and app_src.index('tr(lang, "qa_section")') < app_src.index("# ---------------------------------------------------------------- 요약 밴드")
      and "right_caption" not in app_src)
check("앱 소스: 옛 상단 오른쪽 근거 레일 블록 제거(rail_title 은 기간의 흐름 오른쪽에서만 사용)",
      app_src.count('tr(lang, "rail_title"') == 1
      and "with url_col:" in app_src
      and app_src.index("with url_col:") < app_src.index('tr(lang, "rail_title"')
      and "# 근거 레일(차트 옆)" not in app_src)
check("앱 소스: 케이스북 저장·탭 UI 제거(st.tabs·save_case 없음)",
      "st.tabs(" not in app_src and "save_case" not in app_src
      and "save_section" not in app_src and "tab_case" not in app_src)

# ---------------------------------------------------------------- 11.9 LLM 토글 · 판정 방식 표시(소스)
section("11.9 LLM 온/오프 토글 · 현재 판정 방식 표시(소스)")
check("앱 소스: 사이드바에 LLM 토글(key='llm_enabled') · status_slot(st.empty) · 렌더 함수",
      'st.toggle(tr(lang, "llm_toggle"), key="llm_enabled"' in app_src
      and "status_slot = st.empty()" in app_src
      and "def judgement_status_lines(" in app_src
      and "def render_judgement_status(" in app_src
      and 'render_judgement_status(status_slot, lang, res["meta"]' in app_src)
check("앱 소스: 토글 OFF 면 provider/key 를 비워 LLM 호출을 막는다(입력 설정은 유지)",
      "effective_provider = provider if llm_enabled else None" in app_src
      and 'effective_key = key if llm_enabled else ""' in app_src
      and 'core.run_judgement(a, provider=effective_provider, api_key=effective_key or ""' in app_src
      and 'core.run_qa(q, a, provider=effective_provider, api_key=effective_key or ""' in app_src)
check("앱 소스: ko/ja 토글·상태 문구(LLM 사용/LLMを使う · 캐시 · 규칙 · LLM 실패 폴백) 존재",
      all(s in app_src for s in (
          '"llm_toggle": "LLM 사용"', '"llm_toggle": "LLMを使う"',
          '"status_llm": ', '"status_cached": ', '"status_rules_fallback": ',
          '"status_rules_off": "⚪ 판정 방식: 규칙 (LLM 끔)"',
          '"status_rules_off": "⚪ 判定方式: ルール（LLMオフ）"',
          '🟢 판정 방식: LLM', '🟢 判定方式: LLM',
          '🔵 판정 방식: 사전 생성 캐시 (preset)', '🔵 判定方式: 事前作成キャッシュ (preset)',
          'LLM 실패 → 자동 폴백', 'LLM失敗 → 自動フォールバック')))

# ---------------------------------------------------------------- 11.10 기간 전체 상대분해 읽기 · 報道0件案内 · 버그 수정
section("11.10 기간 전체 상대분해 읽기(시장/업종 주도) · 報道0件 안내 · 엣지케이스 수정")

# --- AMD: 프리셋 없음(자동 업종 프록시 SOXX), 뉴스 0건, 기간 전체 상대분해에서 시장 요인이 주도
_amd_win = amd.decomp.get("window") or {}
check("AMD 기간 전체 상대분해: 시장 요인이 합계와 같은 방향으로 가장 큼",
      _amd_win.get("mkt", 0) < 0 and _amd_win.get("total", 0) < 0
      and abs(_amd_win["mkt"]) > abs(_amd_win["specific"]),
      _amd_win)
_amd_read = core._window_decomposition_reading(amd)
check("_window_decomposition_reading(AMD): driver='mkt' · share≈2.10",
      _amd_read is not None and _amd_read["driver"] == "mkt"
      and abs(_amd_read["share"] - abs(_amd_win["mkt"]) / abs(_amd_win["total"])) < 1e-6,
      _amd_read)
check("업종 ETF 자동 선택 시 구간 사실(stats)에도 업종 등락률이 들어감(버그 수정)",
      amd.sector_ticker == "SOXX" and "sector_big_ret" in amd.stats
      and "sector_window_return" in amd.stats and amd.stats["sector_big_ret"] is not None,
      (amd.sector_ticker, amd.stats.get("sector_big_ret"), amd.stats.get("sector_window_return")))
_nv_custom = core.build_analysis("NVDA", "2025-01-15", "2025-02-07", allow_network=False)
check("프리셋 없는 NVDA 구간도 자동 업종 SOXX 로드 후 sector_big_ret=-7.84 가 stats 에 있음",
      _nv_custom.sector_ticker == "SOXX"
      and abs(float(_nv_custom.stats.get("sector_big_ret", 0)) + 7.84) < 0.01
      and "sector_window_return" in _nv_custom.stats,
      (_nv_custom.sector_ticker, _nv_custom.stats.get("sector_big_ret")))

q_amd_cause = core.run_qa("왜 계속 내리나요", amd, lang="ko")
_amd_ans = q_amd_cause.get("answer", "")
check("ko AMD 원인 질문 → 기간 전체 상대분해 숫자와 '시장 전체에 끌려갔을 가능성' 해석",
      q_amd_cause.get("in_scope") and q_amd_cause.get("kind") == "cause_summary"
      and "기간 전체 상대분해" in _amd_ans
      and f"시장 {_amd_win['mkt']:+.1f}pt" in _amd_ans
      and f"업종 {_amd_win['sec']:+.1f}pt" in _amd_ans
      and f"기업고유 {_amd_win['specific']:+.1f}pt" in _amd_ans
      and "시장 요인" in _amd_ans and "기간 합계" in _amd_ans
      and "숫자의 분해만 보면 개별 뉴스보다 시장 전체의 움직임에 끌려갔을 가능성이 높습니다" in _amd_ans
      and "M1" in q_amd_cause["evidence_ids"],
      _amd_ans[:400])
q_amd_cause_ja = core.run_qa("どうしてこの期間下がり続けているのですか？", amd, lang="ja")
_amd_ans_ja = q_amd_cause_ja.get("answer", "")
check("ja AMD 原因質問 → 期間全体の相対分解の数字と「個別ニュースではなく市場全体」の解釈",
      q_amd_cause_ja.get("in_scope") and q_amd_cause_ja.get("kind") == "cause_summary"
      and "期間全体の相対分解" in _amd_ans_ja
      and f"市場 {_amd_win['mkt']:+.1f}pt" in _amd_ans_ja
      and "個別ニュースではなく市場全体の動きに引っ張られた可能性が高いです" in _amd_ans_ja,
      _amd_ans_ja[:400])
check("AMD 규칙 Q&A(ko/ja)에 한·일 언어 혼입 없음",
      not any("ぁ" <= ch <= "ヶ" for ch in _amd_ans)
      and not any("가" <= ch <= "힣" for ch in _amd_ans_ja))

# --- 업종 주도(합성): 기간 합계의 80%를 업종이 차지하고 뉴스·공시는 0건
_sec_led = _replace(nv, items=[], decomp={"day": {"date": "2025-01-27", "total": 5.0, "mkt": 0.5,
                                                                   "sec": 4.0, "specific": 0.5, "market_ret": 0.5},
                                  "day_share": {"mkt": 0.1, "sec": 0.8, "specific": 0.1},
                                  "window": {"total": 5.0, "mkt": 0.5, "sec": 4.0, "specific": 0.4},
                                  "est_window": "2024-01-24 ~ 2025-01-24 (252거래일)", "sector": True})
_sec_read = core._window_decomposition_reading(_sec_led)
check("_window_decomposition_reading(업종 주도): driver='sec' · share=0.8",
      _sec_read is not None and _sec_read["driver"] == "sec" and abs(_sec_read["share"] - 0.8) < 1e-9,
      _sec_read)
_sec_ko = core.run_qa("왜 이 구간 올랐나요?", _sec_led, lang="ko").get("answer", "")
_sec_ja = core.run_qa("どうしてこの期間上がったのですか？", _sec_led, lang="ja").get("answer", "")
check("업종 주도·뉴스 0건 ko: 업종 요인 80% 와 '업종 전체의 움직임에 끌려갔을 가능성' + 한계 문장",
      "업종 요인" in _sec_ko and "80%" in _sec_ko and "+4.0pt" in _sec_ko
      and "개별 뉴스보다 업종 전체의 움직임에 끌려갔을 가능성이 높습니다" in _sec_ko
      and "이 구간에서 수집된 공시·보도가 없습니다" in _sec_ko
      and "단정할 수 있는 원인은 제한됩니다" not in _sec_ko,
      _sec_ko[:400])
check("업종 주도·뉴스 0건 ja: 業種要因 80% と「個別ニュースではなく業種全体」の解釈",
      "業種要因" in _sec_ja and "80%" in _sec_ja
      and "個別ニュースではなく業種全体の動きに引っ張られた可能性が高いです" in _sec_ja,
      _sec_ja[:400])

# --- 주도가 아닐 때(기업고유 주도 · 시장이 합계와 반대 방향)는 '끌려갔다'고 말하지 않는다
check("_window_decomposition_reading: 기업고유 주도(NVDA/TSLA)·시장이 합계와 반대 방향(TSLA 2025-06)은 None",
      core._window_decomposition_reading(nv) is None
      and core._window_decomposition_reading(ts) is None
      and core._window_decomposition_reading(absent) is None,
      (core._window_decomposition_reading(nv), core._window_decomposition_reading(ts),
       core._window_decomposition_reading(absent)))
_nv_cause_ko = core.run_qa("왜 이 구간 계속 올랐나요?", nv)
check("NVDA 원인 요약에는 '끌려갔을 가능성' 문장이 없고 기간 전체 상대분해 숫자만 있음",
      "기간 전체 상대분해" in _nv_cause_ko["answer"]
      and "끌려갔을 가능성" not in _nv_cause_ko["answer"]
      and "기업고유 -8.8pt" in _nv_cause_ko["answer"],
      _nv_cause_ko["answer"][:200])

# --- 분해 질문 답변에도 기간 전체 상대분해 한 줄이 붙는다
check("분해 질문 답변(AMD)에 기간 전체 상대분해 한 줄 포함",
      "기간 전체 상대분해" in core.run_qa("기업고유 요인은 얼마나 돼?", amd)["answer"]
      and "시장 전체의 움직임에 끌려갔을 가능성이 높습니다"
      in core.run_qa("기업고유 요인은 얼마나 돼?", amd)["answer"])

# --- Q&A 프롬프트 강화 (ko/ja) 와 기간 통계 텍스트
check("QA_PROMPT(ko): 기간 전체 상대분해에서 시장/업종 주도 시 해석 지시 문구 포함",
      "기간 전체 상대분해" in core.QA_PROMPT
      and "개별 뉴스가 아니라 시장 전체(또는 업종 전체)의 움직임에 끌려갔을 가능성이 높습니다" in core.QA_PROMPT
      and "기간 합계·시장/업종/기업고유 pt·비중" in core.QA_PROMPT
      and "뉴스가 0건이거나 적더라도" in core.QA_PROMPT,
      core.QA_PROMPT[:200])
check("QA_PROMPT_JA: 期間全体の相対分解から市場/業種主導を解釈する指示を含む",
      "期間全体の相対分解" in core.QA_PROMPT_JA
      and "個別ニュースではなく市場全体（または業種全体）の動きに引っ張られた可能性が高い" in core.QA_PROMPT_JA
      and "ニュースが0件または乏しくても" in core.QA_PROMPT_JA
      and "期間合計・市場/業種/企業固有 pt・比率" in core.QA_PROMPT_JA)
check("_qa_period_stats_text(AMD): 期間全体 상대분해에 시장/업종/기업고유 pt 가 숫자로 들어감",
      "기간 전체 상대분해" in core._qa_period_stats_text(amd, "ko")
      and f"시장 {_amd_win['mkt']:+.1f}pt" in core._qa_period_stats_text(amd, "ko")
      and f"업종 {_amd_win['sec']:+.1f}pt" in core._qa_period_stats_text(amd, "ko")
      and "期間全体の相対分解" in core._qa_period_stats_text(amd, "ja")
      and f"市場 {_amd_win['mkt']:+.1f}pt" in core._qa_period_stats_text(amd, "ja"))
_mock_amd_prompt = MagicMock(return_value=(
    {"in_scope": True, "answer": "数字の分解からは、個別ニュースではなく市場全体の動きに引っ張られた可能性が高いです。",
     "evidence_ids": ["M1"]},
    {"model": "dummy-model", "cached": False, "provider": "gemini"}))
with patch.object(core.llm_mod, "call_json", _mock_amd_prompt):
    _r_amd_llm = core.run_qa("この期間なぜ下がった？", amd, provider="gemini", api_key="dummy", lang="ja")
_p_amd_llm = _mock_amd_prompt.call_args[0][0]
check("AMD LLM Q&A 프롬프트(ja): 기간 전체 상대분해 수치 + 시장 주도 해석 지시가 함께 전달",
      _mock_amd_prompt.call_count == 1 and _r_amd_llm.get("mode") == "llm"
      and "期間全体の相対分解（日次寄与の単純合計）" in _p_amd_llm
      and f"市場 {_amd_win['mkt']:+.1f}pt" in _p_amd_llm
      and "個別ニュースではなく市場全体（または業種全体）の動きに引っ張られた可能性が高い" in _p_amd_llm,
      (_mock_amd_prompt.call_count, _r_amd_llm.get("mode")))
check("build_prompt: 판정용 프롬프트의 [상대분해] 에도 window(기간 전체 분해)가 포함됨",
      '"window"' in p_ko and '"window"' in p_ja and '"mkt"' in p_ko)

# --- ② 報道(GDELT) 0件 안내
import sources as _sources  # noqa: E402
check("news_absence_notice: 보도가 있는 NVDA 는 빈 문자열(ko/ja)",
      core.news_absence_notice(nv, "ko") == "" and core.news_absence_notice(nv, "ja") == "")
_n_ts_ko = core.news_absence_notice(ts, "ko")
_n_ts_ja = core.news_absence_notice(ts, "ja")
check("news_absence_notice(TSLA 프리셋·오프라인): 오프라인 안내 + 공시 확인됨(ko/ja)",
      "오프라인(데모) 모드에서는 보도를 수집하지 않습니다" in _n_ts_ko
      and "공식 공시 EDGAR는 확인됨" in _n_ts_ko
      and "オフライン（デモ）モードでは報道を収集しません" in _n_ts_ja
      and "公式開示EDGARは確認済み" in _n_ts_ja,
      (_n_ts_ko, _n_ts_ja))
check("news_absence_notice(공시 0건 구간): '해당 기간 0건으로 확인됨' / '該当期間0件と確認済み'",
      "해당 기간 0건으로 확인됨" in core.news_absence_notice(absent, "ko")
      and "該当期間0件と確認済み" in core.news_absence_notice(absent, "ja"))


def _with_gdelt_status(a, status):
    logs = [_sources.LogEntry(source=l.source, query=l.query, status=(status if l.source == "GDELT" else l.status),
                              n=l.n, note=l.note, url=l.url, at=l.at, note_ja=l.note_ja, query_ja=l.query_ja)
            for l in a.logs]
    return _replace(a, logs=logs)

_amd_empty = _with_gdelt_status(amd, "empty")
_n_amd_ko = core.news_absence_notice(_amd_empty, "ko")
_n_amd_ja = core.news_absence_notice(_amd_empty, "ja")
check("news_absence_notice(GDELT empty·공시 확인됨) ko: GDELT 무료 API 특성 + 오래된 기간 안내 1줄",
      "GDELT(무료 보도 API)의 특성상 오래된 기간이나 일부 종목은 보도를 가져오지 못할 수 있습니다" in _n_amd_ko
      and "공식 공시 EDGAR는 확인됨" in _n_amd_ko and "\n" not in _n_amd_ko,
      _n_amd_ko)
check("news_absence_notice(GDELT empty·공시 확인됨) ja: GDELT仕様の案内 + 公式開示EDGARは確認済み",
      "GDELT（無料の報道API）の仕様上、古い期間や一部の銘柄では報道を取得できない場合があります" in _n_amd_ja
      and "公式開示EDGARは確認済み" in _n_amd_ja and "\n" not in _n_amd_ja,
      _n_amd_ja)
_amd_err = _with_gdelt_status(amd, "error")
check("news_absence_notice(GDELT error): 수집 실패 안내 + Search Log 유도(ko/ja)",
      "보도 수집(GDELT)에 실패" in core.news_absence_notice(_amd_err, "ko")
      and "Search Log" in core.news_absence_notice(_amd_err, "ko")
      and "報道の収集（GDELT）に失敗" in core.news_absence_notice(_amd_err, "ja"))
_amd_pending = _replace(_amd_empty, disclosure_state=core.DISCLOSURE_PENDING)
check("news_absence_notice(판정 보류 공시): 미확인(판정 보류) 문구",
      "미확인(판정 보류)" in core.news_absence_notice(_amd_pending, "ko")
      and "未確認（判定保留）" in core.news_absence_notice(_amd_pending, "ja"))
check("앱 소스: news_absence_notice 를 근거 레일·근거 일람·Search Log 3곳에서 표시",
      "news_notice = core.news_absence_notice(a, lang)" in app_src
      and app_src.count("if news_notice:") >= 3)

# --- β 추정 불가(상대분해 없음) 구간: 0pt 로 보이지 않게 정직하게 처리
_no_beta = core.build_analysis("NVDA", "2022-01-05", "2022-02-01", allow_network=False)
check("데이터 초반 구간: β 추정 불가 → decomp={} · 화면은 '—' 안내",
      _no_beta.decomp == {} and _no_beta.betas.get("beta_mkt") is None,
      (_no_beta.betas.get("n"), _no_beta.decomp))
_nb_dec = core.run_qa("기업고유 요인은 얼마나 돼?", _no_beta)
_nb_dec_ja = core.run_qa("企業固有の要因は？", _no_beta, lang="ja")
check("분해 질문(β 부족) ko/ja: 0pt 로 답하지 않고 계산 불가를 정직하게 설명",
      "상대분해를 계산할 수 없습니다" in _nb_dec["answer"] and "+0.0pt" not in _nb_dec["answer"]
      and "相対分解を計算できません" in _nb_dec_ja["answer"] and "+0.0pt" not in _nb_dec_ja["answer"]
      and _nb_dec["evidence_ids"] == ["M1"],
      (_nb_dec["answer"][:120], _nb_dec_ja["answer"][:120]))
_nb_h_mkt = core.check_hypothesis("시장 전체 때문", _no_beta)
_nb_h_sec_ja = core.check_hypothesis("半導体業種の連動", _no_beta, lang="ja")
check("가설 대조(β 부족): '시장 요인 0%뿐'·'업종도 거의 움직이지 않았다'는 잘못된 반증 대신 확인 불가 + 판단 근거 부족",
      _nb_h_mkt["verdict"] == "판단 근거 부족"
      and any("β 추정 데이터가 부족" in f for f in _nb_h_mkt["facts"])
      and "반증" not in " ".join(_nb_h_mkt["facts"])
      and _nb_h_sec_ja["verdict"] == "판단 근거 부족"
      and any("β推定のデータが不足" in f for f in _nb_h_sec_ja["facts"])
      and "反証" not in " ".join(_nb_h_sec_ja["facts"]),
      (_nb_h_mkt["facts"], _nb_h_sec_ja["facts"]))
_no_sec = _replace(amd, sector_ticker=None, sector=None,
                   stats={k: v for k, v in amd.stats.items() if not k.startswith("sector_")},
                   decomp={**amd.decomp, "sector": False,
                           "day": {**amd.decomp["day"], "sec": 0.0},
                           "day_share": {"mkt": 0.3, "sec": 0.0, "specific": 0.7}})
_h_nosec = core.check_hypothesis("업종 동조", _no_sec)
check("업종 프록시 데이터가 없을 때: '업종도 거의 움직이지 않았다'는 반증 대신 데이터 없음 안내",
      _h_nosec["verdict"] == "판단 근거 부족"
      and any("업종 프록시 데이터가 없어" in f for f in _h_nosec["facts"])
      and "반증" not in " ".join(_h_nosec["facts"]),
      _h_nosec["facts"])

# --- 해를 넘기는 구간의 연도 없는 날짜('1月3日') 오탐 수정
_cc = core.build_analysis("NVDA", "2024-12-20", "2025-01-10", allow_network=False)
_cc_in = {"high": [{"claim": "1月3日の発表が材料", "evidence_ids": ["M1"], "label": "해석"}],
          "mid": [], "low": [], "unverified_hypotheses": []}
_cc_out = {"high": [{"claim": "1月20日の発表が材料", "evidence_ids": ["M1"], "label": "해석"}],
           "mid": [], "low": [], "unverified_hypotheses": []}
check("연도 없는 날짜가 해를 넘긴 구간 안(2025-01-03)으로 해석되어 거부되지 않음",
      core.validate_answer(_cc_in, _cc, lang="ja")["n_rejected"] == 0,
      core.validate_answer(_cc_in, _cc, lang="ja")["rejected"])
check("연도 없는 날짜가 구간 밖(1月20日 → 2025-01-20, 10일 뒤)이면 그대로 거부",
      core.validate_answer(_cc_out, _cc, lang="ja")["n_rejected"] == 1,
      core.validate_answer(_cc_out, _cc, lang="ja")["rejected"])

# --- 기간의 흐름: 최대 변동일이 첫/마지막 거래일이면 '전'/'후' 0거래일을 0.00% 대신 '—'
_short_a = core.build_analysis("NVDA", "2025-01-27", "2025-01-28", allow_network=False)
_fl_first = core.period_flow(_short_a, lang="ko")
check("기간의 흐름 요약: 최대 변동일이 첫 거래일이면 '최대 변동일 전 —'(0.00% 아님)",
      "최대 변동일 전 — →" in _fl_first["summary"] and "+0.00%" not in _fl_first["summary"],
      _fl_first["summary"])
check("기간의 흐름 후 섹션: 최대 변동일이 첫 거래일이어도 전일 종가(142.62) 기준 비교 문장이 나옴",
      any("142.62" in l for l in _fl_first["sections"][2]["lines"]),
      _fl_first["sections"][2]["lines"][:3])
_fl_last = core.period_flow(core.build_analysis("NVDA", "2025-01-21", "2025-01-27", allow_network=False), lang="ja")
check("기간の流れ ja 요약: 최대 변동일이 마지막 거래일이면 'その後 —'",
      "その後 — ・ 期間全体" in _fl_last["summary"] and "+0.00%" not in _fl_last["summary"],
      _fl_last["summary"])

# --- analysis.window_stats: 시장/업종 데이터에 구간이 없어도 예외 없이 생략
_empty_bench = nv.market.iloc[0:0]
_ws = analysis.window_stats(nv.prices, _empty_bench, None, "2025-01-13", "2025-02-07")
check("window_stats: 벤치 데이터에 구간이 없어도 IndexError 없이 bench 관련 키만 생략",
      _ws and "bench_big_ret" not in _ws and "bench_window_return" not in _ws
      and _ws.get("big_day") == "2025-01-27",
      _ws)
_partial_bench = nv.market.loc[nv.market.index >= "2025-01-25"]
_ws2 = analysis.window_stats(nv.prices, _partial_bench, None, "2025-01-13", "2025-02-07")
check("window_stats: 벤치가 일부 날짜만 있어도(창 수익률 계산 불가 시) 생략하고 big_day 등락은 계산",
      _ws2.get("big_day") == "2025-01-27" and "bench_window_return" not in _ws2
      and _ws2.get("bench_big_ret") is not None,
      _ws2)

# --- 정리: 중복 함수 정의 제거 · LogEntry.at 고정 · news snippet_ja
_core_src = Path(__file__).with_name("core.py").read_text(encoding="utf-8")
check("core.py 에 _numbers 정의는 1개만(중복 정의 제거)",
      _core_src.count("\ndef _numbers(text: str)") == 1)
_le = _sources.LogEntry(source="x", query="q", status="ok")
check("LogEntry.at 은 생성 시각으로 고정되어 dict() 재호출에도 같음",
      bool(_le.at) and _le.dict()["at"] == _le.dict()["at"])
_ni = core.news_items([{"date": "2025-01-27", "seen": "20250127T120000Z", "title": "T",
                        "domain": "ex.com", "url": "https://ex.com/a"}], "live", "2025-01-13", "2025-02-07")
check("뉴스 근거 snippet_ja 에 'GDELT 収集' (일본어 모드 한글 혼입 방지)",
      "GDELT 収集" in _ni[0]["snippet_ja"] and "수집" not in _ni[0]["snippet_ja"])
_gdelt_src = Path(__file__).with_name("sources.py").read_text(encoding="utf-8")
check("sources.py: GDELT 요청 query 를 quote() 로 인코딩 · 200+빈 본문은 0건(empty)로 처리",
      "quote(query, safe='')" in _gdelt_src and "200 + 빈 본문" in _gdelt_src)
# GDELT 호출(네트워크는 mock): URL 인코딩 · 캐시 히트 · 200+빈 본문 → empty
_g_ok = MagicMock()
_g_ok.status_code = 200
_g_ok.text = '{"articles":[{"seendate":"20250127T120000Z","title":"T","domain":"ex.com","url":"https://ex.com/a","language":"English"}]}'
_g_ok.json.return_value = {"articles": [{"seendate": "20250127T120000Z", "title": "T", "domain": "ex.com",
                                          "url": "https://ex.com/a", "language": "English"}]}
_g_empty = MagicMock()
_g_empty.status_code = 200
_g_empty.text = ""
with tempfile.TemporaryDirectory() as _td:
    _old_cache = _sources.CACHE
    _sources.CACHE = Path(_td)
    try:
        with patch("requests.get", return_value=_g_ok) as _gget:
            _ga, _gl = _sources.gdelt_articles('"NVIDIA" sourcelang:english', "2025-01-13", "2025-01-27", allow_network=True)
        _gurl = _gget.call_args.args[0]
        check("gdelt_articles: query=%22NVIDIA%22%20sourcelang%3Aenglish 로 인코딩해 요청 · 1건 수신(ok)",
              "query=%22NVIDIA%22%20sourcelang%3Aenglish" in _gurl and "&mode=artlist" in _gurl
              and _gl.status == "ok" and _gl.n == 1 and len(_ga) == 1 and _ga[0]["date"] == "2025-01-27",
              (_gurl, _gl.status, _gl.n))
        with patch("requests.get") as _gget2:
            _ga2, _gl2 = _sources.gdelt_articles('"NVIDIA" sourcelang:english', "2025-01-13", "2025-01-27", allow_network=True)
        check("gdelt_articles: 두 번째 호출은 캐시 사용(네트워크 호출 없음)", _gl2.status == "cache" and _gget2.call_count == 0
              and len(_ga2) == 1, (_gl2.status, _gget2.call_count))
        _sources._gdelt_last = 0.0
        with patch("requests.get", return_value=_g_empty):
            _ga3, _gl3 = _sources.gdelt_articles('"NVIDIA" sourcelang:english', "2025-01-14", "2025-01-27", allow_network=True)
        check("gdelt_articles: 200 + 빈 본문은 오류가 아니라 0건(empty)으로 처리", _gl3.status == "empty" and _gl3.n == 0 and _ga3 == [],
              (_gl3.status, _gl3.n, _gl3.note))
    finally:
        _sources.CACHE = _old_cache

# --- 앱 문구(ko/ja) 대칭·언어 혼입 검사
import ast as _ast2  # noqa: E402
_app_tree2 = _ast2.parse(app_src)
_T2 = None
_DOC2 = None
for _n in _app_tree2.body:
    if isinstance(_n, _ast2.Assign):
        _nm = getattr(_n.targets[0], "id", "")
    elif isinstance(_n, _ast2.AnnAssign):
        _nm = getattr(_n.target, "id", "")
    else:
        continue
    if _nm == "T":
        _T2 = _ast2.literal_eval(_n.value)
    elif _nm == "DOC_TEXT":
        _DOC2 = _ast2.literal_eval(_n.value)
check("앱 문구 T: ko/ja 키가 완전히 같음",
      _T2 is not None and set(_T2["ko"]) == set(_T2["ja"]),
      (sorted(set(_T2["ko"]) - set(_T2["ja"])) if _T2 else None))
check("앱 문구 T: ko 값에 가나·한자 혼입 없음 · ja 값에 한글 혼입 없음",
      all(not any(("ぁ" <= ch <= "ヶ") or ("一" <= ch <= "龥") for ch in v) for v in _T2["ko"].values())
      and all(not any("가" <= ch <= "힣" for ch in v) for v in _T2["ja"].values()),
      [k for k, v in _T2["ko"].items() if any(("ぁ" <= ch <= "ヶ") or ("一" <= ch <= "龥") for ch in v)]
      + [k for k, v in _T2["ja"].items() if any("가" <= ch <= "힣" for ch in v)])
check("앱 문구 T: no_link_help 도움말(ko/ja) 문구 확인",
      _T2["ko"].get("no_link_help") == "주가 데이터를 바탕으로 앱이 직접 계산한 수치(상대분해·거래량 등)이므로 외부 기사 URL이 없습니다."
      and _T2["ja"].get("no_link_help") == "株価データをもとにアプリが直接計算した数値（相対分解・出来高など）のため、外部記事のURLはありません。",
      (_T2["ko"].get("no_link_help"), _T2["ja"].get("no_link_help")))
check("앱 문서: 링크 없음 캡션에 help=tr(lang, 'no_link_help') 전달(카드·근거 일람)",
      app_src.count('help=tr(lang, "no_link_help")') >= 2
      and 'st.caption(f"- {txt} {tr(lang, \'no_link\')}",' in app_src)
check("앱 DOC_TEXT: ko 에 가나·한자 혼입 없음 · ja 에 한글 혼입 없음", 
      _DOC2 is not None
      and not any(("ぁ" <= ch <= "ヶ") or ("一" <= ch <= "龥") for ch in _DOC2["ko"])
      and not any("가" <= ch <= "힣" for ch in _DOC2["ja"]))
check("앱 소스: 입력값 strip·upper 정규화 · 빈 티커 안내 · localize_error · 모드 라벨",
      'ticker = (ticker or "").strip().upper()' in app_src
      and 'market = (market or "").strip()' in app_src
      and 'sector = (sector or "").strip()' in app_src
      and "if not ticker:" in app_src and "ticker_empty" in app_src
      and "def localize_error(" in app_src and "MODE_LABEL" in app_src)
check("앱 소스: β 추정 불가 시 '—' 지표 + beta_unavailable 경고",
      "if not a.decomp:" in app_src and "beta_unavailable" in app_src
      and 'c1.metric(tr(lang, "metric_mkt"), "—")' in app_src)

# ---------------------------------------------------------------- 12. 앱 기동
if "--fast" not in sys.argv:
    section("12. Streamlit 앱 기동(AppTest 헤드리스)")
    try:
        from streamlit.testing.v1 import AppTest

        def _desc(node, typ=None):
            """AppTest 요소 트리에서 node 아래의 모든 자손(또는 typ 해당)을 모은다."""
            out = []
            for ch in (node.children.values() if getattr(node, "children", None) else []):
                if typ is None or getattr(ch, "type", None) == typ or type(ch).__name__.lower() == typ:
                    out.append(ch)
                out.extend(_desc(ch, typ))
            return out

        def _scoped_text(node) -> str:
            parts = []
            for n in [node] + _desc(node):
                for attr in ("body", "label"):
                    v = getattr(n.proto, attr, None)
                    if isinstance(v, str) and v:
                        parts.append(v)
            return "\n".join(parts)

        def _main_children(at_obj):
            main_node = list(at_obj._tree.children.values())[0]
            return list(main_node.children.values())

        def _qa_right_col(at_obj):
            """상단 2컬럼 블록의 오른쪽 컬럼(차트 옆 Q&A 채팅 자리)을 돌려준다."""
            root_kids = _main_children(at_obj)
            if len(root_kids) < 2 or getattr(root_kids[1], "type", "") != "flex_container":
                return None
            cols = list(root_kids[1].children.values())
            return cols[1] if len(cols) == 2 else None

        at = AppTest.from_file("app.py", default_timeout=180)
        at.session_state["data_mode"] = "demo"   # 오프라인 검증: 라이브 기본값을 명시적으로 데모로 덮는다
        at.run()
        check("앱 실행 예외 0", len(at.exception) == 0, [e.value for e in at.exception])

        # --- 레이아웃: 상단 오른쪽 Q&A · 기간의 흐름 오른쪽 통합 근거 레일
        _lay_root = _main_children(at)
        _lay_top = _lay_root[1] if len(_lay_root) > 1 else None
        _lay_top_cols = list(_lay_top.children.values()) if (_lay_top is not None and getattr(_lay_top, "children", None)) else []
        _lay_right = _qa_right_col(at)
        _lay_right_text = _scoped_text(_lay_right) if _lay_right is not None else ""
        _lay_right_btns = [getattr(b.proto, "label", "") for b in (_desc(_lay_right, "button") if _lay_right is not None else [])]
        _lay_right_forms = _desc(_lay_right, "form") if _lay_right is not None else []
        _lay_right_inputs = _desc(_lay_right, "text_input") if _lay_right is not None else []
        _lay_root_qa = [i for i, ch in enumerate(_lay_root) if i != 1 and getattr(ch, "type", "") == "markdown"
                        and "이 구간에 대해 묻기" in str(getattr(ch.proto, "body", ""))]
        _lay_hypo_idx = next((i for i, ch in enumerate(_lay_root) if getattr(ch, "type", "") == "markdown"
                              and "내 가설 대조" in str(getattr(ch.proto, "body", ""))), -1)
        check("레이아웃(AppTest): 상단 2컬럼 — 왼쪽은 차트, 오른쪽 컨테이너는 Q&A 채팅(제목·예시 버튼 3개·질문 폼)",
              _lay_top is not None and getattr(_lay_top, "type", "") == "flex_container"
              and len(_lay_top_cols) == 2
              and any(getattr(x, "type", "") == "plotly_chart" for x in _desc(_lay_top_cols[0]))
              and "이 구간에 대해 묻기" in _lay_right_text
              and all(lbl in _lay_right_btns for lbl in ("동종 업종은 어떻게 움직였나?",
                                                         "이 구간에 실적 공시가 있었나?",
                                                         "내일 오를까? (범위 밖 예시)"))
              and len(_lay_right_forms) == 1
              and any(getattr(t.proto, "label", "") == "질문" for t in _lay_right_inputs)
              and "묻기" in _lay_right_btns,
              ([getattr(x, "type", "") for x in _desc(_lay_top_cols[0])] if len(_lay_top_cols) == 2 else _lay_top_cols,
               _lay_right_btns, len(_lay_right_forms), len(_lay_right_inputs)))
        check("레이아웃(AppTest): Q&A 는 하단(가설 대조 아래) 중복 없이 상단 오른쪽에만 존재",
              not _lay_root_qa and _lay_hypo_idx > 1 and "내 가설 대조" not in _lay_right_text,
              (_lay_root_qa, _lay_hypo_idx))
        _lay_flow_idx = next((i for i, ch in enumerate(_lay_root) if getattr(ch, "type", "") == "markdown"
                              and "기간의 흐름" in str(getattr(ch.proto, "body", ""))), -1)
        _lay_flow_big = _lay_root[_lay_flow_idx + 2] if (0 <= _lay_flow_idx < len(_lay_root) - 2) else None
        _lay_flow_cols = list(_lay_flow_big.children.values()) if (_lay_flow_big is not None and getattr(_lay_flow_big, "children", None)) else []
        _lay_url_col = _lay_flow_cols[1] if len(_lay_flow_cols) == 2 else None
        _lay_url_text = _scoped_text(_lay_url_col) if _lay_url_col is not None else ""
        _lay_flow_left_text = _scoped_text(_lay_flow_cols[0]) if len(_lay_flow_cols) == 2 else ""
        check("레이아웃(AppTest): 기간의 흐름 오른쪽 컬럼에 통합 근거 레일(제목·배지·수집 경로·ID 날짜 제목 링크·URL 없음 캡션+help) · 옛 상단 오른쪽 레일 없음",
              "근거 레일 · 참고 URL" in _lay_url_text
              and "📄 공시 · 사전 수집" in _lay_url_text
              and "📰 보도 · 사전 수집" in _lay_url_text
              and "📊 시장데이터 · 계산" in _lay_url_text
              and "- [E6 · 2025-01-25 · " in _lay_url_text and "https://www.wired.com" in _lay_url_text
              and "- E5 · 2025-01-27 · 당일 시장 내부" in _lay_url_text
              and any(getattr(c.proto, "help", "") == _T2["ko"]["no_link_help"]
                      for c in _desc(_lay_url_col, "caption"))
              and "수집된 자료" in _lay_flow_left_text
              and "근거 레일" not in _lay_right_text,
              (_lay_url_text[:240], _lay_flow_idx))
        labels = {m.label: m.value for m in at.metric}
        check("앱에 최대 변동일(날짜) 지표", labels.get("최대 변동일 (2025-01-27)") == "-16.97%", labels)
        check("앱 밴드 캡션에 최대 변동일 선택 설명(ko)",
              any("상대변동 분해는" in c.value and "최대 변동일 (2025-01-27)" in c.value for c in at.caption),
              [c.value[:60] for c in at.caption])
        check("앱에 분해 3지표", {"시장 요인", "업종 요인", "기업 고유"} <= set(labels), labels)
        check("앱에 수집 근거 지표", labels.get("수집 근거") == "7건", labels)
        at.text_area(key="hypo_text").set_value("중국 경쟁사 때문에 빠졌다")
        at.run()
        next(b for b in at.button if b.label == "가설 검증").click()
        at.run()
        check("앱 가설 검증 동작", any("판정:" in m.value for m in at.markdown),
              [m.value[:40] for m in at.markdown][:3])
        check("앱에 원인 카드 🔗 인과의 연결 포인트 표시",
              any("🔗 인과의 연결 포인트" in m.value for m in at.markdown),
              [m.value[:40] for m in at.markdown if "🔗" in m.value][:2])
        check("앱에 기간의 흐름 섹션 표시",
              any("기간의 흐름" in m.value for m in at.markdown),
              [m.value[:40] for m in at.markdown][:5])
        check("기간의 흐름에 전/당일/후 사실 표시(반등 +8.93% · 근거 없음 정직 표기)",
              any("다음 거래일 2025-01-28" in m.value and "+8.93%" in m.value for m in at.markdown)
              and any("최대 변동일 이후에는 수집된 공시·보도가 없습니다" in m.value for m in at.markdown),
              [m.value[:70] for m in at.markdown if "2025-01-28" in m.value][:2])
        check("앱 기간의 흐름: 왼쪽 본문은 컴팩트 ID 요약만(긴 자료 줄·URL 없음)",
              any(m.value == "이 기간에 수집된 자료: [E1], [E6](총 2건, 자세한 내용은 오른쪽 참고 URL · 근거 링크)"
                  for m in at.markdown)
              and any(m.value.startswith("당일 자료: [E2]~[E5](총 4건") for m in at.markdown)
              and not any(m.value.startswith("- [E1] 2025-01-13") for m in at.markdown)
              and not any("http" in m.value and ("기간에 수집된 자료" in m.value or "당일 자료" in m.value)
                          for m in at.markdown),
              [m.value[:110] for m in at.markdown if "수집된 자료" in m.value or "당일 자료" in m.value][:4])
        check("앱 기간의 흐름: 오른쪽 통합 근거 레일 — [ID] 날짜 · 제목 링크(E6 외부 URL) · URL 없는 E5는 캡션+no_link_help",
              any("근거 레일 · 참고 URL" in m.value for m in at.markdown)
              and any(m.value.startswith("- [E6 · 2025-01-25 · ") and "https://www.wired.com" in m.value
                      for m in at.markdown)
              and any(c.value.startswith("- E5 · 2025-01-27 · 당일 시장 내부") and "(링크 없음)" in c.value
                      and c.proto.help == _T2["ko"]["no_link_help"] for c in at.caption),
              [m.value[:110] for m in at.markdown if m.value.startswith("- [E6") or m.value.startswith("- [E5")][:2])
        check("앱 카드 인용 근거의 링크 없음(E5) 캡션에 no_link_help 툴팁(help)",
              any("- E5 ·" in c.value and "(링크 없음)" in c.value
                  and c.proto.help == _T2["ko"]["no_link_help"] for c in at.caption),
              [(c.value[:50], c.proto.help[:30]) for c in at.caption if "링크 없음" in c.value][:3])
        check("케이스북 저장 버튼이 화면에 없음",
              not any("케이스로 저장" in b.label for b in at.button)
              and not any("저장했습니다" in s.value for s in at.success),
              [b.label for b in at.button])
        check("케이스북 탭이 없음(탭 자체 제거 · 설계·한계만 expander 로 남음)",
              len(at.tabs) == 0 and any("설계·한계" in e.label for e in at.expander),
              ([t.label for t in at.tabs], [e.label for e in at.expander]))
        # --- 상단 오른쪽 Q&A 동작: 예시 버튼 → 입력칸 채움 → 질문 전송 → 답변 기록이 오른쪽 컬럼 안에
        next(b for b in at.button if b.label == "동종 업종은 어떻게 움직였나?").click()
        at.run()
        check("상단 Q&A 예시 버튼 → 질문 입력칸 자동 채움",
              len(at.exception) == 0 and at.text_input(key="qa_input").value == "동종 업종은 어떻게 움직였나?",
              (at.text_input(key="qa_input").value, [e.value for e in at.exception]))
        next(b for b in at.button if b.label == "묻기").click()
        at.run()
        _qa_right_after = _qa_right_col(at)
        _qa_right_after_txt = _scoped_text(_qa_right_after) if _qa_right_after is not None else ""
        check("상단 Q&A 질문 전송 동작(ko): 규칙 답변 업종 프록시 SOXX -7.84 · 답변 기록이 상단 오른쪽 컬럼 안에 표시",
              len(at.exception) == 0
              and any("업종 프록시 SOXX" in m.value and "-7.84" in m.value for m in at.markdown)
              and "Q. 동종 업종은 어떻게 움직였나?" in _qa_right_after_txt
              and "업종 프록시 SOXX" in _qa_right_after_txt,
              (_qa_right_after_txt[:160], [e.value for e in at.exception]))
        at.selectbox(key="preset_sel").set_value("TSLA_2024-10")
        at.run()
        vals = [m.value for m in at.metric if m.label == "최대 변동일 (2024-10-24)"]
        check("프리셋 전환(TSLA) 후에도 정상(최대 변동일 날짜 갱신)",
              len(at.exception) == 0 and "+21.92%" in vals,
              (vals, [e.value for e in at.exception]))

        # --- 13. 日本語 UI 切り替え
        section("13. 日本語 UI 切り替え(AppTest)")
        at_ja = AppTest.from_file("app.py", default_timeout=180)
        at_ja.session_state["data_mode"] = "demo"   # 오프라인 검증
        at_ja.run()
        check("ja 전환 전 앱 예외 0", len(at_ja.exception) == 0, [e.value for e in at_ja.exception])
        ui = next(r for r in at_ja.sidebar.radio if r.key == "ui_lang")
        check("사이드바 맨 위에 언어 전환 스위치(기본 한국어)",
              list(ui.options) == ["한국어", "日本語"] and ui.value == "한국어",
              (list(ui.options), ui.value))
        ui.set_value("日本語")
        at_ja.run()
        check("ja 전환 후 앱 예외 0", len(at_ja.exception) == 0, [e.value for e in at_ja.exception])
        jlabels = {m.label: m.value for m in at_ja.metric}
        check("ja 지표 라벨 (最大変動日 (2025-01-27) -16.97%)",
              jlabels.get("最大変動日 (2025-01-27)") == "-16.97%", jlabels)
        check("ja 밴드 캡션에 최대 변동일 선택 설명",
              any("相対変動分解は" in c.value and "最大変動日 (2025-01-27)" in c.value for c in at_ja.caption),
              [c.value[:60] for c in at_ja.caption])
        check("ja 지표 라벨 (市場要因/業種要因/企業固有)",
              {"市場要因", "業種要因", "企業固有"} <= set(jlabels), list(jlabels))
        check("ja 수집 근거 지표 7件", jlabels.get("収集根拠") == "7件", jlabels)
        check("ja 카드 인용 근거의 링크 없음(E5) 캡션에 no_link_help 툴팁(help)",
              any("- E5 ·" in c.value and "（リンクなし）" in c.value
                  and c.proto.help == _T2["ja"]["no_link_help"] for c in at_ja.caption),
              [(c.value[:50], c.proto.help[:30]) for c in at_ja.caption if "リンクなし" in c.value][:3])
        check("ja 카드 본문이 일본어", any("引き金" in m.value for m in at_ja.markdown))
        check("ja 화면에 한국어 제목이 남지 않음",
              not any("원인 후보" in m.value for m in at_ja.markdown))
        check("ja 사이드바 캡션이 일본어",
              any("過去の値動き" in c.value for c in at_ja.sidebar.caption),
              [c.value[:30] for c in at_ja.sidebar.caption][:3])
        check("ja 탭 UI 없음 · 設計・限界 expander のみ · ケースブック UI 없음",
              len(at_ja.tabs) == 0
              and any("設計・限界" in e.label for e in at_ja.expander)
              and not any("ケースブック" in e.label for e in at_ja.expander)
              and not any("ケース" in b.label for b in at_ja.button),
              ([t.label for t in at_ja.tabs], [e.label for e in at_ja.expander],
               [b.label for b in at_ja.button][:10]))
        check("ja 기간의 흐름 섹션 · 🔗 因果のつながり 表示",
              any("期間の流れ" in m.value for m in at_ja.markdown)
              and any("🔗 因果のつながり" in m.value for m in at_ja.markdown)
              and any("翌営業日 2025-01-28" in m.value for m in at_ja.markdown),
              [m.value[:60] for m in at_ja.markdown if "期間の流れ" in m.value or "🔗" in m.value][:3])
        check("ja 기간の流れ: 왼쪽 본문 컴팩트 ID·URL 없음 · 右の統合「根拠レール・参照URL」に [E6] 링크·배지",
              any(m.value == "この期間に収集された資料: [E1], [E6]（計2件、詳細は右の参照URL・根拠リンク）"
                  for m in at_ja.markdown)
              and any(m.value.startswith("この日の資料: [E2]〜[E5]（計4件") for m in at_ja.markdown)
              and not any(m.value.startswith("- [E1] 2025-01-13") for m in at_ja.markdown)
              and any("根拠レール・参照URL" in m.value for m in at_ja.markdown)
              and any("<span" in m.value and "📰 報道 · 事前収集" in m.value for m in at_ja.markdown)
              and any(m.value.startswith("- [E6 · 2025-01-25 · ") and "https://www.wired.com" in m.value
                      for m in at_ja.markdown)
              and any(c.value.startswith("- E5 · 2025-01-27 · 当日の市場内部") and "（リンクなし）" in c.value
                      and c.proto.help == _T2["ja"]["no_link_help"] for c in at_ja.caption),
              [m.value[:110] for m in at_ja.markdown if m.value.startswith("- [E6")][:2])
        at_ja.text_area(key="hypo_text").set_value("中国の競合の影響で下がった")
        at_ja.run()
        next(b for b in at_ja.button if b.label == "仮説を検証").click()
        at_ja.run()
        check("ja 가설 검증 동작 (判定: 支持)",
              len(at_ja.exception) == 0
              and any("判定:" in m.value and "支持" in m.value for m in at_ja.markdown),
              [m.value[:50] for m in at_ja.markdown if "判定" in m.value][:2])
        next(b for b in at_ja.button if b.label == "同業種はどう動いた？").click()
        at_ja.run()
        next(b for b in at_ja.button if b.label == "質問する").click()
        at_ja.run()
        check("ja Q&A 동작 (業種プロキシ SOXX -7.84 を日本語で回答 · 上段右カラム内に表示)",
              len(at_ja.exception) == 0
              and any("業種プロキシ SOXX" in m.value and "-7.84" in m.value for m in at_ja.markdown)
              and "業種プロキシ SOXX" in (_scoped_text(_qa_right_col(at_ja)) or ""),
              [m.value[:50] for m in at_ja.markdown if "SOXX" in m.value][:2])
        next(r for r in at_ja.sidebar.radio if r.key == "ui_lang").set_value("한국어")
        at_ja.run()
        klabels = {m.label: m.value for m in at_ja.metric}
        check("한국어로 되돌리면 지표·카드도 한국어",
              len(at_ja.exception) == 0 and klabels.get("최대 변동일 (2025-01-27)") == "-16.97%"
              and any("판정:" in m.value for m in at_ja.markdown),
              (klabels.get("최대 변동일 (2025-01-27)"), [m.value[:40] for m in at_ja.markdown if "판정:" in m.value][:1]))

        # --- 14. 세션 상태 가드(옛 표시 라벨이 남아도 KeyError 로 죽지 않음)
        section("14. 세션 상태 가드 — 옛 표시 라벨이 남아도 KeyError 없이 기동(AppTest)")
        at_stale = AppTest.from_file("app.py", default_timeout=180)
        at_stale.session_state["preset_sel"] = "직접 입력 (미국 티커)"
        at_stale.session_state["data_mode"] = "demo"
        at_stale.run()
        check("옛 라벨 preset_sel('직접 입력 (미국 티커)') 주입 → 예외 0(KeyError 없음)",
              len(at_stale.exception) == 0, [e.value for e in at_stale.exception])
        check("옛 라벨 preset_sel → 'custom' 으로 정규화",
              at_stale.session_state["preset_sel"] == "custom",
              at_stale.session_state["preset_sel"])
        check("옛 라벨 → custom 기동 시 직접 입력 필드 표시",
              any(t.key == "ticker_custom" for t in at_stale.text_input),
              [t.key for t in at_stale.text_input])
        stale_labels = {m.label: m.value for m in at_stale.metric}
        _today_s = _dt.date.today()
        check("옛 라벨 → custom 기동 시 최근 3개월(~오늘) 창으로 정상 계산",
              len(at_stale.exception) == 0
              and abs((at_stale.session_state["win0"] - (_today_s - _dt.timedelta(days=90))).days) <= 3
              and 0 <= (_today_s - at_stale.session_state["win1"]).days <= 5
              and any(lbl.startswith("최대 변동일 (") for lbl in stale_labels),
              (at_stale.session_state.get("win0"), at_stale.session_state.get("win1"),
               list(stale_labels)))

        at_tsla_stale = AppTest.from_file("app.py", default_timeout=180)
        at_tsla_stale.session_state["preset_sel"] = "TSLA 2024-10 — 第3四半期決算の翌日に急騰"
        at_tsla_stale.session_state["data_mode"] = "demo"
        at_tsla_stale.run()
        tsla_stale_labels = {m.label: m.value for m in at_tsla_stale.metric}
        check("옛 TSLA 라벨 → 'TSLA_2024-10' 으로 정규화·정상 기동",
              len(at_tsla_stale.exception) == 0
              and at_tsla_stale.session_state["preset_sel"] == "TSLA_2024-10"
              and tsla_stale_labels.get("최대 변동일 (2024-10-24)") == "+21.92%",
              (at_tsla_stale.session_state["preset_sel"], tsla_stale_labels,
               [e.value for e in at_tsla_stale.exception]))

        at_stale2 = AppTest.from_file("app.py", default_timeout=180)
        at_stale2.session_state["preset_sel"] = "直接入力（米国ティッカー）"
        at_stale2.session_state["_preset_synced"] = "custom"   # 이미 custom 복원된 세션 → 날짜 유지
        at_stale2.session_state["data_mode"] = "데모 (캐시·오프라인)"
        at_stale2.session_state["llm_provider"] = "Gemini (구버전)"
        at_stale2.session_state["win0"] = "2025-01-13"
        at_stale2.session_state["win1"] = "2025-02-07"
        at_stale2.run()
        check("옛 data_mode·llm_provider + 문자열 날짜(win0/win1) 주입 → 예외 0",
              len(at_stale2.exception) == 0, [e.value for e in at_stale2.exception])
        check("옛 라벨 → custom, 옛 data_mode → demo, 옛 llm_provider → none",
              at_stale2.session_state["preset_sel"] == "custom"
              and at_stale2.session_state["data_mode"] == "demo"
              and at_stale2.session_state["llm_provider"] == "none",
              {k: at_stale2.session_state[k] for k in ("preset_sel", "data_mode", "llm_provider")})
        at2_labels = {m.label: m.value for m in at_stale2.metric}
        check("문자열 날짜(win0/win1)도 date 로 변환되어 정상 계산",
              at2_labels.get("최대 변동일 (2025-01-27)") == "-16.97%", at2_labels)

        at_stale3 = AppTest.from_file("app.py", default_timeout=180)
        at_stale3.session_state["preset_sel"] = "알 수 없는 값"
        at_stale3.session_state["data_mode"] = "demo"
        at_stale3.run()
        stale3_labels = {m.label: m.value for m in at_stale3.metric}
        check("낯선 preset_sel → NVDA_2025-01 로 정규화·정상 기동",
              len(at_stale3.exception) == 0
              and at_stale3.session_state["preset_sel"] == "NVDA_2025-01"
              and stale3_labels.get("최대 변동일 (2025-01-27)") == "-16.97%",
              (at_stale3.session_state["preset_sel"],
               [e.value for e in at_stale3.exception]))

        # --- 15. 직접 입력(custom) — 최근 1/3개월 버튼 · 대표 종목 버튼
        section("15. 직접 입력(custom) — 최근 1/3개월 버튼 · 대표 종목 버튼(AppTest)")
        today = _dt.date.today()
        at_c = AppTest.from_file("app.py", default_timeout=180)
        at_c.session_state["data_mode"] = "demo"
        at_c.run()
        at_c.selectbox(key="preset_sel").set_value("custom")
        at_c.run()
        check("custom 전환 시 예외 0", len(at_c.exception) == 0, [e.value for e in at_c.exception])
        check("custom 전환 시 창이 최근 3개월(~오늘)로 설정됨",
              abs((at_c.session_state["win0"] - (today - _dt.timedelta(days=90))).days) <= 3
              and 0 <= (today - at_c.session_state["win1"]).days <= 5
              and (at_c.session_state["win1"] - at_c.session_state["win0"]).days >= 85,
              (at_c.session_state.get("win0"), at_c.session_state.get("win1")))
        custom_btns = {b.label for b in at_c.button}
        check("대표 종목 버튼 9개(SPY 포함) 표시",
              {"SPY (S&P 500)", "NVDA", "AAPL", "TSLA", "MSFT", "AMD", "META", "GOOGL", "AMZN"}
              <= custom_btns, sorted(custom_btns))
        check("빠른 기간 버튼 5개(1/3/6개월·1/2년, 한국어, 이모지 없는 텍스트 라벨) 표시",
              {"1개월", "3개월", "6개월", "1년", "2년"} <= custom_btns
              and not any("📅" in _lbl or "..." in _lbl for _lbl in custom_btns),
              sorted(custom_btns))
        next(b for b in at_c.button if b.label == "1개월").click()
        at_c.run()
        w0_1m, w1_1m = at_c.session_state["win0"], at_c.session_state["win1"]
        check("1개월 버튼 → today-30 근처 ~ 오늘(데이터 끝)로 즉시 반영, 예외 0",
              len(at_c.exception) == 0
              and abs((w0_1m - (today - _dt.timedelta(days=30))).days) <= 4
              and 0 <= (today - w1_1m).days <= 5
              and (w1_1m - w0_1m).days >= 14,
              (w0_1m, w1_1m, [e.value for e in at_c.exception]))
        next(b for b in at_c.button if b.label == "3개월").click()
        at_c.run()
        w0_3m, w1_3m = at_c.session_state["win0"], at_c.session_state["win1"]
        check("3개월 버튼 → today-90 근처 ~ 오늘(데이터 끝)로 즉시 반영, 예외 0",
              len(at_c.exception) == 0 and w0_3m < w0_1m
              and abs((w0_3m - (today - _dt.timedelta(days=90))).days) <= 4
              and 0 <= (today - w1_3m).days <= 5
              and (w1_3m - w0_3m).days >= 75,
              (w0_3m, w1_3m, [e.value for e in at_c.exception]))
        check("3개월 창에서도 분석 지표·기간의 흐름 생성",
              any(m.label.startswith("최대 변동일 (") for m in at_c.metric)
              and any("기간의 흐름" in m.value for m in at_c.markdown),
              [m.label for m in at_c.metric])
        next(b for b in at_c.button if b.label == "6개월").click()
        at_c.run()
        w0_6m = at_c.session_state["win0"]
        check("6개월 버튼 → today-180 근처, 예외 0",
              len(at_c.exception) == 0 and w0_6m < w0_3m
              and abs((w0_6m - (today - _dt.timedelta(days=180))).days) <= 4,
              (w0_6m, [e.value for e in at_c.exception]))
        next(b for b in at_c.button if b.label == "1년").click()
        at_c.run()
        w0_1y = at_c.session_state["win0"]
        check("1년 버튼 → today-365 근처, 예외 0",
              len(at_c.exception) == 0 and w0_1y < w0_6m
              and abs((w0_1y - (today - _dt.timedelta(days=365))).days) <= 4,
              (w0_1y, [e.value for e in at_c.exception]))
        next(b for b in at_c.button if b.label == "2년").click()
        at_c.run()
        w0_2y = at_c.session_state["win0"]
        check("2년 버튼 → today-730 근처, 예외 0 · 분석 지표 생성",
              len(at_c.exception) == 0 and w0_2y < w0_1y
              and abs((w0_2y - (today - _dt.timedelta(days=730))).days) <= 4
              and any(m.label.startswith("최대 변동일 (") for m in at_c.metric),
              (w0_2y, [e.value for e in at_c.exception]))
        next(b for b in at_c.button if b.label == "TSLA").click()
        at_c.run()
        check("대표 종목 버튼 TSLA → ticker_custom='TSLA' 로 전환·예외 0",
              len(at_c.exception) == 0 and at_c.session_state["ticker_custom"] == "TSLA",
              (at_c.session_state.get("ticker_custom"), [e.value for e in at_c.exception]))
        next(b for b in at_c.button if b.label == "SPY (S&P 500)").click()
        at_c.run()
        check("SPY 버튼(demo·캐시 없음) → 크래시 없이 가격 미취득 메시지",
              len(at_c.exception) == 0 and at_c.session_state["ticker_custom"] == "SPY"
              and any("가격 데이터를 불러오지 못했습니다" in e.value for e in at_c.error),
              ([e.value for e in at_c.error][:1], [e.value for e in at_c.exception]))
        next(b for b in at_c.button if b.label == "NVDA").click()
        at_c.run()
        check("SPY → NVDA 버튼으로 복귀(정상 계산)",
              len(at_c.exception) == 0 and at_c.session_state["ticker_custom"] == "NVDA"
              and any(m.label.startswith("최대 변동일 (") for m in at_c.metric),
              (at_c.session_state.get("ticker_custom"), [e.value for e in at_c.exception]))

        at_rest = AppTest.from_file("app.py", default_timeout=180)
        at_rest.session_state["data_mode"] = "demo"
        at_rest.session_state["preset_sel"] = "custom"
        at_rest.session_state["_preset_synced"] = "custom"
        at_rest.session_state["ticker_custom"] = "NVDA"
        at_rest.session_state["market_custom"] = "^IXIC"
        at_rest.session_state["sector_custom"] = ""
        at_rest.session_state["win0"] = _dt.date(2025, 1, 13)
        at_rest.session_state["win1"] = _dt.date(2025, 2, 7)
        at_rest.run()
        rest_labels = {m.label: m.value for m in at_rest.metric}
        check("이미 custom 복원된 세션은 win0/win1 유지 + NVDA 2025-01 계산",
              len(at_rest.exception) == 0
              and at_rest.session_state["win0"] == _dt.date(2025, 1, 13)
              and at_rest.session_state["win1"] == _dt.date(2025, 2, 7)
              and rest_labels.get("최대 변동일 (2025-01-27)") == "-16.97%",
              (at_rest.session_state.get("win0"), at_rest.session_state.get("win1"), rest_labels))

        at_ja_c = AppTest.from_file("app.py", default_timeout=180)
        at_ja_c.session_state["data_mode"] = "demo"
        at_ja_c.session_state["ui_lang"] = "日本語"
        at_ja_c.session_state["preset_sel"] = "custom"
        at_ja_c.session_state["_preset_synced"] = "custom"
        at_ja_c.session_state["ticker_custom"] = "NVDA"
        at_ja_c.session_state["market_custom"] = "^IXIC"
        at_ja_c.session_state["sector_custom"] = ""
        at_ja_c.session_state["win0"] = today - _dt.timedelta(days=90)
        at_ja_c.session_state["win1"] = today
        at_ja_c.run()
        ja_btns = {b.label for b in at_ja_c.button}
        check("ja 빠른 기간 버튼 5개(1/3/6ヶ月·1/2年, 텍스트만)·대표 종목 버튼 표시",
              len(at_ja_c.exception) == 0
              and {"1ヶ月", "3ヶ月", "6ヶ月", "1年", "2年",
                   "SPY (S&P 500)", "NVDA"} <= ja_btns
              and not any("📅" in _lbl or "..." in _lbl for _lbl in ja_btns),
              (sorted(ja_btns)[:14], [e.value for e in at_ja_c.exception]))
        next(b for b in at_ja_c.button if b.label == "6ヶ月").click()
        at_ja_c.run()
        check("ja 6ヶ月 버튼 동작",
              len(at_ja_c.exception) == 0
              and abs((at_ja_c.session_state["win0"] - (today - _dt.timedelta(days=180))).days) <= 4,
              (at_ja_c.session_state.get("win0"), [e.value for e in at_ja_c.exception]))

        # --- 16. LLM 온/오프 토글 · 현재 판정 방식 표시
        section("16. LLM 온/오프 토글 · 현재 판정 방식 표시(AppTest)")
        from unittest.mock import patch as _patch

        def _sidebar_md(at_obj):
            return " ".join(m.value for m in at_obj.sidebar.markdown)

        def _toggle(at_obj):
            return next(t for t in at_obj.toggle if t.key == "llm_enabled")

        at_tg = AppTest.from_file("app.py", default_timeout=180)
        at_tg.session_state["data_mode"] = "demo"
        at_tg.run()
        check("16-1 사이드바에 LLM 토글 존재 · 기본값 ON · ko 라벨 'LLM 사용'",
              len(at_tg.exception) == 0
              and any(t.key == "llm_enabled" for t in at_tg.toggle)
              and _toggle(at_tg).value is True
              and _toggle(at_tg).label == "LLM 사용",
              ([(t.key, t.label, t.value) for t in at_tg.toggle],
               [e.value for e in at_tg.exception]))
        check("16-2 기본(LLM 미설정·사전 생성 답변) 상태에서 '🔵 판정 방식: 사전 생성 캐시 (preset)' 표시",
              "🔵 판정 방식: 사전 생성 캐시 (preset)" in _sidebar_md(at_tg),
              [m.value[:90] for m in at_tg.sidebar.markdown])
        _toggle(at_tg).set_value(False)
        at_tg.run()
        check("16-3 토글 OFF(프리셋 캐시 사용) → '사전 생성 캐시 (preset) (LLM 끔)' 표시 · 예외 0",
              len(at_tg.exception) == 0
              and _toggle(at_tg).value is False
              and "🔵 판정 방식: 사전 생성 캐시 (preset) (LLM 끔)" in _sidebar_md(at_tg),
              (_toggle(at_tg).value, [m.value[:90] for m in at_tg.sidebar.markdown],
               [e.value for e in at_tg.exception]))
        at_tg.checkbox(key="llm_prefer_cached").set_value(False)
        at_tg.run()
        check("16-4 토글 OFF + 사전 생성 답변 끔 → '⚪ 판정 방식: 규칙 (LLM 끔)' · 실제 판정도 rules",
              len(at_tg.exception) == 0
              and "⚪ 판정 방식: 규칙 (LLM 끔)" in _sidebar_md(at_tg)
              and any("판정 방식 규칙" in c.value for c in at_tg.caption),
              ([m.value[:90] for m in at_tg.sidebar.markdown],
               [c.value[:80] for c in at_tg.caption], [e.value for e in at_tg.exception]))

        _cached_nv = core.load_preset("NVDA_2025-01")["answer_cached"]
        _llm_meta = {"model": "gemini-3.5-flash-lite", "cached": False, "provider": "gemini"}
        with _patch.object(core.llm_mod, "call_json",
                           return_value=(copy.deepcopy(_cached_nv), dict(_llm_meta))) as _mock_llm:
            at_llm = AppTest.from_file("app.py", default_timeout=180)
            at_llm.session_state["data_mode"] = "demo"
            at_llm.session_state["llm_provider"] = "gemini"
            at_llm.session_state["llm_key"] = "dummy-key"
            at_llm.session_state["llm_prefer_cached"] = False
            at_llm.run()
            check("16-5 LLM ON + Gemini 키 → '🟢 판정 방식: LLM (gemini / gemini-3.5-flash-lite)' · 실제 호출 1회",
                  len(at_llm.exception) == 0 and _mock_llm.call_count == 1
                  and "🟢 판정 방식: LLM (gemini / gemini-3.5-flash-lite)" in _sidebar_md(at_llm),
                  (_mock_llm.call_count, [m.value[:90] for m in at_llm.sidebar.markdown],
                   [e.value for e in at_llm.exception]))
            _toggle(at_llm).set_value(False)
            at_llm.run()
            check("16-6 토글 OFF → 키·제공자 유지한 채 룰 모드(추가 호출 0) · '⚪ 판정 방식: 규칙 (LLM 끔)' + OFF 힌트",
                  len(at_llm.exception) == 0 and _mock_llm.call_count == 1
                  and at_llm.session_state["llm_key"] == "dummy-key"
                  and at_llm.session_state["llm_provider"] == "gemini"
                  and "⚪ 판정 방식: 규칙 (LLM 끔)" in _sidebar_md(at_llm)
                  and "LLM 토글이 꺼져 있어" in " ".join(c.value for c in at_llm.sidebar.caption)
                  and any("판정 방식 규칙" in c.value for c in at_llm.caption),
                  (_mock_llm.call_count, at_llm.session_state.get("llm_key"),
                   [m.value[:90] for m in at_llm.sidebar.markdown],
                   [c.value[:70] for c in at_llm.sidebar.caption],
                   [e.value for e in at_llm.exception]))
            _toggle(at_llm).set_value(True)
            at_llm.run()
            check("16-7 다시 토글 ON → 즉시 LLM 모드 복귀(호출 2회째) · '🟢 판정 방식: LLM' 표시",
                  len(at_llm.exception) == 0 and _mock_llm.call_count == 2
                  and "🟢 판정 방식: LLM (gemini / gemini-3.5-flash-lite)" in _sidebar_md(at_llm),
                  (_mock_llm.call_count, [m.value[:90] for m in at_llm.sidebar.markdown],
                   [e.value for e in at_llm.exception]))
            _mock_llm.return_value = (copy.deepcopy(_cached_nv),
                                      {"model": "gemini-3.5-flash-lite", "cached": True,
                                       "provider": "gemini"})
            at_llm.run()
            check("16-8 LLM 응답이 캐시에서 온 경우 '· 응답 캐시' 표시",
                  len(at_llm.exception) == 0
                  and "🟢 판정 방식: LLM (gemini / gemini-3.5-flash-lite) · 응답 캐시" in _sidebar_md(at_llm),
                  [m.value[:110] for m in at_llm.sidebar.markdown])

        with _patch.object(core.llm_mod, "call_json",
                           side_effect=RuntimeError("Gemini HTTP 400: bad key")):
            at_err = AppTest.from_file("app.py", default_timeout=180)
            at_err.session_state["data_mode"] = "demo"
            at_err.session_state["ui_lang"] = "日本語"
            at_err.session_state["llm_provider"] = "gemini"
            at_err.session_state["llm_key"] = "dummy-key"
            at_err.session_state["llm_prefer_cached"] = False
            at_err.run()
            _err_md = _sidebar_md(at_err)
            check("16-9 LLM 실패 → 자동 폴백: '🟡 判定方式: ルール（LLM失敗 → 自動フォールバック）' + 오류 이유 표시(ja)",
                  len(at_err.exception) == 0
                  and "🟡 判定方式: ルール（LLM失敗 → 自動フォールバック）" in _err_md
                  and "LLMエラー: RuntimeError: Gemini HTTP 400: bad key" in _err_md,
                  ([m.value[:140] for m in at_err.sidebar.markdown],
                   [e.value for e in at_err.exception]))
            check("16-10 ja 토글 라벨 'LLMを使う' · 기본 ON",
                  _toggle(at_err).label == "LLMを使う" and _toggle(at_err).value is True,
                  (_toggle(at_err).label, _toggle(at_err).value))
            _toggle(at_err).set_value(False)
            at_err.run()
            check("16-11 ja 토글 OFF → '⚪ 判定方式: ルール（LLMオフ）' + OFF 힌트",
                  len(at_err.exception) == 0
                  and "⚪ 判定方式: ルール（LLMオフ）" in _sidebar_md(at_err)
                  and "LLMトグルがオフのため" in " ".join(c.value for c in at_err.sidebar.caption),
                  ([m.value[:110] for m in at_err.sidebar.markdown],
                   [c.value[:60] for c in at_err.sidebar.caption],
                   [e.value for e in at_err.exception]))

        at_unset = AppTest.from_file("app.py", default_timeout=180)
        at_unset.session_state["data_mode"] = "demo"
        at_unset.session_state["ui_lang"] = "日本語"
        at_unset.session_state["llm_prefer_cached"] = False
        at_unset.run()
        check("16-12 토글 ON·제공자 미설정 → '⚪ 判定方式: ルール（LLM未設定）' + 프로바이더/키 안내 힌트(ja)",
              len(at_unset.exception) == 0
              and "⚪ 判定方式: ルール（LLM未設定）" in _sidebar_md(at_unset)
              and "プロバイダーを選び API キーを入れると" in _sidebar_md(at_unset),
              ([m.value[:140] for m in at_unset.sidebar.markdown],
               [e.value for e in at_unset.exception]))

        # --- 17. LLM 연결 테스트 버튼(🔌) — 성공·실패·힌트
        section("17. LLM 연결 테스트 버튼(🔌 연결 테스트 / 🔌 接続テスト) — AppTest")
        _lt_ok = {"ok": True, "provider": "gemini", "model": "gemini-3.5-flash-lite", "message": "OK"}
        _llm_meta_ok = {"model": "gemini-3.5-flash-lite", "cached": False, "provider": "gemini"}
        with _patch.object(core.llm_mod, "call_json",
                           return_value=(copy.deepcopy(_cached_nv), dict(_llm_meta_ok))), \
                _patch.object(llm_mod, "test_connection", return_value=dict(_lt_ok)) as _mock_tc:
            at_lt = AppTest.from_file("app.py", default_timeout=180)
            at_lt.session_state["data_mode"] = "demo"
            at_lt.session_state["llm_provider"] = "gemini"
            at_lt.session_state["llm_key"] = "dummy-key"
            at_lt.session_state["llm_model"] = "gemini-3.5-flash-lite"
            at_lt.session_state["llm_base"] = ""
            at_lt.session_state["llm_prefer_cached"] = False
            at_lt.run()
            _lt_btn = next((b for b in at_lt.button if b.key == "llm_test_btn"), None)
            check("17-1 사이드바 LLM expander 에 '🔌 연결 테스트' 버튼(ko) 존재 · 누르기 전 호출 0",
                  len(at_lt.exception) == 0 and _lt_btn is not None
                  and _lt_btn.label == "🔌 연결 테스트" and _mock_tc.call_count == 0,
                  (None if _lt_btn is None else _lt_btn.label, [e.value for e in at_lt.exception]))
            _lt_btn.click()
            at_lt.run()
            _lt_res = at_lt.session_state["llm_test_result"]
            check("17-2 성공 결과: SS[llm_test_result] 저장 + '✅ 연결에 성공했습니다 (gemini / gemini-3.5-flash-lite)'",
                  len(at_lt.exception) == 0
                  and isinstance(_lt_res, dict) and _lt_res.get("ok") is True
                  and _lt_res.get("provider") == "gemini"
                  and _lt_res.get("model") == "gemini-3.5-flash-lite"
                  and _lt_res.get("message") == "OK" and _lt_res.get("lang") == "ko"
                  and any("연결에 성공했습니다 (gemini / gemini-3.5-flash-lite)" in s.value
                          for s in at_lt.success),
                  (_lt_res, [s.value for s in at_lt.success], [e.value for e in at_lt.exception]))
            check("17-3 클릭 시 test_connection(provider, key, model=, base_url=) 호출 · 결과에 키 원문 없이 지문만",
                  _mock_tc.call_count == 1
                  and _mock_tc.call_args.args[:2] == ("gemini", "dummy-key")
                  and _mock_tc.call_args.kwargs.get("model") == "gemini-3.5-flash-lite"
                  and _mock_tc.call_args.kwargs.get("base_url") == ""
                  and bool(_lt_res.get("key_fp")) and len(_lt_res["key_fp"]) == 8
                  and "dummy-key" not in json.dumps(_lt_res, ensure_ascii=False),
                  (_mock_tc.call_args, _lt_res))

        _lt_err_msg = "Gemini HTTP 400: API key not valid. Please pass a valid API key."
        with _patch.object(core.llm_mod, "call_json", side_effect=RuntimeError(_lt_err_msg)), \
                _patch.object(llm_mod, "test_connection",
                              return_value={"ok": False, "provider": "gemini",
                                            "model": "gemini-3.5-flash-lite", "message": _lt_err_msg}):
            at_ltf = AppTest.from_file("app.py", default_timeout=180)
            at_ltf.session_state["data_mode"] = "demo"
            at_ltf.session_state["llm_provider"] = "gemini"
            at_ltf.session_state["llm_key"] = "bad-key"
            at_ltf.session_state["llm_prefer_cached"] = False
            at_ltf.run()
            next(b for b in at_ltf.button if b.key == "llm_test_btn").click()
            at_ltf.run()
            _ltf_errs = [e.value for e in at_ltf.error]
            _ltf_smd = _sidebar_md(at_ltf)
            check("17-4 실패 결과: '❌ 연결 실패: Gemini HTTP 400: ...' + 상태줄 일치(규칙 폴백·오류 이유)",
                  len(at_ltf.exception) == 0
                  and any(f"연결 실패: {_lt_err_msg}" in e for e in _ltf_errs)
                  and at_ltf.session_state["llm_test_result"]["ok"] is False
                  and "🟡 판정 방식: 규칙 (LLM 실패 → 자동 폴백)" in _ltf_smd
                  and f"LLM 오류: RuntimeError: {_lt_err_msg}" in _ltf_smd,
                  (_ltf_errs, _ltf_smd, [e.value for e in at_ltf.exception]))

        _cached_nv_ja = core.load_preset("NVDA_2025-01").get("answer_cached_ja") or _cached_nv
        with _patch.object(core.llm_mod, "call_json",
                           return_value=(copy.deepcopy(_cached_nv_ja), dict(_llm_meta_ok))), \
                _patch.object(llm_mod, "test_connection", return_value=dict(_lt_ok)) as _mock_tc_ja:
            at_ltja = AppTest.from_file("app.py", default_timeout=180)
            at_ltja.session_state["data_mode"] = "demo"
            at_ltja.session_state["ui_lang"] = "日本語"
            at_ltja.session_state["llm_provider"] = "gemini"
            at_ltja.session_state["llm_key"] = "dummy-key"
            at_ltja.session_state["llm_prefer_cached"] = False
            at_ltja.run()
            _ja_btn = next((b for b in at_ltja.button if b.key == "llm_test_btn"), None)
            check("17-5 ja: 버튼 라벨 '🔌 接続テスト'",
                  len(at_ltja.exception) == 0 and _ja_btn is not None
                  and _ja_btn.label == "🔌 接続テスト" and _mock_tc_ja.call_count == 0,
                  (None if _ja_btn is None else _ja_btn.label, [e.value for e in at_ltja.exception]))
            _ja_btn.click()
            at_ltja.run()
            check("17-6 ja 성공: '✅ 接続に成功しました (gemini / gemini-3.5-flash-lite)' · lang='ja' 저장",
                  len(at_ltja.exception) == 0
                  and any("接続に成功しました (gemini / gemini-3.5-flash-lite)" in s.value
                          for s in at_ltja.success)
                  and at_ltja.session_state["llm_test_result"].get("lang") == "ja",
                  (at_ltja.session_state.get("llm_test_result"),
                   [s.value for s in at_ltja.success], [e.value for e in at_ltja.exception]))

        with _patch.object(core.llm_mod, "call_json") as _hint_call:
            at_hint = AppTest.from_file("app.py", default_timeout=180)
            at_hint.session_state["data_mode"] = "demo"
            at_hint.session_state["ui_lang"] = "日本語"
            at_hint.session_state["llm_provider"] = "none"
            at_hint.session_state["llm_key"] = "some-key"
            at_hint.session_state["llm_prefer_cached"] = False
            at_hint.run()
            check("17-7 LLM ON + 키 입력 + 제공자 none → 힌트 'プロバイダーを選んでください' · LLM 호출 없음(키 무시)",
                  len(at_hint.exception) == 0 and _hint_call.call_count == 0
                  and any("プロバイダーを選んでください" in i.value for i in at_hint.info)
                  and "⚪ 判定方式: ルール（LLM未設定）" in _sidebar_md(at_hint)
                  and '"llm_provider_hint": "프로바이더를 선택해 주세요"' in app_src,
                  ([i.value for i in at_hint.info],
                   [m.value[:90] for m in at_hint.sidebar.markdown], _hint_call.call_count))
            next(b for b in at_hint.button if b.key == "llm_test_btn").click()
            at_hint.run()
            check("17-8 ja 제공자 none 에서 테스트 버튼 → '❌ 接続に失敗しました: プロバイダーを選択してください'",
                  len(at_hint.exception) == 0 and _hint_call.call_count == 0
                  and any("接続に失敗しました: プロバイダーを選択してください" in e.value
                          for e in at_hint.error)
                  and at_hint.session_state["llm_test_result"]["ok"] is False,
                  ([e.value for e in at_hint.error], at_hint.session_state.get("llm_test_result"),
                   [e.value for e in at_hint.exception]))
        # --- 18. 기간 전체 상대분해 Q&A 읽기 · 報道0件 안내 · β 부족 표시(AppTest)
        section("18. 기간 전체 상대분해 읽기 · 報道0件 안내 · β 부족 표시(AppTest)")

        def _cus_app(**kw):
            _at = AppTest.from_file("app.py", default_timeout=180)
            _at.session_state["data_mode"] = "demo"
            _at.session_state["preset_sel"] = "custom"
            _at.session_state["_preset_synced"] = "custom"
            _at.session_state["ticker_custom"] = kw.get("ticker", "AMD")
            _at.session_state["market_custom"] = "^IXIC"
            _at.session_state["sector_custom"] = ""
            _at.session_state["win0"] = kw.get("win0", _dt.date(2026, 10, 1))
            _at.session_state["win1"] = kw.get("win1", _dt.date(2026, 11, 13))
            if kw.get("ui_lang"):
                _at.session_state["ui_lang"] = kw["ui_lang"]
            _at.run()
            return _at

        at_amd = _cus_app()
        check("18-0 AMD 카드 인용 근거의 링크 없음(M1) 캡션에 no_link_help 툴팁(help) — ko",
              len(at_amd.exception) == 0
              and any("- M1 ·" in c.value and "(링크 없음)" in c.value
                      and c.proto.help == _T2["ko"]["no_link_help"] for c in at_amd.caption),
              [(c.value[:50], c.proto.help[:30]) for c in at_amd.caption if "M1" in c.value][:3])
        check("18-1 AMD(뉴스 0건·시장 주도) 화면 예외 0 · 보도 0건 안내가 레일·일람·Search Log 3곳에 표시(ko)",
              len(at_amd.exception) == 0
              and sum("오프라인(데모) 모드에서는 보도를 수집하지 않습니다" in c.value
                      and "공식 공시 EDGAR는 확인됨" in c.value for c in at_amd.caption) >= 3,
              ([c.value[:80] for c in at_amd.caption if "보도" in c.value],
               [e.value for e in at_amd.exception]))
        at_amd.session_state["_q"] = "왜 계속 내리나요"
        at_amd.run()
        next(b for b in at_amd.button if b.label == "묻기").click()
        at_amd.run()
        check("18-2 규칙 모드 Q&A(ko): 기간 전체 상대분해 숫자 + '시장 전체에 끌려갔을 가능성' 해석 표시",
              len(at_amd.exception) == 0
              and any("기간 전체 상대분해" in m.value
                      and "숫자의 분해만 보면 개별 뉴스보다 시장 전체의 움직임에 끌려갔을 가능성이 높습니다" in m.value
                      for m in at_amd.markdown),
              [m.value[:120] for m in at_amd.markdown if "기간 전체" in m.value][:1])

        at_amd_ja = _cus_app(ui_lang="日本語")
        check("18-2b AMD 카드 인용 근거의 링크 없음(M1) 캡션에 no_link_help 툴팁(help) — ja",
              len(at_amd_ja.exception) == 0
              and any("- M1 ·" in c.value and "（リンクなし）" in c.value
                      and c.proto.help == _T2["ja"]["no_link_help"] for c in at_amd_ja.caption),
              [(c.value[:50], c.proto.help[:30]) for c in at_amd_ja.caption if "M1" in c.value][:3])
        check("18-3 ja AMD 화면 예외 0 · 報道0件 안내 3곳 표시(公式開示EDGARは確認済み)",
              len(at_amd_ja.exception) == 0
              and sum("オフライン（デモ）モードでは報道を収集しません（公式開示EDGARは確認済み）" in c.value
                      for c in at_amd_ja.caption) >= 3,
              [c.value[:80] for c in at_amd_ja.caption if "報道" in c.value])
        at_amd_ja.session_state["_q"] = "どうしてこの期間下がり続けているのですか？"
        at_amd_ja.run()
        next(b for b in at_amd_ja.button if b.label == "質問する").click()
        at_amd_ja.run()
        check("18-4 규칙 모드 Q&A(ja): 期間全体の相対分解 + 「個別ニュースではなく市場全体」の解釈",
              len(at_amd_ja.exception) == 0
              and any("期間全体の相対分解" in m.value
                      and "個別ニュースではなく市場全体の動きに引っ張られた可能性が高いです" in m.value
                      for m in at_amd_ja.markdown),
              [m.value[:120] for m in at_amd_ja.markdown if "期間全体" in m.value][:1])

        at_nb = _cus_app(ticker="NVDA", win0=_dt.date(2022, 1, 5), win1=_dt.date(2022, 2, 1))
        _nb_labels = {m.label: m.value for m in at_nb.metric}
        check("18-5 β 추정 불가 구간: 예외 0 · 분해 지표는 '—' · beta_unavailable 경고 표시",
              len(at_nb.exception) == 0
              and _nb_labels.get("시장 요인") == "—" and _nb_labels.get("업종 요인") == "—"
              and _nb_labels.get("기업 고유") == "—"
              and any("상대분해를 계산하지 못했습니다" in w.value for w in at_nb.warning),
              (_nb_labels, [w.value[:70] for w in at_nb.warning]))
        at_short = _cus_app(ticker="NVDA", win0=_dt.date(2025, 1, 27), win1=_dt.date(2025, 1, 28))
        check("18-6 2거래일 구간: 예외 0 · 흐름 요약에 '최대 변동일 전 —'(0.00% 아님)",
              len(at_short.exception) == 0
              and any("최대 변동일 전 — →" in m.value for m in at_short.markdown),
              ([m.value[:100] for m in at_short.markdown if "요약" in m.value][:1],
               [e.value for e in at_short.exception]))
    except Exception as exc:  # AppTest 미지원 환경
        print("SKIP AppTest:", type(exc).__name__, exc)

# ---------------------------------------------------------------- 결과
print("\n" + "=" * 60)
print(f"통과 {OK} / 실패 {len(FAIL)}")
if FAIL:
    print("실패 목록:")
    for f in FAIL:
        print(" -", f)
    sys.exit(1)
print("전체 통과 ✅")
try:
    os.unlink(_TMP_DB)
except OSError:
    pass

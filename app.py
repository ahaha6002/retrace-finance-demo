"""Retrace — 과거의 값 움직임을 근거로 읽어 내는（금융인공지능실무 5분 데모 앱）

실행:  streamlit run app.py

화면 순서 = 생각 순서
  상단바(무엇을 보는 중인가) → 차트(왼쪽) + 이 구간 Q&A(오른쪽, 스크롤 박스) → 상대분해 밴드(시장/업종/기업고유)
  → 기간의 흐름(왼쪽: 최대 변동일 전후 차트×근거 / 오른쪽: 통합 근거 레일 · 참고 URL)
  → High/Mid/Low 카드(결론의 강도 · 🔗 인과의 연결 포인트) → 검증 패널(수집/인용/거부)
  → 내 가설 대조 → 설계·한계

언어: 사이드바 맨 위에서 「한국어 / 日本語」를 고른다(기본 한국어).
  화면 문구뿐 아니라 판정 카드·가설 대조·Q&A·검증 경고까지 lang('ko'/'ja')에 따라 바뀐다.
  내부 키(근거 사실/해석/미검증 가설, 확인됨/판정 보류 등)는 그대로 두고 표시만 번역한다.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import html

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots

import core
import llm as llm_mod
import sources

st.set_page_config(page_title="Retrace — 근거로 읽는 주가 변동의 이유 / 根拠で読む値動きの理由",
                   page_icon="📈", layout="wide")

VIEW_PAD_DAYS = 90
PRESET_KEYS = ["NVDA_2025-01", "TSLA_2024-10", "custom"]
# 직접 입력(custom) 화면의 원클릭 전환 버튼 — (심볼, 버튼 라벨)
QUICK_TICKERS = [
    ("SPY", "SPY (S&P 500)"),
    ("NVDA", "NVDA"),
    ("AAPL", "AAPL"),
    ("TSLA", "TSLA"),
    ("MSFT", "MSFT"),
    ("AMD", "AMD"),
    ("META", "META"),
    ("GOOGL", "GOOGL"),
    ("AMZN", "AMZN"),
]
QUICK_RANGE_DAYS = (("1m", 30), ("3m", 90), ("6m", 180), ("1y", 365), ("2y", 730))  # 빠른 기간 설정
DEFAULT_CUSTOM_DAYS = 90         # 직접 입력(custom) 전환 시 초기 구간 = 최근 3개월
_URL_HEALTH: dict[str, str] = {}   # rerun 사이에 유지되는 링크 상태 캐시

TIER_BADGE = {"high": "🔴 High", "mid": "🟠 Mid", "low": "⚪ Low"}

# ---------------------------------------------------------------- 문구(ko / ja)
T: dict[str, dict[str, str]] = {
    "ko": {
        "sidebar_tagline": "과거의 값 움직임을, 그 구간에 실제로 있었던 근거로 읽는다",
        "mode_label": "데이터 모드",
        "mode_demo": "데모 (캐시·오프라인)",
        "mode_live": "라이브 수집",
        "mode_help": "데모: 네트워크 없이 cache/·evidence/ 만 사용. 라이브: EDGAR·GDELT·yfinance 접속",
        "case": "케이스",
        "preset_NVDA_2025-01": "NVDA 2025-01 — AI·반도체 동반 급락",
        "preset_TSLA_2024-10": "TSLA 2024-10 — 3분기 실적 다음 날 급등",
        "preset_custom": "직접 입력 (미국 티커)",
        "ticker_input": "종목 코드 (미국 티커)",
        "quick_tickers_caption": "대표 종목 (클릭 한 번으로 전환)",
        "quick_tickers_help": "{sym} 로 종목을 바꿉니다",
        "market_input": "시장 지수",
        "sector_input": "업종 프록시 ETF (비우면 자동)",
        "window_caption": "구간 직접 지정",
        "quick_range_caption": "빠른 기간 설정",
        "quick_1m": "1개월",
        "quick_3m": "3개월",
        "quick_6m": "6개월",
        "quick_1y": "1년",
        "quick_2y": "2년",
        "quick_1m_help": "최근 30일 (~오늘)",
        "quick_3m_help": "최근 90일 (~오늘)",
        "quick_6m_help": "최근 180일 (~오늘)",
        "quick_1y_help": "최근 365일 (~오늘)",
        "quick_2y_help": "최근 730일 (~오늘)",
        "start_date": "시작",
        "end_date": "종료",
        "apply_window": "구간 적용",
        "window_order_warn": "종료일이 시작일보다 뒤여야 합니다.",
        "preset_meta": "종목 {ticker} · 시장 {market} · 업종 {sector}",
        "auto": "자동",
        "llm_expander": "LLM 판정 (선택)",
        "llm_provider": "제공자",
        "llm_none": "사용 안 함",
        "llm_gemini": "Gemini",
        "llm_openai": "OpenAI 호환",
        "llm_key": "API 키",
        "llm_key_help": "환경변수 GEMINI_API_KEY / OPENAI_API_KEY 도 인식합니다",
        "llm_model": "모델명 (비우면 기본)",
        "llm_base": "base URL (OpenAI 호환 전용)",
        "llm_prefer_cached": "프리셋의 사전 생성 답변 사용",
        "llm_prefer_help": "데모에서 LLM 없이도 완성된 답변을 보여 줍니다",
        "llm_toggle": "LLM 사용",
        "llm_toggle_help": "끄면 API 키를 지우지 않고 바로 규칙 기반 판정으로 전환합니다(설정은 유지).",
        "llm_toggle_off_hint": "⚠ LLM 토글이 꺼져 있어 설정한 제공자·키를 쓰지 않습니다.",
        "llm_test_btn": "🔌 연결 테스트",
        "llm_test_ok": "✅ 연결에 성공했습니다 ({provider} / {model})",
        "llm_test_fail": "❌ 연결 실패: {msg}",
        "llm_provider_hint": "프로바이더를 선택해 주세요",
        "status_pending": "⚪ 판정 방식: 계산 중…",
        "status_llm": "🟢 판정 방식: LLM ({detail}){suffix}",
        "status_llm_cache_suffix": " · 응답 캐시",
        "status_cached": "🔵 판정 방식: 사전 생성 캐시 (preset){suffix}",
        "status_rules_fallback": "🟡 판정 방식: 규칙 (LLM 실패 → 자동 폴백)",
        "status_error": "LLM 오류: {err}",
        "status_rules_off": "⚪ 판정 방식: 규칙 (LLM 끔)",
        "status_rules_unset": "⚪ 판정 방식: 규칙 (LLM 미설정)",
        "llm_off_suffix": " (LLM 끔)",
        "status_unset_hint": "「LLM 판정 (선택)」에서 제공자를 고르고 API 키를 입력하면 LLM 이 켜집니다.",
        "status_error_trunc": "…",
        "data_credit": "데이터: yfinance(가격) · SEC EDGAR(공시) · GDELT(보도)",
        "grounded_caption": "LLM 없이도 규칙 기반으로 동작합니다 (Grounded-First)",
        "price_error": "가격 데이터를 불러오지 못했습니다: {exc}",
        "price_info": "데모 모드라면 cache/ 에 해당 티커 CSV 가 있는지 확인하세요. 라이브 모드로 바꾸거나 `python build_cache.py` 를 실행하면 받아옵니다.",
        "window_error": "구간이 올바르지 않습니다. 종료일을 시작일 뒤로 두세요.",
        "header_hint": "— 차트에서 구간을 드래그하거나 아래 슬라이더로 바꾸면 그 구간으로 다시 계산합니다",
        "legend_idx": "(지수화)",
        "vol_name": "거래량",
        "axis_price": "가격",
        "axis_vol": "거래량",
        "chart_caption": "점선 = 업종·지수(종목 시작가 기준 지수화). 차트를 좌우(날짜 축)로 드래그하면 그 구간이 선택됩니다(세로 방향 선택 없음). 박스 선택이 안 되면 아래 슬라이더를 쓰세요 — 결과는 같습니다.",
        "slider_label": "구간 (드래그가 안 되면 여기서)",
        "slider_reset": "슬라이더 상태를 초기화했습니다 ({exc})",
        "spinner": "근거를 모으고 분해하는 중…",
        "analysis_error": "분석 실패: {exc}",
        "rail_title": "**🔗 근거 레일 · 참고 URL** · 수집 {n}건",
        "rail_caption": "공시 → 변동일 근접 순. 배지로 유형·수집 경로를 구분하고, 원문 URL은 클릭 링크로 엽니다(본문 줄에는 URL을 넣지 않습니다).",
        "summary_line": "분석 구간 {start} 〜 {end} · 최대 변동일 ({focus}) · β 추정 {est} · 판정 방식 {mode}",
        "band_caption": "상대변동 분해는 지정한 구간({start} 〜 {end}) 전체에서 값이 가장 크게 움직인 하루, 최대 변동일 ({big_day})을 골라 시장·업종·기업고유 요인으로 나눈 값입니다.",
        "metric_bigret": "최대 변동일 ({big_day})",
        "metric_mkt": "시장 요인",
        "metric_sec": "업종 요인",
        "metric_spec": "기업 고유",
        "metric_disc": "공시 확인",
        "disc_confirmed": "확인됨",
        "disc_absent": "해당 기간 공시 없음",
        "disc_pending": "판정 보류",
        "disc_expander": "공시 확인의 근거 (검색 범위)",
        "disc_expander_caption": "'없음'도 결론입니다. 무엇을 조회했는지는 아래 Search Log 에 그대로 남습니다.",
        "beta_warn": "β 추정 데이터가 부족해 분해는 참고값입니다(상장 직후·저유동성 종목에서 흔함).",
        "beta_unavailable": "β 추정에 필요한 거래일이 부족해 상대분해를 계산하지 못했습니다(상장 직후·기간이 데이터 맨 앞부분인 경우 등). 시장·업종·기업고유 지표는 표시하지 않습니다.",
        "ticker_empty": "종목 코드를 입력해 주세요.",
        "facts_title": "**✅ 근거 사실** — 자료 본문·계산값 그대로 (AI 문장 아님)",
        "evidence_all": "근거 전체 ({n}건) — 본문 요약과 원문 링크",
        "no_link_calc": "(링크 없음 · 계산값)",
        "no_link": "(링크 없음)",
        "no_link_help": "주가 데이터를 바탕으로 앱이 직접 계산한 수치(상대분해·거래량 등)이므로 외부 기사 URL이 없습니다.",
        "section_causes": "#### 원인 후보 — 인과 가능성 × 근거 유형",
        "link_reason_label": "🔗 인과의 연결 포인트",
        "flow_section": "#### 📅 기간의 흐름 — 최대 변동일 전후 차트×근거",
        "flow_caption": "차트의 가격·거래량 사실과 그 날짜에 수집된 공시·보도만 시간순으로 맞춘 것입니다. 근거가 없는 날의 움직임은 '기록된 자료 없음'으로 표시하고, 인과를 단정하지 않습니다.",
        "flow_timeline": "일별 타임라인 — 가격·거래량 사실 + 그날의 자료",
        "flow_col_date": "날짜",
        "flow_col_close": "종가",
        "flow_col_ret": "등락률",
        "flow_col_vol": "거래량 배수(20일 평균)",
        "flow_col_gap": "시가 갭",
        "flow_col_ev": "그날의 자료",
        "flow_col_phase": "구간",
        "rail_empty": "표시할 근거가 없습니다.",
        "phase_before": "변동일 전",
        "phase_on": "최대 변동일",
        "phase_after": "변동일 후",
        "doc_title": "🧭 설계·한계",
        "abstain_warn": "**판정 보류** — {reason}",
        "tier_desc_high": "직접 촉매",
        "tier_desc_mid": "간접 요인",
        "tier_desc_low": "배경·시장",
        "no_evidence_tier": "해당 근거 없음",
        "rule_cap": "규칙 상한 적용: {a} → {b}",
        "verify_warn": "검증 경고 · {w}",
        "unverified_title": "**⚫ 미검증 가설 — 근거 없음, 본문과 분리**",
        "metric_collected": "수집 근거",
        "metric_cited": "인용된 근거",
        "metric_rejected": "거부",
        "delta_pass": "통과",
        "delta_reject": "자동 폐기 있음",
        "metric_warnings": "검증 경고",
        "count_unit": "{n}건",
        "label_counts": "라벨 — 근거 사실 {fact} · 해석 {interp} · 미검증 가설 {hyp}　|　거부 = 실재하지 않는 근거 id 인용, 또는 구간 밖 날짜 인용",
        "verify_detail": "검증 상세 · Manifest",
        "reject_err": "근거에 없는 id 또는 구간 밖 날짜를 인용한 주장은 자동으로 버렸습니다.",
        "verify_ok": "모든 주장이 실재하는 근거 id 를 인용했고, 날짜도 구간 안입니다.",
        "warnings_head": "경고",
        "manifest_title": "**Answer Manifest** — 같은 입력이면 같은 판정이 나오도록 기록",
        "searchlog_expander": "Search Log — 무엇을 조회했는지 ({n}건)",
        "searchlog_caption": "근거의 부재도 '주장'이 아니라 '기계가 센 사실'이어야 합니다.",
        "log_col_source": "source",
        "log_col_query": "query",
        "log_col_status": "status",
        "log_col_n": "n",
        "log_col_note": "note",
        "log_col_at": "at",
        "hypo_section": "#### 🧪 내 가설 대조 — 왜 움직였다고 생각하나?",
        "hypo_caption": "판정은 규칙(날짜 일치 · 1차자료 유무 · 상대분해 기여)이 먼저 정합니다. AI가 가설을 칭찬하는 구조가 아닙니다.",
        "hypo_input": "내 가설",
        "hypo_placeholder": "예: 실적이 나빠서 / 금리 때문 / 업종 전체가 빠져서",
        "hypo_button": "가설 검증",
        "verdict_line": "**판정: {vic} {verdict}** — {explain}",
        "hypo_topics": "가설 주제: {cats}",
        "support_head": "**지지하는 근거**",
        "counter_head": "**반증이 되는 사실**",
        "none": "없음",
        "qa_section": "#### 💬 이 구간에 대해 묻기 — 근거에 묶인 질문만",
        "qa_ex1": "동종 업종은 어떻게 움직였나?",
        "qa_ex2": "이 구간에 실적 공시가 있었나?",
        "qa_ex3": "내일 오를까? (범위 밖 예시)",
        "qa_ex3_q": "내일 오를까?",
        "qa_label": "질문",
        "qa_placeholder": "이 구간의 근거로 답할 수 있는 것만 받습니다",
        "qa_submit": "묻기",
        "qa_evidence_prefix": "근거: ",
        "qa_ai_note": "　(AI 문장)",
        "qa_rules_note": "　(규칙 문장)",
    },
    "ja": {
        "sidebar_tagline": "過去の値動きを、その期間に実際にあった根拠から読み解く",
        "mode_label": "データモード",
        "mode_demo": "デモ（キャッシュ・オフライン）",
        "mode_live": "ライブ収集",
        "mode_help": "デモ: ネットワークなしで cache/・evidence/ のみ使用。ライブ: EDGAR・GDELT・yfinance に接続",
        "case": "ケース",
        "preset_NVDA_2025-01": "NVDA 2025-01 — AI・半導体の連動急落",
        "preset_TSLA_2024-10": "TSLA 2024-10 — 第3四半期決算の翌日に急騰",
        "preset_custom": "直接入力（米国ティッカー）",
        "ticker_input": "銘柄コード（米国ティッカー）",
        "quick_tickers_caption": "定番銘柄（ワンクリックで切替）",
        "quick_tickers_help": "{sym} に銘柄を切り替えます",
        "market_input": "市場指数",
        "sector_input": "業種プロキシETF（空なら自動）",
        "window_caption": "期間を直接指定",
        "quick_range_caption": "クイック期間設定",
        "quick_1m": "1ヶ月",
        "quick_3m": "3ヶ月",
        "quick_6m": "6ヶ月",
        "quick_1y": "1年",
        "quick_2y": "2年",
        "quick_1m_help": "直近30日（〜今日）",
        "quick_3m_help": "直近90日（〜今日）",
        "quick_6m_help": "直近180日（〜今日）",
        "quick_1y_help": "直近365日（〜今日）",
        "quick_2y_help": "直近730日（〜今日）",
        "start_date": "開始",
        "end_date": "終了",
        "apply_window": "期間を適用",
        "window_order_warn": "終了日は開始日より後にしてください。",
        "preset_meta": "銘柄 {ticker} · 市場 {market} · 業種 {sector}",
        "auto": "自動",
        "llm_expander": "LLM 判定（任意）",
        "llm_provider": "プロバイダー",
        "llm_none": "使用しない",
        "llm_gemini": "Gemini",
        "llm_openai": "OpenAI 互換",
        "llm_key": "APIキー",
        "llm_key_help": "環境変数 GEMINI_API_KEY / OPENAI_API_KEY も認識します",
        "llm_model": "モデル名（空なら既定）",
        "llm_base": "base URL（OpenAI 互換専用）",
        "llm_prefer_cached": "プリセットの事前生成回答を使う",
        "llm_prefer_help": "デモでは LLM なしでも完成した回答を表示します",
        "llm_toggle": "LLMを使う",
        "llm_toggle_help": "オフにするとAPIキーを消さずにすぐルールベース判定へ切り替えます（設定は保持）。",
        "llm_toggle_off_hint": "⚠ LLMトグルがオフのため、設定したプロバイダー・キーは使っていません。",
        "llm_test_btn": "🔌 接続テスト",
        "llm_test_ok": "✅ 接続に成功しました ({provider} / {model})",
        "llm_test_fail": "❌ 接続に失敗しました: {msg}",
        "llm_provider_hint": "プロバイダーを選んでください",
        "status_pending": "⚪ 判定方式: 計算中…",
        "status_llm": "🟢 判定方式: LLM ({detail}){suffix}",
        "status_llm_cache_suffix": " · 応答キャッシュ",
        "status_cached": "🔵 判定方式: 事前作成キャッシュ (preset){suffix}",
        "status_rules_fallback": "🟡 判定方式: ルール（LLM失敗 → 自動フォールバック）",
        "status_error": "LLMエラー: {err}",
        "status_rules_off": "⚪ 判定方式: ルール（LLMオフ）",
        "status_rules_unset": "⚪ 判定方式: ルール（LLM未設定）",
        "llm_off_suffix": "（LLMオフ）",
        "status_unset_hint": "「LLM 判定（任意）」でプロバイダーを選び API キーを入れると LLM が使えます。",
        "status_error_trunc": "…",
        "data_credit": "データ: yfinance（価格）· SEC EDGAR（開示）· GDELT（報道）",
        "grounded_caption": "LLM なしでもルールベースで動作します（Grounded-First）",
        "price_error": "価格データを読み込めませんでした: {exc}",
        "price_info": "デモモードなら cache/ に該当ティッカーの CSV があるか確認してください。ライブモードに切り替えるか `python build_cache.py` を実行すると取得します。",
        "window_error": "期間が正しくありません。終了日を開始日より後にしてください。",
        "header_hint": "— チャートで期間をドラッグするか、下のスライダーで変えると、その期間で再計算します",
        "legend_idx": "（指数化）",
        "vol_name": "出来高",
        "axis_price": "価格",
        "axis_vol": "出来高",
        "chart_caption": "点線 = 業種・指数（銘柄の開始値基準で指数化）。チャートを左右（日付軸）にドラッグするとその期間が選ばれます（縦方向の選択なし）。ボックス選択が効かない場合は下のスライダーを使ってください — 結果は同じです。",
        "slider_label": "期間（ドラッグが効かない場合はここで）",
        "slider_reset": "スライダーの状態を初期化しました（{exc}）",
        "spinner": "根拠を集めて分解中…",
        "analysis_error": "分析に失敗しました: {exc}",
        "rail_title": "**🔗 根拠レール・参照URL** · 収集 {n}件",
        "rail_caption": "開示 → 変動日に近い順。バッジで種類・収集経路を区別し、原文URLはクリックリンクで開きます（本文にはURLを載せません）。",
        "summary_line": "分析期間 {start} 〜 {end} · 最大変動日 ({focus}) · β推定 {est} · 判定方式 {mode}",
        "band_caption": "相対変動分解は、指定した期間（{start} 〜 {end}）全体の中で最も値動きが大きかった1日、最大変動日 ({big_day}) を選んで市場・業種・企業固有の要因に分けた値です。",
        "metric_bigret": "最大変動日 ({big_day})",
        "metric_mkt": "市場要因",
        "metric_sec": "業種要因",
        "metric_spec": "企業固有",
        "metric_disc": "開示確認",
        "disc_confirmed": "確認済み",
        "disc_absent": "該当期間の開示なし",
        "disc_pending": "判定保留",
        "disc_expander": "開示確認の根拠（検索範囲）",
        "disc_expander_caption": "「なし」も結論です。何を照会したかは下の Search Log にそのまま残ります。",
        "beta_warn": "β推定のデータが不足しているため、分解は参考値です（上場直後・低流動性の銘柄でよくあります）。",
        "beta_unavailable": "β推定に必要な営業日が不足しているため、相対分解を計算できませんでした（上場直後・期間がデータの先頭部分の場合など）。市場・業種・企業固有の指標は表示しません。",
        "ticker_empty": "銘柄コードを入力してください。",
        "facts_title": "**✅ 根拠事実** — 資料本文・計算値そのまま（AIの文章ではない）",
        "evidence_all": "根拠一覧（{n}件）— 本文要約と原文リンク",
        "no_link_calc": "（リンクなし・計算値）",
        "no_link": "（リンクなし）",
        "no_link_help": "株価データをもとにアプリが直接計算した数値（相対分解・出来高など）のため、外部記事のURLはありません。",
        "section_causes": "#### 原因候補 — 因果の可能性 × 根拠の種類",
        "link_reason_label": "🔗 因果のつながり",
        "flow_section": "#### 📅 期間の流れ — 最大変動日の前後のチャート×根拠",
        "flow_caption": "チャート上の価格・出来高の事実と、その日付に収集された開示・報道だけを時系列で合わせたものです。根拠のない日の動きは「記録された資料なし」と表示し、因果を断定しません。",
        "flow_timeline": "日別タイムライン — 価格・出来高の事実 + その日の資料",
        "flow_col_date": "日付",
        "flow_col_close": "終値",
        "flow_col_ret": "騰落率",
        "flow_col_vol": "出来高倍率（20日平均）",
        "flow_col_gap": "寄り付きギャップ",
        "flow_col_ev": "その日の資料",
        "flow_col_phase": "区分",
        "rail_empty": "表示する根拠がありません。",
        "phase_before": "変動日前",
        "phase_on": "最大変動日",
        "phase_after": "変動日後",
        "doc_title": "🧭 設計・限界",
        "abstain_warn": "**判定保留** — {reason}",
        "tier_desc_high": "直接の触媒",
        "tier_desc_mid": "間接要因",
        "tier_desc_low": "背景・市場",
        "no_evidence_tier": "該当する根拠なし",
        "rule_cap": "ルール上限を適用: {a} → {b}",
        "verify_warn": "検証警告 · {w}",
        "unverified_title": "**⚫ 未検証仮説 — 根拠なし、本文と分離**",
        "metric_collected": "収集根拠",
        "metric_cited": "引用された根拠",
        "metric_rejected": "拒否",
        "delta_pass": "通過",
        "delta_reject": "自動破棄あり",
        "metric_warnings": "検証警告",
        "count_unit": "{n}件",
        "label_counts": "ラベル — 根拠事実 {fact} · 解釈 {interp} · 未検証仮説 {hyp}　|　拒否 = 実在しない根拠IDの引用、または期間外の日付の引用",
        "verify_detail": "検証詳細 · Manifest",
        "reject_err": "根拠にないID、または期間外の日付を引用した主張は自動で破棄しました。",
        "verify_ok": "すべての主張が実在する根拠IDを引用し、日付も期間内です。",
        "warnings_head": "警告",
        "manifest_title": "**Answer Manifest** — 同じ入力なら同じ判定になるよう記録",
        "searchlog_expander": "Search Log — 何を照会したか（{n}件）",
        "searchlog_caption": "根拠の不在も「主張」ではなく「機械が数えた事実」でなければなりません。",
        "log_col_source": "情報源",
        "log_col_query": "照会",
        "log_col_status": "状態",
        "log_col_n": "件数",
        "log_col_note": "メモ",
        "log_col_at": "時刻",
        "hypo_section": "#### 🧪 自分の仮説と照合 — なぜ動いたと思う？",
        "hypo_caption": "判定はルール（日付の一致・一次資料の有無・相対分解の寄与）が先に決めます。AIが仮説を褒める仕組みではありません。",
        "hypo_input": "自分の仮説",
        "hypo_placeholder": "例: 決算が悪かったから / 金利のせい / 業種全体が下がったから",
        "hypo_button": "仮説を検証",
        "verdict_line": "**判定: {vic} {verdict}** — {explain}",
        "hypo_topics": "仮説のテーマ: {cats}",
        "support_head": "**支持する根拠**",
        "counter_head": "**反証となる事実**",
        "none": "なし",
        "qa_section": "#### 💬 この期間について質問 — 根拠に縛られた質問だけ",
        "qa_ex1": "同業種はどう動いた？",
        "qa_ex2": "この期間に決算の開示はあった？",
        "qa_ex3": "明日上がる？（範囲外の例）",
        "qa_ex3_q": "明日上がる？",
        "qa_label": "質問",
        "qa_placeholder": "この期間の根拠で答えられることだけを受け付けます",
        "qa_submit": "質問する",
        "qa_evidence_prefix": "根拠: ",
        "qa_ai_note": "　（AIの文章）",
        "qa_rules_note": "　（ルール文）",
    },
}


def tr(lang: str, key: str, **kw) -> str:
    table = T.get(lang, T["ko"])
    s = table.get(key) or T["ko"].get(key, key)
    return s.format(**kw) if kw else s


def localize_error(msg: str, lang: str) -> str:
    """예외 메시지(라이브 수집 실패·구간 오류 등)의 알려진 문구를 일본어로 바꿔 준다."""
    s = str(msg)
    if lang != "ja":
        return s
    for ko, ja in (
        ("캐시 없음(오프라인 모드)", "キャッシュなし（オフラインモード）"),
        ("yfinance 0건(티커 확인)", "yfinance 0件（ティッカー確認）"),
        ("yfinance 오류", "yfinance エラー"),
        ("거래일이 2일 미만입니다. 구간을 넓혀 주세요.",
         "取引日が2日未満です。期間を広げてください。"),
        ("구간이 데이터 범위를 벗어났습니다", "期間がデータの範囲外です"),
    ):
        s = s.replace(ko, ja)
    return s


MODE_LABEL = {
    "ko": {"llm": "LLM", "cached": "사전 생성", "rules": "규칙"},
    "ja": {"llm": "LLM", "cached": "事前生成", "rules": "ルール"},
}


# ---------------------------------------------------------------- 판정 방식 상태 표시
STATUS_ERROR_MAX = 160


def judgement_status_lines(lang: str, meta: dict, llm_enabled: bool, provider,
                           has_key: bool) -> tuple[str, str, str]:
    """사이드바에 표시할 현재 판정 방식 줄을 (본문, 오류 상세, 힌트)로 돌려준다.

    mode: llm(모델·캐시 여부) / cached(사전 생성 답변) / rules(LLM 실패 → 폴백,
    LLM 오프, LLM 미설정) 네 갈래로 구분한다.
    """
    meta = meta or {}
    mode = meta.get("mode")
    err = meta.get("error")
    if mode == "llm":
        detail = " / ".join(x for x in ((provider or ""), (meta.get("model") or "")) if x)
        suffix = tr(lang, "status_llm_cache_suffix") if meta.get("cached") else ""
        return tr(lang, "status_llm", detail=detail, suffix=suffix), "", ""
    if mode == "cached":
        suffix = "" if llm_enabled else tr(lang, "llm_off_suffix")
        return tr(lang, "status_cached", suffix=suffix), "", ""
    if err:
        e = str(err)
        if len(e) > STATUS_ERROR_MAX:
            e = e[:STATUS_ERROR_MAX] + tr(lang, "status_error_trunc")
        return tr(lang, "status_rules_fallback"), tr(lang, "status_error", err=e), ""
    if not llm_enabled:
        return tr(lang, "status_rules_off"), "", ""
    if provider in (None, "none") or not has_key:
        return tr(lang, "status_rules_unset"), "", tr(lang, "status_unset_hint")
    return tr(lang, "status_rules_off"), "", ""


def render_judgement_status(slot, lang: str, meta: dict, llm_enabled: bool,
                            provider, has_key: bool) -> None:
    """st.empty() 플레이스홀더는 매 호출이 내용을 대체하므로 한 번의 markdown 으로 모두 그린다."""
    line, detail, hint = judgement_status_lines(lang, meta, llm_enabled, provider, has_key)
    parts = [f"**{line}**"]
    for extra in (detail, hint):
        if extra:
            parts.append("<span style='font-size:0.78rem;color:gray'>"
                         f"{html.escape(extra)}</span>")
    slot.markdown("  \n".join(parts), unsafe_allow_html=True)


TYPE_BADGE = {
    "ko": {"disclosure": "📄 공시", "news": "📰 보도", "market": "📊 시장데이터"},
    "ja": {"disclosure": "📄 開示", "news": "📰 報道", "market": "📊 市場データ"},
}
ORIGIN_LABEL = {
    "ko": {"live": "라이브", "cache": "캐시", "preset": "사전 수집", "local": "계산"},
    "ja": {"live": "ライブ", "cache": "キャッシュ", "preset": "事前収集", "local": "計算"},
}
LABEL_ICON = {core.LABEL_FACT: "✅", core.LABEL_INTERP: "🧠", core.LABEL_HYP: "⚫"}
DISC_STYLE_KEY = {
    core.DISCLOSURE_CONFIRMED: ("🟢", "disc_confirmed"),
    core.DISCLOSURE_ABSENT: ("🟡", "disc_absent"),
    core.DISCLOSURE_PENDING: ("⚪", "disc_pending"),
}

DOC_TEXT = {
    "ko": """
**Grounded-First 7단계** — ① 가격 ② 사실·상대분해(숫자만) ③ 공시·보도 검색 ④ 근거표 정규화(≤30건)
⑤ 규칙 사전 스코어 ⑥ JSON 고정 스키마 판정(temp 0.2, 근거 id 필수) ⑦ 기계 검증 → 표시

**두 축** — 인과 가능성(High/Mid/Low)은 날짜 근접·1차자료·독립 2매체로 **기계적 상한**을 두고,
근거 유형(공시/보도/시장데이터)은 인용한 근거에서 자동으로 붙습니다. LLM이 상한을 넘는 등급을 주면 내립니다.

**세 라벨** — 근거 사실(자료 본문의 숫자·사실) / 해석(AI의 인과 읽기) / 미검증 가설(별도 격리)

**기계 검증 6종** — ① 실재 id ② 구간 밖 날짜 ③ 수치 대조(근거 본문에 없는 숫자는 '근거 사실'에서 '해석'으로 하향)
④ 링크 응답(404만 실패로 처리, 차단은 '확인 불가') ⑤ 출처 유형 혼동 ⑥ 재현성(캐시·temp 0.2·Manifest)

**세 가지 공시 상태** — 확인됨 / 해당 기간 공시 없음(Absence of Proof) / 판정 보류.
조회 범위·건수·실패 이유는 Search Log 에 그대로 남습니다.

**하지 않는 것** — 예측, 매매 추천, 목표주가, 인과의 증명, 분봉·실시간, 유료 뉴스 재배포.

**추가 표시** — ① 원인 카드의 🔗 인과의 연결 포인트(근거 → 값변동 경로를 1~2문장으로): 근거에 없는 수치·구간 밖 날짜는 검증에서 표시를 거릅니다.
② 📅 기간의 흐름(최대 변동일 전 → 당일 → 후): 가격·거래량·상대분해 계산값과 그날의 공시·보도만 시간순으로 맞춘 시계열이며, 근거가 없는 날은 '기록된 자료 없음'으로 표시합니다.
③ Q&A의 기간 전체 상대분해 읽기: 뉴스가 0건이거나 적어도 기간 전체 분해에서 시장·업종 요인이 주도하면 그 숫자와 함께 해석을 붙입니다.
④ 보도 0건 안내: GDELT(무료 보도 API) 특성상 보도를 가져오지 못한 경우 기간의 흐름 오른쪽 근거 레일·근거 일람·Search Log 에 그 사실과 공시(EDGAR) 확인 상태를 한 줄로 표시합니다.

**한계** — 일봉만 사용. 보도는 GDELT 기준이라 모든 기사를 망라하지 않으며 한국어·일본어는 얇습니다. 공시 본문 이해는 얕습니다.
상장 직후·저유동성 종목은 분해가 불안정합니다. **모르면 '없음' 또는 '보류'라고 씁니다.**

**데이터** — yfinance(가격·지수·ETF, 키 불필요) · SEC EDGAR submissions(공시, User-Agent 필요) ·
GDELT DOC 2.0(보도, 5초당 1회 제한 → 재시도·캐시). LLM 은 Gemini 또는 OpenAI 호환(선택).
""",
    "ja": """
**Grounded-First 7ステップ** — ① 価格 ② 事実・相対分解（数字のみ） ③ 開示・報道の検索 ④ 根拠表の正規化（≤30件）
⑤ ルール辞書スコア ⑥ JSON固定スキーマ判定（temp 0.2、根拠ID必須） ⑦ 機械検証 → 表示

**2軸** — 因果の可能性（High/Mid/Low）は日付の近さ・一次資料・独立2媒体で**機械的な上限**を決め、
根拠の種類（開示/報道/市場データ）は引用した根拠から自動で付きます。LLMが上限を超える等級を出したら下げます。

**3ラベル** — 根拠事実（資料本文の数字・事実） / 解釈（AIによる因果の読み） / 未検証仮説（別枠に隔離）

**機械検証 6種** — ① 実在ID ② 期間外の日付 ③ 数値対照（根拠本文にない数字は「根拠事実」から「解釈」へ格下げ）
④ リンク応答（404のみ失敗、ブロックは「確認不可」） ⑤ 出所種別の混同 ⑥ 再現性（キャッシュ・temp 0.2・Manifest）

**3つの開示状態** — 確認済み / 該当期間の開示なし（Absence of Proof） / 判定保留。
照会範囲・件数・失敗理由は Search Log にそのまま残ります。

**やらないこと** — 予測、売買推奨、目標株価、因果の証明、分足・リアルタイム、有料ニュースの再配布。

**追加表示** — ① 原因カードの 🔗 因果のつながり（根拠 → 値動きの経路を1〜2文で）：根拠にない数値・期間外の日付は検証で表示を止めます。
② 📅 期間の流れ（最大変動日の前 → 当日 → 後）：価格・出来高・相対分解の計算値とその日の開示・報道だけを時系列で合わせたもので、根拠のない日は「記録された資料なし」と表示します。
③ Q&Aの期間全体相対分解の読み：ニュースが0件・乏しくても、期間全体の分解で市場・業種要因が主導していれば数字とともに解釈を添えます。
④ 報道0件の案内：GDELT（無料の報道API）の仕様で報道を取得できなかった場合、その事実と開示（EDGAR）の確認状態を期間の流れ右の根拠レール・根拠一覧・Search Log に1行で表示します。

**限界** — 日足のみ使用。報道は GDELT 基準で網羅ではなく、韓国語・日本語は薄いです。開示本文の理解は浅いです。
上場直後・低流動性の銘柄は分解が不安定です。**わからなければ「なし」または「保留」と書きます。**

**データ** — yfinance（価格・指数・ETF、キー不要）· SEC EDGAR submissions（開示、User-Agent必要）·
GDELT DOC 2.0（報道、5秒あたり1回の制限 → 再試行・キャッシュ）。LLM は Gemini または OpenAI 互換（任意）。
""",
}


# ---------------------------------------------------------------- 상태
LLM_PROVIDER_KEYS = ["none", "gemini", "openai"]


def normalize_preset_sel(value) -> str:
    """세션에 남은 옛 표시 라벨·낯선 값을 정규 프리셋 키(PRESET_KEYS)로 되돌린다.

    구버전을 열어 둔 브라우저 탭이 그대로 새 버전으로 리로드되면 preset_sel 에
    '직접 입력 (미국 티커)' 같은 옛 표시 라벨이 남을 수 있다. 여기서 반드시
    PRESET_KEYS 안의 값으로 바꿔 두어 core.PRESETS[preset_sel] 가 절대 KeyError 를 내지 않게 한다.
    """
    if value in PRESET_KEYS:
        return value
    s = str(value or "")
    if "직접 입력" in s or "直接入力" in s:
        return "custom"
    if "NVDA" in s.upper():
        return "NVDA_2025-01"
    if "TSLA" in s.upper():
        return "TSLA_2024-10"
    return "NVDA_2025-01"


def normalize_data_mode(value) -> str:
    """data_mode 는 'demo'/'live' 만 허용한다. 옛 표시 라벨(데모…, 라이브…)도 되돌린다."""
    if value in ("demo", "live"):
        return value
    s = str(value or "")
    if "라이브" in s or "live" in s.lower():
        return "live"
    return "demo"


def as_date(value):
    """세션에 남은 날짜 값을 date 로 맞춘다(문자열·datetime·그 외는 None)."""
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    if isinstance(value, str):
        try:
            return dt.date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def snap_range(a: dt.date, b: dt.date, options: list) -> tuple[dt.date, dt.date]:
    """슬라이더 옵션(거래일) 밖의 날짜를 가장 가까운 거래일 쌍으로 맞춘다.

    주말·휴장일을 시작/종료일로 두면 select_slider 가 ValueError 를 내므로
    (예: 「최근 3개월 (~오늘)」 버튼은 오늘-90일·오늘을 넣는다) 옵션 안의 값으로 스냅한다.
    """
    if len(options) < 2:
        return (a, b)
    i0 = min(range(len(options)), key=lambda i: abs((options[i] - a).days))
    i1 = min(range(len(options)), key=lambda i: abs((options[i] - b).days))
    if i0 >= i1:
        if i0 < len(options) - 1:
            i1 = i0 + 1
        else:
            i0, i1 = len(options) - 2, len(options) - 1
    return options[i0], options[i1]


def init_state() -> None:
    ss = st.session_state
    pending = ss.pop("_pending", None)
    if pending:
        for k, v in pending.items():
            ss[k] = v
        if "win0" in pending or "win1" in pending:
            # 새 구간을 위젯 생성 전에 넣었으니 날짜 입력칸(폼)도 그 값으로 다시 그리게 비운다
            ss.pop("form_d0", None)
            ss.pop("form_d1", None)
    # --- 가드: 옛 탭이 남긴 표시 라벨·예상 밖 값이 세션에 있어도 여기서 정규화해 절대 죽지 않는다
    ss.setdefault("preset_sel", "NVDA_2025-01")
    ss["preset_sel"] = normalize_preset_sel(ss.get("preset_sel"))
    ss.setdefault("data_mode", "live")          # 기본값 = 라이브 수집(발표 당일 네트워크 사정이 나쁘면 demo 선택)
    if ss.get("data_mode") not in ("demo", "live"):
        ss["data_mode"] = normalize_data_mode(ss.get("data_mode"))
    if ss.get("llm_provider") not in LLM_PROVIDER_KEYS:
        ss["llm_provider"] = "none"
    # LLM 온/오프 토글 — 기본 켬(키·제공자를 넣으면 바로 동작). 끄면 설정은 유지한 채 규칙/캐시만 쓴다.
    if not isinstance(ss.get("llm_enabled"), bool):
        ss["llm_enabled"] = True
    ss.setdefault("ticker_custom", "NVDA")
    ss.setdefault("market_custom", "^IXIC")
    ss.setdefault("sector_custom", "")
    for _k in ("win0", "win1"):
        if _k in ss:
            _d = as_date(ss.get(_k))
            if _d is None:
                ss.pop(_k, None)
            else:
                ss[_k] = _d
    if "win0" not in ss or "win1" not in ss:
        p = core.PRESETS.get("NVDA_2025-01")
        if p:
            ss["win0"] = dt.date.fromisoformat(p["start"])
            ss["win1"] = dt.date.fromisoformat(p["end"])
    # 프리셋 → 직접 입력(custom) 전환 시: 최근 3개월(~오늘)을 초기 구간으로 잡는다.
    if ss.get("_preset_synced") != ss["preset_sel"] and ss["preset_sel"] == "custom":
        if not (pending and ("win0" in pending or "win1" in pending)):
            _today = dt.date.today()
            ss["win0"] = _today - dt.timedelta(days=DEFAULT_CUSTOM_DAYS)
            ss["win1"] = _today
    if ss.get("_preset_synced") != ss["preset_sel"] and ss["preset_sel"] != "custom":
        p = core.PRESETS.get(ss["preset_sel"])
        if p:
            ss["win0"] = dt.date.fromisoformat(p["start"])
            ss["win1"] = dt.date.fromisoformat(p["end"])
    if ss.get("_preset_synced") != ss["preset_sel"]:
        ss["_preset_synced"] = ss["preset_sel"]
        ss.pop("slider_win", None)
        ss.pop("form_d0", None)
        ss.pop("form_d1", None)
        ss.pop("hypo_result", None)
        ss.pop("hypo_text", None)
        ss["qa_history"] = []
    if not isinstance(ss.get("qa_history"), list):
        ss["qa_history"] = []


init_state()
SS = st.session_state


def current_hypothesis_result(a, lang: str):
    """세션에 남은 가설 대조 결과를 현재 구간·언어 기준으로 돌려준다(없으면 None).

    Q&A 를 상단 오른쪽으로 옮기면서, Q&A 의 LLM 문맥(hypothesis)에도 같은 결과를 넘기도록
    하단 가설 대조 섹션과 별개로 분석 직후에 읽어 둔다.
    """
    hk = SS.get("hypo_key")
    if (isinstance(hk, tuple) and hk[:3] == (a.ticker, a.start, a.end)
            and SS.get("hypo_result")):
        if (len(hk) >= 4 and hk[3] == lang) or len(hk) == 3:
            return SS["hypo_result"]
        if (SS.get("hypo_text") or "").strip():
            # 언어를 바꿨다면 같은 가설을 새 언어로 다시 대조해 보여 준다
            return core.check_hypothesis(SS.get("hypo_text", ""), a, lang=lang)
    return None


@st.cache_data(show_spinner=False, ttl=1800)
def cached_prices(ticker: str, allow_net: bool) -> pd.DataFrame:
    return sources.load_prices(ticker, allow_net)


@st.cache_data(show_spinner=False, ttl=900, max_entries=32)
def cached_analysis(ticker: str, start: str, end: str, market: str, sector: str,
                    allow_net: bool) -> core.Analysis:
    return core.build_analysis(ticker, start, end, market=market or "^IXIC",
                               sector=sector or None, allow_network=allow_net)


# ---------------------------------------------------------------- 사이드바
with st.sidebar:
    st.markdown("### 📈 Retrace")
    # 언어 전환 스위치 — 기본은 한국어(발표용). 여기서 고른 값이 화면 전체의 lang 이 된다.
    ui_lang = st.radio("언어 / 言語", ["한국어", "日本語"], index=0, horizontal=True, key="ui_lang")
    lang = "ja" if ui_lang == "日本語" else "ko"
    if SS.get("_ui_lang_prev") not in (None, lang):
        SS["qa_history"] = []          # 언어를 바꾸면 이전 언어로 받은 Q&A 기록은 비운다
    SS["_ui_lang_prev"] = lang
    st.caption(tr(lang, "sidebar_tagline"))

    mode = st.radio(tr(lang, "mode_label"), ["live", "demo"], index=0, key="data_mode",
                    format_func=lambda k: tr(lang, f"mode_{k}"),
                    help=tr(lang, "mode_help"))
    allow_net = mode == "live"

    # LLM 온/오프 토글 + 현재 판정 방식 표시(판정 결과가 나온 뒤 status_slot 을 채운다)
    llm_enabled = st.toggle(tr(lang, "llm_toggle"), key="llm_enabled",
                            help=tr(lang, "llm_toggle_help"))
    status_slot = st.empty()
    status_slot.markdown(f"**{tr(lang, 'status_pending')}**")
    if not llm_enabled and ((SS.get("llm_provider") or "none") != "none"
                            or (SS.get("llm_key") or "").strip()):
        st.caption(tr(lang, "llm_toggle_off_hint"))

    st.selectbox(tr(lang, "case"), PRESET_KEYS, key="preset_sel",
                 format_func=lambda k: tr(lang, f"preset_{k}"))

    if SS["preset_sel"] == "custom":
        ticker = st.text_input(tr(lang, "ticker_input"), key="ticker_custom")
        # 대표 종목 원클릭 전환 — 위젯 생성 후 key 를 직접 바꾸면 StreamlitAPIException 이 나므로
        # _pending 으로 넘겨 다음 rerun 의 init_state 에서 ticker_custom 을 갈아끼운다.
        st.caption(tr(lang, "quick_tickers_caption"))
        qcols = st.columns(3)
        _cur_ticker = (SS.get("ticker_custom") or "").strip().upper()
        for _i, (_sym, _qlabel) in enumerate(QUICK_TICKERS):
            with qcols[_i % 3]:
                if st.button(_qlabel, key=f"quick_ticker_{_sym}", width="stretch",
                             type="primary" if _cur_ticker == _sym else "secondary",
                             help=tr(lang, "quick_tickers_help", sym=_sym)):
                    SS["_pending"] = {"ticker_custom": _sym}
                    st.rerun()
        market = st.text_input(tr(lang, "market_input"), key="market_custom")
        sector = st.text_input(tr(lang, "sector_input"), key="sector_custom")
        # 「최근 1/3/6개월 · 1/2년 (~오늘)」 원클릭 기간 설정
        # 사이드바 폭에서도 라벨이 잘리지 않게 2단(상단 3열: 1/3/6개월, 하단 2열: 1/2년)으로 배치한다.
        st.caption(tr(lang, "quick_range_caption"))
        _today = dt.date.today()
        _rcols = []
        for _ri in range(0, len(QUICK_RANGE_DAYS), 3):
            _rcols.extend(st.columns(len(QUICK_RANGE_DAYS[_ri:_ri + 3]), gap="small"))
        for _ri, (_rk, _rdays) in enumerate(QUICK_RANGE_DAYS):
            with _rcols[_ri]:
                if st.button(tr(lang, f"quick_{_rk}"), key=f"quick_range_{_rk}", width="stretch",
                             help=tr(lang, f"quick_{_rk}_help")):
                    SS["_pending"] = {"win0": _today - dt.timedelta(days=_rdays), "win1": _today}
                    SS.pop("slider_win", None)
                    SS.pop("form_d0", None)
                    SS.pop("form_d1", None)
                    st.rerun()
        with st.form("window_form"):
            st.caption(tr(lang, "window_caption"))
            d0 = st.date_input(tr(lang, "start_date"), value=SS["win0"], key="form_d0")
            d1 = st.date_input(tr(lang, "end_date"), value=SS["win1"], key="form_d1")
            if st.form_submit_button(tr(lang, "apply_window")):
                if d0 < d1:
                    SS["win0"], SS["win1"] = d0, d1
                    SS.pop("slider_win", None)
                    SS.pop("hypo_result", None)
                    st.rerun()
                else:
                    st.warning(tr(lang, "window_order_warn"))
    else:
        p = core.PRESETS.get(SS["preset_sel"]) or core.PRESETS["NVDA_2025-01"]
        ticker, market, sector = p["ticker"], p["market"], p["sector"] or ""
        st.caption(tr(lang, "preset_meta", ticker=ticker, market=market,
                      sector=sector or tr(lang, "auto")))

    with st.expander(tr(lang, "llm_expander"), expanded=False):
        prov_tok = st.selectbox(tr(lang, "llm_provider"), ["none", "gemini", "openai"], index=0,
                                key="llm_provider", format_func=lambda k: tr(lang, f"llm_{k}"))
        st.text_input(tr(lang, "llm_key"), type="password", key="llm_key",
                      help=tr(lang, "llm_key_help"))
        st.text_input(tr(lang, "llm_model"), key="llm_model",
                      placeholder="gemini-3.5-flash-lite / gpt-4o-mini")
        st.text_input(tr(lang, "llm_base"), key="llm_base",
                      placeholder="https://api.openai.com/v1")
        # LLM 켬 + 키는 있는데 제공자를 고르지 않았으면 친절한 힌트
        if llm_enabled and prov_tok == "none" and (SS.get("llm_key") or "").strip():
            st.info(tr(lang, "llm_provider_hint"))
        if st.button(tr(lang, "llm_test_btn"), key="llm_test_btn"):
            _test_provider = prov_tok if prov_tok in ("gemini", "openai") else "none"
            _test_key = ((SS.get("llm_key") or "").strip()
                         or (llm_mod.key_from_env(_test_provider) if _test_provider != "none" else ""))
            _test_model = (SS.get("llm_model") or "").strip()
            _test_base = (SS.get("llm_base") or "").strip()
            _tres = llm_mod.test_connection(_test_provider, _test_key,
                                             model=_test_model, base_url=_test_base,
                                             lang=lang)
            SS["llm_test_result"] = {
                "ok": bool(_tres.get("ok")),
                "provider": _tres.get("provider") or _test_provider,
                "model": _tres.get("model") or _test_model,
                "message": _tres.get("message") or "",
                "lang": lang,
                "key_fp": (hashlib.sha256(_test_key.encode("utf-8")).hexdigest()[:8]
                           if _test_key else ""),
            }
        _tres = SS.get("llm_test_result")
        if isinstance(_tres, dict):
            if _tres.get("ok"):
                st.success(tr(lang, "llm_test_ok", provider=_tres.get("provider", ""),
                              model=_tres.get("model", "")))
            else:
                st.error(tr(lang, "llm_test_fail", msg=_tres.get("message", "")))
        prefer_cached = st.checkbox(tr(lang, "llm_prefer_cached"), value=True,
                                    key="llm_prefer_cached",
                                    help=tr(lang, "llm_prefer_help"))
    st.divider()
    st.caption(tr(lang, "data_credit"))
    st.caption(tr(lang, "grounded_caption"))


provider = {"none": None, "gemini": "gemini", "openai": "openai"}[prov_tok]
# 제공자가 'none(사용 안 함)'이면 입력칸에 남은 키·환경변수 키를 쓰지 않는다(LLM 호출 안 함).
key = (((SS.get("llm_key") or "").strip() or llm_mod.key_from_env(provider))
       if provider else "")
# 토글이 꺼져 있으면 키를 지우지 않고 이번 실행에서만 LLM 호출을 막는다(설정은 세션에 그대로 남는다)
llm_enabled = bool(SS.get("llm_enabled", True))
effective_provider = provider if llm_enabled else None
effective_key = key if llm_enabled else ""

# 입력값 정규화 — 앞뒤 공백·소문자 티커가 캐시 파일 이름과 어긋나지 않도록
ticker = (ticker or "").strip().upper()
market = (market or "").strip()
sector = (sector or "").strip()
if not ticker:
    st.error(tr(lang, "ticker_empty"))
    st.stop()

# ---------------------------------------------------------------- 가격
try:
    prices = cached_prices(ticker, allow_net)
except Exception as exc:
    st.error(tr(lang, "price_error", exc=localize_error(exc, lang)))
    st.info(tr(lang, "price_info"))
    st.stop()

dates = list(prices.index.date)
w0 = min(max(SS["win0"], dates[0]), dates[-1])
w1 = min(max(SS["win1"], dates[0]), dates[-1])
if w0 >= w1:
    st.error(tr(lang, "window_error"))
    st.stop()

view0 = max(dates[0], w0 - dt.timedelta(days=VIEW_PAD_DAYS))
view1 = min(dates[-1], w1 + dt.timedelta(days=VIEW_PAD_DAYS))
view = prices.loc[str(view0):str(view1)]


def scaled(df: pd.DataFrame) -> pd.Series:
    """업종·지수를 종목의 구간 시작가에 맞춰 지수화한다(상대 흐름 비교용)."""
    d = df.loc[str(view0):str(view1)]
    if d.empty:
        return pd.Series(dtype=float)
    base_stock = view.loc[str(w0):].Close
    if base_stock.empty:
        return pd.Series(dtype=float)
    s0 = float(d.loc[str(w0):].Close.iloc[0]) if len(d.loc[str(w0):]) else float(d.Close.iloc[0])
    return d.Close * float(base_stock.iloc[0]) / s0


mkt_df = None
try:
    mkt_df = sources.load_prices(market, allow_net) if market else None
except Exception:
    mkt_df = None
sec_df = None
try:
    sec_df = sources.load_prices(sector, allow_net) if sector else None
except Exception:
    sec_df = None

st.markdown(
    f"### {ticker}　{w0} 〜 {w1}　"
    f"<span style='font-size:0.8rem;color:gray'>{tr(lang, 'header_hint')}</span>",
    unsafe_allow_html=True)

left, right = st.columns([2.0, 1.0], gap="medium")

with left:
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.76, 0.24],
                        vertical_spacing=0.04)
    fig.add_trace(go.Scatter(x=view.index, y=view.Close, name=ticker,
                             mode="lines+markers",
                             line=dict(width=2.4, color="#2b6cb0"),
                             marker=dict(size=5, opacity=0.02, color="#2b6cb0"),
                             hovertemplate="%{x|%Y-%m-%d}<br>%{y:.2f}<extra></extra>"),
                  row=1, col=1)
    for df, name, color in ((sec_df, f"{sector} {tr(lang, 'legend_idx')}", "#dd6b20"),
                            (mkt_df, f"{market} {tr(lang, 'legend_idx')}", "#718096")):
        if df is not None:
            s = scaled(df)
            if len(s):
                fig.add_trace(go.Scatter(x=s.index, y=s.values, name=name,
                                         line=dict(width=1.2, dash="dot", color=color),
                                         hovertemplate="%{x|%Y-%m-%d}<br>%{y:.2f}<extra></extra>"),
                              row=1, col=1)
    fig.add_trace(go.Bar(x=view.index, y=view.Volume, name=tr(lang, "vol_name"),
                         marker_color="#cbd5e0",
                         hovertemplate="%{x|%Y-%m-%d}<br>%{y:,.0f}<extra></extra>"), row=2, col=1)
    fig.add_vrect(x0=str(w0), x1=str(w1), fillcolor="#2b6cb0", opacity=0.10, line_width=0)
    fig.update_layout(height=420, margin=dict(l=6, r=6, t=28, b=6),
                      legend=dict(orientation="h", yanchor="bottom", y=1.02, x=0),
                      dragmode="select", selectdirection="h", hovermode="x unified")
    fig.update_yaxes(title_text=tr(lang, "axis_price"), row=1, col=1)
    fig.update_yaxes(title_text=tr(lang, "axis_vol"), row=2, col=1)
    fig.update_xaxes(rangeslider_visible=False)

    sel = st.plotly_chart(fig, width="stretch", key="chart", on_select="rerun",
                          selection_mode=("box",), theme="streamlit")
    st.caption(tr(lang, "chart_caption"))

# ---------------------------------------------------------------- 구간 선택
# points(선택된 점 2개 이상) 또는 box(가로 드래그 영역의 x 범위)에서 날짜 구간을 꺼낸다.
nd0, nd1 = core.selection_window(sel)
if nd0 and nd1 and nd0 < nd1:
    sig = (nd0, nd1)
    if sig != SS.get("_last_sel"):
        SS["_last_sel"] = sig
        if sig != (w0, w1):
            SS["win0"], SS["win1"] = nd0, nd1
            SS["_pending"] = {"win0": nd0, "win1": nd1}
            SS["slider_win"] = sig
            SS.pop("hypo_result", None)
            st.rerun()

opts = [d for d in dates if view0 <= d <= view1] or dates
if "slider_win" not in SS:
    # 구간 끝이 주말·휴장일이면 옵션에 없어 select_slider 가 ValueError 를 낸다 → 가장 가까운 거래일로 스냅
    SS["slider_win"] = snap_range(w0, w1, opts)
try:
    pair = st.select_slider(tr(lang, "slider_label"), options=opts,
                            key="slider_win", format_func=lambda d: d.strftime("%Y-%m-%d"))
    if isinstance(pair, tuple) and len(pair) == 2 and pair != (w0, w1):
        SS["win0"], SS["win1"] = pair
        SS["_pending"] = {"win0": pair[0], "win1": pair[1]}
        SS.pop("hypo_result", None)
        st.rerun()
except Exception as exc:
    SS.pop("slider_win", None)
    st.caption(tr(lang, "slider_reset", exc=type(exc).__name__))

# ---------------------------------------------------------------- 분석
try:
    with st.spinner(tr(lang, "spinner")):
        a = cached_analysis(ticker, str(w0), str(w1), market, sector, allow_net)
except Exception as exc:
    st.error(tr(lang, "analysis_error", exc=localize_error(exc, lang)))
    st.stop()
by = a.by_id()
# 報道（GDELT）が0件のときの1行案内（統合根拠レール・根拠一覧・Search Log に出す）
news_notice = core.news_absence_notice(a, lang)

health = None
if allow_net:
    urls = [e["url"] for e in a.items if (e.get("url") or "").startswith("http")]
    todo = [u for u in urls if u not in _URL_HEALTH]
    if todo:
        _URL_HEALTH.update(core.url_health([{"url": u} for u in todo]))
    health = {u: _URL_HEALTH.get(u, "error") for u in urls}

res = core.run_judgement(a, provider=effective_provider, api_key=effective_key or "",
                         model=(SS.get("llm_model") or "").strip(),
                         base_url=(SS.get("llm_base") or "").strip(),
                         allow_network=allow_net, prefer_cached=prefer_cached,
                         url_check=health, lang=lang)
# 사이드바의 판정 방식 표시를 실제 결과(mode·모델·오류)로 채운다
render_judgement_status(status_slot, lang, res["meta"], llm_enabled,
                        effective_provider, bool(effective_key))

# 가설 대조 결과 — Q&A(상단 오른쪽)의 LLM 문맥에도 넘기므로 Q&A 를 그리기 전에 읽어 둔다
hr = current_hypothesis_result(a, lang)

# ---------------------------------------------------------------- 문맥 Q&A (상단 오른쪽 — 차트 옆)
# 분석(a·res)이 끝난 뒤 right 컬럼에 그려 넣는다. 스크롤 박스 안에 제목·예시 버튼·질문 폼·답변 기록을 모두 담는다.
with right:
    with st.container(height=452, border=True):
        st.markdown(tr(lang, "qa_section"))
        SS.setdefault("qa_history", [])
        e1, e2, e3 = st.columns(3)
        if e1.button(tr(lang, "qa_ex1"), key="q1"):
            SS["_q"] = tr(lang, "qa_ex1")
        if e2.button(tr(lang, "qa_ex2"), key="q2"):
            SS["_q"] = tr(lang, "qa_ex2")
        if e3.button(tr(lang, "qa_ex3"), key="q3"):
            SS["_q"] = tr(lang, "qa_ex3_q")

        if SS.get("_q"):
            SS["qa_input"] = SS.pop("_q")
        with st.form("qa_form", clear_on_submit=True):
            q = st.text_input(tr(lang, "qa_label"), key="qa_input",
                              placeholder=tr(lang, "qa_placeholder"))
            asked = st.form_submit_button(tr(lang, "qa_submit"))
        if asked and q.strip():
            ans = core.run_qa(q, a, provider=effective_provider, api_key=effective_key or "",
                              model=(SS.get("llm_model") or "").strip(),
                              base_url=(SS.get("llm_base") or "").strip(),
                              hypothesis=(hr or {}).get("verdict_label", (hr or {}).get("verdict", "")),
                              lang=lang)
            SS["qa_history"].insert(0, {"q": q, "window": f"{a.start}~{a.end}", **ans})

        for item in SS["qa_history"][:6]:
            with st.container(border=True):
                st.markdown(f"**Q. {item['q']}**　<span style='font-size:0.75rem;color:gray'>"
                            f"{item.get('window', '')}</span>", unsafe_allow_html=True)
                if item.get("in_scope"):
                    st.markdown(item["answer"])
                    if item.get("evidence_ids"):
                        note_txt = (tr(lang, "qa_ai_note") if item.get("mode") == "llm"
                                    else tr(lang, "qa_rules_note"))
                        st.caption(tr(lang, "qa_evidence_prefix") + " · ".join(item["evidence_ids"]) + note_txt)
                else:
                    st.warning(item["answer"])
                for w in item.get("warnings") or []:
                    st.caption(tr(lang, "verify_warn", w=w))

# ---------------------------------------------------------------- 요약 밴드
big_day = a.stats.get("big_day") or a.focus_day
st.caption(tr(lang, "summary_line", start=a.start, end=a.end, focus=a.focus_day,
              est=core.localize_est(a.decomp.get("est_window", "—"), lang),
              mode=MODE_LABEL[lang].get(res["meta"]["mode"], res["meta"]["mode"])))
dd = a.decomp.get("day") or {}
sh = a.decomp.get("day_share") or {}
if dd:
    st.caption(tr(lang, "band_caption", start=a.start, end=a.end, big_day=big_day))

c0, c1, c2, c3, c4 = st.columns([1.05, 1, 1, 1, 1.25])
c0.metric(tr(lang, "metric_bigret", big_day=big_day), f"{a.stats['big_ret']:+.2f}%")
if dd:
    c1.metric(tr(lang, "metric_mkt"), f"{dd.get('mkt', 0):+.1f}pt", f"{sh.get('mkt', 0) * 100:.0f}%")
    c2.metric(tr(lang, "metric_sec"), f"{dd.get('sec', 0):+.1f}pt", f"{sh.get('sec', 0) * 100:.0f}%")
    c3.metric(tr(lang, "metric_spec"), f"{dd.get('specific', 0):+.1f}pt", f"{sh.get('specific', 0) * 100:.0f}%")
else:
    # β 추정 데이터 부족으로 분해가 계산되지 않을 때 — 0pt 인 것처럼 보이지 않게 '—'
    c1.metric(tr(lang, "metric_mkt"), "—")
    c2.metric(tr(lang, "metric_sec"), "—")
    c3.metric(tr(lang, "metric_spec"), "—")
icon, disc_key = DISC_STYLE_KEY.get(a.disclosure_state, ("⚪", "disc_pending"))
c4.markdown(f"**{tr(lang, 'metric_disc')}**<br>{icon} {tr(lang, disc_key)}", unsafe_allow_html=True)
with st.expander(tr(lang, "disc_expander"), expanded=False):
    note = a.disclosure_note_ja if (lang == "ja" and a.disclosure_note_ja) else a.disclosure_note
    st.markdown(f"**{core.disclosure_label(a.disclosure_state, lang)}** — {note}")
    st.caption(tr(lang, "disc_expander_caption"))

if not a.decomp:
    st.warning(tr(lang, "beta_unavailable"))
elif not a.decomp.get("reliable", True):
    st.warning(tr(lang, "beta_warn"))
if a.abstain and a.abstain.get("kind") == "market_explains":
    ab_text = (a.abstain.get("text_ja") or a.abstain["text"]) if lang == "ja" else a.abstain["text"]
    st.info(f"🧭 {ab_text}")

# ---------------------------------------------------------------- 기간의 흐름 (최대 변동일 전후 차트×근거)
flow = core.period_flow(a, lang=lang)
if flow.get("sections"):
    st.divider()
    st.markdown(tr(lang, "flow_section"))
    st.caption(tr(lang, "flow_caption"))
    # 왼쪽: 흐름 본문(차트 사실 + 근거 ID, URL 없음) / 오른쪽: 통합 근거 레일(수집 근거 + 참고 URL)
    flow_col, url_col = st.columns([1.8, 1.0], gap="medium")
    with flow_col:
        with st.container(border=True):
            st.markdown(f"**{flow['summary']}**")
            for sec in flow["sections"]:
                st.markdown(f"**{sec['heading']}**")
                for line in sec["lines"]:
                    st.markdown(line)
    with url_col:
        # 오른쪽 고정 높이 스크롤 박스 — 종전의 「근거 레일」과 「참고 URL · 근거 링크」를 하나로 통합한다.
        # 이 기간에 수집된 모든 근거(a.items)를 유형·수집 경로 배지와 원문 링크로 보여 주고,
        # 흐름이 참조한 links 중 a.items 에 없는 id 가 있으면 뒤에 덧붙여 빠짐없이 보여 준다.
        with st.container(height=380, border=True):
            st.markdown(tr(lang, "rail_title", n=len(a.items)))
            st.caption(tr(lang, "rail_caption"))
            if news_notice:
                st.caption(news_notice)
            _evs = list(a.items)
            _seen = {e["id"] for e in _evs}
            for lk in (flow.get("links") or []):
                if lk["id"] not in _seen:
                    _evs.append(lk)
                    _seen.add(lk["id"])
            if not _evs:
                st.caption(tr(lang, "rail_empty"))
            for e in _evs:
                _badge = TYPE_BADGE[lang].get(e.get("type"), e.get("type_label") or e.get("type") or "")
                _origin = ORIGIN_LABEL[lang].get(e.get("origin"), "")
                st.markdown(f"<span style='font-size:0.76rem;color:gray'>{_badge}"
                            + (f" · {_origin}" if _origin else "")
                            + "</span>", unsafe_allow_html=True)
                e_title = core.ev_field(e, "title", lang)
                if (e.get("url") or "").startswith("http"):
                    st.markdown(f"- [{e['id']} · {e['date']} · {e_title}]({e['url']})")
                else:
                    st.caption(f"- {e['id']} · {e['date']} · {e_title} {tr(lang, 'no_link')}",
                               help=tr(lang, "no_link_help"))
    if flow.get("timeline"):
        with st.expander(tr(lang, "flow_timeline"), expanded=False):
            phase_key = {"before": "phase_before", "on": "phase_on", "after": "phase_after"}
            rows = []
            for row in flow["timeline"]:
                rows.append({
                    tr(lang, "flow_col_date"): row["date"],
                    tr(lang, "flow_col_phase"): tr(lang, phase_key.get(row["phase"], "phase_before")),
                    tr(lang, "flow_col_close"): row["close"],
                    tr(lang, "flow_col_ret"): row["ret"],
                    tr(lang, "flow_col_vol"): row["vol_ratio"],
                    tr(lang, "flow_col_gap"): row["gap"],
                    tr(lang, "flow_col_ev"): ", ".join(row["evidence_ids"]) or "—",
                })
            st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)

# 근거 사실 스트립 — 라벨 3종 중 '근거 사실'을 LLM 없이도 항상 보이게 한다
facts = core.fact_cards(a, lang=lang)
if facts:
    with st.container(border=True):
        st.markdown(tr(lang, "facts_title"))
        for f in facts:
            st.markdown(f"- {f['text']}　<span style='color:gray;font-size:0.78rem'>{', '.join(f['ids'])}</span>",
                        unsafe_allow_html=True)

with st.expander(tr(lang, "evidence_all", n=len(a.items)), expanded=False):
    if news_notice:
        st.caption(news_notice)
    for e in a.items:
        st.markdown(f"{TYPE_BADGE[lang][e['type']]} **{e['id']}** · {e['date']} · "
                    f"{core.ev_field(e, 'publisher', lang) or '—'} · _{ORIGIN_LABEL[lang].get(e.get('origin'), '')}_")
        e_title = core.ev_field(e, "title", lang)
        if e.get("url"):
            st.markdown(f"　[{e_title}]({e['url']})")
        else:
            st.caption(f"　{e_title}　{tr(lang, 'no_link_calc')}",
                       help=tr(lang, "no_link_help"))
        st.caption(f"　　{core.ev_field(e, 'snippet', lang)[:320]}")

# ---------------------------------------------------------------- 판정 카드
st.divider()
st.markdown(tr(lang, "section_causes"))

if res.get("abstain_reason"):
    st.warning(tr(lang, "abstain_warn", reason=res["abstain_reason"]))

cols = st.columns(3)
for col, tier in zip(cols, ("high", "mid", "low")):
    with col:
        st.markdown(f"**{TIER_BADGE[tier]}** · {tr(lang, f'tier_desc_{tier}')}")
        items = res["answer"][tier]
        if not items:
            st.caption(tr(lang, "no_evidence_tier"))
        for card in items:
            with st.container(border=True):
                lab_badge = f"{LABEL_ICON.get(card['label'], '')} {core.label_label(card['label'], lang)}".strip()
                st.markdown(
                    f"<span style='font-size:0.8rem'>{TIER_BADGE[card['tier']]}　"
                    f"{TYPE_BADGE[lang][card['type']]}　{lab_badge}</span>",
                    unsafe_allow_html=True)
                st.markdown(card["claim"])
                if card.get("link_reason"):
                    st.markdown(f"> {tr(lang, 'link_reason_label')}  \n> {card['link_reason']}")
                if card.get("caveat"):
                    st.caption(f"⚠ {card['caveat']}")
                for eid in card["evidence_ids"]:
                    e = by.get(eid)
                    if not e:
                        continue
                    txt = (f"{eid} · {e['date']} · {core.type_label(e['type'], lang)} · "
                           f"{core.ev_field(e, 'publisher', lang)} — {core.ev_field(e, 'title', lang)}")
                    if e.get("url"):
                        st.markdown(f"- [{txt}]({e['url']})")
                    else:
                        st.caption(f"- {txt} {tr(lang, 'no_link')}",
                                   help=tr(lang, "no_link_help"))
                if card["rule_tier"] != card["llm_tier"]:
                    st.caption(tr(lang, "rule_cap", a=core.TIER_LABEL[card["llm_tier"]],
                                  b=core.TIER_LABEL[card["tier"]]))
                for w in card.get("warnings") or []:
                    st.caption(tr(lang, "verify_warn", w=w))

hyps = res["answer"].get("unverified_hypotheses") or []
if hyps:
    st.markdown(tr(lang, "unverified_title"))
    for h in hyps:
        st.markdown(f"- {h}")

# ---------------------------------------------------------------- 검증 패널
st.divider()
v1, v2, v3, v4 = st.columns(4)
v1.metric(tr(lang, "metric_collected"), tr(lang, "count_unit", n=res["n_evidence"]))
v2.metric(tr(lang, "metric_cited"), tr(lang, "count_unit", n=res["n_cited"]))
v3.metric(tr(lang, "metric_rejected"), tr(lang, "count_unit", n=res["n_rejected"]),
          tr(lang, "delta_pass") if res["ok"] else tr(lang, "delta_reject"))
v4.metric(tr(lang, "metric_warnings"), tr(lang, "count_unit", n=res["n_warnings"]))
st.caption(tr(lang, "label_counts",
              fact=res["label_counts"][core.LABEL_FACT],
              interp=res["label_counts"][core.LABEL_INTERP],
              hyp=res["label_counts"][core.LABEL_HYP]))

with st.expander(tr(lang, "verify_detail"), expanded=False):
    if res["rejected"]:
        st.error(tr(lang, "reject_err"))
        st.json(res["rejected"])
    else:
        st.success(tr(lang, "verify_ok"))
    if res["warnings"]:
        st.markdown(f"**{tr(lang, 'warnings_head')}**")
        for w in res["warnings"]:
            st.markdown(f"- {w}")
    st.markdown(tr(lang, "manifest_title"))
    st.json(res["manifest"])

with st.expander(tr(lang, "searchlog_expander", n=len(a.logs)), expanded=False):
    st.caption(tr(lang, "searchlog_caption"))
    if news_notice:
        st.caption(news_notice)
    log_rows = []
    for l in a.logs:
        d = l.dict()
        log_rows.append({
            tr(lang, "log_col_source"): core.localize_source(d["source"], lang),
            tr(lang, "log_col_query"): ((d.get("query_ja") or d["query"]) if lang == "ja" else d["query"]),
            tr(lang, "log_col_status"): core.localize_status(d["status"], lang),
            tr(lang, "log_col_n"): d["n"],
            tr(lang, "log_col_note"): ((d.get("note_ja") or d["note"]) if lang == "ja" else d["note"]),
            tr(lang, "log_col_at"): d["at"],
        })
    st.dataframe(pd.DataFrame(log_rows), width="stretch", hide_index=True)

# ---------------------------------------------------------------- 가설 대조
st.divider()
st.markdown(tr(lang, "hypo_section"))
st.caption(tr(lang, "hypo_caption"))
hypo = st.text_area(tr(lang, "hypo_input"), key="hypo_text", height=80,
                    placeholder=tr(lang, "hypo_placeholder"))
if st.button(tr(lang, "hypo_button"), type="primary", disabled=not hypo.strip()):
    SS["hypo_result"] = core.check_hypothesis(hypo, a, lang=lang)
    SS["hypo_key"] = (a.ticker, a.start, a.end, lang)

hr = current_hypothesis_result(a, lang)
if hr:
    vic = core.VERDICT_EMOJI.get(hr["verdict"], "⚪")
    vlabel = hr.get("verdict_label") or core.verdict_label(hr["verdict"], lang)
    st.markdown(tr(lang, "verdict_line", vic=vic, verdict=vlabel, explain=hr["explain"]))
    if hr["categories"]:
        st.caption(tr(lang, "hypo_topics",
                      cats=", ".join(core.category_label(c, lang) for c in hr["categories"])))
    hc1, hc2 = st.columns(2)
    with hc1:
        st.markdown(tr(lang, "support_head"))
        if not hr["support_items"]:
            st.caption(tr(lang, "none"))
        for it in hr["support_items"]:
            st.markdown(f"- [{it['id']} · {it['date']} · {it['title']}]({it['url']})"
                        if it["url"] else f"- {it['id']} · {it['date']} · {it['title']}")
    with hc2:
        st.markdown(tr(lang, "counter_head"))
        if not hr["counter_items"]:
            st.caption(tr(lang, "none"))
        for it in hr["counter_items"]:
            st.markdown(f"- {it['id']} · {it['date']} · {it['title']}")
    for f in hr["facts"]:
        st.caption(f"· {f}")

# ---------------------------------------------------------------- 설계·한계
st.divider()
with st.expander(tr(lang, "doc_title"), expanded=False):
    st.markdown(DOC_TEXT[lang])

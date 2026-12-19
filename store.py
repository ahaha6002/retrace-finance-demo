"""케이스북 — 로컬 SQLite 저장소. 1케이스 = 1행, JSON 내보내기 지원.

사용자 데이터를 밖으로 보내지 않는다(로컬 파일 하나). 지우고 싶으면 파일을 지우면 끝.
"""
from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE = Path(__file__).parent
KST = timezone(timedelta(hours=9))

SCHEMA = """
CREATE TABLE IF NOT EXISTS cases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker TEXT, company TEXT, start TEXT, end TEXT, focus_day TEXT,
    stats_json TEXT, decomp_json TEXT, answer_json TEXT, evidence_json TEXT,
    hypothesis TEXT, hypothesis_json TEXT, verdict TEXT,
    tags TEXT, notes TEXT, manifest_json TEXT, created_at TEXT
);
CREATE TABLE IF NOT EXISTS case_evidence (
    case_id INTEGER, eid TEXT, date TEXT, type TEXT, publisher TEXT,
    title TEXT, snippet TEXT, url TEXT, origin TEXT
);
"""


def db_path() -> Path:
    return Path(os.environ.get("RETRACE_DB", BASE / "casebook.sqlite3"))


def connect() -> sqlite3.Connection:
    con = sqlite3.connect(db_path())
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    return con


def save_case(c: dict) -> int:
    """c: ticker, company, start, end, focus_day, stats, decomp, answer, evidence,
    hypothesis, hypothesis_result, tags(list|str), notes, manifest"""
    tags = c.get("tags") or []
    if isinstance(tags, (list, tuple)):
        tags = ",".join(str(t).strip() for t in tags if str(t).strip())
    con = connect()
    try:
        cur = con.execute(
            """INSERT INTO cases (ticker, company, start, end, focus_day, stats_json,
                   decomp_json, answer_json, evidence_json, hypothesis, hypothesis_json,
                   verdict, tags, notes, manifest_json, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                c.get("ticker"), c.get("company"), c.get("start"), c.get("end"),
                c.get("focus_day"),
                json.dumps(c.get("stats") or {}, ensure_ascii=False, default=list),
                json.dumps(c.get("decomp") or {}, ensure_ascii=False, default=list),
                json.dumps(c.get("answer") or {}, ensure_ascii=False, default=list),
                json.dumps(c.get("evidence") or [], ensure_ascii=False, default=list),
                c.get("hypothesis") or "",
                json.dumps(c.get("hypothesis_result") or {}, ensure_ascii=False, default=list),
                c.get("verdict") or "",
                tags, c.get("notes") or "",
                json.dumps(c.get("manifest") or {}, ensure_ascii=False, default=list),
                datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S"),
            ),
        )
        cid = int(cur.lastrowid)
        for e in c.get("evidence") or []:
            con.execute(
                """INSERT INTO case_evidence (case_id, eid, date, type, publisher,
                       title, snippet, url, origin) VALUES (?,?,?,?,?,?,?,?,?)""",
                (cid, e.get("id"), e.get("date"), e.get("type"), e.get("publisher"),
                 e.get("title"), e.get("snippet"), e.get("url"), e.get("origin", "")),
            )
        con.commit()
        return cid
    finally:
        con.close()


def list_cases() -> list[dict]:
    con = connect()
    try:
        rows = con.execute(
            """SELECT id, ticker, company, start, end, focus_day, verdict, tags,
                      created_at FROM cases ORDER BY id DESC"""
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        con.close()


def get_case(cid: int) -> dict | None:
    con = connect()
    try:
        row = con.execute("SELECT * FROM cases WHERE id=?", (cid,)).fetchone()
        if not row:
            return None
        d = dict(row)
        for k in ("stats_json", "decomp_json", "answer_json", "evidence_json",
                  "hypothesis_json", "manifest_json"):
            try:
                d[k.replace("_json", "")] = json.loads(d[k]) if d[k] else {}
            except Exception:
                d[k.replace("_json", "")] = {}
        d["tags"] = [t for t in (d.get("tags") or "").split(",") if t]
        return d
    finally:
        con.close()


def export_case(cid: int) -> str:
    c = get_case(cid)
    if not c:
        return "{}"
    keep = ("id", "ticker", "company", "start", "end", "focus_day", "stats", "decomp",
            "answer", "evidence", "hypothesis", "hypothesis_result", "verdict", "tags",
            "notes", "manifest", "created_at")
    return json.dumps({k: c.get(k) for k in keep}, ensure_ascii=False, indent=2, default=list)


def delete_case(cid: int) -> None:
    con = connect()
    try:
        con.execute("DELETE FROM case_evidence WHERE case_id=?", (cid,))
        con.execute("DELETE FROM cases WHERE id=?", (cid,))
        con.commit()
    finally:
        con.close()


def saved_evidence_ids(cid: int) -> dict[str, dict]:
    con = connect()
    try:
        rows = con.execute("SELECT * FROM case_evidence WHERE case_id=?", (cid,)).fetchall()
        return {r["eid"]: dict(r) for r in rows}
    finally:
        con.close()


def diff_evidence(cid: int, current: list[dict]) -> dict:
    """저장 시점에 없던 근거(나중에 색인된 GDELT·정정 공시 등)를 찾아낸다."""
    old = saved_evidence_ids(cid)
    new_ids = []
    for e in current:
        if e["id"] not in old:
            new_ids.append(e)
    gone = [v for k, v in old.items() if k not in {e["id"] for e in current}]
    return {"new": new_ids, "gone": gone}

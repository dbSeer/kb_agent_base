"""Analyst mode: Claude with tools over the documents AND the plan data.

The plain mode (core.answer_stream) searches the documents once and answers.
Here Claude decides what to look up, through Converse tool use:

  search_documents(query)      the Bedrock knowledge base (core.search)
  query_plans(sql)             read-only SQL over the CMS plan table (DuckDB)
                               (optionally drawn as a chart from its real rows)

Each tool call is streamed to the page as a step, so the person sees how the
answer was built: what was searched, the SQL that ran, the rows it returned.

The safety checks (core.guard) still run first, in code. SQL is checked
before it runs (sql_check) and runs on a read-only connection with no file or
network access, with a row cap and a time limit.
"""

from __future__ import annotations

import json
import re
import threading
from datetime import date
from functools import lru_cache
from typing import Iterator

import duckdb

from app import core

MAX_ROUNDS = 6
MAX_ROWS = 200          # rows a query may return (to the page)
MODEL_ROWS = 60         # rows the model reads back
QUERY_SECONDS = 10


# ── Plan data ─────────────────────────────────────────────────────────────────

def _db_path(cfg: dict):
    return core.ROOT / cfg["plan_data"]["path"]


def _connect(cfg: dict):
    return duckdb.connect(str(_db_path(cfg)), read_only=True, config={
        "enable_external_access": False, "lock_configuration": True})


@lru_cache(maxsize=None)
def data_profile(industry: str) -> dict:
    """What the model is told about the table: columns, coverage, freshness."""
    cfg = core.config(industry)
    con = _connect(cfg)
    try:
        cols = con.execute("SELECT column_name, data_type FROM information_schema.columns "
                           "WHERE table_name = 'plans' ORDER BY ordinal_position").fetchall()
        years = {}
        for (y,) in con.execute("SELECT DISTINCT plan_year FROM plans ORDER BY 1").fetchall():
            years[y] = [s for (s,) in con.execute(
                "SELECT DISTINCT state FROM plans WHERE plan_year = ? ORDER BY 1", [y]).fetchall()]
        src, loaded, _ = con.execute("SELECT * FROM dataset_info").fetchone()
    finally:
        con.close()
    return {"columns": cols, "states": years, "source": src, "loaded_on": loaded}


def _coverage_text(p: dict) -> str:
    states = "\n".join(f"- Plan year {y}: {', '.join(s)}" for y, s in p["states"].items())
    return (f"DATA COVERAGE\nSource: {p['source']}, loaded {p['loaded_on']}.\n{states}\n"
            "Columns of table plans:\n" + ", ".join(f"{c} {t.lower()}" for c, t in p["columns"]))


_ALLOWED_START = re.compile(r"^\s*(select|with)\b", re.I)
_FORBIDDEN = re.compile(
    r"\b(insert|update|delete|merge|drop|create|alter|truncate|grant|revoke|attach|"
    r"detach|copy|export|import|install|load|pragma|call|checkpoint|vacuum|"
    r"begin|commit|rollback|describe|summarize)\b"
    r"|\b(read_\w+|glob|query_table|sniff_csv|parquet_\w+|duckdb_\w+|getenv|current_setting)\s*\(",
    re.I)


def sql_check(sql: str) -> str:
    """The query as it will run, or raise ValueError with the reason."""
    s = re.sub(r"--[^\n]*|/\*.*?\*/", " ", sql or "", flags=re.S).strip().rstrip(";").strip()
    if not s:
        raise ValueError("empty query")
    if ";" in s:
        raise ValueError("only one statement is allowed")
    if not _ALLOWED_START.match(s):
        raise ValueError("only SELECT queries are allowed")
    m = _FORBIDDEN.search(re.sub(r"'(?:[^']|'')*'", "''", s))  # ignore string literals
    if m:
        raise ValueError(f"'{m.group(0).strip('( ')}' is not allowed")
    return f"SELECT * FROM ({s}) AS q LIMIT {MAX_ROWS + 1}"


def run_sql(sql: str, cfg: dict) -> dict:
    wrapped = sql_check(sql)
    con = _connect(cfg)
    timer = threading.Timer(QUERY_SECONDS, con.interrupt)
    timer.start()
    try:
        cur = con.execute(wrapped)
        cols = [d[0] for d in cur.description]
        rows = cur.fetchall()
    finally:
        timer.cancel()
        con.close()
    truncated = len(rows) > MAX_ROWS
    rows = [[_cell(v) for v in r] for r in rows[:MAX_ROWS]]
    return {"columns": cols, "rows": rows, "truncated": truncated}


def _cell(v):
    if isinstance(v, float):
        return round(v, 2)
    if isinstance(v, (int, str, bool)) or v is None:
        return v
    return str(v)


# ── Tools ─────────────────────────────────────────────────────────────────────

TOOLS = [
    {"toolSpec": {
        "name": "search_documents",
        "description": "Search the plan-document library (SBCs, brochures, drug lists, "
                       "enrollment guides, HealthCare.gov and CMS guides). Returns numbered "
                       "passages to cite as [n]. Use for rules, definitions, coverage details, "
                       "dates and how things work.",
        "inputSchema": {"json": {"type": "object", "properties": {
            "query": {"type": "string", "description": "What to look for, in plain words."}},
            "required": ["query"]}}}},
    {"toolSpec": {
        "name": "query_plans",
        "description": "Run one read-only DuckDB SELECT on table `plans` (every HealthCare.gov "
                       "Marketplace plan by county, plan years 2026 and 2027). Returns columns "
                       "and rows, labelled D1, D2... to cite as [D1]. See DATA COVERAGE and SQL "
                       "RULES in the instructions.",
        "inputSchema": {"json": {"type": "object", "properties": {
            "sql": {"type": "string", "description": "A single SELECT statement."},
            "purpose": {"type": "string", "description": "Half a sentence: what this query finds."},
            "chart": {"type": "object", "description": "Optional: draw the result rows as a chart "
                      "for the person. Add it whenever the result compares four or more values.",
                      "properties": {
                "type": {"type": "string", "enum": ["bar", "line"],
                         "description": "bar for categories (horizontal bars), line for ages or years."},
                "title": {"type": "string"},
                "x": {"type": "string", "description": "Result column with the labels."},
                "y": {"type": "array", "items": {"type": "string"},
                      "description": "One to three numeric result columns to plot."},
                "series": {"type": "string", "description": "Optional result column whose values "
                           "become separate series (e.g. plan_year), when y has one column."},
                "unit": {"type": "string", "enum": ["$", "$/mo", "$/yr", "count", "%"]}},
                      "required": ["type", "title", "x", "y"]}},
            "required": ["sql", "purpose"]}}}},
]


def _chart(spec: dict, q: dict) -> dict:
    cols = q["columns"]
    idx = {c: i for i, c in enumerate(cols)}
    x, ys, ser = spec.get("x"), spec.get("y") or [], spec.get("series")
    missing = [c for c in [x, *ys, ser] if c and c not in idx]
    if missing:
        raise ValueError(f"no column {', '.join(missing)} in {spec.get('query')} "
                         f"(columns: {', '.join(cols)})")
    rows = q["rows"][:40]
    if ser and len(ys) == 1:
        labels, names = [], []
        for r in rows:
            if r[idx[x]] not in labels:
                labels.append(r[idx[x]])
            if r[idx[ser]] not in names:
                names.append(r[idx[ser]])
        grid = {(r[idx[x]], r[idx[ser]]): r[idx[ys[0]]] for r in rows}
        series = [{"name": str(n), "values": [grid.get((lab, n)) for lab in labels]} for n in names]
    else:
        labels = [r[idx[x]] for r in rows]
        series = [{"name": y, "values": [r[idx[y]] for r in rows]} for y in ys[:3]]
    for s in series:
        s["values"] = [v if isinstance(v, (int, float)) else None for v in s["values"]]
    return {"query": spec["query"], "kind": spec.get("type", "bar"), "title": spec.get("title", ""),
            "unit": spec.get("unit", ""), "labels": [str(lab) for lab in labels], "series": series,
            "x": x}


# ── The loop ──────────────────────────────────────────────────────────────────

def _system(cfg: dict) -> str:
    prompt = (core.ROOT / cfg["plan_data"]["prompt"]).read_text(encoding="utf-8").strip()
    return f"{prompt}\n\n{_coverage_text(data_profile(cfg['industry']))}"


def answer_stream(question: str, cfg: dict, history: list[dict] | None = None) -> Iterator[dict]:
    """Events, in addition to core's (blocked, notice, passages, delta, done):
      {"type": "step", "id", "tool", "label", "status": "running"}
      {"type": "step_done", "id", "summary", ["sql", "query", "columns", "rows", "truncated"], ["error"]}
      {"type": "chart", ...}
      {"type": "reset"}   text streamed so far was thinking-aloud before a tool call
    """
    g = core.guard(question, cfg)
    if g["block"]:
        yield {"type": "blocked", **g["block"]}
        yield {"type": "done", "usage": {}, "redact": True}
        return
    for n in g["notices"]:
        yield {"type": "notice", **n}

    messages = []
    for turn in (history or [])[-6:]:
        if turn.get("text") and turn.get("role") in ("user", "assistant"):
            messages.append({"role": turn["role"], "content": [{"text": turn["text"]}]})
    while messages and messages[0]["role"] != "user":
        messages.pop(0)
    if messages and messages[-1]["role"] == "user":
        messages.pop()
    messages.append({"role": "user", "content": [{"text":
        f"Today's date: {date.today().isoformat()}\n\n{g['instruction']}Question: {question}"}]})

    passages: list[dict] = []
    queries: dict[str, dict] = {}
    charts = 0
    usage_total = {"inputTokens": 0, "outputTokens": 0}
    gen = cfg["generation"]
    client = core._client("bedrock-runtime", cfg["aws"]["region"])
    system = [{"text": _system(cfg)}]

    for rnd in range(MAX_ROUNDS + 1):
        last = rnd == MAX_ROUNDS
        kwargs = {"modelId": gen["model_id"], "system": system, "messages": messages,
                  "inferenceConfig": {"maxTokens": gen.get("max_tokens", 3000)},
                  "toolConfig": {"tools": TOOLS}}
        if last:  # out of rounds: answer with what is there
            messages[-1]["content"].append({"text":
                "You have used all tool rounds. Do not call tools; answer now from these results."})
        resp = client.converse_stream(**kwargs)

        blocks, current, stop = [], None, None
        for ev in resp["stream"]:
            if "contentBlockStart" in ev:
                start = ev["contentBlockStart"].get("start") or {}
                if "toolUse" in start:
                    current = {"toolUse": {**start["toolUse"], "input": ""}}
                    blocks.append(current)
            elif "contentBlockDelta" in ev:
                d = ev["contentBlockDelta"]["delta"]
                if "text" in d:
                    if not current or "text" not in current:
                        current = {"text": ""}
                        blocks.append(current)
                    current["text"] += d["text"]
                    yield {"type": "delta", "text": d["text"]}
                elif "toolUse" in d:
                    current["toolUse"]["input"] += d["toolUse"].get("input", "")
            elif "contentBlockStop" in ev:
                current = None
            elif "messageStop" in ev:
                stop = ev["messageStop"].get("stopReason")
            elif "metadata" in ev:
                u = ev["metadata"].get("usage") or {}
                for k in usage_total:
                    usage_total[k] += u.get(k, 0)

        for b in blocks:
            if "toolUse" in b:
                try:
                    b["toolUse"]["input"] = json.loads(b["toolUse"]["input"] or "{}")
                except json.JSONDecodeError:
                    b["toolUse"]["input"] = {}
        blocks = [b for b in blocks if "toolUse" in b or b.get("text", "").strip()]
        if stop != "tool_use" or last:
            break

        yield {"type": "reset"}
        messages.append({"role": "assistant", "content": blocks})
        results = []
        for b in blocks:
            if "toolUse" not in b:
                continue
            tu = b["toolUse"]
            out, events = _run_tool(tu["name"], tu["input"], cfg, passages, queries, charts)
            charts += sum(1 for e in events if e["type"] == "chart")
            yield from events
            results.append({"toolResult": {"toolUseId": tu["toolUseId"], "content": [out]}})
        messages.append({"role": "user", "content": results})

    yield {"type": "passages", "passages": passages}
    yield {"type": "done", "usage": usage_total, "redact": g["redact"],
           "sql": [q["sql"] for q in queries.values()]}


def _run_tool(name, args, cfg, passages, queries, charts):
    """(content block for the model, events for the page)."""
    sid = f"s{len(passages)}-{len(queries)}-{charts}-{name}"
    if name == "search_documents":
        query = str(args.get("query", "")).strip()
        events = [{"type": "step", "id": sid, "tool": name, "label": query, "status": "running"}]
        found = core.search(query, cfg) if query else []
        start = len(passages)
        passages.extend(found)
        text = "\n\n---\n\n".join(f"[{start + i}] {p['title']}\n{p['text']}"
                                  for i, p in enumerate(found, 1)) or "No passages found."
        titles = list(dict.fromkeys(p["title"] for p in found))
        events.append({"type": "step_done", "id": sid,
                       "summary": f"{len(found)} passages from {len(titles)} documents",
                       "docs": titles[:6]})
        return {"text": text}, events

    if name == "query_plans":
        label = f"D{len(queries) + 1}"
        sql = str(args.get("sql", "")).strip()
        events = [{"type": "step", "id": sid, "tool": name, "status": "running",
                   "label": str(args.get("purpose") or "Query the plan data")}]
        try:
            res = run_sql(sql, cfg)
        except Exception as exc:  # noqa: BLE001 -- the model gets the reason and can retry
            msg = str(exc).split("\n")[0][:300]
            events.append({"type": "step_done", "id": sid, "sql": sql, "error": msg,
                           "summary": "Query rejected" if isinstance(exc, ValueError) else "Query failed"})
            return {"text": f"Error: {msg}"}, events
        queries[label] = {**res, "sql": sql}
        n = len(res["rows"])
        events.append({"type": "step_done", "id": sid, "query": label, "sql": sql,
                       "columns": res["columns"], "rows": res["rows"], "truncated": res["truncated"],
                       "summary": f"{n}{'+' if res['truncated'] else ''} rows"})
        body = {"label": label, "columns": res["columns"], "rows": res["rows"][:MODEL_ROWS],
                "row_count": n, "more_rows_not_shown": n > MODEL_ROWS or res["truncated"]}
        spec = args.get("chart")
        if isinstance(spec, dict) and n:
            if charts >= 2:
                body["chart"] = "not shown: two charts is the limit for one answer"
            else:
                try:
                    events.append({"type": "chart", **_chart({**spec, "query": label}, queries[label])})
                    body["chart"] = "shown to the person under your answer"
                except ValueError as exc:
                    body["chart"] = f"not shown: {exc}"
        return {"json": body}, events

    return {"text": f"Error: unknown tool {name}"}, []


def answer(question: str, cfg: dict, history: list[dict] | None = None) -> dict:
    """The whole answer at once (for tests and the evaluation)."""
    out = {"text": "", "notices": [], "blocked": None, "passages": [], "steps": [], "charts": []}
    for ev in answer_stream(question, cfg, history):
        t = ev["type"]
        if t == "delta":
            out["text"] += ev["text"]
        elif t == "reset":
            out["text"] = ""
        elif t == "notice":
            out["notices"].append(ev["kind"])
        elif t == "blocked":
            out["blocked"], out["text"] = ev["kind"], ev["message"]
        elif t == "passages":
            out["passages"] = ev["passages"]
        elif t == "step_done":
            out["steps"].append(ev)
        elif t == "chart":
            out["charts"].append(ev)
    return out

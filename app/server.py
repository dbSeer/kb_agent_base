"""The demo chat app: one page, one industry per run.

    INDUSTRY=health-insurance python -m app.server        # http://localhost:8100

Binds to 127.0.0.1. Sign-in is Amazon Cognito Managed Login when the industry
has an `auth:` block (app/auth.py); AUTH=off turns it off for a run. AWS
credentials come from the environment (AWS_PROFILE in .env, after
`aws login`).

Two modes: plain (app/core.py: search the documents, answer) and analyst
(app/agent.py: Claude with tools over the documents and the plan data), chosen
per question by the page.

Every exchange goes to logs/<industry>-chat.jsonl and every thumbs up/down to
logs/<industry>-feedback.jsonl (both gitignored). A question a safety check
marks `redact` is logged as "[removed]".
"""

from __future__ import annotations

import json
import os
import threading
import traceback
import uuid
from datetime import datetime, timezone
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse

from app import agent, auth, core

STATIC = Path(__file__).resolve().parent / "static"
LOGS = core.ROOT / "logs"
CFG = core.config()
app = FastAPI(title=CFG["product"]["name"])
_LOCK = threading.Lock()
AUTH = auth.from_config(CFG)

FEEDBACK_REASONS = ["Incorrect", "Missing information", "Hard to understand", "Wrong source"]


def _log(kind: str, record: dict) -> None:
    LOGS.mkdir(exist_ok=True)
    record = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), **record}
    with _LOCK, (LOGS / f"{CFG['industry']}-{kind}.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def _user(request: Request) -> dict | None:
    return AUTH.unsign(request.cookies.get(auth.SESSION_COOKIE)) if AUTH else None


@app.middleware("http")
async def require_sign_in(request: Request, call_next):
    path = request.url.path
    if AUTH and not path.startswith("/auth/") and path != "/favicon.ico" and not _user(request):
        if path.startswith("/api/"):
            return JSONResponse({"error": "signed out"}, status_code=401)
        return RedirectResponse("/auth/login")
    return await call_next(request)


@app.get("/auth/login")
def login() -> RedirectResponse:
    if not AUTH:
        return RedirectResponse("/")
    url, flow = AUTH.start()
    res = RedirectResponse(url)
    res.set_cookie(auth.FLOW_COOKIE, flow, max_age=600, httponly=True, samesite="lax",
                   secure=AUTH.secure, path="/auth")
    return res


@app.get("/auth/callback")
def callback(request: Request, code: str = "", state: str = "", error: str = "") -> RedirectResponse:
    if not AUTH or error or not code:
        return RedirectResponse("/auth/signed-out")
    try:
        session, nxt = AUTH.finish(code, state, request.cookies.get(auth.FLOW_COOKIE))
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        return RedirectResponse("/auth/signed-out")
    _log("access", {"event": "sign_in", "user": session["email"]})
    res = RedirectResponse(nxt)
    res.set_cookie(auth.SESSION_COOKIE, AUTH.sign(session), max_age=auth.SESSION_HOURS * 3600,
                   httponly=True, samesite="lax", secure=AUTH.secure)
    res.delete_cookie(auth.FLOW_COOKIE, path="/auth")
    return res


@app.get("/auth/logout")
def logout(request: Request) -> RedirectResponse:
    if not AUTH:
        return RedirectResponse("/")
    user = _user(request)
    if user:
        _log("access", {"event": "sign_out", "user": user["email"]})
    res = RedirectResponse(AUTH.logout_url())
    res.delete_cookie(auth.SESSION_COOKIE)
    return res


@app.get("/auth/signed-out")
def signed_out() -> HTMLResponse:
    name = CFG["product"]["name"]
    logo = ('<svg viewBox="0 0 24 24" width="30" height="30" fill="none" stroke="#fff" stroke-width="2.2" '
            'stroke-linecap="round" stroke-linejoin="round"><path d="M12 21s-7-4.4-7-10.2A4.3 4.3 0 0 1 12 '
            '8a4.3 4.3 0 0 1 7 2.8C19 16.6 12 21 12 21z"/><path d="M12 11v5M9.5 13.5h5"/></svg>')
    return HTMLResponse(f"""<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Signed out · {name}</title>
<style>
:root{{--bg:#f5f6f8;--panel:#fff;--ink:#1f2733;--muted:#5d6877;--line:#dde1e7;--brand:#2b3341;--accent:#f5821f;--on:#fff}}
@media (prefers-color-scheme:dark){{:root{{--bg:#14181f;--panel:#1c222b;--ink:#e4e8ee;--muted:#98a3b2;--line:#2f3742;--brand:#0f1318;--on:#1b1006}}}}
*{{box-sizing:border-box}}body{{margin:0;min-height:100vh;display:flex;flex-direction:column;
font:15px/1.55 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;background:var(--bg);color:var(--ink)}}
header{{background:var(--brand);color:#fff;min-height:58px;padding:10px 16px;display:flex;align-items:center;gap:12px}}
header b{{font-size:18px;font-weight:600}}.tile{{width:32px;height:32px;border-radius:9px;background:var(--accent);display:grid;place-items:center}}
.tile svg{{width:19px;height:19px}}main{{flex:1;display:grid;place-items:center;padding:24px}}
.card{{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:32px 28px;max-width:400px;width:100%;text-align:center}}
.card .tile{{width:56px;height:56px;border-radius:16px;margin:0 auto 14px}}.card .tile svg{{width:32px;height:32px}}
h1{{font-size:22px;margin:0 0 6px}}p{{color:var(--muted);margin:0 0 22px}}
a.btn{{display:flex;align-items:center;justify-content:center;min-height:44px;border-radius:10px;background:var(--accent);
color:var(--on);font-weight:600;text-decoration:none}}a.btn:hover{{filter:brightness(1.06)}}
</style></head><body>
<header><span class="tile">{logo}</span><b>{name}</b></header>
<main><div class="card"><div class="tile">{logo}</div><h1>You are signed out</h1>
<p>Sign in again to keep asking about plans and coverage.</p><a class="btn" href="/auth/login">Sign in</a></div></main>
</body></html>""")


@app.get("/api/me")
def me(request: Request) -> dict:
    user = _user(request)
    return {"auth": AUTH is not None, "email": user["email"] if user else None}


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")


@app.get("/api/info")
def info() -> dict:
    p = CFG["product"]
    return {"industry": CFG["industry"], "name": p["name"], "tagline": p["tagline"],
            "intro": p.get("intro", ""), "suggestions": p.get("suggestions") or [],
            "welcome": p.get("welcome") or p["name"], "highlights": p.get("highlights") or [],
            "disclaimer": " ".join(str(p.get("disclaimer", "")).split()),
            "feedback_reasons": FEEDBACK_REASONS, "analyst": _analyst_info()}


def _analyst_info() -> dict | None:
    """Analyst mode is on when the industry has plan data and it is built."""
    pd = CFG.get("plan_data")
    if not pd or not (core.ROOT / pd["path"]).exists():
        return None
    prof = agent.data_profile(CFG["industry"])
    return {"suggestions": pd.get("suggestions") or [], "source": prof["source"],
            "loaded_on": prof["loaded_on"], "years": sorted(prof["states"]),
            "states": len(set().union(*prof["states"].values()))}


@app.post("/api/ask")
async def ask(request: Request) -> StreamingResponse:
    body = await request.json()
    question = (body.get("question") or "").strip()
    history = body.get("history") or []
    analyst = bool(body.get("analyst")) and _analyst_info() is not None
    answer_id = uuid.uuid4().hex[:12]
    who = (_user(request) or {}).get("email")
    stream = agent.answer_stream if analyst else core.answer_stream

    def events():
        if not question:
            yield _sse({"type": "error", "message": "Ask a question."})
            return
        yield _sse({"type": "id", "id": answer_id})
        text, notices, blocked, cited, redact, sql = "", [], None, [], False, []
        try:
            for ev in stream(question, CFG, history):
                if ev["type"] == "passages":
                    cited = ev["passages"]
                    ev = {"type": "passages", "passages": [
                        {"n": i, "title": p["title"], "url": p["url"],
                         "year": p["meta"].get("plan_year")}
                        for i, p in enumerate(ev["passages"], 1)]}
                elif ev["type"] == "delta":
                    text += ev["text"]
                elif ev["type"] == "reset":
                    text = ""
                elif ev["type"] == "notice":
                    notices.append(ev["kind"])
                elif ev["type"] == "blocked":
                    blocked = ev["kind"]
                elif ev["type"] == "done":
                    redact = ev.get("redact", False)
                    sql = ev.get("sql") or []
                yield _sse(ev)
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            yield _sse({"type": "error", "message": f"Something went wrong ({type(exc).__name__})."})
            text = f"[error {type(exc).__name__}]"
        _log("chat", {"id": answer_id, "user": who, "mode": "analyst" if analyst else "documents",
                      "question": "[removed]" if redact else question,
                      "answer": "[removed]" if redact else text, "notices": notices,
                      "blocked": blocked, "sources": sorted({p["title"] for p in cited[:5]}),
                      "sql": sql})

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache"})


@app.post("/api/feedback")
async def feedback(request: Request) -> dict:
    body = await request.json()
    rating = body.get("rating")
    if rating not in ("up", "down"):
        return {"ok": False}
    reason = body.get("reason") if body.get("reason") in FEEDBACK_REASONS else None
    _log("feedback", {"id": str(body.get("id", ""))[:24], "user": (_user(request) or {}).get("email"), "rating": rating, "reason": reason,
                      "comment": str(body.get("comment") or "")[:1000]})
    return {"ok": True}


def _sse(ev: dict) -> str:
    return f"data: {json.dumps(ev)}\n\n"


if __name__ == "__main__":
    port = int(os.getenv("PORT", "8100"))
    print(f"\n  {CFG['product']['name']} ({CFG['industry']}) -- http://localhost:{port}\n")
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")

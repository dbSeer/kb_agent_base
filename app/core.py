"""Retrieval and grounded answering over a Bedrock Managed Knowledge Base.

Shared by the web app (app/server.py) and the evaluation (eval/). One industry
at a time, chosen by INDUSTRY (default health-insurance), configured in
industries/<industry>.yaml.

Managed knowledge bases accept only Retrieve (not RetrieveAndGenerate), with
managedSearchConfiguration (not vectorSearchConfiguration). So the answer is
built here: retrieve candidates -> rerank -> top passages -> Claude through
Converse, with the passages numbered for [n] citations.
"""

from __future__ import annotations

import os
import re
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Iterator

import boto3
import yaml

ROOT = Path(__file__).resolve().parent.parent


def load_env(path: Path = ROOT / ".env") -> None:
    """Read KEY=VALUE lines from .env (untracked) into the environment.
    Variables already set in the shell win. See .env.example."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key.strip().removeprefix("export ").strip(), value)


load_env()
_VAR = re.compile(r"\$\{([A-Z0-9_]+)(?::-([^}]*))?\}")


def _expand(text: str) -> str:
    """Replace ${VAR} and ${VAR:-default} with environment values, so account
    specific IDs live in .env and not in the committed YAML."""
    def repl(m: re.Match) -> str:
        value = os.getenv(m.group(1), m.group(2))
        if value is None:
            raise KeyError(f"{m.group(1)} is not set (add it to .env; see .env.example)")
        return value
    return _VAR.sub(repl, text)


@lru_cache(maxsize=None)
def config(industry: str | None = None) -> dict:
    name = industry or os.getenv("INDUSTRY", "health-insurance")
    raw = (ROOT / "industries" / f"{name}.yaml").read_text(encoding="utf-8")
    cfg = yaml.safe_load(_expand(raw))
    cfg["industry"] = name
    cfg["system_prompt"] = (ROOT / cfg["generation"]["prompt"]).read_text(encoding="utf-8").strip()
    return cfg


@lru_cache(maxsize=None)
def _client(service: str, region: str):
    return boto3.client(service, region_name=region)


# ── Passages ──────────────────────────────────────────────────────────────────

def _passage(hit: dict) -> dict:
    """A KB search hit, reduced to what the app shows and the model reads.
    Title and public link come from the document's .metadata.json sidecar;
    without one, fall back to the file name and the S3 address."""
    meta = hit.get("metadata") or {}
    loc = (hit.get("location") or {}).get("s3Location") or {}
    return {
        "text": (hit.get("content") or {}).get("text") or "",
        "title": meta.get("title") or meta.get("_document_title") or "Untitled document",
        "url": meta.get("source_url") or loc.get("uri") or meta.get("_source_uri"),
        "meta": {k: v for k, v in meta.items() if not k.startswith("_")},
        "score": hit.get("score"),
    }


def retrieve(question: str, cfg: dict, n: int | None = None) -> list[dict]:
    r = cfg["retrieval"]
    hits = _client("bedrock-agent-runtime", cfg["aws"]["region"]).retrieve(
        knowledgeBaseId=cfg["knowledge_base"]["id"],
        retrievalQuery={"text": question},
        retrievalConfiguration={"managedSearchConfiguration": {
            "numberOfResults": n or r["candidates"]}},
    )["retrievalResults"]
    return [_passage(h) for h in hits]


def rerank(question: str, passages: list[dict], cfg: dict) -> list[dict]:
    """Reorder by amazon.rerank; on any failure keep the search order, so a
    rerank outage degrades the answer instead of breaking it."""
    rr = cfg["retrieval"].get("rerank") or {}
    if not rr.get("enabled") or len(passages) < 2:
        return passages
    region = rr["region"]
    try:
        out = _client("bedrock-agent-runtime", region).rerank(
            queries=[{"type": "TEXT", "textQuery": {"text": question}}],
            sources=[{"type": "INLINE", "inlineDocumentSource": {
                "type": "TEXT", "textDocument": {"text": p["text"][:8000] or " "}}}
                for p in passages],
            rerankingConfiguration={"type": "BEDROCK_RERANKING_MODEL",
                                    "bedrockRerankingConfiguration": {
                                        "numberOfResults": len(passages),
                                        "modelConfiguration": {"modelArn":
                                            f"arn:aws:bedrock:{region}::foundation-model/{rr['model_id']}"}}},
        )
        order = [(i["index"], i.get("relevanceScore")) for i in out.get("results", [])]
        return [dict(passages[i], rerank=s) for i, s in order]
    except Exception as exc:  # noqa: BLE001
        print(f"[rerank] skipped: {type(exc).__name__}: {exc}", flush=True)
        return passages


def search(question: str, cfg: dict) -> list[dict]:
    """The passages the model will read, best first."""
    keep = cfg["retrieval"]["passages"]
    return rerank(question, retrieve(question, cfg), cfg)[:keep]


# ── Safety ────────────────────────────────────────────────────────────────────

def guard(question: str, cfg: dict) -> dict:
    """The safety checks in industries/<industry>.yaml (safety.checks), run
    in code before the model so they can't be skipped.

    Returns {"block": message or None, "notices": [{kind, message}],
             "instruction": text for the model, "redact": bool}."""
    out = {"block": None, "notices": [], "instruction": "", "redact": False}
    for chk in (cfg.get("safety") or {}).get("checks") or []:
        hit = any(re.search(p, question, re.I) for p in chk.get("patterns") or [])
        if hit and chk.get("requires"):
            hit = bool(re.search(chk["requires"], question, re.I))
        if not hit:
            continue
        out["redact"] = out["redact"] or bool(chk.get("redact"))
        msg = " ".join(str(chk.get("message", "")).split())
        if chk["action"] == "block":
            out["block"] = {"kind": chk["kind"], "message": msg}
            return out
        out["notices"].append({"kind": chk["kind"], "message": msg})
        if chk["action"] == "steer" and chk.get("instruction"):
            out["instruction"] += " ".join(chk["instruction"].split()) + " "
    return out


# ── Answering ─────────────────────────────────────────────────────────────────

def _user_message(question: str, passages: list[dict], instruction: str = "") -> str:
    blocks = []
    for i, p in enumerate(passages, 1):
        label = p["title"]
        blocks.append(f"[{i}] {label}\n{p['text']}")
    return (f"Today's date: {date.today().isoformat()}\n\n"
            "Passages:\n\n" + "\n\n---\n\n".join(blocks) +
            f"\n\n---\n\n{instruction}Question: {question}")


def answer_stream(question: str, cfg: dict, history: list[dict] | None = None,
                  passages: list[dict] | None = None) -> Iterator[dict]:
    """Events: {"type": "blocked"|"notice"|"passages"|"delta"|"done", ...}.

    history is earlier turns as [{"role": "user"|"assistant", "text": ...}];
    only the latest message carries passages, so earlier answers are context,
    not sources (the prompt says the same)."""
    g = guard(question, cfg)
    if g["block"]:
        yield {"type": "blocked", **g["block"]}
        yield {"type": "done", "usage": {}, "redact": True}
        return
    for n in g["notices"]:
        yield {"type": "notice", **n}
    if passages is None:
        passages = search(question, cfg)
    yield {"type": "passages", "passages": passages}

    messages = []
    for turn in (history or [])[-6:]:
        if turn.get("text") and turn.get("role") in ("user", "assistant"):
            messages.append({"role": turn["role"], "content": [{"text": turn["text"]}]})
    # Converse needs alternating roles starting with the user.
    while messages and messages[0]["role"] != "user":
        messages.pop(0)
    if messages and messages[-1]["role"] == "user":
        messages.pop()
    messages.append({"role": "user", "content": [
        {"text": _user_message(question, passages, g["instruction"])}]})

    gen = cfg["generation"]
    resp = _client("bedrock-runtime", cfg["aws"]["region"]).converse_stream(
        modelId=gen["model_id"], system=[{"text": cfg["system_prompt"]}], messages=messages,
        inferenceConfig={"maxTokens": gen.get("max_tokens", 3000)})
    usage = {}
    for ev in resp["stream"]:
        delta = (ev.get("contentBlockDelta") or {}).get("delta") or {}
        if delta.get("text"):
            yield {"type": "delta", "text": delta["text"]}
        if "metadata" in ev:
            usage = ev["metadata"].get("usage") or {}
    yield {"type": "done", "usage": usage, "redact": g["redact"]}


def answer(question: str, cfg: dict, history: list[dict] | None = None) -> dict:
    """The whole answer at once (for the evaluation)."""
    out = {"text": "", "notices": [], "blocked": None, "passages": []}
    for ev in answer_stream(question, cfg, history):
        if ev["type"] == "delta":
            out["text"] += ev["text"]
        elif ev["type"] == "notice":
            out["notices"].append(ev["kind"])
        elif ev["type"] == "blocked":
            out["blocked"] = ev["kind"]
            out["text"] = ev["message"]
        elif ev["type"] == "passages":
            out["passages"] = ev["passages"]
    return out


def split_next_step(text: str) -> tuple[str, str | None]:
    """The prompt ends every answer with "Next step: ..."; the UI turns it
    into a button."""
    m = re.search(r"\n*\s*Next step:\s*(.+?)\s*$", text)
    if not m:
        return text, None
    return text[:m.start()].rstrip(), m.group(1).strip()

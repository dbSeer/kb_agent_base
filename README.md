# KB Industry Accelerators

Quick sales demos: one Amazon Bedrock Knowledge Base chatbot per industry,
grounded in public documents, with citations and a Claude-generated test set.
First industry: **US medical insurance open enrollment** (`health-insurance`).

```
.env.example                 account-specific settings (copy to .env; .env is never committed)
industries/<industry>.yaml   model, retrieval, safety, product wording; KB/Cognito IDs come from .env
prompts/<industry>.md        the system prompt
app/core.py                  Retrieve (managed KB) -> rerank -> Claude (Converse), [n] citations
app/agent.py                 analyst mode: Claude with tools over the documents and the plan data
app/auth.py                  optional sign-in with Amazon Cognito Managed Login
app/server.py, app/static/   the demo chat UI: multiple conversations
                             (saved in the browser, reopen and switch from the side panel), light/dark theme,
                             thumbs up/down with a reason, copy
logs/                        chat and feedback logs, JSONL (gitignored; redacted questions
                             are stored as "[removed]")
eval/draft_questions.py      drafts test questions with Claude from the documents
eval/grade.py                runs them through the app's answer path and grades by type
scripts/setup_kb.sh          creates bucket, role, Managed KB, S3 data source, first sync
scripts/make_metadata.py     title / public link / insurer sidecars from manifest.csv
scripts/build_plan_data.py   builds the plan data DuckDB from the CMS files
scripts/brand_login.py       styles the Cognito sign-in page with the app's palette
<industry>/docs/manifest.csv what each source document is and where it came from
```

## Run the demo

```bash
cp .env.example .env                        # then fill in your profile, KB and Cognito IDs
aws login --profile <your-aws-profile>
python3.12 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m app.server              # reads .env; http://localhost:8100
```

Settings come from `.env` (loaded by `app/core.py`; variables already set in the
shell win). The industry YAML refers to them as `${KB_ID}` and so on, so no
account-specific ID is committed.

## Test set

```bash
.venv/bin/python -m eval.draft_questions   # writes eval/questions-<industry>.yaml
.venv/bin/python -m eval.grade             # writes eval/results-<industry>.{csv,md}
```

## Add an industry

1. Put documents in `<industry>/docs/` with a `manifest.csv`.
2. `AWS_PROFILE=<profile> scripts/setup_kb.sh <industry> "<description>"`, then put the
   printed IDs in `.env`.
3. Copy `industries/health-insurance.yaml` and `prompts/health-insurance.md`, adjust the wording.
4. Run the app and the test set.

Guardrails (`safety.checks` in the industry YAML, run in code before the model, ported
from an earlier HR benefits agent): crisis -> fixed 988/911 reply, model not called; emergency ->
911 notice, then the answer; personal health details -> privacy notice, the model is told
not to discuss them, question not logged; "which plan should I choose" -> no
recommendation, the trade-offs instead.

Design note: managed KBs don't support RetrieveAndGenerate, so answers are built
in `app/core.py` (Retrieve, rerank, Converse).

## Analyst mode (documents + plan data)

When the industry has plan data, every question goes through analyst mode
(`app/agent.py`); otherwise the page uses the plain grounded answer
(`app/core.py`). Analyst mode gives Claude tools through Converse tool use: `search_documents` (the knowledge base) and `query_plans` (read-only
SQL over every HealthCare.gov plan by county, 2026 and 2027, with an optional
chart drawn from the real rows). Every step is shown under the answer: what was
searched, the SQL, the rows (table and CSV). Data facts are cited `[D1]`,
document passages `[1]`.

Plan data: CMS QHP Landscape Individual Market Medical public use files
(https://data.healthcare.gov/datafile/py2027/individual_market_medical.zip and
the py2026 one). Unzip each in its own folder, then:

    python -I scripts/build_plan_data.py health-insurance/data/plans.duckdb \
        2027=health-insurance/data/raw/individual_market_medical.xlsx \
        2026=health-insurance/data/raw2026/individual_market_medical.xlsx

SQL safety: one SELECT/WITH statement, a keyword and file-function blocklist,
a row cap and a 10 s limit, on a read-only DuckDB connection with external
access disabled. The safety checks run first, in code, in both modes.

Where things are kept: conversations live in the browser's localStorage
(`kba-convs-<industry>`); questions, answers and feedback in `logs/` on the server.

## Sign-in (Amazon Cognito)

When the industry YAML has an `auth:` block and `.env` has the three `COGNITO_*`
values, the app asks for sign-in through
Cognito Managed Login (code flow + PKCE, `app/auth.py`). The server swaps the
code for tokens and keeps its own signed, HttpOnly session cookie (8 hours);
tokens never reach the page. Users are created by an admin only:

    aws cognito-idp admin-create-user --user-pool-id $COGNITO_USER_POOL_ID \
      --username <email> --user-attributes Name=email,Value=<email> Name=email_verified,Value=true

Cognito emails a temporary password; the first sign-in asks for a new one.
`AUTH=off` skips sign-in for a run. Set `SESSION_SECRET` in `.env` so a restart
does not sign everyone out. Sign-ins and sign-outs go to
`logs/<industry>-access.jsonl`; chat and feedback records carry the user's email.

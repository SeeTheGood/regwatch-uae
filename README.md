# RegWatch UAE: multi-agent regulatory change management for a UAE bank

RegWatch UAE turns new regulatory publications into **approved, owned and dated
compliance tasks** for a large UAE banking group. It is designed around Emirates
NBD's public footprint: onshore UAE under the **CBUAE** and **SCA/CMA**, a DIFC
branch under the **DFSA**, Dubai virtual-asset activity under **VARA**, overseas
branches, and international standards from **FATF** and **BCBS**.

Agents monitor regulators, classify relevance, extract cited obligations from
**English and Arabic** texts, map them to the bank's internal policies and verify
everything independently. A **named compliance officer** approves every outcome,
and every step lands in a hash-chained audit trail.

Built with LangGraph 1.2, Pydantic 2 and FastAPI. Runs fully offline by default
(deterministic reasoner); switches to Anthropic Claude with one environment
variable.

![RegWatch UAE review workspace](docs/images/review-queue.jpg)

[Architecture](#architecture) · [Quick start](#quick-start) · [Real UAE data](docs/real_data_results.md)

Built by [Anastasia Shilo](https://github.com/seethegood). Adapted from RegWatch, her
multi-agent portfolio project, for the UAE AI agent championship.

> **About the data and the bank.** Regulator texts are short public excerpts from the
> CBUAE Rulebook (English and Arabic), DFSA, VARA, FATF and SCA, with links to the
> originals. The bank profile and the internal policy library are **illustrative**,
> modelled on public information. RegWatch UAE is a prototype. It is **not affiliated
> with, endorsed by or built with data from Emirates NBD** or any regulator.

## See it work

| | |
|---|---|
| ![Impact and gaps](docs/images/impact-gaps.jpg) | ![Arabic circular with verified quotes](docs/images/arabic-item.jpg) |
| **Impact:** requirements with no internal policy are flagged as gaps; weak agent matches are shown in red, never as coverage. | **Arabic and English:** the CBUAE outsourcing regulation in Arabic, each duty quoted verbatim in Arabic and summarised in English, mapped to the data-residency standard. |
| ![Assigning owners before approval](docs/images/assign-owners.jpg) | ![Audit trail](docs/images/audit-trail.jpg) |
| **Decide:** the reviewer signs with a name, assigns owners, then approves. No task exists without that step. | **Prove:** a hash-chained audit trail of every agent step and human decision, checked live. |

![Architecture: agents propose in a fixed order; a named person decides](docs/images/architecture.png)

## What changed from the EU version

| | EU RegWatch | RegWatch UAE |
|---|---|---|
| Firm | Pan-European online broker | UAE banking group (retail, corporate, Islamic, wealth, digital) |
| Regulators | ESMA, EBA, BaFin, AFM, CNMV, AMF | CBUAE, SCA/CMA, DFSA, VARA, FATF, BCBS, SAMA |
| Levels | EU · home · host | International · home (UAE) · host (DIFC, Dubai, overseas) |
| Languages | EN, DE, NL, ES, FR, IT | **English and Arabic** (Arabic obligation markers, tokenizer and bias check) |
| Regimes | MiCA, DORA, MiFID II, AML … | AML/CFT, Sanctions, Consumer protection, Outsourcing, Data protection (PDPL, residency), Islamic banking, Virtual assets, AI & enabling technologies, Capital & liquidity … (16 + General) |
| Policy library | Broker policies | Illustrative bank policies: Key Facts Statement, outsourcing register, data residency, AI governance, Sharia governance, DIFC and KSA branch addenda |

## At a glance

| | |
|---|---|
| Pattern | Hierarchical supervisor: orchestrator → team leads → specialised workers |
| Agents | Monitoring lead + watchers, Classifier, Critic, Analyst, Policy mapper, Task agent; Arbiter for conflicts |
| Human control | Approve, approve with edits, not applicable; no task without a named human decision (G1) |
| Governance | 6 guardrails, 4-step conflict resolution, 9 alert rules, language-bias report (EN vs AR), tamper-evident audit log |
| Quality | 70 automated tests, lint-clean (ruff), CI on Python 3.11 and 3.12 |

---

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

pytest -q                          # 70 tests, ~15 s
python run_ui.py                   # review workspace at http://127.0.0.1:8765
python run_demo.py --dataset real  # command-line cycle over 8 real UAE/FATF publications
```

Or with `make`: `make install`, `make test`, `make ui`, `make ui-demo`, `make demo`, `make bench`, `make docker`.

Requires Python 3.11 or newer. No API keys are needed for the default offline mode.

## Review workspace (web)

```bash
python run_ui.py            # history kept across scans and restarts
python run_ui.py --reset    # demo mode: start from an empty out/ at every scan
```

Open http://127.0.0.1:8765, click **Scan now**, then work through the queue.

| Tab | What you do there |
|---|---|
| **Review queue** | Items sorted by urgency (overdue, disputed, deadline unknown, upcoming, in force, proposed not applicable). Each item shows honest dates, cited requirements (Arabic quotes shown verbatim), impact on internal policies (matched, weak match, gap), proposed tasks and its audit trail. Type your name, assign owners, then **Approve**, **Approve with edits** or **Not applicable** (a note is required for the last two). |
| **My tasks** | Every created task with owner, due date, priority and a link back to its regulation. |
| **Gaps** | Every requirement with no internal policy, plus weak agent matches a person must confirm. |
| **Sources** | Each monitored regulator: channel, health in the last scan, publications, pending reviews. |
| **Audit trail** | Every agent and human step, newest first, with a live check that the hash chain is intact. |

## Command-line demo and datasets

| Dataset | Command | What it is |
|---|---|---|
| synthetic | `python run_demo.py` | Fictional English and Arabic texts (`data/sources/`) that trigger every path: a source outage (Central Bank of Egypt), a malformed item, an injected invented quote, an amendment (DFSA), a duplicate (UAE Legislation mirror), out-of-scope items (takaful insurers, G-SIBs only). |
| real | `python run_demo.py --dataset real` | 8 real publications from the CBUAE Rulebook (EN + AR), DFSA, VARA, FATF and SCA (short verbatim excerpts with links, retrieved 2026-12-13). Results: `docs/real_data_results.md`. |
| live | `python run_demo.py --dataset live` | This week's publications through the Tavily search API (`data/live_sources.json`). Needs `TAVILY_API_KEY`. |

Add `--interactive` to approve or reject each item yourself in the terminal.

## Architecture

Hierarchical (supervisor) pattern with a sequential pipeline. One graph run per
document version; agents never call each other, they read and write one typed
state (`RunState`), and every output is validated by a Pydantic schema.

```
Sources (FATF/BCBS · CBUAE, SCA/CMA · DFSA, VARA, overseas regulators)
   │  C1 polling / Tavily
   ▼
Monitoring lead ── parallel watchers · retries · circuit breaker · de-duplication
   │  C2 new or amended document version
   ▼
Orchestrator graph (LangGraph, checkpointed)
   classifier → relevance_check ─(not relevant)→ archive
                       └─(relevant)→ analyst → mapper → critic
   critic ─(citation failed, max 1 rework)→ analyst
   critic → request_review → human_gate (interrupt)
                                 ├─(approve / edit)→ task_agent → tracker
                                 └─(not applicable)→ end
   any failed step → human_gate (graceful degradation)
```

| Module | Role |
|---|---|
| `regwatch/graph.py` | Orchestrator: state graph, routing, rework loop, human gate |
| `regwatch/agents/monitoring.py` | Monitoring lead and watchers, live Tavily watcher |
| `regwatch/agents/analysis.py` | Classifier, Analyst, Policy mapper |
| `regwatch/agents/critic.py` | Independent relevance check and verification |
| `regwatch/agents/action.py` | Review packet, decisions, Task agent |
| `regwatch/governance.py` | Guardrails G1–G6, Arbiter, circuit breaker, budget, alerts, bias report |
| `regwatch/memory.py` | Memory layers M2–M6 (M1 = graph checkpointer); English + Arabic tokenizer |
| `regwatch/schemas.py` | Pydantic schemas for every handoff |
| `regwatch/observability.py` | JSON logs, trace ids, metrics, alerts |
| `regwatch/llm.py` | Offline reasoner and hosted-model reasoner with fallback |
| `regwatch/config.py` | Thresholds, UAE regime taxonomy (EN + AR keywords), obligation markers, bank profile |
| `ui/server.py`, `ui/static/` | Review workspace: REST + SSE API and the page |

Relevance is a **deny-list**: any in-scope publication with obligation language
is flagged whatever its topic. Topics outside the taxonomy go to a `General`
lane and always to a human.

![Graph routing: nothing becomes a task without passing the human gate](docs/images/graph-routing.png)

Full technical documentation (diagrams, data contracts, API, deployment,
operations): see `docs/`.

## API

The workspace exposes a small REST + server-sent events API. Interactive docs
at http://127.0.0.1:8765/docs; the spec is in `docs/openapi.json`.

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/api/health` | Liveness, audit-chain integrity, sources down |
| `GET` | `/api/state` | Full read model: queue, KPIs, tasks, gaps, sources, audit |
| `GET` | `/api/stream` | Server-sent events: the state whenever it changes |
| `POST` | `/api/run` | Start a scan (409 if one is running) |
| `POST` | `/api/decision` | `{thread_id, action, comment, reviewer, owners}`; 400 without a required note, 409 if decided or scanning |
| `POST` | `/api/task/assign` | `{task_id, owner, reviewer}`; reassign a task, logged |

## Configuration

Copy `.env.example` to `.env`. All variables are optional.

| Variable | Default | Purpose |
|---|---|---|
| `REGWATCH_OUT` | `./out` | Output folder (logs, audit, tasks, metrics) |
| `REGWATCH_REVIEWER` | `compliance.officer` | Fallback name when none is typed |
| `REGWATCH_RESET_ON_SCAN` | `0` | `1` = demo mode, wipe `out/` at every scan |
| `REGWATCH_HOST`, `REGWATCH_PORT` | `127.0.0.1`, `8765` | Workspace bind address |
| `REGWATCH_USE_LLM` | `0` | `1` = use Anthropic Claude (needs `ANTHROPIC_API_KEY`) |
| `REGWATCH_MODEL` | `claude-sonnet-5-5` | Hosted model name |
| `TAVILY_API_KEY` | – | Live monitoring through Tavily |

Business rules (confidence thresholds, urgency window, spot-check rate, token
budget, taxonomy, obligation markers) live in `regwatch/config.py`.

Keys stay in the environment: never in code, logs or the audit trail.

## Deployment

**Docker (single host)**

```bash
cp .env.example .env
docker compose -f deploy/docker-compose.yml up --build -d
curl http://127.0.0.1:8765/api/health
```

The image runs as a non-root user, keeps outputs on a volume (`/data/out`) and
has a health check on `/api/health`. The compose file publishes on
`127.0.0.1` only.

**Before production** (see `docs/` for the full guide):

- Put an SSO reverse proxy (e.g. oauth2-proxy with Entra ID) in front; the app has no login of its own and takes the reviewer name from the page.
- Replace `InMemorySaver` with a persistent LangGraph checkpointer (Postgres) so paused approvals survive restarts.
- Replace the task file with the Jira REST API, the policy index with a vector database, and `audit.jsonl` with WORM storage.
- Schedule `Pipeline.run_cycle` daily (cron, Airflow); send alerts to Teams or PagerDuty and traces to LangSmith or OpenTelemetry.
- Host in-country (UAE cloud region or on-premise) so confidential data stays in the UAE, as the CBUAE Outsourcing Regulation requires for the master system of record; run the model through an approved provider under the bank's outsourcing and PDPL assessments.
- Put Tavily and the model provider through the bank's outsourcing and third-party risk process.

## Governance

- **G1** no task without a named human approval · **G2** unverified citations never become tasks · **G3** agents cannot close obligations · **G4** PII redacted before prompts · **G5** token budget per document · **G6** tool allowlist per agent
- Conflicts: evidence → one rework → confidence-weighted vote → escalate to a human. Relevance conflicts default to "relevant".
- Alerts: SOURCE_DOWN, CIRCUIT_OPEN, MALFORMED_ITEM, AGENT_FAILURE, URGENT_CHANGE, BUDGET_EXCEEDED, LOW_CONFIDENCE_RATIO, HUMAN_OVERRIDE_RATIO, APPROVAL_SLA_BREACH.
- Bias: recall per source language, English vs Arabic (gap over 10 points fails the tests), 10% random spot checks against automation bias, only human decisions enter episodic memory.

## Testing and benchmarks

```bash
pytest -q                          # 70 tests
ruff check regwatch ui tests       # lint
python benchmarks/benchmark.py     # throughput, watcher scaling, retrieval
```

| Test file | Covers |
|---|---|
| `test_agents.py` | Each agent alone, in English and Arabic |
| `test_governance.py` | Guardrails, Arbiter paths, circuit breaker, audit tamper detection |
| `test_system.py` | Full cycles, success criteria, idempotency, feedback loop |
| `test_failures.py` | 10 failure modes (crashes, outages, invented quotes, budget, SLA) |
| `test_real_data.py` | Real regulator sample, keyword matching, Tavily watcher (stubbed) |
| `test_open_topics.py` | Deny-list relevance: new topics flagged, out-of-scope dropped |
| `test_ui.py` | Workspace API: sorting, decisions, owners, tasks, persistence, health |

## Extending RegWatch

- **New source or country** (for example ADGM FSRA, Central Bank of Egypt, BDDK): add an entry to `data/real/sources.json` (or `data/live_sources.json` for Tavily), plus local policies with `"scope": "<country code>"` in `data/policies.json`.
- **New regime or language:** add keywords to `REGIMES` and obligation verbs to `OBLIGATION_MARKERS` in `regwatch/config.py`.
- **New agent:** write a function `(state, ctx) -> dict` decorated with `@agent_step`, add a Pydantic schema for its output, and add the node and edges in `regwatch/graph.py`.

## Known limitations

- Policy mapping is keyword-based (TF-IDF): 11 of 14 real obligations mapped correctly (79%) against an 85% target. Multilingual embeddings plus re-ranking is the next step.
- The offline reasoner translates Arabic using reference English renderings stored with each excerpt; real Arabic translation needs the hosted model (`REGWATCH_USE_LLM=1`).
- Real-data figures come from 8 publications that were also used for tuning; a held-out, labelled set of ~200 (half Arabic) is needed.
- The bank profile and policy library are illustrative, not Emirates NBD's.
- Workspace state (paused runs) is in memory; tasks, audit trail and the processed ledger persist on disk.
- The workspace has no login; production needs SSO in front.

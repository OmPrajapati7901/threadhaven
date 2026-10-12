# P0 spikes

A spike answers one question with a time box and a written result. You run it with Claude Code;
nothing from a spike merges into `main` except its notes and any decision record it produces.
Write each result to `docs/spikes/S<n>.md` using the outline at the bottom.

| ID | Question | Time box | Decides | Run after |
| --- | --- | --- | --- | --- |
| S1 | Do FTS5 + `sqlite-vec` give recall@10 ≥ 85% and p95 ≤ 300 ms at 100k chunks on your Air? | 8 h | Retrieval design (M1), Postgres timing | P0-05 |
| S2 | Apple `container` vs Colima on your Air: no-network mode, CPU/memory limits, bind mounts, egress proxy, start-up time, RAM | 10 h | Sandbox runtime (D19), F7 estimate | P0-01 |
| S3 | Which 3–8B local models (Ollama) produce valid tool calls and pass W2-style questions; RAM and tokens per second | 8 h | Default local model, D5 target | P0-11 |
| S4 | Own journal vs DBOS Transact vs LangGraph's SQLite checkpointer: correct resume with an approval wait, code size, SQLite behaviour | 10 h | P0-13 design (ADR-0004) | P0-12 |
| S5 | Small entailment model vs LLM judge for the citation verifier: precision and cost on 100 labelled claims | 8 h | F10 design (M1) | P0-18 |
| S6 | OmniRoute fit: pinned single-target routes, compression off for Threadhaven's key, served model id in responses, tool calls intact for two models | 4 h | D15; Codex-plan route for the planner | P0-11 |

Total: 48 hours.

## Result outline

```markdown
# S<n> — <question>

Date, time spent, versions of everything tested.

## Answer
One paragraph: the decision and the number that supports it.

## Evidence
Commands run, measurements (table), links to scratch code.

## Consequences
Which cards or plan sections change, and the ADR number if one was written.
```

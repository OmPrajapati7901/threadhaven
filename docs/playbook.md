> Exported from the Claude Doc "Implementation playbook" (https://claude.ai/code/artifact/48389c57-29c8-4279-9b9d-3e82260ef3b0), revision 5, on 2026-10-11.
> The doc is where you read and comment; this file is what coding agents read.
> "Implementation playbook tab" in the text means `docs/playbook.md`; task cards are in `docs/cards/`.
> After changing the doc, re-export (ask Claude Code) so the two stay in sync.

# Implementation playbook

The strongest model writes interfaces, tests and task cards; cheaper agents implement one small card at a time; CI and a review pass decide. This is how Codex and free models in OpenCode can build most of Threadhaven without making design decisions.

## 1. Roles

| Role | Tool and model | Does | Never does |
| --- | --- | --- | --- |
| Architect | Claude Code on your Claude plan, strongest model it offers | ADRs, interfaces (Protocols, Pydantic contracts), task cards, locked tests, every review, cards that failed twice | Bulk implementation (it spends the scarcest allowance) |
| Implementer | Codex on your ChatGPT plan | Tier M cards; extra tests for new branches | Change contracts, interfaces or locked tests |
| Junior | OpenCode with one of its built-in free models (used inside OpenCode), or a local model | Tier S cards: boilerplate, routers from a spec, UI from generated types, fixtures, docs | Touch `core/policy`, the run store or supervisor, auth, sandbox or anything security-related, unless the card lists that exact file (P0-08 does) |
| You | — | Merge, run the affected path in the app, label eval results, decide | — |

OmniRoute ships a setup command for OpenCode (`omniroute configure opencode`, per its [README](https://github.com/diegosouzapw/OmniRoute/blob/7f3cbb046b/README.md)). Pick the Junior's model by measurement: give the same two S cards to two free models and keep the one that passes with fewer attempts.

**Which free models, and what they see.** OpenCode's [Zen page](https://opencode.ai/docs/zen/) (updated 2026-10-11) lists 13 free models with different data terms:

| Data terms on the page | Free models |
| --- | --- |
| Provider has zero retention and does not train on your data | Space Bunny Free, LongCat 2.5 Preview Free, Step 5 Preview Free |
| "During its free period, collected data may be used to improve the model" | Big Pickle, Exo Free, MiMo-V2.6-Flash Free, MiMo-V2.5 Free, Ling 3.1 Flash Free, Ling 3.0 Flash Fin Free |
| "Trial use only — do not submit personal or confidential data" (NVIDIA endpoints) | Nemotron 3 Ultra Free, Nemotron 3.5 Lightning Free |
| Prompts used to train future models in exchange for a discount | Muse Spark 1.3 Contributor Free |
| Not used for training; free-tier retention not stated | Jev 1.13 Free |

Threadhaven's source code is not the private data your boundary protects, so any of them may take S cards. Still: run the two-card pilot on the zero-retention three first, never put secrets or personal documents in a card, and keep test fixtures synthetic. Every free model is offered "for a limited time", so re-run the pilot when one disappears.

**Your OpenCode list (2026-10-11)** shows 11 of these. MiMo-V2.5 Free and Jev 1.13 Free are not in it. "Muse Spark 1.3 Free" is most likely the page's Muse Spark 1.3 Contributor Free; check its model info in OpenCode before use. Pilot order for the Junior role:

1. **First pilot:** Space Bunny Free, LongCat 2.5 Preview Free, Step 5 Preview Free (zero retention). Give the first two to the same two S cards (P0-08, P0-10); keep the winner; use the third as a backup.
2. **Fallbacks if those disappear or fail:** Big Pickle, Exo Free, MiMo-V2.6-Flash Free, Ling 3.1 Flash Free, Ling 3.0 Flash Fin Free. Your code may be used to improve these models during their free period.
3. **Only for code you would publish anyway:** Nemotron 3 Ultra Free and Nemotron 3.5 Lightning Free (logged by NVIDIA; trial use).
4. **Skip:** Muse Spark 1.3 Free, if it is the Contributor variant, because your prompts would train future models.

The page gives no quality figures, so the pilot decides. Record each attempt in `docs/cards/LOG.md` (model, card, attempts, review result).

## 2. Repository rules every agent reads

Codex and OpenCode read `AGENTS.md`; Claude Code reads `CLAUDE.md`, which imports it with `@AGENTS.md`. The live file is `AGENTS.md` at the repository root and replaces the draft that used to be here. Reviewer agents are defined once in `.agents/agents/` and generated into `.claude/`, `.opencode/` and `.codex/` by `just sync-agents`; commands and the config-protection hook still live per tool; skills live once in `.agents/skills/`.

## 3. Task card template

Cards live in `docs/cards/<ID>.md`, indexed in `docs/cards/README.md`. Write new cards from `docs/cards/TEMPLATE.md`, which explains every section and the **definition of ready**: exact paths, interfaces spelled out, locked tests committed and failing, checks the agent can run, a size limit, and an out-of-scope list. Card writing is an Architect task, done one milestone ahead.

## 4. Sizing, escalation and review

- **S (Junior):** mechanical, inside one package, interfaces and locked tests provided.
- **M (Implementer):** up to six files, judgement inside given interfaces.
- **L (Architect):** design or security relevant: policy, approvals, journal and supervisor, SSE replay, sandbox driver, citation verifier, auth. The Architect either writes it or splits it into S and M cards plus locked tests.
- **Escalation:** two red `just check` runs after the agent's own fix attempts → one tier up, with the output.
- **Review checklist (Architect, on `git diff main`):** only listed files changed; no test weakened or skipped; no new dependency; layer rules hold; error paths tested; names match the card; no secrets in logs.

Tests the agent adds and generated files (lockfiles, migration output, shadcn components, the generated client) do not count toward the size limits.

## 5. The loop for every card

1. Architect writes the card and its locked tests (red).
2. Implementer or Junior makes them green and runs `just check`.
3. CI runs contracts drift, import-linter and tests (run `just check` locally as the gate if CI minutes are a concern).
4. Architect reviews the diff against the checklist.
5. You run the affected path and merge.
6. Log card ID, role, model, attempts, hours and review result in `docs/cards/LOG.md`; after three weeks this gives your real calendar rate.

**Starting prompts.** Codex or OpenCode: *"Read AGENTS.md and docs/cards/P0-08.md. Implement only what the card says. Run `just check`. If anything is unclear, write docs/cards/P0-08.QUESTIONS.md and stop."* Claude Code review: *"Review `git diff main` for card P0-08 against the review checklist in AGENTS.md; list violations with file:line; do not edit."*

## 6. P0 cards

The P0 cards live in the repository: `docs/cards/README.md` lists all 24 in dependency order with tier, role, estimate and status, and every card follows the template. Review on 2026-10-11 added P0-24 (conversations and runs API, which the web cards needed), moved P0-23 to the Implementer, and corrected dependencies. Card estimates total 109–144 hours, plus about 48 hours of spikes (`docs/spikes/README.md`).

## 7. Writing the next cards

At the end of each milestone, ask Claude Code: *"Using docs/cards/TEMPLATE.md, the main plan's sections for milestone M1, and the merged code, write cards for M1 at tiers S/M/L with locked tests for every L and M card. Keep each card within its size limit."* Review the card list before any implementation starts.

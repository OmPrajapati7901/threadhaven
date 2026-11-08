# Guides

| Guide | What it is |
| --- | --- |
| [extensible-software.md](extensible-software.md) | The owner's guide to keeping Threadhaven easy to change: principles, architecture, patterns and practices, each with when *not* to use it |

## How to use the guide

- **Coding agents** read only the sections their card cites under "Read first". The guide is long
  and its snippets are sketches: `AGENTS.md` and the card win wherever they differ (see the
  overrides note at the top of the guide).
- **The Architect** writes cards that cite the relevant sections, reviews diffs against the
  warning signs in §5 and the design invariants in `AGENTS.md`, and cites the section in each
  finding.
- **Nobody** adds a pattern before its trigger. Section 6 lists the general triggers; the table
  below lists the ones already identified for Threadhaven. When a trigger appears, the card that
  meets it adds the pattern, after a refactor-only commit if the code needs reshaping first (§4.5).

## Patterns waiting for a trigger

Identified in the P0-26 review (guide plus Hermes Agent at commit `e31c674`). Delete a row once a
card has built it.

| When this happens | Add this | Guide | Also informed by |
| --- | --- | --- | --- |
| The M1 context assembler is written | System prompt assembled in fixed tiers (stable, then context, then volatile); a test that the prefix is byte-identical across the calls of one run, so local and cloud prompt caches reuse it | §1.3 | Hermes prompt assembly |
| An OpenAI-compatible endpoint needs special handling (spikes S3, S6) | A declarative quirks object passed to `OpenAICompatAdapter`, never a branch on `base_url` | §3.3 | Hermes `ProviderProfile` |
| A second model role exists (M1 citation verifier) | A role-to-adapter mapping chosen in the composition root | §3.3, §3.4 | |
| A second chat model is built (Anthropic) | Tracing through LangChain callbacks passed in from the composition root, and the shared retry in the model node, never per provider; the chat-model contract suite runs on both (ADR-0005) | §3.5, §4.1, §4.4 | |
| Pinned models return reasoning that must be sent back (S3, S6) | One opaque field on the assistant message contract, never one per vendor | §3.2 | Hermes stores five vendor columns |
| The M3 policy engine is written | `decide()` checks hard denials first, then grants, then asks; approval and tool-execution states use a transition table like `check_transition` | §3.3, §3.7 | Hermes approval floors |
| The M3 sandbox driver is written | One function builds every subprocess environment from an allowlist; nothing copies `os.environ` | §1.9 | Hermes env builder |
| Credentials are stored (M1, F2) | One secret-store interface; settle `AGENTS.md`'s "vault at call time" against reading the key when the adapter is built, and drop the plan's `env` backend | §1.4, §1.9 | |
| Model connections move into the database (F2) | The saved connection is the source of truth; environment variables only bootstrap | §4.6 | Hermes resolution order |
| A stored shape needs a breaking change | An upgrade-on-read function from the old `v`, and the old fixture stays in the compatibility test | §4.3 | |
| A client other than the web UI uses the API (CLI, Telegram) | An `oasdiff` compatibility check in CI, and the `stream.resync` event | §4.3 | |
| The UI has five or more tool result views | A view registry keyed by tool name | §1.6 | |
| Any similar code appears for the third time | Extract the shared abstraction | §1.8, §4.5 | |

# ADR-0002: Ideas only, never code, from AGPL projects and Open WebUI

**Status**: Accepted
**Date**: 2026-10-12 (decided 2026-10-11 as D2 in `docs/plan.md` section 15)

## Context

Two of the closest reference projects carry licences that would bind Threadhaven if their code
were reused (plan section 12, licences read on 2026-10-11). Odysseus is AGPL-3.0-or-later:
copying or adapting its code makes the result a covered work, and section 13 requires offering
source to anyone using a modified version over a network. Open WebUI uses a custom licence that
forbids removing its branding above 50 end users without permission or an enterprise licence.
Architecture and ideas are not copyrightable expression, so studying them is safe.

## Decision

We take ideas, never code, from Odysseus, Open WebUI and any other AGPL project. Every
borrowed concept is re-implemented in our own words and code, and an ADR that adopts one
records where the idea came from. AGPL software is used only unmodified, as a separate process
reached over a network protocol (for example SearXNG over HTTP), and AGPL libraries such as
PyMuPDF are excluded (we use `pypdfium2`).

## Alternatives considered

### Copy code and accept the licences
- **Pros**: faster delivery of features those projects already have.
- **Cons**: Threadhaven becomes AGPL with a network source offer; Open WebUI's branding clause
  would carry into our product.
- **Why not**: the obligations conflict with keeping the product's licence and name our own.

### Avoid the projects entirely
- **Pros**: no contamination risk at all.
- **Cons**: loses well-tested design ideas (Odysseus itself records a clean-room note for ideas
  taken from Hermes).
- **Why not**: studying architecture is lawful and normal practice; the risk is in copying code.

## Consequences

### Positive
- Threadhaven keeps a permissive, self-chosen licence and its own branding.
- Reviews have a simple rule to apply to any suspicious file.

### Negative
- Features seen in those projects must be designed and written from scratch.

### Risks
- Licence contamination from copied code (plan risk 13). Mitigation: provenance notes in ADRs and
  a licence scan in CI; the warning sign is any file with a foreign copyright header.
- Revisit never, without legal review.

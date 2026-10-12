# <ID> — <title>
Tier: S | M | L        Role: Junior | Implementer | Architect        Depends on: <IDs>

## Goal
One sentence describing the observable result.

## Read first (max 5 files)
- path/one.py

## Create / modify (exact paths; nothing else)
- path/new_file.py (create)

## Do not touch
- everything else; especially tests/locked/

## Interfaces (copy exactly)
<signatures, models, enums>

## Steps
1. ...

## Tests that must pass
`just test <package>` including tests/locked/<file>.py

## Acceptance checks
- observable checks beyond tests

## Out of scope
- ...

## Size limit
S: <= 3 files, <= 300 changed lines. M: <= 6 files, <= 600 lines.

## Escalation
Two failed attempts -> next tier, with the failing output attached.

# The notebook

`./bench.py notebook` creates `notebook/` at the root of the bench, from these templates. It is
ignored by git: it is yours and your agent's memory between sessions.

| File | Content |
|---|---|
| `notebook/HANDOFF.md` | where we are: machine, state, next steps, what waits for the user |
| `notebook/decisions.md` | decisions and standing rules, with why and who decided |

An agent working on the bench (see `AGENTS.md`) reads both at the start of a session, and at
the end proposes an update of `HANDOFF.md` and adds the decisions taken. Add other files as
you need (notes on a model, a campaign plan): the agent reads what is in the folder.

# Handoff: where we are

Read at the start of every session, by you and by your AI agent, and updated at the end of
it (the agent proposes the update, you check it). Keep it short: today's state, not the
history. The history is in the job logs (`tools/batch-summary.py`, `tools/runs-history.py`)
and the decisions in `decisions.md`.

## Machine

- Graphics card(s), VRAM:
- RAM, processor:
- Disk where models live (SSD?), free space:
- Engines and versions (llama.cpp build, llama-swap, others):
- Engine configuration: `llama-swap.yaml`

## State on <date>

- Running or queued (`tools/status.py`):
- Last results worth knowing (`tools/batch-summary.py --since <date>`):
- Models tried and what came out (one line each):

## Next steps

1.

## Waiting for the user

- Questions the agent asked and that are not answered yet:
- Changes proposed and not approved yet (engine configuration, checks, profiles):

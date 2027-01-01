"""Aggregation of the results into a comparison table."""
from __future__ import annotations

import json
import statistics
import tomllib
from collections import defaultdict
from pathlib import Path

from benchlib.display import duration, count, pct, table, caption
from benchlib.i18n import _
from benchlib.runner import bases, pattern, variant


def headers() -> list[str]:
    return [_("Model"), _("Trials"), _("First try"), _("Final"), _("Attempts"),
            _("Clean blocks"), _("Generation (tok/s)"), _("Reading (tok/s)"),
            _("Max VRAM (GB)"), _("Max RAM (GB)"), _("Mean time")]


def traps(task_bases: list[Path] | None = None) -> dict[str, str]:
    """Trap tasks (key `trap` of their .toml), in the bench and in each private terrain:
    no model passes them alone; the report takes them out of the main score and counts
    them apart. {id: reason}. Same search as the runner's load_tasks, otherwise traps
    declared in a terrain would never be seen."""
    out = {}
    for base in (task_bases if task_bases is not None else bases()):
        for path in sorted((base / "tasks").glob("*/*.toml")):
            cfg = tomllib.loads(path.read_text())
            if cfg.get("trap"):
                out[cfg["id"]] = cfg["trap"]
    return out


def traps_table(records: list[dict], ids: dict[str, str]) -> list[list]:
    """One row per model: success on each trap task."""
    by_model: dict[str, list[dict]] = defaultdict(list)
    for r in records:
        if r.get("task") in ids:
            by_model[variant(r)].append(r)
    lines = []
    for model, recs in sorted(by_model.items()):
        lines.append([model] + [
            (f"{sum(r['passed'] for r in rs)}/{len(rs)}" if (rs := [r for r in recs if r["task"] == t])
             else None) for t in ids])
    return lines


def load_records(results_dir: Path) -> list[dict]:
    records = []
    for path in sorted(results_dir.glob("*/*.jsonl")):
        # A folder whose name starts with "_" (like _ecartes/) holds results set aside
        # on purpose: they never take part in the report.
        if path.parent.name.startswith("_"):
            continue
        for line in path.read_text().splitlines():
            if line.strip():
                r = json.loads(line)
                # results/ may contain the summaries of other tools (another format, without
                # family or task): the bench's report ignores them.
                if "family" in r and "task" in r:
                    r["_file"] = str(path.relative_to(results_dir))
                    records.append(r)
    return records


def duplicates(records: list[dict]) -> list[str]:
    """Configuration/task/run/seed keys recorded in two different files of the SAME
    day: the same measurement counted twice (a re-run without --resume, or a run that
    should have been set aside in a "_" folder). Repeated campaigns on different days
    are normal and are not reported here."""
    by_day: dict[tuple, dict[str, set[str]]] = {}
    for r in records:
        key = (variant(r), r["task"], r.get("run"), r.get("seed"))
        file = r.get("_file", "?")
        day = file.rsplit("/", 1)[-1][:8]
        by_day.setdefault(key, {}).setdefault(day, set()).add(file)
    out = []
    for (v, t, run, seed), days in by_day.items():
        for day, files in days.items():
            if len(files) > 1:
                out.append(f"{v} / {t} (run {run}, seed {seed}, {day})")
    return sorted(out)


def _median(values: list[float]) -> str:
    return count(statistics.median(values)) if values else None


def _peak(values: list) -> str:
    values = [v for v in values if v is not None]
    return count(max(values) / 1024, 1) if values else None


def tables(records: list[dict]) -> list[tuple[str, list[str], list[list]]]:
    """One table per family: (family, headers, rows sorted by success)."""
    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for r in records:
        groups[(r["family"], variant(r))].append(r)

    out = []
    for family in sorted({f for f, _variant in groups}):
        rows = []
        for (fam, model), recs in groups.items():
            if fam != family:
                continue
            n = len(recs)
            first = sum(r["first_pass"] for r in recs)
            final = sum(r["passed"] for r in recs)
            blocks = [r for r in recs if r["clean_edit"] is not None]
            gen = [v for r in recs for v in (r["gen_tps"] or []) if v is not None]
            pre = [v for r in recs for v in (r["prefill_tps"] or []) if v is not None]
            rows.append((first / n, final / n, [
                model, str(n), pct(first, n), pct(final, n),
                count(statistics.mean(r["attempts"] for r in recs), 1),
                pct(sum(r["clean_edit"] for r in blocks), len(blocks)) if blocks else None,
                _median(gen), _median(pre),
                _peak([r.get("peak_vram_mb") for r in recs]),
                _peak([r.get("peak_ram_mb") for r in recs]),
                duration(statistics.mean(r["wall_s"] for r in recs)),
            ]))
        out.append((family, headers(), [row for *_sort_key, row in sorted(rows, key=lambda x: x[:2], reverse=True)]))
    return out


def walk(record: dict) -> list[str]:
    """Pattern of each attempt, in order ("behaviour", "format", ...)."""
    return [pattern(log) for log in record["attempt_log"]]


def is_broken_format(record: dict) -> bool:
    """Failure classed "format" although a previous attempt applied: the real blocker is
    the earlier check, not the format."""
    p = walk(record)
    return (not record["passed"] and record["failure"] == "format"
            and any(m not in ("format", "truncated", "server") for m in p[:-1]))


def failures(records: list[dict]) -> list[list[str]]:
    """One row per (configuration, task): failed passes and the path of the attempts
    (identical ones grouped, "x2")."""
    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for r in records:
        groups[(variant(r), r["task"])].append(r)
    lines = []
    for (name, task), recs in sorted(groups.items()):
        failed = [r for r in recs if not r["passed"]]
        if not failed:
            continue
        seen: dict[str, int] = {}
        for r in failed:
            key = " → ".join(walk(r)) or "?"
            seen[key] = seen.get(key, 0) + 1
        text = " ; ".join(c + (f" (×{n})" if n > 1 else "") for c, n in seen.items())
        lines.append([name, task, f"{len(failed)}/{len(recs)}", text])
    return lines


def handoffs(records: list[dict]) -> list[list[str]]:
    lines = []
    for r in records:
        h = r.get("handoff")
        if not h:
            continue
        q = (h["fields"].get("question") or "").replace("\n", " ")
        state = (_("complete") if h["complete"]
                 else (_("incomplete") if h["valid"] else _("malformed")))
        lines.append([variant(r), r["task"], str(r.get("run", 0) + 1), h["source"],
                       str(h["attempt"]), state + (_(", truncated") if h.get("truncated") else ""),
                       q[:70] + ("…" if len(q) > 70 else "")])
    return lines


def calibration(records: list[dict]) -> list[list[str]]:
    """For each configuration with handoff: flagged or silent failures."""
    groups: dict[str, list[dict]] = defaultdict(list)
    for r in records:
        if "handoff" in r.get("variant", []):
            groups[variant(r)].append(r)
    lines = []
    for name, recs in sorted(groups.items()):
        failed = [r for r in recs if not r["passed"]]
        flagged = [r for r in failed if r.get("handoff")]
        spontaneous = [r for r in flagged if r["handoff"]["source"] == "model"]
        full_all = [r for r in flagged if r["handoff"]["complete"]]
        lines.append([name, str(len(recs)), str(len(failed)), str(len(flagged)),
                       str(len(spontaneous)), str(len(failed) - len(flagged)),
                       pct(len(full_all), len(flagged)) if flagged else None])
    return lines


def build(records: list[dict], *, markdown: bool = True, with_traps: bool = False) -> str:
    parts = [caption(_("Model comparison"), 1, markdown=markdown)]
    ids = traps()
    all_items = records
    if ids and not with_traps:
        records = [r for r in records if r.get("task") not in ids]
        parts.append(_("Excluding trap tasks ({ids}): counted apart at the end of the "
                       "report; --with-traps to include them.").format(ids=", ".join(ids)))
    dup = duplicates(records)
    if dup:
        parts.append(_("Warning: {n} configuration/task/run/seed key(s) recorded in two "
                       "files of the same day are counted twice: {keys}").format(
                           n=len(dup),
                           keys="; ".join(dup[:10]) + (" …" if len(dup) > 10 else "")))
    for family, headers, lines in tables(records):
        parts += [caption(_("Family: {family}").format(family=family), 2, markdown=markdown),
                  table(headers, lines, markdown=markdown)]
    parts += [caption(_("Failure causes"), 2, markdown=markdown),
              table([_("Model"), _("Task"), _("Failures"), _("Path of the attempts")],
                      failures(records) or [[None] * 4], markdown=markdown)]
    failed = [r for r in records if not r["passed"]]
    broken = [r for r in failed if is_broken_format(r)]
    if broken:
        names = sorted({variant(r) for r in broken})
        parts.append(_("Format broken after an applicable attempt: {n} failure(s) out of "
                       "{total} ({names}). These failures are classed \"format\" but were "
                       "first blocked by a check.").format(
                           n=len(broken), total=len(failed), names=", ".join(names)))
    if any(r.get("handoff") for r in records):
        parts += [caption(_("Handoffs"), 2, markdown=markdown),
                  table([_("Configuration"), _("Trials"), _("Failures"), _("Flagged"),
                             _("of which spontaneous"), _("Silent"), _("Complete blocks")],
                            calibration(records),
                          markdown=markdown),
                  table([_("Configuration"), _("Task"), _("Pass"), _("Source"), _("Attempt"),
                             _("Block"), _("Question")], handoffs(records),
                            markdown=markdown)]
    if ids:
        parts += [caption(_("Trap tasks"), 2, markdown=markdown),
                  "\n".join(f"- {t}: {reason}" for t, reason in ids.items()),
                  table([_("Model")] + list(ids), traps_table(all_items, ids) or [[None] * (len(ids) + 1)],
                          markdown=markdown)]
    return "\n\n".join(parts) + "\n"

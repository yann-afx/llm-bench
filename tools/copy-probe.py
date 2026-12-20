#!/usr/bin/env python3
"""Exact-copy probe: does a model (or an engine) copy lines of a long file exactly?

It generates a synthetic legacy-style PHP class (deterministic from a seed, nothing private),
grown to a target prompt size, and asks for search/replace edits on five methods spread
across the file, with the bench's own "blocks" prompt. It then measures, per SEARCH part,
whether it is found in the file character for character, and classifies the misses:

  lastline-cut  the SEARCH part matches the file except its last line, which stops early
                (e.g. a method signature cut right after the method name)
  diverge       the SEARCH part leaves the file at some inner line
  empty         no block in the answer

Two variants:
  signature  add a parameter at the end of five method signatures
  tail       as extract, in a file without docblocks ("// STATIC" lines between methods),
             each SEARCH part starting at the repeated code and extended downwards
  extract    move the query-and-fetch code of five methods into a new method; that code is
             identical in every listing method, so each SEARCH part needs context lines
             (the case where a long-context engine bug showed: the next method's signature
             cut after its name)

Usage:
  tools/copy-probe.py run --model NAME [--sizes 2000,4000,...] [--files 3] [--seeds 2]
  tools/copy-probe.py show FILE.php --size 8000 --file 1      # write one generated file
  tools/copy-probe.py summary [results/copy-probe/*/*.jsonl]

Results: results/copy-probe/<model>/<stamp>.jsonl, one line per request.
"""
from __future__ import annotations

import argparse
import glob
import json
import random
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from benchlib import client, edits  # noqa: E402
from benchlib.runner import SYSTEM_BLOCKS  # noqa: E402

ENTITIES = ["Document", "Folder", "Invoice", "Customer", "Order", "Product", "Supplier",
            "Contract", "Ticket", "Project", "Report", "Message", "Payment", "Shipment",
            "Category", "Domain", "Version", "Comment", "Attachment", "Account"]
FIELDS = ["Domain", "Category", "Owner", "Status", "Date", "Folder", "Project", "Author",
          "Label", "Type", "Group", "Site", "Region", "Period", "Language", "Tag"]
TABLES = {e: e.lower() + "s" for e in ENTITIES}
CHARS_PER_TOKEN = 3.4   # rough, for PHP of this style; the real count comes from the server


def _snake(s: str) -> str:
    return "".join("_" + c.lower() if c.isupper() else c for c in s).lstrip("_")


def list_method(rng: random.Random, ent: str, fields: list[str], used: set[str],
                docblocks: bool = True) -> tuple[str, str]:
    """A static listing method in the style of an old PHP data-access class."""
    name = f"list{ent}sBy" + "And".join(fields)
    while name in used:
        name += rng.choice(["Ex", "Full", "All", "Visible"])
    used.add(name)
    args = ", ".join(f"&${_snake(f)}" for f in fields)
    table = TABLES[ent]
    doc = ["    /**", f"     * List the {ent.lower()}s of the given " +
           " and ".join(f.lower() for f in fields) + ".", "     *",
           "     * @param $connection", "     * @param $user"]
    doc += [f"     * @param ${_snake(f)}" for f in fields]
    doc += ["     * @param $order", "     * @param $start", "     * @param $limit",
            "     * @return array", "     */"]
    where = " AND ".join(f"{table}.{_snake(f)}_id = \" . intval(${_snake(f)}->getId()) . \""
                         for f in fields)
    body = [
        f"    public static function {name}(&$connection, &$user, {args}, $order = \"\", $start = 0, $limit = 0)",
        "    {",
        f"        $sql = \"SELECT {table}.* FROM {table}\"",
        f"            . \" WHERE {where}\"",
        f"            . \" AND {table}.deleted = 0\";",
        "        if (!$user->isAdmin()) {",
        f"            $sql .= \" AND {table}.owner_id = \" . intval($user->getId());",
        "        }",
        "        if ($order != \"\") {",
        "            $sql .= \" ORDER BY \" . $connection->escape($order);",
        "        }",
        "        if ($limit > 0) {",
        "            $sql .= \" LIMIT \" . intval($start) . \", \" . intval($limit);",
        "        }",
        "        $connection->execute($sql);",
        "",
        "        $result = array();",
        "        while ($row = $connection->fetchAssoc()) {",
        "            $result[] = $row;",
        "        }",
        "",
        "        return $result;",
        "    }",
    ]
    if not docblocks:
        doc = ["// STATIC"]
    return name, "\n".join(doc + body)


def other_method(rng: random.Random, ent: str, used: set[str], docblocks: bool = True) -> str:
    verb = rng.choice(["update", "check", "count", "export", "archive", "rename", "touch"])
    fld = rng.choice(FIELDS)
    name = f"{verb}{fld}"
    while name in used:
        name += rng.choice(["Now", "Safe", "Again", "Once"])
    used.add(name)
    col = _snake(fld)
    doc = (["    /**", f"     * {verb.capitalize()} the {fld.lower()} of this {ent.lower()}.",
            "     *", "     * @param $connection", "     * @return bool", "     */"]
           if docblocks else [])
    return "\n".join(doc + [
        f"    public function {name}(&$connection)",
        "    {",
        f"        if (empty($this->{col})) {{",
        "            return false;",
        "        }",
        f"        $sql = \"UPDATE {TABLES[ent]} SET {col}_at = NOW() WHERE id = \" . intval($this->id);",
        "        $connection->execute($sql);",
        "",
        "        return $connection->affectedRows() > 0;",
        "    }",
    ])


def generate(size_tokens: int, file_seed: int, docblocks: bool = True) -> tuple[str, list[str]]:
    """PHP class of about `size_tokens` tokens; returns (source, the 5 target methods)."""
    rng = random.Random(file_seed * 1000 + size_tokens)
    ent = rng.choice(ENTITIES)
    used: set[str] = set()
    head = ["<?php", "", f"class {ent}", "{",
            "    public $id;", "    public $name;", "    public $owner_id;", "    public $deleted;", "",
            f"    public function __construct($id = 0)", "    {", "        $this->id = $id;", "    }", ""]
    methods: list[tuple[str | None, str]] = []
    budget = size_tokens * CHARS_PER_TOKEN - 1200   # the instructions and system prompt
    total = sum(len(l) + 1 for l in head)
    while total < budget:
        if rng.random() < 0.6:
            k = rng.choice([1, 1, 2, 2, 3])
            name, src = list_method(rng, rng.choice(ENTITIES), rng.sample(FIELDS, k), used, docblocks)
            methods.append((name, src))
        else:
            methods.append((None, other_method(rng, ent, used, docblocks)))
        total += len(methods[-1][1]) + 2
    lists = [i for i, (n, _) in enumerate(methods) if n]
    while len(lists) < 5:   # small files: make sure there are five listing methods
        name, src = list_method(rng, rng.choice(ENTITIES), rng.sample(FIELDS, 1), used, docblocks)
        methods.append((name, src))
        lists = [i for i, (n, _) in enumerate(methods) if n]
    # five targets spread over the file: quantiles of the listing methods
    picks = sorted({lists[round(q * (len(lists) - 1))] for q in (0.05, 0.3, 0.5, 0.7, 0.95)})
    j = 0
    while len(picks) < 5:
        if lists[j] not in picks:
            picks = sorted(picks + [lists[j]])
        j += 1
    targets = [methods[i][0] for i in picks]
    src = "\n".join(head) + "\n" + "\n\n".join(m for _, m in methods) + "\n}\n"
    return src, targets


def instructions(variant: str, targets: list[str]) -> str:
    names = ", ".join(f"`{t}`" for t in targets)
    if variant == "signature":
        return (f"Add a last parameter `$probe = null` to the signature of each of these five "
                f"static methods: {names}. Change nothing else.")
    tail = ""
    if variant == "tail":
        tail = (" Each SEARCH part must begin with the line `        $connection->execute($sql);`"
                " of the method; as that code is the same in every listing method, extend the"
                " SEARCH part downwards (never upwards) just until it is unique in the file.")
    return (f"The five static methods {names} each end with the same code: from "
            "`$connection->execute($sql);` to the `return $result;` that follows. Add a "
            "private static method `fetchItems(&$connection, $sql)` at the end of the class "
            "that runs this code, and replace the code in each of these five methods (and "
            "only these five) by `return self::fetchItems($connection, $sql);`. Change "
            "nothing else." + tail)


def classify(original: str, answer: str) -> list[str]:
    ol = original.splitlines()
    out = []
    blocks = edits.BLOCK_RE.findall(answer)
    if not blocks:
        return ["empty"]
    for search, _ in blocks:
        if search in original:
            out.append("ok")
            continue
        sl = search.splitlines()
        best, at = 0, None
        for k in range(len(ol)):
            j = 0
            while j < len(sl) and k + j < len(ol) and ol[k + j] == sl[j]:
                j += 1
            if j > best:
                best, at = j, k
        if at is not None and best == len(sl) - 1 and at + best < len(ol) \
                and ol[at + best].startswith(sl[best]) and sl[best].strip():
            out.append("lastline-cut")
        elif at is not None and best == len(sl):
            out.append("ok-sequence")   # present, but only once earlier blocks are not applied
        else:
            out.append("diverge")
    return out


def check(variant: str, original: str, answer: str, targets: list[str]) -> tuple[bool, str]:
    res = edits.apply_blocks(original, answer)
    if res.content is None:
        return False, res.error or "not applied"
    new = res.content
    with tempfile.NamedTemporaryFile("w", suffix=".php", delete=False) as f:
        f.write(new)
    lint = subprocess.run(["php", "-l", f.name], capture_output=True, text=True)
    Path(f.name).unlink()
    if lint.returncode:
        return False, "php -l: " + lint.stdout.strip().splitlines()[0][:120]
    if variant == "signature":
        for t in targets:
            if f"function {t}(" not in new or "$probe = null)" not in new.split(f"function {t}(")[1].split("\n")[0]:
                return False, f"signature of {t} not changed"
        if new.count("$probe = null") != 5:
            return False, f"{new.count('$probe = null')} signatures changed, expected 5"
    else:
        if "function fetchItems(" not in new:
            return False, "no fetchItems method"
        for t in targets:
            body = new.split(f"function {t}(")[1].split("\n    }\n")[0]
            if "self::fetchItems(" not in body:
                return False, f"{t} does not call fetchItems"
    return True, ""


def cmd_run(a) -> None:
    client.PROFILE = client.PROFILES["neutral"]
    sizes = [int(s) for s in a.sizes.split(",")]
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out = ROOT / "results" / "copy-probe" / a.model / f"{stamp}.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    variants = a.variants.split(",")
    total = len(sizes) * a.files * a.seeds * len(variants)
    n = 0
    for size in sizes:
        for fs in range(1, a.files + 1):
            gen = {True: generate(size, fs, True), False: generate(size, fs, False)}
            for variant in variants:
                src, targets = gen[variant != "tail"]
                msgs = [{"role": "system", "content": SYSTEM_BLOCKS},
                        {"role": "user", "content":
                            f"Instructions:\n{instructions(variant, targets)}\n\n"
                            f"File to change: `src/{src.split('class ')[1].split()[0]}.php`\n```\n{src}```"}]
                for seed in range(1, a.seeds + 1):
                    n += 1
                    c = client.chat(a.base_url, a.model, msgs, temperature=a.temperature,
                                    max_tokens=a.max_tokens, seed=seed, extra=None)
                    kinds = classify(src, c.text) if not c.error else ["error"]
                    ok, why = check(variant, src, c.text, targets) if not c.error else (False, c.error)
                    rec = {"model": a.model, "size": size, "file": fs, "variant": variant,
                           "seed": seed, "prompt_tokens": c.prompt_tokens,
                           "completion_tokens": c.completion_tokens, "finish": c.finish_reason,
                           "wall_s": round(c.wall_s, 1), "gen_tps": c.gen_tps,
                           "blocks": kinds, "passed": ok, "why": why, "answer": c.text}
                    with out.open("a") as f:
                        f.write(json.dumps(rec) + "\n")
                    bad = [k for k in kinds if k not in ("ok",)]
                    print(f"[{n}/{total}] size {size} file {fs} {variant:9} seed {seed}: "
                          f"{'passed' if ok else 'failed'} · {len(kinds) - len(bad)}/{len(kinds)} exact"
                          f"{' · ' + ','.join(bad) if bad else ''} · {c.prompt_tokens} tok in · "
                          f"{c.wall_s:.0f} s{(' · ' + why) if why else ''}", flush=True)
    print(f"results: {out}")


def cmd_summary(a) -> None:
    files = a.files or sorted(glob.glob(str(ROOT / "results/copy-probe/*/*.jsonl")))
    rows: dict = {}
    for fn in files:
        for line in open(fn):
            r = json.loads(line)
            key = (r["model"], r["variant"], r["size"])
            s = rows.setdefault(key, {"n": 0, "passed": 0, "blocks": 0, "exact": 0, "cut": 0,
                                      "diverge": 0, "empty": 0, "tok": 0})
            s["n"] += 1
            s["passed"] += r["passed"]
            s["tok"] = r["prompt_tokens"] or s["tok"]
            for k in r["blocks"]:
                s["blocks"] += 1
                s["exact"] += k in ("ok", "ok-sequence")
                s["cut"] += k == "lastline-cut"
                s["diverge"] += k == "diverge"
                s["empty"] += k in ("empty", "error")
    print(f"{'model':48} {'variant':9} {'size':>6} {'tok in':>6} {'passed':>7} {'exact blocks':>13} {'cut':>4} {'div':>4} {'empty':>5}")
    for (m, v, size), s in sorted(rows.items()):
        print(f"{m[:48]:48} {v:9} {size:>6} {s['tok']:>6} {s['passed']:>3}/{s['n']:<3} "
              f"{s['exact']:>6}/{s['blocks']:<6} {s['cut']:>4} {s['diverge']:>4} {s['empty']:>5}")


def cmd_show(a) -> None:
    src, targets = generate(a.size, a.file)
    Path(a.out).write_text(src)
    print(f"{a.out}: {len(src)} chars, targets {targets}")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--model", required=True)
    r.add_argument("--base-url", default="http://localhost:8080/v1")
    r.add_argument("--sizes", default="2000,4000,8000,12000,16000,24000")
    r.add_argument("--files", type=int, default=3)
    r.add_argument("--seeds", type=int, default=2)
    r.add_argument("--variants", default="signature,extract,tail")
    r.add_argument("--temperature", type=float, default=0.15)
    r.add_argument("--max-tokens", type=int, default=8192)
    r.set_defaults(fn=cmd_run)
    s = sub.add_parser("summary")
    s.add_argument("files", nargs="*")
    s.set_defaults(fn=cmd_summary)
    sh = sub.add_parser("show")
    sh.add_argument("out")
    sh.add_argument("--size", type=int, default=8000)
    sh.add_argument("--file", type=int, default=1)
    sh.set_defaults(fn=cmd_show)
    a = p.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()

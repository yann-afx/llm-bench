"""Discovery: models and engines you have not tried yet, found by topic rather than by name.

The tool watch (benchlib/watch.py) follows what you already know. Discovery looks wider,
the way a social feed would, but at the sources: the trending and recent models of Hugging
Face, recent repositories on GitHub, and RSS/Atom feeds (a forum, a blog, a Bluesky
profile). It keeps what fits your machine and your rules, sets aside the noise with a
reason, and reports each find once. Your agent (AGENTS.md, "Tool watch") then judges the
candidates and prepares a trial for the ones worth it.

In watch.toml:

    [machine]                    # what a model must fit
    vram_gb = 12
    ram_gb = 15
    min_bits = 4                 # lowest quantization you accept
    dense_max_gb = 12            # largest dense model at min_bits
    moe_max_gb = 28              # largest mixture of experts at min_bits (experts in RAM)
    min_params_b = 3             # smaller models are not worth the bench

    [discover.models]            # Hugging Face
    source = "hf-models"
    sort = ["trendingScore", "createdAt"]   # both lists are read
    pipeline = "text-generation"
    days = 21                    # ignore repositories older than this
    min_likes = 20
    exclude = ["uncensored", "abliterated", "heretic", "roleplay", "nsfw"]
    known = ["Qwen/Qwen4-35B-A3B"]          # families already tried (the watch adds its own)

    [discover.engines]           # GitHub
    source = "github-search"
    queries = ["llm inference engine", "gguf inference", "moe offload gpu"]
    days = 30
    min_stars = 50
    exclude = ["apple silicon", "trainium", "intel arc", "dgx"]   # not your hardware

    [discover.localllama]
    source = "feed"
    url = "https://www.reddit.com/r/LocalLLaMA/new/.rss"
    keywords = ["gguf", "moe", "inference", "quant", "llama.cpp", "12gb", "3060"]

A Hugging Face model is grouped under its family (the root of its base_model chain): a new
family is a model you have not tried; a derivative of a known family (a new quantization,
a fine-tune) is reported apart. Size is estimated from the parameter count at `min_bits`
(plus 10 % for embeddings and scales); a mixture of experts is recognised by its tags or
an `A<n>B` name.
"""
from __future__ import annotations

import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable

from .i18n import _

SOURCES = ("hf-models", "github-search", "feed")
DEFAULT_EXCLUDE = ["uncensored", "abliterated", "heretic", "roleplay", "nsfw", "erotic"]
MOE_TAGS = {"moe", "mixture-of-experts"}
MOE_NAME = re.compile(r"[-_ ]A\d+(\.\d+)?B\b", re.I)
PARAMS_NAME = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)B\b", re.I)
HF_LIMIT = 100


class DiscoverError(Exception):
    pass


@dataclass
class Find:
    source: str                 # name of the [discover.X] section
    id: str                     # repository, or entry link
    title: str
    url: str
    kind: str = ""              # new-family | derivative | engine | post
    family: str = ""
    params_b: float | None = None
    moe: bool = False
    size_gb: float | None = None
    likes: int | None = None
    date: str = ""
    verdict: str = "candidate"  # candidate | set-aside
    why: str = ""               # reason of a set-aside, or what makes it a candidate


def check(data: dict) -> None:
    for name, d in data.get("discover", {}).items():
        if d.get("source") not in SOURCES:
            raise DiscoverError(_("discover {name}: source must be one of {sources}").format(
                name=name, sources=", ".join(SOURCES)))
        if d["source"] == "feed" and not d.get("url"):
            raise DiscoverError(_("discover {name}: key {key} is missing").format(
                name=name, key="url"))
        if d["source"] == "github-search" and not d.get("queries"):
            raise DiscoverError(_("discover {name}: key {key} is missing").format(
                name=name, key="queries"))


# ── sizes and fit ─────────────────────────────────────────────────────────────────────

def params_of(model: dict) -> float | None:
    """Billions of parameters: safetensors or GGUF metadata, else the name (`27B`)."""
    for key in ("safetensors", "gguf"):
        total = (model.get(key) or {}).get("total")
        if total:
            return total / 1e9
    found = PARAMS_NAME.findall(model.get("id", "").split("/")[-1])
    # "35B-A3B": the first number is the total, the A-number the active part.
    return float(found[0]) if found else None


def is_moe(model: dict) -> bool:
    return bool(MOE_TAGS & set(model.get("tags", []))) or bool(MOE_NAME.search(model.get("id", "")))


def size_at(params_b: float, bits: float) -> float:
    return params_b * bits / 8 * 1.1


def fit(machine: dict, params_b: float | None, moe: bool) -> tuple[bool, str, float | None]:
    """(fits, reason, estimated size in GB at min_bits)."""
    if params_b is None:
        return True, _("size unknown"), None
    bits = float(machine.get("min_bits", 4))
    size = size_at(params_b, bits)
    if params_b < float(machine.get("min_params_b", 0)):
        return False, _("too small ({p:.1f}B)").format(p=params_b), size
    limit = float(machine.get("moe_max_gb" if moe else "dense_max_gb", 1e9))
    if size > limit:
        return False, _("too big: ~{s:.0f} GB at {b:g} bits, limit {l:g} GB").format(
            s=size, b=bits, l=limit), size
    return True, "", size


# ── Hugging Face ──────────────────────────────────────────────────────────────────────

def _base_models(model: dict) -> list[str]:
    base = (model.get("cardData") or {}).get("base_model")
    if isinstance(base, str):
        return [base]
    return [b for b in base or [] if isinstance(b, str)]


def family_of(model_id: str, models: dict[str, dict], fetch, cache: dict) -> str:
    """Root of the base_model chain (at most 4 steps), cached in `cache`."""
    seen = []
    current = model_id
    for _step in range(4):
        if current in cache:
            root = cache[current]
            break
        m = models.get(current)
        if m is None:
            try:
                m = fetch(f"https://huggingface.co/api/models/{current}?expand[]=cardData", {})
            except Exception:
                m = {}
        bases = _base_models(m)
        seen.append(current)
        if not bases or bases[0] == current:
            root = current
            break
        current = bases[0]
    else:
        root = current
    for s in seen:
        cache[s] = root
    return root


def hf_models(name: str, d: dict, machine: dict, known: set[str], fetch,
              cache: dict, today: datetime) -> list[Find]:
    exclude = [w.lower() for w in d.get("exclude", DEFAULT_EXCLUDE)]
    oldest = today - timedelta(days=int(d.get("days", 21)))
    min_likes = int(d.get("min_likes", 0))
    sorts = d.get("sort", ["trendingScore", "createdAt"])
    models: dict[str, dict] = {}
    for sort in [sorts] if isinstance(sorts, str) else sorts:
        query = {"sort": sort, "direction": -1, "limit": HF_LIMIT,
                 "pipeline_tag": d.get("pipeline", "text-generation")}
        url = "https://huggingface.co/api/models?" + urllib.parse.urlencode(query) + "".join(
            f"&expand[]={e}" for e in ("createdAt", "likes", "safetensors", "gguf", "tags", "cardData"))
        for m in fetch(url, {}):
            models.setdefault(m["id"], m)
    finds = []
    known_lower = {k.lower() for k in known}
    for mid, m in models.items():
        created = m.get("createdAt") or ""
        f = Find(name, mid, mid, f"https://huggingface.co/{mid}", likes=m.get("likes"),
                 date=created[:10], moe=is_moe(m), params_b=params_of(m))
        try:
            when = datetime.fromisoformat(created.replace("Z", "+00:00"))
        except ValueError:
            when = today
        if when < oldest:
            continue
        if (f.likes or 0) < min_likes:
            continue
        f.family = family_of(mid, models, fetch, cache)
        if f.params_b is None and f.family != mid:
            fam = models.get(f.family) or {}
            f.params_b = params_of(fam) or params_of({"id": f.family})
            f.moe = f.moe or is_moe(fam) or is_moe({"id": f.family})
        f.kind = "derivative" if f.family.lower() in known_lower else "new-family"
        word = next((w for w in exclude if w in mid.lower()), None)
        ok, why, f.size_gb = fit(machine, f.params_b, f.moe)
        if word:
            f.verdict, f.why = "set-aside", _("excluded word: {w}").format(w=word)
        elif not ok:
            f.verdict, f.why = "set-aside", why
        else:
            f.why = why
        finds.append(f)
    return finds


# ── GitHub and feeds ──────────────────────────────────────────────────────────────────

def github_search(name: str, d: dict, fetch, headers: dict, today: datetime) -> list[Find]:
    since = (today - timedelta(days=int(d.get("days", 30)))).date().isoformat()
    stars = int(d.get("min_stars", 20))
    exclude = [w.lower() for w in d.get("exclude", [])]
    finds, seen = [], set()
    for q in d["queries"]:
        url = "https://api.github.com/search/repositories?" + urllib.parse.urlencode(
            {"q": f"{q} created:>={since} stars:>={stars}", "sort": "stars", "order": "desc",
             "per_page": 20})
        for r in fetch(url, headers).get("items", []):
            if r["full_name"] in seen:
                continue
            seen.add(r["full_name"])
            text = f"{r['full_name']}: {r.get('description') or ''}"
            f = Find(name, r["full_name"], text[:200], r["html_url"], kind="engine",
                     likes=r.get("stargazers_count"), date=(r.get("created_at") or "")[:10],
                     why=_("license: {l}").format(
                         l=(r.get("license") or {}).get("spdx_id") or _("none")))
            word = next((w for w in exclude if w in text.lower()), None)
            if word:
                f.verdict, f.why = "set-aside", _("excluded word: {w}").format(w=word)
            finds.append(f)
    return finds


def http_text(url: str, headers: dict) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": "llm-bench-watch", **headers})
    with urllib.request.urlopen(request, timeout=20) as response:
        return response.read().decode("utf-8", "replace")


def parse_feed(text: str) -> list[tuple[str, str, str, str]]:
    """(id, title, link, date) of the entries of an RSS 2.0 or Atom feed."""
    root = ET.fromstring(text)
    out = []
    for item in root.iter():
        tag = item.tag.split("}")[-1]
        if tag not in ("item", "entry"):
            continue
        get = {c.tag.split("}")[-1]: c for c in item}
        title = (get.get("title").text or "") if get.get("title") is not None else ""
        link_el = get.get("link")
        link = ""
        if link_el is not None:
            link = link_el.get("href") or (link_el.text or "")
        # An element without children is false: test for None, never `or`.
        first = lambda *names: next((get[n] for n in names if get.get(n) is not None), None)
        ident = first("guid", "id")
        ident = ident.text if ident is not None and ident.text else link
        date_el = first("pubDate", "updated", "published")
        out.append((ident, title.strip(), link.strip(), (date_el.text or "")[:25] if date_el is not None else ""))
    return out


def feed(name: str, d: dict, fetch_text) -> list[Find]:
    keywords = [k.lower() for k in d.get("keywords", [])]
    finds = []
    for ident, title, link, date in parse_feed(fetch_text(d["url"], {})):
        if keywords and not any(k in title.lower() for k in keywords):
            continue
        finds.append(Find(name, ident, title, link, kind="post", date=date))
    return finds


# ── all of it ─────────────────────────────────────────────────────────────────────────

def run(data: dict, state: dict, fetch, fetch_text=http_text, github_headers: dict | None = None,
        known_extra: set[str] | None = None, today: datetime | None = None
        ) -> tuple[list[Find], dict[str, str]]:
    """New finds of every [discover.X] section (each reported once: their ids are kept in
    state["discover"]), and the errors by section."""
    today = today or datetime.now(timezone.utc)
    machine = data.get("machine", {})
    disc = state.setdefault("discover", {})
    cache = disc.setdefault("_families", {})
    out, errors = [], {}
    for name, d in data.get("discover", {}).items():
        reported = set(disc.get(name, []))
        try:
            if d["source"] == "hf-models":
                known = set(d.get("known", [])) | (known_extra or set())
                finds = hf_models(name, d, machine, known, fetch, cache, today)
            elif d["source"] == "github-search":
                finds = github_search(name, d, fetch, github_headers or {}, today)
            else:
                finds = feed(name, d, fetch_text)
        except Exception as exc:          # one broken source must not stop the others
            errors[name] = str(exc) or type(exc).__name__
            continue
        new = [f for f in finds if f.id not in reported]
        disc[name] = sorted(reported | {f.id for f in finds})
        out += new
    return out, errors


KIND_ORDER = {"new-family": 0, "engine": 1, "derivative": 2, "post": 3}


def report_lines(finds: list[Find], errors: dict[str, str]) -> list[str]:
    if not finds and not errors:
        return []
    lines = ["# " + _("Discovery"), ""]
    cands = [f for f in finds if f.verdict == "candidate"]
    aside = [f for f in finds if f.verdict != "candidate"]
    titles = {"new-family": _("New model families"), "engine": _("Engines and tools"),
              "derivative": _("Derivatives of families already tried"), "post": _("Posts")}
    for kind in sorted({f.kind for f in cands}, key=lambda k: KIND_ORDER.get(k, 9)):
        lines += [f"## {titles.get(kind, kind)}", ""]
        group = sorted((f for f in cands if f.kind == kind), key=lambda f: -(f.likes or 0))
        for f in group:
            bits = []
            if f.params_b:
                bits.append(f"{f.params_b:.1f}B" + (" MoE" if f.moe else ""))
            if f.size_gb:
                bits.append(f"~{f.size_gb:.0f} GB")
            if f.likes is not None:
                bits.append(f"♥ {f.likes}" if kind != "engine" else f"★ {f.likes}")
            if f.date:
                bits.append(f.date)
            if f.family and f.family != f.id:
                bits.append(_("family {f}").format(f=f.family))
            if f.why:
                bits.append(f.why)
            lines.append(f"- [{f.title}]({f.url})" + (f" ({', '.join(bits)})" if bits else ""))
        lines.append("")
    if aside:
        reasons: dict[str, int] = {}
        for f in aside:
            key = re.sub(r"\d[\d.,~]*", "N", f.why)
            reasons[key] = reasons.get(key, 0) + 1
        lines += ["## " + _("Set aside automatically: {n}").format(n=len(aside)), ""]
        lines += [f"- {why}: {n}" for why, n in sorted(reasons.items(), key=lambda x: -x[1])]
        lines.append("")
    if errors:
        lines += ["## " + _("Sources not read"), ""]
        lines += [f"- {name}: {msg}" for name, msg in errors.items()]
        lines.append("")
    return lines

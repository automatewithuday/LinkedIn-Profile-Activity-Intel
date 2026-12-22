"""LinkedIn profile activity check: treg evidence (posts, comments, reactions) -> code-computed facts -> TypeSafe judgments.

uv run --env-file .env activity_intel.py leads.csv [--dry-run] [--limit N] [--sources posts,comments] [--free]
                                                   [--fetch-only] [--from-raw out/raw/<run>]
"""
import argparse
import csv
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote

SOURCES = {  # evidence kind -> treg endpoint id (one call per profile per source)
    "posts": "treg.linkedin.user.posts",  # routed: crawl4ai / HarvestAPI, daily free allowance with :free
    "comments": "harvestapi.linkedin.user.comments",
    "reactions": "harvestapi.linkedin.user.reactions",
}
# Fixed on purpose: output field names (active_30d, ..._count_30d) and the TypeSafe question text in
# config.toml all say 30/90 days. Making these configurable would let code and model silently disagree.
WINDOWS = {"recent": 7, "active": 30, "stale": 90}
DAY_MS = 86_400_000
FIELDS = [
    "success", "status_code", "linkedin_url", "username",
    "linkedin_outreach_ready", "outreach_ready_probability", "outreach_reason",
    "activity_status", "activity_level", "activity_confidence",
    "days_since_last_activity", "last_activity_type", "most_recent_activity_url",
    "data_quality_warning", "samples_at_cap", "rejected_evidence_count",
    "active_7d", "active_30d", "active_90d",
    "recent_activity_evidence_at", "most_recent_exact_activity_at",
    "most_recent_observed_authored_post_at", "most_recent_observed_authored_comment_at",
    "post_evidence_count", "repost_evidence_count", "comment_evidence_count", "reaction_evidence_count",
    "reaction_exact_dated_count", "reaction_lower_bound_count",
    "recent_post_evidence_count_30d", "recent_repost_evidence_count_30d", "recent_comment_evidence_count_30d",
    "recent_reaction_evidence_count_7d", "recent_reaction_evidence_count_30d",
    "recent_reaction_evidence_count_90d",
    "most_recent_post_url", "most_recent_comment_url",
    "typesafe_status_confidence", "status_matches_date_rule",
    "error", "analyzed_at",
]
_IN = re.compile(r"linkedin\.com/in/([^/?#\s\"']+)", re.I)


def username(url):
    m = _IN.search(url or "")
    return unquote(m.group(1)).lower() if m else None


def load_urls(path):
    """CSV with a linkedin_url column, or any text file with one URL per line. Deduped, order kept."""
    text = Path(path).read_text(encoding="utf-8-sig")
    rows = list(csv.DictReader(text.splitlines()))
    if rows and "linkedin_url" in rows[0]:
        lines = [r["linkedin_url"] for r in rows]
    else:
        lines = text.splitlines()
    users = dict.fromkeys(u for u in map(username, lines) if u)
    return [f"https://www.linkedin.com/in/{u}" for u in users]


# ---------- evidence (pure) ----------

def attribute(kind, items, usernames):
    """Group one actor's items by the queried profile. Returns ({username: [items]}, unattributed_count)."""
    out = {u: [] for u in usernames}
    missed = 0
    for it in items:
        if it.get("query"):  # the actor's echo of its input names the owner; never hand their item to someone else
            cands = [username(json.dumps(it["query"], ensure_ascii=False))]
        else:  # fallbacks for items without a query echo
            cands = [
                username((it.get("actor") or {}).get("linkedinUrl")) if kind != "posts" else None,
                ((it.get("repostedBy") or {}).get("publicIdentifier") or "").lower() or None,
                ((it.get("author") or {}).get("publicIdentifier") or "").lower() or None if kind == "posts" else None,
            ]
        owner = next((c for c in cands if c in out), None)
        if owner:
            out[owner].append(it)
        else:
            missed += 1
    return out, missed


def _ms_of(t, iso=None):
    """ms from a numeric timestamp, else from an ISO string; None when neither parses."""
    try:
        if t is None and iso:
            t = datetime.fromisoformat(str(iso).replace("Z", "+00:00")).timestamp() * 1000
        return float(t)
    except (TypeError, ValueError):
        return None


def reacted_at(it, now_ms=math.inf):
    """(evidence ms, exact) for a reaction. Since 2026-12-22 HarvestAPI through treg sends a real reaction time
    (createdAtTimestamp / createdAt); it is the exact date when it is strictly later than the post's date and not in the
    future. Otherwise (missing, malformed, or a copy of the post date as in the Apify-era data) the post date stands as a
    lower bound: a reaction cannot be older than the post it is on."""
    post = _ms_of(((it.get("post") or {}).get("postedAt") or {}).get("timestamp"))
    own = _ms_of(it.get("createdAtTimestamp"), it.get("createdAt"))
    if post is not None and own is not None and post < own <= now_ms + 3_600_000:
        return own, True
    return post, False


def _ts(kind, it, now_ms=math.inf):
    """Evidence timestamp in ms, or None when missing, malformed or in the future (>1h: clock-skew tolerance).
    Reactions: see reacted_at (exact reaction time when the provider gives one, else the post date as a lower bound)."""
    if kind == "comments":
        t = _ms_of(it.get("createdAtTimestamp"), it.get("createdAt"))
    elif kind == "reactions":
        t, _ = reacted_at(it, now_ms)
    else:
        t = _ms_of((it.get("postedAt") or {}).get("timestamp"))
    return t if t is not None and t <= now_ms + 3_600_000 else None


def _url(kind, it):
    return (it.get("post") or {}).get("linkedinUrl") if kind == "reactions" else it.get("linkedinUrl")


def _iso(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat(timespec="seconds") if ms else None


def build_evidence(posts, comments, reactions, now, windows=WINDOWS, caps=None):
    """-> (facts dict with LinkedPulse-style fields, evidence list for TypeSafe). caps = {kind: max items fetched}."""
    now_ms = now.timestamp() * 1000
    fetched = {"posts": len(posts), "comments": len(comments), "reactions": len(reactions)}
    # a repost is the person's own action (live data: postedAt == repostedAt) but not an authored post
    posts, reposts = [p for p in posts if not p.get("repostedBy")], [p for p in posts if p.get("repostedBy")]
    dated, rejected = {}, 0
    for k, items in (("posts", posts), ("reposts", reposts), ("comments", comments), ("reactions", reactions)):
        stamped = [(_ts(k, it, now_ms), it) for it in items]
        rejected += sum(t is None for t, _ in stamped)
        dated[k] = sorted((p for p in stamped if p[0] is not None), key=lambda p: -p[0])
    age = lambda ms: max(0.0, (now_ms - ms) / DAY_MS)  # unrounded for TypeSafe; display rounding happens below
    shown = lambda ms, up: (math.ceil(age(ms) * 10) if up else round(age(ms) * 10)) / 10  # bounds round up, never down
    within = lambda ms, days: ms is not None and now_ms - ms <= days * DAY_MS  # exact, no day rounding
    latest = {k: (v[0][0] if v else None) for k, v in dated.items()}
    newest = max((t for t in latest.values() if t), default=None)
    newest_kind = next((k for k in dated if newest and latest[k] == newest), None)
    # a reaction with a provider-supplied time later than its post is exactly dated; the rest are post-date lower bounds
    rx = [(t, it, reacted_at(it, now_ms)[1]) for t, it in dated["reactions"]]
    exact = max([latest[k] for k in ("posts", "reposts", "comments") if latest[k]] + [t for t, _, e in rx if e], default=None)
    newest_is_bound = newest_kind == "reactions" and not rx[0][2]
    r7, r30, r90 = windows["recent"], windows["active"], windows["stale"]

    facts = {
        "days_since_last_activity": shown(newest, newest_is_bound) if newest else None,  # lower-bound reaction: round up
        "last_activity_type": newest_kind[:-1] if newest_kind else None,
        "most_recent_activity_url": _url(newest_kind, dated[newest_kind][0][1]) if newest_kind else None,
        "samples_at_cap": ",".join(k for k in SOURCES if caps and fetched[k] >= caps[k]),
        "rejected_evidence_count": rejected,
        "recent_post_evidence_count_30d": sum(within(t, r30) for t, _ in dated["posts"]),
        "recent_repost_evidence_count_30d": sum(within(t, r30) for t, _ in dated["reposts"]),
        "recent_comment_evidence_count_30d": sum(within(t, r30) for t, _ in dated["comments"]),
        "active_7d": within(newest, r7),
        "active_30d": within(newest, r30),
        "active_90d": within(newest, r90),
        "recent_activity_evidence_at": _iso(newest),
        "most_recent_exact_activity_at": _iso(exact),  # newest post/repost/comment/exactly dated reaction
        "most_recent_observed_authored_post_at": _iso(latest["posts"]),
        "most_recent_observed_authored_comment_at": _iso(latest["comments"]),
        "post_evidence_count": len(dated["posts"]),
        "repost_evidence_count": len(dated["reposts"]),
        "comment_evidence_count": len(dated["comments"]),
        "reaction_evidence_count": len(dated["reactions"]),
        "reaction_exact_dated_count": sum(e for _, _, e in rx),
        "reaction_lower_bound_count": sum(not e for _, _, e in rx),
        "most_recent_post_url": dated["posts"][0][1].get("linkedinUrl") if dated["posts"] else None,
        "most_recent_comment_url": dated["comments"][0][1].get("linkedinUrl") if dated["comments"] else None,
    }
    for d, name in ((r7, "7d"), (r30, "30d"), (r90, "90d")):
        facts[f"recent_reaction_evidence_count_{name}"] = sum(within(t, d) for t, _ in dated["reactions"])
    facts["date_rule_status"] = ("no_activity_observed" if newest is None else "active" if facts["active_30d"]
                                 else "stale" if facts["active_90d"] else "inactive")

    evidence = [{"type": "post", "age_days": age(t)} for t, _ in dated["posts"]]
    evidence += [{"type": "repost", "age_days": age(t)} for t, _ in dated["reposts"]]
    evidence += [{"type": "comment", "age_days": age(t)} for t, _ in dated["comments"]]
    evidence += [{"type": "reaction", "age_days" if e else "age_days_at_most": age(t)} for t, _, e in rx]
    return facts, evidence


# ---------- fetch (treg) ----------

TREG_URL = "https://treg.to/call/"
FREE_SOURCES = ("posts",)  # treg sponsors a daily free allowance (200 calls/day) on the routed posts endpoint only
POSTED_LIMIT_DAYS = {"24h": 1, "week": 7, "month": 30}


def endpoint(kind, free=False):
    return SOURCES[kind] + (":free" if free and kind in FREE_SOURCES else "")


def estimate_cost(n, cfg, sources=tuple(SOURCES), free=False):
    """Listed treg price per call x one call per profile per source. Posts may route cheaper ($0.00099 via crawl4ai)."""
    p = cfg["prices_usd_per_call"]
    return {k: (0.0 if free and k in FREE_SOURCES else n * p[k]) for k in sources}


def call_ceiling(kind, cfg, free=False):
    """X-Treg-Route-Max-Cost for one call: the listed price (treg refuses, without charging, a route that would cost more).
    $0.001 in free mode, so a spent allowance can never fall through to a paid route."""
    return 0.001 if free else cfg["prices_usd_per_call"][kind]


def hard_cap(n, cfg, sources=tuple(SOURCES), free=False):
    """The most treg can charge for the run: every call carries its ceiling, so the cap is their sum."""
    return round(n * sum(call_ceiling(k, cfg, free) for k in sources), 6)


def treg_call(endpoint_id, params, method, max_cost_usd, token=None):
    """One treg call. REST (X-Treg-Token) when TREG_API_KEY is set, else the logged-in `treg` CLI.
    -> (result, http_status, cost_usd, call_id). HTTP errors come back as a status, never as an exception;
    429 / 5xx / transport failures are retried twice."""
    token = token or os.environ.get("TREG_API_KEY")
    for attempt in range(3):
        result, status, cost, cid = (_rest if token else _cli)(endpoint_id, params, method, max_cost_usd, token)
        if status not in (0, 429) and status < 500:
            return result, status, cost, cid
        time.sleep(2 ** attempt)
    return result, status, cost, cid


def _cli(endpoint_id, params, method, max_cost, _token):
    args = ["treg", "--json", "call", endpoint_id, "--method", method, "-H", f"X-Treg-Route-Max-Cost: {max_cost}"]
    args += ["--data", json.dumps(params)] if method == "POST" else [x for k, v in params.items() for x in ("-p", f"{k}={v}")]
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=180)
        out = json.loads(p.stdout)
    except subprocess.TimeoutExpired:
        return {"error": "treg CLI timed out"}, 0, 0.0, None
    except ValueError:
        return {"error": (p.stderr or p.stdout).strip()[-300:]}, 0, 0.0, None
    t = out.get("_treg") or {}  # the CLI envelope: {"result": <body>, "_treg": {http_status, call_id, charged_micro}}
    return out.get("result"), t.get("http_status", 0), (t.get("charged_micro") or 0) / 1e6, t.get("call_id")


def _rest(endpoint_id, params, method, max_cost, token):
    url = TREG_URL + endpoint_id + ("?" + urllib.parse.urlencode(params) if method == "GET" else "")
    headers = {"X-Treg-Token": token, "Content-Type": "application/json", "X-Treg-Route-Max-Cost": str(max_cost)}
    req = urllib.request.Request(url, data=json.dumps(params).encode() if method == "POST" else None, method=method, headers=headers)
    micro = lambda h: int((h or {}).get("x-treg-cost-micro") or 0) / 1e6
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            return json.loads(r.read().decode() or "null"), r.status, micro(r.headers), r.headers.get("x-treg-call-id")
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        try:
            result = json.loads(body)
        except ValueError:
            result = {"error": body[:300]}
        return result, e.code, micro(e.headers), (e.headers or {}).get("x-treg-call-id")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        return {"error": f"{type(e).__name__}: {e}"}, 0, 0.0, None


def _err(result, status):
    """Short message from a treg or provider error body ({"detail": {"error", "message"}} or {"error": ...})."""
    d = result.get("detail") if isinstance(result, dict) else None
    if isinstance(d, dict):
        msg = ": ".join(str(x) for x in (d.get("error"), d.get("message")) if x)
    else:
        msg = d or (result.get("error") if isinstance(result, dict) else None)
    return f"HTTP {status}: {msg or json.dumps(result, default=str)[:200]}"


def _ms(iso):
    try:
        return int(datetime.fromisoformat(str(iso).replace("Z", "+00:00")).timestamp() * 1000)
    except (TypeError, ValueError):
        return None  # compute rejects the item as undated and counts it


def map_items(kind, result, url):
    """Provider rows -> the item shape compute expects (HarvestAPI's, which the Apify actors also returned).
    Every item gets the `query` echo the actors had, so attribute() keeps matching on it."""
    u = username(url)
    if kind != "posts":  # harvestapi.linkedin.user.comments / .reactions: native shape, same as the actors' items
        return [dict(e) | {"query": {"profile": url}} for e in result.get("elements") or []]
    out = []  # treg.linkedin.user.posts: normalised rows {kind, url, posted_at, author_url, text, likes, ...}
    for p in (result.get("output") or {}).get("posts") or []:
        author = username(p.get("author_url"))
        it = dict(p) | {"query": {"targetUrl": url}, "linkedinUrl": p.get("url"),
                        "postedAt": {"timestamp": _ms(p.get("posted_at"))}, "author": {"publicIdentifier": author}}
        if p.get("kind") == "repost" or (author is not None and author != u):  # someone else's post on their feed
            it |= {"repostedBy": {"publicIdentifier": u}, "repostedAt": it["postedAt"]}
        out.append(it)
    return out


def trim(kind, items, cap, now, posted_limit=None):
    """Newest `cap` items inside the posted_limit window. treg bills per call, so this is about what the sample means
    (the statuses and the explain text assume the window), not about cost. Undated items sort last."""
    now_ms = now.timestamp() * 1000
    stamped = [(_ts(kind, it, now_ms), it) for it in items]
    if days := POSTED_LIMIT_DAYS.get(posted_limit or ""):
        stamped = [(t, it) for t, it in stamped if t is None or now_ms - t <= days * DAY_MS]
    stamped.sort(key=lambda p: -p[0] if p[0] is not None else math.inf)
    return [it for _, it in stamped[:cap]]


def fetch(call, urls, cfg, raw_dir, now, sources=tuple(SOURCES), free=False):
    """One treg call per profile per source, 5 in parallel (HarvestAPI's concurrency limit). Returns ({kind: [items]}, runs).
    runs = [{kind, profiles: [url], endpoint, max_cost_usd, call_id, http_status, cost_usd, items_returned, items_kept, error}], one per call.
    error set = that profile lacks that source: unknown, never "no activity". cost_usd is what treg reported charging."""
    f = cfg["fetch"]

    def one(kind, url):
        ep, ceiling = endpoint(kind, free), call_ceiling(kind, cfg, free)
        if kind == "posts":
            params, method = {"linkedin_handle": username(url), "limit": f["max_posts"]}, "POST"
        else:
            params, method = {"profile": url, "page": 1}, "GET"
            if kind == "comments" and f.get("posted_limit"):  # the one endpoint that filters upstream; trim() does the rest
                params["postedLimit"] = f["posted_limit"]
        entry = {"kind": kind, "profiles": [url], "endpoint": ep, "max_cost_usd": ceiling, "call_id": None,
                 "http_status": 0, "cost_usd": 0.0}
        try:
            result, status, cost, cid = call(ep, params, method, ceiling)
        except Exception as e:  # one call failing must not lose the rest
            return entry | {"error": f"{type(e).__name__}: {e}"}, []
        entry |= {"call_id": cid, "http_status": status, "cost_usd": cost}
        if status != 200 or not isinstance(result, dict) or result.get("error"):
            return entry | {"error": _err(result, status)}, []
        got = map_items(kind, result, url)
        kept = trim(kind, got, f[f"max_{kind}"], now, f.get("posted_limit"))
        return entry | {"error": None, "items_returned": len(got), "items_kept": len(kept)}, kept  # 0 returned vs 0 in window

    items, runs = {k: [] for k in SOURCES}, []
    with ThreadPoolExecutor(5) as ex:
        for entry, got in ex.map(lambda ku: one(*ku), [(k, u) for u in urls for k in sources]):
            runs.append(entry)
            items[entry["kind"]] += got
            if entry["error"]:
                print(f"[fetch] {entry['kind']} failed for {username(entry['profiles'][0])}: {entry['error']}", file=sys.stderr)
    runs += [{"kind": k, "profiles": list(urls), "endpoint": None, "error": "not fetched: source left out by --sources"}
             for k in SOURCES if k not in sources]
    raw_dir.mkdir(parents=True, exist_ok=True)
    for k, v in items.items():
        (raw_dir / f"{k}.json").write_text(json.dumps(v, default=str))
    manifest = {"profiles": urls, "collected_at": now.isoformat(timespec="seconds"), "config": cfg, "sources": list(sources),
                "free": free, "calls": sum(r["endpoint"] is not None for r in runs),
                "spent_usd": round(sum(r.get("cost_usd") or 0 for r in runs), 6), "runs": runs}
    (raw_dir / "manifest.json").write_text(json.dumps(manifest, indent=1, default=str))
    return items, runs


def load_raw(raw, urls):
    """Cached treg output for --from-raw. Profiles missing from the cache's manifest come back as failed runs."""
    items = {k: json.loads((raw / f"{k}.json").read_text()) for k in SOURCES}
    if (raw / "manifest.json").exists():
        m = json.loads((raw / "manifest.json").read_text())
        collected = set(map(username, m["profiles"]))
        missing = [u for u in urls if username(u) not in collected]
        runs = m["runs"] + [{"kind": k, "profiles": missing, "error": "not collected in this raw cache"}
                            for k in SOURCES if missing]
    else:  # cache from before manifests existed: coverage cannot be checked
        print("[from-raw] no manifest.json: cannot verify which profiles this cache covers", file=sys.stderr)
        old = json.loads((raw / "errors.json").read_text()) if (raw / "errors.json").exists() else {}
        runs = [{"kind": k, "profiles": urls, "error": e} for k, e in old.items()]
    return items, runs


# ---------- judge (TypeSafe) ----------

def build_questions(cfg):
    from typesafe_sdk import Choice, Noul, Score
    qs = {}
    for qid, q in cfg["questions"].items():
        if q["type"] == "choice":
            qs[qid] = Choice(instructions=q["instructions"], criteria=q["criteria"])
        elif q["type"] == "score":
            qs[qid] = Score(instructions=q["instructions"], criteria=q["criteria"])
        else:
            qs[qid] = Noul(instructions=q["instructions"])
    return qs


def judge(ts, questions, facts, evidence, cfg, sources_unavailable=()):
    # counts only: the date-rule status and active_* flags would hand Jev the answer
    summary = {k: v for k, v in facts.items() if "_count" in k and k != "rejected_evidence_count"}
    if sources_unavailable:
        summary["sources_unavailable"] = list(sources_unavailable)
    r = ts.system_one(state={"summary": summary, "evidence": evidence}, questions=questions,
                      model=cfg["judge"]["model"])
    def label(qid):  # score is a float position on the levels; nearest level's label
        labels = cfg["questions"][qid]["labels"]
        return labels[min(len(labels) - 1, max(0, round(r.scores[qid].score)))]

    p = r.nouls["linkedin_outreach_ready"].noul
    status = r.choices["activity_status"]
    return {
        "activity_status": status.choice,
        "typesafe_status_confidence": round(status.confidence, 3),
        "activity_level": label("activity_level"),
        "activity_confidence": label("activity_confidence"),
        "outreach_ready_probability": round(p, 3),
        "linkedin_outreach_ready": p >= cfg["judge"]["outreach_ready_threshold"],
        "status_matches_date_rule": status.choice == facts["date_rule_status"],
    }


# ---------- assemble ----------

POSTED_LIMIT_TEXT = {"24h": "in the last 24 hours", "week": "in the last 7 days", "month": "in the last 30 days"}


def explain(row, now, posted_limit=None):
    """Plain-English reason for the outreach verdict, assembled from facts + Jev answers (TypeSafe cannot write text)."""
    n, kind = row["days_since_last_activity"], row["last_activity_type"]
    if n is None:
        window = f" {POSTED_LIMIT_TEXT.get(posted_limit, posted_limit)}" if posted_limit else ""
        return (f"No public posts, comments or reactions were observed{window}, so there is no sign this person "
                f"{'has used LinkedIn recently' if posted_limit else 'uses LinkedIn'}.")
    when = "today" if n < 1 else f"{n:.0f}d ago"
    # a reaction dated by its post (no usable reaction time) never equals the newest exact date; one with a real time does
    bound = kind == "reaction" and row["most_recent_exact_activity_at"] != row["recent_activity_evidence_at"]
    last = (f"a reaction on a post from {when} (so the reaction is at most {math.ceil(n) or 1}d old)" if bound
            else f"a {kind} {when}")
    posts, reposts, comments, reacts = (row["recent_post_evidence_count_30d"], row["recent_repost_evidence_count_30d"],
                                        row["recent_comment_evidence_count_30d"], row["recent_reaction_evidence_count_30d"])
    parts = [f"{'Worth' if row['linkedin_outreach_ready'] else 'Not worth'} reaching out on LinkedIn now "
             f"(probability {row['outreach_ready_probability']:.2f}).",
             f"Status {row['activity_status']}: most recent evidence is {last}.",
             f"Last 30 days in sample: {posts} own posts, {reposts} reposts, {comments} comments, {reacts} reactions."]
    if posts:
        parts.append("Publishes their own posts.")
    elif reposts or comments or reacts:
        own = row["most_recent_observed_authored_post_at"]
        ago = f"last own post {(now - datetime.fromisoformat(own)).days}d ago" if own else "no own posts observed"
        parts.append(f"Engages with others' content rather than posting ({ago}).")
    parts.append(f"Activity level {row['activity_level']}; evidence confidence {row['activity_confidence']}"
                 + (" (the reaction date is a lower bound)." if bound else "."))
    return " ".join(parts)


def analyze(url, grouped, runs, now, cfg, ts, questions):
    u = username(url)
    row = dict.fromkeys(FIELDS) | {"linkedin_url": url, "username": u, "analyzed_at": now.isoformat(timespec="seconds"),
                                   "success": True, "status_code": 200, "data_quality_warning": False}
    try:
        return _analyze(row, u, grouped, runs, now, cfg, ts, questions)
    except Exception as e:  # one bad profile must never abort the batch
        return row | {"success": False, "status_code": 500, "data_quality_warning": True,
                      "error": f"{type(e).__name__}: {e}"}


def _analyze(row, u, grouped, runs, now, cfg, ts, questions):
    failed = {r["kind"]: r["error"] for r in runs if r.get("error") and u in map(username, r["profiles"])}
    caps = {k: cfg["fetch"][f"max_{k}"] for k in SOURCES}
    facts, evidence = build_evidence(*(grouped[k].get(u, []) for k in SOURCES), now, caps=caps)
    row |= {k: v for k, v in facts.items() if k in FIELDS}
    row["data_quality_warning"] = bool(failed) or facts["rejected_evidence_count"] > 0
    if failed:
        row |= {"success": len(failed) < len(SOURCES), "status_code": 502,
                "error": "; ".join(f"{k}: {v}" for k, v in failed.items())}
    if not evidence and failed:  # a failed fetch is "unknown", not "no activity"
        return row
    if not evidence:  # nothing to judge
        row |= {"activity_status": "no_activity_observed", "activity_level": "none",
                "activity_confidence": "low", "linkedin_outreach_ready": False}
        return row | {"outreach_reason": explain(row, now, cfg["fetch"].get("posted_limit"))}
    try:
        row |= judge(ts, questions, facts, evidence, cfg, sources_unavailable=sorted(failed))
    except Exception as e:
        return row | {"success": False, "status_code": 502, "data_quality_warning": True,
                      "error": "; ".join(filter(None, [row["error"], f"typesafe: {type(e).__name__}: {e}"]))}
    if facts["most_recent_exact_activity_at"] is None and row["activity_confidence"] == "high":
        row["activity_confidence"] = "medium"  # only reactions dated by their post, no exact date at all: documented ceiling
    return row | {"outreach_reason": explain(row, now, cfg["fetch"].get("posted_limit"))}


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("input", help="CSV with linkedin_url column, or TXT with one URL per line")
    ap.add_argument("--config", default="config.toml")
    ap.add_argument("--out", default="out")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--dry-run", action="store_true", help="print profile count, treg cost estimate and hard cap, then exit")
    ap.add_argument("--sources", default=",".join(SOURCES), help="comma list of posts,comments,reactions to fetch (default all)")
    ap.add_argument("--free", action="store_true", help="use treg's daily free allowance: posts only, :free ids, $0.001 ceiling")
    ap.add_argument("--fetch-only", action="store_true", help="fetch and save raw data, skip TypeSafe (judge later with --from-raw)")
    ap.add_argument("--from-raw", help="re-judge cached treg output from out/raw/<run> without calling treg")
    a = ap.parse_args()

    cfg = tomllib.loads(Path(a.config).read_text())
    urls = load_urls(a.input)[:a.limit]
    if not urls:
        sys.exit("no LinkedIn /in/ URLs found in input")
    sources = tuple(FREE_SOURCES) if a.free else tuple(s for s in SOURCES if s in a.sources.split(","))
    if not sources:
        sys.exit(f"--sources must name at least one of {', '.join(SOURCES)}")
    if not a.from_raw:
        est, cap = estimate_cost(len(urls), cfg, sources, a.free), hard_cap(len(urls), cfg, sources, a.free)
        print(f"{len(urls)} profiles x {len(sources)} sources = {len(urls) * len(sources)} treg calls | "
              f"est. ${sum(est.values()):.4f} ({', '.join(f'{k} ${v:.4f}' for k, v in est.items())}) | hard cap ${cap:.4f} "
              f"(every call carries X-Treg-Route-Max-Cost; treg refuses, without charging, a call that would cost more)",
              file=sys.stderr)
    if a.dry_run:
        return
    if not a.fetch_only and not os.environ.get("TYPESAFE_API_KEY"):
        sys.exit("TYPESAFE_API_KEY not set (put it in .env and run with: uv run --env-file .env ...), or pass --fetch-only")

    now = datetime.now(timezone.utc)
    run_id = now.strftime("%Y%m%d-%H%M%S")
    out = Path(a.out)
    if a.from_raw:
        items, runs = load_raw(Path(a.from_raw), urls)
    else:
        if not os.environ.get("TREG_API_KEY") and not shutil.which("treg"):
            sys.exit("TREG_API_KEY not set and no `treg` CLI on PATH (put the key in .env, or install the CLI and `treg login`)")
        items, runs = fetch(treg_call, urls, cfg, out / "raw" / run_id, now, sources, a.free)
        calls = [r for r in runs if r.get("endpoint")]
        print(f"[fetch] {len(calls)} treg calls, {sum(bool(r['error']) for r in calls)} failed, "
              f"treg charged ${sum(r['cost_usd'] for r in calls):.6f} | raw + manifest in {out / 'raw' / run_id}", file=sys.stderr)
        if a.fetch_only:
            return

    users = [username(u) for u in urls]
    grouped = {}
    for k in SOURCES:
        grouped[k], missed = attribute(k, items[k], users)
        if missed:
            print(f"[attribute] {missed}/{len(items[k])} {k} items matched no input profile", file=sys.stderr)

    from typesafe_sdk import TypeSafeClient
    with TypeSafeClient() as ts, ThreadPoolExecutor(cfg["judge"]["workers"]) as ex:
        questions = build_questions(cfg)
        rows = list(ex.map(lambda url: analyze(url, grouped, runs, now, cfg, ts, questions), urls))

    out.mkdir(parents=True, exist_ok=True)
    (out / f"{run_id}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    with open(out / f"{run_id}.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)
    by = {}
    for r in rows:
        by[r["activity_status"]] = by.get(r["activity_status"], 0) + 1
    flagged = sum(r["data_quality_warning"] for r in rows)
    print(f"wrote {out / run_id}.jsonl + .csv | {by} | {flagged} rows flagged for review", file=sys.stderr)


if __name__ == "__main__":
    main()

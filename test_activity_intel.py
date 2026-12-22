import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

from activity_intel import (FREE_SOURCES, SOURCES, FIELDS, WINDOWS, analyze, attribute, build_evidence, call_ceiling,
                            endpoint, estimate_cost, explain, fetch, hard_cap, load_raw, load_urls, map_items, treg_call,
                            trim, username)

NOW = datetime(2026, 9, 22, tzinfo=timezone.utc)
WIN = WINDOWS
CFG = {"fetch": {"max_posts": 5, "max_comments": 5, "max_reactions": 10, "posted_limit": "month"},
       "prices_usd_per_call": {"posts": 0.004, "comments": 0.004, "reactions": 0.004},
       "judge": {"model": "jev-latest", "outreach_ready_threshold": 0.5, "workers": 1},
       "questions": {"activity_level": {"labels": ["minimal", "low", "moderate", "high"]},
                     "activity_confidence": {"labels": ["low", "medium", "high"]}}}
EMPTY = {k: {} for k in SOURCES}
ms = lambda days: int((NOW - timedelta(days=days)).timestamp() * 1000)

post = lambda days, who="jane": {"type": "post", "linkedinUrl": f"https://lnkd/p{days}",
                                 "author": {"publicIdentifier": who}, "postedAt": {"timestamp": ms(days)}}
comment = lambda days, who="jane": {"linkedinUrl": f"https://lnkd/c{days}", "createdAtTimestamp": ms(days),
                                    "actor": {"linkedinUrl": f"https://www.linkedin.com/in/{who}?miniProfileUrn=x"}}
reaction = lambda days, who="jane": {"action": "likes this", "actor": {"linkedinUrl": f"https://www.linkedin.com/in/{who}?x=1"},
                                     "post": {"linkedinUrl": f"https://lnkd/rp{days}", "author": {"publicIdentifier": "someone-else"},
                                              "postedAt": {"timestamp": ms(days)}}}  # no reaction time: dated by the post
reacted = lambda post_days, days, who="jane": reaction(post_days, who) | {"createdAtTimestamp": ms(days), "createdAt": iso(days)}


class FakeTS:
    """Fixed TypeSafe answers; records the state it was sent."""
    def __init__(self, status="active", level=3.0, conf=2.0, noul=0.9, raise_=None):
        self.a, self.raise_, self.seen = (status, level, conf, noul), raise_, {}

    def system_one(self, state, questions, model):
        if self.raise_:
            raise self.raise_
        self.seen.update(state=state, model=model)
        s, l, c, n = self.a
        return NS(choices={"activity_status": NS(choice=s, confidence=0.9)},
                  scores={"activity_level": NS(score=l), "activity_confidence": NS(score=c)},
                  nouls={"linkedin_outreach_ready": NS(noul=n)})


def iso(days):
    return (NOW - timedelta(days=days)).isoformat().replace("+00:00", "Z")


# a row of treg.linkedin.user.posts output.posts, as served live by crawl4ai on 2026-12-22
rpost = lambda days, author="jane", kind="post": {"author": "Jane", "author_url": f"https://www.linkedin.com/in/{author}",
                                                   "author_headline": "x", "author_avatar": None, "kind": kind, "likes": 3, "comments": 0,
                                                   "reposts": None, "media": None, "posted_at": iso(days), "text": "hello",
                                                   "url": f"https://www.linkedin.com/feed/update/urn:li:activity:{days}/"}
treg_posts = lambda *rows: {"output": {"posts": list(rows)}, "raw": {"tool": "linkedin-profile-posts", "rows": list(rows)},
                            "_treg": {"served_by": "crawl4ai.linkedin.user.posts", "outcome": "hit", "charged_micro": 0}}
# a HarvestAPI body (harvestapi.linkedin.user.comments / .reactions): same item shape the Apify actors returned, no query echo
harvest = lambda *rows: {"pagination": {"totalElements": len(rows), "totalPages": 1, "pageNumber": 1, "pageSize": 100},
                         "elements": [{k: v for k, v in r.items() if k != "query"} for r in rows], "status": 200}
OK = lambda body, cost=0.004: (body, 200, cost, "sf1_call")
REFUSED = ({"detail": {"error": "route_max_cost_exceeded", "message": "no route within X-Treg-Route-Max-Cost"}}, 402, 0.0, "sf1_refused")
NOT_SPONSORED = ({"detail": {"error": "sponsored_not_offered", "endpoint_id": "harvestapi.linkedin.user.comments",
                             "message": "harvestapi.linkedin.user.comments is not a sponsored endpoint on this deployment."}}, 400, 0.0, "sf1_ns")


class FakeTreg:
    """Stands in for treg_call: (endpoint, params, method, max_cost) -> (result, http_status, cost_usd, call_id).
    `plan` maps kind -> that tuple, an Exception to raise, or a function of (params) returning the tuple."""
    def __init__(self, plan):
        self.plan, self.calls = plan, []

    def __call__(self, ep, params, method, max_cost):
        kind = next(k for k, v in SOURCES.items() if ep.split(":")[0] == v)
        self.calls.append((kind, ep, params, method, max_cost))
        got = self.plan[kind]
        if isinstance(got, Exception):
            raise got
        return got(params) if callable(got) else got


def grouped_for(u, posts=(), comments=(), reactions=()):
    return {"posts": {u: list(posts)}, "comments": {u: list(comments)}, "reactions": {u: list(reactions)}}


def test_username_and_load(tmp_path):
    assert username("https://www.linkedin.com/in/Jane-Doe/?utm=1") == "jane-doe"
    assert username("https://linkedin.com/company/x") is None
    f = tmp_path / "l.csv"
    f.write_text("name,linkedin_url\nA,https://www.linkedin.com/in/a/\nB,https://linkedin.com/in/A\nC,nope\n")
    assert load_urls(f) == ["https://www.linkedin.com/in/a"]
    t = tmp_path / "l.txt"
    t.write_text("https://www.linkedin.com/in/a\nhttps://www.linkedin.com/in/b\n")
    assert len(load_urls(t)) == 2


def test_attribute_by_actor_not_post_author():
    got, missed = attribute("reactions", [reaction(3), reaction(3, "bob"), reaction(3, "stranger")], ["jane", "bob"])
    assert len(got["jane"]) == 1 and len(got["bob"]) == 1 and missed == 1
    got, missed = attribute("posts", [post(1), post(1, "original-author")], ["jane"])
    assert len(got["jane"]) == 1 and missed == 1


def test_reaction_only_lurker_is_active_via_lower_bound():
    facts, ev = build_evidence([], [], [reaction(5), reaction(20), reaction(200)], NOW, WIN)
    assert facts["active_7d"] and facts["date_rule_status"] == "active"
    assert facts["most_recent_observed_authored_post_at"] is None and facts["most_recent_exact_activity_at"] is None
    assert (facts["recent_reaction_evidence_count_7d"], facts["recent_reaction_evidence_count_30d"],
            facts["recent_reaction_evidence_count_90d"], facts["reaction_evidence_count"]) == (1, 2, 2, 3)
    assert ev[0] == {"type": "reaction", "age_days_at_most": 5}


def test_window_edges_and_statuses():
    status = lambda d: build_evidence([post(d)], [], [], NOW, WIN)[0]["date_rule_status"]
    assert [status(d) for d in (30, 31, 90, 91)] == ["active", "stale", "stale", "inactive"]
    assert build_evidence([], [], [], NOW, WIN)[0]["date_rule_status"] == "no_activity_observed"


def test_newest_wins_regardless_of_item_order():
    facts, _ = build_evidence([post(100), post(2)], [comment(40)], [], NOW, WIN)
    assert facts["most_recent_post_url"] == "https://lnkd/p2"
    assert facts["recent_activity_evidence_at"] == facts["most_recent_observed_authored_post_at"]
    assert facts["most_recent_observed_authored_comment_at"].startswith("2026-08-13")


def test_analyze_without_evidence_never_calls_typesafe():
    row = analyze("https://www.linkedin.com/in/jane", EMPTY, [], NOW, CFG, None, None)
    assert row["activity_status"] == "no_activity_observed" and row["success"] and not row["data_quality_warning"]
    runs = [{"kind": k, "profiles": ["https://www.linkedin.com/in/jane"], "error": "x"} for k in SOURCES]
    failed = analyze("https://www.linkedin.com/in/jane", EMPTY, runs, NOW, CFG, None, None)
    assert failed["activity_status"] is None and not failed["success"] and failed["data_quality_warning"]


def test_judge_maps_typesafe_answers_with_real_config():
    import tomllib
    from pathlib import Path
    from activity_intel import build_questions, judge

    cfg = tomllib.loads(Path("config.toml").read_text())
    cfg["judge"]["outreach_ready_threshold"] = 0.5  # pinned: the test must not depend on a user-owned value
    questions = build_questions(cfg)  # validates config against the real SDK question types
    assert set(questions) == {"activity_status", "activity_level", "activity_confidence", "linkedin_outreach_ready"}
    ts = FakeTS(status="stale", level=2.4, conf=1.6, noul=0.49)
    facts, ev = build_evidence([post(3)], [], [reaction(1)], NOW, WIN)
    got = judge(ts, questions, facts, ev, cfg)
    assert got["activity_level"] == "moderate" and got["activity_confidence"] == "high"
    assert got["linkedin_outreach_ready"] is False and got["status_matches_date_rule"] is False  # rule says active
    assert all("_count" in k for k in ts.seen["state"]["summary"]) and ts.seen["model"] == "jev-latest"  # no answer leakage
    assert "rejected_evidence_count" not in ts.seen["state"]["summary"]


def test_explain_reaction_only_lurker_and_no_evidence():
    facts, _ = build_evidence([post(430)], [comment(12)], [reaction(3), reaction(20)], NOW, WIN)
    assert (facts["days_since_last_activity"], facts["last_activity_type"]) == (3, "reaction")
    row = dict.fromkeys(FIELDS) | facts | {"linkedin_outreach_ready": True, "outreach_ready_probability": 0.71,
                                           "activity_status": "active", "activity_level": "moderate", "activity_confidence": "medium"}
    text = explain(row, NOW)
    assert text.startswith("Worth reaching out") and "a reaction on a post from 3d ago (so the reaction is at most 3d old)" in text
    assert "0 own posts, 0 reposts, 1 comments, 2 reactions" in text and "last own post 430d ago" in text and "lower bound" in text
    empty = analyze("https://www.linkedin.com/in/jane", EMPTY, [], NOW, CFG, None, None)
    assert "No public posts" in empty["outreach_reason"]


def test_repost_is_activity_but_not_an_authored_post():
    repost = post(2, "original-author") | {"query": {"targetUrl": "https://www.linkedin.com/in/jane"},
                                           "repostedBy": {"publicIdentifier": "jane"}}
    got, missed = attribute("posts", [repost], ["jane"])
    assert len(got["jane"]) == 1 and missed == 0
    facts, ev = build_evidence([repost, post(400)], [], [], NOW, WIN)
    assert facts["active_7d"] and facts["last_activity_type"] == "repost"
    assert (facts["post_evidence_count"], facts["repost_evidence_count"], facts["recent_post_evidence_count_30d"]) == (1, 1, 0)
    assert facts["most_recent_observed_authored_post_at"].startswith("2025-08")  # the 400d-old own post, not the repost
    assert {"type": "repost", "age_days": 2} in ev


# ---------- MVP review reproductions ----------

def test_refused_or_failed_treg_call_is_unknown_not_no_activity(tmp_path):
    client = FakeTreg({"posts": REFUSED, "comments": OK(harvest()), "reactions": TimeoutError("treg CLI timed out")})
    url = "https://www.linkedin.com/in/jane"
    items, runs = fetch(client, [url], CFG, tmp_path / "raw", NOW)
    assert [r["error"] is not None for r in runs] == [True, False, True]
    assert runs[0]["http_status"] == 402 and runs[0]["call_id"] == "sf1_refused" and "HTTP 402" in runs[0]["error"]
    assert "TimeoutError" in runs[2]["error"] and runs[2]["cost_usd"] == 0.0
    m = json.loads((tmp_path / "raw" / "manifest.json").read_text())
    assert m["profiles"] == [url] and m["calls"] == 3 and m["spent_usd"] == 0.004 and m["config"]["fetch"]["max_posts"] == 5
    assert m["runs"][1]["endpoint"] == "harvestapi.linkedin.user.comments" and m["runs"][1]["max_cost_usd"] == 0.004
    row = analyze(url, EMPTY, runs, NOW, CFG, None, None)
    assert row["success"] and row["status_code"] == 502 and row["activity_status"] is None and "HTTP 402" in row["error"]
    # a provider body that is HTTP 200 but carries an error is a failure too
    client = FakeTreg({"posts": OK({"output": None, "error": "upstream failed"}), "comments": OK(harvest()), "reactions": OK(harvest())})
    _, runs = fetch(client, [url], CFG, tmp_path / "raw2", NOW)
    assert "upstream failed" in runs[0]["error"]


def test_malformed_timestamp_is_rejected_not_fatal():
    bad = {"linkedinUrl": "https://lnkd/bad", "createdAt": "bad-date"}
    facts, ev = build_evidence([post(3)], [bad, comment(5)], [], NOW, WIN)
    assert facts["rejected_evidence_count"] == 1 and facts["comment_evidence_count"] == 1 and len(ev) == 2
    row = analyze("https://www.linkedin.com/in/jane", grouped_for("jane", [post(3)], [bad]), [], NOW, CFG, FakeTS(), None)
    assert row["success"] and row["data_quality_warning"] and row["rejected_evidence_count"] == 1
    # anything unexpected inside analyze() becomes a row, never an exception that kills the batch
    row = analyze("https://www.linkedin.com/in/jane", {"posts": None}, [], NOW, CFG, None, None)
    assert row["success"] is False and row["status_code"] == 500 and "AttributeError" in row["error"]


def test_fetch_errors_are_per_chunk_not_global():
    jane, bob = "https://www.linkedin.com/in/jane", "https://www.linkedin.com/in/bob"
    runs = [{"kind": "posts", "profiles": [jane], "error": "run x FAILED: msg"}]
    j = analyze(jane, EMPTY, runs, NOW, CFG, None, None)
    b = analyze(bob, EMPTY, runs, NOW, CFG, None, None)
    assert j["status_code"] == 502 and j["activity_status"] is None
    assert b["status_code"] == 200 and b["success"] and b["activity_status"] == "no_activity_observed"
    # partial evidence + a failed source: Jev is told which source is missing
    ts = FakeTS()
    analyze(jane, grouped_for("jane", comments=[comment(2)]), runs, NOW, CFG, ts, None)
    assert ts.seen["state"]["summary"]["sources_unavailable"] == ["posts"]


def test_typesafe_failure_is_a_failed_row_with_both_errors():
    jane = "https://www.linkedin.com/in/jane"
    runs = [{"kind": "reactions", "profiles": [jane], "error": "run r ABORTED: msg"}]
    row = analyze(jane, grouped_for("jane", [post(1)]), runs, NOW, CFG, FakeTS(raise_=TimeoutError("slow")), None)
    assert row["success"] is False and row["status_code"] == 502
    assert "reactions: run r ABORTED" in row["error"] and "typesafe: TimeoutError" in row["error"]


def test_replay_never_reassigns_someone_elses_item():
    bobs_repost = post(2, "jane") | {"query": {"targetUrl": "https://www.linkedin.com/in/bob"},
                                     "repostedBy": {"publicIdentifier": "bob"}}
    got, missed = attribute("posts", [bobs_repost], ["jane"])  # replaying only Jane
    assert got["jane"] == [] and missed == 1
    got, missed = attribute("posts", [bobs_repost], ["jane", "bob"])
    assert len(got["bob"]) == 1 and missed == 0


def test_from_raw_flags_profiles_the_cache_never_collected(tmp_path):
    jane, bob = "https://www.linkedin.com/in/jane", "https://www.linkedin.com/in/bob"
    client = FakeTreg({"posts": OK(treg_posts()), "comments": OK(harvest()), "reactions": OK(harvest())})
    fetch(client, [jane], CFG, tmp_path, NOW)
    items, runs = load_raw(tmp_path, [jane, bob])
    assert analyze(jane, EMPTY, runs, NOW, CFG, None, None)["activity_status"] == "no_activity_observed"
    b = analyze(bob, EMPTY, runs, NOW, CFG, None, None)
    assert b["success"] is False and b["status_code"] == 502 and "not collected" in b["error"]


def test_fractional_ages_and_future_timestamps():
    facts, ev = build_evidence([post(30.9)], [], [], NOW, WIN)
    assert facts["date_rule_status"] == "stale" and facts["active_30d"] is False and abs(ev[0]["age_days"] - 30.9) < 1e-6
    assert build_evidence([post(90.9)], [], [], NOW, WIN)[0]["date_rule_status"] == "inactive"
    facts, ev = build_evidence([], [], [reaction(3.9)], NOW, WIN)
    assert abs(ev[0]["age_days_at_most"] - 3.9) < 1e-6 and facts["active_7d"]
    row = dict.fromkeys(FIELDS) | facts | {"linkedin_outreach_ready": True, "outreach_ready_probability": 0.8,
                                           "activity_status": "active", "activity_level": "low", "activity_confidence": "low"}
    assert "at most 4d old" in explain(row, NOW)
    # the reviewer's cases: a 3.04d bound must not be shown as 3.0; a 30.04d post must reach Jev as > 30, not 30.0
    facts, ev = build_evidence([], [], [reaction(3.04)], NOW, WIN)
    assert facts["days_since_last_activity"] == 3.1 and ev[0]["age_days_at_most"] > 3.0
    facts, ev = build_evidence([post(30.04)], [], [], NOW, WIN)
    assert facts["days_since_last_activity"] == 30.0 and ev[0]["age_days"] > 30 and facts["date_rule_status"] == "stale"
    facts, _ = build_evidence([post(-2)], [], [reaction(0.2)], NOW, WIN)  # post dated 2 days in the future
    assert facts["rejected_evidence_count"] == 1 and facts["post_evidence_count"] == 0 and facts["last_activity_type"] == "reaction"
    assert "today" in explain(dict.fromkeys(FIELDS) | facts | {"linkedin_outreach_ready": True, "outreach_ready_probability": 0.8,
                                                                "activity_status": "active", "activity_level": "low",
                                                                "activity_confidence": "low"}, NOW)


def test_dry_run_numbers_match_what_fetch_authorizes(tmp_path):
    est, cap = estimate_cost(2, CFG), hard_cap(2, CFG)
    assert round(sum(est.values()), 6) == 0.024 and cap == 0.024  # 2 profiles x 3 calls x $0.004: the ceiling IS the price
    client = FakeTreg({"posts": OK(treg_posts()), "comments": OK(harvest()), "reactions": OK(harvest())})
    fetch(client, ["https://www.linkedin.com/in/jane", "https://www.linkedin.com/in/bob"], CFG, tmp_path, NOW)
    assert round(sum(c[4] for c in client.calls), 6) == cap  # every call carries X-Treg-Route-Max-Cost; their sum is the cap
    assert len(client.calls) == 6
    # free mode: posts only, :free ids, $0.001 ceiling, $0 estimate
    assert endpoint("posts", free=True) == "treg.linkedin.user.posts:free" and endpoint("comments", free=True) == "harvestapi.linkedin.user.comments"
    assert FREE_SOURCES == ("posts",) and call_ceiling("posts", CFG, free=True) == 0.001
    assert estimate_cost(5, CFG, FREE_SOURCES, free=True) == {"posts": 0.0} and hard_cap(5, CFG, FREE_SOURCES, free=True) == 0.005
    client = FakeTreg({"posts": OK(treg_posts(), cost=0.0)})
    _, runs = fetch(client, ["https://www.linkedin.com/in/jane"], CFG, tmp_path / "free", NOW, FREE_SOURCES, free=True)
    assert client.calls == [("posts", "treg.linkedin.user.posts:free", {"linkedin_handle": "jane", "limit": 5}, "POST", 0.001)]
    assert [(r["kind"], r["error"]) for r in runs if r["error"]] == [("comments", "not fetched: source left out by --sources"),
                                                                     ("reactions", "not fetched: source left out by --sources")]
    assert "in the last 30 days" in explain(dict.fromkeys(FIELDS), NOW, "month")
    assert "in the last 30 days" not in explain(dict.fromkeys(FIELDS), NOW, None)


def test_reaction_only_confidence_is_capped_at_medium_only_when_every_reaction_is_a_bound():
    row = analyze("https://www.linkedin.com/in/jane", grouped_for("jane", reactions=[reaction(1), reaction(2)]), [],
                  NOW, CFG, FakeTS(conf=2.0), None)
    assert row["activity_confidence"] == "medium"
    row = analyze("https://www.linkedin.com/in/jane", grouped_for("jane", [post(1)], reactions=[reaction(1)]), [],
                  NOW, CFG, FakeTS(conf=2.0), None)
    assert row["activity_confidence"] == "high"
    row = analyze("https://www.linkedin.com/in/jane", grouped_for("jane", reactions=[reacted(3, 1.2), reaction(2)]), [],
                  NOW, CFG, FakeTS(conf=2.0), None)
    assert row["activity_confidence"] == "high"  # one exactly dated reaction is an exact date


def test_reaction_time_from_the_provider_two_cases():
    # case 1: a reaction time strictly later than the post is the exact date
    facts, ev = build_evidence([], [], [reacted(5, 1.2)], NOW, WIN)
    assert ev == [{"type": "reaction", "age_days": ev[0]["age_days"]}] and abs(ev[0]["age_days"] - 1.2) < 1e-6
    assert facts["days_since_last_activity"] == 1.2 and facts["last_activity_type"] == "reaction"  # not rounded up
    assert facts["most_recent_exact_activity_at"] == facts["recent_activity_evidence_at"]
    assert facts["most_recent_exact_activity_at"].startswith("2026-09-20T19:12")  # 1.2 days before NOW: the reaction time, not the post
    assert (facts["reaction_exact_dated_count"], facts["reaction_lower_bound_count"]) == (1, 0)
    assert facts["most_recent_activity_url"] == "https://lnkd/rp5"
    # case 2: equal to the post (Apify-era copy), earlier than the post, missing, malformed or in the future -> post date, a bound
    for it in (reacted(5, 5), reacted(5, 6), reaction(5), reaction(5) | {"createdAt": "bad-date"}, reacted(5, -2)):
        facts, ev = build_evidence([], [], [it], NOW, WIN)
        assert ev == [{"type": "reaction", "age_days_at_most": 5.0}], it
        assert facts["days_since_last_activity"] == 5.0 and facts["most_recent_exact_activity_at"] is None
        assert (facts["reaction_exact_dated_count"], facts["reaction_lower_bound_count"]) == (0, 1)
    # mixed: the exact reaction is the newest and its time is used; the bound one still counts and shows in the summary
    facts, ev = build_evidence([post(10)], [], [reacted(4, 2.04), reaction(3)], NOW, WIN)
    assert facts["days_since_last_activity"] == 2.0 and facts["most_recent_exact_activity_at"] == facts["recent_activity_evidence_at"]
    assert (facts["reaction_exact_dated_count"], facts["reaction_lower_bound_count"]) == (1, 1)
    assert [sorted(e) for e in ev[1:]] == [["age_days", "type"], ["age_days_at_most", "type"]]
    ts = FakeTS()
    row = analyze("https://www.linkedin.com/in/jane", grouped_for("jane", [post(10)], reactions=[reacted(4, 2.04), reaction(3)]), [],
                  NOW, CFG, ts, None)
    assert ts.seen["state"]["summary"]["reaction_exact_dated_count"] == 1 and ts.seen["state"]["summary"]["reaction_lower_bound_count"] == 1
    assert "most recent evidence is a reaction 2d ago." in row["outreach_reason"] and "lower bound" not in row["outreach_reason"]
    # a bound reaction on top is still worded as a bound, even next to an exactly dated older one
    row = analyze("https://www.linkedin.com/in/jane", grouped_for("jane", reactions=[reaction(1), reacted(6, 2)]), [], NOW, CFG, FakeTS(), None)
    assert "a reaction on a post from 1d ago (so the reaction is at most 1d old)" in row["outreach_reason"] and "lower bound" in row["outreach_reason"]
    assert row["activity_confidence"] == "high"  # the older reaction has an exact date, so no ceiling


def test_latest_activity_metadata_and_sample_caps():
    caps = {"posts": 5, "comments": 5, "reactions": 10}
    facts, _ = build_evidence([post(10)], [comment(d) for d in (4, 5, 6, 7, 8)], [reaction(1)], NOW, WIN, caps)
    assert facts["most_recent_activity_url"] == "https://lnkd/rp1" and facts["last_activity_type"] == "reaction"
    assert facts["most_recent_exact_activity_at"].startswith("2026-09-18")  # the 4d-old comment, not the reaction bound
    assert facts["samples_at_cap"] == "comments"
    facts, _ = build_evidence([post(3)], [], [], NOW, WIN, caps)
    assert facts["most_recent_activity_url"] == "https://lnkd/p3" and facts["samples_at_cap"] == ""


def test_routed_posts_map_to_the_compute_shape():
    jane = "https://www.linkedin.com/in/jane"
    own, theirs, marked, bad = rpost(2), rpost(3, author="someone-else"), rpost(4, kind="repost"), rpost(5) | {"posted_at": "soon"}
    items = map_items("posts", treg_posts(own, theirs, marked, bad), jane)
    assert items[0]["postedAt"] == {"timestamp": ms(2)} and items[0]["linkedinUrl"] == own["url"] and "repostedBy" not in items[0]
    assert items[0]["query"] == {"targetUrl": jane} and items[0]["author"] == {"publicIdentifier": "jane"} and items[0]["text"] == "hello"
    assert items[1]["repostedBy"] == {"publicIdentifier": "jane"} and items[1]["repostedAt"] == {"timestamp": ms(3)}  # someone else's post
    assert items[2]["repostedBy"] == {"publicIdentifier": "jane"}  # provider says repost
    assert items[3]["postedAt"] == {"timestamp": None}  # malformed date reaches compute as a rejected item, never raises
    got, missed = attribute("posts", items, ["jane"])
    assert len(got["jane"]) == 4 and missed == 0
    facts, _ = build_evidence(items, [], [], NOW, WIN)
    assert (facts["post_evidence_count"], facts["repost_evidence_count"], facts["rejected_evidence_count"]) == (1, 2, 1)
    assert facts["most_recent_post_url"] == own["url"] and facts["last_activity_type"] == "post"
    assert map_items("posts", {"output": {}}, jane) == [] and map_items("posts", {}, jane) == []


def test_harvestapi_items_get_the_query_echo_attribute_relies_on():
    jane = "https://www.linkedin.com/in/jane"
    body = harvest(comment(1), comment(9))
    assert "query" not in body["elements"][0]
    items = map_items("comments", body, jane)
    assert all(it["query"] == {"profile": jane} for it in items) and items[0]["createdAtTimestamp"] == ms(1)
    got, missed = attribute("comments", items, ["jane"])
    assert len(got["jane"]) == 2 and missed == 0
    reacts = map_items("reactions", harvest(reaction(2)), jane)
    assert reacts[0]["post"]["postedAt"]["timestamp"] == ms(2) and attribute("reactions", reacts, ["jane"])[1] == 0


def test_live_harvestapi_shape_2026_12_22():
    """Field names and counts as treg served them on 2026-12-22 (5 profiles, 15 calls): a comment and a reaction
    page in the live shape, including the reaction createdAt that now differs from the post date."""
    jane = "https://www.linkedin.com/in/jane"
    stamp = lambda days: {"timestamp": ms(days), "date": iso(days), "postedAgoShort": "1d", "postedAgoText": "1 day ago"}
    live_comment = lambda days: {"id": "c", "linkedinUrl": f"https://lnkd/c{days}", "commentary": "x", "commentaryAttributes": [],
                                 "createdAt": iso(days), "createdAtTimestamp": ms(days), "edited": False, "pinned": False,
                                 "contributed": False, "engagement": {}, "postId": "p",
                                 "actor": {"id": "1", "name": "Jane", "linkedinUrl": f"https://www.linkedin.com/in/jane", "type": "profile"},
                                 "post": {"id": "p", "linkedinUrl": f"https://lnkd/cp{days}", "author": {}, "postedAt": stamp(days + 1)}}
    live_reaction = lambda post_days, reacted_days: {"id": "r", "action": "Jane likes this", "linkedinUrl": f"https://lnkd/r{post_days}",
                                                     "createdAt": iso(reacted_days), "createdAtTimestamp": ms(reacted_days), "postId": "p",
                                                     "actor": {"id": "1", "linkedinUrl": "https://www.linkedin.com/in/jane", "picture": None},
                                                     "post": {"id": "p", "linkedinUrl": f"https://lnkd/rp{post_days}", "author": {},
                                                              "postedAt": stamp(post_days)}}
    comments = trim("comments", map_items("comments", harvest(*(live_comment(d) for d in (40, 3, 1))), jane), 5, NOW, "month")
    reactions = trim("reactions", map_items("reactions", harvest(*(live_reaction(d, d - 0.5) for d in range(1, 8))), jane), 5, NOW, "month")
    assert [len(comments), len(reactions)] == [2, 5]  # one comment outside 30 days dropped; reactions capped at 5, newest first
    assert attribute("comments", comments, ["jane"])[1] == 0 and attribute("reactions", reactions, ["jane"])[1] == 0
    facts, evidence = build_evidence([], comments, reactions, NOW, caps={"posts": 5, "comments": 5, "reactions": 5})
    assert facts["comment_evidence_count"] == 2 and facts["reaction_evidence_count"] == 5 and facts["rejected_evidence_count"] == 0
    assert facts["most_recent_comment_url"] == "https://lnkd/c1" and facts["most_recent_activity_url"] == "https://lnkd/rp1"
    # reactions are dated by the provider's createdAt (later than the post), so the 0.5d-old reaction is the newest exact item
    assert evidence[-5] == {"type": "reaction", "age_days": 0.5} and facts["days_since_last_activity"] == 0.5
    assert facts["most_recent_exact_activity_at"] == facts["recent_activity_evidence_at"]
    assert (facts["reaction_exact_dated_count"], facts["reaction_lower_bound_count"]) == (5, 0)


def test_trim_keeps_the_newest_inside_the_window():
    cs = [comment(40), comment(3), comment(9), comment(1), {"linkedinUrl": "x", "createdAt": "bad"}]
    kept = trim("comments", cs, 2, NOW, "month")
    assert [c["linkedinUrl"] for c in kept] == ["https://lnkd/c1", "https://lnkd/c3"]  # newest first, 40d dropped, undated last
    assert len(trim("comments", cs, 10, NOW, "month")) == 4 and len(trim("comments", cs, 10, NOW, "")) == 5
    assert len(trim("comments", cs, 10, NOW, None)) == 5
    assert [r["post"]["linkedinUrl"] for r in trim("reactions", [reaction(50), reaction(5)], 5, NOW, "month")] == ["https://lnkd/rp5"]
    client = FakeTreg({"posts": OK(treg_posts(rpost(40), rpost(2))), "comments": OK(harvest(*(comment(d) for d in (1, 2, 3, 4, 5, 6, 7)))),
                       "reactions": OK(harvest())})
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as d:
        items, runs = fetch(client, ["https://www.linkedin.com/in/jane"], CFG, Path(d), NOW)
    assert len(items["posts"]) == 1 and len(items["comments"]) == 5  # window, then cap
    assert [(r["items_returned"], r["items_kept"]) for r in runs] == [(2, 1), (7, 5), (0, 0)]
    assert [c for c in client.calls if c[0] == "comments"][0][2] == {"profile": "https://www.linkedin.com/in/jane", "page": 1, "postedLimit": "month"}
    assert [c for c in client.calls if c[0] == "reactions"][0][2:4] == ({"profile": "https://www.linkedin.com/in/jane", "page": 1}, "GET")


def test_treg_call_parses_the_cli_envelope_and_retries_5xx(monkeypatch):
    import subprocess
    import activity_intel as ai

    envelope = {"result": treg_posts(rpost(1)), "_treg": {"http_status": 200, "call_id": "sf1_abc", "charged_micro": 990}}
    seen = []

    def fake_run(args, **kw):
        seen.append(args)
        return NS(stdout=json.dumps(envelope), stderr="", returncode=0)
    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.delenv("TREG_API_KEY", raising=False)
    result, status, cost, cid = treg_call("treg.linkedin.user.posts:free", {"linkedin_handle": "jane", "limit": 5}, "POST", 0.001)
    assert (status, cost, cid) == (200, 0.00099, "sf1_abc") and result["output"]["posts"][0]["kind"] == "post"
    assert seen[0][:4] == ["treg", "--json", "call", "treg.linkedin.user.posts:free"] and "X-Treg-Route-Max-Cost: 0.001" in seen[0]
    assert "--data" in seen[0] and json.loads(seen[0][seen[0].index("--data") + 1]) == {"linkedin_handle": "jane", "limit": 5}
    # GET endpoints pass params as -p k=v
    treg_call("harvestapi.linkedin.user.comments", {"profile": "https://www.linkedin.com/in/jane", "page": 1}, "GET", 0.004)
    assert seen[1][seen[1].index("-p") + 1] == "profile=https://www.linkedin.com/in/jane" and "--data" not in seen[1]
    # the CLI exits 1 on a refusal but still prints the envelope: status and message come through, nothing raises
    refused = {"result": NOT_SPONSORED[0], "_treg": {"http_status": 400, "call_id": "sf1_ns"}}
    monkeypatch.setattr(subprocess, "run", lambda a, **kw: NS(stdout=json.dumps(refused), stderr="", returncode=1))
    result, status, cost, cid = treg_call("harvestapi.linkedin.user.comments:free", {"profile": "x"}, "GET", 0.001)
    assert status == 400 and cost == 0.0 and result["detail"]["error"] == "sponsored_not_offered"
    assert ai._err(result, status).startswith("HTTP 400: sponsored_not_offered: harvestapi.linkedin.user.comments is not a sponsored")
    # 5xx is retried twice, then reported as a status; non-JSON stdout is a transport error (status 0), also retried
    answers = iter([({"detail": "busy"}, 503, 0.0, None), ({"detail": "busy"}, 503, 0.0, None), OK(harvest())])
    monkeypatch.setattr(ai, "_cli", lambda *a: next(answers))
    monkeypatch.setattr(ai.time, "sleep", lambda s: None)
    assert treg_call("harvestapi.linkedin.user.comments", {}, "GET", 0.004)[1] == 200
    monkeypatch.setattr(subprocess, "run", lambda a, **kw: NS(stdout="not json", stderr="treg: network down", returncode=1))
    monkeypatch.undo()  # back to the real _cli, with subprocess.run still faked by the line above
    monkeypatch.setattr(subprocess, "run", lambda a, **kw: NS(stdout="not json", stderr="treg: network down", returncode=1))
    monkeypatch.setattr(ai.time, "sleep", lambda s: None)
    monkeypatch.delenv("TREG_API_KEY", raising=False)
    assert ai._cli("x", {}, "GET", 0.004, None) == ({"error": "treg: network down"}, 0, 0.0, None)
    assert treg_call("harvestapi.linkedin.user.comments", {}, "GET", 0.004)[1] == 0


def test_rest_path_sends_token_and_ceiling_and_reads_cost_header(monkeypatch):
    import activity_intel as ai

    class Resp:
        status, headers = 200, {"x-treg-cost-micro": "4000", "x-treg-call-id": "sf1_rest"}
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return json.dumps(harvest(comment(1))).encode()
    seen = {}

    def fake_open(req, timeout):
        seen.update(url=req.full_url, method=req.get_method(), headers=dict(req.header_items()), data=req.data)
        return Resp()
    monkeypatch.setattr(ai.urllib.request, "urlopen", fake_open)
    result, status, cost, cid = treg_call("harvestapi.linkedin.user.comments", {"profile": "https://www.linkedin.com/in/jane", "page": 1},
                                          "GET", 0.004, token="t-secret")
    assert (status, cost, cid) == (200, 0.004, "sf1_rest") and result["elements"][0]["createdAtTimestamp"] == ms(1)
    assert seen["url"] == "https://treg.to/call/harvestapi.linkedin.user.comments?profile=https%3A%2F%2Fwww.linkedin.com%2Fin%2Fjane&page=1"
    assert seen["method"] == "GET" and seen["data"] is None
    assert seen["headers"]["X-treg-token"] == "t-secret" and seen["headers"]["X-treg-route-max-cost"] == "0.004"
    treg_call("treg.linkedin.user.posts:free", {"linkedin_handle": "jane", "limit": 5}, "POST", 0.001, token="t-secret")
    assert seen["method"] == "POST" and json.loads(seen["data"]) == {"linkedin_handle": "jane", "limit": 5} and seen["url"].endswith("posts:free")

    class Err(ai.urllib.error.HTTPError):
        def __init__(self): super().__init__("u", 402, "Payment Required", {"x-treg-cost-micro": "0"}, None)
        def read(self): return json.dumps(REFUSED[0]).encode()
    monkeypatch.setattr(ai.urllib.request, "urlopen", lambda req, timeout: (_ for _ in ()).throw(Err()))
    result, status, cost, cid = treg_call("harvestapi.linkedin.user.comments", {"profile": "x"}, "GET", 0.004, token="t")
    assert status == 402 and cost == 0.0 and "route_max_cost_exceeded" in ai._err(result, status)


def test_non_ascii_vanity_slug_attributes_items():
    """Vanity slugs can contain emoji. The actor echoes the decoded URL; json.dumps must not escape it
    (ensure_ascii) or username() never matches the input and the profile is reported as having no activity."""
    from activity_intel import attribute, username
    url = "https://www.linkedin.com/in/cody-smith-🇨🇦-49b"
    grouped, missed = attribute("comments", [{"query": {"profile": url}, "commentary": "x"}], [username(url)])
    assert missed == 0 and len(grouped[username(url)]) == 1

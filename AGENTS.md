# AGENTS.md

Qualifies LinkedIn outreach lists: checks whether each profile is publicly active, and when, so only people who
actually use LinkedIn go into a campaign. Evidence comes from three LinkedIn endpoints on treg
(`treg.linkedin.user.posts`, `harvestapi.linkedin.user.comments`, `harvestapi.linkedin.user.reactions`, one call per
profile per source); code computes the dates and counts;
TypeSafe (Jev) makes the status / level / confidence / outreach-ready judgments.
One module: `activity_intel.py`. No LLM text generation anywhere.

## Run
```sh
cp .env.example .env            # user fills in TREG_API_KEY (or runs `treg login`; the CLI is the fallback) and TYPESAFE_API_KEY
uv sync
uv run activity_intel.py leads.csv --dry-run              # ALWAYS first: profile count, treg calls, estimate AND hard cap
uv run --env-file .env activity_intel.py leads.csv        # writes out/<run>.jsonl + out/<run>.csv
uv run --env-file .env activity_intel.py leads.csv --free # posts only via treg's free daily allowance (200 calls/day), $0 on treg
uv run --env-file .env activity_intel.py leads.csv --fetch-only                # collect raw data, no TypeSafe
uv run --env-file .env activity_intel.py leads.csv --from-raw out/raw/<run>   # re-judge, no treg spend
uv run pytest -q
```
Input: CSV with a `linkedin_url` column, or a text file with one profile URL per line.
Options: `--limit N`, `--config path`, `--out dir`, `--sources posts,comments,reactions`, `--free`, `--fetch-only`.

## Rules for agents
- `config.toml` is user-owned (fetch caps, `posted_limit`, treg prices, thresholds, TypeSafe question wording).
  Propose changes; never edit its values unprompted. treg bills per call ($0.004 listed, posts often $0.00099), so
  `posted_limit` is no longer a cost lever: it trims the sample to the window so `no_activity_observed` keeps meaning
  "nothing in 30 days"; `stale`/`inactive` then never occur. The 7/30/90-day windows are fixed in code (`WINDOWS`):
  output field names and question text depend on them.
- Run `--dry-run` and tell the user BOTH numbers before any paid run: the estimate (profiles x sources x listed price) and
  the hard cap (the same sum, because every call carries `X-Treg-Route-Max-Cost` = its listed price and treg refuses,
  without charging, a route above it; $0.012 for a single profile). Do not remove the ceiling or loop around a 402.
- `--free` is the zero-spend path: posts only, `:free` endpoint id, $0.001 ceiling. Comments and reactions have no free
  form on treg; the rows say so in `sources_unavailable` and are flagged for review.
- Secrets live in `.env` only. Never print, echo, commit, or paste them.
- Python via `uv` only. Quote paths (they may contain spaces).
- Report results as they are: failed runs, unattributed items, `rejected_evidence_count > 0`, and
  `status_matches_date_rule = false` rows are findings, not noise to hide. Rows with `data_quality_warning = true`
  or `status_matches_date_rule = false` should be held back for human review before any campaign export.

## Output (one row per input profile)
| field | source | meaning |
|---|---|---|
| `linkedin_outreach_ready`, `outreach_ready_probability` | TypeSafe | THE verdict: is this profile worth reaching out to on LinkedIn now. Probability ≥ `judge.outreach_ready_threshold`; sort by probability to prioritise |
| `outreach_reason` | code | plain-English reasoning assembled from the facts + Jev's answers (TypeSafe cannot write text; no LLM involved) |
| `days_since_last_activity`, `last_activity_type`, `most_recent_activity_url` | code | newest evidence of any kind (days, 1 decimal; rounded UP only when the newest item is a reaction dated by its post, since then it is an upper bound); the URL for a `reaction` is the post reacted to. TypeSafe receives the unrounded ages |
| `activity_status` | TypeSafe | `active` (≤30d) / `stale` (31–90d) / `inactive` (>90d); `no_activity_observed` set by code when no evidence (= nothing inside `posted_limit`); null if fetch failed |
| `activity_level` | TypeSafe | `minimal` / `low` / `moderate` / `high` (`none` when no evidence) |
| `activity_confidence` | TypeSafe | `low` / `medium` / `high`: how well the evidence supports the timing; code caps it at `medium` when no exactly-dated evidence exists |
| `typesafe_status_confidence` | TypeSafe | 0–1 concentration of the status choice |
| `status_matches_date_rule` | code | false = Jev disagreed with the plain 30/90-day rule; review these |
| `active_7d/30d/90d`, `recent_activity_evidence_at` | code | from the newest evidence of any kind; windows are tested in ms (30.9 days is not "within 30") |
| `most_recent_exact_activity_at` | code | newest post/repost/comment/exactly dated reaction; null when the only evidence is reactions dated by their post |
| `reaction_exact_dated_count`, `reaction_lower_bound_count` | code | reactions with a real reaction time vs reactions dated by their post; they sum to `reaction_evidence_count` |
| `samples_at_cap` | code | sources that returned as many items as the cap allows (`posts,comments,reactions`): newer activity may exist outside the sample |
| `rejected_evidence_count` | code | items dropped for a missing/malformed/future timestamp; sets `data_quality_warning` |
| `most_recent_observed_authored_post_at` / `_comment_at`, `most_recent_post_url` / `_comment_url` | code | null = not observed in the sample, not "never" |
| `post/repost/comment/reaction_evidence_count`, `recent_post/repost/comment_evidence_count_30d`, `recent_reaction_evidence_count_7d/30d/90d` | code | counts within the fetched sample (caps in config), not lifetime totals |
| `success`, `status_code`, `data_quality_warning`, `error` | code | 502 when a source or TypeSafe failed for THIS profile (`success` false only when nothing came back or judging failed); 500 for an unexpected per-profile exception; `error` accumulates every message. A failed fetch leaves `activity_status` null, never `no_activity_observed` |

## Reaction dating rule
Two cases per reaction. Exact: the item's `createdAt` is strictly later than `post.postedAt` (HarvestAPI via treg
sends a real reaction time since 2026-12-22); it is used as the exact date and treated like a comment (`age_days`).
Lower bound: `createdAt` missing, malformed, equal to or earlier than the post date; then the post's date is used
(`age_days_at_most`): a reaction cannot be older than the post it is on, so a reaction on a 5-day-old post proves
activity within 7 days, and one on an old post proves nothing recent. The confidence ceiling of `medium` applies
only when every piece of evidence is a lower-bound reaction.

## Verified against live output
treg data layer (2026-12-22, 5 profiles, `--free --fetch-only`, 5 calls, 0 failed, $0 charged):
- `treg.linkedin.user.posts` (served by crawl4ai) returns normalised rows `{kind, url, posted_at, author_url, text, likes,
  comments, reposts, media}`; `kind` is `post` or `repost` (3 of 20 live rows were reposts, one of them the member
  resharing their own post). `map_items()` turns a row into the HarvestAPI-style item compute expects (`postedAt.timestamp`
  in ms, `linkedinUrl`, `author.publicIdentifier`, `repostedBy`/`repostedAt` when `kind == "repost"` or the author is someone
  else) and stamps `query.targetUrl`, the echo the Apify actors used to have, so `attribute()` is unchanged.
- The routed endpoint does not page and takes no date filter; `limit` is honoured. The window is applied in `trim()`.
- `harvestapi.linkedin.user.comments` / `.reactions` are not sponsored: `:free` on them returns HTTP 400
  `sponsored_not_offered`, and a $0.001 ceiling on the paid id is refused before anything is charged. Their body is
  HarvestAPI's native `{pagination, elements[], status}`; the items are the same shape the Apify actors returned, minus the
  `query` echo, which `map_items()` adds as `query.profile`. Not run live here (no budget); covered by tests.
- The CLI envelope is `{"result": <body>, "_treg": {"http_status", "call_id", "charged_micro"}}`; the CLI exits 1 on a
  refusal but still prints it. REST reads the charge from the `x-treg-cost-micro` header. Both go through `treg_call()`.

Carried over from the Apify version (2026-09-22, 2026-10-20), still true of the item shapes:
- Reaction `createdAt`/`createdAtTimestamp` equalled `post.postedAt` to the millisecond in Apify-era data; since
  2026-12-22 treg's HarvestAPI route sends a real reaction time. `reacted_at()` handles both: exact when later than the
  post, else the post date as a lower bound. Do not drop the fallback.
- Comments are NOT returned newest-first; `trim()` sorts the page before keeping the newest `max_comments`.
- Reposts: `postedAt` equals `repostedAt` (the person's own action time). Code counts them as `repost` evidence, never as
  authored posts.
- `attribute()` treats the `query` echo as authoritative: an item whose query owner is not in the current input is unmatched,
  never reassigned via `author`/`repostedBy`. With `--from-raw` on a subset of the cached profiles, unmatched counts are expected.
- `fetch()` never raises for one call: a refusal, provider error or timeout becomes a run entry with `error` set, and that
  profile's source is unknown (502, status null), never `no_activity_observed`. Every call is in `out/raw/<run>/manifest.json`
  with endpoint, call id, HTTP status, ceiling, what treg charged, items returned and items kept.

If stderr reports unmatched items on a LIVE run, inspect `out/raw/<run>/*.json`.

## Tests
`uv run pytest -q`: 25 offline tests (no network): evidence rules, window edges, replay ownership, refused and failed treg
calls, malformed timestamps, per-call error isolation, TypeSafe failure, cost/cap agreement, provider item mapping, the CLI
envelope and the REST path, confidence ceiling. CI runs them on every push.

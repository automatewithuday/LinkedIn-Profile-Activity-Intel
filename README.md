# LinkedIn Profile Activity Intel

Full walkthrough: [martechs.io/playbooks/linkedin-activity-intel](https://martechs.io/playbooks/linkedin-activity-intel?utm_source=github&utm_medium=referral&utm_campaign=readme&utm_content=LinkedIn-Profile-Activity-Intel)

**Qualify your LinkedIn outreach list before you send a single message.**

If you run LinkedIn outreach campaigns, you only want to reach people who actually use LinkedIn. Messaging someone who last logged in eight months ago wastes a connection request, a seat and a follow-up sequence. This tool checks each profile's public activity and tells you who is worth contacting on LinkedIn right now, with the reason, so you add only active profiles to your campaign.

Give it a list of LinkedIn profile URLs. For each one it tells you:

- **Is this person worth contacting on LinkedIn right now?** yes/no, a probability, and a plain-English reason
- **When were they last active, and how?** their own post, a repost, a comment, or a reaction
- **How active are they?** status (`active`, or `no_activity_observed` when nothing public in the last 30 days), level and confidence
- **The evidence**: dates, counts and links to their most recent post and comment

No LinkedIn login or cookies. You bring two accounts ([treg](https://treg.to) for the LinkedIn data and [TypeSafe](https://typesafe.ai) for the judgments) and pay only their usage: **at most $0.012 per profile** (three treg calls at $0.004 each, the price is per call, not per item), and **posts alone are free for up to 200 profiles a day** with `--free`.

Example output for one profile (a person who likes and comments but rarely posts):

> **Worth reaching out on LinkedIn now (probability 0.86).** Status active: most recent evidence is a comment 1d ago. Last 30 days in sample: 0 own posts, 0 reposts, 5 comments, 3 reactions. Engages with others' content rather than posting (no own posts observed). Activity level high; evidence confidence high.

---

## How it works

```mermaid
flowchart LR
    A[/"leads.csv<br/>LinkedIn profile URLs"/] --> B

    subgraph B["1 · Collect evidence (treg · LinkedIn endpoints)"]
        direction TB
        B1[Profile Posts]
        B2[Profile Comments]
        B3[Profile Reactions]
    end

    B --> C["2 · Compute facts (plain code)<br/>dates · 7/30/90-day windows · counts<br/>reposts vs own posts · reaction dating rule"]
    C --> D["3 · Judge (TypeSafe · Jev)<br/>4 questions, answered in parallel<br/>status · level · confidence · outreach-ready"]
    D --> E["4 · Explain (plain code)<br/>assemble the reason from facts + answers"]
    E --> F[/"out/run.csv + run.jsonl<br/>one row per profile"/]
```

Three parts, each doing only what it is good at:

| Step | Who does it | Why |
|---|---|---|
| Collect posts, comments and reactions | Three LinkedIn endpoints on [treg](https://treg.to): `treg.linkedin.user.posts` (routed across providers, cheapest first), `harvestapi.linkedin.user.comments`, `harvestapi.linkedin.user.reactions` | One call per profile per source, public activity only, no LinkedIn account. treg holds the provider keys and caps every call's price. |
| Work out dates, time windows and counts | Ordinary Python | Arithmetic should be exact and free. No AI needed. |
| Decide status, level, confidence and "worth reaching out" | [TypeSafe](https://docs.typesafe.ai) (the Jev model) | These are judgment calls about messy evidence. TypeSafe returns typed answers and probabilities, not free text, so the result is structured and cheap (about $0.00002 per profile). |
| Write the reason | Ordinary Python | TypeSafe cannot write sentences. The reason is assembled from the numbers in the same row, so every sentence is traceable and identical runs give identical text. |

There is no large language model, no prompt, and no generated text anywhere in the pipeline.

---

## Quick start

You need [uv](https://docs.astral.sh/uv/) (Python package manager), a treg account and a TypeSafe key.

**1. Get your keys**

| Key | Where | What it pays for |
|---|---|---|
| `TREG_API_KEY` | [treg](https://treg.to): create a team API key. Or install the `treg` CLI and run `treg login` once; with no key in `.env` the script calls the CLI instead | The three LinkedIn endpoints, billed per call from your prepaid treg balance |
| `TYPESAFE_API_KEY` | [TypeSafe](https://typesafe.ai) account | The judgments, billed per input token (negligible) |

**2. Install**

```sh
git clone https://github.com/automatewithuday/LinkedIn-Profile-Activity-Intel.git
cd LinkedIn-Profile-Activity-Intel
uv sync
cp .env.example .env        # then paste your keys into .env (TREG_API_KEY can stay empty if you used `treg login`)
```

**3. Check the cost, then run**

```sh
uv run activity_intel.py leads.csv --dry-run            # prints profile count, the treg estimate and the hard cap; spends nothing
uv run --env-file .env activity_intel.py leads.csv      # runs it; writes out/<timestamp>.csv and .jsonl
```

Want to try it for free first? `--free` fetches posts only through treg's daily free allowance (200 calls a day), so up to 200 profiles cost nothing on treg:

```sh
uv run --env-file .env activity_intel.py leads.csv --free --limit 50
```

Rows from a `--free` run carry `data_quality_warning` and `sources_unavailable: ["comments", "reactions"]`, because a person who only comments or reacts is invisible to it. Use the full run before you trust a "no activity".

That's it. Open the CSV. The first columns are the verdict, the probability and the reason.

---

## Input

Either of these works:

- A **CSV** with a column named `linkedin_url` (other columns are ignored)
- A **text file** with one profile URL per line

URLs must be personal profiles (`linkedin.com/in/...`). Company pages are skipped. Duplicates are removed. Trailing slashes and tracking parameters don't matter.

Useful options:

```
--limit 20                 only the first 20 profiles (good for a trial)
--out results/             write output somewhere else (default: out/)
--config my.toml           use a different settings file (default: config.toml)
--sources posts,comments   fetch only these sources (default: posts,comments,reactions); the others are marked unavailable
--free                     posts only, through treg's free daily allowance (200 calls/day); $0.001 ceiling per call
--fetch-only               fetch and save the raw data, skip TypeSafe; judge later with --from-raw
--from-raw out/raw/<run>   re-judge a previous run's data without calling treg again (see below)
```

---

## Output

One row per input profile, in both CSV and JSONL. The important columns first:

### The verdict

| Column | Meaning |
|---|---|
| `linkedin_outreach_ready` | `true` if this person is worth contacting on LinkedIn now. |
| `outreach_ready_probability` | 0 to 1. **Sort by this** to prioritise a list. People who post score ~0.9; people who only like and comment ~0.8; someone whose only trace is one post a month ago ~0.5–0.7. Profiles with nothing public in the last 30 days are not scored: they come back `no_activity_observed`, not ready. That is a channel decision, not a dead account: people who read LinkedIn without posting, commenting or reacting leave no trace. |
| `outreach_reason` | The reasoning in one paragraph (see the example at the top). |

### When and how they were last active

| Column | Meaning |
|---|---|
| `days_since_last_activity` | Days since the newest evidence of any kind, with one decimal (`0.4` = about ten hours ago). Exact for posts, reposts, comments and reactions that came with a real reaction time; an upper bound (rounded up) for a reaction dated by its post. |
| `last_activity_type` | `post`, `repost`, `comment` or `reaction`. |
| `most_recent_activity_url` | Link to that newest item (for a reaction: the post they reacted to). |
| `activity_status` | `active` (something within 30 days), `stale` (31–90 days), `inactive` (older than 90 days), `no_activity_observed` (nothing found in the fetched window: with the default `posted_limit = "month"` that means nothing in 30 days, and `stale` / `inactive` do not occur). |
| `activity_level` | `minimal` / `low` / `moderate` / `high`. |
| `activity_confidence` | `low` / `medium` / `high`: how well the evidence pins down the timing. A profile whose only evidence is reactions dated by their post (no real reaction time) gets at most `medium`, because nothing in it has an exact date. |
| `active_7d`, `active_30d`, `active_90d` | Simple yes/no flags. |
| `recent_activity_evidence_at` | Timestamp of the newest evidence. |
| `most_recent_exact_activity_at` | Newest post, repost, comment or exactly dated reaction: the latest action with an exact date. Empty when the only evidence is reactions dated by their post. |
| `most_recent_observed_authored_post_at`, `most_recent_post_url` | Their most recent **own** post (reposts excluded). Empty means none was seen in the sample, not that they never posted. |
| `most_recent_observed_authored_comment_at`, `most_recent_comment_url` | Their most recent comment. |

### The counts behind it

| Column | Meaning |
|---|---|
| `post_evidence_count`, `repost_evidence_count`, `comment_evidence_count`, `reaction_evidence_count` | How many of each were fetched (capped by the settings, so these are **sample sizes, not lifetime totals**). |
| `reaction_exact_dated_count`, `reaction_lower_bound_count` | Of the reactions, how many came with a real reaction time and how many were dated by their post (see the reaction dating rule). They add up to `reaction_evidence_count`. |
| `recent_post_evidence_count_30d`, `recent_repost_evidence_count_30d`, `recent_comment_evidence_count_30d` | How many of those fall inside the last 30 days. |
| `recent_reaction_evidence_count_7d`, `_30d`, `_90d` | Same for reactions. |

### Quality flags

| Column | Meaning |
|---|---|
| `success`, `status_code` | `true` / `200` normally. `502` when a data source or TypeSafe failed (`success` stays `true` if at least one source came back); `500` if something unexpected broke for this one profile. Never a crash: every profile gets a row. |
| `data_quality_warning`, `error` | Set when a source failed, TypeSafe failed, or an item had an unusable date. `error` lists every problem. A failed fetch leaves the status **blank** rather than claiming "no activity". |
| `samples_at_cap` | Which sources hit their fetch cap (e.g. `comments,reactions`): the person may have newer activity that was not in the sample. |
| `rejected_evidence_count` | Items dropped because their date was missing, malformed or in the future. |
| `status_matches_date_rule` | `false` means TypeSafe's status disagreed with the plain 30/90-day arithmetic. Rare; worth a look. |
| `typesafe_status_confidence` | 0 to 1, how sure TypeSafe was about the status. |

**Before exporting a list to a campaign, hold back rows where `data_quality_warning` is `true` or `status_matches_date_rule` is `false`** and look at them by hand. The run summary on stderr counts them for you.

---

## How the decision is made

### What TypeSafe sees

TypeSafe never sees post text, names or URLs. It only sees **how old each piece of evidence is** and **how many there are**. For example:

```json
{
  "summary": {
    "post_evidence_count": 1, "repost_evidence_count": 0,
    "comment_evidence_count": 1, "reaction_evidence_count": 3,
    "reaction_exact_dated_count": 1, "reaction_lower_bound_count": 2,
    "recent_reaction_evidence_count_7d": 1, "recent_reaction_evidence_count_30d": 2, ...
  },
  "evidence": [
    {"type": "post", "age_days": 3.2},
    {"type": "comment", "age_days": 40.0},
    {"type": "reaction", "age_days": 1.2},
    {"type": "reaction", "age_days_at_most": 20.1},
    {"type": "reaction", "age_days_at_most": 200.6}
  ]
}
```

Ages are sent unrounded (a post from 30.04 days ago arrives as `30.04`, not `30`), and the 30/90-day windows are tested to the millisecond: that post is *not* "within 30 days". In the output, `days_since_last_activity` is shown to one decimal, rounded **up** when the newest item is a reaction dated by its post, because then it is an upper bound. The 30/90-day flags are deliberately **left out** of what TypeSafe sees, so it has to judge the evidence rather than copy an answer. If one of the three sources failed for a profile, or was left out with `--sources` / `--free`, the summary says so (`"sources_unavailable": ["comments"]`) so the confidence answer can reflect it.

### The four questions

All four are asked in one request and answered in parallel. The exact wording lives in `config.toml` and you can change it.

```mermaid
flowchart TB
    S["evidence ages + counts"] --> Q1 & Q2 & Q3 & Q4
    Q1["<b>activity_status</b><br/>Choice: active / stale / inactive"]
    Q2["<b>activity_level</b><br/>Score: minimal → high"]
    Q3["<b>activity_confidence</b><br/>Score: low → high"]
    Q4["<b>linkedin_outreach_ready</b><br/>Yes/no probability:<br/>'used LinkedIn in the last ~30 days,<br/>worthwhile channel right now?'"]
    Q4 --> T{"probability ≥ 0.4?"}
    T -->|yes| Y[worth reaching out]
    T -->|no| N[not now]
```

| Question | Type | Possible answers |
|---|---|---|
| What is this person's current activity status? | Choice | `active`: evidence within 30 days · `stale`: newest is 31–90 days old · `inactive`: nothing within 90 days |
| How frequently are they publicly active? | Score, 4 levels | `minimal`: nothing in 90 days · `low`: one or two actions in 90 days · `moderate`: several actions across 30–90 days · `high`: many actions in 30 days, some within 7 |
| How strongly does the evidence pin down when they were last active? | Score, 3 levels | `low`: very little, or only reactions dated by their post · `medium`: some dated evidence but sparse or one kind · `high`: several exactly-dated posts, comments or reactions that agree |
| Has this person used LinkedIn within roughly the last 30 days, making it a worthwhile channel right now? | Yes/no probability | 0 to 1; counted as "worth reaching out" at 0.4 or above |

### The reaction dating rule

A reaction item carries two dates: the post's date (`post.postedAt`) and the reaction's own `createdAt`. Each reaction is dated by one of two cases:

1. **Exact.** The reaction's `createdAt` is strictly later than the post's date and not in the future. Then it is the real reaction time and the reaction is treated like a comment: exact `age_days` for TypeSafe, no rounding up, counted in `most_recent_exact_activity_at`. The reason says "a reaction 1d ago".
2. **Lower bound.** `createdAt` is missing, malformed, equal to or earlier than the post's date (the Apify-era data was a copy of the post date). LinkedIn still does not tell you when the reaction happened, but a reaction cannot be older than the post it is on, so **the post date is a safe lower bound**: a like on a post from 5 days ago proves activity within 5 days; a like on a post from 400 days ago proves nothing recent and is never counted as recent. The reaction carries `age_days_at_most`, `days_since_last_activity` is rounded up, and the reason says "a reaction on a post from 5d ago (so the reaction is at most 5d old)".

HarvestAPI through treg has returned a real reaction time since 2026-12-22 (every sampled reaction fell in case 1). Older raw data, or a provider that stops sending it, falls back to case 2 without any change. `reaction_exact_dated_count` and `reaction_lower_bound_count` say which case each row's reactions took. A profile whose only evidence is case 2 reactions gets `medium` confidence at best, because nothing in it has an exact date.

### Reposts

A repost is the person's own action, so it counts as activity, dated by when they reshared. It is **not** counted as an authored post. `most_recent_observed_authored_post_at` only looks at things they wrote themselves.

---

## Cost

treg charges per call, one call per profile per source, and the price is fixed whether the call returns 50 items or none. With the defaults:

| Source | treg endpoint | Price per call | Per profile |
|---|---|---|---|
| Posts | `treg.linkedin.user.posts` (routed: crawl4ai at $0.00099, HarvestAPI at $0.004 as fallback) | $0.00099 to $0.004 | at most $0.004 |
| Comments | `harvestapi.linkedin.user.comments` | $0.004 | $0.004 |
| Reactions | `harvestapi.linkedin.user.reactions` | $0.004 | $0.004 |
| TypeSafe | | $0.042 per million tokens | ~$0.00002 |
| **Total** | | | **at most $0.012, or $12 per 1,000 profiles** |

**Measured** on 2026-12-22, 5 public profiles, all three sources, `--fetch-only`: 15 calls, 0 failed, **$0.04796** charged in total ($0.0096 per profile; the dearest profile cost $0.012). Posts $0.00796 (4 calls served by crawl4ai at $0.00099, 1 fell back to HarvestAPI at $0.004; 70 items returned, 20 kept), comments $0.020 (52 returned, 10 kept, two profiles had none in 30 days), reactions $0.020 (247 returned, 22 kept). The charges come from treg's own `charged_micro` in the run's `manifest.json`.

Prices are treg's list prices on 2026-12-22 (`treg catalog get <id>`), kept in `config.toml` under `[prices_usd_per_call]`. Every call carries an `X-Treg-Route-Max-Cost` header set to that price, so treg refuses, without charging, any route that would cost more. That makes the two numbers `--dry-run` prints the same by construction: the **estimate** (profiles x sources x listed price) is also the **hard cap** (the most treg can charge for the run). Posts usually come in cheaper because treg tries the $0.00099 provider first.

`--free` uses the `:free` form of the posts endpoint (treg sponsors 200 calls a day on it) with a $0.001 ceiling, so a run that outlives the allowance stops instead of silently paying. Comments and reactions have no free form on treg; `--free` leaves them out.

`fetch.posted_limit = "month"` (the default) keeps only items from the last 30 days. Unlike the Apify version this tool grew out of, that no longer changes the bill (treg bills the call, not the items); it is kept so the statuses keep their meaning: `stale` and `inactive` collapse into `no_activity_observed`, and the reason text says "in the last 30 days". Set `posted_limit = ""` to keep everything and get them back at the same price.

For comparison, LinkedPulse's equivalent check costs $0.03 per profile flat; this tool costs at most $0.012, and gives you the evidence, the reason, and full control over the rules.

---

## Settings you can change (`config.toml`)

Everything tunable is in one file with comments. The 7/30/90-day windows are fixed in code on purpose: the column names and the question wording depend on them. The main knobs:

| Setting | Default | What it does |
|---|---|---|
| `fetch.max_posts / max_comments / max_reactions` | 5 / 5 / 5 | How many of each to keep per profile (the newest inside the window). `max_posts` is also the `limit` sent to treg. Comments and reactions come one page (up to 100) per call, so the cap trims, it does not change the price. |
| `fetch.posted_limit` | `month` | Keep only items from this window: `24h`, `week`, `month`, or `""` for everything. Applied in code to all three sources (and sent upstream to the comments endpoint). |
| `prices_usd_per_call.*` | 0.004 each | treg list prices; used for `--dry-run` and sent as `X-Treg-Route-Max-Cost` on every call. |
| `judge.outreach_ready_threshold` | 0.4 | Probability at which `linkedin_outreach_ready` becomes `true`. Raise it to be pickier. |
| `judge.workers` | 8 | Parallel TypeSafe calls. |
| `[questions.*]` | see file | The exact wording of the four TypeSafe questions and their answer definitions. |

### Re-judging without paying again

Every run saves the raw fetched data under `out/raw/<timestamp>/`, with a `manifest.json` recording which profiles were queried, every treg call (endpoint, call id, HTTP status, the ceiling sent, what treg charged, items returned and kept), the total spent, the time, and the config used. The charge comes from treg's own response (`charged_micro` / `x-treg-cost-micro`), so it is the real bill, not an estimate. If you change a threshold or reword a question, re-run on that data for free:

```sh
uv run --env-file .env activity_intel.py leads.csv --from-raw out/raw/20260922-002108
```

Only TypeSafe is called again (a fraction of a cent). treg is not touched. A profile in your input that the cache never collected comes back as a `502` "not collected" row, not as "no activity". `--fetch-only` is the other half: collect now, judge later.

---

## Things to know before trusting a big list

- **Samples, not totals.** Counts are capped by the settings. "5 reactions" means the fetch cap was hit, not that the person made exactly 5. `samples_at_cap` tells you which sources were saturated.
- **Activity level saturates.** At the default caps, anyone reasonably active fills the whole sample inside 30 days and scores `high`. To rank active people against each other, sort by `outreach_ready_probability` instead.
- **Probabilities wobble slightly.** The same evidence can score 0.78 one run and 0.83 the next. Treat anything between about 0.35 and 0.45 as "maybe" rather than a firm yes or no.
- **Only public activity counts.** Reading the feed, DMs and private-mode activity are invisible. A person can be on LinkedIn daily and still come back `no_activity_observed` if they never post, comment or react.
- **Comments are not returned newest-first.** The code sorts the page it gets (up to 100 comments) before keeping the newest `max_comments`, so the newest comment on that page is kept. A very active commenter's newest comment can still sit on a later page.
- **Validated on active profiles.** The rules were checked live on 11 real active profiles and on synthetic stale/dormant cases (all matched the date rule) when the data came from Apify. The treg data layer was measured on 2026-12-22 with a 5-profile `--fetch-only` run on all three sources (posts, comments and reactions, paid ids): 15 calls, 15 succeeded, $0.04796 charged; 20 posts kept (3 of them reposts, correctly marked by the provider), 10 comments and 22 reactions kept, one profile with nothing in the last 30 days. Every live comment and reaction carried the fields the code reads (`createdAtTimestamp`, `linkedinUrl`, `actor.linkedinUrl`, `post.postedAt.timestamp`, `post.linkedinUrl`): 0 items rejected, 0 unattributed. One change in the provider's data: reaction items now carry a real `createdAt` (0.02 to 5.02 days after the post in that sample, never equal to it) where it used to be a copy of the post date, so the tool now uses it (see the rule above). Recomputed over that saved run: 22 of the 22 kept reactions had an exact reaction time, 0 fell back to the post date; for the one profile whose newest evidence was a reaction, the age is now exact (11.5 days) instead of an upper bound. TypeSafe was not run on that data (no key in that environment). No real dormant profile has been through it yet, and the 0.4 threshold has not been checked against reply outcomes: the probability is the model's judgment that LinkedIn is a live channel, not a measured reply rate. If a result looks wrong, the raw data for it is in `out/raw/`.
- **Failures are per call.** A refused call (ceiling too low, allowance spent, provider error, timeout) marks only that profile's source as unknown; the rest of the batch is unaffected. 429 and 5xx answers are retried twice. One malformed item is dropped and counted, never fatal.

---

## Using it with a coding agent

The repo includes `AGENTS.md` with everything an agent needs: how to run the tool, what the output means, and the rules (always `--dry-run` first, never edit `config.toml` without asking, never print `.env`). `CLAUDE.md` is a one-line file that imports it, so Claude Code picks it up automatically (tested). Codex, Cursor, Gemini CLI and others read `AGENTS.md` by convention but have not been tested here; if yours does not, point it at the file explicitly ("read AGENTS.md and follow it").

So you can say things like *"check which of the people in prospects.csv are worth reaching out to on LinkedIn"* and the agent knows what to do.

---

## Project layout

```
activity_intel.py         the whole tool (~450 lines): load → fetch → compute → judge → explain → write
config.toml               all tunable values and the TypeSafe question wording
test_activity_intel.py    offline tests (uv run pytest -q): no network, no keys needed
AGENTS.md                 instructions for coding agents (CLAUDE.md imports it)
.github/workflows/        runs the offline tests on every push
.env.example              template for your keys (TREG_API_KEY, TYPESAFE_API_KEY)
example_leads.csv         a two-row sample input
out/                      results and raw data (git-ignored)
```

### Building your own version

If you want to reimplement this in another language or stack, the pieces are:

1. **Fetch**: call the three treg endpoints once per profile (`POST https://treg.to/call/treg.linkedin.user.posts` with `{"linkedin_handle", "limit"}`; `GET .../harvestapi.linkedin.user.comments?profile=<url>&page=1&postedLimit=month`; `GET .../harvestapi.linkedin.user.reactions?profile=<url>&page=1`), with `X-Treg-Token` and `X-Treg-Route-Max-Cost` headers. The routed posts answer is normalised (`output.posts[]` with `kind` = `post` or `repost`, `url`, `posted_at`, `author_url`); comments and reactions come in HarvestAPI's native shape (`elements[]`). Stamp each item with the profile it was fetched for. Reaction items carry a `createdAt` next to `post.postedAt`; in older data it was a copy of the post's date, since 2026-12-22 it is the real reaction time.
2. **Compute**: for each profile, turn every item into `{type, age_days}`. For a reaction, use `createdAt` as the exact date when it is strictly later than the post's date (and not in the future); otherwise use the post date as `age_days_at_most`. Count the two cases. Then derive the newest, the windows and the counts; round the displayed age up only when the newest item is a lower-bound reaction.
3. **Judge**: send the ages and counts to TypeSafe's `POST /v1/systemone` with the four questions from `config.toml` (one Choice, two Scores, one yes/no). Round each Score to its nearest label; compare the yes/no probability to your threshold.
4. **Explain**: build the reason sentence-by-sentence from the row's own numbers.

---

## Troubleshooting

| Message | Cause | Fix |
|---|---|---|
| `No environment file found at: .env` | `.env` doesn't exist in the project folder | `cp .env.example .env` and add your keys |
| `TYPESAFE_API_KEY not set` | Key missing from `.env`, or you forgot `--env-file .env` | Add the key; run with `uv run --env-file .env ...`, or pass `--fetch-only` to collect now and judge later |
| `TREG_API_KEY not set and no treg CLI on PATH` | Neither a key in `.env` nor a logged-in CLI | Add the key, or install the CLI and run `treg login` |
| `[fetch] posts failed for <user>: HTTP 402: ...` | treg could not serve the call within the `X-Treg-Route-Max-Cost` ceiling, or the prepaid balance is empty | Check `treg balance`; compare `prices_usd_per_call` in `config.toml` with `treg catalog get <endpoint>`. Nothing was charged. |
| `[fetch] posts failed for <user>: HTTP 400: sponsored_not_offered` | `:free` on an endpoint treg does not sponsor | Only posts have a free form; run without `--free` |
| `no LinkedIn /in/ URLs found in input` | Input has no personal profile URLs, or the CSV column isn't named `linkedin_url` | Check the file |
| `[attribute] N items matched no input profile` | With `--from-raw`: the cache holds profiles you did not list this time (normal). On a live run: a provider changed its output format | Live run: inspect `out/raw/<run>/*.json` and open an issue |
| `[fetch] comments failed for <user>: HTTP 5xx` or `TimeoutError` | Provider or network trouble after two retries | That profile's source gets `502`; re-run just them. Call id and status are in `out/raw/<run>/manifest.json` |
| Row has `502` with `not fetched: source left out by --sources` | You ran with `--free` or `--sources` | Expected: the row was judged on the sources you asked for and flagged |
| `[from-raw] no manifest.json` | Cache made by an older version | Still works, but profiles missing from the cache look like "no activity"; re-fetch to get a manifest |
| Row has `status_code: 502` | A data source or TypeSafe failed for that profile (`error` says which) | Re-run; the row's verdict is blank rather than wrong |
| Row has `status_code: 500` | Unexpected error for that one profile (`error` has the exception) | Open an issue with the row and its raw items |

---

## License

MIT, see [LICENSE](LICENSE). Use it, change it, sell with it; just keep the notice.

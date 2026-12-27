# Fellowships discovery and review

## Weekly command

Run this command from the dashboard checkout to test all three sources without writing files:

```sh
timeout 90s python3 fellowships_discovery.py --data-dir "$HOME/fellowships" --dry-run
```

For an authorized future scheduler setup, use the dashboard owner's account and the same private directory as the dashboard. For example, this crontab entry would run the pass each Monday at 09:00 in the scheduler's local timezone. Replace both example paths. Do not install the entry as part of ticket #8.

```cron
0 9 * * 1 /usr/bin/timeout 90s /usr/bin/python3 /absolute/dashboard/fellowships_discovery.py --data-dir /absolute/private/fellowships >/dev/null
```

The command prints source results to stderr and one JSON document to stdout. Exit `0` means at least one source returned usable items. Check `partial` and the per-source results for gaps. Exit `1` means no source returned usable items. The new document still retains past leads. Exit `2` means a local read or write error. A corrupt previous document stops the run rather than discarding history. The outer `timeout` limits an unattended run; exit `124` means the time limit expired.

The pass fetches at most one configured feed or results page per source, apart from redirects within that source. It does not crawl linked pages. Opportunity Desk yields individual leads. PathwaysToScience yields entries from its General Programs search. ProFellow yields editorial roundups, not individual intakes. Results can include unrelated or unpaid leads. This is not an exhaustive worldwide search. The script merges matching normalized program titles and intake labels. Review aliases, unknown intakes, and different programs with the same title by hand.

## Search and review an intake

No search service runs automatically. The weekly command collects leads. An operator searches, checks evidence, and records each intake before it can reach the shortlist.

### Optional targeted search

Use an existing SearXNG instance that you trust. Set `FELLOWSHIPS_SEARXNG_URL` to its full search endpoint. Enable JSON in the instance's search formats. See the [SearXNG search API](https://docs.searxng.org/dev/search_api.html).

```sh
FELLOWSHIPS_SEARXNG_URL=http://127.0.0.1:8888/search \
  timeout 30s python3 fellowships_research.py --data-dir "$HOME/fellowships" LEAD_ID citizenship
```

Use one ID from `discovery.json` and one topic: `citizenship`, `graduation-year`, `enrollment`, or `work-authorization`. Check that the saved lead title contains only public information. The command sends only that title and the fixed search terms to SearXNG. SearXNG can pass the query to external search engines.

The command prints up to ten candidate URLs. It does not follow redirects, open the URLs, use snippets as evidence, read the profile, or write any files. Exit `0` means the search returned candidate URLs. Exit `1` means no usable URLs or a search error. Exit `2` means an input or configuration error. Check stderr for engine failures. No result does not mean no requirement exists.

### Manual review

1. Read `discovery.json` or `/api/fellowships/discovery` for leads and roundups.
2. For a ProFellow roundup, identify an individual program before starting a review.
3. Find the organizer's official page and application link for the exact intake.
4. Verify that the placement is paid and involves research.
5. Record the stated requirements, application window, deadline, timezone, and placement dates.
6. If a requirement is unclear, search for the program name, intake, and that requirement only.
7. Check the organizer's FAQ and notices first.
8. If necessary, check applicable statements from authoritative partners or agencies.
9. Compare the cited requirement with the local profile. Keep private profile fields out of search queries.
10. If evidence is absent, contradictory, or dependent on unconfirmed authorization, keep the intake unresolved.
11. Compare the placement dates with the applicant's availability. Record only confirmed conflicts.
12. Save the reviewed intake to `reviewed.json` in the private directory.

Example public queries: `"PROGRAM NAME" "Summer 2027" eligibility international applicants` and `site:ORGANIZER-DOMAIN "PROGRAM NAME" eligibility FAQ`. Use only public program terms. The code checks the evidence structure and compares supported requirements with the profile. It does not assess source authority, infer missing requirements, or prove a quote is accurate.

## Private files and shortlist rules

Set `FELLOWSHIPS_DATA_DIR` to the dashboard's private data directory. The default is `~/fellowships`. Do not commit these files or place them in the public web root.

| File | Contents |
| --- | --- |
| `profile.json` | Private profile fields and experience signals. |
| `source.json` | Existing operator intake records. The discovery pass does not change this file. |
| `discovery.json` | Weekly pass results. The discovery command writes only this file. |
| `reviewed.json` | Operator-reviewed intakes. The shortlist reads this file beside `source.json`. |

Use `tests/fixtures/fellowships/source.json` for the synthetic base record format. `reviewed.json` is an object with an `opportunities` list of those records. Add these fields to each reviewed record:

| Field | Value |
| --- | --- |
| `reviewed_at` | ISO timestamp with timezone, set when the operator checks this intake. Reviews expire after 30 days. |
| `lead_urls` | Non-empty list of HTTPS links to the originating listings or roundups. These links are not eligibility evidence. |
| `application_window` | `open`, `rolling`, `forthcoming`, or `closed`, as confirmed by the official source. |
| `deadline_timezone` | IANA timezone, if stated, such as `Europe/London`. Date-only deadlines use the end of the stated date. The default timezone is UTC. |
| `start_date`, `end_date` | ISO `YYYY-MM-DD` dates, if known. |
| `date_conflict` | Text for a confirmed applicant conflict, or `null` for none known. |

Use a stable `id` per program and intake. Keep the same ID when refreshing a review. Match the existing operator ID for an intake already in `source.json`. The operator record wins on ID or an exact official URL and intake match. Treat a different intake as a separate record. The pass does not read or write application progress.

Paid status requires a quote on the official domain. For each eligibility requirement, record `source_url`, `quote`, and `retrieved_at` in `evidence`. Mark a clear fallback answer from another authoritative domain with `"method": "targeted_web"`. Do not use an aggregator's listing as the answer. Use the documented fixture checks (`in` or `max`) against local profile fields. If the check cannot express a requirement, do not promote the intake. An empty requirements list also stays unresolved for reviewed intakes. Set `experience_signals` from the stated work, not from expected acceptance odds.

The shortlist re-evaluates reviewed records on load. A failed discovery run does not remove them. Closed, ineligible, and unresolved rounds stay off the confirmed list. Open and rolling rounds can show an application link when there is no confirmed date conflict. Forthcoming rounds stay visible if otherwise eligible, but show a program link instead. Unknown placement dates do not by themselves exclude an intake. The dashboard caches the read-only shortlist and discovery routes for 60 seconds.

## Checks

```sh
python3 -m unittest tests.test_fellowships tests.test_fellowships_discovery tests.test_fellowships_api tests.test_fellowships_research
node tests/test_fellowships.js
```

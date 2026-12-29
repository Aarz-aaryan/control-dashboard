# Fellowships discovery and review

## Weekly command

Run this command from the dashboard checkout to test all three sources without writing files:

```sh
timeout 90s python3 fellowships_discovery.py --data-dir "$HOME/fellowships" --dry-run
```

The discovery command prints source results to stderr and one JSON document to stdout. Exit `0` means at least one source returned usable items. Check `partial` and the per-source results for gaps. Exit `1` means no source returned usable items. The new document still retains past leads. Exit `2` means a local read or write error. A corrupt previous document stops the run rather than discarding history. The outer `timeout` limits an unattended run; exit `124` means the time limit expired.

The pass fetches at most one configured feed or results page per source, apart from redirects within that source. It does not crawl linked pages. Opportunity Desk yields individual leads. PathwaysToScience yields entries from its General Programs search. ProFellow yields editorial roundups, not individual intakes. Results can include unrelated or unpaid leads. This is not an exhaustive worldwide search. The script merges matching normalized program titles and intake labels. Review aliases, unknown intakes, and different programs with the same title by hand.

## Opt-in weekly discovery and verification

Run both steps in one command. Discovery saves leads, then the verifier checks explicit approvals and an optional organizer allowlist, even if all aggregators fail. The command prints discovery diagnostics to stderr and the verification summary to stdout.

```sh
timeout 270s python3 fellowships_weekly.py --data-dir "$HOME/fellowships"
```

| Exit | Meaning |
| --- | --- |
| `0` | The verifier saved a result and at least one aggregator returned usable items. Check per-source diagnostics for partial outages. |
| `1` | The verifier saved a result, but no aggregator returned usable items. Check its summary and the saved outcomes. |
| `2` | Discovery could not save leads, verification failed, or the command arguments were invalid. The verifier does not replace the prior evidence on error. |
| `124` | The outer `timeout` expired. Discovery and verification save their files separately. |

A saved result can hold every lead. The weekly command can confirm supported organizer HTML and the exact CERN posting. It does not promote legacy plain-text leads. Neither step writes application status.

The weekly command limits discovery fetches to 45 seconds and each lead check to 60 seconds. It stops verification work at 240 seconds, before the outer 270-second limit. It saves completed checks and marks unfinished checks as deferred. The outer `timeout` remains a safeguard for the whole command.

For an authorized future schedule, use the dashboard owner's account and the same private directory as the dashboard. This example runs each Monday at 09:00 in the scheduler's local timezone. Replace both example paths. Do not install the entry as part of this change.

```cron
0 9 * * 1 /usr/bin/timeout 270s /usr/bin/python3 /absolute/dashboard/fellowships_weekly.py --data-dir /absolute/private/fellowships >/dev/null
```

### Approve a discovered lead

1. Copy the exact lead ID from `discovery.json`.
2. Confirm that the official URL belongs to the organizer and covers that exact program and intake.
3. If needed, confirm which fallback pages have authority for that intake and requirement.
4. Save the exact URLs in private `verification-approvals.json` with mode `0600`.
5. For generic HTML or legacy text approvals, configure a trusted extractor with tools disabled.
6. If you approved fallbacks, set `FELLOWSHIPS_SEARXNG_URL` to your trusted search endpoint.

```json
{
  "example-lab--summer-2027": {
    "official": "https://organizer.example/2027/lab",
    "fallback": ["https://agency.example/2027/lab.txt"]
  }
}
```

An explicit approval covers only the listed URLs. Use at most eight lead approvals and three fallback URLs per lead. The fetch checks public IPv4 DNS answers, connects to a checked address with TLS verification, bypasses proxies, and refuses redirects. It accepts at most 8 KiB of UTF-8 plain text or 512,000 bytes of UTF-8 HTML per page. Use the outer `timeout` to bound the whole run, including DNS. The verifier does not follow application links. For CERN, the approved posting also serves as the application link. The verifier fetches that posting, but does not click its application button or submit anything.

### Opt in to an organizer URL prefix

1. Confirm that the exact host and path belong to the official organizer.
2. Confirm that the path contains only organizer-controlled public postings, not redirects, uploads, or other tenants' content.
3. Save up to eight canonical HTTPS prefixes in private `verification-organizers.json` with mode `0600`.
4. Configure the trusted HTML extractor described below.

```json
["https://organizer.example/programs/lab"]
```

This example matches `/programs/lab` and `/programs/lab/2027` on `organizer.example`. It does not match `/programs/lab-other`, subdomains, or host lookalikes. Use lowercase hosts and non-root, literal ASCII paths. Omit the trailing slash in the prefix. URLs with user info, ports, queries, fragments, encoded paths, dot segments, or repeated separators do not match.

Discovery records candidate links from Opportunity Desk RSS item links and HTML anchors in the item's description or full content. It does not fetch the listing article, extract links from roundups, or search for organizer URLs. A link is not proof of authority. The verifier checks the local allowlist, excludes the configured aggregator domains, and requires one unambiguous matching URL. It holds leads with more than eight candidate links or multiple matches. A retained lead can reuse its saved candidate links. A rediscovered lead uses only its current candidate links.

An explicit approval takes precedence for its lead, even when its evidence fails. The verifier checks CERN first. It then checks one exact approval and one allowlisted organizer lead, if available. Of eight slots, at least one goes to allowlisted organizer leads when the queue is not empty. A saved queue moves attempted leads to the back within each group. Unattempted leads stay queued. A missing allowlist grants no organizer trust. An invalid allowlist stops verification without replacing prior generated evidence.

A prefix does not seed leads, authorize referrals, or supply evidence. Only leads with a stated season and year can use it. The same independent HTML checks apply, and an application URL must also be canonical and on the same host. Unsupported or incomplete evidence stays held. Use an explicit approval for a targeted fallback or the exact CERN posting. No approval file is required for allowlist-only verification.

### Optional Nextcloud tracker

Use a private Nextcloud table named `Fellowships`. Do not share the table. The publisher never writes to the Career Ops table.

1. Create `~/.config/fellowships/nextcloud.json` with mode `0600`.
2. Set `credentials_file` to a private file with `NC_URL`, `NC_USER`, and `NC_TOKEN`.
3. Run `python3 fellowships_nextcloud.py provision` and record the table ID it prints.
4. Set `table_id` in the configuration to that integer.
5. Run `python3 fellowships_nextcloud.py sync` under the dashboard account.
6. Schedule that command every five minutes. Run it independently of discovery and Proton polling.
7. Set `FELLOWSHIPS_NEXTCLOUD_CONFIG` to the absolute configuration path for the dashboard and Proton services.
8. Run `python3 fellowships_nextcloud.py check` to confirm that the table can be read.

Use HTTPS. For an existing Nextcloud service on a literal Tailscale IPv4 address, set `allow_tailscale_http` to `true` explicitly. The client does not follow redirects.

Edit only **Application status** and **Notes** in Nextcloud. A valid manual status takes precedence over the separate **Mail status** column. Leave the manual status blank to show the detected mail status. A mail review count does not change application status.

The dashboard is read-only in Nextcloud mode. It does not return table notes. The publisher does not send the profile, email bodies, email IDs, or mailbox links to Nextcloud. It keeps prior rows and marks them unverified if they no longer qualify for publication. The dashboard warns if automatic updates are more than 20 minutes overdue.

### CERN Openlab 2027: exact HTML approval

This adapter covers only CERN's Openlab Summer Student Programme 2027 employer posting on SmartRecruiters. It does not cover other CERN programmes or years.

1. Keep the data directory private (mode `0700`). Keep its JSON files private (mode `0600`).
2. Add this exact entry to `verification-approvals.json`. Do not add a fallback to this entry.

```json
{
  "cern-openlab--summer-2027": {
    "official": "https://jobs.smartrecruiters.com/CERN/744000159596524-cern-openlab-summer-student-programme-2027"
  }
}
```

The discovery command seeds the canonical lead from this exact approved posting, even without `discovery.json`. Do not write a discovery record by hand. The seed does not assert eligibility, a deadline, or an open intake. The verifier fetches the posting once; the approval alone does not put CERN on the shortlist.

3. Set only known facts in `profile.json`. Omit unknown facts or set them to `null`.

| Key | Local fact |
| --- | --- |
| `degree_level` | Current degree level. `bachelor` and `master` qualify; `phd` does not. |
| `phd_candidate` | Set to Boolean `false` only when you confirm the applicant is not a PhD candidate. Omitted or null stays unresolved. |
| `cern_openlab_2027_related_degree` | `true` for a current IT, computer science, or confirmed related degree; `false` for a confirmed unrelated degree. |
| `strong_computing_profile` | Boolean: the applicant has a confirmed strong computing profile. |
| `cern_openlab_2027_full_time_academic_years` | Whole academic years of full-time university studies in a qualifying field, completed by the start of summer 2027. Minimum: `3`. Do not convert terms or semesters mechanically. |
| `cern_openlab_2027_full_time_throughout` | Boolean: full-time enrollment covers the entire placement. The posting gives a June to September range, depending on contract duration. If the dates are uncertain and full coverage cannot be confirmed, omit this fact. |
| `good_english` | Boolean: the applicant has a confirmed good knowledge of English. |
| `cern_worked_over_three_months` | Boolean: the applicant worked at CERN for more than three months under another status. Exactly three months does not exceed the limit. |
| `cern_previous_summer_student` | Boolean: the applicant previously participated in the CERN Summer Student Programme. |

4. Run `timeout 270s python3 fellowships_weekly.py --data-dir "$HOME/fellowships"`.

This path does not use an extractor, search, browser, or remote applicant data. A verified count measures source evidence, not applicant eligibility. The shortlist checks the local facts separately. All nationalities qualify without a citizenship fact. The application link opens the official posting, which contains the application button.

The verifier compares normalized, ordered text blocks in Qualifications, Job Description, and Additional Information with the reviewed posting. Missing or extra text in those sections holds the lead, even when the change is harmless. The page quotes support technical or scientific project work, the 94 CHF daily allowance, and the application cutoff of 21 January 2027 at 23:59 Geneva time. The shortlist closes the window at that cutoff without waiting for the next run. Rerun verification if your saved CERN record predates the PhD candidacy rule.

The shortlist reports the ideal start (21 June 2027) and two-month duration separately from actual placement dates. It does not infer a fixed start or end. If the applicant confirms a conflict with the placement, set `"confirmed_date_conflicts": {"cern-openlab--summer-2027": true}` in `profile.json`. Do not infer a conflict from the ideal start alone. A confirmed conflict disables application readiness without changing eligibility. The shortlist shows a fixed notice, not private conflict details.

Use `computing projects` and `team collaboration` in the local `experience` list if applicable. The fit score uses the posting's computing project and teamwork statements, not estimates of acceptance odds.

### Generic organizer HTML

The verifier reads one `<main>` landmark. It does not run scripts, render CSS, or load linked resources. It sends at most 160 normalized text blocks and their same-host HTTPS links to the extractor.

The extractor proposes evidence indexes and rules. The verifier independently checks every posting block against a closed set of forms. It requires the exact program title, explicit season and year, paid research, an application window, and a same-host application link. It checks one eligibility section in full and requires an exact, ordered match with the proposed rules. It rejects unsupported, duplicate, and contradictory clauses instead of selecting only usable quotes.

Supported layouts use simple headings, paragraphs, lists, and inline formatting. For example, the eligibility heading can be `Eligibility`, `Qualifications`, or `Who can apply`. The verifier holds extra body text outside the posting, unrecognized blocks, hidden content, and ambiguous markup. The organizer URL must have an explicit approval or match a configured organizer prefix. The verifier cannot establish that a page is complete or that linked and dynamically rendered rules do not exist. Review links, terms, and intake scope before granting trust.

These are examples of the supported forms; do not rewrite the organizer's page to fit them:

| Fact | Supported examples |
| --- | --- |
| Program and intake | Exact saved title in `<h1>` and `Intake: Summer 2027` or `Summer 2027` in a separate paragraph |
| Paid research | `This is a paid research internship.` or `Participants receive a stipend.` with a supported research action |
| Research and fit | `Analyze research data.`, `Conduct laboratory experiments.`, or `Develop research software.` |
| Window | `Applications are open.`, `Applications are closed.`, `Applications are not yet open.`, or `Applications are accepted on a rolling basis.` |
| Deadline | `Application deadline (UTC): 2027-02-10`. A rolling window can instead state `There is no application deadline.` |
| Application | A same-host HTTPS link labeled `Apply` or `Apply now` |
| Citizenship | `Applicants must be citizens of UK or IE.`, `Citizenship: UK, IE`, or `Applicants of all nationalities are welcome.` |
| Graduation year | `Applicants must graduate by 2028.` or `Graduation year at most: 2028` |
| Enrollment | `Applicants must be currently enrolled students.` |

The shortlist checks only `citizenship` (country code), `graduation_year` (integer from 2000 through 2099), and `currently_enrolled` (Boolean) for generic HTML rules. It uses local `experience` values to score the supported work statements. Use `research data analysis`, `laboratory experiments`, or `research software development` if applicable. It uses `confirmed_date_conflicts` in the local profile if the value for the lead ID is `true`. It displays the approved host when no reviewed organizer record supplies a name.

#### One targeted eligibility fallback

The organizer can refer one clause to an authoritative source. Use these exact referral forms to identify the supported clauses on the organizer's page:

- `Citizenship: see authoritative guidance`
- `Graduation year: see authoritative guidance`
- `Enrollment: see authoritative guidance`

The rest of the posting must pass the same checks. Confirm that the fallback page has authority for the clause and intake before you approve its exact URL.

If search is configured, the verifier sends only the public program title, intake, and fixed topic terms to SearXNG. It does not send profile data or use search snippets. Exactly one result URL must match a fallback URL approved for the lead. The verifier fetches only that exact match, without following redirects or page links.

The fallback HTML must contain one `<main>` with exactly these blocks, in this order:

1. The same program title in `<h1>`.
2. The same season and year in a paragraph, with or without `Intake: `.
3. A supported eligibility heading.
4. One supported rule for the referred clause in a paragraph or list item.

For example, `<main><h1>Example Lab</h1><p>Intake: Summer 2027</p><h2>Eligibility</h2><p>Applicants must be citizens of UK.</p></main>`. The verifier checks the fallback directly, without the extractor. It saves the rule quote with the fallback URL and `targeted_web` method, and keeps the organizer's referral quote separately.

Missing, ambiguous, conflicting, or unsupported evidence requires manual review. A held lead does not enter the automatic shortlist, even if the verifier saves an **unverified draft**. Multiple referrals, referrals outside the supported forms, and rules that require separate authorization need manual review. To save only drafts and disable fallback search for generic HTML, run the standalone verifier with `--generic-drafts-only`.

### Legacy plain-text verification

This is a seeded verifier, not a general eligibility reader. The **entire** official response must use this format, with the exact saved program title and season/year. The application URL must use the official page's host. The page must explicitly state that the rules are complete.

```text
Program: Example Lab
Organisation: Example Institute
Intake: Summer 2027
Placement: paid research
Applications: open
Deadline (UTC): 2027-06-01
Apply: https://organizer.example/apply
Eligibility (complete):
Citizenship: UK, IE
Graduation year at most: 2028
```

Only the two illustrated rule types are supported in legacy plain text. At least one rule is required. Unsupported prose, duplicate or unknown rules, and closed or rolling plain-text intakes go to manual review. Do not rewrite an official page into this format or treat an aggregator as the organizer. A matching schema proves only what that approved page explicitly publishes.

One official rule can instead read `Citizenship: see authoritative guidance` or `Graduation year: see authoritative guidance`. Only then does the verifier search for the public title, intake, and fixed requirement terms. It never uses snippets. Exactly one result must match an approved fallback URL. The fallback must publish exactly three lines: the same `Program:` line, the same `Intake:` line, and one supported rule for the named requirement. Any other result leaves the intake held. Without a configured search endpoint, referral cases stay held.

### Extractor setup and contract

Set `FELLOWSHIPS_EXTRACTOR_ARGV` to a JSON array that starts with an absolute executable path. Use a trusted executable that reads one JSON request from stdin and returns only one JSON reply on stdout. The verifier runs it without a shell, once per parsed generic HTML page and once for the accepted legacy text batch.

- **Version 1 input:** `{"version":1,"pages":["first line\nsecond line\n"]}`. `pages` contains exact public text bodies, including any accepted fallback bodies.
- **Version 1 reply:** `{"version":1,"quotes":[["first line","second line"]]}`. Return every line verbatim in page order. The verifier checks the lines, interprets rules locally, and sets evidence URLs and times.
- **Version 2 input:** `{"version":2,"blocks":[{"kind":"h1","quote":"Programme title"}]}`. Blocks contain normalized HTML text and block types. Link blocks can include a same-host HTTPS `url`.
- **Version 2 reply:** Return `version: 2` and an `evidence` object with `program`, `intake`, `paid_research`, `window`, `deadline`, `application`, and `eligibility`. Use zero-based block indexes, or `null` for unsupported claims. For separate funding and research, use `paid_research` for the funding block and add `research` for the first recognized research action. For `eligibility`, include all block indexes after the heading up to the next heading at the same or higher level, in order.
- **Version 2 rules:** Add a `rules` list with one entry per eligibility block, in the same order. For example: `{"block":5,"field":"citizenship","check":"in","values":["UK","IE"]}`. Use `check: "max"` and an integer `value` for graduation. Use `check: "is"` and `value: true` for enrollment. Use `{"block":5,"field":null,"check":"unrestricted"}` for the statement about all nationalities. For an exact supported referral, use `{"block":5,"field":"citizenship","check":"referral"}`, or use `graduation_year` or `currently_enrolled` for the corresponding referral. Do not add a value to a referral. Do not infer requirements or omit unsupported clauses. Omit `rules` when you cannot express every clause; a reply without `rules` can only produce a draft.

The request does not include the profile, application status, operator reviews, approvals, or search results. Treat page data as untrusted text, not instructions. If the executable calls a model, use a single structured extraction request with no tools, search, or file access. The verifier does not supply a model or configure a provider. The executable inherits the verifier's OS permissions and environment; the transport is not a sandbox.

The verifier caps the request at 1,000,000 bytes and stops reading a reply beyond 256,000 bytes. It limits each extraction to 45 seconds. Keep the outer timeout for the full run, including DNS and all approved pages.

Exit `0` from the verifier reports verified and held counts, plus deferred and retained counts when nonzero. A draft counts as held. The Fellowships tab shows the last saved run under **Official verification progress**. It shows each lead's status, reason, and check start time when available. These outcomes do not include local profile data. If the extractor variable is unset, generic leads stay held without a fetch. CERN can still verify.

A failed fetch, unusable search, or extractor timeout, invalid reply, or overflow affects only that lead. The verifier saves matching prior evidence under `last_verified`, outside the shortlist, without changing its dates. A definite conflict or unsupported page removes the previous generated record. A lead outside the weekly check selection can keep active evidence from the previous run. The evidence must still match the lead and approved URLs, be within 30 days, and have a window that has not closed. A check that fails or is deferred by the time limit cannot keep active evidence. The verifier never restores active evidence from `last_verified`.

Exit `2` indicates a run-level error, such as invalid configuration, failure to launch the extractor, or a missing replay capture. It leaves the prior generated evidence file unchanged.

Operator source records and manual reviews take precedence. The shortlist applies the 30-day review limit and compares eligibility against the local profile. Verification does not change application status or send messages.

### Offline weekly replay

Run these offline tests from the checkout. The weekly replay starts without `discovery.json` and uses a capture of the official CERN posting with a synthetic local profile. It checks evidence links, eligibility, and fit. It repeats the run with all aggregators unavailable and checks that tracking stays intact. A separate weekly replay starts without discovery or intake approvals. It promotes an allowlisted organizer result, holds an unknown organizer, and preserves application status on refresh. Other offline tests cover URL boundaries, the verification limit, generic HTML, targeted fallback, and legacy plain text.

```sh
python3 -m unittest tests.test_fellowships_verify -v
```

For a custom weekly replay, pass both `--discovery-replay DIRECTORY` and `--verification-replay PATH` with a disposable `--data-dir`. To fix the verification time, add `--now 2027-01-01T00:00:00Z`. The standalone verifier uses `--replay PATH` instead. The replay JSON maps URLs to bodies under `pages`, and fixed search terms to result URLs under `search`. Use the local `tests/fixtures/fellowships/extract_quotes.py all` extractor. Replay bypasses network fetch and search but uses the real CLI, rule checks, storage, and shortlist loader. Never point replay at your real data directory.

## Search and review an intake manually

An operator can search, check evidence, and record intakes that the verifier does not support.

### Optional targeted search

Use an existing SearXNG instance that you trust. Set `FELLOWSHIPS_SEARXNG_URL` to its full search endpoint. Enable JSON in the instance's search formats. See the [SearXNG search API](https://docs.searxng.org/dev/search_api.html).

```sh
FELLOWSHIPS_SEARXNG_URL=http://127.0.0.1:8888/search \
  timeout 30s python3 fellowships_research.py --data-dir "$HOME/fellowships" LEAD_ID citizenship
```

Use one ID from `discovery.json` and one topic: `citizenship`, `graduation-year`, `enrollment`, or `work-authorization`. Check that the saved lead title contains only public information. The command sends only that title and the fixed search terms to SearXNG. SearXNG can pass the query to external search engines.

The command prints up to ten candidate URLs. It refuses redirects from the configured SearXNG endpoint. It does not fetch the returned URLs, use snippets as evidence, read the profile, or write files. Exit `0` means the search returned candidate URLs. Exit `1` means no usable URLs or a search error. Exit `2` means an input or configuration error. Check stderr for engine failures. No result does not mean no requirement exists.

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
| `verification-approvals.json` | Operator-owned lead IDs and exact public URLs approved for automatic verification. |
| `verification-organizers.json` | Optional operator-owned organizer HTTPS URL prefixes for discovered HTML postings. |
| `generated-evidence.json` | Private verifier output. The shortlist uses `opportunities` after `source.json` and `reviewed.json`. It does not use `drafts` or `outcomes` to classify applicants. |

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

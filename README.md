# Control Dashboard

Pi monitoring hub — live Discord assistant, scheduler, coding, voice and
WhatsApp-Pi session activity, mission/repo tracking, and r-server health.
The OptiPlex deployment uses offline CPU speech; Ollama is retired. Host backups
now use a dedicated encrypted repository on r-server (separate from its Immich backup panel).
The existing Antigravity CLI integration is retained.

**Live at:** `http://100.100.35.6:8000/agent-dashboard/` (Tailscale only — the
server binds the Tailscale IP, not `0.0.0.0`).

---

## Tabs

| Tab | Source | Notes |
|-----|--------|-------|
| **Agents** | `agents.json` | Flat integration activity grid; separate service health, Discord heartbeat, schedule counts, and Echo/browser transport status. No implied delegation tree. |
| **Crypto** | `/api/crypto/*` | F2Pool Bitcoin + Aleo + Pearl mining readings and source-data graphs, plus read-only Pi climate/fan telemetry with cached-source warnings. |
| **Stats** | `health.json`, `agents.json`, `missions.json` | Local + r-server system health, cron job health panel, activity totals (turns + runs + sessions, not unique users or conversations). |
| **Missions** | `repos.json` + `missions_state.json` | GitHub repo grid; toggle / promote / demote / priority / create / remove. |
| **r-server** | `r_server_info.json`, `backup_health.json` | Homepage, structured uptime/RAM/all-drive capacity, Docker status, and backup health at the bottom. |
| **Fellowships** | `/api/fellowships/shortlist` | Paid research placements with quoted official eligibility evidence, intake, deadline and application link. Summer 2027 first, later intakes still visible. |

---

## Architecture

```
Browser ──► dashboard_server.py  (:8000, binds Tailscale IP)
              │  static files  ─► ~/dashboard-www/agent-dashboard  (symlink → this repo)
              │  /api/token    ─► shared write token (reachable only on the bound IP)
              └─ /api/missions/* ─► reverse-proxy ─► missions_http_server.py (127.0.0.1:8001)
                                                      └─► missions_writer.py (atomic state writes)

update_data.py  (systemd: agent-dashboard-collector.service)
   every 30s ─► health.json, agents.json, missions.json, r_server_info.json
```

- The browser only ever talks to `:8000`, **same-origin**. Writes carry
  `X-Dashboard-Token` (from `/api/token`); `missions_http_server.py` is not
  reachable from the network.
- `agents.json` is computed by `pi_data.py` from the read-only Pi runtime DB
  (`~/pi-agent-runtime/state/runtime.db`), Pi CLI/voice/WhatsApp JSONL stores,
  and Antigravity CLI logs. Chat turns, scheduler runs and distinct persisted
  sessions are labelled separately on cards. Queued work is not counted as a run.
  RECENT means activity within six hours, not necessarily an executing task.
  Integrations are independent activity sources, not a delegation tree.
- `system_overview.py` separately reads six systemd unit states and allowlisted
  Echo/browser status through the existing owner-local status helper. No session
  IDs, credentials, or transcript data are published. Voice activity combines the
  browser/Echo session store; it is not a count of active calls.
- Canonical schedules come only from `~/pi-agent-runtime/jobs.json` (19 definitions,
  18 enabled as of 2026-11-21). No legacy cron fragments or Hermes session DBs
  are read. Legacy kanban mission data is intentionally preserved.
- Pi health requires an active `aarz-agent.service`, a heartbeat under 90s old,
  and connected Discord. A process-name match is not treated as health.
- Raw conversations, outputs and chat IDs are never published. Session display
  names and scheduled job names are shown. JSON writes are atomic.
- Cron monitoring is read-only. Use the Pi runner/Discord controls to pause,
  resume or run jobs; mission controls remain the existing token-gated API.
- r-server access uses SSH **key auth** (`~/.ssh/id_ed25519`, already authorized
  on r-server). No passwords in this repo.

### Mission state (`missions_state.json`)

Hand-curated, gitignored, atomic writes (tmp + fsync + rename). See
`INTEGRATION.md`. Entries flagged `"pinned": true` are exempt from
`missions_daemon.py` reconciliation (use for local-only missions with no GitHub
repo).

---

## Crons

| Name | Schedule | Does |
|------|----------|------|
| GitHub Repos Nightly Sync | `0 3 * * *` | `update_repos.py` → `repos.json` |
| Missions Detail Sync + Scaffold | `0 */6 * * *` | refresh mission details and handle explicitly answered scaffolding requests |
| GitHub Orphan Repo Auditor | `40 3 * * 0` | flag repos on GitHub missing from state |

All schedules use America/New_York. The old Mission State Sync and Missions
Watchdog cron jobs were retired on 2026-11-21: the enabled
`missions-daemon.service` already reconciles every six hours, and both it and
`missions-http.service` use systemd `Restart=always` supervision. Those backend
services remain running. All Deck jobs and obsolete Hermes cleanup/consolidation
jobs were also retired; memory data and historical logs were preserved.

The live full job roster comes from `missions.json` → `cron`, not this abbreviated
dashboard-maintenance table. Operations change record:
`~/server-ops/docs/SCHEDULER-CURRENT.md`.

---

## Local dev

```bash
python3 missions_http_server.py           # 127.0.0.1:8001
python3 dashboard_server.py --bind 127.0.0.1 --directory ~/dashboard-www
# open http://127.0.0.1:8000/agent-dashboard/
```

## Crypto mining sources

- `mining_api.py` reads owner-local F2Pool configuration from environment:
  `F2POOL_SHARE`, `F2POOL_BTC_ACCOUNT`, `F2POOL_ALEO_ACCOUNT`, and
  `F2POOL_PRL_ACCOUNT`. All default to empty and requests fail closed until
  configured. Supply them through a private systemd `EnvironmentFile`; merely
  creating a `.env` file does not load it automatically. Never commit real
  values. Browser account labels and source links come from the configured API,
  not embedded owner identifiers. Aleo uses F2Pool's
  `/mining-user-aleo/` route; Pearl uses `/mining-user-prl/` (PRL, TH/s).
  The generic shared link defaults to BTC even for the Aleo username.
- `/api/crypto/mining/{btc|aleo|prl}/{summary|day|month|distribution|distribution-day}`
  exposes allowlisted, read-only data. Bitcoin also has `online-day` and
  `online-month`; F2Pool does not offer that chart for Aleo.
- F2Pool is authoritative: worker statuses/readings are mirrored, not overridden
  by independent share-age or mining-performance heuristics. Only displayed
  revenue fields (total income, total payout, balance) are required, matched by
  label and currency rather than page order; inconsistent worker counts,
  wrong currencies/units and malformed graph values fail closed, using a marked
  last-known snapshot when available.
- Hashrate/rejected history uses F2Pool's original timestamps and values:
  30-minute samples for the last day, daily samples for the last 30 days.
  Distribution offers 15-minute and 24-hour worker hashrates. Revenue precision
  is preserved, and worker IPs are never forwarded.
- `crypto_api.py` caches each mining source for 120 seconds and coalesces
  concurrent requests. Source failures return marked last-known data, or 502
  when no cached data exists. The UI refreshes summaries, prices and climate every 30s while the dashboard is
  visible on any tab, so Crypto's sidebar indicator stays current. Graphs refresh
  only while Crypto is selected.
- Charts use locally vendored Apache ECharts 5.6.0 (the same chart engine as
  F2Pool) with native-style blue smooth area curves, light grids, 0–100%
  rejected-share axis, blue tooltips, period pills, and gradient distribution
  bars with range brushing. `js/mining-charts.js` owns presentation; it does
  not change source values. Keyboard arrow inspection remains available.
  Apache license and notices are in `js/vendor/`.
- The Crypto tab's Agents-style health banner shows BTC, Aleo and PRL independently.
  Green requires fresh (under three minutes), non-stale F2Pool readings, positive
  15-minute hashrate, and all current workers online. Offline/zero-hash accounts
  show red; partial outages, source failures, stale or unknown readings show amber.
  Historical dead-worker counts do not override current worker health. This is
  pool-reported activity, not a direct hardware uptime check. Status also expires
  while a tab is backgrounded; a failed refresh never leaves a green light.
  Summary, chart, Pi and USDT freshness warnings are also re-evaluated locally
  every ten seconds (and on visibility changes), not just on successful fetches.
  Graph labels distinguish our fetch time from the source sample time. The Pi
  only supplies a clock time, not a dated sensor timestamp; that limitation is
  shown explicitly rather than claiming verified sensor freshness.
- Each mining card shows total income, total payout, coin balance, and an
  approximate USDT balance. Yesterday/today-estimate fields are not displayed.
  `/api/crypto/price/{btc|aleo|prl}` reads Gate's public BTC/USDT, ALEO/USDT and PRL/USDT
  last-trade prices (60-second cache). The USDT estimate is the unpaid pool
  balance times that rate, excluding fees/slippage. Price-source and balance
  failures/age are marked independently; market-price outages do not change
  mining health. No USD-to-USDT peg assumption is used.
- The former Coinbase price chart and its API routes have been removed.

## Pearl GPU temperatures

- `/api/crypto/gpu/{mx1|mx2}` reads GPU index, model and core temperature using
  a fixed `nvidia-smi` command over batch-mode SSH as `mx1@mx1` / `mx2@mx2`.
  No passwords are stored; existing Tailscale SSH authorization is used. If its
  approval expires, the dashboard marks telemetry unavailable/stale rather than
  bypassing authorization. No miner configuration or fan settings are changed.
- Each host is cached independently for 300 seconds. `js/gpu-telemetry.js`
  fetches at five-minute intervals while the dashboard is visible on any tab and rechecks freshness
  every ten seconds. Failed fetches retain marked last-known readings, with the
  original sample time; a host with no successful sample shows unavailable.
- These are NVIDIA GPU **core** temperatures, not memory/junction temperatures.

## Discord mining alerts (#cyp)

`mining_watch.py` runs independently of the dashboard/browser via user units
`~/.config/systemd/user/miner-watch.{service,timer}` every five minutes.
It reads fresh F2Pool BTC/ALEO/PRL summaries plus MX1/MX2 SSH/GPU telemetry.
Two consecutive checks in the same non-healthy state trigger an alert: zero
hashrate/no online workers, partial offline workers, or monitoring unavailable.
A successful reading sends a recovery/restored message. Detection normally takes
5–10 minutes plus F2Pool's own reporting delay. Historical dead workers alone do
not trigger an alert; GPU temperature thresholds are not configured.

- Destination: `~/.config/miner-watch/config.json` (Discord #cyp).
- Durable state and pending Discord deliveries: `~/.local/state/miner-watch/`.
  Unchanged incidents do not repeat; failed deliveries retry next run. A crash
  after Discord accepts a message but before local acknowledgement can duplicate it.
- Uses the existing bot token from its private environment files, without copying
  credentials into the repository. Posts have mentions disabled; set #cyp channel
  notifications to **All Messages** for push notifications.
- SSH failures are **not** proof a miner stopped; Tailscale approval expiry is
  reported as monitoring unavailable. No restarts or configuration changes occur.
- This monitor cannot report if this dashboard host itself loses power/network;
  that requires an external heartbeat monitor. Checks run without the browser open.

```bash
systemctl --user status miner-watch.timer
journalctl --user -u miner-watch.service -n 40
~/pi-agent-runtime/.venv/bin/python mining_watch.py --dry-run
systemctl --user disable --now miner-watch.timer  # pause future checks
```

## Verification

```bash
python3 -m unittest tests.test_pi_data tests.test_mining_api tests.test_gpu_api tests.test_mining_watch -v
node --check js/dashboard.js
node tests/test_dashboard_health.js
node tests/test_tab_alerts.js
node --check js/crypto.js
node tests/test_mining_charts.js
node tests/test_mining_health.js
node tests/test_mining_value.js
systemctl --user restart agent-dashboard-collector.service
```

## r-server telemetry

`r_server_metrics.py` reads structured, unprivileged Linux telemetry over the
existing SSH connection. `js/r-server-stats.js` renders uptime, labelled load
averages (not CPU usage), RAM in-use/available, and each of the three drive
capacities with usage meters. HDD mount UUIDs are checked before reporting
capacity; a missing mount never falls back to reporting the underlying SSD.
RAM in-use is total minus MemAvailable, so reclaimable cache is not presented
as unavailable RAM. Data expires after three minutes. Docker Images and its
collector query have been removed; Docker Status remains full-width. The backup
health card is below it, while the cross-tab warning banner remains available.

Tests: `python3 -m unittest tests.test_r_server_metrics -v` and
`node tests/test_r_server_stats.js`.

## Immich backup alerts

`backup_health.py` uses the existing read-only SSH collector to call the fixed
root-owned `/usr/local/sbin/immich-backup-status` helper on r-server. It publishes
allowlisted status only (no passwords, configuration contents, media names, or
raw logs). No HTTP write endpoint was added.

The r-server tab shows backup and verification state/times and HDD capacity.
Failures also display a cross-tab warning banner. Checks cover failed jobs,
disabled timers, wrong/missing backup HDD, unreadable repository, no snapshot in
30 hours, verification older than nine days, and capacity warnings at 85%/95%
or less than 10 GiB free. Failed SSH yields unknown/warning, never green.
The browser refreshes every 30 seconds, independently expires data after three
minutes, and rechecks freshness on visibility changes. These are **dashboard-only
visual alerts**, not email/push notifications when the browser is closed.
A complete database/application restore is still explicitly marked untested.

Tests: `python3 -m unittest tests.test_backup_health -v` and
`node tests/test_backup_health.js`.

## Fellowships shortlist

The Fellowships tab shows verified paid research placements. The next summer intake (Summer 2027 initially) comes first. Other and rolling intakes remain visible. The 1–10 score measures experience fit only. A confirmed date conflict does not hide an eligible intake, but it removes the apply action.

See [Fellowships discovery and review](docs/fellowships-discovery.md) for the weekly command, private files, and targeted eligibility search procedure.

The private data directory is never committed. The shortlist and status controls use these files:

| File | Contents |
|------|----------|
| `source.json` | Operator capture of official pages: paid/research flags, intake, deadline, application link, quoted requirements. |
| `profile.json` | Applicant citizenship, graduation year, availability and experience signals. |
| `reviewed.json` | Operator-reviewed intake records. Take precedence over generated evidence. |
| `verification-approvals.json` | Exact public page URLs approved per discovery lead for optional weekly verification. |
| `generated-evidence.json` | Private evidence from the weekly verifier. The shortlist compares it with the local profile. |
| `status.json` | Application status per opportunity id: `not_applied`, `applied` or `heard_back`, with its source and update time. A matched email also keeps its message id, link and arrival time. |

Each visible card carries three controls: Not applied, Applied and Heard back. A
change writes `status.json` only, so a discovery refresh cannot overwrite it, and
intake availability stays separate. Every status records its source: `manual`
for a change made in the tab, and `email` for a matched receipt.

Set `FELLOWSHIPS_DATA_DIR` in the private systemd EnvironmentFile. The default is
`~/fellowships`. Missing required files report unconfigured. Invalid shortlist
input fails closed. If only `reviewed.json` is unreadable and operator records
are available, the shortlist shows those records with a warning. The route is
`/api/fellowships/shortlist`, cached for up to 60 seconds. The cache ends early at an exact cutoff or review expiry. The tab also shows each lead's last verification result.

Write one status with `POST /api/fellowships/status` and a body of
`{"id": "<opportunity id>", "status": "applied"}`. The route requires the
`X-Dashboard-Token` header, like the mission writes, and it drops the cached
shortlist so the next read shows the change. An unknown id, an unknown status or
body that is not JSON returns 400 and writes nothing. A broken `status.json`
reports `status_error` and leaves the shortlist visible; a status write then
refuses to run, so recorded history is never replaced by guesswork.

### Email receipts

`fellowships_mail.py` reads a mailbox through a read-only adapter that the caller
injects. The intake asks only for messages, so a poll cannot send, move, label or
delete mail. The `run_intake(adapter, now=...)` call returns one result per new
message with the outcome `applied`, `preserved`, `ambiguous`, `unmatched`,
`ignored`, `replied` or `skipped`, so an operator can see what changed.

Four rules decide a status change:

1. Read only messages that arrive after the last check. The checkpoint `mail.json`
   holds the last arrival time and the ids already handled, so a repeat poll, a
   restart or a redelivered message changes nothing twice.
2. Mark an explicit receipt Applied. Mark a substantive reply Heard back.
   Show a supported outcome only when local processing identifies one.
3. Require the sender domain to name one visible opportunity. An exact host match
   wins; a shared parent domain that covers several intakes stays `ambiguous` for
   review and writes nothing.
4. Never overwrite a manual correction. A receipt against a `manual` entry reports
   `preserved` and leaves the operator value in place.

A matched receipt shows its link on the card. Only an `https` link is offered, and
the anchor opens with `rel="noopener noreferrer"`. A broken `mail.json` raises and
is left untouched, like a broken `status.json`.

### Needs review

The Fellowships tab holds relevant emails with uncertain matches or unclear
application content. The review list keeps candidate intakes and message links,
not email text. Select an intake and link the email, or dismiss the item.
Linking changes status only for a locally identified receipt or substantive reply.
Dismissal never changes status. The tab uses the token-protected
`POST /api/fellowships/review` with `{ "id": "<message id>", "action": "dismiss" }`
or `{ "id": "<message id>", "action": "link", "opportunity": "<intake id>" }`.

The link is built from the Proton conversation id alone, under
`https://mail.proton.me/u/0/all-mail/`. The local Career Ops tooling holds no Proton
link route to compare against, so no live check of that route was performed.

### The Proton adapter

`fellowships_mail_proton.py` wraps one Proton label with the installed ProtonLite
client and exposes only a list call and a read call. A scan is new-only: the first
run records the newest arrival as an anchor and reads nothing, so mail that waited
before the intake started is `skipped` and never moves a status. An empty label has
no arrival to anchor, so that run records the whole UTC second of the poll as a
start watermark, and a message that arrives in or after that second is read on the
next run. A start watermark never rounds up to the next second. A message that
arrived in the same second as the cursor comes back again, so a second arrival in
that second cannot be lost; the checkpoint drops the one it already handled.

The scan stops instead of guessing. A repeated page, the page cap, a message time
that is not a whole epoch second, or a read or decrypt failure raises `ScanError`.
The intake then leaves `mail.json` and every status untouched.

Run one check:

1. Open a Proton session once with ProtonLite, outside this repository.
2. Run the command once with `--data-dir <folder>`. The first run reports
   `"seeded": true` and changes no status.
3. Run the same command again to read only new mail.

ProtonLite lives in its own uv tool environment. A run must use that interpreter;
`uv tool dir` prints the folder that holds it:

```
"$(uv tool dir)/protonlite/bin/python" -m fellowships_mail_proton \
  --data-dir "$HOME/fellowships" --label inbox
```

The command prints one JSON document with `seeded`, `checked_at`, `cursor` and
`results`. Exit code 0 means the check finished. Exit code 1 writes one line to
stderr and leaves the checkpoint as it was. `--session` selects a ProtonLite
session file; the default is ProtonLite's own. `FELLOWSHIPS_PROTON_SESSION` and
`FELLOWSHIPS_PROTON_LABEL` set the same values from the environment. Credentials
stay inside ProtonLite; nothing here reads or stores them.

Classification runs locally by default. To opt in to Mistral, set
`MISTRAL_API_KEY` in the poll process environment and add `--mistral-fallback`.
Only relevant unclear messages reach Mistral. The request sends the redacted
subject and body, not sender metadata, message links, or candidate intakes.
Pattern-based redaction is not anonymization. Leave the option off if the
mail must stay local. A suggestion cannot set an intake or status. If the
provider fails, the message stays in Needs review.

**Scheduling is not enabled.** This repository holds no timer and no cron entry.
An operator adds one line on the host that owns the session, for a check every
hour:

```
17 * * * * cd /path/to/dashboard && /home/you/.local/share/uv/tools/protonlite/bin/python -m fellowships_mail_proton --data-dir /home/you/fellowships >> /home/you/fellowships/mail.log 2>&1
```

A systemd timer works the same way: one `Type=oneshot` service with that command,
and one timer with `OnCalendar=hourly`. Serialize the runs, because two scans can
read the same message before either writes the checkpoint.

**Find past emails** is off by default. To configure it:

1. Run `dashboard_server.py` with the interpreter that has ProtonLite installed.
2. Set `FELLOWSHIPS_PROTON_SESSION` in the dashboard service environment to the private session path.
3. Set `FELLOWSHIPS_PROTON_LABEL` if the dashboard must use a label other than `inbox`.
4. Set `mail_history_subject` on the intake record in private `source.json`.

Use a distinctive subject phrase that identifies the intake, not only the program or year.
Use the same mailbox for history and polling because they share message deduplication.
The dashboard sends only the selected intake ID to the token-protected `POST /api/fellowships/history`.
The search reads only the configured label and requires the phrase in the subject.
It does not advance the poll cursor, change the mailbox, or call Mistral.
A subject match does not bypass sender checks or resolve ambiguous mail.

Before you schedule it, run one check against the real session and read the JSON.
The tests prove the adapter with a fake mailbox only.

Tests: `python3 -m unittest tests.test_fellowships tests.test_fellowships_status tests.test_fellowships_mail tests.test_fellowships_mail_proton tests.test_fellowships_review tests.test_fellowships_classify -v`
and `node tests/test_fellowships.js`.

The fixture profile and source are synthetic and use only RFC 2606 documentation hosts.

## Dashboard health safeguards

Sidebar indicators aggregate independent checks per tab: red for reported failures,
amber for warnings/unverified data, hidden when healthy. Hover for the reasons.
Stats covers services, host resources and job results; Crypto covers mining,
USDT valuation, climate and GPU telemetry; r-server covers metrics/storage,
Docker, Homepage reachability and backup protection. Missions covers repo/state
fetch failures and the 26-hour sync limit. Fellowships covers a missing, invalid
or stale source capture. Motorcycle only warns if its index
fails to load. One recovering source never clears another source's active issue.

- Missing, invalid, future-dated or expired collector timestamps cannot show
  integrations as healthy. Service dependencies and Discord heartbeats must be
  positively verified; enabled schedules with last-run errors flag the scheduler
  card and fleet banner without claiming the runner process has stopped.
- Resource, job-result and Docker freshness is re-evaluated every ten seconds
  and on tab visibility changes, even when requests fail. Reads time out and a
  renderer exception cannot permanently lock the refresh loop.
- The cross-origin Homepage badge uses a bounded reachability probe, not iframe
  `load` (which can also fire on error pages); an earlier successful load does not
  mask later outages. Reachability is not a full application-health check.
- Docker fields are escaped, and running-but-unhealthy containers are not green.
  Mission counts include unclassified cards and use the rendered deduplicated
  list; grid click handlers are replaced rather than accumulated each refresh.

## Dependencies

- **gh CLI** — authenticated, for `update_repos.py` and repo create/delete
- **Python 3.11+** — stdlib only
- **SSH key** to r-server for `update_data.py`

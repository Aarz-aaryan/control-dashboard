(() => {
'use strict';

// Fellowships tab: turn the verified shortlist payload into a view model, then
// render it. Eligibility comes from official quoted evidence; the 1-10 score is
// an experience-only fit and never hides an eligible entry.

const MAX_CAPTURE_AGE_MS = 30 * 24 * 60 * 60 * 1000;
const FUTURE_TOLERANCE_MS = 60 * 60 * 1000;
const REFRESH_MS = 300000;

function shortlistView(payload, now = Date.now(), fetchFailed = false) {
    const fail = message => ({status: 'error', open: [], later: [], counts: null, message});
    const unknown = 'Fellowships source unavailable. The verified shortlist is unknown.';
    if (fetchFailed) return fail(unknown);
    if (!payload || typeof payload !== 'object') return fail(unknown);
    if (payload.status === 'unconfigured') {
        return fail(payload.message || 'Fellowships source is not configured on this host.');
    }
    if (payload.status === 'invalid') {
        return fail(payload.message || 'Fellowships source file is invalid.');
    }
    if (payload.status !== 'ok') return fail('Fellowships source returned an unexpected status.');
    const fresh = stamp => {
        const captured = Date.parse(stamp);
        return Number.isFinite(captured) && now - captured <= MAX_CAPTURE_AGE_MS
            && captured - now <= FUTURE_TOLERANCE_MS;
    };
    const source = payload.source || {};
    const operatorFresh = fresh(source.captured_at);
    if (!operatorFresh && !fresh(source.reviewed_at)) {
        return fail(payload.reviewed_intake_error || 'Fellowships source capture is stale or undated. The verified shortlist is unknown.');
    }
    const open = verifiedItems(payload.open);
    const later = verifiedItems(payload.later);
    if (!open || !later) return fail('Fellowships source is malformed. The verified shortlist is unknown.');
    const keep = item => item.reviewed_at ? fresh(item.reviewed_at) : operatorFresh;
    const counts = payload.counts && typeof payload.counts === 'object' ? payload.counts : null;
    const warning = [payload.reviewed_intake_error, payload.review_error].filter(Boolean).join(' ');
    const available = {open: open.filter(keep), later: later.filter(keep), counts, warning};
    if (available.open.length === 0 && available.later.length === 0) {
        return {...available, status: 'empty', message: 'No verified opportunities match the profile right now.'};
    }
    return {...available, status: 'ok', message: null};
}

// Drop any entry whose contract is broken rather than trusting it on the list.
function verifiedItems(items) {
    if (!Array.isArray(items)) return null;
    return items.filter(item => item
        && typeof item.id === 'string'
        && typeof item.title === 'string'
        && typeof item.intake === 'string'
        && Number.isInteger(item.score)
        && item.score >= 1
        && item.score <= 10
        && Array.isArray(item.eligibility));
}

// Application status is operator-owned state that arrives beside the shortlist.
// A record carries {status, source, updated_at}; an absent or broken record is
// simply not recorded yet. An email-driven record may also carry the matched
// message, and only an https link to it is ever offered.
const STATUS_CHOICES = [
    {value: 'not_applied', label: 'Not applied'},
    {value: 'applied', label: 'Applied'},
    {value: 'heard_back', label: 'Heard back'}
];

const OUTCOME_LABELS = [
    {value: 'interview', label: 'Interview'},
    {value: 'action_needed', label: 'Action needed'},
    {value: 'offer', label: 'Offer'},
    {value: 'rejection', label: 'Rejection'}
];

function receiptLink(record) {
    const receipt = record && record.receipt;
    if (!receipt || typeof receipt.link !== 'string' || !receipt.link) return null;
    return /^https:\/\//i.test(receipt.link) ? receipt.link : null;
}

function receiptDay(record) {
    const receipt = record && record.receipt;
    const receivedAt = receipt && typeof receipt.received_at === 'string' ? receipt.received_at : null;
    return receivedAt && receivedAt.length >= 10 ? receivedAt.slice(0, 10) : null;
}

function applicationView(record) {
    const choice = STATUS_CHOICES.find(option => option.value === (record && record.status));
    const source = record && typeof record.source === 'string' && record.source ? record.source : null;
    const updatedAt = record && typeof record.updated_at === 'string' ? record.updated_at : null;
    const outcome = OUTCOME_LABELS.find(option => option.value === (record && record.outcome));
    return {
        status: choice ? choice.value : 'not_applied',
        label: choice ? choice.label : 'Not applied',
        recorded: Boolean(source),
        manual: source === 'manual',
        source,
        updatedAt,
        outcomeLabel: outcome ? outcome.label : null,
        receiptUrl: receiptLink(record),
        receiptDate: receiptDay(record)
    };
}

function provenanceText(view) {
    if (!view.recorded) return 'Not recorded yet.';
    const day = view.updatedAt && view.updatedAt.length >= 10 ? view.updatedAt.slice(0, 10) : '';
    const when = day ? ' on ' + day : '';
    return view.manual ? 'Set manually' + when + '.' : 'Set from ' + view.source + when + '.';
}

const trackerFilters = {
    all: ['All', () => true],
    ready: ['Ready to apply', row => row.Eligibility === 'Eligible' && row['Application status'] === 'Not applied'],
    review: ['Needs review', row => row.Eligibility === 'Needs eligibility review' || Number(row['Mail needs review']) > 0],
    applied: ['Applied', row => row['Application status'] === 'Applied' || replied(row)],
    replied: ['Heard back', replied],
    closed: ['Closed', row => row.Eligibility === 'Closed' || row.Eligibility === 'No longer verified'],
};

function replied(row) {
    const reply = value => Boolean(value) && !['applied', 'not applied'].includes(value.toLowerCase());
    return reply(row['Application status']) || reply(row['Mail status']);
}

function trackerView(rows, filter = 'all', query = '', sort = 'deadline') {
    const needle = query.trim().toLowerCase();
    const name = (a, b) => a.Program.localeCompare(b.Program);
    const cutoff = row => {
        const time = Date.parse(row.Deadline);
        return Number.isFinite(time) ? time : Infinity;
    };
    const byDeadline = (a, b) => cutoff(a) - cutoff(b) || name(a, b);
    const show = (trackerFilters[filter] || trackerFilters.all)[1];
    const byFit = (a, b) => (Number(b.Fit) || 0) - (Number(a.Fit) || 0) || byDeadline(a, b);
    return rows.filter(row => show(row) && (row.Program + ' ' + row.Intake).toLowerCase().includes(needle))
        .sort(sort === 'program' ? name : sort === 'fit' ? byFit : byDeadline);
}

if (typeof module !== 'undefined') {
    module.exports = {applicationView, provenanceText, shortlistView, trackerView};
}

if (typeof document !== 'undefined') {
    (() => {
        const panel = document.getElementById('panel-fellowships');
        const listOpen = document.getElementById('fellowships-open');
        const listLater = document.getElementById('fellowships-later');
        const listClosed = document.getElementById('fellowships-closed');
        if (!panel || !listOpen || !listLater) return;

        let data = null;
        let failed = false;
        let fetching = false;
        let reload = false;
        let writing = false;
        let writeError = null;
        let searching = null;
        let cutoffTimer;
        const historyFeedback = new Map();

        const node = (tag, className, text) => {
            const element = document.createElement(tag);
            if (className) element.className = className;
            if (text !== undefined) element.textContent = text;
            return element;
        };

        const meter = (buckets) => {
            if (!buckets) return '';
            return ['open', 'later', 'closed', 'unresolved', 'ineligible']
                .filter(name => buckets[name])
                .map(name => buckets[name] + ' ' + name)
                .join(', ');
        };

        const readToken = () => fetch('/api/token', {cache: 'no-store'})
            .then(response => {
                if (!response.ok) throw new Error('token ' + response.status);
                return response.text();
            })
            .then(value => String(value).trim())
            .then(value => {
                if (!value) throw new Error('token empty');
                return value;
            });

        const post = (path, body) => readToken().then(value => fetch(path, {
            method: 'POST',
            cache: 'no-store',
            headers: {'Content-Type': 'application/json', 'X-Dashboard-Token': value},
            body: JSON.stringify(body)
        }));

        function refreshAfterWrite() {
            if (fetching) reload = true;
            else load();
        }

        function write(path, body, description) {
            if (writing) return;
            writing = true;
            writeError = null;
            post(path, body)
                .then(response => {
                    if (!response.ok) throw new Error('HTTP ' + response.status);
                    refreshAfterWrite();
                })
                .catch(error => {
                    writeError = 'The ' + description + ' was not saved (' + error.message + '). Try again.';
                    render();
                })
                .finally(() => { writing = false; });
        }

        async function findHistory(id, button, feedback) {
            if (writing) return;
            writing = true;
            writeError = null;
            searching = id;
            historyFeedback.delete(id);
            button.disabled = true;
            feedback.textContent = 'Searching for past emails…';
            let complete = false;
            let message = 'Past email lookup did not complete. Refresh the shortlist before retrying.';
            try {
                const response = await post('/api/fellowships/history', {id});
                if (response.status === 409) {
                    message = 'Past email lookup is not configured for this intake.';
                } else if (response.ok) {
                    const report = await response.json();
                    const fields = ['matched', 'updated', 'review', 'preserved', 'duplicates'];
                    if (report?.ok === true && fields.every(key =>
                        Number.isInteger(report[key]) && report[key] >= 0)) {
                        message = report.matched === 0 ? 'No emails matched the configured subject.'
                            : `Subject matches: ${report.matched}. Status updates: ${report.updated}. `
                              + `Needs review: ${report.review}. Status kept: ${report.preserved}. `
                              + `Already checked: ${report.duplicates}.`;
                        complete = true;
                    }
                }
            } catch {
                // A missing response does not tell us whether the server made changes.
            } finally {
                historyFeedback.set(id, message);
                searching = null;
                writing = false;
                if (complete) refreshAfterWrite();
                else render();
            }
        }

        function messageLink(url, label) {
            const link = node('a', 'fellowship-receipt', label);
            link.href = url;
            link.setAttribute('target', '_blank');
            link.setAttribute('rel', 'noopener noreferrer');
            return link;
        }

        function renderReview(items) {
            const list = document.getElementById('fellowships-review');
            if (!list) return;
            list.replaceChildren();
            if (!data || data.review_error || !Array.isArray(data.review)) {
                list.appendChild(node('p', 'fellowship-meta', 'Email review is unavailable.'));
                return;
            }
            const pending = data.review.filter(record => record && record.state === 'needs_review'
                && typeof record.message_id === 'string');
            if (!pending.length) list.appendChild(node('p', 'fellowship-meta', 'No emails need review.'));
            pending.forEach(record => {
                const row = node('article', 'fellowship-card');
                const kind = record.kind === 'receipt' ? 'Application receipt'
                    : record.kind === 'reply' ? 'Application reply' : 'Unclear application email';
                const receipt = {receipt: record};
                const date = receiptDay(receipt);
                row.appendChild(node('h4', 'fellowship-title', date ? kind + ' | ' + date : kind));
                const url = receiptLink(receipt);
                if (url) row.appendChild(messageLink(url, 'Open the email'));
                const suggestion = OUTCOME_LABELS.find(option => option.value === record.suggestion);
                if (suggestion) row.appendChild(node('p', 'fellowship-meta',
                    'Possible outcome: ' + suggestion.label
                    + (record.suggestion_source === 'model' ? ' (model suggestion)' : '')));
                if (record.fallback_failed) {
                    row.appendChild(node('p', 'fellowship-meta', 'No classifier result. Check the email.'));
                }
                if (record.kind === 'unclear') {
                    row.appendChild(node('p', 'fellowship-meta', 'Linking this email does not change application status.'));
                }
                const controls = node('div', 'fellowship-choices fellowship-application');
                if (items.length) {
                    const select = node('select', 'fellowship-choice');
                    select.setAttribute('aria-label', 'Select an intake to link');
                    const placeholder = node('option', null, 'Select an intake');
                    placeholder.value = '';
                    select.appendChild(placeholder);
                    const candidates = Array.isArray(record.candidates) ? record.candidates : [];
                    items.forEach(item => {
                        const option = node('option', null, [item.title, item.intake, item.organisation]
                            .filter(Boolean).join(' | ') + (candidates.includes(item.id) ? ' (possible match)' : ''));
                        option.value = item.id;
                        select.appendChild(option);
                    });
                    const link = node('button', 'fellowship-choice', 'Link to intake');
                    link.type = 'button';
                    link.disabled = true;
                    select.addEventListener('change', () => { link.disabled = !select.value; });
                    link.addEventListener('click', () => {
                        if (!select.value) return;
                        write('/api/fellowships/review', {id: record.message_id, action: 'link',
                            opportunity: select.value}, 'review change');
                    });
                    controls.appendChild(select);
                    controls.appendChild(link);
                }
                const dismiss = node('button', 'fellowship-choice', 'Dismiss');
                dismiss.type = 'button';
                dismiss.addEventListener('click', () => write('/api/fellowships/review',
                    {id: record.message_id, action: 'dismiss'}, 'review change'));
                controls.appendChild(dismiss);
                row.appendChild(controls);
                list.appendChild(row);
            });
        }

        function statusControls(item) {
            const view = applicationView(item.application);
            const group = node('div', 'fellowship-application');
            group.dataset.status = view.status;
            group.appendChild(node('p', 'fellowship-application-state', view.label));
            if (view.outcomeLabel) {
                group.appendChild(node('p', 'fellowship-outcome', view.outcomeLabel));
            }
            const choices = node('div', 'fellowship-choices');
            STATUS_CHOICES.forEach(choice => {
                const button = node('button', 'fellowship-choice', choice.label);
                button.type = 'button';
                button.dataset.status = choice.value;
                if (choice.value === view.status) button.setAttribute('aria-pressed', 'true');
                button.addEventListener('click', () => write('/api/fellowships/status',
                    {id: item.id, status: choice.value}, 'status change'));
                choices.appendChild(button);
            });
            group.appendChild(choices);
            if (item.history_available === true) {
                const history = node('button', 'fellowship-choice', 'Find past emails');
                history.type = 'button';
                history.disabled = searching !== null;
                const feedback = node('p', 'fellowship-provenance', searching === item.id
                    ? 'Searching for past emails…' : historyFeedback.get(item.id) || '');
                feedback.setAttribute('role', 'status');
                history.addEventListener('click', () => findHistory(item.id, history, feedback));
                choices.appendChild(history);
                group.appendChild(feedback);
            }
            group.appendChild(node('p', 'fellowship-provenance', provenanceText(view)));
            if (view.receiptUrl) {
                group.appendChild(messageLink(view.receiptUrl, view.receiptDate
                    ? 'Open the matched email (received ' + view.receiptDate + ')'
                    : 'Open the matched email'));
            }
            return group;
        }

        function card(item) {
            const article = node('article', 'fellowship-card');
            article.dataset.bucket = item.bucket || '';
            const head = node('header', 'fellowship-head');
            head.appendChild(node('h4', 'fellowship-title', item.title));
            head.appendChild(node('span', 'fellowship-score', item.score + '/10'));
            article.appendChild(head);
            const deadline = item.deadline
                ? 'Deadline: ' + [item.deadline, item.deadline_timezone].filter(Boolean).join(' ')
                : 'Deadline not stated';
            const dates = [item.start_date, item.end_date].filter(Boolean);
            article.appendChild(node('p', 'fellowship-meta',
                [item.organisation, item.intake, 'Paid research', deadline].filter(Boolean).join(' | ')));
            if (dates.length) article.appendChild(node('p', 'fellowship-meta', 'Placement dates: ' + dates.join(' to ')));
            if (item.date_conflict) {
                article.appendChild(node('p', 'fellowship-meta', 'Date conflict: ' + item.date_conflict));
            }
            const cutoff = item.deadline_at == null ? Infinity : Date.parse(item.deadline_at);
            const window = Date.now() >= cutoff ? 'closed' : item.application_window;
            if (window) {
                article.appendChild(node('p', 'fellowship-meta', 'Application window: ' + window));
            }
            article.appendChild(node('p', 'fellowship-score-note', item.score_explanation));
            const list = node('ul', 'fellowship-eligibility');
            item.eligibility.forEach(line => {
                const row = node('li', 'fellowship-requirement');
                row.appendChild(node('span', 'fellowship-req', line.label));
                const evidence = (line && line.evidence) || {};
                if (evidence.quote) row.appendChild(node('q', 'fellowship-quote', evidence.quote));
                if (evidence.source_url) {
                    const label = evidence.method === 'targeted_web' ? 'Targeted search source' : 'Official source';
                    const source = node('a', 'fellowship-evidence', label);
                    source.href = evidence.source_url;
                    source.rel = 'noopener noreferrer';
                    row.appendChild(source);
                }
                list.appendChild(row);
            });
            article.appendChild(list);
            for (const url of item.lead_urls || []) {
                const source = node('a', 'fellowship-evidence', 'Discovery lead');
                source.href = url;
                source.rel = 'noopener noreferrer';
                article.appendChild(source);
            }
            const ready = window !== 'closed' && Date.now() < cutoff
                && item.ready_to_apply === true && !item.date_conflict;
            const apply = node('a', 'fellowship-apply', ready ? 'Open application' : 'View program');
            apply.href = (ready ? item.application_url : item.official_url) || '#';
            apply.rel = 'noopener noreferrer';
            if (ready && Number.isFinite(cutoff)) {
                apply.addEventListener('click', event => {
                    if (Date.now() < cutoff) return;
                    event.preventDefault();
                    render();
                });
            }
            article.appendChild(apply);
            article.appendChild(statusControls(item));
            return article;
        }

        function renderVerification(progress) {
            const details = document.getElementById('fellowships-verification');
            if (!details) return;
            const outcomes = Array.isArray(progress?.outcomes) ? progress.outcomes : [];
            details.hidden = outcomes.length === 0;
            const run = document.getElementById('fellowships-verification-run');
            if (run) run.textContent = progress?.generated_at ? 'Last saved run: ' + progress.generated_at : '';
            const list = document.getElementById('fellowships-verification-outcomes');
            list?.replaceChildren(...outcomes.map(item => node('li', 'fellowship-meta',
                `${item.id}: ${item.status}. ${item.reason}`
                + (item.checked_at ? ' Check started: ' + item.checked_at + '.' : '')
                + (item.retained ? ' Prior evidence retained at this run.' : ''))));
        }

        const get = id => document.getElementById('fellowships-' + id);
        const search = get('search');
        const sort = get('sort');
        const filters = get('filters');
        const metrics = get('metrics');
        const refresh = get('refresh');
        const filterButtons = new Map();
        const metricCards = new Map();
        let selected = 'all';
        let lastTracker = null;

        const formatDeadline = value => {
            if (!Number.isFinite(Date.parse(value))) return '—';
            return new Intl.DateTimeFormat(undefined, value.includes('T')
                ? {dateStyle: 'medium', timeStyle: 'short'}
                : {dateStyle: 'medium', timeZone: 'UTC'}).format(new Date(value));
        };
        const tones = new Map([
            ['Eligible', 'offer'], ['Needs eligibility review', 'review'], ['Date conflict', 'blocked'],
            ['Applied', 'applied'], ['Heard back', 'other'], ['Interview', 'interview'],
            ['Offer', 'offer'], ['Action needed', 'review'], ['Rejected', 'rejected'], ['Rejection', 'rejected'],
        ]);
        const pill = label => node('span', 'co-pill co-pill-' + (tones.get(label) || 'muted'), label || '—');
        function external(text, url, style = 'co-chip-link') {
            if (!url) return null;
            const link = node('a', style, text);
            link.href = url;
            link.target = '_blank';
            link.rel = 'noopener noreferrer';
            return link;
        }

        function selectFilter(key) {
            selected = key;
            drawTrackerRows();
        }

        function initTracker() {
            if (!filters || !metrics) return;
            for (const [key, [label]] of Object.entries(trackerFilters)) {
                const control = node('button', 'co-view-btn', label);
                control.type = 'button';
                const count = node('span', 'co-view-count');
                control.append(count);
                control.addEventListener('click', () => selectFilter(key));
                filters.append(control);
                filterButtons.set(key, {control, count});
            }
            for (const [key, label, hint] of [
                ['all', 'Tracked intakes', 'All rows in Nextcloud'],
                ['ready', 'Ready to apply', 'Eligible and not yet applied'],
                ['review', 'Needs review', 'Eligibility or application mail'],
                ['replied', 'Heard back', 'Recorded responses'],
            ]) {
                const card = node('button', 'co-metric-card');
                card.type = 'button';
                const value = node('span', 'co-metric-value', '—');
                card.append(node('span', 'co-metric-label', label), value, node('span', 'co-metric-detail', hint));
                card.addEventListener('click', () => selectFilter(key));
                metrics.append(card);
                metricCards.set(key, {control: card, count: value});
            }
            search?.addEventListener('input', drawTrackerRows);
            sort?.addEventListener('change', drawTrackerRows);
        }

        function showTrackerDetail(item) {
            const dialog = get('detail');
            const body = get('detail-body');
            if (!dialog || !body) return;
            get('detail-title').textContent = item.Program;
            const fields = node('dl', 'fellowship-detail-grid');
            for (const [key, value] of [
                ['Intake', item.Intake], ['Eligibility', item.Eligibility], ['Application', item['Application status']],
                ['Mail status', item['Mail status']], ['Mail needs review', item['Mail needs review']],
                ['Deadline (local time)', formatDeadline(item.Deadline)],
                ['Published cutoff', item.Deadline?.includes('T') ? item.Deadline : ''],
                ['Experience fit', item.Fit ? item.Fit + ' / 10' : 'Not scored'],
            ]) {
                if (!value) continue;
                fields.append(node('dt', '', key), node('dd', '', value));
            }
            const actions = node('div', 'fellowship-detail-actions');
            for (const link of [external('Official program page ↗', item['Official page']),
                external('Open Fellowships in Nextcloud ↗', lastTracker?.url, 'co-ext-link')]) {
                if (link) actions.append(link);
            }
            body.replaceChildren(fields,
                node('p', 'fellowship-meta', item['Fit explanation'] || 'The score measures experience fit, not acceptance odds.'), actions);
            if (!dialog.open) dialog.showModal();
        }

        function drawTrackerRows() {
            const tbody = get('tracker-rows');
            if (!tbody) return;
            const ok = lastTracker?.status === 'ok';
            const all = ok ? lastTracker.rows : [];
            const shown = trackerView(all, selected, search?.value || '', sort?.value || 'deadline');
            for (const [group, selectedClass] of [[filterButtons, 'active'], [metricCards, 'is-selected']]) {
                for (const [key, {control, count}] of group) {
                    count.textContent = ok ? all.filter(trackerFilters[key][1]).length : '—';
                    control.classList.toggle(selectedClass, key === selected);
                    control.setAttribute('aria-pressed', String(key === selected));
                    control.disabled = !ok;
                }
            }
            const focusedProgram = tbody.contains(document.activeElement) ? document.activeElement?.dataset.intake : null;
            const focusTargets = new Map();
            tbody.replaceChildren();
            for (const item of shown) {
                const row = node('tr');
                const program = node('td');
                const button = node('button', 'co-company-name fellowship-program', item.Program);
                button.type = 'button';
                button.dataset.intake = item['Intake ID'];
                button.addEventListener('click', () => showTrackerDetail(item));
                program.append(button, node('div', 'co-role-title', item.Intake || 'Intake not specified'));
                focusTargets.set(item['Intake ID'], button);
                const eligibility = node('td');
                eligibility.append(pill(item.Eligibility));
                const application = node('td');
                application.append(pill(item['Application status']));
                if (item['Mail status'] && item['Mail status'] !== item['Application status']) {
                    application.append(node('div', 'co-role-title', 'Mail: ' + item['Mail status']));
                }
                if (Number(item['Mail needs review']) > 0) application.append(node('div', 'co-inline-note', item['Mail needs review'] + ' mail to review'));
                const deadline = node('td', 'fellowship-deadline', formatDeadline(item.Deadline));
                if (item.Deadline?.includes('T')) deadline.title = 'Official cutoff: ' + item.Deadline;
                const score = Number(item.Fit);
                const fit = node('td', 'co-fit-val ' + (score >= 8 ? 'co-fit-high' : score >= 5 ? 'co-fit-mid' : 'co-fit-low'), item.Fit || '—');
                const links = node('td');
                const official = external('Official ↗', item['Official page']);
                if (official) links.append(official);
                row.append(program, eligibility, application, deadline, fit, links);
                tbody.append(row);
            }
            if (focusedProgram) focusTargets.get(focusedProgram)?.focus({preventScroll: true});
            if (!shown.length) {
                const row = node('tr');
                const message = !ok ? 'Nextcloud rows are unavailable.' : !all.length
                    ? 'No fellowships are in Nextcloud yet.' : 'No intakes match these filters.';
                const cell = node('td', 'co-empty-cell', message);
                cell.colSpan = 6;
                row.append(cell);
                tbody.append(row);
            }
            get('row-count').textContent = ok ? shown.length + ' of ' + all.length + ' intakes' : '—';
        }

        function renderNextcloud(tracker) {
            const section = get('nextcloud');
            const local = get('local');
            const open = get('table-link');
            if (!section || !local || !open) return false;
            section.hidden = !tracker;
            local.hidden = Boolean(tracker);
            lastTracker = tracker;
            if (!tracker) return false;
            open.hidden = tracker.status !== 'ok' || !tracker.url;
            if (!open.hidden) open.href = tracker.url;
            drawTrackerRows();
            return true;
        }

        function render() {
            clearTimeout(cutoffTimer);
            renderVerification(failed ? null : data?.verification_progress);
            const now = Date.now();
            const view = shortlistView(data, now, failed);
            const status = document.getElementById('fellowships-status');
            const summary = document.getElementById('fellowships-summary');
            const tracker = data?.nextcloud || (failed && lastTracker ? {status: 'unavailable'} : null);
            const health = get('health');
            const sync = get('sync');
            const setHealth = level => {
                if (health) health.className = 'co-health-banner is-' + level;
            };
            if (renderNextcloud(tracker)) {
                const ok = tracker.status === 'ok';
                const level = !ok ? 'error' : tracker.stale ? 'warning' : 'healthy';
                const message = !ok ? 'Nextcloud is unavailable'
                    : tracker.stale ? 'Automatic updates are overdue' : 'Connected to Nextcloud';
                if (status) {
                    status.textContent = message;
                    status.dataset.level = level;
                }
                setHealth(!ok ? 'error' : tracker.stale ? 'warn' : 'ok');
                if (summary) summary.textContent = !ok ? 'Try refreshing. No tracker rows are shown.'
                    : tracker.stale ? 'Check eligibility on the official page before applying.'
                    : 'Browse paid research placements. Edit status and notes in Nextcloud.';
                if (sync) sync.textContent = tracker.published_at ? 'Synced ' + formatDeadline(tracker.published_at) : 'Sync time unavailable';
                globalThis.window?.DashboardAlerts?.set?.('fellowships', 'source', level === 'healthy' ? null : message, level);
                return;
            }
            if (sync) sync.textContent = 'Local shortlist';
            setHealth(view.status === 'ok' ? 'ok' : view.status === 'empty' ? 'warn' : 'error');
            listOpen.replaceChildren();
            listLater.replaceChildren();
            const closed = failed || data?.status !== 'ok' ? []
                : (verifiedItems(data.closed) || []).filter(item => item.application_window === 'closed');
            listClosed?.replaceChildren(...closed.map(card));
            renderReview([...view.open, ...view.later, ...closed]);
            const setAlert = (message, level) => {
                globalThis.window?.DashboardAlerts?.set?.('fellowships', 'source', message, level);
            };
            if (view.status !== 'ok' && view.status !== 'empty') {
                if (status) {
                    status.textContent = writeError || view.message;
                    status.dataset.level = 'error';
                }
                if (summary) summary.textContent = '';
                setAlert(view.message, 'error');
                return;
            }
            if (status) {
                status.textContent = writeError || (view.status === 'empty'
                    ? view.message
                    : view.open.length + ' confirmed for the priority intake, ' + view.later.length + ' for other intakes.');
                if (view.warning) status.textContent += ' ' + view.warning;
                status.dataset.level = writeError ? 'error' : (view.status === 'empty' || view.warning ? 'warning' : 'healthy');
            }
            if (summary) {
                const counts = meter(view.counts);
                summary.textContent = 'Eligibility checked against official pages and reviewed evidence. '
                    + (counts
                        ? 'Counted: ' + counts + '. Only tracked closed intakes are shown. Unresolved and ineligible rounds stay off this list.'
                        : 'Every listed requirement carries quoted official evidence.');
            }
            setAlert(writeError || view.warning || null, writeError ? 'error' : 'warning');
            view.open.forEach(item => listOpen.appendChild(card(item)));
            view.later.forEach(item => listLater.appendChild(card(item)));
            const next = [...view.open, ...view.later]
                .map(item => Date.parse(item.deadline_at) - now)
                .filter(delay => delay > 0 && delay <= REFRESH_MS);
            if (next.length) cutoffTimer = setTimeout(render, Math.min(...next));
        }

        function load() {
            if (fetching) return;
            fetching = true;
            if (refresh) refresh.disabled = true;
            fetch('/api/fellowships/shortlist', {cache: 'no-store', headers: {Accept: 'application/json'}})
                .then(response => {
                    if (!response.ok) throw new Error('shortlist ' + response.status);
                    return response.json();
                })
                .then(payload => {
                    data = payload;
                    failed = false;
                })
                .catch(() => {
                    data = null;
                    failed = true;
                })
                .then(() => {
                    fetching = false;
                    if (refresh) refresh.disabled = false;
                    if (reload) {
                        reload = false;
                        load();
                    } else render();
                });
        }

        initTracker();
        refresh?.addEventListener('click', load);
        load();
        setInterval(load, REFRESH_MS);
        document.addEventListener('visibilitychange', () => {
            if (!document.hidden) load();
        });
    })();
}
})();

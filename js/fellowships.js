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
    const open = verifiedItems(payload.open);
    const later = verifiedItems(payload.later);
    if (!open || !later) return fail('Fellowships source is malformed. The verified shortlist is unknown.');
    const counts = payload.counts && typeof payload.counts === 'object' ? payload.counts : null;
    const captured = Date.parse(payload.source && payload.source.captured_at);
    if (!Number.isFinite(captured) || now - captured > MAX_CAPTURE_AGE_MS || captured - now > FUTURE_TOLERANCE_MS) {
        return fail('Fellowships source capture is stale or undated. The verified shortlist is unknown.');
    }
    if (open.length === 0 && later.length === 0) {
        return {status: 'empty', open, later, counts, message: 'No verified opportunities match the profile right now.'};
    }
    return {status: 'ok', open, later, counts, message: null};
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

if (typeof module !== 'undefined') module.exports = {shortlistView};

if (typeof document !== 'undefined') {
    (() => {
        const panel = document.getElementById('panel-fellowships');
        const listOpen = document.getElementById('fellowships-open');
        const listLater = document.getElementById('fellowships-later');
        if (!panel || !listOpen || !listLater) return;

        let data = null;
        let failed = false;
        let fetching = false;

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

        function card(item) {
            const article = node('article', 'fellowship-card');
            article.dataset.bucket = item.bucket || '';
            const head = node('header', 'fellowship-head');
            head.appendChild(node('h4', 'fellowship-title', item.title));
            head.appendChild(node('span', 'fellowship-score', item.score + '/10'));
            article.appendChild(head);
            const deadline = item.deadline ? 'closes ' + item.deadline : 'no deadline';
            article.appendChild(node('p', 'fellowship-meta',
                [item.organisation, item.intake, deadline].filter(Boolean).join(' | ')));
            article.appendChild(node('p', 'fellowship-score-note', item.score_explanation));
            const list = node('ul', 'fellowship-eligibility');
            item.eligibility.forEach(line => {
                const row = node('li', 'fellowship-requirement');
                row.appendChild(node('span', 'fellowship-req', line.label));
                const evidence = (line && line.evidence) || {};
                if (evidence.quote) row.appendChild(node('q', 'fellowship-quote', evidence.quote));
                if (evidence.source_url) {
                    const source = node('a', 'fellowship-evidence', 'official source');
                    source.href = evidence.source_url;
                    source.rel = 'noopener noreferrer';
                    row.appendChild(source);
                }
                list.appendChild(row);
            });
            article.appendChild(list);
            const apply = node('a', 'fellowship-apply', 'Open application');
            apply.href = item.application_url || '#';
            apply.rel = 'noopener noreferrer';
            article.appendChild(apply);
            return article;
        }

        function render() {
            const view = shortlistView(data, Date.now(), failed);
            const status = document.getElementById('fellowships-status');
            const summary = document.getElementById('fellowships-summary');
            listOpen.replaceChildren();
            listLater.replaceChildren();
            const setAlert = (message, level) => {
                globalThis.window?.DashboardAlerts?.set?.('fellowships', 'source', message, level);
            };
            if (view.status !== 'ok' && view.status !== 'empty') {
                if (status) {
                    status.textContent = view.message;
                    status.dataset.level = 'error';
                }
                if (summary) summary.textContent = '';
                setAlert(view.message, 'error');
                return;
            }
            if (status) {
                status.textContent = view.status === 'empty'
                    ? view.message
                    : view.open.length + ' confirmed now, ' + view.later.length + ' with a later intake.';
                status.dataset.level = view.status === 'empty' ? 'warning' : 'healthy';
            }
            if (summary) {
                const counts = meter(view.counts);
                summary.textContent = 'Verified against official pages. '
                    + (counts
                        ? 'Counted: ' + counts + '. Closed, unresolved and ineligible rounds stay off this list.'
                        : 'Every listed requirement carries quoted official evidence.');
            }
            setAlert(null, 'warning');
            view.open.forEach(item => listOpen.appendChild(card(item)));
            view.later.forEach(item => listLater.appendChild(card(item)));
        }

        function load() {
            if (fetching) return;
            fetching = true;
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
                    render();
                });
        }

        load();
        setInterval(load, REFRESH_MS);
        document.addEventListener('visibilitychange', () => {
            if (!document.hidden) load();
        });
    })();
}

'use strict';

// Behaviour of the Fellowships panel view model and its DOM render.
// Public interface: shortlistView(payload, now, fetchFailed) plus the panel
// bootstrap in js/fellowships.js.

const assert = require('assert');
const vm = require('vm');
const fs = require('fs');
const path = require('path');

const {shortlistView} = require('../js/fellowships.js');

const NOW = Date.UTC(2026, 11, 26, 9, 0, 0);
const DAY = 24 * 60 * 60 * 1000;

// The Python layer owns every decision. This payload mirrors its documented
// envelope so the view model is tested against the real contract.
const okPayload = {
    status: 'ok',
    generated_at: '2026-12-26T09:00:00+00:00',
    source: {name: 'Official fellowship pages', captured_at: '2026-12-20T10:00:00Z', record_count: 9},
    counts: {open: 2, later: 2, closed: 1, unresolved: 1, ineligible: 3},
    hidden: [],
    open: [
        {
            id: 'summer-2027-uk-lab',
            title: 'Summer Research Fellowship 2027',
            organisation: 'Example Institute of Research',
            official_url: 'https://research.example.org/fellowships/summer-2027',
            application_url: 'https://apply.research.example.org/summer-2027',
            intake: 'Summer 2027',
            deadline: '2027-01-15',
            bucket: 'open',
            score: 7,
            score_explanation: 'Matched 2 of 3 experience signals: python, statistics. Missing: lab_research.',
            eligibility: [
                {
                    label: 'Citizen of the UK or Ireland',
                    evidence: {
                        source_url: 'https://research.example.org/fellowships/eligibility',
                        quote: 'Applicants must be citizens of the UK or Ireland.',
                        retrieved_at: '2026-12-20'
                    }
                }
            ]
        },
        {
            id: 'summer-2027-eu-institute',
            title: 'Undergraduate Research Studentship',
            organisation: 'Example European Institute',
            official_url: 'https://europe.example.org/studentships/2027',
            application_url: 'https://europe.example.org/studentships/2027/apply',
            intake: 'Summer 2027',
            deadline: '2027-02-28',
            bucket: 'open',
            score: 4,
            score_explanation: 'Matched 1 of 3 experience signals: python. Missing: publication, mathematics.',
            eligibility: [
                {
                    label: 'Citizen of the UK, Ireland or Germany',
                    evidence: {
                        source_url: 'https://europe.example.org/studentships/eligibility',
                        quote: 'Open to citizens of the UK, Ireland and Germany.',
                        retrieved_at: '2026-12-20'
                    }
                }
            ]
        }
    ],
    later: [
        {
            id: 'autumn-2027-institute',
            title: 'Autumn Laboratory Placement',
            organisation: 'Example Institute of Technology',
            official_url: 'https://tech.example.org/placements/autumn-2027',
            application_url: 'https://tech.example.org/placements/autumn-2027/apply',
            intake: 'Autumn 2027',
            deadline: '2027-05-01',
            bucket: 'later',
            score: 10,
            score_explanation: 'Matched 2 of 2 experience signals: python, statistics.',
            eligibility: [
                {
                    label: 'Citizen of the UK or Ireland',
                    evidence: {
                        source_url: 'https://tech.example.org/placements/eligibility',
                        quote: 'Applicants must be citizens of the UK or Ireland.',
                        retrieved_at: '2026-12-20'
                    }
                }
            ]
        },
        {
            id: 'rolling-2028-programme',
            title: 'Rolling Research Programme',
            organisation: 'Example Science Trust',
            official_url: 'https://science.example.org/rolling',
            application_url: 'https://science.example.org/rolling/apply',
            intake: 'Rolling',
            deadline: null,
            bucket: 'later',
            score: 5,
            score_explanation: 'Matched 2 of 4 experience signals: python, statistics. Missing: lab_research, publication.',
            eligibility: [
                {
                    label: 'Graduating in 2028 or earlier',
                    evidence: {
                        source_url: 'https://science.example.org/rolling/eligibility',
                        quote: 'Applicants must graduate by 2028.',
                        retrieved_at: '2026-12-20'
                    }
                }
            ]
        }
    ]
};

function clone(value) {
    return JSON.parse(JSON.stringify(value));
}

function testOkViewKeepsBothBuckets() {
    const view = shortlistView(okPayload, NOW);
    assert.strictEqual(view.status, 'ok');
    assert.strictEqual(view.message, null);
    assert.strictEqual(view.open.length, 2);
    assert.strictEqual(view.later.length, 2);
    assert.deepStrictEqual(view.counts, okPayload.counts);
    console.log('ok: both buckets are kept');
}

function testFailClosed() {
    const fallback = /unavailable|unknown|not configured|invalid|stale/i;
    assert.strictEqual(shortlistView(null, NOW).status, 'error');
    assert.match(shortlistView(null, NOW).message, fallback);
    assert.strictEqual(shortlistView(okPayload, NOW, true).status, 'error');
    assert.strictEqual(
        shortlistView({status: 'unconfigured', message: 'Fellowships source is not configured.'}, NOW).status,
        'error'
    );
    assert.strictEqual(shortlistView({status: 'ok', open: 'nope', later: []}, NOW).status, 'error');
    console.log('ok: unavailable and unconfigured payloads fail closed');
}

function testStaleCaptureFailsClosed() {
    const view = shortlistView(okPayload, NOW + 31 * DAY);
    assert.strictEqual(view.status, 'error');
    assert.match(view.message, /stale|unknown/i);
    assert.strictEqual(shortlistView(okPayload, NOW).status, 'ok');
    console.log('ok: an old source capture is reported as unknown');
}

function testBrokenEntryIsDropped() {
    const corrupted = clone(okPayload);
    corrupted.open[0].score = 0;
    const view = shortlistView(corrupted, NOW);
    assert.strictEqual(view.open.length, 1);
    assert.strictEqual(view.open[0].id, 'summer-2027-eu-institute');
    console.log('ok: an entry with a broken score never reaches the list');
}

function testEmptyPayload() {
    const view = shortlistView({
        status: 'ok',
        source: {captured_at: '2026-12-26T00:00:00Z', record_count: 0},
        open: [],
        later: [],
        counts: {open: 0, later: 0, closed: 0, unresolved: 0, ineligible: 0}
    }, NOW);
    assert.strictEqual(view.status, 'empty');
    assert.match(view.message, /no verified opportunities/i);
    console.log('ok: an empty shortlist is announced, not hidden');
}

function fakeElement() {
    return {
        dataset: {},
        hidden: false,
        textContent: '',
        className: '',
        href: '',
        children: [],
        attributes: {},
        replaceChildren() {
            this.children = [];
        },
        appendChild(child) {
            this.children.push(child);
            return child;
        },
        setAttribute(name, value) {
            this.attributes[name] = String(value);
        }
    };
}

const PANEL_IDS = [
    'panel-fellowships',
    'fellowships-status',
    'fellowships-summary',
    'fellowships-open',
    'fellowships-later'
];

function runPanel(fetchImpl) {
    const elements = {};
    PANEL_IDS.forEach(id => {
        elements[id] = fakeElement();
    });
    const alerts = [];
    const document = {
        hidden: false,
        getElementById: id => elements[id] || null,
        createElement: () => fakeElement(),
        addEventListener() {}
    };
    const context = {
        document,
        fetch: fetchImpl,
        setInterval() {},
        clearInterval() {},
        setTimeout() {},
        Date: class extends Date { static now() { return NOW; } },
        Number,
        console,
        window: {DashboardAlerts: {set: (...args) => alerts.push(args)}}
    };
    context.globalThis = context;
    const code = fs.readFileSync(path.join(__dirname, '..', 'js', 'fellowships.js'), 'utf8');
    vm.runInNewContext(code, context);
    return {elements, alerts};
}

function settle() {
    return new Promise(resolve => setTimeout(resolve, 30));
}

function textOf(element) {
    return [element.textContent, ...element.children.map(textOf)].filter(Boolean).join(' ');
}

function testPanelRendersConfirmedEntries() {
    const {elements, alerts} = runPanel(async () => ({ok: true, json: async () => okPayload}));
    return settle().then(() => {
        assert.strictEqual(elements['fellowships-open'].children.length, 2, 'one card per open opportunity');
        assert.strictEqual(elements['fellowships-later'].children.length, 2, 'later intakes stay visible');
        const openText = textOf(elements['fellowships-open'].children[0]);
        assert.match(openText, /Summer Research Fellowship 2027/);
        assert.match(openText, /7\/10/);
        assert.match(openText, /Matched 2 of 3 experience signals/);
        assert.match(openText, /Applicants must be citizens of the UK or Ireland/);
        assert.match(openText, /2027-01-15/);
        assert.match(textOf(elements['fellowships-later'].children[1]), /Rolling/);
        assert.match(elements['fellowships-summary'].textContent, /1 unresolved/);
        assert.match(elements['fellowships-status'].textContent, /2 confirmed for the priority intake/);
        assert.strictEqual(alerts.length >= 1, true);
        assert.strictEqual(alerts[0][0], 'fellowships');
        assert.strictEqual(alerts[0][2], null, 'a healthy shortlist clears the tab badge');
        console.log('ok: panel renders confirmed entries with score, evidence and intake');
    });
}

function testFreshReviewedIntakeShowsConflictWithoutAnApplyAction() {
    const payload = clone(okPayload);
    const reviewDate = new Date(NOW).toISOString();
    payload.source.reviewed_at = reviewDate;
    payload.source.captured_at = '2025-01-01T00:00:00Z';
    Object.assign(payload.open[0], {
        reviewed_at: reviewDate, ready_to_apply: false, application_window: 'open',
        date_conflict: 'Overlaps with an exam.', start_date: '2027-06-01',
        lead_urls: ['https://example.org/lead'],
    });
    payload.open[0].eligibility[0].evidence.method = 'targeted_web';
    const {elements} = runPanel(async () => ({ok: true, json: async () => payload}));
    return settle().then(() => {
        const list = elements['fellowships-open'];
        assert.strictEqual(list.children.length, 1);
        const card = textOf(list.children[0]);
        assert.match(card, /Date conflict: Overlaps with an exam/);
        assert.match(card, /2027-06-01/);
        assert.match(card, /Targeted search source/);
        assert.match(card, /Discovery lead/);
        assert.doesNotMatch(card, /Open application/);
    });
}

function testPanelReportsAnUnavailableSource() {
    const {elements, alerts} = runPanel(async () => {
        throw new Error('offline');
    });
    return settle().then(() => {
        assert.strictEqual(elements['fellowships-open'].children.length, 0);
        assert.strictEqual(elements['fellowships-later'].children.length, 0);
        assert.match(elements['fellowships-status'].textContent, /unavailable|unknown/i);
        const raised = alerts.filter(call => call[2]);
        assert.strictEqual(raised.length, 1, 'an unavailable source must raise a tab alert');
        assert.strictEqual(raised[0][3], 'error');
        console.log('ok: an unavailable source is reported, not shown as an empty list');
    });
}

testOkViewKeepsBothBuckets();
testFailClosed();
testStaleCaptureFailsClosed();
testBrokenEntryIsDropped();
testEmptyPayload();

Promise.resolve()
    .then(testPanelRendersConfirmedEntries)
    .then(testFreshReviewedIntakeShowsConflictWithoutAnApplyAction)
    .then(testPanelReportsAnUnavailableSource)
    .then(() => console.log('all fellowships view tests passed'))
    .catch(error => {
        console.error(error);
        process.exitCode = 1;
    });

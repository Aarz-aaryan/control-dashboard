'use strict';

// Behaviour of the Fellowships panel view model and its DOM render.
// Public interface: shortlistView(payload, now, fetchFailed) plus the panel
// bootstrap in js/fellowships.js.

const assert = require('assert');
const vm = require('vm');
const fs = require('fs');
const path = require('path');

const {applicationView, provenanceText, shortlistView, trackerView} = require('../js/fellowships.js');

const trackerRows = [
    {Program: 'CERN', Intake: 'Summer 2027', Eligibility: 'Needs eligibility review', 'Application status': 'Not applied', Deadline: '2027-01-21'},
    {Program: 'Robotics', Intake: 'Summer 2027', Eligibility: 'Eligible', 'Application status': 'Not applied', Deadline: '2027-03-01', Fit: '9'},
    {Program: 'AI lab', Intake: 'Fall 2027', Eligibility: 'Eligible', 'Application status': 'Applied', 'Mail status': 'Interview', 'Mail needs review': '1', Fit: '6'},
    {Program: 'Computing', Intake: 'Summer 2026', Eligibility: 'Closed', 'Application status': 'Not applied'},
];
const trackerNames = (...args) => trackerView(trackerRows, ...args).map(row => row.Program);
assert.deepStrictEqual(trackerNames('review'), ['CERN', 'AI lab']);
assert.deepStrictEqual(trackerNames('ready'), ['Robotics']);
assert.deepStrictEqual(trackerNames('replied'), ['AI lab']);
assert.deepStrictEqual(trackerNames('closed'), ['Computing']);
assert.deepStrictEqual(trackerNames('all', 'summer 2027', 'fit'), ['Robotics', 'CERN']);
assert.deepStrictEqual(trackerNames('all', '', 'program'), ['AI lab', 'CERN', 'Computing', 'Robotics']);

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
        listeners: {},
        replaceChildren(...children) {
            this.children = children;
        },
        appendChild(child) {
            this.children.push(child);
            return child;
        },
        setAttribute(name, value) {
            this.attributes[name] = String(value);
        },
        addEventListener(type, handler) {
            this.listeners[type] = (this.listeners[type] || []).concat([handler]);
        },
        click() {
            (this.listeners.click || []).forEach(handler => handler({}));
        }
    };
}

const PANEL_IDS = [
    'panel-fellowships',
    'fellowships-status',
    'fellowships-summary',
    'fellowships-open',
    'fellowships-later',
    'fellowships-closed',
    'fellowships-review',
    'fellowships-verification',
    'fellowships-verification-run',
    'fellowships-verification-outcomes'
];

function runPanel(fetchImpl, {now = () => NOW, timeout = () => {}, clearTimeout = () => {}} = {}) {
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
        setTimeout: timeout,
        clearTimeout,
        Date: class extends Date { static now() { return now(); } },
        Number,
        console,
        window: {DashboardAlerts: {set: (...args) => alerts.push(args)}}
    };
    context.globalThis = context;
    const code = fs.readFileSync(path.join(__dirname, '..', 'js', 'fellowships.js'), 'utf8');
    // Dashboard classic scripts share a lexical environment.
    vm.runInNewContext('const REFRESH_MS = 30000;\n' + code, context);
    return {elements, alerts};
}

async function testVerificationProgressIsVisibleEvenWithoutFreshShortlistEvidence() {
    const served = {status: 'ok', open: [], later: [], verification_progress: {
        generated_at: '2026-12-26T09:00:00Z', outcomes: [
            {id: 'failed-lab', status: 'held', reason: 'Extractor timed out.'},
            {id: 'queued-lab', status: 'deferred', reason: 'Queued.', retained: true}
        ]}};
    const {elements} = runPanel(async () => ({ok: true, json: async () => served}));
    await settle();
    assert.strictEqual(elements['fellowships-verification'].hidden, false);
    assert.match(textOf(elements['fellowships-verification-run']), /2026-12-26/);
    const rendered = textOf(elements['fellowships-verification-outcomes']);
    assert.match(rendered, /failed-lab.*held.*Extractor timed out/i);
    assert.match(rendered, /queued-lab.*deferred.*retained/i);
}

async function testExactCutoffDisablesTheRenderedApplyLinkWithoutAnotherFetch() {
    const served = clone(okPayload);
    const cutoff = Date.parse('2026-12-26T10:00:00+01:00');
    let now = cutoff - 1;
    let timer;
    let loads = 0;
    served.open = [{...served.open[0], application_window: 'open', ready_to_apply: true,
        deadline_at: '2026-12-26T10:00:00+01:00'}];
    const {elements} = runPanel(async () => {
        loads += 1;
        return {ok: true, json: async () => served};
    }, {now: () => now, timeout: (callback, delay) => { timer = {callback, delay}; }});
    await settle();
    const list = elements['fellowships-open'];
    assert.match(textOf(list), /Open application/);
    assert.strictEqual(timer?.delay, 1);
    now = cutoff;
    timer.callback();
    assert.doesNotMatch(textOf(list), /Open application/);
    assert.match(textOf(list), /View program/);
    assert.strictEqual(loads, 1);
}

async function testTrackedClosedIntakesKeepStatusWithoutAnApplyAction() {
    const served = clone(okPayload);
    served.closed = [{...served.open.shift(), bucket: 'closed', application_window: 'closed',
        ready_to_apply: true, application: {status: 'applied', source: 'manual'}}];
    const {elements} = runPanel(async () => ({ok: true, json: async () => served}));
    await settle();
    const text = textOf(elements['fellowships-closed']);
    assert.match(text, /Application window: closed/);
    assert.match(text, /Applied/);
    assert.match(text, /View program/);
    assert.doesNotMatch(text, /Open application/);
}

function settle() {
    return new Promise(resolve => setTimeout(resolve, 30));
}

function textOf(element) {
    return [element.textContent, ...element.children.map(textOf)].filter(Boolean).join(' ');
}

function walk(element, visit) {
    visit(element);
    element.children.forEach(child => walk(child, visit));
}

function findStatusButton(element, status) {
    let found = null;
    walk(element, candidate => {
        const listeners = candidate.listeners || {};
        if (!found && candidate.dataset && candidate.dataset.status === status && listeners.click) {
            found = candidate;
        }
    });
    return found;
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

function testApplicationViewDefaultsToNotApplied() {
    const view = applicationView(undefined);
    assert.strictEqual(view.status, 'not_applied');
    assert.strictEqual(view.label, 'Not applied');
    assert.strictEqual(view.recorded, false);
    assert.strictEqual(view.manual, false);
    assert.strictEqual(provenanceText(view), 'Not recorded yet.');
    assert.strictEqual(applicationView({status: 'maybe'}).status, 'not_applied');
    console.log('ok: an entry with no recorded status reads as not applied');
}

function testApplicationViewReportsManualProvenance() {
    const view = applicationView({
        status: 'heard_back',
        source: 'manual',
        updated_at: '2026-12-27T10:00:00+00:00'
    });
    assert.strictEqual(view.label, 'Heard back');
    assert.strictEqual(view.manual, true);
    assert.strictEqual(view.recorded, true);
    assert.strictEqual(provenanceText(view), 'Set manually on 2026-12-27.');
    const automated = applicationView({
        status: 'applied',
        source: 'email',
        updated_at: '2026-12-28T08:30:00+00:00'
    });
    assert.strictEqual(automated.manual, false);
    assert.strictEqual(provenanceText(automated), 'Set from email on 2026-12-28.');
    console.log('ok: status provenance names who recorded the change');
}

const RECEIPT_LINK = 'https://mail.proton.me/u/0/all-mail/m-1';

function testApplicationViewReportsTheMatchedReceipt() {
    const view = applicationView({
        status: 'applied',
        source: 'email',
        updated_at: '2026-12-26T09:00:00+00:00',
        receipt: {
            message_id: 'm-1',
            link: RECEIPT_LINK,
            received_at: '2026-12-26T08:00:00+00:00'
        }
    });
    assert.strictEqual(view.receiptUrl, RECEIPT_LINK);
    assert.strictEqual(view.receiptDate, '2026-12-26');
    assert.strictEqual(applicationView({status: 'applied', source: 'email'}).receiptUrl, null);
    const unsafe = applicationView({
        status: 'applied',
        source: 'email',
        receipt: {message_id: 'm-2', link: 'javascript:alert(1)', received_at: '2026-12-26T08:00:00+00:00'}
    });
    assert.strictEqual(unsafe.receiptUrl, null, 'only an https receipt is linkable');
    console.log('ok: a matched receipt exposes only a safe link');
}

function testApplicationViewReportsAReplyOutcome() {
    const reply = applicationView({
        status: 'heard_back',
        source: 'email',
        updated_at: '2026-12-26T09:00:00+00:00',
        outcome: 'interview',
        receipt: {
            message_id: 'm-1',
            link: RECEIPT_LINK,
            received_at: '2026-12-26T08:00:00+00:00'
        }
    });
    assert.strictEqual(reply.label, 'Heard back');
    assert.strictEqual(reply.outcomeLabel, 'Interview');
    assert.strictEqual(reply.receiptUrl, RECEIPT_LINK);
    const unlabelled = applicationView({
        status: 'heard_back',
        source: 'email',
        updated_at: '2026-12-26T09:00:00+00:00'
    });
    assert.strictEqual(unlabelled.outcomeLabel, null);
    const unsupported = applicationView({
        status: 'heard_back',
        source: 'email',
        updated_at: '2026-12-26T09:00:00+00:00',
        outcome: 'maybe'
    });
    assert.strictEqual(unsupported.outcomeLabel, null, 'only a supported outcome is named');
    console.log('ok: a reply outcome is named only when the intake supported it');
}

function testPanelLinksToTheMatchedReceipt() {
    const served = clone(okPayload);
    served.open[0].application = {
        status: 'applied',
        source: 'email',
        updated_at: '2026-12-26T09:00:00+00:00',
        receipt: {
            message_id: 'm-1',
            link: RECEIPT_LINK,
            received_at: '2026-12-26T08:00:00+00:00'
        }
    };
    served.open[1].application = {
        status: 'applied',
        source: 'email',
        updated_at: '2026-12-26T09:00:00+00:00',
        receipt: {message_id: 'm-2', link: 'javascript:alert(1)', received_at: '2026-12-26T08:00:00+00:00'}
    };
    const {elements} = runPanel(async () => ({ok: true, json: async () => served}));
    return settle().then(() => {
        let link = null;
        let unsafe = null;
        walk(elements['fellowships-open'], candidate => {
            if (candidate.href === RECEIPT_LINK) link = candidate;
            if (candidate.href && candidate.href.indexOf('javascript:') === 0) unsafe = candidate;
        });
        assert.ok(link, 'the matched receipt is linked from its card');
        assert.match(textOf(link), /matched email/i);
        assert.strictEqual(link.attributes.target, '_blank');
        assert.strictEqual(link.attributes.rel, 'noopener noreferrer');
        assert.strictEqual(unsafe, null, 'an unsafe receipt link is not rendered');
        console.log('ok: the card links to the matched email and refuses an unsafe link');
    });
}

function testPanelShowsAReplyOutcome() {
    const served = clone(okPayload);
    served.open[0].application = {
        status: 'heard_back',
        source: 'email',
        updated_at: '2026-12-26T09:00:00+00:00',
        outcome: 'offer',
        receipt: {
            message_id: 'm-1',
            link: RECEIPT_LINK,
            received_at: '2026-12-26T08:00:00+00:00'
        }
    };
    const {elements} = runPanel(async () => ({ok: true, json: async () => served}));
    return settle().then(() => {
        const card = elements['fellowships-open'].children[0];
        assert.match(textOf(card), /Heard back/);
        assert.match(textOf(card), /Offer/);
        let link = null;
        walk(card, candidate => {
            if (candidate.href === RECEIPT_LINK) link = candidate;
        });
        assert.ok(link, 'the reply links to its matched message');
        assert.strictEqual(link.attributes.rel, 'noopener noreferrer');
        console.log('ok: a reply shows its outcome beside the message that reported it');
    });
}

function testPanelMarksAnApplicationApplied() {
    const posts = [];
    let served = clone(okPayload);
    const {elements} = runPanel((url, options) => {
        const settings = options || {};
        if (url === '/api/token') {
            return Promise.resolve({ok: true, text: async () => 'test-token'});
        }
        if (settings.method === 'POST') {
            posts.push({body: JSON.parse(settings.body), headers: settings.headers});
            served = clone(okPayload);
            served.open[0].application = {
                status: 'applied',
                source: 'manual',
                updated_at: '2026-12-27T10:00:00+00:00'
            };
            return Promise.resolve({ok: true, json: async () => ({ok: true})});
        }
        return Promise.resolve({ok: true, json: async () => served});
    });
    return settle().then(() => {
        assert.match(textOf(elements['fellowships-open'].children[0]), /Not recorded yet/);
        const button = findStatusButton(elements['fellowships-open'].children[0], 'applied');
        assert.ok(button, 'each card offers an applied control');
        button.click();
        return settle();
    }).then(() => {
        assert.strictEqual(posts.length, 1, 'one click sends one write');
        assert.deepStrictEqual(posts[0].body, {id: 'summer-2027-uk-lab', status: 'applied'});
        assert.strictEqual(posts[0].headers['X-Dashboard-Token'], 'test-token');
        assert.match(textOf(elements['fellowships-open'].children[0]), /Set manually on 2026-12-27/);
        assert.strictEqual(elements['fellowships-open'].children.length, 2, 'the reload keeps the list');
        console.log('ok: a marked application shows its manual provenance after the reload');
    });
}

function testPanelReportsAFailedStatusWrite() {
    let posts = 0;
    const {elements, alerts} = runPanel((url, options) => {
        const settings = options || {};
        if (url === '/api/token') {
            return Promise.resolve({ok: true, text: async () => 'test-token'});
        }
        if (settings.method === 'POST') {
            posts += 1;
            return Promise.resolve({ok: false, status: 500, json: async () => ({ok: false})});
        }
        return Promise.resolve({ok: true, json: async () => clone(okPayload)});
    });
    return settle().then(() => {
        findStatusButton(elements['fellowships-open'].children[0], 'heard_back').click();
        return settle();
    }).then(() => {
        assert.strictEqual(posts, 1);
        assert.strictEqual(elements['fellowships-open'].children.length, 2, 'a failed write keeps the list');
        assert.match(elements['fellowships-status'].textContent, /status/i);
        assert.match(elements['fellowships-status'].textContent, /not saved/i);
        assert.strictEqual(elements['fellowships-status'].dataset.level, 'error');
        const raised = alerts.filter(call => call[2]);
        assert.strictEqual(raised.length, 1, 'a failed write must raise a tab alert');
        assert.strictEqual(raised[0][3], 'error');
        console.log('ok: a failed status write is reported and the shortlist stays');
    });
}

async function testPanelLinksReviewToTheSelectedIntake() {
    const served = clone(okPayload);
    served.review = [{message_id: 'm-1', kind: 'reply', state: 'needs_review',
        link: RECEIPT_LINK, received_at: '2026-12-26T08:00:00Z',
        candidates: [served.open[0].id, served.later[0].id],
        suggestion: 'interview', suggestion_source: 'model'}];
    const posts = [];
    const {elements} = runPanel(async (url, options) => {
        if (url === '/api/token') return {ok: true, text: async () => 'test-token'};
        if (options.method === 'POST') {
            posts.push([url, options.headers['X-Dashboard-Token'], JSON.parse(options.body)]);
            served.review = [];
            served.later[0].application = {status: 'heard_back', source: 'email'};
        }
        return {ok: true, json: async () => served};
    });
    await settle();
    const list = elements['fellowships-review'];
    assert.match(textOf(list), /Possible outcome: Interview \(model suggestion\)/);
    assert.match(textOf(list), /Autumn Laboratory Placement.*Autumn 2027/);
    const find = predicate => {
        let match;
        walk(list, item => { if (predicate(item)) match = item; });
        return match;
    };
    assert.ok(find(item => item.href === RECEIPT_LINK));
    const select = find(item => item.attributes['aria-label'] === 'Select an intake to link');
    const link = find(item => item.textContent === 'Link to intake');
    link.click();
    assert.deepStrictEqual(posts, [], 'linking requires an explicit intake selection');
    select.value = 'autumn-2027-institute';
    link.click();
    await settle();
    assert.deepStrictEqual(posts, [['/api/fellowships/review', 'test-token', {
        id: 'm-1', action: 'link', opportunity: 'autumn-2027-institute'
    }]]);
    assert.match(textOf(list), /No emails need review/);
    assert.match(textOf(elements['fellowships-later'].children[0]), /Heard back/);
}

async function testPanelDismissesWithoutAnIntakeAndCanRetry() {
    const served = {...clone(okPayload), open: [], later: [], review: [{
        message_id: 'm-2', state: 'needs_review', kind: 'unclear', link: 'javascript:alert(1)'
    }]};
    const posts = [];
    const {elements} = runPanel(async (url, options) => {
        if (url === '/api/token') return {ok: true, text: async () => 'test-token'};
        if (options.method === 'POST') {
            posts.push([url, options.headers['X-Dashboard-Token'], JSON.parse(options.body)]);
            if (posts.length === 1) return {ok: false, status: 500};
            served.review = [];
        }
        return {ok: true, json: async () => served};
    });
    await settle();
    const list = elements['fellowships-review'];
    const dismiss = () => {
        let button;
        walk(list, item => {
            assert.doesNotMatch(item.href, /^javascript:/);
            if (item.textContent === 'Dismiss') button = item;
        });
        button.click();
    };
    dismiss();
    await settle();
    assert.match(textOf(elements['fellowships-status']), /review change was not saved/);
    dismiss();
    await settle();
    assert.deepStrictEqual(posts, Array(2).fill(['/api/fellowships/review', 'test-token', {
        id: 'm-2', action: 'dismiss'
    }]));
    assert.match(textOf(list), /No emails need review/);
}

async function testPanelFindsPastEmailForOneConfiguredIntake() {
    const served = clone(okPayload);
    served.open[0].history_available = true;
    served.open[1].history_available = false;
    const posts = [];
    let loads = 0;
    const {elements} = runPanel(async (url, options) => {
        if (url === '/api/token') return {ok: true, text: async () => 'test-token'};
        if (options.method === 'POST') {
            posts.push([url, options.headers['X-Dashboard-Token'], JSON.parse(options.body)]);
            if (posts.length === 1) return {ok: false, status: 502};
            if (posts.length === 2) return {ok: true, json: async () => ({
                ok: true, matched: 0, updated: 0, review: 0, preserved: 0, duplicates: 0
            })};
            served.open[0].application = {status: 'applied', source: 'email'};
            served.review = [{message_id: 'history-review', state: 'needs_review', kind: 'receipt'}];
            return {ok: true, json: async () => ({
                ok: true, matched: 3, updated: 1, review: 1, preserved: 1, duplicates: 0
            })};
        }
        loads++;
        return {ok: true, json: async () => served};
    });
    await settle();
    const list = elements['fellowships-open'];
    const buttons = card => {
        const result = [];
        walk(card, element => {
            if (element.textContent === 'Find past emails') result.push(element);
        });
        return result;
    };
    assert.strictEqual(buttons(list.children[0]).length, 1);
    assert.strictEqual(buttons(list.children[1]).length, 0);
    assert.strictEqual(buttons(elements['fellowships-later']).length, 0);
    assert.strictEqual(posts.length, 0);
    const search = () => buttons(list.children[0])[0].click();
    search();
    search();
    assert.match(textOf(list.children[0]), /Searching/);
    await settle();
    assert.strictEqual(posts.length, 1);
    assert.match(textOf(list.children[0]), /lookup did not complete/i);
    assert.doesNotMatch(textOf(list.children[0]), /no emails matched/i);
    search();
    await settle();
    assert.match(textOf(list.children[0]), /no emails matched/i);
    search();
    await settle();
    assert.deepStrictEqual(posts, Array(3).fill(['/api/fellowships/history', 'test-token', {
        id: served.open[0].id
    }]));
    assert.ok(loads >= 3);
    assert.match(textOf(list.children[0]), /Set from email/);
    assert.match(textOf(list.children[0]), /Status updates: 1.*Needs review: 1.*Status kept: 1/i);
    assert.match(textOf(elements['fellowships-review']), /Application receipt/);
}

testOkViewKeepsBothBuckets();
testFailClosed();
testStaleCaptureFailsClosed();
testBrokenEntryIsDropped();
testEmptyPayload();
testApplicationViewDefaultsToNotApplied();
testApplicationViewReportsManualProvenance();
testApplicationViewReportsTheMatchedReceipt();
testApplicationViewReportsAReplyOutcome();

Promise.resolve()
    .then(testPanelRendersConfirmedEntries)
    .then(testTrackedClosedIntakesKeepStatusWithoutAnApplyAction)
    .then(testExactCutoffDisablesTheRenderedApplyLinkWithoutAnotherFetch)
    .then(testVerificationProgressIsVisibleEvenWithoutFreshShortlistEvidence)
    .then(testFreshReviewedIntakeShowsConflictWithoutAnApplyAction)
    .then(testPanelReportsAnUnavailableSource)
    .then(testPanelLinksToTheMatchedReceipt)
    .then(testPanelShowsAReplyOutcome)
    .then(testPanelMarksAnApplicationApplied)
    .then(testPanelReportsAFailedStatusWrite)
    .then(testPanelLinksReviewToTheSelectedIntake)
    .then(testPanelDismissesWithoutAnIntakeAndCanRetry)
    .then(testPanelFindsPastEmailForOneConfiguredIntake)
    .then(() => console.log('all fellowships view tests passed'))
    .catch(error => {
        console.error(error);
        process.exitCode = 1;
    });

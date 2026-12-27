"""Synthetic extractor. Reads only the verifier's page-text contract."""
import json
import sys

request = json.load(sys.stdin)
if sys.argv[1] in {'overflow', 'invalid-json', 'timeout'} and 'Example Lab' in str(request):
    import time
    if sys.argv[1] == 'invalid-json':
        sys.stdout.write('{')
        sys.exit(0)
    if sys.argv[1] == 'overflow':
        sys.stdout.write('x' * 260_000)
        sys.stdout.flush()
    time.sleep(15)
if request['version'] == 2:
    assert set(request) == {'version', 'blocks'}
    quotes = [block['quote'] for block in request['blocks']]
    for excluded in ('Search jobs', 'Hidden fake evidence', 'Site information'):
        assert excluded not in quotes
    if sys.argv[1] == 'html-coastal':
        claims = {key: quotes.index(quote) for key, quote in {
            'program': 'Coastal Field Fellows', 'intake': 'Autumn 2028',
            'paid_research': 'Participants receive a stipend.', 'research': 'Conduct laboratory experiments.',
            'window': 'Applications are accepted on a rolling basis.', 'deadline': 'There is no application deadline.',
            'application': 'Apply',
        }.items()}
        claims['eligibility'] = [quotes.index('Applicants of all nationalities are welcome.'),
                                 quotes.index('Applicants must be currently enrolled students.')]
        rules = [
            {'block': claims['eligibility'][0], 'field': None, 'check': 'unrestricted'},
            {'block': claims['eligibility'][1], 'field': 'currently_enrolled', 'check': 'is', 'value': True},
        ]
        json.dump({'version': 2, 'evidence': claims, 'rules': rules}, sys.stdout)
        sys.exit(0)
    if sys.argv[1].startswith('html-proposal'):
        claims = {key: quotes.index(quote) for key, quote in {
            'program': ('Example Lab Summer 2027' if sys.argv[1] == 'html-proposal-discovered' else 'Example Lab'),
            'intake': 'Intake: Summer 2027',
            'paid_research': next(q for q in quotes if q.startswith('This is')),
            'window': next(q for q in quotes if q.startswith('Applications are')),
            'deadline': 'Application deadline (UTC): 2027-02-10', 'application': 'Apply now',
        }.items()}
        citizenship_referral = 'Citizenship: see authoritative guidance'
        graduation_referral = 'Graduation year: see authoritative guidance'
        citizenship = next(i for i, q in enumerate(quotes) if q == citizenship_referral
                           or (q.startswith('Applicants must') and 'citizens of' in q))
        enrollment_referral = 'Enrollment: see authoritative guidance'
        second = next(i for i, q in enumerate(quotes)
                      if q in {graduation_referral, enrollment_referral, 'Applicants must graduate by 2028.'})
        claims['eligibility'] = [citizenship, second]
        rules = [
            {'block': citizenship, 'field': 'citizenship', **(
                {'check': 'referral'} if quotes[citizenship] == citizenship_referral
                else {'check': 'in', 'values': ['UK', 'IE']})},
            {'block': second, 'field': 'currently_enrolled' if quotes[second] == enrollment_referral
             else 'graduation_year', **({'check': 'referral'} if quotes[second] in {
                 enrollment_referral, graduation_referral} else {'check': 'max', 'value': 2028})},
        ]
        if sys.argv[1] == 'html-proposal-omit':
            rules.pop()
        if sys.argv[1] == 'html-proposal-reinterpret':
            rules[1]['value'] = 2029
        if sys.argv[1] == 'html-proposal-private-key':
            rules[0]['field'] = 'unapproved_key'
        json.dump({'version': 2, 'evidence': claims, 'rules': rules}, sys.stdout)
        sys.exit(0)
    claims = {key: quotes.index(quote) for key, quote in {
        'program': 'CERN Summer Student Programme',
        'intake': 'Summer 2027',
        'paid_research': 'Join a research team and receive a daily allowance.',
        'window': 'Applications are open until 31 January 2027 at 23:59 CET.',
        'deadline': 'Applications are open until 31 January 2027 at 23:59 CET.',
        'application': 'Apply now',
    }.items()}
    claims['eligibility'] = [quotes.index('You are a national of a CERN Member or Associate Member State.')]
    if sys.argv[1] != 'html-omit':
        claims['eligibility'].append(quotes.index('You have completed at least six semesters of full-time studies.'))
    json.dump({'version': 2, 'evidence': claims}, sys.stdout)
    sys.exit(0)
assert set(request) == {'version', 'pages'} and request['version'] == 1
quotes = [text.splitlines() for text in request['pages']]
if sys.argv[1] == 'omit':
    quotes[0].pop()
json.dump({'version': 1, 'quotes': quotes}, sys.stdout)

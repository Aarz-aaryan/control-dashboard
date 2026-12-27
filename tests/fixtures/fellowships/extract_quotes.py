"""Synthetic extractor. Reads only the verifier's page-text contract."""
import json
import sys

request = json.load(sys.stdin)
assert set(request) == {'version', 'pages'} and request['version'] == 1
quotes = [text.splitlines() for text in request['pages']]
if sys.argv[1] == 'omit':
    quotes[0].pop()
json.dump({'version': 1, 'quotes': quotes}, sys.stdout)

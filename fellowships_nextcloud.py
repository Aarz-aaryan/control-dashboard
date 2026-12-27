"""Publish safe Fellowships summaries to a separate Nextcloud Tables tracker."""
import argparse
import base64
from datetime import datetime, timezone
import fcntl
import ipaddress
import json
import os
from pathlib import Path
import sys
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

import fellowships
import fellowships_review
import fellowships_status

TITLE = 'Fellowships'
KEY = 'Intake ID'
MANUAL = 'Application status'
NOTES = 'Notes'
MANAGED = (KEY, 'Program', 'Intake', 'Eligibility', 'Deadline', 'Fit', 'Official page', 'Mail status', 'Mail needs review')
COLUMNS = (*MANAGED, MANUAL, NOTES)
APP_STATES = {'not applied': 'Not applied', 'applied': 'Applied', 'heard back': 'Heard back'}
CONFIG = Path.home() / '.config/fellowships/nextcloud.json'


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Table:
    def __init__(self, config):
        settings = json.loads(Path(config).read_text())
        self.id = settings.get('table_id')
        env = {}
        for line in Path(settings['credentials_file']).expanduser().read_text().splitlines():
            key, sep, value = line.partition('=')
            if sep and key.strip() in ('NC_URL', 'NC_USER', 'NC_TOKEN'):
                env[key.strip()] = value.strip().strip('\"\'')
        self.base = env['NC_URL'].rstrip('/')
        url = urlsplit(self.base)
        allowed = url.scheme == 'https'
        if url.scheme == 'http' and settings.get('allow_tailscale_http') is True:
            try:
                allowed = ipaddress.ip_address(url.hostname) in ipaddress.ip_network('100.64.0.0/10')
            except ValueError:
                pass
        if not allowed or not url.hostname or url.username or url.password or url.query or url.fragment:
            raise ValueError('Expected HTTPS or an explicitly allowed Tailscale address')
        self.auth = 'Basic ' + base64.b64encode(f"{env['NC_USER']}:{env['NC_TOKEN']}".encode()).decode()
        self.opener = build_opener(NoRedirect())

    def request(self, path, method='GET', body=None):
        url = self.base + '/index.php/apps/tables/api/1/' + path
        data = None if body is None else json.dumps(body).encode()
        request = Request(url, data, {'Authorization': self.auth, 'Accept': 'application/json',
                                      'Content-Type': 'application/json'}, method=method)
        with self.opener.open(request, timeout=8) as reply:
            return json.load(reply)

    def endpoint(self):
        if type(self.id) is not int or self.id <= 0:
            raise ValueError('Set a positive Fellowships table ID')
        table = self.request(f'tables/{self.id}')
        if table.get('id') != self.id or table.get('title') != TITLE or table.get('isShared') or table.get('hasShares'):
            raise ValueError('Expected the private Fellowships table')
        return f'tables/{self.id}'

    def columns(self, endpoint, *, complete=True):
        rows = self.request(endpoint + '/columns')
        columns = {}
        for row in rows:
            title = row['title']
            if title in COLUMNS:
                if title in columns or type(row['id']) is not int or row.get('type') != 'text':
                    raise ValueError('Invalid Fellowships columns')
                columns[title] = row['id']
        if complete and set(columns) != set(COLUMNS):
            raise ValueError('Missing Fellowships columns')
        return columns

    def rows(self):
        endpoint = self.endpoint()
        columns = self.columns(endpoint)
        by_id = {v: k for k, v in columns.items()}
        records = {}
        seen = set()
        for offset in range(0, 10000, 100):
            rows = self.request(f'{endpoint}/rows?limit=100&offset={offset}')
            if not isinstance(rows, list):
                raise ValueError('Invalid Fellowships rows')
            for row in rows:
                row_id = row['id']
                if type(row_id) is not int or row_id in seen or row.get('tableId') != self.id:
                    raise ValueError('Invalid or repeated Fellowships row')
                seen.add(row_id)
                cells = {by_id[c['columnId']]: c['value'] for c in row['data'] if c['columnId'] in by_id}
                key = cells.get(KEY)
                if not isinstance(key, str) or not key.strip() or key in records:
                    raise ValueError('Missing or duplicate Fellowships intake ID')
                records[key] = row_id, cells
            if len(rows) < 100:
                return endpoint, columns, records
        raise ValueError('Fellowships table exceeds the safe read limit')

    def provision(self):
        if self.id is None:
            tables = self.request('tables')
            ids = [t['id'] for t in tables if t.get('title') == TITLE]
            if len(ids) > 1:
                raise ValueError('Multiple Fellowships tables')
            self.id = ids[0] if ids else self.request('tables', 'POST', {'title': TITLE, 'emoji': '🎓'})['id']
        endpoint = self.endpoint()
        existing = self.columns(endpoint, complete=False)
        for title in COLUMNS:
            if title not in existing:
                self.request(endpoint + '/columns', 'POST', {
                    'title': title, 'type': 'text', 'subtype': 'line', 'mandatory': title == KEY,
                    'textUnique': title == KEY,
                    'description': ('Not applied, Applied, or Heard back. Leave blank to use detected mail status.'
                                    if title == MANUAL else 'Your notes.' if title == NOTES
                                    else 'Updated automatically. Do not edit.'),
                })
        self.columns(endpoint)
        return self.id


def official_url(value):
    if isinstance(value, str):
        try:
            url = urlsplit(value)
            if url.scheme == 'https' and url.hostname and not url.username and not url.password:
                return value
        except ValueError:
            pass
    return ''


def summaries(data_dir=None):
    payload = fellowships.load_shortlist(data_dir)
    if payload['status'] != 'ok' or payload.get('generated_intake_error') or payload.get('reviewed_intake_error'):
        raise ValueError('Local fellowship evidence is unavailable')
    status = fellowships_status.load_status(data_dir)
    result = {}
    for group in ('open', 'later', 'closed'):
        for item in payload[group]:
            key = item['id']
            eligibility = ('Closed' if group == 'closed' else 'Date conflict' if item.get('date_conflict')
                           else 'Eligible' if item['ready_to_apply'] else 'Not open')
            result[key] = dict(zip(MANAGED, (key, item['title'], item['intake'], eligibility,
                item.get('deadline_at') or item.get('deadline') or '', str(item['score']),
                official_url(item['official_url']), '', '')))
    directory = Path(data_dir or os.environ.get(fellowships.DATA_DIR_ENV) or fellowships.DEFAULT_DATA_DIR).expanduser()
    try:
        records = json.loads((directory / fellowships.GENERATED_FILE).read_text())['opportunities']
    except FileNotFoundError:
        records = []
    evidence = {record['id']: record for record in records}
    for item in payload['hidden']:
        key = item['id']
        record = evidence.get(key)
        if item['bucket'] == 'unresolved' and record:
            result[key] = dict(zip(MANAGED, (key, record['title'], fellowships.intake_label(record['intake']),
                'Needs eligibility review', record.get('deadline_at') or record.get('deadline') or '',
                '', official_url(record['official_url']), '', '')))
    pending = fellowships_review.pending(data_dir)
    for key, fields in result.items():
        count = sum(key in review.get('candidates', []) for review in pending)
        fields['Mail needs review'] = str(count) if count else ''
        entry = status.get(key, {})
        if entry.get('source') == 'email':
            fields['Mail status'] = entry.get('outcome', entry['status']).replace('_', ' ').capitalize()
        elif entry.get('source') == 'manual':
            fields[MANUAL] = entry['status'].replace('_', ' ').capitalize()
    return result


def sync(table, desired):
    endpoint, columns, existing = table.rows()
    for key, (row_id, cells) in existing.items():
        if key not in desired and cells.get('Eligibility') != 'No longer verified':
            table.request(f'rows/{row_id}', 'PUT', {'data': {columns['Eligibility']: 'No longer verified'}})
    for key, fields in desired.items():
        if key in existing:
            row_id, cells = existing[key]
            patch = {columns[k]: v for k, v in fields.items() if k in MANAGED and v != (cells.get(k) or '')}
            if patch:
                table.request(f'rows/{row_id}', 'PUT', {'data': patch})
        else:
            table.request(endpoint + '/rows', 'POST', {'data': {columns[k]: v for k, v in fields.items() if v}})


def deadline_passed(value):
    if not value:
        return False
    now = datetime.now(timezone.utc)
    parsed = datetime.fromisoformat(value)
    return now >= parsed if parsed.tzinfo else now.date() > parsed.date()


def dashboard(config):
    table = Table(config)
    _, _, rows = table.rows()
    result = []
    for _, cells in rows.values():
        manual = APP_STATES.get(str(cells.get(MANUAL, '')).strip().lower())
        entry = {field: str(cells.get(field) or '') for field in MANAGED if field != 'Official page'}
        entry['Official page'] = official_url(cells.get('Official page'))
        entry[MANUAL] = manual or entry['Mail status'] or 'Not applied'
        if entry['Eligibility'] == 'Eligible' and deadline_passed(entry['Deadline']):
            entry['Eligibility'] = 'Closed'
        result.append(entry)
    result.sort(key=lambda x: (x['Eligibility'] != 'Eligible', x['Deadline'] or '9999', x['Program']))
    try:
        published = Path(str(config) + '.published').read_text().strip()
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(published)).total_seconds()
    except (OSError, ValueError, TypeError):
        published, age = None, -1
    return {'status': 'ok', 'url': table.base + f'/apps/tables/#/table/{table.id}', 'rows': result,
            'published_at': published, 'stale': not 0 <= age <= 1200}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('provision', 'sync', 'check'))
    parser.add_argument('--config', default=CONFIG)
    parser.add_argument('--data-dir')
    args = parser.parse_args()
    try:
        table = Table(args.config)
        if args.action == 'check':
            print('Fellowships table rows:', len(dashboard(args.config)['rows']))
        else:
            with open(str(args.config) + '.lock', 'a') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                if args.action == 'provision':
                    print(table.provision())
                else:
                    sync(table, summaries(args.data_dir))
                    stamp = Path(str(args.config) + '.published')
                    temporary = stamp.with_suffix('.pending')
                    temporary.write_text(datetime.now(timezone.utc).isoformat() + '\n')
                    temporary.replace(stamp)
    except Exception as exc:
        print('Fellowships Nextcloud operation failed:', type(exc).__name__, getattr(exc, 'code', ''), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())

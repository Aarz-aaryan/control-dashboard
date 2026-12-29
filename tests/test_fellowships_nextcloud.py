import unittest
from unittest.mock import Mock

import fellowships_nextcloud as nc


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.columns = {name: i + 1 for i, name in enumerate(nc.COLUMNS)}
        self.table = Mock()
        self.table.rows.return_value = ('tables/9', self.columns, {})

    def test_insert_one_row(self):
        nc.sync(self.table, {'cern': {nc.KEY: 'cern', 'Eligibility': 'Needs eligibility review'}})
        self.table.request.assert_called_once_with('tables/9/rows', 'POST', {'data': {
            self.columns[nc.KEY]: 'cern', self.columns['Eligibility']: 'Needs eligibility review',
        }})

    def test_refresh_preserves_manual_cells(self):
        self.table.rows.return_value = ('tables/9', self.columns, {
            'cern': (3, {nc.KEY: 'cern', nc.MANUAL: 'Heard back', nc.NOTES: 'Keep', 'Eligibility': 'Eligible'}),
        })
        nc.sync(self.table, {'cern': {nc.KEY: 'cern', nc.MANUAL: 'Applied', 'Eligibility': 'Closed',
                                     'Mail status': 'Interview'}})
        self.table.request.assert_called_once_with('rows/3', 'PUT', {'data': {
            self.columns['Eligibility']: 'Closed', self.columns['Mail status']: 'Interview',
        }})

    def test_refresh_is_idempotent(self):
        self.table.rows.return_value = ('tables/9', self.columns, {'cern': (3, {nc.KEY: 'cern'})})
        nc.sync(self.table, {'cern': {nc.KEY: 'cern', 'Mail status': ''}})
        self.table.request.assert_not_called()

    def test_lost_verification_keeps_history(self):
        self.table.rows.return_value = ('tables/9', self.columns, {'cern': (3, {'Eligibility': 'Eligible'})})
        nc.sync(self.table, {})
        self.table.request.assert_called_once_with('rows/3', 'PUT', {'data': {
            self.columns['Eligibility']: 'No longer verified',
        }})

    def test_only_public_https_links(self):
        self.assertEqual(nc.official_url('https://example.org/program'), 'https://example.org/program')
        self.assertEqual(nc.official_url('https://password@example.org'), '')
        self.assertEqual(nc.official_url('javascript:alert(1)'), '')
        self.assertTrue(nc.deadline_passed('2000-01-01T00:00:00+00:00'))
        self.assertFalse(nc.deadline_passed('2999-01-01'))

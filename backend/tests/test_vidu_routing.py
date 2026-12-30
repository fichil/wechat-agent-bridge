"""Dry run cutover & rollback against in-memory synthetic configuration only."""
import sqlite3
import unittest
from unittest.mock import patch

from backend.app.ai_storage import AI_SCHEMA
from vidu_adapter.routing import Routes, CASES
from vidu_adapter.wire import ProbeError


class RoutingTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.executescript('''
            PRAGMA foreign_keys=ON;
            CREATE TABLE accounts(account_id TEXT PRIMARY KEY,revision INTEGER);
            INSERT INTO accounts VALUES('a',0);
            CREATE TABLE conversation_preferences(account_id TEXT,conversation_id TEXT,ai_enabled INTEGER,revision INTEGER);
            CREATE TABLE role_cards(card_code TEXT PRIMARY KEY,created_at TEXT);
            CREATE TABLE api_tasks(payload TEXT);
            CREATE TABLE ai_settings(singleton INTEGER,revision INTEGER);
            INSERT INTO ai_settings VALUES(1,2);
            CREATE TABLE ai_runs(status TEXT);
            CREATE TABLE ai_request_snapshots(run_id TEXT);
        ''')
        for statement in AI_SCHEMA:
            self.db.execute(statement)
        self.db.executescript('''
            CREATE TABLE speech_profiles(profile_id TEXT REFERENCES api_profiles ON DELETE CASCADE,protocol TEXT,model TEXT);
            CREATE TABLE api_verifications(profile_id TEXT REFERENCES api_profiles ON DELETE CASCADE,revision INTEGER,payload TEXT);
        ''')
        for i, (name, rev) in enumerate([('deepseek', 3), ('openai', 5)]):
            self.db.execute('INSERT INTO api_profiles VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                            (name, name, name, 'openai_chat_completions', 'https://example.invalid', 'fake',
                             '2026-10-21', '', b'mock', rev, str(i), str(i)))
            self.db.execute('INSERT INTO api_verifications VALUES(?,?,?)',
                            (name, rev, '{"status":"passed","vision":"supported"}'))
        self.db.execute("UPDATE ai_defaults SET api_profile_id='openai',revision=10")
        for i in range(13):
            self.db.execute('INSERT INTO conversation_preferences VALUES(?,?,?,?,?)',
                            ('a', str(i), 1, 1, None if i else 'openai'))
        self.db.commit()
        self.routes = Routes(self.db)
        self.routes.voice_service = lambda: dict(key_readable=True, verification={'status': 'supported'}, revision=1)
        for name, result in [('verify', True), ('protect', b'mock')]:
            mock = patch('vidu_adapter.routing.secret_protection.' + name, return_value=result)
            mock.start()
            self.addCleanup(mock.stop)
        self.report = dict(passed=True, checks=dict.fromkeys(CASES, 100), lives=10, errors=[],
                           verification=dict(status='passed', vision='supported'), revision=2)

    def test_switch_and_restore(self):
        saved = self.routes.prepare()
        with self.db:
            actual = self.routes.change(saved, self.report, 'fake')
        self.assertEqual(actual['order'], ['custom', 'deepseek', 'openai'])
        self.assertEqual(actual['enabled'], 13)
        with self.db:
            result = self.routes.restore(saved)
        self.assertEqual(result['order'], ['openai', 'deepseek'])
        self.assertEqual(self.db.execute('SELECT count(*) FROM api_verifications').fetchone()[0], 2)
        self.assertEqual(self.db.execute('SELECT count(*) FROM conversation_preferences WHERE api_profile_id IS NOT NULL').fetchone()[0], 1)

    def test_guard_before_writing(self):
        saved = self.routes.prepare()
        for override in (dict(passed=False), dict(checks={}), dict(revision=3), dict(errors=['error'])):
            with self.assertRaises(ProbeError), self.db:
                self.routes.change(saved, dict(self.report, **override), 'fake')
        self.db.execute("INSERT INTO ai_runs VALUES('running')")
        with self.assertRaisesRegex(ProbeError, 'pending_ai'):
            self.routes.prepare()

    def test_binding_conflict_rolls_back_all_configuration(self):
        saved = self.routes.prepare()
        self.db.execute('UPDATE conversation_preferences SET revision=3')
        self.db.commit()
        with self.assertRaisesRegex(ProbeError, 'binding_conflict'), self.db:
            self.routes.change(saved, self.report, 'fake')
        self.assertEqual(self.routes._defaults()['revision'], 10)
        self.assertEqual(self.routes.validate(False)['enabled'], 13)

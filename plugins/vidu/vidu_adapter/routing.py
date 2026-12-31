"""Offline, version-guarded configuration change for a managed Bridge installation."""
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

import httpx
from backend.app import secret_protection
from backend.app.ai_execution_storage import AiExecutionStoreMixin
from backend.app.ai_models import ApiProfile, ProfileFields
from backend.app.ai_routing_storage import AiRoutingStoreMixin
from backend.app.ai_storage import AiStoreMixin
from backend.app.voice_service import VoiceServiceStoreMixin
from .adapter import PROFILE
from .service import load
from .wire import check

CASES = {'native', 'text', 'history', 'media', 'image', 'recall', 'group'}


class Routes(AiStoreMixin, AiExecutionStoreMixin, AiRoutingStoreMixin, VoiceServiceStoreMixin):
    """Use the installed build's actual discovery and key verification."""
    def __init__(self, db):
        self.db = db
        db.row_factory = sqlite3.Row
        check(not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='agent_pauses'").fetchone(),
              'use_global_agents')

    def _defaults(self):
        return dict(self.db.execute("SELECT * FROM ai_defaults WHERE singleton=1").fetchone())

    def _routing_profiles(self, pref, vision=False):
        # Legacy archives only. Never apply the old per-chat cutover to a policy database.
        first = pref['api_profile_id'] or self._defaults()['api_profile_id']
        return sorted([p for p in self.api_profiles()['items'] if p['key_readable']
                       and p['verification']['status']=='passed'
                       and (not vision or p['verification']['vision']=='supported')],
                      key=lambda p:p['profile_id']!=first)

    def call(self, callback):
        return callback()

    def validate(self, after):
        profiles = self.api_profiles()['items']
        expected = ['deepseek', 'openai'] + (['custom'] if after else [])
        check([p['provider'] for p in profiles] == expected, 'unexpected_profiles')
        check([p['revision'] for p in profiles[:2]] == [3, 5], 'profiles_changed')
        check(profiles[-1]['is_default'], 'wrong_default')
        if after:
            check(all(profiles[-1][k] == v for k, v in PROFILE.items()), 'wrong_profile')
            ApiProfile.model_validate(profiles[-1])
        expected = expected[-1:] + expected[:-1]
        prefs = self.db.execute('SELECT api_profile_id FROM conversation_preferences WHERE ai_enabled=1').fetchall()
        check(len(prefs) == 13, 'enabled_changed')
        for pref in prefs:
            for vision in (True, False):
                actual = [p['provider'] for p in self._routing_profiles(pref, vision)]
                check(expected == actual, 'candidates_changed')
        voice = self.voice_service()
        check(voice['key_readable'] and voice['verification']['status'] == 'supported', 'speech_unavailable')
        return dict(enabled=len(prefs), order=expected, voice_revision=voice['revision'])

    def idle(self):
        check(not self.db.execute("SELECT 1 FROM ai_runs WHERE status IN ('queued','running','suspended') LIMIT 1"
                                  ).fetchone(), 'pending_ai')
        check(not self.db.execute('SELECT 1 FROM ai_request_snapshots LIMIT 1').fetchone(), 'pending_snapshot')
        check(not self.db.execute("SELECT 1 FROM api_tasks WHERE json_extract(payload,'$.status') IN "
                                  "('queued','running') LIMIT 1").fetchone(), 'pending_profile')

    def prepare(self):
        self.idle()
        self.validate(False)
        default = self._defaults()
        check(default['revision'] == 10, 'default_changed')
        explicit = self.db.execute('SELECT account_id,conversation_id,revision FROM conversation_preferences '
                                   'WHERE ai_enabled=1 AND api_profile_id=?', (default['api_profile_id'],)).fetchall()
        check(len(explicit) == 1, 'explicit_binding_changed')
        return dict(default=default['api_profile_id'], revision=default['revision'], explicit=dict(explicit[0]),
                    new='API_' + uuid4().hex)

    def change(self, saved, report, key):
        check(report['passed'] and set(report['checks']) == CASES and report['lives'] == 10
              and not report['errors'], 'incomplete_acceptance')
        check(report['revision'] == self.db.execute('SELECT revision FROM ai_settings WHERE singleton=1'
                                                   ).fetchone()[0], 'instructions_changed')
        p = ProfileFields(**PROFILE)
        now = datetime.now(timezone.utc).isoformat()
        pid = saved['new']
        self.db.execute('INSERT INTO api_profiles(profile_id,name,provider,protocol,base_url,model,anthropic_version,'
                        'workspace_id,secret,revision,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,1,?,?)',
                        (pid, p.name, p.provider, p.protocol, p.base_url, p.model, p.anthropic_version, p.workspace_id,
                         secret_protection.protect(key), now, now))
        self.db.execute('INSERT INTO speech_profiles VALUES(?,?,?)', (pid, p.speech_protocol, p.speech_model))
        self.db.execute('INSERT INTO api_verifications VALUES(?,?,?)', (pid, 1, json.dumps(report['verification'])))
        self.bind(saved, False)
        return self.validate(True)

    def bind(self, saved, reverse):
        old, new = saved['default'], saved['new']
        pref = saved['explicit']
        row = self.db.execute('UPDATE ai_defaults SET api_profile_id=?,revision=revision+1 WHERE singleton=1 '
                              'AND api_profile_id=? AND revision=?',
                              (old if reverse else new, new if reverse else old, saved['revision'] + int(reverse)))
        check(row.rowcount == 1, 'default_conflict')
        row = self.db.execute('UPDATE conversation_preferences SET api_profile_id=?,revision=revision+1 '
                              'WHERE account_id=? AND conversation_id=? AND revision=? AND api_profile_id IS ?',
                              (old if reverse else None, pref['account_id'], pref['conversation_id'],
                               pref['revision'] + int(reverse), None if reverse else old))
        check(row.rowcount == 1, 'binding_conflict')
        self.db.execute('UPDATE accounts SET revision=revision+1 WHERE account_id IN '
                        '(SELECT account_id FROM conversation_preferences WHERE ai_enabled=1)')

    def restore(self, saved):
        self.idle()
        self.bind(saved, True)
        check(not self.db.execute('SELECT 1 FROM conversation_preferences WHERE api_profile_id=?',
                                  (saved['new'],)).fetchone(), 'profile_reused')
        result = self.db.execute('DELETE FROM api_profiles WHERE profile_id=? AND revision=1 AND base_url=?',
                                 (saved['new'], PROFILE['base_url']))
        check(result.rowcount == 1, 'profile_changed')
        return self.validate(False)


def ready(base, release, receipt):
    report = json.loads(receipt.read_text('utf-8'))
    check(report['commit'] == release.name and report['passed'] and set(report['checks']) == CASES,
          'wrong_acceptance')
    for name, digest in report['files'].items():
        check(sha256((base / 'vidu_adapter' / name).read_bytes()).hexdigest() == digest, 'code_changed')
    health = httpx.get('http://127.0.0.1:18769/health', trust_env=False, timeout=3).raise_for_status().json()
    check(health == {'ready': True, 'busy': False}, 'service_unready')
    return report


def switch(root, release, receipt, deploy, *, restore=None):
    """Use the deployment controller's lock, verified owner, stop, startup and health checks."""
    data, base = root / 'data', root / 'vidu'
    path = data / 'bridge.sqlite3'
    with deploy.lock(root):
        check(not (root / 'transaction.json').exists(), 'deploying')
        current = deploy.read(root / 'current.json')
        check(current['commit'] == release.name and Path(current.get('data_path') or data) == data, 'version_changed')
        check(deploy.owner(data, release), 'owner_changed')
        if not restore:
            report = ready(base, release, receipt)
            key = load(base / 'state')['local']
        with sqlite3.connect(path.as_uri() + '?mode=ro', uri=True) as before:
            routes = Routes(before)
            routes.idle()
            if not restore:
                routes.prepare()
        before.close()
        deploy.stop(data, release)
        try:
            check(not deploy.owner(data, release), 'still_active')
            db = sqlite3.connect(path.as_uri() + '?mode=rw', uri=True, timeout=5)
            try:
                db.execute('PRAGMA foreign_keys=ON')
                with db:
                    db.execute('BEGIN IMMEDIATE')
                    routes = Routes(db)
                    if restore:
                        saved = json.loads(secret_protection.reveal(restore.read_bytes()))
                        result = routes.restore(saved)
                    else:
                        saved = routes.prepare()
                        backup = base / ('bindings-' + saved['new'][4:] + '.dpapi')
                        with backup.open('xb') as f:
                            f.write(secret_protection.protect(json.dumps(saved)))
                        check(json.loads(secret_protection.reveal(backup.read_bytes())) == saved, 'backup_failed')
                        print('backup', backup.name, flush=True)
                        result = routes.change(saved, report, key)
                    check(not db.execute('PRAGMA foreign_key_check(api_profiles)').fetchone(), 'foreign_key')
            finally:
                db.close()
        finally:
            deploy.start_task(deploy.TASK_RUN, root)
            deploy.wait_healthy(root, release.name, active=True)
        return result

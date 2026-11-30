"""Verify the production entry point cannot activate an unverified upload."""
import asyncio
import base64
from contextlib import redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
import zipfile

from scripts import deploy_remote as deploy
from scripts import upload_artifact as uploader
from scripts.upload_artifact import Receipt


class DeploymentUploadTests(unittest.TestCase):
    def setUp(self):
        self.space = tempfile.TemporaryDirectory()
        self.addCleanup(self.space.cleanup)
        self.root = Path(self.space.name)
        self.archive = self.root / 'release.zip'
        self.commit = 'a' * 40
        self.controller = b'print("fixture")\n'
        self.write_package()
        self.events = []
        self.uploads = []
        self.env = dict(DEPLOY_HOST='192.0.2.1', DEPLOY_USER='fixture',
                        DEPLOY_PORT='2222', DEPLOY_SSH_KEY='fixture-key',
                        DEPLOY_KNOWN_HOSTS='fixture-host-key')

    def write_package(self, controller_hash=None):
        manifest = dict(commit=self.commit, development=False,
                        files={'bridge_portable/deploy.py': controller_hash or
                               hashlib.sha256(self.controller).hexdigest()})
        with zipfile.ZipFile(self.archive, 'w') as bundle:
            bundle.writestr('release/portable-manifest.json', json.dumps(manifest))
            bundle.writestr('release/bridge_portable/deploy.py', self.controller)

    def remote(self, argv, **kwargs):
        self.assertEqual(argv[0], 'ssh')
        self.assertIn('StrictHostKeyChecking=yes', argv)
        script = base64.b64decode(argv[-1]).decode('utf-16-le')
        if "deploy.py' status " in script:
            self.events.append('status')
            result = {'stage': 'idle'}
        elif "deploy.py' submit " in script:
            self.events.append('submit')
            self.assertIn('--request-id test-1', script)
            self.assertIn('--commit ' + self.commit, script)
            self.assertIn('--sha256 ' + hashlib.sha256(self.archive.read_bytes()).hexdigest(), script)
            result = {'stage': 'succeeded'}
        elif 'base64.b64decode' in script:
            self.events.append('refresh')
            result = {'stage': 'controller_ready'}
        else:
            self.fail('Unexpected remote operation')
        return subprocess.CompletedProcess(argv, 0, json.dumps(result), '')

    async def uploaded(self, source, destination, connect):
        self.events.append('upload')
        self.uploads.append((source.name, destination))
        await connect()
        data = source.read_bytes()
        return Receipt(len(data), hashlib.sha256(data).hexdigest(), 1, 0)

    def invoke(self, upload=None):
        with patch.dict(os.environ, self.env), \
             patch('sys.argv', ['deploy_remote.py', '--artifact', str(self.root),
                                '--commit', self.commit, '--request-id', 'test-1']), \
             patch.object(deploy.subprocess, 'run', side_effect=self.remote), \
             patch.object(uploader, 'upload', side_effect=upload or self.uploaded), \
             patch.object(uploader.asyncssh, 'connect', new_callable=AsyncMock) as connect, \
             redirect_stdout(io.StringIO()):
            deploy.main()
        return connect

    def test_verified_files_precede_refresh_and_submit(self):
        connect = self.invoke()
        self.assertEqual(self.events, ['status', 'upload', 'upload', 'refresh', 'submit'])
        self.assertEqual(self.uploads, [
            ('release.zip', '/C:/Apps/WeChatAgentBridge/inbox/test-1.zip.part'),
            ('controller.py', '/C:/Apps/WeChatAgentBridge/inbox/test-1.controller.py')])
        self.assertEqual(connect.await_count, 2)
        for call in connect.call_args_list:
            self.assertEqual(call.args, ('192.0.2.1',))
            self.assertEqual(call.kwargs['port'], 2222)
            self.assertEqual(call.kwargs['username'], 'fixture')
            self.assertEqual(Path(call.kwargs['known_hosts']).name, 'known_hosts')
            self.assertEqual(Path(call.kwargs['client_keys'][0]).name, 'key')
            self.assertIsNone(call.kwargs['agent_path'])
            self.assertIsNone(call.kwargs['config'])

    def test_either_upload_failure_blocks_all_activation(self):
        for failure_index in (0, 1):
            with self.subTest(failure_index=failure_index):
                self.events.clear()
                self.uploads.clear()
                async def fail(source, destination, connect):
                    if len(self.uploads) == failure_index:
                        raise TimeoutError('fixture transfer failure')
                    return await self.uploaded(source, destination, connect)
                with self.assertRaises(TimeoutError):
                    self.invoke(fail)
                self.assertNotIn('refresh', self.events)
                self.assertNotIn('submit', self.events)

    def test_mismatched_upload_receipt_blocks_activation(self):
        async def wrong(source, destination, connect):
            return Receipt(source.stat().st_size, '0' * 64, 1, 0)
        with self.assertRaisesRegex(ValueError, 'receipt'):
            self.invoke(wrong)
        self.assertEqual(self.events, ['status'])

    def test_invalid_controller_blocks_network(self):
        self.write_package(controller_hash='0' * 64)
        with self.assertRaisesRegex(ValueError, 'checksum'):
            self.invoke()
        self.assertEqual(self.events, [])

    def test_both_uploads_share_one_budget(self):
        calls = []
        async def delayed(source, destination, connect):
            calls.append(destination)
            await asyncio.sleep(0.08)
            data = source.read_bytes()
            return Receipt(len(data), hashlib.sha256(data).hexdigest(), 1, 0)
        digest = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        files = [(self.archive, '/one', digest), (self.archive, '/two', digest)]
        with patch.object(uploader, 'upload', side_effect=delayed), redirect_stdout(io.StringIO()):
            with self.assertRaises(TimeoutError):
                asyncio.run(deploy.upload_release(files, None, timeout=0.12))
        self.assertEqual(calls, ['/one', '/two'])

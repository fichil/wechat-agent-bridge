"""Upload one CI artifact and observe the detached server deployment task."""
import argparse
import asyncio
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
import zipfile

async def upload_release(files, connect, timeout=5400):
    """Both verified files share the transfer budget before any activation."""
    # Package inspection and controller tests do not need network dependencies.
    if __package__:
        from .upload_artifact import upload
    else:
        from upload_artifact import upload
    async with asyncio.timeout(timeout):
        for source, destination, expected_sha256 in files:
            print(json.dumps(dict(stage='uploading', file=source.name,
                                  bytes=source.stat().st_size)), flush=True)
            receipt = await upload(source, destination, connect)
            if receipt.sha256 != expected_sha256 or receipt.bytes != source.stat().st_size:
                raise ValueError('Upload receipt does not match the release')
            print(json.dumps(dict(stage='upload_verified', file=source.name,
                                  bytes=receipt.bytes, sha256=receipt.sha256,
                                  attempts=receipt.attempts, resumed_at=receipt.resumed_at)), flush=True)


def controller_source(archive, commit):
    """Read only the controller authorized by this exact CI package's manifest."""
    with zipfile.ZipFile(archive) as bundle:
        names = [name for name in bundle.namelist() if name.endswith('/portable-manifest.json')]
        if len(names) != 1: raise ValueError('Expected one package manifest')
        manifest = json.loads(bundle.read(names[0]))
        if manifest.get('development') or manifest.get('commit') != commit:
            raise ValueError('Controller package commit mismatch')
        source = bundle.read(names[0].rsplit('/', 1)[0] + '/bridge_portable/deploy.py')
        if hashlib.sha256(source).hexdigest() != manifest['files']['bridge_portable/deploy.py']:
            raise ValueError('Controller checksum mismatch')
        compile(source, 'deploy.py', 'exec')
        return source


def controller_refresh_code(root, request_id, checksum):
    # The existing controller's installation lock excludes an active deployment.
    # Keep its source as a recovery copy; never touch the application or data here.
    return f'''from pathlib import Path
import hashlib,json,os,runpy,shutil
root=Path({root!r})
current=root/'controller/deploy.py'
candidate=root/'inbox'/{(request_id + '.controller.py')!r}
source=candidate.read_bytes()
if hashlib.sha256(source).hexdigest()!={checksum!r}: raise ValueError('Controller checksum mismatch')
compile(source,str(current),'exec')
previous=runpy.run_path(str(current))
with previous['lock'](root):
    if current.read_bytes()!=source:
        backup=current.with_name({('deploy.before-' + request_id + '.py')!r})
        if not backup.exists(): shutil.copy2(current,backup)
        os.replace(candidate,current)
    else: candidate.unlink()
print(json.dumps({{'stage':'controller_ready'}}))
'''


def main():
    import asyncssh

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--artifact', type=Path, required=True)
    parser.add_argument('--commit', required=True)
    parser.add_argument('--request-id', required=True)
    args = parser.parse_args()
    if not re.fullmatch(r'[0-9a-f]{40}', args.commit) or not re.fullmatch(r'[A-Za-z0-9_-]{1,96}', args.request_id):
        raise ValueError('Invalid deployment identity')
    host, user = os.environ['DEPLOY_HOST'], os.environ['DEPLOY_USER']
    port = str(int(os.environ.get('DEPLOY_PORT', '22')))
    if not re.fullmatch(r'[A-Za-z0-9.:-]+', host) or not re.fullmatch(r'[A-Za-z0-9_.-]+', user):
        raise ValueError('Invalid SSH destination')
    files = list(args.artifact.glob('*.zip'))
    if len(files) != 1: raise ValueError('Expected exactly one deployment ZIP')
    archive = files[0].resolve()
    with archive.open('rb') as stream: checksum = hashlib.file_digest(stream, 'sha256').hexdigest()
    controller = controller_source(archive, args.commit)
    root = 'C:/Apps/WeChatAgentBridge'
    with tempfile.TemporaryDirectory(prefix='bridge-ssh-') as directory:
        key = Path(directory) / 'key'
        key.write_text(os.environ['DEPLOY_SSH_KEY'].replace('\r', '').strip() + '\n', encoding='ascii')
        key.chmod(0o600)
        hosts = Path(directory) / 'known_hosts'
        hosts.write_text(os.environ['DEPLOY_KNOWN_HOSTS'].replace('\r', '').strip() + '\n', encoding='ascii')
        options = ['-i', str(key), '-o', 'BatchMode=yes', '-o', 'IdentitiesOnly=yes',
                   '-o', 'StrictHostKeyChecking=yes', '-o', 'UserKnownHostsFile=' + str(hosts),
                   '-o', 'ConnectTimeout=15', '-o', 'ServerAliveInterval=15']
        destination = user + '@' + host

        def remote_script(script):
            script = "$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'; " + script
            encoded = base64.b64encode(script.encode('utf-16-le')).decode('ascii')
            result = subprocess.run(['ssh', *options, '-p', port, destination, 'powershell.exe', '-NoProfile',
                                     '-NonInteractive', '-EncodedCommand', encoded], capture_output=True, text=True, timeout=180)
            if result.returncode: raise RuntimeError('Remote command failed: ' + (result.stdout + result.stderr).strip())
            return json.loads(result.stdout.strip())

        def remote(action, extra=''):
            # All interpolated values above are validated and contain no shell syntax.
            return remote_script("& '" + root + "/controller/runtime/python.exe' -B -X utf8 '" + root +
                                 "/controller/deploy.py' " + action + " --root '" + root + "' " + extra + "; exit $LASTEXITCODE")

        remote('status')  # Fail before uploading if bootstrap is missing.
        controller_path = Path(directory) / 'controller.py'
        controller_path.write_bytes(controller)
        controller_checksum = hashlib.sha256(controller).hexdigest()
        # Windows SFTP exposes drive paths as /C:/.
        inbox = '/' + root + '/inbox/' + args.request_id
        files = [(archive, inbox + '.zip.part', checksum),
                 (controller_path, inbox + '.controller.py', controller_checksum)]
        def connect():
            return asyncssh.connect(host, port=int(port), username=user,
                                    client_keys=[str(key)], known_hosts=str(hosts),
                                    config=None, agent_path=None, connect_timeout=15,
                                    keepalive_interval=15, keepalive_count_max=3)
        asyncio.run(upload_release(files, connect))
        code = controller_refresh_code(root, args.request_id, controller_checksum)
        payload = base64.b64encode(code.encode('utf-8')).decode('ascii')
        print(json.dumps(remote_script("& '" + root + "/controller/runtime/python.exe' -B -X utf8 -c " +
              '\"import base64;exec(base64.b64decode(\'' + payload + '\'))\"; exit $LASTEXITCODE')), flush=True)
        result = remote('submit', '--request-id ' + args.request_id + ' --commit ' + args.commit + ' --sha256 ' + checksum)
        deadline = time.monotonic() + 3600
        previous = None
        failures = 0
        while time.monotonic() < deadline:
            if result != previous:
                print(json.dumps(result), flush=True)
                previous = result
            if result['stage'] in ('succeeded', 'superseded'): return
            if result['stage'] in ('failed', 'rolled_back'): raise RuntimeError('Deployment did not activate; see status above')
            time.sleep(10)
            try:
                result = remote('status', '--request-id ' + args.request_id)
                failures = 0
            except (OSError, RuntimeError, subprocess.TimeoutExpired):
                failures += 1
                if failures > 12: raise
        raise TimeoutError('Deployment remains pending; server task continues independently. Check the logged-in user and status.')


if __name__ == '__main__': main()

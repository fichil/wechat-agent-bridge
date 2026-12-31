"""Install only versioned, digest-checked assets from this project's stable releases."""

import hashlib
import io
import json
import re
import secrets
import socket
import subprocess
import sys
import threading
import zipfile

from bridge_paths import DATA, MANAGED_ROOT, ROOT
from bridge_portable.update_feed import API_URL, RELEASES_URL, fetch, version_key

PROTOCOL = 1
HOME = DATA / "plugins" / "vidu"
LEGACY = MANAGED_ROOT / "vidu" / "state" if MANAGED_ROOT else None
FILES = (
    "__init__.py",
    "adapter.py",
    "compact.py",
    "describe.mp3",
    "edge.py",
    "rtc.js",
    "rtc.py",
    "service.py",
    "wire.py",
    "worker.py",
)
LOCK = threading.RLock()
BOOT = """import sys,runpy
sys.path[:0]=[sys.argv[1],sys.argv[3]]
from vidu_adapter.worker import main
main()
"""


def state():
    return LEGACY if LEGACY and LEGACY.is_dir() else HOME / "state"


def occupied():
    with socket.socket() as sock:
        sock.settimeout(0.25)
        return sock.connect_ex(("127.0.0.1", 18769)) == 0


def pointer():
    path = HOME / "current.json"
    return json.loads(path.read_text("utf8")) if path.exists() else {}


def switch(data):
    HOME.mkdir(parents=True, exist_ok=True)
    tmp = HOME / "pending.json"
    tmp.write_text(json.dumps(data), encoding="utf8")
    tmp.replace(HOME / "current.json")


def compatible(manifest):
    return manifest.get("minimum", PROTOCOL + 1) <= PROTOCOL <= manifest.get("maximum", 0)


def folder(manifest):
    if not re.fullmatch("[a-f0-9]{64}", manifest["digest"]):
        raise ValueError("invalid install")
    return HOME / "versions" / manifest["digest"]


def invoke(manifest, operation, **fields):
    directory = folder(manifest)
    for name in FILES:
        file = directory / "vidu_adapter" / name
        if file.resolve() != file or hashlib.sha256(file.read_bytes()).hexdigest() != manifest["files"][name]:
            raise ValueError("damaged plugin")
    proc = subprocess.run(
        [sys.executable, "-I", "-B", "-c", BOOT, str(directory), str(state()), str(ROOT)],
        input=json.dumps(dict(protocol=PROTOCOL, operation=operation, **fields)).encode(),
        timeout=110 if operation == "describe" else 20,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    response = json.loads(proc.stdout)
    if response["protocol"] != PROTOCOL:
        raise ValueError("protocol")
    return response["result"]


def asset(release, filename, limit):
    expected = RELEASES_URL + "/download/" + release["tag_name"] + "/" + filename
    (item,) = [
        i
        for i in release["assets"]
        if i["name"] == filename and i["browser_download_url"] == expected and i["state"] == "uploaded"
    ]
    data = fetch(expected, limit=limit)
    if "sha256:" + hashlib.sha256(data).hexdigest() != item.get("digest"):
        raise ValueError("digest")
    return data


def available():
    releases = json.loads(fetch(API_URL + "?per_page=100", limit=8 * 1024 * 1024))
    stable = [
        r
        for r in releases
        if re.fullmatch(r"vidu-v\d+\.\d+\.\d+", r["tag_name"])
        and not r["draft"]
        and not r["prerelease"]
        and r.get("published_at")
    ]
    for release in sorted(stable, key=lambda r: version_key(r["tag_name"][5:]), reverse=True):
        tag = release["tag_name"]
        candidate = json.loads(asset(release, tag + ".json", 65536))
        if candidate["version"] == tag[6:] and compatible(candidate):
            return release, candidate
    raise ValueError("no compatible plugin")


def install(release, manifest):
    data = asset(release, release["tag_name"] + ".zip", 8 * 1024 * 1024)
    if not compatible(manifest) or hashlib.sha256(data).hexdigest() != manifest["digest"]:
        raise ValueError("package")
    target = folder(manifest) / "vidu_adapter"
    with zipfile.ZipFile(io.BytesIO(data)) as package:
        if (
            sorted(package.namelist()) != sorted(FILES)
            or sum(f.file_size for f in package.infolist()) > 12 * 1024 * 1024
        ):
            raise ValueError("package contents")
        target.mkdir(parents=True, exist_ok=True)
        for name in FILES:
            content = package.read(name)
            if (
                hashlib.sha256(content).hexdigest() != manifest["files"][name]
                or (target / name).resolve() != target / name
            ):
                raise ValueError("invalid component")
            (target / name).write_bytes(content)
    if invoke(manifest, "check") is not True:
        raise ValueError("self test")
    current = pointer()
    switch(dict(active=manifest, previous=current.get("active")))


def ensure():
    with LOCK:
        current = pointer()
        active = current.get("active")
        if active and not compatible(active):
            previous = current.get("previous")
            if previous and compatible(previous) and invoke(previous, "check"):
                switch(dict(active=previous, previous=active))
            else:
                install(*available())


def manage(body):
    with LOCK:
        active = pointer().get("active")
        op = body.operation
        location = state()
        version = None
        busy = occupied()
        if op in ("install", "configure", "remove", "rollback") and busy:
            raise ValueError("legacy instance")
        if op in ("install", "check"):
            release, manifest = available()
            version = manifest["version"]
            if op == "install":
                install(release, manifest)
        elif op == "configure":
            from backend.app.secret_protection import protect

            location.mkdir(exist_ok=True, parents=True)
            if not body.key or not body.avatar:
                raise ValueError("missing credentials")
            pending = location / "pending.dpapi"
            pending.write_bytes(
                protect(
                    json.dumps(
                        dict(
                            key=body.key.get_secret_value(),
                            avatar=body.avatar,
                            local=secrets.token_urlsafe(32),
                        )
                    )
                )
            )
            pending.replace(location / "credentials.dpapi")
        elif op == "remove":
            # Deregister code, keep encrypted state and the billing hold across reinstalls.
            switch({})
        elif op == "rollback":
            previous = pointer().get("previous")
            if not previous or not compatible(previous) or not invoke(previous, "check"):
                raise ValueError("cannot roll back")
            switch(dict(active=previous, previous=active))
        active = pointer().get("active")
        return dict(
            installed=active and active["version"],
            available=version,
            compatible=bool(active and compatible(active)),
            configured=(location / "credentials.dpapi").is_file(),
            billing_hold=(location / "billing-hold.dpapi").exists(),
            legacy_running=busy,
            rollback=bool(pointer().get("previous")),
        )


def describe(jpeg):
    with LOCK:
        active = pointer().get("active")
        if not active or not compatible(active) or occupied() or (state() / "billing-hold.dpapi").exists():
            raise ValueError("unavailable")
        return invoke(active, "describe", jpeg=jpeg)

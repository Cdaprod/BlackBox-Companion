#!/usr/bin/env python3
"""Revision-bound Compose release operations. No service changes without deploy/rollback."""
import argparse
import hashlib
import http.client
import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import tarfile
import tempfile
import time
import urllib.error
import urllib.request

HERE = Path(__file__).resolve().parents[1]
PROJECT = "blackbox-companion"
SERVICES = {"caddy": "dashboard", "blackbox-bridge": "bridge"}
BASES = {
    "dashboard": ("caddy:2-alpine", "caddy@sha256:003a97808e781aa9f7e75cc2f43d34d461099031faf5e20faefb9f61126836f0"),
    "bridge": ("python:3.12-slim-bookworm", "python@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64"),
}
D = shutil.which("docker")
G = shutil.which("git")


def run(argv, *, cwd=None, env=None, data=None, check=True):
    p = subprocess.run(argv, cwd=cwd, env=env, input=data, capture_output=True)
    if check and p.returncode:
        # Compose output can contain credentials. Never echo it.
        raise RuntimeError(f"{Path(argv[0]).name} {argv[1]} failed (exit {p.returncode})")
    return p


def docker(*args, **kw):
    return run([D, *args], **kw)


def git(*args):
    return run([G, *args], cwd=HERE).stdout.decode().strip()


ROOT = Path(git("rev-parse", "--path-format=absolute", "--git-common-dir")).parent
STATE = ROOT / ".runtime" / "deployment"
OVERLAY = HERE / "bridge/compose.production.yaml"
BASE = HERE / "bridge/compose.yaml"


def resolve(ref):
    if not ref:
        raise RuntimeError("Specify RELEASE_REF")
    sha = git("rev-parse", "--verify", ref + "^{commit}")
    if len(sha) != 40:
        raise RuntimeError("Expected full commit")
    return sha


def images(sha):
    lock = (HERE / "bridge/requirements.release.lock").read_bytes()
    recipe = hashlib.sha256(lock).hexdigest()[:12]
    return {"dashboard": f"blackbox-companion-dashboard:git-{sha}",
            "bridge": f"blackbox-companion-bridge:git-{sha}-deps-{recipe}"}


def inspect_image(tag):
    p = docker("image", "inspect", tag, check=False)
    if p.returncode:
        return None
    return json.loads(p.stdout)[0]


def verify_images(tags, sha=None, ids=None):
    for kind, tag in tags.items():
        obj = inspect_image(tag)
        if not obj or (ids and obj["Id"] != ids[kind]):
            raise RuntimeError(f"{kind} image missing or identity changed")
        labels = obj["Config"].get("Labels") or {}
        if sha and labels.get("org.opencontainers.image.revision") != sha:
            raise RuntimeError(f"{kind} image revision mismatch")


def build(sha):
    tags = images(sha)
    for kind, tag in tags.items():
        existing = inspect_image(tag)
        if existing:
            verify_images({kind: tag}, sha)
            continue
        # Only committed files enter the build context; no local env or media.
        archive = run([G, "archive", sha, "bridge", "blackbox-portable-dashboard.html"], cwd=HERE).stdout
        import io
        with tempfile.TemporaryDirectory(prefix="companion-release-") as tmp:
            folder = Path(tmp)
            with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
                tar.extractall(folder, filter="data")
            file = folder / "bridge" / ("Dockerfile.caddy" if kind == "dashboard" else "Dockerfile")
            old, pinned = BASES[kind]
            text = file.read_text()
            if not text.startswith("FROM " + old + "\n"):
                raise RuntimeError(f"Unexpected {kind} Dockerfile base")
            file.write_text(text.replace("FROM " + old + "\n", "FROM " + pinned + "\n", 1))
            if kind == "bridge":
                lock = (HERE / "bridge/requirements.release.lock").read_bytes()
                (folder / "bridge/requirements.txt").write_bytes(lock)
                text = file.read_text()
                command = "RUN pip install --no-cache-dir -r requirements.txt"
                if command not in text:
                    raise RuntimeError("Unexpected bridge dependency install")
                file.write_text(text.replace(command, command.replace("install ", "install --no-deps ") + " && pip check", 1))
            context = folder if kind == "dashboard" else folder / "bridge"
            docker("build", "--pull=false", "--label", "org.opencontainers.image.revision=" + sha,
                   "--label", "org.opencontainers.image.source=https://github.com/Cdaprod/BlackBox-Companion",
                   "--label", "org.opencontainers.image.base.name=" + pinned,
                   "-f", str(file), "-t", tag, str(context))
    verify_images(tags, sha)
    ids = {kind: inspect_image(tag)["Id"] for kind, tag in tags.items()}
    private_dir(STATE)
    receipt = build_receipt(sha)
    data = {"revision": sha, "images": tags, "ids": ids, "bases": BASES}
    if receipt.exists():
        if json.loads(receipt.read_text()) != json.loads(json.dumps(data)):
            raise RuntimeError("Existing build receipt differs; investigate image identity")
    else:
        write_private(receipt, data)
    print("Built and verified", sha, tags, "receipt", receipt)


def build_receipt(sha):
    recipe = hashlib.sha256((HERE / "bridge/requirements.release.lock").read_bytes()).hexdigest()[:12]
    return STATE / f"build-{sha}-{recipe}.json"


def compose(tags, files=None):
    env = dict(os.environ, COMPANION_DASHBOARD_IMAGE=tags["dashboard"],
               COMPANION_BRIDGE_IMAGE=tags["bridge"])
    args = ["compose", "--project-directory", str(ROOT / "bridge"), "-p", PROJECT,
            "--profile", "chatgpt", "--profile", "semantic"]
    for f in files or [BASE, OVERLAY]:
        args += ["-f", str(f)]
    return args, env


def config(tags, files=None):
    args, env = compose(tags, files)
    return json.loads(docker(*args, "config", "--format", "json", env=env).stdout)


def containers():
    ids = docker("ps", "-aq", "--filter", "label=com.docker.compose.project=" + PROJECT).stdout.split()
    if not ids:
        raise RuntimeError("Compose project is not present")
    items = json.loads(docker("inspect", *[i.decode() for i in ids]).stdout)
    return {x["Config"]["Labels"]["com.docker.compose.service"]: x for x in items}


def mounts(x):
    return sorted((m["Type"], m.get("Name") or m["Source"], m["Destination"], m["RW"]) for m in x["Mounts"])


def envmap(x):
    return dict(e.split("=", 1) for e in x["Config"].get("Env", []) if "=" in e)


def health(items):
    for name in ("caddy", "blackbox-bridge", "chatgpt-tunnel", "qdrant", "query-ollama", "ollama"):
        x = items.get(name)
        if not x or x["State"]["Status"] != "running":
            raise RuntimeError(f"{name} is not running")
        if x["State"].get("Health", {}).get("Status", "healthy") != "healthy":
            raise RuntimeError(f"{name} is not healthy")
    probe = items["blackbox-bridge"]["Config"].get("Healthcheck", {}).get("Test", [])
    if not probe or probe[0] != "CMD":
        raise RuntimeError("Bridge has no executable authenticated health probe")
    # Run the existing probe in the container; credentials never leave it.
    docker("exec", items["blackbox-bridge"]["Id"], *probe[1:])
    try:
        with urllib.request.urlopen("http://127.0.0.1:8795/auth/operator/check", timeout=10) as r:
            status = r.status
    except urllib.error.HTTPError as e:
        status = e.code
    if status != 401:
        raise RuntimeError("Operator authentication did not reject an anonymous request")
    ca = docker("exec", items["caddy"]["Id"], "cat", "/data/caddy/pki/authorities/local/root.crt").stdout
    ctx = ssl.create_default_context(cadata=ca.decode())
    address = envmap(items["caddy"]).get("COMPANION_ADDRESS", "cda-macbook.local:8443")
    host = address.rsplit(":", 1)[0]
    with socket.create_connection(("127.0.0.1", 8443), timeout=10) as sock:
        with ctx.wrap_socket(sock, server_hostname=host) as tls:
            tls.sendall(f"GET / HTTP/1.1\r\nHost: {address}\r\nConnection: close\r\n\r\n".encode())
            response = http.client.HTTPResponse(tls)
            response.begin()
            if response.status != 200 or b"<html" not in response.read().lower():
                raise RuntimeError("TLS dashboard health check failed")


def audit(check_health=True):
    items = containers()
    tags = {"dashboard": items["caddy"]["Config"]["Image"],
            "bridge": items["blackbox-bridge"]["Config"]["Image"]}
    desired = config(tags)["services"]
    for service in SERVICES:
        x = items[service]
        labels = x["Config"]["Labels"]
        files = labels["com.docker.compose.project.config_files"].split(",")
        old = config(tags, files)["services"][service]
        new = desired[service]
        ignored = {"image", "pull_policy"}
        different = sorted(k for k in set(old) | set(new) if k not in ignored and old.get(k) != new.get(k))
        if different:
            raise RuntimeError(f"{service} effective configuration differs in {different}")
        actual = envmap(x)
        if any(actual.get(k) != v for k, v in (new.get("environment") or {}).items()):
            raise RuntimeError(f"{service} runtime environment differs")
        for v in new.get("volumes", []):
            source = v.get("source")
            if v["type"] == "volume":
                source = config(tags)["volumes"][source]["name"]
            expected = (v["type"], source, v["target"], not v.get("read_only", False))
            if expected not in mounts(x):
                raise RuntimeError(f"{service} mount differs: {v['target']}")
    tunnel = items["chatgpt-tunnel"]
    old_path = next(m["Source"] for m in tunnel["Mounts"] if m["Destination"] == "/etc/tunnel.yaml")
    if Path(old_path).read_bytes() != (ROOT / "bridge/tunnel.yaml").read_bytes():
        raise RuntimeError("Canonical tunnel configuration differs from running mount")
    if check_health:
        health(items)
    print("Effective core configuration, mounts and tunnel configuration verified" +
          ("; authenticated health verified" if check_health else ""))
    return items


def private_dir(path):
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path, 0o700)


def write_private(path, data):
    with open(path, "x", encoding="utf-8") as f:
        os.chmod(path, 0o600)
        json.dump(data, f, indent=2)
        f.write("\n")


def archive():
    items = containers()
    files = sorted({f for s in SERVICES for f in items[s]["Config"]["Labels"]
                    ["com.docker.compose.project.config_files"].split(",")
                    if Path(f).resolve() != (ROOT / "bridge/compose.yaml").resolve()})
    entries = [(f, hashlib.sha256(Path(f).read_bytes()).hexdigest()) for f in files]
    key = hashlib.sha256(json.dumps(entries).encode()).hexdigest()[:16]
    folder = ROOT / ".runtime" / "deployment-archive" / key
    private_dir(folder)
    manifest = folder / "manifest.json"
    if manifest.exists():
        print("Archive already present", folder)
        return
    rows = []
    for i, (src, digest) in enumerate(entries):
        dst = folder / f"{i:03d}-{Path(src).name}"
        if not dst.exists():
            with open(dst, "xb") as f:
                os.chmod(dst, 0o600)
                f.write(Path(src).read_bytes())
        if hashlib.sha256(dst.read_bytes()).hexdigest() != digest:
            raise RuntimeError("Archive checksum mismatch")
        rows.append({"source": src, "file": dst.name, "sha256": digest})
    write_private(manifest, rows)
    print("Private override archive", folder, "files", len(rows))


def snapshot(items):
    ids = {kind: items[s]["Image"] for s, kind in SERVICES.items()}
    key = hashlib.sha256(json.dumps(ids, sort_keys=True).encode()).hexdigest()[:16]
    tags = {kind: f"blackbox-companion-{kind}:rollback-{key}" for kind in ids}
    private_dir(STATE)
    receipt = STATE / f"rollback-{key}.json"
    for kind, tag in tags.items():
        existing = inspect_image(tag)
        if existing and existing["Id"] != ids[kind]:
            raise RuntimeError("Rollback tag collision")
        if not existing:
            docker("tag", ids[kind], tag)
    verify_images(tags, ids=ids)
    data = {"project": PROJECT, "images": tags, "ids": ids,
            "mounts": {s: mounts(items[s]) for s in SERVICES}}
    if not receipt.exists():
        write_private(receipt, data)
    print("Rollback receipt", receipt)
    return receipt


def activate(tags, *, sha=None, receipt=None):
    if sha:
        saved = json.loads(build_receipt(sha).read_text())
        if saved["revision"] != sha or saved["images"] != tags:
            raise RuntimeError("Build receipt mismatch")
        verify_images(tags, sha=sha, ids=saved["ids"])
    else:
        verify_images(tags)
    items = audit(check_health=not bool(receipt))
    if receipt:
        saved = json.loads(Path(receipt).read_text())
        if saved["project"] != PROJECT:
            raise RuntimeError("Wrong rollback project")
        verify_images(tags, ids=saved["ids"])
        for s in SERVICES:
            if [list(m) for m in mounts(items[s])] != saved["mounts"][s]:
                raise RuntimeError("Rollback mount identity mismatch")
        previous = None
    else:
        previous = snapshot(items)
    before = {s: mounts(items[s]) for s in SERVICES}
    args, env = compose(tags)
    try:
        docker(*args, "up", "-d", "--no-deps", "--no-build", "--pull", "never",
               "--wait", "--wait-timeout", "180", "blackbox-bridge", "caddy", env=env)
        after = containers()
        if any(mounts(after[s]) != before[s] for s in SERVICES):
            raise RuntimeError("Persistent mount identity changed")
        for s, kind in SERVICES.items():
            if after[s]["Image"] != inspect_image(tags[kind])["Id"]:
                raise RuntimeError("Running image identity mismatch")
        health(after)
    except Exception:
        if previous:
            print("Activation failed; use rollback receipt", previous)
        raise
    print("Activation and health verified")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["build", "audit", "archive", "snapshot", "deploy", "rollback"])
    parser.add_argument("--ref")
    parser.add_argument("--receipt")
    a = parser.parse_args()
    if not D or not G:
        raise RuntimeError("docker and git are required")
    if a.action == "build":
        build(resolve(a.ref))
    elif a.action == "audit":
        audit()
    elif a.action == "archive":
        archive()
    elif a.action == "snapshot":
        snapshot(audit())
    elif a.action == "deploy":
        sha = resolve(a.ref)
        activate(images(sha), sha=sha)
    else:
        if not a.receipt:
            raise RuntimeError("Specify ROLLBACK_RECEIPT")
        saved = json.loads(Path(a.receipt).read_text())
        activate(saved["images"], receipt=a.receipt)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        raise SystemExit(str(exc))

"""Build a verified source-only bridge image without invoking BuildKit.

Offline recovery for a stuck builder; never changes running containers or volumes.
The immutable base and Git revision must be chosen and reviewed by the operator.
"""
import argparse
import hashlib
import io
import json
import re
import subprocess
import tarfile
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DOCKER = "/Applications/Docker.app/Contents/Resources/bin/docker"
GIT = "/opt/homebrew/Cellar/git/2.51.0/bin/git"
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
REVISION = re.compile(r"[0-9a-f]{40}")
TAG = re.compile(r"blackbox-companion-bridge-candidate:[a-z0-9][a-z0-9_.-]{0,100}")


def command(argv, *, data=None, timeout=30):
    result = subprocess.run(argv, input=data, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, cwd=ROOT, timeout=timeout)
    if result.returncode:
        # Do not echo arbitrary Docker output or inherited image environment.
        raise RuntimeError(f"{Path(argv[0]).name} {argv[1]} exited {result.returncode}")
    return result.stdout


def docker(*args, **kwargs):
    return command([DOCKER, *args], **kwargs)


def inspect(image):
    return json.loads(docker("image", "inspect", image))[0]


def source(revision, path):
    return command([GIT, "show", revision + ":bridge/" + path])


def overlay_files(dockerfile):
    lines = [s.strip() for s in dockerfile.decode().splitlines()
             if s.strip() and not s.lstrip().startswith("#")]
    if len(lines) not in (3,4,5) or lines[:2] != ["ARG BASE_IMAGE", "FROM ${BASE_IMAGE}"]:
        raise ValueError("Unexpected source-only Dockerfile")
    match = re.fullmatch(r"COPY --chown=10001:10001 (.+) /app/", lines[2])
    if not match:
        raise ValueError("Unexpected overlay instruction")
    files = match.group(1).split()
    if len(lines)==5:
        # The commissioned runtime uses a second source-only COPY group.
        extra=re.fullmatch(r"COPY --chown=10001:10001 (.+) /app/",lines[3])
        if not extra:raise ValueError("Unexpected secondary overlay instruction")
        files.extend(extra.group(1).split())
    if len(set(files)) != len(files) or not all(
        re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9]*\.(py|js)", n) for n in files
    ):
        raise ValueError("Unsafe or duplicate overlay path")
    if len(lines) in (4,5):
        if lines[-1]!="COPY --chown=10001:10001 policies/creator-profiles-v1.json /app/policies/":
            raise ValueError("Unexpected policy overlay instruction")
        files.append("policies/creator-profiles-v1.json")
    return files


def archive(sources):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w") as tar:
        for name, data in sources.items():
            item = tarfile.TarInfo(name)
            item.size, item.mode, item.uid, item.gid = len(data), 0o644, 10001, 10001
            tar.addfile(item, io.BytesIO(data))
    return out.getvalue()


def verify_config(base, candidate):
    if candidate["RootFS"]["Layers"][:-1] != base["RootFS"]["Layers"]:
        raise ValueError("Base layers changed")
    for field in ("Os", "Architecture", "Variant"):
        if candidate.get(field) != base.get(field):
            raise ValueError("Platform changed: " + field)
    a, b = dict(base["Config"]), dict(candidate["Config"])
    # Docker commit can omit legacy Windows command escaping metadata on Linux.
    # A true flag is safe to normalize only for explicit, identical argv arrays.
    explicit_argv = all(isinstance(a.get(k), list) and a[k]
                        and all(isinstance(arg, str) for arg in a[k])
                        and a[k] == b.get(k) for k in ("Entrypoint", "Cmd"))
    if base["Os"] == "linux" and (not a.get("ArgsEscaped") and not b.get("ArgsEscaped")
                                  or explicit_argv and a.get("ArgsEscaped") is True and "ArgsEscaped" not in b):
        a.pop("ArgsEscaped", None)
        b.pop("ArgsEscaped", None)
    if a != b:
        raise ValueError("Image configuration changed")


def require_absent(tag):
    result = subprocess.run([DOCKER, "image", "inspect", tag],
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                            cwd=ROOT, timeout=15)
    if result.returncode == 0:
        raise RuntimeError("Candidate tag already exists")
    if b"No such image" not in result.stderr:
        raise RuntimeError("Cannot verify candidate tag absence")


def build(base_id, revision, tag):
    if not DIGEST.fullmatch(base_id) or not REVISION.fullmatch(revision) or not TAG.fullmatch(tag):
        raise ValueError("Require full local image ID, full Git SHA and candidate tag")
    base = inspect(base_id)
    if base["Id"] != base_id or base["Config"].get("Volumes"):
        raise ValueError("Base identity mismatch or declared volumes")
    require_absent(tag)
    sources = {n: source(revision, n) for n in overlay_files(source(revision, "Dockerfile.runtime-overlay"))}
    expected = {n: hashlib.sha256(data).hexdigest() for n, data in sources.items()}
    name = "companion-offline-overlay-" + uuid.uuid4().hex
    cid = None
    try:
        cid = docker("create", "--pull=never", "--network=none", "--name", name, base_id).decode().strip()
        if json.loads(docker("inspect", cid))[0]["State"]["Status"] != "created":
            raise RuntimeError("Unexpected container state")
        docker("cp", "-a", "-", cid + ":/app/", data=archive(sources), timeout=60)
        for n, data in sources.items():
            with tarfile.open(fileobj=io.BytesIO(docker("cp", cid + ":/app/" + n, "-"))) as tar:
                members = tar.getmembers()
                if len(members) != 1:
                    raise ValueError("Unexpected copied file count")
                m = members[0]
                if not m.isfile() or m.uid != 10001 or m.gid != 10001 or tar.extractfile(m).read() != data:
                    raise ValueError("File verification failed: " + n)
        image = docker("commit", "--pause=false", cid, timeout=120).decode().strip()
        if not DIGEST.fullmatch(image):
            raise ValueError("Invalid candidate image ID")
        verify_config(base, inspect(image))
        probe = """import hashlib,json,os,pathlib
p=pathlib.Path('/app')
for name,expected in json.loads(os.environ['EXPECTED']).items():
    f=p/name
    data=f.read_bytes()
    assert hashlib.sha256(data).hexdigest()==expected
    assert f.stat().st_uid==f.stat().st_gid==10001
    if name.endswith('.py'): compile(data,name,'exec')
import sys
sys.path.insert(0,str(p))
import progressive,temporal_depth,native_intelligence_inspection,native_reference
assert progressive.acquisition_retry_at is native_reference.acquisition_retry_at
assert temporal_depth.acquisition_retry_at is native_reference.acquisition_retry_at
if 'capability_inspection.py' in json.loads(os.environ['EXPECTED']):
    import production,capability_inspection,inspect
    assert hasattr(capability_inspection.CapabilityInspections,'create_technical')
    assert 'track_plan' in inspect.signature(capability_inspection.CapabilityInspections).parameters
"""
        docker("run", "--rm", "--pull=never", "--network=none", "--read-only",
               "--entrypoint", "python", "-e", "EXPECTED=" + json.dumps(expected),
               image, "-c", probe, timeout=60)
        require_absent(tag)
        docker("tag", image, tag)
        if inspect(tag)["Id"] != image:
            raise RuntimeError("Candidate tag changed")
        return {"base": base_id, "revision": revision, "image": image,
                "tag": tag, "source_sha256": expected}
    finally:
        if cid:
            docker("rm", cid)
        else:
            # A timed-out create can finish server-side. Inspect only our UUID name.
            try:
                record = json.loads(docker("container", "inspect", name))[0]
            except RuntimeError:
                record = None
            if record and record["Image"] == base_id and record["State"]["Status"] == "created":
                docker("rm", record["Id"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--tag", required=True)
    args = parser.parse_args()
    print(json.dumps(build(args.base, args.revision, args.tag), sort_keys=True), flush=True)


if __name__ == "__main__":
    main()

"""Local operator release procedure for the verified poster Studio candidate.

Default is read-only preflight. Run --apply locally to authorize the bridge
replacement and --activate to explicitly enable poster inference after release
verification. No source download, model change, or new permission is requested.
"""
import argparse
import fcntl
import json
import re
import subprocess
import time
from pathlib import Path

from benchmark_mvge import ROOT, DOCKER, api, bridge
from commission_mvge import COMPOSE, inspect, env, mounts, others, drain, atomic, run

SOURCE = "3d88dddf47df2129bd1cb4c0869c4c71b35061d3"
BASE = "sha256:7c5a8d6dba7519a95151f4f6c672aeb4702faa8a3961b34209a8a4605b86a495"
IMAGE = "sha256:95e13d3c754000ba00697bac5420b22457ffc1301da52944d073589bf361f8b6"
TAG = "blackbox-companion-bridge-candidate:poster-studio-3d88ddd"
OVERRIDE = ROOT / ".runtime/mvge-caption-20261208/candidate.yaml"
RECEIPT = OVERRIDE.with_name("poster-studio-3d88ddd-receipt.json")
BACKUP = OVERRIDE.with_name("prior-poster-studio-3d88ddd.yaml")
UPGRADE = False
RENDER_OUTPUT = "/dev/shm/companion-render-outputs"
RENDER_SOURCE = "/dev/shm/companion-render-sources"
RENDER_ENV = {"COMPANION_RENDER_OUTPUT_ROOT": RENDER_OUTPUT,
              "COMPANION_RENDER_SOURCE_ROOT": RENDER_SOURCE}
RENDER_MIN_FREE = 320 * 1024**2

def render_roots(*, create=False):
    """Require private tmpfs roots: rendered bytes never enter durable volumes."""
    import os
    import shutil
    import stat
    from pathlib import Path
    base = Path("/dev/shm")
    require(base.is_dir() and not base.is_symlink() and base.is_mount(),
            "Expected isolated shared-memory mount")
    mounts = Path("/proc/mounts").read_text().splitlines()
    require(any(m.split()[1:3] == ["/dev/shm", "tmpfs"] for m in mounts),
            "Render storage is not a memory-backed tmpfs")
    require(shutil.disk_usage(base).free >= RENDER_MIN_FREE,
            "Insufficient shared-memory render capacity")
    for value in (RENDER_OUTPUT, RENDER_SOURCE):
        path = Path(value)
        require(path.parent == base and not path.is_symlink(),
                "Render roots must be direct, non-symlink volume children")
        if create:
            path.mkdir(mode=0o700, exist_ok=True)
        require(path.is_dir() and not path.is_symlink() and path.resolve() == path,
                "Configured render root missing or replaced")
        require(path.stat().st_uid == os.getuid() and path.stat().st_mode & 0o077 == 0,
                "Render root must be owned by service account and private")
    return True

def validate_render_paths(*, create=False):
    """Run tmpfs admission as the live unprivileged bridge user."""
    import inspect as inspect_module
    body = inspect_module.getsource(require) + "\n" + inspect_module.getsource(render_roots)
    body = ("RENDER_OUTPUT=" + repr(RENDER_OUTPUT) + "\nRENDER_SOURCE=" + repr(RENDER_SOURCE)
            + "\nRENDER_MIN_FREE=" + repr(RENDER_MIN_FREE) + "\n" + body
            + "\nrender_roots(create=" + repr(create) + ")")
    subprocess.run([DOCKER,"exec","blackbox-companion-blackbox-bridge-1","python","-c",body],
                   cwd=ROOT, check=True, timeout=20)

def render_override(raw):
    """Append only the exact two private roots to the existing final override."""
    candidate = replace_image(raw)
    require(b"COMPANION_RENDER_OUTPUT_ROOT" not in candidate
            and b"COMPANION_RENDER_SOURCE_ROOT" not in candidate,
            "Unexpected existing render override")
    require(candidate.endswith(b"\n"), "Expected newline-terminated final override")
    environment = b"    environment:\n"
    if environment in candidate:
        require(candidate.count(environment) == 1, "Duplicate existing environment map")
        tail = candidate.split(environment, 1)[1]
        require(bool(tail) and all(line.startswith(b"      ") and b":" in line
                                  for line in tail.splitlines()),
                "Unexpected content after final bridge environment block")
        prefix = b""
    else:
        prefix = environment
    return candidate + prefix + (
        b"      COMPANION_RENDER_OUTPUT_ROOT: /dev/shm/companion-render-outputs\n"
        b"      COMPANION_RENDER_SOURCE_ROOT: /dev/shm/companion-render-sources\n"
    )

def verify_render_configuration(old, updated):
    """Only the bridge image and two exact environment keys may change."""
    import copy
    expected = copy.deepcopy(old)
    expected["services"]["blackbox-bridge"]["image"] = TAG
    for key, value in RENDER_ENV.items():
        require(key not in expected["services"]["blackbox-bridge"].get("environment", {}),
                "Render environment already active")
        expected["services"]["blackbox-bridge"].setdefault("environment", {})[key] = value
    require(updated == expected, "Unexpected effective Compose changes")

def verify_render_runtime(before, after):
    """No change to mounts, other environment or companion containers."""
    previous = dict(x.split("=", 1) for x in env(before))
    current = dict(x.split("=", 1) for x in env(after))
    require(all(key not in previous for key in RENDER_ENV),
            "Render roots unexpectedly active before upgrade")
    require({key: current.pop(key, None) for key in RENDER_ENV} == RENDER_ENV,
            "Expected private render roots absent at runtime")
    require(current == previous and mounts(after) == mounts(before),
            "Unexpected runtime environment or mount changes")

def require(condition, message):
    if not condition:
        raise RuntimeError(message)

def replace_image(raw):
    data, count = re.subn(rb"(?m)^([ \t]*image:[ \t]*)[^\r\n]+$",
                          lambda m: m[1] + TAG.encode(), raw)
    require(count == 1, "Expected exactly one image in existing override")
    return data

def snapshot():
    return bridge("""import os,sqlite3,json
d=sqlite3.connect('file:'+os.environ['INVENTORY_DB']+'?mode=ro',uri=True,timeout=8)
d.execute('BEGIN')
tables={r[0] for r in d.execute("SELECT name FROM sqlite_master WHERE type='table'")}
print(json.dumps({'vectors':[x[0] for x in d.execute('SELECT id FROM retrieval_records WHERE vector IS NOT NULL')],
 'captions':[x[0] for x in d.execute('SELECT id FROM prepared_caption_lineage')],
 'keeps':[x[0] for x in d.execute('SELECT id FROM cut_keeps')],
 'jobs':[x[0] for x in d.execute("SELECT key FROM media_analysis WHERE state IN ('queued','sampling','running')")],
 'policy':d.execute('SELECT payload FROM indexing_policy WHERE id=1').fetchone()[0],
 'activation':d.execute("SELECT value FROM retrieval_metadata WHERE key='prepared_caption_inference_v1'").fetchone(),
 'poster_activation':d.execute("SELECT value FROM retrieval_metadata WHERE key='prepared_poster_visual_v1'").fetchone(),
 'posters':d.execute('SELECT count(*) FROM prepared_poster_lineage').fetchone()[0] if 'prepared_poster_lineage' in tables else None,
 'poster_ids':[x[0] for x in d.execute('SELECT id FROM prepared_poster_lineage')] if 'prepared_poster_lineage' in tables else [],
 'poster_description_ids':[x[0] for x in d.execute('SELECT id FROM prepared_poster_description_lineage')] if 'prepared_poster_description_lineage' in tables else [],
 'poster_description_activation':d.execute("SELECT value FROM retrieval_metadata WHERE key='prepared_poster_description_v1'").fetchone(),
 'independent':[d.execute("SELECT count(*) FROM playback_sessions WHERE state IN ('queued','claimed','playing')").fetchone()[0],
 d.execute("SELECT count(*) FROM capability_inspections WHERE state IN ('queued','claimed','running')").fetchone()[0],
 d.execute("SELECT count(*) FROM render_requests WHERE cancelled=0").fetchone()[0]]}))""")

def wait_ready():
    # A populated registry can take longer than the former 24-second retry
    # window to initialize. Keep both wall-clock and attempt bounds; still
    # require the authenticated health response before accepting any cutover.
    attempts=40
    deadline=time.monotonic()+120
    for attempt in range(1,attempts+1):
        try:
            if api("/api/health",quiet=True) is not None:
                return
        except (subprocess.CalledProcessError,subprocess.TimeoutExpired,OSError,json.JSONDecodeError) as error:
            print(f"Bridge readiness pending ({attempt}/{attempts}): {type(error).__name__}",flush=True)
        remaining=deadline-time.monotonic()
        if attempt==attempts or remaining<=0:break
        time.sleep(min(3,remaining))
    raise RuntimeError("Bridge readiness unverified")

def resume():
    for _ in range(3):
        try:
            if api("/api/media/index/maintenance?enabled=false", True)["maintenance"] is False:
                return
        except Exception:
            time.sleep(3)
    raise RuntimeError("Admission restoration unverified; inspect maintenance before further changes")

def check_retention(old, new):
    for key in ("vectors", "captions", "keeps"):
        require(set(old[key]) <= set(new[key]), "Lost retained " + key)
    require(old["policy"] == new["policy"], "Indexing policy changed")
    require(old["activation"] == new["activation"], "Caption activation changed")
    require(set(old.get("poster_description_ids",[])) <= set(new.get("poster_description_ids",[])), "Lost poster description lineage")
    require(old.get("poster_description_activation") == new.get("poster_description_activation"), "Poster description activation changed")
    if UPGRADE:
        require(old["posters"] is not None and new["posters"] is not None, "Poster lineage schema missing")
        require(set(old["poster_ids"]) <= set(new["poster_ids"]), "Lost poster lineage")
        require(old["poster_activation"] == new["poster_activation"], "Poster activation changed")
    else:
        require(new["posters"] == 0 and new["poster_activation"] is None, "Unexpected poster publication before activation")
    require(bridge("""import os,sqlite3,json,sys
d=sqlite3.connect('file:'+os.environ['INVENTORY_DB']+'?mode=ro',uri=True)
print(json.dumps(all(d.execute('SELECT 1 FROM media_analysis WHERE key=?',(k,)).fetchone() for k in json.load(sys.stdin))))""",old["jobs"]), "Lost outstanding job identity")

def preflight():
    before=inspect()
    require(before["Image"] in (BASE,IMAGE), "Unexpected current bridge image; reassess")
    require(before["State"]["Health"]["Status"]=="healthy", "Bridge not healthy")
    require(run([DOCKER,"image","inspect","--format","{{.Id}}",TAG]).strip()==IMAGE, "Verified candidate absent or tag changed")
    paths=before["Config"]["Labels"]["com.docker.compose.project.config_files"].split(",")
    require(Path(paths[-1]).resolve()==OVERRIDE.resolve(), "Unexpected effective compose override")
    compose=[COMPOSE,"-p","blackbox-companion",*sum((["-f",x] for x in paths),[])]
    config=json.loads(run(compose+["config","--format","json"]))
    require(run([DOCKER,"image","inspect","--format","{{.Id}}",config["services"]["blackbox-bridge"]["image"]]).strip()==before["Image"],"Effective compose image differs from running image")
    require(api("/api/media/index/performance").get("maintenance") is False,"Maintenance already active")
    data=snapshot()
    require(data["independent"]==[0,0,0],"Independent playback/inspection/render work active")
    policy=json.loads(data["policy"])
    require(policy.get("enabled") and policy.get("prepared_media") and policy.get("mode")=="perception","Existing prepared perception policy not enabled")
    print(json.dumps({"source":SOURCE,"running":before["Image"],"candidate":IMAGE,
                      "vectors":len(data["vectors"]),"caption_lineage":len(data["captions"]),
                      "outstanding_jobs":len(data["jobs"]),"poster_rows":data["posters"],
                      "poster_enabled":data["poster_activation"] is not None,
                      "poster_description_rows":len(data["poster_description_ids"]),
                      "poster_description_enabled":data["poster_description_activation"] is not None}),flush=True)
    return before,compose,config,data

def deploy(before,compose,config, *, enable_render=False):
    require(before["Image"]==BASE,"Bridge is already on candidate")
    prior=OVERRIDE.read_bytes()
    require(not BACKUP.exists() or BACKUP.read_bytes()==prior,"Rollback copy differs")
    if not BACKUP.exists():atomic(BACKUP,prior)
    candidate=render_override(prior) if enable_render else replace_image(prior)
    other=others()
    paused=changed=attempted=success=False
    try:
        paused=True
        drain(240)
        retained=snapshot()
        require(retained["independent"]==[0,0,0],"Independent work appeared")
        if UPGRADE:
            require(retained["posters"] is not None,"Prior bridge lacks poster lineage")
        else:
            require(retained["poster_activation"] is None and not retained["posters"],"Poster evidence already exists")
        if enable_render:
            # The operator has explicitly authorized this cutover. Prepare
            # tmpfs directories as container uid 10001, not on persistent volumes.
            validate_render_paths(create=True)
        changed=True
        atomic(OVERRIDE,candidate)
        updated=json.loads(run(compose+["config","--format","json"]))
        if enable_render:
            verify_render_configuration(config,updated)
        else:
            require(updated["services"]["blackbox-bridge"]["image"]==TAG,"Candidate image mismatch")
            updated["services"]["blackbox-bridge"]["image"]=config["services"]["blackbox-bridge"]["image"]
            require(updated==config,"Unexpected compose changes")
        attempted=True
        subprocess.run(compose+["up","-d","--no-deps","--no-build","--pull","never","blackbox-bridge"],cwd=ROOT,check=True,timeout=120)
        wait_ready()
        after=inspect()
        require(after["Image"]==IMAGE and others()==other,"Runtime isolation check failed")
        if enable_render:
            verify_render_runtime(before,after)
            validate_render_paths()
        else:
            require(env(after)==env(before) and mounts(after)==mounts(before),
                    "Unexpected runtime environment or mount changes")
        current=snapshot()
        check_retention(retained,current)
        require("cuts" in api("/api/media/cuts/feed?profile=blackbox_stock"),"Creative Feed unavailable")
        atomic(RECEIPT,json.dumps({"source":SOURCE,"image":IMAGE,"state":"verified",
            "vectors_retained":len(retained["vectors"]), "render_roots_enabled":enable_render,
            "created":time.time()}).encode())
        success=True
        print("Bridge release verified; existing poster activation preserved" if UPGRADE else "Bridge release verified; poster activation is still disabled",flush=True)
    finally:
        try:
            if not success:
                if changed:atomic(OVERRIDE,prior)
                if attempted:
                    subprocess.run(compose+["up","-d","--no-deps","--no-build","--pull","never","blackbox-bridge"],cwd=ROOT,check=True,timeout=120)
                    wait_ready()
                    restored=inspect()
                    require(restored["Image"]==BASE and env(restored)==env(before)
                            and mounts(restored)==mounts(before) and others()==other,
                            "Prior bridge rollback isolation unverified")
                print("Prior override retained/restored",flush=True)
        finally:
            if paused:resume()

def activate():
    require(inspect()["Image"]==IMAGE,"Poster-aware bridge not running")
    receipt=json.loads(RECEIPT.read_text())
    require(receipt.get("image")==IMAGE and receipt.get("source")==SOURCE and receipt.get("state")=="verified","Verified local commissioning receipt required")
    require(api("/api/media/index/performance").get("maintenance") is False,"Maintenance active")
    digest=bridge("import json;from prepared_poster_worker import SPACE_DIGEST;print(json.dumps(SPACE_DIGEST))")
    result=api("/api/media/index/prepared-posters/activation?enabled=true&space_digest="+digest,True)
    require(result=={"enabled":True,"space_digest":digest},"Poster activation unverified")
    print("Poster lane enabled. Verify actual publication with --check; do not roll back to a poster-unaware image.",flush=True)

def configure_upgrade(revision,image,from_revision=None,from_image=None):
    """Explicitly upgrade only from the known, already poster-aware release."""
    global SOURCE,BASE,IMAGE,TAG,RECEIPT,BACKUP,UPGRADE
    require(re.fullmatch(r"[0-9a-f]{40}",revision) and re.fullmatch(r"sha256:[0-9a-f]{64}",image),"Full source revision and image digest required")
    prior_source,prior_image,prior_receipt=SOURCE,IMAGE,RECEIPT
    if from_revision is not None or from_image is not None:
        require(isinstance(from_revision,str) and re.fullmatch(r"[0-9a-f]{40}",from_revision)
                and isinstance(from_image,str) and re.fullmatch(r"sha256:[0-9a-f]{64}",from_image),
                "Full predecessor revision and image digest required")
        prior_source,prior_image=from_revision,from_image
        prior_receipt=OVERRIDE.with_name("poster-scheduler-"+from_revision[:7]+"-receipt.json")
    receipt=json.loads(prior_receipt.read_text())
    require(receipt.get("source")==prior_source and receipt.get("image")==prior_image and receipt.get("state")=="verified","Prior poster-aware commissioning receipt required")
    require(image!=prior_image,"Upgrade must be a distinct image")
    BASE=prior_image;IMAGE=image;SOURCE=revision;TAG="blackbox-companion-bridge-candidate:poster-scheduler-"+revision[:7]
    RECEIPT=OVERRIDE.with_name("poster-scheduler-"+revision[:7]+"-receipt.json")
    BACKUP=OVERRIDE.with_name("prior-poster-scheduler-"+revision[:7]+".yaml")
    UPGRADE=True

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check",action="store_true",help="Read-only preflight (default)")
    parser.add_argument("--apply",action="store_true",help="Locally authorize guarded bridge release")
    parser.add_argument("--enable-render-roots",action="store_true",
                        help="Explicitly commission two private render roots during --apply")
    parser.add_argument("--activate",action="store_true",help="Locally authorize poster inference after verified release")
    parser.add_argument("--upgrade-revision",help="Verified scheduler source commit")
    parser.add_argument("--upgrade-image",help="Verified immutable scheduler image ID")
    parser.add_argument("--from-revision",help="Previously commissioned scheduler source commit")
    parser.add_argument("--from-image",help="Previously commissioned scheduler image ID")
    args=parser.parse_args()
    if (args.from_revision or args.from_image) and not (args.upgrade_revision and args.upgrade_image and args.from_revision and args.from_image):
        parser.error("Predecessor identities require both upgrade identities")
    if args.upgrade_revision or args.upgrade_image:
        if not (args.upgrade_revision and args.upgrade_image) or args.activate:
            parser.error("Upgrade requires both identities and preserves existing activation")
        configure_upgrade(args.upgrade_revision,args.upgrade_image,args.from_revision,args.from_image)
    if args.check and (args.apply or args.activate):parser.error("--check is read-only")
    if args.enable_render_roots and not args.apply:
        parser.error("--enable-render-roots requires operator-authorized --apply")
    if args.enable_render_roots and args.activate:
        parser.error("Separate poster activation from render-root commissioning")
    if not (args.apply or args.activate):
        preflight()
        return
    # Explicit local operator invocation; not an automatic updater.
    with (ROOT/".runtime/creative-channel-cutover.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        before,compose,config,_=preflight()
        if args.apply and before["Image"]==BASE:
            deploy(before,compose,config,enable_render=args.enable_render_roots)
        if args.activate:activate()

if __name__=="__main__":
    main()

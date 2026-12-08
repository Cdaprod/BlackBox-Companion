"""Bounded macOS LaunchAgent registration transitions.

Do not bootstrap a service before its previous registration and process have
exited. Retry the observed transient launchd error only when absence is proven.
"""
import os
import re
import subprocess
import time


def _invoke(*args):
    return subprocess.run(["/bin/launchctl", *args], capture_output=True,
                          text=True, timeout=30)


def _status(domain, label, invoke):
    result = invoke("print", domain + "/" + label)
    if result.returncode == 0:
        match = re.search(r"(?m)^\s*pid = (\d+)\s*$", result.stdout)
        return True, int(match.group(1)) if match else None
    if result.returncode == 113 and "Could not find service" in result.stderr and label in result.stderr:
        return False, None
    raise RuntimeError("LaunchAgent registration state unavailable")


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def unload(domain, label, *, invoke=_invoke, alive=_alive, sleep=time.sleep, clock=time.monotonic):
    loaded, pid = _status(domain, label, invoke)
    if loaded:
        result = invoke("bootout", domain + "/" + label)
        if result.returncode != 0 and _status(domain, label, invoke)[0]:
            raise RuntimeError("LaunchAgent bootout failed")
    deadline = clock() + 45
    while clock() < deadline:
        registered, _ = _status(domain, label, invoke)
        if not registered and (pid is None or not alive(pid)):
            return
        sleep(1)
    raise RuntimeError("Previous LaunchAgent registration or process did not exit")


def bootstrap(domain, label, plist, *, invoke=_invoke, sleep=time.sleep):
    for attempt in range(4):
        if _status(domain, label, invoke)[0]:
            raise RuntimeError("Refusing bootstrap over an existing registration")
        result = invoke("bootstrap", domain, str(plist))
        loaded, _ = _status(domain, label, invoke)
        if result.returncode == 0 and loaded:
            return
        if loaded:
            raise RuntimeError("Bootstrap returned ambiguous registration state")
        # Code 5 is generic: only retry boundedly after proven absence.
        if result.returncode != 5 or attempt == 3:
            raise RuntimeError(f"LaunchAgent bootstrap failed ({result.returncode})")
        print("LaunchAgent bootstrap transient error 5; retrying absent label", flush=True)
        sleep(2 ** (attempt + 1))

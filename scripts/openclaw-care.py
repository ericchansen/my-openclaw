#!/usr/bin/python3 -I
"""Local observations and bounded recovery; never execute instructions from a job."""

import contextlib
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time


ROOT = Path("/var/lib/openclaw-care")
STATE = ROOT / "health.json"
CLEAN = ROOT / "cleanup.json"
ACTIVE = Path("/etc/openclaw/watchdog.enabled")
LOCK = Path("/etc/openclaw/maintenance.lock")
UNIT = "openclaw-gateway.service"
NIGHT = "Ralph housekeeping"
REPAIR = "Ralph repair"


def read(path):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return {}


def save(path, data):
    tmp = path.with_suffix(".new")
    tmp.write_text(json.dumps(data, separators=(",", ":")) + "\n")
    tmp.replace(path)


def run(*argv, timeout=15):
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=True).stdout


@contextlib.contextmanager
def exclusive():
    with LOCK.open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def usage():
    info = os.statvfs("/")
    used = info.f_blocks - info.f_bfree
    total = used + info.f_bavail
    return (100 * used + total - 1) // total


def obsolete_images():
    # Only IDs captured before our own rebuild, never all dangling images.
    recorded = set()
    for line in (ROOT / "previous-images").read_text().splitlines():
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", line):
            raise ValueError("Invalid sandbox image receipt")
        recorded.add(line)
    if not recorded:
        return []
    current = set(run("docker", "image", "ls", "-aq", "--no-trunc").split())
    eligible = []
    for image in sorted(recorded & current):
        meta = json.loads(run("docker", "image", "inspect", image))[0]
        if meta.get("RepoTags") or meta.get("RepoDigests"):
            continue
        if not run("docker", "ps", "-aq", "--filter", f"ancestor={image}").strip():
            eligible.append(image)
    return eligible


def completed_stages(now, staging=Path("/var/lib/openclaw-staging")):
    if not staging.exists():
        return
    for folder in staging.glob("apply-*"):
        if not re.fullmatch(r"apply-[a-z0-9_]+", folder.name) or folder.is_symlink():
            continue
        marker = folder / ".completed"
        if (folder.is_dir() and folder.stat().st_uid == 0 and marker.is_file()
                and not marker.is_symlink() and marker.stat().st_uid == 0
                and now - marker.stat().st_mtime > 86400):
            yield folder


def cleanup(now, apply):
    before = shutil.disk_usage("/").free
    stages = list(completed_stages(now))
    images = obsolete_images() if (ROOT / "previous-images").exists() else []
    if apply:
        for folder in stages:
            shutil.rmtree(folder)
        for image in images:
            run("docker", "image", "rm", "--no-prune", image, timeout=45)
        if (ROOT / "previous-images").exists():
            remaining = set(run("docker", "image", "ls", "-aq", "--no-trunc").split())
            receipt = ROOT / "previous-images"
            receipt.write_text("".join(f"{i}\n" for i in sorted(set(receipt.read_text().splitlines()) & remaining)))
    result = dict(at=now, stages=len(stages), images=len(images), applied=apply,
                  freedBytes=max(0, shutil.disk_usage("/").free - before), disk=usage())
    if apply:
        last = read(CLEAN)
        last.pop("previous", None)
        save(CLEAN, {**result, "previous": last})
    return result


def endpoint(name):
    try:
        return int(run("curl", "-sS", "--max-time", "10", "-o", "/dev/null", "-w",
                       "%{http_code}", "http://127.0.0.1:18789/" + name))
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return 0


def process():
    props = dict(line.split("=", 1) for line in run(
        "systemctl", "show", UNIT, "-p", "ActiveState", "-p", "MainPID",
        "-p", "InvocationID").splitlines())
    if props["ActiveState"] == "active" and int(props["MainPID"]) > 0:
        return props["InvocationID"]
    return ""


def pressured():
    for resource in ("cpu", "io"):
        path = Path("/proc/pressure") / resource
        if path.exists():
            first = path.read_text().splitlines()[0]
            if float(dict(x.split("=") for x in first.split()[1:])["avg60"]) >= 20:
                return True
    return os.getloadavg()[0] >= (os.cpu_count() or 1)


def runtime(*args, timeout=40):
    return run("runuser", "-u", os.environ["OPENCLAW_RUNTIME_USER"], "--",
               "env", "HOME=" + os.environ["OPENCLAW_RUNTIME_HOME"], *args, timeout=timeout)


def scheduler(state, now):
    if now - state.get("checked", 0) < 900:
        return
    state["checked"] = now
    try:
        jobs = json.loads(runtime("/usr/local/libexec/openclaw", "automations",
                                  "list", "--all", "--timeout", "60000", "--json", timeout=75))["jobs"]
    except (subprocess.SubprocessError, ValueError, KeyError):
        state["schedulerErrors"] = state.get("schedulerErrors", 0) + 1
        return
    state["schedulerErrors"] = 0
    active = [job for job in jobs if job.get("enabled")]
    state["missingJobs"] = not {NIGHT, REPAIR} <= {j["name"] for j in active}
    state["jobFailure"] = any(j.get("state", {}).get("consecutiveErrors", 0) >= 2
                              for j in active if j["name"] != REPAIR)
    # Never count an idle-only maintenance turn as blocked user work.
    overdue = [j["state"]["nextRunAtMs"] for j in active
               if j["name"] == REPAIR and j.get("state", {}).get("nextRunAtMs")
               and not j["state"].get("runningAtMs")
               and j["state"]["nextRunAtMs"] < (now - 900) * 1000]
    state["overdue"] = bool(overdue) or any(
        (j["state"].get("runningAtMs") or now * 1000) < (now - 900) * 1000
        for j in active if j["name"] in (NIGHT, REPAIR)
    )
    for job in active:
        if job["name"] == REPAIR:
            last = job["state"].get("lastTriggerEvalAtMs") or job["createdAtMs"]
            if last < (now - 2100) * 1000:
                state["overdue"] = True
    state["repairFailures"] = max((j["state"].get("consecutiveErrors", 0)
                                   for j in active if j["name"] == REPAIR), default=0)


def canary():
    try:
        result = runtime("/usr/local/libexec/openclaw-availability-check", "--force",
                         "--maintenance-lock", str(LOCK), timeout=110)
        return "ok" if json.loads(result)["ok"] else "unknown"
    except subprocess.CalledProcessError as error:
        # Command errors include missing credentials, images and provider outages.
        try:
            return "timeout" if json.loads(error.stdout)["reason"] == "timeout" else "unknown"
        except (ValueError, KeyError):
            return "unknown"
    except (subprocess.TimeoutExpired, ValueError, KeyError):
        return "unknown"


def rpc_status():
    try:
        info = json.loads(runtime("/usr/local/libexec/openclaw", "gateway", "call",
                                  "health", "--json", "--timeout", "10000", timeout=30))
        return "ok" if info.get("ok") is True else "unknown"
    except subprocess.TimeoutExpired:
        return "timeout"
    except subprocess.CalledProcessError as error:
        if re.search(r"gateway timeout|rpc timed out", error.stderr + error.stdout, re.I):
            return "timeout"
        return "unknown"
    except ValueError:
        return "unknown"


def hang(state, now, instance, live, busy):
    if instance != state.get("instance"):
        state.update(instance=instance, started=False, missedSince=None, slow=False,
                     stalled=0, healthy=0, overdue=False, checked=0, confirmed=False)
    if not instance or live:
        state.update(missedSince=None, slow=False)
        return False
    if not state["started"]:
        return False
    if state["missedSince"] is None:
        state["missedSince"] = now
    state["slow"] |= busy
    return now - state["missedSince"] >= (1200 if state["slow"] else 600)


def restart(state, now, instance, cause):
    recent = [t for t in state.get("restarts", []) if now - t < 86400]
    if state.get("latched") or len(recent) >= 3:
        state["unresolved"] = "restart_limit"
        return
    with exclusive():
        if not ACTIVE.exists() or process() != instance or not instance:
            return
        if cause == "hang" and endpoint("health") != 0:
            return
        if cause == "stall" and rpc_status() != "timeout":
            return
        state.update(restarts=recent + [now], latched=True, incident=now, cause=cause,
                     healthy=0, stalled=0, confirmed=False, unresolved="restart_pending")
        save(STATE, state)
        run("systemctl", "try-restart", UNIT, timeout=60)


def watch(now):
    state = read(STATE)
    with exclusive():
        instance = process()
        disk = usage()
        if disk >= 85 and ACTIVE.exists() and not state.get("critical"):
            cleanup(now, True)
            disk = usage()
        if now - state.get("at", now) > 360:
            state.update(missedSince=None, slow=False, stalled=0, healthy=0)
        state.setdefault("installed", now)
        state.update(at=now, disk=disk, critical=disk >= 85, unresolved=None)
    start = time.monotonic()
    live = endpoint("health") if instance else 0
    state["slowChecks"] = state.get("slowChecks", 0) + 1 if time.monotonic() - start >= 2 else 0
    busy = pressured()
    frozen = hang(state, now, instance, live, busy)
    state["pressure"] = state.get("pressure", 0) + 1 if busy else 0
    ready = live == 200 and endpoint("readyz") == 200
    state["ready"] = ready
    if ready or (live == 200 and endpoint("startupz") == 200):
        state["started"] = True
    if ready and ACTIVE.exists():
        scheduler(state, now)
    if (ROOT / "release-attempt").exists() and now - (ROOT / "release-attempt").stat().st_mtime > 7200:
        state["unresolved"] = "release_failed"
    elif state.get("critical"):
        state["unresolved"] = "disk"
    elif state.get("schedulerErrors", 0) >= 2 or state.get("missingJobs"):
        state["unresolved"] = "scheduler"
    elif state.get("repairFailures", 0) >= 2:
        state["unresolved"] = "repair_failed"
    elif ACTIVE.exists() and now - read(CLEAN).get("at", state["installed"]) > 48 * 3600:
        state["unresolved"] = "housekeeping_overdue"
    if state.get("jobFailure") or disk >= 75 or (busy and state["slowChecks"] >= 2):
        state.setdefault("faultSince", now)
        if now - state["faultSince"] > 3600 and not state["unresolved"]:
            state["unresolved"] = "maintenance_needed"
    else:
        state.pop("faultSince", None)
    if not ready:
        state["healthy"] = 0
        state.setdefault("notReadySince", now)
        if now - state["notReadySince"] >= 1200:
            state["unresolved"] = "not_ready"
    else:
        state.pop("notReadySince", None)
    if state.get("latched") and ACTIVE.exists():
        if ready and not state.get("overdue") and not state.get("schedulerErrors") and not state.get("missingJobs"):
            state["healthy"] += 1
            if state["healthy"] >= 2 and not state.get("confirmed"):
                state["confirmed"] = True
                if rpc_status() == "ok" and canary() == "ok":
                    state.update(latched=False, recovered=state["incident"])
                else:
                    state["unresolved"] = "recovery_check"
        if state.get("latched") and (state.get("confirmed") or now - state["incident"] >= 1200):
            state["unresolved"] = "recovery_failed"
    elif ACTIVE.exists():
        if frozen:
            restart(state, now, instance, "hang")
        elif ready and (state.get("overdue") or state.get("schedulerErrors", 0) >= 2):
            if state.get("attempts", 0) >= 2:
                state["unresolved"] = "overdue_work"
                save(STATE, state)
                return
            state["attempts"] = state.get("attempts", 0) + 1
            outcome = canary()
            state["stalled"] = state["stalled"] + 1 if outcome == "timeout" else 0
            if state["stalled"] >= 2 and rpc_status() == "timeout":
                restart(state, now, instance, "stall")
            elif outcome != "timeout" or state["stalled"] >= 2:
                state["unresolved"] = "overdue_work"
        elif ready:
            state.update(stalled=0, attempts=0)
    save(STATE, state)


def main(command):
    now = int(time.time())
    if command == "status":
        print(json.dumps({"health": read(STATE), "cleanup": read(CLEAN)}))
    elif command == "watch":
        watch(now)
    elif command in ("preview", "clean"):
        with exclusive():
            print(json.dumps(cleanup(now, command == "clean")))
    else:
        raise SystemExit("Expected status, watch, preview or clean")


if __name__ == "__main__":
    try:
        main(sys.argv[1])
    except BlockingIOError:
        print("Maintenance already running", file=sys.stderr)
        sys.exit(75)

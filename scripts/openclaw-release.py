#!/usr/bin/python3 -I
"""Pull a newer, owner-merged release from this public repository, never a PR head."""

import base64
import datetime as dt
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request


API = "https://api.github.com/repos/ericchansen/my-openclaw/"
STATE = Path("/var/lib/openclaw-care")
STAGING = Path("/var/lib/openclaw-staging")
LAST = STATE / "release-attempt"


def github(path):
    with urllib.request.urlopen(API + path, timeout=25) as response:
        return json.load(response)


def content(path, sha):
    entry = github(f"contents/{path}?ref={sha}")
    data = base64.b64decode(entry["content"])
    blob = f"blob {len(data)}\0".encode() + data
    if entry["type"] != "file" or hashlib.sha1(blob, usedforsecurity=False).hexdigest() != entry["sha"]:
        raise ValueError("Git blob identity mismatch")
    return data


def approved(sha):
    prs = github(f"commits/{sha}/pulls")
    for item in prs:
        if item.get("merge_commit_sha") != sha or item["base"]["ref"] != "master":
            continue
        pr = github(f"pulls/{int(item['number'])}")
        if (pr["merged"] and pr["merge_commit_sha"] == sha
                and pr["merged_by"]["login"].lower() == "ericchansen"):
            break
    else:
        return False
    runs = github(f"actions/workflows/validate.yml/runs?event=push&branch=master&head_sha={sha}")
    latest = max(runs["workflow_runs"], key=lambda r: r["id"], default=None)
    return bool(latest and latest["head_sha"] == sha and latest["conclusion"] == "success")


def version(value):
    if not re.fullmatch(r"\d+\.\d+\.\d+", value):
        raise ValueError("Expected an exact stable pin")
    return tuple(map(int, value.split(".")))


def args(manifest, snapshot):
    node = manifest["node"]
    otel = manifest["otelCollectorContrib"]
    source = manifest["upstream"]
    packages = manifest["packages"]
    flags = {
        "user": os.environ["OPENCLAW_RUNTIME_USER"],
        "key-vault": os.environ["OPENCLAW_KEY_VAULT"],
        "resource-group": os.environ["OPENCLAW_AZURE_RESOURCE_GROUP"],
        "vm-name": os.environ["OPENCLAW_AZURE_VM_NAME"],
        "snapshot-evidence": snapshot,
        "node-version": node["version"], "node-sha256": node["linuxArm64Sha256"],
        "otel-version": otel["version"], "otel-url": otel["linuxArm64Url"],
        "otel-sha256": otel["linuxArm64Sha256"],
        "sandbox-source-commit": source["commit"], "sandbox-archive-url": source["archiveUrl"],
        "sandbox-archive-sha256": source["archiveSha256"],
        "sandbox-browser-contract": manifest["sandbox"]["browserContract"],
    }
    for name, pin in [("openclaw", manifest["openclaw"]),
                      ("diagnostics-otel", packages["@openclaw/diagnostics-otel"]),
                      ("copilot", packages["@github/copilot"]),
                      ("mcp-ebird", packages["@pondlog/mcp-ebird"]),
                      ("mcp-pondlog", packages["@pondlog/mcp-pondlog"])]:
        flags[name + "-version"] = pin["version"]
        flags[name + "-integrity"] = pin["npmIntegrity"]
    return [part for name, value in flags.items() for part in ("--" + name, value)]


def run(*cmd):
    return subprocess.check_output(cmd, text=True, timeout=120).strip()


def snapshot_id():
    started = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    subprocess.run(["systemctl", "start", "openclaw-vm-snapshot.service"], check=True)
    group = os.environ["OPENCLAW_AZURE_RESOURCE_GROUP"]
    vm = os.environ["OPENCLAW_AZURE_VM_NAME"]
    run("az", "login", "--identity", "-o", "none")
    disk = run("az", "vm", "show", "-g", group, "-n", vm,
               "--query", "storageProfile.osDisk.managedDisk.id", "-o", "tsv")
    snapshots = json.loads(run("az", "snapshot", "list", "-g", group, "-o", "json"))
    owned = [s for s in snapshots if s["provisioningState"] == "Succeeded" and s["incremental"]
             and re.fullmatch(r"openclaw-auto-daily-\d{8}T\d{6}Z", s["name"])
             and dt.datetime.fromisoformat(s["timeCreated"]) >= started
             and disk and s["creationData"]["sourceResourceId"].lower() == disk.lower()
             and (s.get("tags") or {}).get("createdBy") == "openclaw-vm-snapshot"
             and s["tags"].get("purpose") == "openclaw-automated-backup" and s["tags"].get("retention") == "3"]
    if not owned:
        raise RuntimeError("A fresh snapshot of the current OS disk was not confirmed")
    return max(owned, key=lambda s: s["timeCreated"])["id"]


def release(apply):
    sha = github("commits/master")["sha"]
    if not re.fullmatch("[a-f0-9]{40}", sha):
        raise ValueError("Invalid default branch commit")
    pins = json.loads(content("config/runtime-versions.json", sha))
    target = pins["openclaw"]["version"]
    current = run("runuser", "-u", os.environ["OPENCLAW_RUNTIME_USER"], "--",
                  "/usr/local/libexec/openclaw", "--version").split()[1]
    if LAST.exists():
        raise RuntimeError("Release already attempted; inspect before retrying")
    if version(target) <= version(current):
        print("No newer runtime pin.")
        return
    if run("node", "--version") != "v" + pins["node"]["version"]:
        raise RuntimeError("Node change requires supervised maintenance")
    if not approved(sha):
        raise RuntimeError("Awaiting owner merge and successful validation of the exact commit")
    if not apply:
        print("Eligible release:", target, sha)
        return
    if not (Path("/etc/openclaw/release.enabled").is_file() and os.geteuid() == 0):
        raise RuntimeError("Supervised rollout required before unattended release")
    if shutil.disk_usage("/").free < 12 * 1024**3:
        raise RuntimeError("Insufficient scratch space for updates")
    bundle = base64.b64decode(content("infra/runtime-assets.tar.xz.b64", sha).strip(), validate=True)
    STAGING.mkdir(mode=0o755, exist_ok=True)
    if STAGING.is_symlink() or STAGING.stat().st_uid or STAGING.stat().st_mode & 0o022:
        raise RuntimeError("Unsafe staging directory")
    with tempfile.TemporaryDirectory(prefix="apply-", dir=STAGING) as tmp:
        with tarfile.open(fileobj=io.BytesIO(bundle), mode="r:xz") as archive:
            for member in archive:
                if not member.isfile() or not re.fullmatch(r"[A-Za-z0-9][\w.-]*", member.name) or member.size > 1048576:
                    raise RuntimeError("Unexpected deployment asset")
                with (Path(tmp) / member.name).open("xb") as out:
                    shutil.copyfileobj(archive.extractfile(member), out)
        snapshot = snapshot_id()
        if github("commits/master")["sha"] != sha:
            raise RuntimeError("Release changed during staging")
        command = ["bash", f"{tmp}/install-openclaw-runtime.sh", "--asset-dir", tmp, *args(pins, snapshot)]
        LAST.write_text(target)
        subprocess.run(command, check=True)
        subprocess.run(["runuser", "-u", os.environ["OPENCLAW_RUNTIME_USER"], "--",
                        "/usr/local/libexec/openclaw-availability-check", "--force",
                        "--maintenance-lock", "/etc/openclaw/maintenance.lock"], check=True)
        LAST.unlink()
        print("Installed and checked", target)


if __name__ == "__main__":
    if sys.argv[1:] not in (["--check"], ["--apply"]):
        raise SystemExit("Expected --check or --apply")
    release(sys.argv[1] == "--apply")

#!/usr/bin/python3 -I
"""Reconcile Ralph's two private jobs through the authenticated local CLI."""

import json
import os
from pathlib import Path
import subprocess
import tempfile


COMMON = (
    "Run /usr/local/sbin/openclaw-care status. Compare current and previous results. "
    "Use sudo -n /usr/local/sbin/openclaw-care preview, then sudo -n systemctl start "
    "openclaw-cleanup.service for eligible housekeeping. Verify the new cleanup timestamp "
    "and measured bytes freed. Check job failures, queue progress, channel health and Google "
    "access without sending messages. Investigate recurring waste at its source. "
    "Fix only verified maintenance overlap, safe retries or cleanup. Preserve user jobs, "
    "deliveries, chats, credentials, protected backups and unrelated workloads. Never "
    "restart the Gateway, install updates or send messages here. Recheck the failing "
    "operation and record a short outcome without personal data. If blocked, give the "
    "specific cause in the job result. No external delivery."
)
JOBS = {
    "Ralph housekeeping": (
        ["--cron", "17 4 * * *", "--tz", "America/Chicago", "--idle-only"],
        "Perform nightly housekeeping, even if no cleanup candidates remain. " + COMMON +
        " Check stable release hints. Propose compatible exact pins in a PR, never merge. "
        "If /etc/openclaw/release.enabled exists, finish by queuing "
        "sudo -n systemctl start --no-block openclaw-release.service. Never install in this turn.",
    ),
    "Ralph repair": (
        ["--every", "15m", "--trigger-script", "/etc/openclaw/openclaw-repair.js"],
        "Confirm the reported incident is still active before acting. After a recovery, "
        "check the preceding pressure and prevent a repeat. Do not replay side effects. " + COMMON,
    ),
}


def cli(*args):
    output = subprocess.run(
        ["/usr/local/libexec/openclaw", "automations", *args, "--timeout", "60000", "--json"],
        capture_output=True, check=True, timeout=75,
    )
    return json.loads(output.stdout)


def register(path):
    ids = json.loads(path.read_text()) if path.exists() else {}
    jobs = cli("list", "--all")["jobs"]
    for name, (schedule, message) in JOBS.items():
        matches = [j for j in jobs if j["name"] == name or j["id"] == ids.get(name)]
        if matches and (len(matches) != 1 or matches[0]["id"] != ids.get(name)):
            raise RuntimeError(f"Unmanaged job name conflict: {name}")
        action = ["edit", matches[0]["id"]] if matches else ["add"]
        job = cli(*action, "--name", name, "--agent", "main", "--session", "isolated",
                  "--no-deliver", "--timeout-seconds", "300", "--thinking", "low",
                  *schedule, "--message", message)
        ids[name] = job["id"] if not matches else matches[0]["id"]
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as out:
            json.dump(ids, out)
        os.replace(out.name, path)
        cli("edit", ids[name], "--no-failure-alert")
    current = {job["id"]: job for job in cli("list", "--all")["jobs"]}
    for name in JOBS:
        job = current[ids[name]]
        if not (job["enabled"] and job["name"] == name and job["agentId"] == "main"
                and job["sessionTarget"] == "isolated" and job["delivery"]["mode"] == "none"):
            raise RuntimeError(f"Job verification failed: {name}")
    print("Verified both private Ralph maintenance jobs.")


if __name__ == "__main__":
    if os.geteuid() == 0:
        raise SystemExit("Register jobs as the Gateway user.")
    register(Path.home() / ".openclaw" / "maintenance-job-ids.json")

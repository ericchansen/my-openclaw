#!/usr/bin/python3 -I
"""Reconcile Ralph's two private jobs through the authenticated local CLI."""

import json
import os
from pathlib import Path
import subprocess
import tempfile


COMMON = (
    "Run /usr/local/sbin/openclaw-care status. Compare current and previous results. "
    "If under pressure, yield to chats and keep a short follow-up in job scratch. "
    "Preserve user jobs, deliveries, chats, credentials, protected backups and unrelated workloads. Never "
    "restart the Gateway, install updates or send messages here. Recheck the failing "
    "operation and record a short outcome without personal data. If blocked, give the "
    "specific cause in the job result. No external delivery."
)
JOBS = {
    "Ralph housekeeping": (
        ["--cron", "17 4 * * *", "--tz", "America/Chicago", "--idle-only"],
        COMMON + " Start with sudo -n /usr/local/sbin/openclaw-care preview and "
        "sudo -n systemctl start openclaw-cleanup.service. Verify cleanup.at advanced and "
        "record measured bytes freed. Check channel and Google access with harmless reads. "
        "Use automations scratch_get to recover your previous findings. Inspect recent job "
        "timings and outcomes locally via openclaw automations runs --all --limit 30 --json, "
        "selecting status and duration fields only. Check stalls, overlapping work, waste and Azure "
        "subscription cost drift against $150/month using aggregate data only. Mark missing "
        "measurements unknown. Choose what to investigate from the evidence. Distinguish "
        "individual failures from host health. Respect native owner repair and existing "
        "destinations. Do not replay reminders, send test messages or bypass access denials. "
        "Tune automations yourself based on evidence. Stagger flexible schedules or defer them "
        "until idle; check for starvation. Use lighter thinking for simple reminders, read-only "
        "triggers for change-only monitors and model-free command or script payloads for "
        "deterministic work. Preserve deadlines, intended results, routes and privacy. Compare "
        "duration, correctness and delivery with the prior definition; revert regressions. "
        "Check memory.status for each personal agent with its explicit agentId. Record health "
        "only; leave personal curation to the owner's private main session. Check whether "
        "earlier changes actually helped. If a durable fix is justified, check existing PRs "
        "in ericchansen/my-openclaw before proposing a focused PR with a measurable outcome. "
        "Never publish personal identifiers, job names, prompts, messages, account data or "
        "raw diagnostics. Never merge. Use automations scratch_set with expectedRevision from "
        "scratch_get for a short rolling summary of evidence, action, expected result and next "
        "check. Reconcile revision conflicts. Use record_result once: no_change for routine "
        "upkeep, progress for a pending recheck, done for verified improvement or blocked for "
        "an unresolved dependency. Include a short sanitized summary except for no_change. "
        "If /etc/openclaw/release.enabled exists, finish by queuing "
        "sudo -n systemctl start --no-block openclaw-release.service. Never install in this turn.",
    ),
    "Ralph repair": (
        ["--every", "15m", "--trigger-script", "/etc/openclaw/openclaw-repair.js"],
        "Confirm the reported incident is still active before acting. After a recovery, "
        "investigate the cause. For past contention, compare job timing with probe latency "
        "before changing anything. For disk pressure or missed housekeeping, preview with "
        "sudo -n /usr/local/sbin/openclaw-care preview and run sudo -n systemctl start "
        "openclaw-cleanup.service. Verify the result. Do not replay side effects. " + COMMON,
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
                  "--no-deliver", "--timeout-seconds", "600" if name == "Ralph housekeeping" else "300",
                  "--thinking", "low",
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

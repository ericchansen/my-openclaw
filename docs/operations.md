# Operate this installation

The Gateway runs as `/etc/systemd/system/openclaw-gateway.service`, under
`azureuser`, rather than an OpenClaw-managed user service. The repository also
installs a fifteen-minute runtime health probe, daily snapshot timer, and local
OpenTelemetry collector. Software pins are in
[runtime-versions.json](../config/runtime-versions.json).

## Diagnostics

On the VM:

```bash
curl --fail http://127.0.0.1:18789/health
systemctl status openclaw-gateway openclaw-otel-collector \
  openclaw-runtime-health-probe.timer openclaw-vm-snapshot.timer
sudo journalctl -u openclaw-gateway --since "30 minutes ago" --no-pager
```

The runtime probe measures Gateway service/HTTP health, host capacity, and disk
usage. It does not run a model or test channel delivery.

## Ralph's maintenance

New VMs default to a 128 GiB Premium SSD (P10). For an existing VM, first
verify Premium IO support and a full-month subscription projection below
$150 including the new disk and measured ingestion. Otherwise keep the
current disk. The existing-host deployment does not change storage.

For an [in-place conversion](https://learn.microsoft.com/azure/virtual-machines/disks-convert-types),
verify a fresh [snapshot](backup-restore.md#create-and-verify-a-snapshot),
drain jobs and coordinate downtime with the other workloads. Deallocate the VM,
recheck the attached OS disk ID, change only its SKU to `Premium_LRS`, and
start the VM. Verify the same disk ID and capacity, boot, containers, Gateway
readiness, tools and channels before updating the runtime. Do not resize the
filesystem. Reserve a conversion back to the previous SKU for rollback.

The installer starts `openclaw-watchdog.timer` in observation mode on first
installation. After onboarding, as the Gateway user:

```bash
openclaw config validate
openclaw channels status --probe
sudo systemctl start openclaw-watchdog.service
openclaw-care status
sudo openclaw-care preview
openclaw-care-jobs
openclaw automations list --all
```

`openclaw-care-jobs` registers or updates only the two jobs identified by
`~/.openclaw/maintenance-job-ids.json`. An existing name without its saved ID
requires inspection. Confirm both jobs are enabled, isolated and have no delivery.
Run the housekeeping job once using `openclaw automations run <id> --wait`.
Verify a new `cleanup.at` in `openclaw-care status`, not just a successful turn.
Verify the idle-only nightly schedule (04:17 Central) and the repair job's
`lastTriggerEvalAtMs`. Healthy 15-minute evaluations skip the model. The jobs
do not need an approval app or send routine messages.

Ralph checks prior results in the nightly job's private scratch, investigates
recurring problems and verifies whether earlier changes helped. He can propose
a focused PR when a durable fix is justified. Do not put account details,
chat contents or raw logs into those proposals. The owner merges changes.

Ralph can tune individual jobs without waiting for a prompt. Compare timing,
results and delivery before and after each change. Keep time-sensitive
reminders punctual and check that idle-only work is not starved.

### Memory health

Check the running Gateway as the runtime user. Repeat with `orchestrator`
and `fitness`; the Gateway needs an explicit agent when several exist.

```bash
openclaw gateway call memory.status --params '{"agentId":"main"}' --json
openclaw gateway call doctor.memory.status --params '{"agentId":"main","probe":true}' --json
```

Stored coverage and provider readiness are separate. For an incompatible
index, verify a fresh recovery snapshot and stop the Gateway and other writers
in a maintenance window. As the runtime user run `openclaw memory index --force
--agent main` for the affected agent only, then restart the Gateway and recheck
coverage and retrieval. Never delete the agent database or its sidecars.

[Dreaming retirement](https://docs.openclaw.ai/concepts/memory#existing-dreaming-data)
does not replace private curation. Keep daily sources and curated notes. Merge
the [workspace memory guidance](../workspace/AGENTS.md#memory-maintenance)
into the live private workspace; the installer does not copy it automatically.

### Repair routing

`health.jobFailure` reports repeated individual job errors separately from
Gateway health. Check the affected job's run history. [OpenClaw owner repair](https://docs.openclaw.ai/automation/cron-jobs/delivery#owner-conversation-repair)
requires an eligible owner conversation and inherited alert routing. Explicit
failure destinations bypass it. Do not redirect existing alerts to enable it.

The conditional job yields under CPU or I/O pressure. Linux records sustained
slow responses and Ralph investigates once pressure clears. `gateway.probeMs`
in the Azure health record measures successful loopback requests, not chat
latency. Timeouts report null, not a zero-duration success.

After verifying the above and the model/tool check below, enable host actions:

```bash
sudo install -o root -g root -m 0644 /dev/null /etc/openclaw/watchdog.enabled
sudo systemctl start openclaw-watchdog.service
openclaw-care status
```

Linux runs the same cleanup at 85% usage without needing Ralph. It only removes
completed, expired staging and superseded unreferenced sandbox images recorded
by the builder. Native sandbox, session, apt and log retention handle their own
data. Never delete protected recovery files by wildcard. A critical disk with
nothing eligible remains an alert, not permission to prune shared Docker data.

Only a sustained local hang (10 minutes, 20 under pressure) or overdue work
with two fresh canary timeouts and independent RPC timeout can trigger a service
restart. A busy host, a disabled channel or a provider failure is insufficient.
There is one restart per incident and at most three per rolling day. If still
unhealthy, check the existing Azure alerts and `journalctl -u openclaw-watchdog`.
Deliberate stops, failed updates and the maintenance lock suppress recovery.
To return to observation mode, remove `/etc/openclaw/watchdog.enabled` as root;
pause the two native jobs separately if needed.

Ubuntu's existing unattended-upgrades timers use `60openclaw-upgrades` for
security and stable updates, excluding pinned packages. Check
`sudo unattended-upgrade --dry-run` and `/run/reboot-required`. Required
reboots are scheduled at 09:35 host time (UTC), without logged-in users.
Keep other maintenance outside that window. After maintenance verify Telegram, any enabled
Discord accounts, Google access, scheduled jobs and the model/tool check.

For an operator-led model/tool check, the installed internal healthcheck uses
an isolated workspace and sandboxed exec, with no browser, private memory, or
message delivery:

```bash
python3 /usr/local/libexec/openclaw-availability-check \
  --status-file /var/lib/openclaw-runtime/availability.json --force \
  --maintenance-lock /etc/openclaw/maintenance.lock
```

For channel, browser, automation, and model diagnostics use the
[OpenClaw troubleshooting reference](https://docs.openclaw.ai/gateway/troubleshooting).
Verify the affected operation in its real conversation; the internal check
does not exercise personal workflows. Diagnostic output can contain private data.

Diagnostic notification recipients get probe, disk, and capacity alerts.
Escalation recipients get sustained VM-availability outage/recovery notifications.
The subscription budget has its own recipient set.

### Azure notifications

Use the subscription that hosts the VM. Verify that the global
`ag-openclaw-escalation` action group is enabled in `rg-openclaw` and the
monthly budget has the intended email contacts. Preview both rules first:

```powershell
$sub = az account show --query id -o tsv
az deployment group what-if --subscription $sub -g rg-openclaw --template-file infra/service-health.bicep
.\scripts\set-cost-anomaly.ps1 -SubscriptionId $sub -WhatIf
```

Stop if the preview changes anything other than the intended rules.

```powershell
az deployment group create --subscription $sub -g rg-openclaw --template-file infra/service-health.bicep -o none
az monitor activity-log alert show --subscription $sub -g rg-openclaw -n openclaw-service-health
.\scripts\set-cost-anomaly.ps1 -SubscriptionId $sub
```

Check that [Service Health](https://learn.microsoft.com/azure/service-health/alerts-activity-log-service-notifications-portal)
routes Central US and global incidents and maintenance to the escalation
group. The [cost anomaly](https://learn.microsoft.com/azure/cost-management-billing/understand/analyze-unexpected-charges#create-an-anomaly-alert)
script verifies the daily subscription rule against enabled budget contacts.
Rerun it after contact changes and within 30 days of expiry to renew for
364 days. Neither rule caps spending or proves email delivery.

## Configuration

The active file is reported by `openclaw config file`. The
[template](../config/openclaw.template.json) describes my setup, with placeholders
for private identifiers and credentials.
Use [OpenClaw's configuration tools](https://docs.openclaw.ai/cli/config) for
validated edits rather than replacing an existing file.

For repository-wide migration changes, personalize a copy of
`config/openclaw-quality.patch.json` first: it contains owner placeholders and
changes beyond any individual feature. It preserves existing agent identities,
workspace paths, and delegation target lists. Its browser and delegation-mode
`null` values remove overrides so the installed runtime supplies those defaults.

## Runtime updates

This custom system service uses [apply-runtime.ps1](../scripts/apply-runtime.ps1)
instead of OpenClaw's managed user-service update handoff.
Create and independently verify a current OS-disk
[recovery snapshot](backup-restore.md#create-and-verify-a-snapshot), then run
from PowerShell on your computer:

```powershell
.\scripts\apply-runtime.ps1 `
  -VmHost "<runtime-user>@<verified-host>" `
  -ResourceGroupName "<resource-group>" `
  -VerifiedSnapshotId "<succeeded-current-os-disk-snapshot-resource-id>" `
  -KeyVaultName "<vault-name>"
```

The updater verifies SSH identity and recovery evidence, stages root-owned
assets, and serializes maintenance through `/etc/openclaw/maintenance.lock`.
It prepares dependencies before stopping the Gateway, pauses the probe/snapshot
timers, then updates, validates, and starts the service. Before mutation a failed
attempt restores the previous service. Failures after mutation leave it stopped
for operator recovery; there is no blind package/state downgrade. When it must
use the npm fallback, it runs the installed CLI's config
migration before installing the diagnostics plugin. Workspace templates are
not applied.

For subsequent pin changes, `openclaw-release.service` checks the public
default branch from the VM. It requires a newer version, the owner's merged
PR at that commit, a successful push run of `validate.yml` on the same SHA,
compatible Node, space and a fresh verified OS snapshot. It runs outside
the Gateway. It does not follow npm `latest`.

Keep `/etc/openclaw/release.enabled` absent until a supervised upgrade and
recovery rehearsal succeed. Then install an empty root-owned marker with
that name and verify the service journal after the next eligible merge.
A failed attempt leaves `/var/lib/openclaw-care/release-attempt`; remove
that marker only after resolving the failure and checking the installed
version, model/tool access, channels and jobs. Removing `release.enabled`
disables further automatic releases.

`openclaw update cleanup --dry-run --json` distinguishes eligible from
protected recovery originals. The installer checks eligibility while the
Gateway is stopped. Do not override protection or edit update history when
an external package update lacks a native completion record.

For Entra-issued SSH certificates, generate an OpenSSH config with `az ssh config`.
Pass its `User`, `IdentityFile`, and `CertificateFile` values as `VmHost`,
`SshKeyPath`, and `SshCertificatePath`. The updater still requires a verified
host key and checks the remote VM identity before staging assets.

The ownership preflight preserves root-owned recovery artifacts under
`~/.openclaw/private/plugin-update-*`,
`~/.openclaw/private/backup-consolidation-*/rollback`, and
`~/.openclaw/maintenance-backups/*-token-rotation`. It continues to block other
state that is not owned by the runtime user. Keep recovery and credential
backups root-owned; do not change their ownership to clear an update gate.

The Gateway uses `Restart=always` with a thirty-second delay. An explicit stop
stays stopped; configuration exit status 78 prevents invalid-config restart loops.
If an update fails, inspect its recorded recovery artifacts and service journal
before starting again. Configuration, package, and disk rollback are different
[recovery layers](backup-restore.md).

## Infrastructure-only updates

Existing-host deployment updates monitoring and snapshot-role prerequisites
without replacing the VM, runtime, or networking:

```powershell
.\deploy.ps1 -SkipCustomData `
  -VerifiedSnapshotId "<succeeded-current-os-disk-snapshot-resource-id>" `
  -DiagnosticsContactEmails @("<diagnostics-contact>") `
  -EscalationContactEmails @("<escalation-contact>")
```

Both recipient arrays are desired-state inputs; `@()` explicitly declares none.
Subscription budget recipients use the separate subscription deployment path.

## Repository validation

```powershell
pwsh scripts/test-repository.ps1
```

Windows validation uses WSL for Linux checks. Exact-runtime tests use isolated
state, not the running installation. After editing the template, regenerate
the migration patch with `python scripts/sync-quality-patch.py`. After changing
bundled runtime assets, run `scripts/sync-cloud-init-assets.ps1`.

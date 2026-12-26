const result = await exec({ command: "/usr/local/sbin/openclaw-care status" });
if (result.status !== "completed" || result.exitCode !== 0) {
  throw new Error("Ralph health summary unavailable");
}
const { health, cleanup } = JSON.parse(result.aggregated);
const now = Date.now() / 1000;
if (!health.at || now - health.at > 600) throw new Error("Watchdog report is stale");
const previous = trigger.state ?? {};
// Linux handles urgent recovery. Preserve pending events until work can resume.
if (health.pressure > 0) return { fire: false, state: previous };
const faults = [];
if (health.disk >= 75) faults.push("disk");
if (health.overdue) faults.push("overdue");
if (!health.ready && health.started) faults.push("readiness");
if (health.lastContention && health.lastContention !== previous.lastContention) faults.push("past contention");
if (now - (cleanup.at || health.installed) > 36 * 3600) faults.push("missed housekeeping");
if (health.recovered && health.recovered !== previous.recovered) faults.push("post-recovery");
const attempts = {};
const pending = [];
for (const fault of faults) {
  const count = previous.attempts?.[fault] || 0;
  if (count + (health.repairFailures || 0) < 2) pending.push(fault);
  attempts[fault] = count + (pending.includes(fault) ? 1 : 0);
}
const fire = pending.length > 0;
return {
  fire,
  state: { attempts, recovered: health.recovered || 0, lastContention: health.lastContention || 0 },
  ...(fire ? { message: `Current maintenance signals: ${pending.join(", ")}.` } : {}),
};

import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location("care", ROOT / "scripts" / name)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@unittest.skipUnless(sys.platform == "linux", "Linux service")
class CareTests(unittest.TestCase):
    def setUp(self):
        self.c = load("openclaw-care.py")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.c.ROOT = self.root
        self.c.LOCK = self.root / "lock"
        self.c.ACTIVE = self.root / "enabled"
        self.c.STATE = self.root / "health.json"
        self.c.CLEAN = self.root / "cleanup.json"
        self.c.LOCK.touch()
        self.c.ACTIVE.touch()
        for name, value in (("process", "first"), ("usage", 40), ("endpoint", 200),
                            ("pressured", False), ("scheduler", None), ("canary", "ok"),
                            ("rpc_status", "ok"), ("run", "")):
            mocker = patch.object(self.c, name, return_value=value)
            mocker.start()
            self.addCleanup(mocker.stop)
        self.c.watch(1000)

    def test_hang_restarts_once_until_a_new_healthy_process_is_verified(self):
        c = self.c
        c.endpoint.return_value = 0
        for now in range(1120, 1720, 120):
            c.watch(now)
        c.run.assert_not_called()
        c.watch(1720)
        c.process.return_value = "new"
        c.watch(1840)
        c.watch(2500)
        c.run.assert_called_once_with("systemctl", "try-restart", c.UNIT, timeout=60)
        c.endpoint.return_value = 200
        c.watch(2620)
        c.watch(2740)
        c.canary.assert_called_once()
        self.assertFalse(c.read(c.STATE)["latched"])

    def test_heavy_io_extends_grace_and_transient_success_resets_it(self):
        c = self.c
        c.endpoint.return_value = 0
        c.pressured.return_value = True
        for now in range(1120, 2320, 120):
            c.watch(now)
        c.endpoint.return_value = 200
        c.watch(2320)
        c.endpoint.return_value = 0
        c.watch(2440)
        c.run.assert_not_called()

    def test_no_restart_during_update_or_after_manual_stop(self):
        c = self.c
        with c.exclusive(), self.assertRaises(BlockingIOError):
            c.watch(1120)
        c.process.return_value = ""
        for now in (1240, 2000, 3900):
            c.watch(now)
        c.run.assert_not_called()

    def test_healthy_http_needs_two_timeouts_and_local_rpc_failure(self):
        c = self.c
        c.scheduler.side_effect = lambda s, now: s.update(overdue=True)
        c.canary.return_value = "timeout"
        c.rpc_status.return_value = "timeout"
        c.watch(1120)
        c.run.assert_not_called()
        c.watch(1240)
        c.run.assert_called_once()

    def test_unknown_provider_failure_is_bounded_and_never_restarts(self):
        c = self.c
        c.scheduler.side_effect = lambda s, now: s.update(overdue=True)
        c.canary.return_value = "unknown"
        for now in (1120, 1240, 1360, 1480):
            c.watch(now)
        self.assertEqual(c.canary.call_count, 2)
        c.run.assert_not_called()
        self.assertEqual(c.read(c.STATE)["unresolved"], "overdue_work")

    def test_critical_cleanup_runs_once_while_gateway_down(self):
        c = self.c
        c.process.return_value = ""
        c.usage.return_value = 91
        with patch.object(c, "cleanup") as clean:
            c.watch(1120)
            c.watch(1240)
            clean.assert_called_once_with(1120, True)
        c.run.assert_not_called()

    def test_failed_user_job_clears_old_outage_without_masking_a_real_fault(self):
        c = self.c
        c.save(c.STATE, {**c.read(c.STATE), "jobFailure": True, "faultSince": 1,
                         "unresolved": "maintenance_needed"})
        c.watch(5000)
        state = c.read(c.STATE)
        self.assertTrue(state["jobFailure"])
        self.assertIsNone(state["unresolved"])
        c.run.assert_not_called()
        c.scheduler.side_effect = lambda s, now: s.update(missingJobs=True)
        c.watch(5120)
        self.assertEqual(c.read(c.STATE)["unresolved"], "scheduler")

    @unittest.skipUnless(hasattr(os, "geteuid") and os.geteuid() == 0, "Root-owned fixtures")
    def test_completed_only_and_second_pass_is_empty(self):
        c = self.c
        for name in ("apply-old", "apply-running", "apply-recent", "unrelated"):
            folder = self.root / name
            folder.mkdir()
            if name != "apply-running":
                marker = folder / ".completed"
                marker.touch()
                if name != "apply-recent":
                    os.utime(marker, (1, 1))
        (self.root / "apply-link").symlink_to(self.root / "unrelated")
        stages = c.completed_stages
        with patch.object(c, "completed_stages", lambda t: stages(t, self.root)):
            self.assertEqual(c.cleanup(100000, False)["stages"], 1)
            self.assertEqual(c.cleanup(100000, True)["stages"], 1)
            self.assertEqual(c.cleanup(100000, True)["stages"], 0)
        self.assertFalse((self.root / "apply-old").exists())
        for name in ("apply-running", "apply-recent", "unrelated"):
            self.assertTrue((self.root / name).is_dir())

    def test_current_and_referenced_images_are_not_removed(self):
        c = self.c
        tags = ["sha256:" + letter * 64 for letter in "abc"]
        (self.root / "previous-images").write_text("\n".join(tags))
        c.run.side_effect = ["\n".join(tags), '[{"RepoTags":["current"]}]',
                             "[{}]", "container", "[{}]", ""]
        self.assertEqual(c.obsolete_images(), [tags[-1]])


@unittest.skipUnless(shutil.which("node"), "Node is needed to exercise the condition")
class TriggerTests(unittest.TestCase):
    def test_quiet_condition_deduplication_and_recovery(self):
        script = ROOT / "config" / "openclaw-repair.js"
        result = subprocess.run(["node", "-e", """
const run = new (async()=>{}).constructor('exec','trigger',require('fs').readFileSync(process.argv[1],'utf8'));
const health={at: Date.now()/1000, disk:40, ready:true, repairFailures:0};
const exec=async()=>({status:'completed',exitCode:0,aggregated:JSON.stringify({health,cleanup:{at:health.at}})});
(async()=>{
 let state;
 for (const [disk, expected] of [[40,false],[76,true],[76,true],[76,false],[40,false],[76,true]]) {
   health.disk=disk;
   const r=await run(exec,{state});
   require('assert').strictEqual(r.fire,expected);
   state=r.state;
 }
 health.disk=40;
 health.jobFailure=true;
 require('assert').strictEqual((await run(exec,{state})).fire,false);
 health.pressure=2;
 health.lastContention=200;
 health.recovered=123;
 const deferred=await run(exec,{state});
 require('assert').strictEqual(deferred.fire,false);
 health.pressure=0;
 state=deferred.state;
 const recovery=await run(exec,{state});
 require('assert').strictEqual(recovery.fire,true);
 require('assert').strictEqual(recovery.message,'Current maintenance signals: past contention, post-recovery.');
 require('assert').strictEqual((await run(exec,{state:recovery.state})).fire,false);
 health.repairFailures=2;
 require('assert').strictEqual((await run(exec,{})).fire,false);
 health.at=0;
 await require('assert').rejects(run(exec,{}),/stale/);
})();
""", str(script)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)


class JobTests(unittest.TestCase):
    def test_reinstall_preserves_ids_and_unrelated_jobs(self):
        jobs = load("openclaw-care-jobs.py")
        current = [{"id": "keep", "name": "personal"}]

        def cli(action, *args):
            if action == "list":
                return {"jobs": current}
            if "--no-failure-alert" in args:
                return {}
            job = {"name": args[args.index("--name")+1], "agentId": "main",
                   "sessionTarget": "isolated", "delivery": {"mode": "none"}, "enabled": True}
            if action == "add":
                job["id"] = str(len(current))
                current.append(job)
            else:
                job["id"] = args[0]
            return job

        with tempfile.TemporaryDirectory() as tmp, patch.object(jobs, "cli", cli):
            path = Path(tmp) / "ids"
            jobs.register(path)
            jobs.register(path)
            self.assertEqual(len(current), 3)
            self.assertEqual(current[0], {"id": "keep", "name": "personal"})
            path.unlink()
            with self.assertRaises(RuntimeError):
                jobs.register(path)


class ReleaseTests(unittest.TestCase):
    def test_unmerged_wrong_owner_and_stale_ci_never_admit_a_release(self):
        release = load("openclaw-release.py")
        sha = "a" * 40
        prs = [{"number": 1, "merge_commit_sha": sha, "base": {"ref": "master"}}]
        pr = {"merged": True, "merge_commit_sha": sha, "merged_by": {"login": "ericchansen"}}
        run = {"id": 1, "head_sha": sha, "conclusion": "success"}
        with patch.object(release, "github", side_effect=[[]]):
            self.assertFalse(release.approved(sha))
        with patch.object(release, "github", side_effect=[prs, {**pr, "merged_by": {"login": "other"}}]):
            self.assertFalse(release.approved(sha))
        for result, ok in ((run, True), ({**run, "head_sha": "b" * 40}, False),
                           ({**run, "conclusion": "failure"}, False)):
            with patch.object(release, "github", side_effect=[prs, pr, {"workflow_runs": [result]}]):
                self.assertEqual(release.approved(sha), ok)

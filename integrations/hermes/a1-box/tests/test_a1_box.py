"""Tests for the a1-box tools with every system command faked (no A1, launchd or oMLX needed).

    python3 -m unittest discover -s integrations/hermes/a1-box/tests -v
"""
import json, sys, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import tools as T  # noqa: E402

DF = "Filesystem 1024-blocks Used Available Capacity iused ifree %iused Mounted on\n/dev/disk6s2 1953310624 1458340000 494970624 75% 1 0 100% /Volumes/A1\n"
DISKUTIL = "   File System Personality:   ExFAT\n   Volume UUID:               C70D9A27\n   Protocol:                  USB\n"
PRINT_SSH = "com.organizedai.x = {\n\tstate = running\n\tlast exit code = 0\n\targuments = {\n\t\t/Users/claw/.nvme-stash/with-disk-access\n\t\t/usr/bin/python3\n\t}\n}\n"
PRINT_DIRECT = PRINT_SSH.replace("\t\t/Users/claw/.nvme-stash/with-disk-access\n", "")


def fake(mounted=True, running=False, route="ssh", missing=()):
    calls = []

    def run(cmd, timeout=30, disk=False):
        calls.append(cmd)
        if cmd[0] == "/bin/df":
            return (0, DF, "") if mounted else (1, "", "df: /Volumes/A1: No such file or directory")
        if cmd[0] == "/usr/sbin/diskutil" and cmd[1] == "info":
            return 0, DISKUTIL, ""
        if cmd[0] == "/usr/bin/pgrep":
            if "hf download" in cmd:
                return (0, "48480 hf download mlx-community/fish-audio-drama-3-4bit --repo-type model", "") if running else (1, "", "")
            return (0, "47642\n", "") if running else (1, "", "")
        if cmd[:2] == ["/bin/launchctl", "print"]:
            if any(cmd[2].endswith(m) for m in missing):
                return 113, "", "Could not find service"
            return 0, PRINT_SSH if route == "ssh" else PRINT_DIRECT, ""
        if cmd[0] == "/usr/bin/git":
            return 0, "feat/bench-consider-api\n" if "rev-parse" in cmd else "3d7795a 2026-11-29 Headless Macs\n", ""
        return 0, "", ""
    return run, calls


class Status(unittest.TestCase):
    def test_mounted_box(self):
        run, _ = fake()
        with mock.patch.object(T, "_run", run), mock.patch.object(T, "_omlx_models", return_value={"up": True, "models": 71}):
            s = json.loads(T.a1_box_status({"log_lines": 0}))
        self.assertTrue(s["drive"]["mounted"])
        self.assertEqual(s["drive"]["free_gb"], 472.0)
        self.assertEqual(s["drive"]["filesystem"], "ExFAT")
        self.assertEqual(s["jobs"]["mount"]["route"], "ssh")
        self.assertEqual(s["omlx"]["models"], 71)
        self.assertEqual(s["advice"], [])

    def test_direct_or_missing_jobs_get_repair_advice(self):
        run, _ = fake(route="direct", missing=("omlx-a1",))
        with mock.patch.object(T, "_run", run), mock.patch.object(T, "_omlx_models", return_value={"up": True, "models": 1}):
            s = json.loads(T.a1_box_status({"log_lines": 0}))
        self.assertIn("a1_box_repair", s["advice"][0])
        self.assertFalse(s["jobs"]["omlx"]["loaded"])

    def test_unmounted(self):
        run, _ = fake(mounted=False)
        with mock.patch.object(T, "_run", run), mock.patch.object(T, "_omlx_models", return_value={"up": False, "error": "refused"}):
            s = json.loads(T.a1_box_status({}))
        self.assertFalse(s["drive"]["mounted"])


class Actions(unittest.TestCase):
    def test_scout_run_skips_without_a1(self):
        run, calls = fake(mounted=False)
        with mock.patch.object(T, "_run", run):
            self.assertEqual(json.loads(T.a1_scout_run({}))["status"], "skipped")
        self.assertFalse(any(c[:2] == ["/bin/launchctl", "kickstart"] for c in calls))

    def test_scout_run_reports_a_run_in_progress(self):
        run, calls = fake(running=True)
        with mock.patch.object(T, "_run", run):
            r = json.loads(T.a1_scout_run({}))
        self.assertEqual(r["status"], "already_running")
        self.assertEqual(r["downloading"], ["mlx-community/fish-audio-drama-3-4bit"])

    def test_scout_run_kickstarts_the_mount_job(self):
        run, calls = fake()
        with mock.patch.object(T, "_run", run), mock.patch.object(T.time, "sleep"):
            self.assertEqual(json.loads(T.a1_scout_run({}))["status"], "started")
        self.assertTrue(any(c[:2] == ["/bin/launchctl", "kickstart"] and c[2].endswith(T.JOBS["mount"]) for c in calls))

    def test_repair_needs_confirm(self):
        run, calls = fake()
        with mock.patch.object(T, "_run", run), mock.patch.object(T.subprocess, "run") as sp:
            self.assertEqual(json.loads(T.a1_box_repair({}))["status"], "dry_run")
        sp.assert_not_called()

    def test_eject_refuses_while_downloading(self):
        run, calls = fake(running=True)
        with mock.patch.object(T, "_run", run):
            r = json.loads(T.a1_eject({"confirm": True}))
        self.assertEqual(r["status"], "refused")
        self.assertFalse(any(c[:2] == ["/usr/sbin/diskutil", "eject"] for c in calls))

    def test_eject_needs_confirm_then_stops_omlx_first(self):
        run, calls = fake()
        with mock.patch.object(T, "_run", run), mock.patch.object(T.time, "sleep"):
            self.assertEqual(json.loads(T.a1_eject({}))["status"], "dry_run")
            self.assertEqual(json.loads(T.a1_eject({"confirm": True}))["status"], "ejected")
        order = [c[:2] for c in calls if c[0] in ("/bin/launchctl", "/usr/sbin/diskutil") and c[1] in ("bootout", "eject")]
        self.assertEqual(order, [["/bin/launchctl", "bootout"], ["/usr/sbin/diskutil", "eject"]])


if __name__ == "__main__":
    unittest.main()

"""Tests for install-mac.sh's LaunchAgent files and with-disk-access.sh (Macs run without a screen).

    cd ~/nvme-stash/a1-scout && python3 -m unittest tests.test_install_mac -v
The LaunchAgents start Python through SSH to the Mac itself when SCOUT_LAUNCH_VIA is ssh, so Remote Login's Full Disk
Access lets them read the A1. --render-only writes the files to a folder without touching launchd.
"""
import json, os, plistlib, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INSTALL = ROOT / "agent" / "install-mac.sh"
WRAP = ROOT / "agent" / "with-disk-access.sh"


def render(via, omlx=False):
    home = Path(tempfile.mkdtemp())
    out = home / "agents"
    env = dict(os.environ, HOME=str(home), SCOUT_LAUNCH_VIA=via)
    if omlx:
        env["SCOUT_OMLX"] = "1"
    r = subprocess.run(["sh", str(INSTALL), "--render-only", str(out)], env=env, capture_output=True, text=True)
    if r.returncode != 0:
        raise AssertionError(r.stdout + r.stderr)
    plists = {p.name: plistlib.loads(p.read_bytes()) for p in out.glob("*.plist")}
    return home, plists


@unittest.skipUnless(sys.platform == "darwin", "install-mac.sh is for macOS")
class Render(unittest.TestCase):
    def test_ssh_route_wraps_every_job(self):
        home, plists = render("ssh")
        self.assertEqual(len(plists), 3)
        for name, p in plists.items():
            args = p["ProgramArguments"]
            self.assertEqual(args[0], f"{home}/.nvme-stash/with-disk-access", name)
            self.assertTrue(args[1].endswith("python3") or "Python" in args[1], args)
            self.assertEqual(args[2], f"{ROOT}/agent/agent.py")
            self.assertTrue(p["Label"].startswith("com.organizedai.a1-scout."))

    def test_direct_route_starts_python(self):
        _, plists = render("direct")
        for p in plists.values():
            self.assertTrue(p["ProgramArguments"][0].endswith("python3"))
            self.assertEqual(p["ProgramArguments"][1], f"{ROOT}/agent/agent.py")

    def test_omlx_job_runs_while_a1_mounted(self):
        home, plists = render("ssh", omlx=True)
        p = plists["com.organizedai.omlx-a1.plist"]
        self.assertEqual(p["ProgramArguments"], [f"{home}/.nvme-stash/with-disk-access", "/bin/bash", f"{home}/.nvme-stash/omlx-a1-serve.sh"])
        self.assertEqual(p["KeepAlive"], {"PathState": {"/Volumes/A1/stash/models/mlx": True}})
        self.assertEqual(p["StandardOutPath"], f"{home}/.omlx/logs/serve-a1.log")

    def test_auto_is_refused_for_render_only(self):
        r = subprocess.run(["sh", str(INSTALL), "--render-only", tempfile.mkdtemp()],
                           env=dict(os.environ, SCOUT_LAUNCH_VIA="auto"), capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)


class Wrapper(unittest.TestCase):
    """The remote command must give the program exactly the arguments it was given, in bash and in zsh."""

    def remote_command(self, *args):
        d = Path(tempfile.mkdtemp())
        fake = d / "ssh"
        fake.write_text('#!/bin/sh\nfor a in "$@"; do last="$a"; done\nprintf %s "$last" > "$CAPTURE"\n')
        fake.chmod(0o755)
        env = dict(os.environ, WITH_DISK_ACCESS_SSH=str(fake), CAPTURE=str(d / "cmd"))
        subprocess.run(["bash", str(WRAP), *args], env=env, check=True)
        return (d / "cmd").read_text()

    def test_arguments_survive(self):
        tricky = ["plain", "two words", "quote'single", 'quote"double', "dollar $HOME", "semi;colon", "*", ""]
        cmd = self.remote_command(sys.executable, "-c", "import json,sys; print(json.dumps(sys.argv[1:]))", *tricky)
        for shell in ("bash", "zsh"):
            if not shutil.which(shell):
                continue
            out = subprocess.run([shell, "-c", cmd], capture_output=True, text=True, check=True).stdout
            self.assertEqual(json.loads(out), tricky, shell)

    def test_usage_without_program(self):
        r = subprocess.run(["bash", str(WRAP)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 64)


if __name__ == "__main__":
    unittest.main()

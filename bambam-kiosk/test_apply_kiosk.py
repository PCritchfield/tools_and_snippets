"""Tests for apply_kiosk.py. Run: python3 -m unittest -v test_apply_kiosk (needs PyYAML)."""
import configparser
import copy
import os
import subprocess
import tempfile
import unittest

import yaml

import apply_kiosk as ak

# Shape of what Raspberry Pi Imager writes. All values are fake.
IMAGER = {
    "manage_resolv_conf": False,
    "hostname": "bambam",
    "manage_etc_hosts": True,
    "packages": ["avahi-daemon"],
    "apt": {"preserve_sources_list": True,
            "conf": 'Acquire {\n  Check-Date "false";\n};\n'},
    "timezone": "America/New_York",
    "keyboard": {"model": "pc105", "layout": "us"},
    "user": {"name": "parent", "shell": "/bin/bash", "lock_passwd": False,
             "passwd": "$y$FAKEHASH", "ssh_authorized_keys": ["ssh-ed25519 AAAAFAKE test"],
             "sudo": None},
    "ssh_pwauth": False,
    "runcmd": [["systemctl", "enable", "--now", "ssh"]],
}


def ini(text):
    cp = configparser.ConfigParser(strict=False, interpolation=None)
    cp.optionxform = str
    cp.read_string(text)
    return cp


def wf(ud, path):
    for e in ud["write_files"]:
        if e["path"] == path:
            return e
    raise AssertionError(f"write_files missing {path}")


class BuildUserData(unittest.TestCase):
    def setUp(self):
        self.src = copy.deepcopy(IMAGER)
        self.ud = ak.build_user_data(self.src)

    def test_input_not_mutated(self):
        self.assertEqual(self.src, IMAGER)

    def test_imager_settings_preserved(self):
        for k in ("hostname", "timezone", "keyboard", "apt", "ssh_pwauth", "manage_etc_hosts"):
            self.assertEqual(self.ud[k], IMAGER[k], k)
        self.assertIn(["systemctl", "enable", "--now", "ssh"], self.ud["runcmd"])

    def test_admin_first_with_pi_default_groups(self):
        self.assertNotIn("user", self.ud)
        admin = self.ud["users"][0]
        for k, v in IMAGER["user"].items():
            self.assertEqual(admin[k], v, k)
        self.assertEqual(admin["groups"], ak.PI_DEFAULT_GROUPS)
        self.assertIn("sudo", admin["groups"])

    def test_kid_user_unprivileged(self):
        kid = [u for u in self.ud["users"] if u["name"] == "kid"][0]
        self.assertTrue(kid["lock_passwd"])
        self.assertEqual(kid["shell"], "/usr/sbin/nologin")
        self.assertEqual(kid["groups"], ["audio", "video"])
        self.assertNotIn("sudo", kid)

    def test_missing_imager_user_rejected(self):
        bad = copy.deepcopy(IMAGER)
        del bad["user"]
        with self.assertRaises(ValueError):
            ak.build_user_data(bad)

    def test_packages_installed_after_clock_sync_not_by_cloud_init_module(self):
        # Pi 3 has no RTC: cloud-init's packages module runs before NTP sync and
        # apt rejects "not live until" signatures. Install from runcmd instead.
        self.assertNotIn("packages", self.ud)
        self.assertNotIn("package_update", self.ud)
        rc = [" ".join(c) if isinstance(c, list) else c for c in self.ud["runcmd"]]
        sync = next(i for i, c in enumerate(rc) if "systemd-time-wait-sync" in c)
        inst = next(i for i, c in enumerate(rc) if "apt-get install" in c)
        self.assertLess(sync, inst)
        for p in ["avahi-daemon"] + ak.PACKAGES:
            self.assertIn(p, rc[inst])
        self.assertIn("apt-get purge -y xterm xserver-xorg-legacy", rc[inst])
        self.assertIn("apt-get update", rc[inst])

    def test_runcmd_lockdown_and_enable(self):
        rc = self.ud["runcmd"]
        self.assertIn(["systemctl", "mask", "ctrl-alt-del.target"], rc)
        self.assertIn(["systemctl", "mask", "getty@tty1.service"], rc)
        enable = rc.index(["systemctl", "enable", "bambam-kiosk.service"])
        inst = next(i for i, c in enumerate(rc) if "apt-get install" in str(c))
        self.assertGreater(enable, inst)
        self.assertTrue(any("fmask=0077,dmask=0077" in str(c) for c in rc))
        self.assertEqual(self.ud["power_state"]["mode"], "reboot")

    def test_kiosk_service(self):
        e = wf(self.ud, "/etc/systemd/system/bambam-kiosk.service")
        cp = ini(e["content"])
        s = cp["Service"]
        self.assertIn("getty@tty1.service", cp["Unit"]["Conflicts"])
        self.assertEqual(cp["Unit"]["StartLimitIntervalSec"], "0")
        self.assertEqual(s["User"], "kid")
        self.assertEqual(s["PAMName"], "login")
        self.assertEqual(s["TTYPath"], "/dev/tty1")
        self.assertEqual(s["Restart"], "always")
        self.assertEqual(s["TimeoutStopSec"], "10")
        self.assertEqual(s["ExecStart"], "/usr/bin/startx /etc/bambam-kiosk/xinitrc -- :0 -nocursor")
        self.assertIn("/tmp/.X0-lock", e["content"])

    def test_xinitrc_resets_colour_matrix(self):
        e = wf(self.ud, "/etc/bambam-kiosk/xinitrc")
        self.assertEqual(e["permissions"], "0755")
        c = e["content"]
        self.assertTrue(c.startswith("#!/bin/sh\n"))
        self.assertIn('--set CTM "1,0,0,0,1,0,0,0,1"', c)
        self.assertLess(c.index("CTM"), c.index("exec /usr/games/bambam"))
        self.assertTrue(c.rstrip().endswith("exec /usr/games/bambam"))
        self.assertEqual(subprocess.run(["sh", "-n"], input=c, text=True).returncode, 0)

    def test_hdmi_sound_by_card_index(self):
        c = wf(self.ud, "/etc/asound.conf")["content"]
        self.assertIn("defaults.pcm.card 1", c)
        self.assertIn("defaults.ctl.card 1", c)
        self.assertNotIn("vc4hdmi\n", c.replace("# ", ""))  # names fail to parse on this ALSA

    def test_lockdown_files(self):
        lg = ini(wf(self.ud, "/etc/systemd/logind.conf.d/10-kiosk.conf")["content"])["Login"]
        for k in ("HandlePowerKey", "HandleSuspendKey", "HandleHibernateKey", "HandleRebootKey",
                  "HandlePowerKeyLongPress", "HandleSuspendKeyLongPress",
                  "HandleHibernateKeyLongPress", "HandleRebootKeyLongPress",
                  "HandleSecureAttentionKey"):
            self.assertEqual(lg[k], "ignore", k)
        self.assertEqual(lg["NAutoVTs"], "0")
        self.assertEqual(lg["ReserveVT"], "0")
        self.assertIn("kernel.sysrq = 0", wf(self.ud, "/etc/sysctl.d/90-kiosk.conf")["content"])
        self.assertEqual(ini(wf(self.ud, "/etc/systemd/system.conf.d/10-kiosk.conf")["content"])
                         ["Manager"]["CtrlAltDelBurstAction"], "none")
        xo = " ".join(wf(self.ud, "/etc/X11/xorg.conf.d/10-kiosk.conf")["content"].split())
        for opt in ("DontVTSwitch", "DontZap"):
            self.assertIn(f'Option "{opt}" "true"', xo)
        for opt in ("BlankTime", "StandbyTime", "SuspendTime", "OffTime"):
            self.assertIn(f'Option "{opt}" "0"', xo)


class EnforcedAdminPolicy(unittest.TestCase):
    def build(self, **user_overrides):
        src = copy.deepcopy(IMAGER)
        src["user"].update(user_overrides)
        return ak.build_user_data(src)

    def test_no_passwordless_sudo_even_if_imager_set_it(self):
        ud = self.build(sudo="ALL=(ALL) NOPASSWD:ALL")
        self.assertIsNone(ud["users"][0]["sudo"])
        self.assertNotIn("NOPASSWD", yaml.safe_dump(ud))
        self.assertIn(["rm", "-f", "/etc/sudoers.d/010_pi-nopasswd"], ud["runcmd"])

    def test_ssh_password_auth_forced_off(self):
        src = copy.deepcopy(IMAGER)
        src["ssh_pwauth"] = True
        self.assertIs(ak.build_user_data(src)["ssh_pwauth"], False)

    def test_requires_ssh_key(self):
        for keys in (None, []):
            with self.assertRaises(ValueError):
                self.build(ssh_authorized_keys=keys)

    def test_fstab_hardening_is_verified(self):
        rc = [str(c) for c in ak.build_user_data(copy.deepcopy(IMAGER))["runcmd"]]
        sed = next(i for i, c in enumerate(rc) if "fmask=0077,dmask=0077" in c and "sed" in c)
        self.assertIn("grep -q", rc[sed + 1])
        self.assertIn("logger", rc[sed + 1])

    def test_package_names_validated(self):
        src = copy.deepcopy(IMAGER)
        src["packages"] = ["avahi-daemon", "foo; rm -rf /"]
        with self.assertRaises(ValueError):
            ak.build_user_data(src)


class ApplyToBootfs(unittest.TestCase):
    def test_written_files_are_private(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "user-data")
            with open(p, "w") as f:
                f.write("#cloud-config\n" + yaml.safe_dump(IMAGER, sort_keys=False))
            os.chmod(p, 0o644)
            ak.apply(d)
            for name in ("user-data", "user-data.imager-orig"):
                self.assertEqual(os.stat(os.path.join(d, name)).st_mode & 0o077, 0, name)
            self.assertFalse(os.path.exists(p + ".tmp"))

    def test_malformed_yaml_does_not_echo_content(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "user-data"), "w") as f:
                f.write("#cloud-config\nuser:\n  passwd: \"$y$SECRETHASH\n  bad: [\n")
            with self.assertRaises(SystemExit) as cm:
                ak.apply(d)
            self.assertNotIn("SECRETHASH", str(cm.exception))

    def test_apply_writes_cloud_config_and_keeps_original(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "user-data")
            with open(p, "w") as f:
                f.write("#cloud-config\n" + yaml.safe_dump(IMAGER, sort_keys=False))
            ak.apply(d)
            with open(p) as f:
                text = f.read()
            self.assertTrue(text.startswith("#cloud-config\n"))
            self.assertEqual(yaml.safe_load(text)["users"][1]["name"], "kid")
            with open(os.path.join(d, "user-data.imager-orig")) as f:
                self.assertEqual(yaml.safe_load(f), IMAGER)
            # Re-running rebuilds from the saved Imager original (idempotent).
            ak.apply(d)
            with open(p) as f:
                self.assertEqual(f.read(), text)


if __name__ == "__main__":
    unittest.main()

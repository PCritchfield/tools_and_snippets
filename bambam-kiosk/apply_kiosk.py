#!/usr/bin/env python3
"""Turn a Raspberry Pi Imager first-boot config into a BamBam toddler kiosk.

Usage:  python3 apply_kiosk.py /media/$USER/bootfs

Reads the cloud-init `user-data` that Raspberry Pi Imager wrote (with your
username, password hash, SSH key, Wi-Fi, etc.), adds the kiosk setup, and
writes it back. The Imager original is kept as `user-data.imager-orig`, and
re-running always rebuilds from that original. No secrets live in this repo
and none are printed.
"""
import copy
import os
import re
import shutil
import sys

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
KIOSK = os.path.join(HERE, "kiosk")

PACKAGES = ["bambam", "xserver-xorg-core", "xserver-xorg-input-libinput",
            "xinit", "x11-xserver-utils"]
# Pulled in as Recommends of xinit; not needed by a kiosk.
PURGE = ["xterm", "xserver-xorg-legacy"]
# Raspberry Pi OS default groups for the first user (from /etc/cloud/cloud.cfg).
# Setting `groups` replaces the defaults, so list them all.
PI_DEFAULT_GROUPS = ["adm", "dialout", "cdrom", "audio", "users", "sudo", "video", "games",
                     "plugdev", "input", "gpio", "spi", "i2c", "netdev", "render", "lpadmin"]

# installed path -> (file in kiosk/, mode)
KIOSK_FILES = {
    "/etc/systemd/system/bambam-kiosk.service": ("bambam-kiosk.service", "0644"),
    "/etc/bambam-kiosk/xinitrc": ("xinitrc", "0755"),
    "/etc/asound.conf": ("asound.conf", "0644"),
    "/etc/X11/xorg.conf.d/10-kiosk.conf": ("xorg-10-kiosk.conf", "0644"),
    "/etc/systemd/logind.conf.d/10-kiosk.conf": ("logind-10-kiosk.conf", "0644"),
    "/etc/sysctl.d/90-kiosk.conf": ("sysctl-90-kiosk.conf", "0644"),
    "/etc/systemd/system.conf.d/10-kiosk.conf": ("system-10-kiosk.conf", "0644"),
}

KID = {"name": "kid", "gecos": "BamBam kiosk", "shell": "/usr/sbin/nologin",
       "lock_passwd": True, "groups": ["audio", "video"]}

FSTAB_SED = (r"s#^(\S+\s+/boot/firmware\s+vfat\s+)defaults(\s)"
             r"#\1defaults,fmask=0077,dmask=0077\2#")
FSTAB_CHECK = ("grep -q 'fmask=0077' /etc/fstab || logger -p user.err -t bambam-kiosk "
               "'WARNING: /boot/firmware not made root-only; seed files (Wi-Fi, password hash) "
               "are world-readable'")
PKG_RE = re.compile(r"^[a-z0-9][a-z0-9+.-]+$")


def _read(name):
    with open(os.path.join(KIOSK, name)) as f:
        return f.read()


def build_user_data(imager: dict) -> dict:
    """Return kiosk user-data built from Imager's parsed user-data (input untouched)."""
    if not isinstance(imager.get("user"), dict) or not imager["user"].get("name"):
        raise ValueError("user-data has no `user:` block; set a username in Raspberry Pi Imager")
    if not imager["user"].get("ssh_authorized_keys"):
        raise ValueError("no SSH key in user-data; add your public key in Raspberry Pi Imager")
    ud = copy.deepcopy(imager)
    admin = ud.pop("user")
    admin["groups"] = list(PI_DEFAULT_GROUPS)
    admin["sudo"] = None          # sudo via the sudo group, with a password; never NOPASSWD
    ud["ssh_pwauth"] = False      # SSH key login only
    extra = ud.pop("packages", []) or []
    bad = [p for p in extra if not isinstance(p, str) or not PKG_RE.match(p)]
    if bad:
        raise ValueError(f"{len(bad)} invalid package name(s) in user-data `packages:`")
    for k in ("package_update", "package_upgrade"):
        ud.pop(k, None)

    # Admin first: the Raspberry Pi distro renames the image's UID-1000 account
    # to the first user it creates.
    ud["users"] = [admin, copy.deepcopy(KID)]
    ud["write_files"] = (ud.get("write_files") or []) + [
        {"path": path, "owner": "root:root", "permissions": mode, "content": _read(src)}
        for path, (src, mode) in KIOSK_FILES.items()
    ]
    pkgs = " ".join(dict.fromkeys(list(extra) + PACKAGES))
    ud["runcmd"] = (ud.get("runcmd") or []) + [
        ["rm", "-f", "/etc/sudoers.d/010_pi-nopasswd"],
        ["systemctl", "mask", "ctrl-alt-del.target"],
        ["systemctl", "mask", "getty@tty1.service"],
        # No RTC on a Pi 3: wait for NTP, or apt rejects repo signatures as "not live yet".
        ["sh", "-c", "timeout 600 /usr/lib/systemd/systemd-time-wait-sync || true"],
        ["sh", "-c", "apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y "
                     f"{pkgs} && apt-get purge -y {' '.join(PURGE)}"],
        ["systemctl", "enable", "bambam-kiosk.service"],
        ["sed", "-i", "-E", FSTAB_SED, "/etc/fstab"],
        ["sh", "-c", FSTAB_CHECK],
    ]
    ud["power_state"] = {"mode": "reboot", "message": "BamBam setup done", "condition": True}
    return ud


def apply(bootfs: str) -> None:
    path = os.path.join(bootfs, "user-data")
    orig = os.path.join(bootfs, "user-data.imager-orig")
    if not os.path.exists(orig):
        shutil.copy2(path, orig)
    os.chmod(orig, 0o600)
    try:
        with open(orig) as f:
            imager = yaml.safe_load(f)
    except yaml.YAMLError:
        # Don't let the parser quote file content (it holds a password hash).
        sys.exit(f"{orig} is not valid YAML; re-flash with Raspberry Pi Imager")
    ud = build_user_data(imager)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w") as f:
            f.write("#cloud-config\n")
            yaml.safe_dump(ud, f, sort_keys=False, default_flow_style=False, width=1000)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def main(argv):
    if len(argv) != 2:
        sys.exit(__doc__)
    apply(argv[1])
    print(f"Kiosk setup written to {os.path.join(argv[1], 'user-data')} "
          "(Imager original kept as user-data.imager-orig).")


if __name__ == "__main__":
    main(sys.argv)

# bambam-kiosk

Turns a Raspberry Pi 3 + a cheap USB keyboard into a toddler keyboard-mashing
toy. Power on and it boots straight into [BamBam](https://packages.debian.org/trixie/bambam)
full screen. There's no desktop and no login, and the usual ways out of the
toy are blocked. Pull the plug to turn it off.

Built and tested on a Pi 3 with Raspberry Pi OS Lite (Trixie, 32-bit)
connected over HDMI to an old 720p TV.

## How it works

Raspberry Pi Imager writes cloud-init first-boot files (`user-data`,
`network-config`) to the SD card's boot partition. `apply_kiosk.py` adds the
kiosk setup to Imager's `user-data`, keeping your username, password hash,
SSH key and Wi-Fi as Imager wrote them. **No secrets are stored in this repo.**

On first boot the Pi:

- waits for the clock to sync, then installs `bambam` and a minimal Xorg
  (removing `xterm` and the setuid `xserver-xorg-legacy`);
- keeps your user as the admin (password `sudo`, SSH key login only);
- adds a `kid` user (locked password, `nologin` shell, groups `audio` and
  `video` only);
- runs BamBam on tty1 through `bambam-kiosk.service`, restarting it whenever
  it exits. The tty1 getty is masked, so the screen never shows a login prompt;
- installs the lockdown config:
  - Xorg `DontVTSwitch` / `DontZap` and no screen blanking;
  - Ctrl+Alt+Del masked, including the burst action;
  - logind ignores the power, sleep and reboot keys, long-presses included;
  - no spare login consoles;
  - `kernel.sysrq = 0`;
- makes `/boot/firmware` readable only by root, because the seed files on it
  hold the Wi-Fi password and your password hash;
- reboots into the toy.

## Use

1. Flash **Raspberry Pi OS Lite (32-bit)** with Raspberry Pi Imager. In its
   settings, set:
   - **Hostname:** for example `bambam`.
   - **Username and password, plus your SSH public key.**
     You need the password for `sudo` later.
   - **Wi-Fi:** a Pi 3 **B** only does 2.4 GHz (the B+ also does 5 GHz).
   - **Time zone and keyboard layout.**
2. Leave the card in your computer (the boot partition mounts as `bootfs`) and run:
   ```sh
   python3 apply_kiosk.py /media/$USER/bootfs     # needs PyYAML
   ```
3. Eject the card, put it in the Pi, connect HDMI and the keyboard, then power
   it on. First boot takes 5–15 minutes and ends with an automatic reboot.

If the screen says **"BamBam is not installed"**, setup had no network. Plug in
Ethernet, then run `sudo cloud-init clean --logs --reboot` over SSH.

## Quirks this handles

These are fixes we found on real hardware:

- **Install fails on first boot:** the Pi 3 has no real-time clock, so apt
  sees the repo signatures as "not live until …" and refuses them. The
  setup waits for `systemd-time-wait-sync` before installing.
- **Black screen while BamBam is running:** the vc4 HDMI colour matrix (CTM)
  comes up all-zero. The kiosk's `xinitrc` resets it with
  `xrandr --set CTM` before starting BamBam.
- **No sound:** audio went to the headphone jack. `/etc/asound.conf` points
  to card 1 (HDMI). Card *names* such as `vc4hdmi` failed to parse on this
  ALSA version, so the config uses the card index.
- **Old TV crops the picture edges:** set the TV's picture size to
  "Just Scan", "Dot by Dot" or "Screen Fit". To shrink the picture from the
  Pi side instead, add
  `video=HDMI-A-1:1366x768@60,margin_left=40,margin_right=40,margin_top=24,margin_bottom=24`
  to `cmdline.txt`.

## Maintenance

SSH in with `ssh <user>@<hostname>.local`. If `.local` names don't resolve,
use your router's name for the Pi.

- **Restart the toy:** `sudo systemctl restart bambam-kiosk`
- **Logs:** `journalctl -u bambam-kiosk`. The Xorg log is at
  `/home/kid/.local/share/xorg/Xorg.0.log` (read it with `sudo`).
- **Leave BamBam:** type the word `quit`. The service starts it again 2 s later.
- **Alt+Tab:** turns the background black. BamBam keeps working, and
  Alt+Tab again switches it back.
- **Optional, protect the card from power pulls:**
  `sudo raspi-config nonint enable_overlayfs && sudo reboot`. This makes
  the root filesystem read-only. To update later, run `disable_overlayfs`,
  reboot, update, then enable it again.

## Tests

```sh
python3 -m unittest -v test_apply_kiosk
```

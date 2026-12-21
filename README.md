# UGREEN US3000 UPS on Synology DSM

**UGREEN's US3000 support, reverse-engineered from UGREEN's own firmware and
rebuilt for Synology DSM.**

The UGREEN US3000 DC UPS is only officially supported by UGREEN's own NAS
operating system, UGOS. Plugged into a NAS running Synology DSM, it isn't
recognised at all. To find out exactly how UGREEN drives it, this project took
apart UGREEN's official firmware: the **UGOS Pro 1.20.0.142** NAS image and the
**US3000 V3.7** UPS firmware. It then recreated that behaviour on top of DSM's
built-in UPS support, using only open-source components (Network UPS Tools).

What the firmware revealed, and what this project does with it:

- **How UGOS talks to the UPS.** UGOS's custom "TOP HID" driver turned out to be
  NUT's MGE mapping under another name. The addon uses the same mapping, so DSM
  sees everything UGOS sees.
- **How UGOS decides to shut down.** UGOS ignores the UPS's own low-battery flag
  and works from the charge percentage. The addon does the same.
- **What must never be touched.** UGOS appears to set the UPS's DC output voltage
  through one variable. The addon locks it read-only in DSM's UPS service, and the
  companion app's command gatekeeper never lets it be written.
- **Which hardware variants exist.** Two suppliers build the US3000 (USB IDs
  `2b89:ffff` and `2b89:3245`). The addon recognises both.

The details are in [Reverse engineering UGREEN's firmware](#reverse-engineering-ugreens-firmware).
No UGREEN firmware, code or files are redistributed.

It works on genuine Synology NAS hardware and on machines running DSM through
the [RR loader](https://github.com/RROrg/rr) (XPEnology), and comes with a DSM
companion app that shows what DSM's own UPS page doesn't:

- **RR / XPEnology:** install it as an RR addon ([step 1](#1-the-addon)).
- **Genuine Synology:** run the same script from a Task Scheduler boot task
  ([step 1b](#1b-without-rr-genuine-synology-task-scheduler)). x86_64 models only,
  and not yet tested on real Synology hardware.

> Unofficial and not affiliated with UGREEN or Synology. A UPS decides when your
> NAS loses power: test it (pull the plug while watching) before you rely on it.

> **AI-generated code.** This project (the addon, the companion app, the tests and
> this README) was written by a generative AI assistant (Anthropic's Claude) under
> human direction. It has been tested on real hardware only as far as the Status
> section says, and has not had a line-by-line human code review. Read the scripts
> before you run them as root, and report anything that looks wrong.

**Status.** Developed on a UGREEN DXP4800S (DSM 7.4.1-90080, RR 26.9.0) with a
US3000 reporting USB ID `2b89:ffff`. Tested so far:

- the addon's `install.sh` applied to a running DSM, and its install, uninstall
  and idempotency checked against a copy of DSM's files;
- DSM's UPS service with the 2.8.5 driver, including a real power cut (on
  battery, then back on mains);
- the companion package installed through Package Center;
- **the v1.2.0 addon installed through the RR menu and booted** (2026-10-22): the
  driver and the `us3000-ctl` service were installed at boot, and the status file
  carried that boot's ID;
- **the companion's controls on real hardware:** a quick battery self-test ran
  and reported "Done and passed".

**Known issue in v1.0.1 and v1.1.0:** installed through the RR menu, the addon
couldn't find its driver at boot (`bundled driver … missing` in
`/var/log/rr-us3000.log`). RR only copies an addon's `root/` folder into the boot
image, and those releases packaged the driver outside it. This is fixed in v1.2.0.

**Beeper, unverified:** the UPS accepts `beeper.enable`, but `ups.beeper.status`
keeps reading "disabled". The US3000 has two beeper fields. NUT's MGE mapping
writes to the first, `Battery.AudibleAlarmControl`, which the firmware marks
read-only and also reports from. The writable one, `PowerSummary.AudibleAlarmControl`,
can't be read back. Whether the beeper really changes still needs a power-cut test
by ear.

**Battery charge (addon 1.3.0, not yet tested on hardware).** The US3000 reports
0% in the standard HID charge field, on every firmware seen so far; macOS reads 0%
too. The real charge comes in a vendor report (`0x71`) that the UPS pushes about
once a second. The bundled driver is now patched to read it (see
[Battery charge from the vendor report](#battery-charge-from-the-vendor-report)).

What is and isn't confirmed yet:

- **Confirmed** from two captures without load, one on battery and one on mains:
  the frame layout and the pack and cell voltages (the cells add up to the pack
  in both). Those packs were not full, as first assumed: cells at 3.2 V with a
  charge current on mains is an empty pack being charged.
- **Not confirmed:** that the charge byte actually falls as the battery drains.
  No drain test with a load has been done. The charge comes from byte `[43]`,
  which follows the pack voltage (see below). If it doesn't fall on a drain,
  low battery is still raised on battery by the voltage backstops: pack ≤ 12.0 V, or any cell ≤ 2.9 V. Those limits are informed
  guesses (3.0 V and 2.9 V per cell), not measured on this UPS, so under load
  they may trigger somewhat early or late. The pack's chemistry isn't known:
  one pack reads 3.2 V per cell, another up to 4.1 V (16.5 V) when full.
- **Confirmed:** the interrupt IN endpoint is `0x81`. The UPS has a single HID
  interface, and on the test NAS every single-interface USB device lists its IN
  endpoint as `ep_81` in sysfs. If frames ever stop arriving, `battery.charge`
  stays empty, the driver logs a warning after 10 s, and the companion's health
  panel shows the battery report as stale.
- **Not yet driver-tested:** the patched driver has been compiled, linked and
  option-checked, but not yet run against the UPS.

Until a real power cut has confirmed it, keep DSM's timed safe mode
(**UPS → Time before DSM enters Safe Mode**) set as a backstop.

**Not yet tested:** the battery charge above (partly), the beeper (above), the Task Scheduler method for systems
without RR (offline tests only), and a full low-battery shutdown.

| Part | What it is |
|---|---|
| [`addon/`](addon) | Gets DSM's UPS service to drive the US3000 (RR addon, or Task Scheduler boot task) |
| [`companion/`](companion) | DSM package: live status, controls (beeper, battery self-test), outage history, battery-wear trend, addon health |

![US3000 Companion](docs/companion.png)
*(Screenshot with simulated data.)*

## Reverse engineering UGREEN's firmware

Every US3000-specific decision in this project comes from UGREEN's own firmware.
The aim was compatibility: make the UPS behave on DSM the way UGREEN designed it
to behave on UGOS.

**Sources.** Both are official files published by UGREEN:

| File | What it is |
|---|---|
| UGOS Pro 1.20.0.142 (`…intel_release_amd64_6.18_nasync.img`) | UGREEN's NAS operating system |
| `US3000_TB_V3.7_US3000_JQH_V3.7_20260907.bin` | US3000 UPS firmware V3.7, one build per hardware supplier |

**Method.** The files were only unpacked and read. Nothing from them was run, and
nothing was flashed to the UPS.

- The UGOS image was unpacked layer by layer (tar, squashfs, UGREEN's signed
  package format, gzip, xz) down to the UPS-related binaries.
- In the UPS firmware, the USB device and HID report descriptors were located and
  decoded.
- UGOS's NUT driver was parsed as an ELF file to extract its subdriver tables,
  which were then compared with NUT's own.
- UGREEN's UPS service binaries (`ups_tool`, `ctl_serv`) were searched for the
  configuration and commands they use.

**Findings, and what the addon does with them:**

| Found in | Finding | Used as |
|---|---|---|
| UPS firmware | The report descriptor (1044 bytes for the TB variant) lists every value the UPS offers, and which ones the host may change | Identifying a unit's variant; knowing which settings are writable |
| UPS firmware | The JQH build uses USB ID `2b89:3245`; the TB build is `2b89:ffff` | Both IDs are whitelisted |
| UGOS NUT driver | UGREEN's "TOP HID" subdriver mapping is identical to NUT's MGE subdriver, apart from one default delay | [`subdriver=MGE`](#driver-settings-and-why) |
| UGOS `ups_tool` | UGOS writes `ignorelb` plus its own `override.battery.charge.low`, and forces a shutdown at ≤5% charge | The UPS's own LB is ignored; LB from the charge, `battery.charge.low=20` |
| UGOS `ups_tool` | UGOS has a "set voltage" UPS event and handles `output.voltage.nominal`, which points to it setting the UPS's DC output voltage (inferred from the binaries, not observed) | That variable is locked read-only |
| UGOS udev rules | UGOS labels the two IDs "TOP" and "UC300" | Documentation |

**Left alone on purpose.** UGOS also updates the UPS's own firmware (`ctl_serv`
checks `ups.json` and the md5 sums, picks the TB or JQH file, and uploads it in
chunks). That flashing protocol was not decoded, and this project never flashes
the UPS: a failed flash would brick it, and the NAS would lose power with it.

No UGREEN firmware, code or files are included in this repository or its
releases. Everything shipped is either original code or Network UPS
Tools.

## Why an addon is needed

DSM 7.4 ships NUT 2.8.0. The US3000 is a standard HID power device, but NUT 2.8.0
has no matching subdriver for its vendor ID (`2b89`), and it has no `subdriver`
option to force one. DSM also only starts its UPS service for USB IDs on its own
whitelist. The addon:

1. bundles a static **NUT 2.8.5** `usbhid-ups` built with DSM's paths, patched to
   read the US3000's real battery charge;
2. wraps DSM's `/usr/bin/usbhid-ups` so the US3000 gets the 2.8.5 driver and any
   other UPS still gets DSM's own driver;
3. adds `2b89:ffff` and `2b89:3245` to DSM's UPS whitelist
   (`/lib/udev/devicetable/usb.nut-hid`) and driver table (`/etc/ups/nutscan-usb.h`).

It reapplies itself on every boot, so it survives DSM updates. Uninstalling it
restores every file it touched.

### Driver settings and why

- **`subdriver=MGE`.** UGREEN's own NAS OS (UGOS) drives the US3000 with NUT plus
  a "TOP HID" subdriver. Its mapping table is identical to NUT's MGE subdriver,
  so MGE exposes everything UGOS sees, including the beeper and battery-test
  commands.
- **`us3000_frames` + `battery.charge.low=20`** (TB variant, `2b89:ffff`). The
  driver takes the charge from the UPS's vendor report and derives low battery
  from it. Like UGOS, it ignores the UPS's own LB flag. See below.
- **`ignorelb` + `battery.charge.low=20`** (JQH variant, `2b89:3245`, whose vendor
  report hasn't been decoded). This is the old setup. Note that with the charge
  stuck at 0, NUT's `ignorelb` raises LB *all the time* (0 < 20), so any power
  cut would trigger an immediate shutdown.
- **Read-only overrides.** `output.voltage.nominal` is locked, because UGOS appears
  to use it to *set the DC output voltage*, and a wrong value could damage the NAS.
  `input.transfer.*` (AC-only, meaningless on a DC unit) and the model name
  (the firmware returns a garbled suffix) are locked as well.

  **What the lock covers:** it applies to everything that goes through DSM's
  `upsd`. The driver's own control socket bypasses it: NUT's HID write path checks
  its built-in table, which marks these values writable, not the lock. That socket
  is root-only (`/run/ups_state/usbhid-ups-ups`, mode 0660 `root:root`), so only
  root can reach it. This is also why the companion's controls go through a
  separate root gatekeeper (`us3000-ctl`, below), not through the driver socket.

### Battery charge from the vendor report

The US3000 puts 0 in the standard HID `RemainingCapacity`. About once a second
it pushes a 64-byte input report, ID `0x71`, that its report descriptor doesn't
describe. NUT's HID parser therefore skips it. The addon's driver carries a small
patch ([`addon/nut/`](addon/nut)) that reads this report. The patch is enabled
by `-x us3000_frames`.

- **Reading.** With `pollonly`, the driver reads one report per poll from
  interrupt endpoint `0x81` into an exact 64-byte buffer. A larger read never
  completes: a full 64-byte packet doesn't end the transfer. That is why earlier
  attempts timed out.
- **Accepted frames.** A frame is accepted only if it starts `71 03`, firmware
  V3.7 appears in both places (`[2]` and `[57..58]`), and the values pass sanity
  checks: the four cell voltages must add up to the pack voltage, and the pack must be
  8–18.5 V with every cell 2.0–4.6 V (a full 16.4 V pack was once rejected by
  tighter bounds). Frames from
  other firmware versions are logged raw, at most once an hour, and not decoded.
- **Published values.** `battery.charge` (`[43]`, see below) and `battery.voltage`
  (`[33..34]`, mV). Also, under `experimental.us3000.*`: the four cell
  voltages, the DC input voltage (`[16..17]`, about 12.5 V on mains and 0.3 V on
  battery), a second battery-rail voltage (it tracks the pack, so it isn't the 12 V output, despite the variable name `output.voltage`), two temperatures, raw charge (`[30]`) and
  discharge (`[32]`) currents (units not yet known), the firmware, and the
  frame's status and age. The standard field's 0% is never published. The
  field map comes from two captures without load, one on battery and one on
  mains (`addon/tests/fixtures/`).
- **Which byte is the charge?** Probably `[43]`, as of addon 1.3.4 (checked
  against short drains with a NAS as the load, not a full one). At rest it tracks
  the pack voltage (per cell: 3.2 V → 0, 3.98 V → 88, 4.07 V → 98, 4.09 V and up
  → 100). On battery it fell from 94 to 90 in 6.4 minutes while the cells lost
  only 18 mV, twice as fast as that voltage curve says, so it is not simply
  computed from the voltage: more likely a fuel gauge that also counts current
  (about 0.6 % per minute at roughly 19 W, so about 160 minutes from full).
  `[44]` is not a live charge: it read 100 on an empty pack (cells 3.2 V), 100
  at 4.1 V per cell, then 95 for hours, and stayed at 95 through a drain.
  `us3000_charge_byte=44` switches back. Both bytes are published as
  `experimental.us3000.byte43` / `byte44` and recorded by the companion. The
  pack is 18650 Li-ion (4.2 V full).
- **Currents.** Charge `[30]` and discharge `[31..32]` (a big-endian pair, so
  it can't wrap at 255) are in raw units. The unit is estimated at about
  **10 mA**: a DS220+ on battery reads 100–250 (mostly 160–180), i.e. 1–2.5 A,
  about 26 W at the 16.2 V pack, which fits a NAS with two disks. 10 units idle
  (0.1 A) and 168 at the start of a top-off charge (1.7 A) fit too. Not
  confirmed with a meter; a single reading jumps (245, 2, 168, 161, 158 in
  consecutive minutes), so look at the trend.
- **Unidentified, load-dependent fields.** `[20..21]` (27 with no load, 860–1360
  with a NAS on mains), `[24..25]` (15 with no load, 580–930; about 0.68 times
  the first, the ratio rising with pack voltage) and `[28]` (0 with no load,
  11–14) all follow the load. They are published as
  `experimental.us3000.raw20` / `raw24` / `raw28` to be matched against a known
  load: currents in mA at the 12 V output and on the pack side, and watts, are
  the guesses. No frame field that is an output voltage has been found; the
  standard `output.voltage` reads a constant 12.0 (and `input.voltage` 12.0 on
  mains, 0.0 on battery), probably a real reading at 1 V resolution.
- **Low battery.** LB is set only **on battery** (from the standard status
  report). It triggers at charge ≤ `battery.charge.low`, at a pack voltage
  ≤ 12.0 V, or at any cell ≤ 2.9 V. The voltage limits are a backstop against a
  stuck charge byte; tune them with `us3000_lb_voltage` and
  `us3000_lb_cell_voltage`, `0` turns them off. LB stays latched until mains
  returns. The UPS's own LB bits are masked, as before.
- **No data.** After 10 s without a valid frame (`us3000_stale_timeout`),
  `battery.charge` and `battery.voltage` are withdrawn, not shown as 0. A
  warning is logged and `experimental.us3000.frame.status` reads `stale`. A
  missing frame never raises LB; it also doesn't clear an LB already raised.
  The warning also counts what the reads returned (timeouts, errors, other
  report IDs). If no 0x71 frame arrives at all for twice that time (frames that
  arrive but fail the checks don't count), the driver re-opens the
  USB device, then retries every minute (every 10 minutes after five tries),
  and logs each attempt. A report of another type no longer costs a poll: the
  driver keeps reading, up to four times, until a `0x71` arrives.
  While frames are missing on battery, nothing can detect a low battery. Keep
  DSM's timed safe mode (**UPS → Time before DSM enters Safe Mode**) as a
  backstop.

### US3000 quirks

- It reports `DISCHRG` even on mains with a full battery. Harmless; never set
  `onlinedischarge`, or DSM would treat that as a power cut.
- `battery.runtime` is `65535` ("unknown") on mains. It only estimates runtime
  on battery.
- The beeper is disabled by default (`ups.beeper.status: disabled`).
- There are two hardware suppliers: "TB" (`2b89:ffff`) and "JQH" (`2b89:3245`,
  called "UC300" in UGOS). Only the TB variant has been tested.

## Install

### 1. The addon

1. Download `us3000.addon` from the [latest release](../../releases/latest).
2. In the RR menu: **Addons → Upload a external addon**, choose the file.
3. Enable `us3000` under **Add an addon**, rebuild the loader and boot.
4. In DSM: **Control Panel → Hardware & Power → UPS**, tick **Enable UPS support**
   with type **USB UPS**.
5. Check `/var/log/rr-us3000.log`, then pull the UPS's mains plug and watch
   DSM report the switch to battery.

Optional addon parameters are passed to the driver, for example `-x pollinterval=5`.

### 1b. Without RR (genuine Synology): Task Scheduler

**Untested on genuine Synology hardware.** The released driver is **x86_64 only**,
so this won't work on ARM models (check **Control Panel → Info Center → CPU**).
The same `install.sh` can run from a root boot task instead of from RR:

1. Make a folder on a volume, e.g. `/volume1/us3000`, put `us3000.addon` from the
   [latest release](../../releases/latest) (v1.2.0 or later) in it, and unpack it:
   ```sh
   cd /volume1/us3000
   tar -xzf us3000.addon ./all.tgz && tar -xzf all.tgz && rm all.tgz
   ```
   That leaves `install.sh` and `root/addons/us3000-usbhid-ups` in the folder;
   `install.sh` finds the driver there.
2. **Control Panel → Task Scheduler → Create → Triggered Task → User-defined
   script.** Set **User** to `root`, **Event** to `Boot-up`, and the command to
   `sh /volume1/us3000/install.sh boot`.
3. Select the task and click **Run** once, then enable UPS support in DSM
   (step 4 above).

**Difference from RR.** RR patches DSM before it detects USB devices. A boot-up
task runs afterwards, once DSM has already rejected the UPS, so `boot` mode replays
the UPS's USB "add" event (`udevadm trigger`) after patching. The UPS isn't
monitored for the first minute or two of each boot.

**To update:** download the new `us3000.addon`, unpack it into the same folder
the same way (step 1; this replaces `install.sh` and the driver), then reboot
the NAS. The boot task installs the new driver; rebooting avoids replacing a
driver that is running.

**To uninstall:** turn off UPS support, delete the task, run
`sh /volume1/us3000/install.sh boot-uninstall` as root, then reboot.

### 2. The companion app (optional)

1. Download `us3000-companion-<version>-noarch.spk` from the release.
2. **Package Center → Settings → Trust level → Any publisher** (the package is
   unsigned).
3. **Package Center → Manual Install**, choose the `.spk`.
4. Open **US3000 Companion** from the main menu (administrators only).

It needs no extra packages (it uses DSM's built-in Python 3.8). Raw readings are
kept for 30 days and outage records are kept forever.

**Battery pack (companion 1.3.0+ with addon 1.3.0+).** From the UPS's vendor
battery report, the app shows and records:

- pack and per-cell voltages, the DC input and output voltages, and two
  temperatures;
- the charge and discharge currents, as raw readings: their unit isn't known
  yet (a drain test with a known load would settle it);
- time left while on battery, worked out from how fast the charge is falling in
  the current outage. It needs 2% of drop first, and assumes the load stays the
  same.

The history has charts for pack voltage, lowest/highest cell and the currents,
and the event log records when the battery report stops or comes back. Without
the 1.3.0 addon the app works as before and these parts stay empty.

**Controls (companion 1.1.0+ with addon 1.2.0+).** The app can send these commands to
the UPS:

| Control | Command | Rules |
|---|---|---|
| Beeper | `beeper.enable` / `beeper.disable` / `beeper.mute` | Mute silences the current alarm only |
| Battery self-test | `test.battery.start.quick` / `.deep` / `test.battery.stop` | Only on mains; the deep test needs confirmation, because it drains the battery |

The app itself runs unprivileged. Commands go to **`us3000-ctl`**, a small root
service installed by the addon, which:

- accepts requests only from root and the companion's own package user (checked
  with the kernel's peer credentials, on a socket owned by the package's group);
- forwards only the six commands above, and refuses battery tests while on
  battery;
- refuses everything else, including every variable write (`SET`) and every
  command that cuts power (`load.off`, `shutdown.*`, `driver.killpower`);
- logs every request to `/var/log/us3000-ctl.log`.

The app records each command and its result in its event log, along with beeper
and self-test changes reported by the UPS.

Deliberately **not** offered: the output voltage (it may damage the NAS), the
unknown vendor "Mode" setting and vendor channels (the firmware-update path), and
the AC transfer voltages. Shutdown/startup delays and the low-battery threshold
are planned. They need a config file the driver reads at start-up, because values
set at runtime are lost when the driver restarts.

**Health panel.** Besides the driver checks, the panel shows whether the addon
**ran at this boot**. Addon 1.2.0 writes `/var/lib/us3000/status` with the
kernel's boot ID, so leftovers from an earlier boot (the v1.1.0 failure above)
show as a critical error, not as green.

## Build from source

**With GitHub Actions** (`.github/workflows/build.yml`): every push (any branch),
pull request or manual run (**Actions → build → Run workflow**) builds
`us3000.addon` and the companion `.spk` and runs the offline tests. Download
both from the run's **Artifacts** (a zip, with `SHA256SUMS`). Pushing a tag
`v*` also creates a **draft** release with both files; check it, then publish
it by hand.

**Locally:**

```sh
# Addon: the driver needs an Alpine environment for a fully static musl build
docker run --rm -v "$PWD":/w -w /w alpine:3.24 sh addon/build-driver.sh   # also runs addon/tests/test_frame.c
sh addon/package.sh                       # -> addon/dist/us3000.addon
python3 -I addon/tests/test_ctl.py         # gatekeeper, against a fake driver and upsd
sh addon/tests/test_rr_install.sh         # package -> RR's installAddon -> boot -> uninstall

# Companion: run on DSM (or anywhere with python3, tar and md5sum)
sh companion/build.sh                     # -> companion/dist/*.spk
python3 -I companion/tests/test_backend.py
```

Rebuilt drivers are functionally identical but not byte-identical to the
released one (the compiler records build paths).

DSM loads `<app folder>/style.css` from **every** running package into its own
desktop page. That's why the companion's stylesheet is called `app.css`, and why
`build.sh` refuses to build if a `style.css` appears.

## Licence

MIT for this repository's code (see [LICENSE](LICENSE)). The `usbhid-ups` binary
inside the released `us3000.addon` is
[Network UPS Tools](https://github.com/networkupstools/nut) 2.8.5, licensed
GPL-2.0-or-later. It's built from the upstream release tarball by
[`addon/build-driver.sh`](addon/build-driver.sh), with the patch and decoder in
[`addon/nut/`](addon/nut) (GPL-2.0-or-later). The vendor-report handling follows
the approach of NUT's `ugreen-hid` subdriver for the US2000
([NUT PR #3780](https://github.com/networkupstools/nut/pull/3780)).

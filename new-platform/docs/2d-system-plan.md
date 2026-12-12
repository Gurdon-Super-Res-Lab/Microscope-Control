# 2D system (sd01): build plan and status

Follows the agreed design in `LabVIEW-Catalog/catalog/10-architecture-proposal.md`.
This folder holds the shared core (`microscope_core`) and the 2D package (`system_2d`).
Later systems (`system_opm`, `system_sted`) are added beside them.

## What exists now (first increment, 11 Dec 2026)

| Part | Where | State |
|---|---|---|
| Device interfaces (Camera, XY/Z stage, Laser, modulator channel, position device, switch, controller) | `microscope_core/devices/interfaces.py` | done |
| Device actors: one thread per hardware connection, call timeouts, heartbeat health | `devices/actor.py` | done |
| Laser lines ("the 642" = laser + AOTF channel) with power limits | `devices/lines.py` | done |
| Driver registry, simulated twin for every 2D driver, fault injection | `drivers/` | done (sims only) |
| Config: TOML schema validated at start-up, user defaults with reset to factory, ports by USB serial | `config/` | done |
| Lab file layout, metadata v2, manifest, write order, read-only at end | `data/` | done |
| Experiment plans as data, built-in steps, runner with pause/abort, checkpoint + resume after crash, skip-position on error with light off | `experiments/` | done |
| Hardware server API (ZeroMQ commands + event stream) and client | `server/rpc.py` | done |
| 2D factory config translated from LabVIEW "DNA Paint" | `system_2d/config/sd01.toml` | done, values to confirm |
| Tests (24), all against the simulated system | `tests/` | passing |

Run the simulated server:

```
.venv\Scripts\python -m system_2d --dev-identity D:\TestData
```

## Server API for the GUI and MCP

Shaped by the UI thread's list (`ui/gui-server-api-needs.md` in the project files).

| GUI need | How the server provides it | State |
|---|---|---|
| State stream, no polling | PUB topics: `tick` (health per connection, light per line, `any_light_on`, stage XY/Z, live camera, run state; sent only on change, checked every 0.5 s), `state` (run summary), `log` (run events), `progress` | done |
| Channel presets | `[channels.*]` in the system config; ops `channels`, `channel_apply` (whole light path; on any failure all light goes off), `channel_save`, `channel_delete`, `channels_reset`; plan step `set_channel` | done; sd01 channels are examples to confirm |
| All light off | Separate urgent socket on its own thread, so it is answered even while a slow command runs; each device's command is put at the front of its queue and all are sent at once. Lasers, AOTF channels and shutters | done |
| Live frames | Shared-memory ring (seqlock, never a torn frame) + `frame` events with frame number and slot; `live_start`/`live_stop`; frames during runs go to the same ring, max 20 fps | done |
| Localisations / blinks per frame, drift samples | Steps call `ctx.publish("localisations", ...)` / `ctx.publish("drift", ...)`, which go out as events | hook done; data comes with the drift-correction and live-SMLM steps |
| Run control | `run_pause` (after `step` or `position`, light off while paused), `run_continue`, `run_skip_position`, `run_stop` (resumable with `run_resume`), `run_abort`; `run_status` gives per-position state, per-step state, ETA for the position and the run | done |
| Positions with sample info | Each position can carry its own `sample` section (from the sample-entry window); status shows `sample_info` per position. Positions are edited in the plan before starting | done |
| Disk check | `disk_check(plan)` before start; the runner refuses to start if the whole run won't fit (+10 %), and checks again before each acquisition | done |

While a run is in progress the server refuses commands that change hardware (moves, lines, channels, live view); reading is always allowed.

## Choices made (easy to change)

- **IPC: ZeroMQ** (pyzmq BSD, libzmq MPL-2.0) with JSON messages. Simple, no code generation, fine for commands.
  Live images will go through a shared-memory ring buffer, not the socket.
- **Instrument code `sd01`** for the 2D system, from the lab standard's examples.
- **One actor per connection**, not per device: the AOTF, the CrestOptics box and the IX83 each have several
  channel devices on one connection, and they share that connection's thread.
- **Pause** acts between steps. A 2–4 h DNA-PAINT acquisition is not paused mid-way; **abort** stops it and the
  dataset ends `complete` (a deliberate stop, as the standard says).
- **Three positions failing in a row aborts the run** (hardware is probably down); a single failure skips the
  position, with all light off first.
- Non-Hamamatsu cameras write BigTIFF segments (`_0001.tif`). The Orca will write DCIMG through DCAM itself.
- Lasers with an AOTF stay emitting behind a closed AOTF between steps (MPB lasers need time to stabilise);
  `lines_off` with `emission_off = true` switches them off.

## Next steps

1. **Native drivers**, each checked against the vendor manual before writing (termination, baud, syntax, errors):
   OBIS (SCPI serial), MPB VFL (serial), FW102C (serial protocol, so no DLL), CrestOptics SDCCB (serial),
   G&H Octal AOTF (`AotfLibrary.dll` via ctypes), MCL ZL300 (`Madlib.dll`), Märzhäuser Tango (`Tango_DLL`),
   IX83 (TCP to `IX83NetworkControl.exe`), IDS uEye (IDS SDK), Hamamatsu Orca (DCAM-API via ctypes, DCIMG recorder).
   Order: the ones that can be tested safely first (filter wheel, disk box, stages), lasers after, cameras last.
2. **MCP server** as a client of the hardware server (read tools, action tools with limits, plan tools).
3. **Live view**: shared-memory frame ring + image panel.
4. **UI** in the lab style, following the mockup, with the lab sample-entry window.
5. **Drift correction** redesign (with Edward), as a pluggable step on the drift camera.
6. Alerts (email/Slack) on run failure.

## Native drivers

| Driver | Module | State |
|---|---|---|
| Filter wheel (FW102C) | `drivers/thorlabs_fw102c.py` | all 6 positions tested on the rig, about 1.4 s per step |
| Sliders (ELL9, ELL6) | `drivers/thorlabs_elliptec.py` | ELL9: all 4 positions tested on the rig, under 1 s; ELL6 has its interface board but no USB yet |
| Disk box (position, motor) | `drivers/crestoptics_sdccb.py` | all 3 positions and motor on/off tested on the rig, up to 2.6 s |
| OBIS 405, 488 | `drivers/coherent_obis.py` | identity and state read from the real lasers; emission, power and mode commands not tested on the rig |
| MPB 546, 560, 642 | `drivers/mpb_vfl.py` | identity and state read from the real lasers; emission and power commands not tested on the rig |
| AOTF and its channels | `drivers/gh_octal_aotf.py` | identity read from the real box; power and on/off commands not tested on the rig |
| XY stage (Tango) | `drivers/marzhauser_tango.py` | identity, position and status read; moves not tested on the rig |
| Z stage | `drivers/mcl_madlib.py` | identity and position read; moves not tested on the rig |

A port error closes the port and the next call reopens it, so an unplugged cable doesn't need a restart.

`tools/move_test_2d.py` repeats the movement test. It moves hardware: laser keys off first.

**ELL9 sensor error.** The first move on 12 Dec failed with "sensor error". The Thorlabs app's logs on this PC show the
same error in 27 of 1022 commands since 2023, often repeating until the slider was homed or reconnected. The driver now
clears the old error, and on a sensor error homes and retries once. Two full passes since then worked without needing it,
so the recovery itself has only been tested against a fake. If it becomes frequent, suspect the slider or its cable.

`tools/check_drivers_2d.py` runs the laser, AOTF and stage drivers read-only.

**Connecting a laser switches its emission off.** For the OBIS lasers that happens before constant power is selected,
because the other order would light them at their stored set point (50 mW on the 405).

**XY position after power-off.** The Tango restarts at 0,0. The LabVIEW program saves the last position in
`LastPosition.json` and has code that reads it back at startup. Still to agree for the new software: restore the last
position, or find the end switches. The config limits only mean something once zero is at the centre of travel.

**Disk box protocol** is in `Documents\Crest Optics` (custom box: disk and motor only). `phD<rpm>` sets the speed (max 15000).
Never send `pSP...` or `GW`: they change the saved pattern positions.

**Changing channel** now turns every laser line off before any filter, slider or disk moves.

## The rig, as the devices report it (12 Dec 2026)

Read with `tools/probe_2d.py`, which only sends queries. Rerun it whenever something changes.

| Device | Link | Identity | Notes for the driver |
|---|---|---|---|
| OBIS 405 | COM19 | M180202007 | 100 mW rated; modulation source `ANALOG` |
| OBIS 488 | COM6 | M171220006 | 150 mW rated, 1 mW minimum; modulation source `MIXED` |
| MPB 546 | COM9 | 2RU-1812-5784 | set point 99.9-1100 mW, limited to 1000 |
| MPB 560 | COM11 | 2RU-1812-5792 | set point 199.9-2100 mW, limited to 1000 |
| MPB 642 | COM8 | 2RU-1811-5773 | set point 199.9-2200 mW, limited to 1000 |
| AOTF | USB | 14FBD7C60600006B | needs the 64-bit DLL in `Developer/AotfLibrary/Dll` |
| XY stage (Tango) | COM15 | 151713236 | loses its position at power-off; reported 0,0 with default limits |
| Z stage | USB | 3199 | axis 3, range 304.655 um |
| Filter wheel | COM17 | - | 6 positions, 115200 baud, commands end in CR |
| Disk box | COM16 | Crest driver 1.0.0 | 115200 baud (not 9600); disk slider `D0-2` and motor `N0/1` only, no dichroic or filter wheel |
| ELL9 slider | COM18 | 10900024 | 9600 baud; positions 0/31/62/93 mm |
| Orca | CameraLink | S/N: 301573 | C13440-20C, firmware 4.20.B, 2048 x 2048; see below |
| IDS camera | USB | 4102764580 | UI-154xLE-M, camera id 4 |

**Both OBIS lasers come up with emission enabled** (`SOUR:AM:STAT? = ON`) and follow an analog input. The driver must
switch emission off as soon as it connects, and set the power mode itself.

The OBIS lasers reported emission off once their keys were off.

Orca as found with HCImage closed (`tools/probe_orca.py`): cooler OFF, sensor 33 C, defect correction ON. The lab standard
needs defect correction OFF. The driver must set both and wait for the cooler before an experiment.

The overview camera has been taken off the rig. 
**IX83** (queried 12 Dec, no login needed: the touch panel answers queries in local mode). Units: IX3-TPC, IX3, IX83F,
U-MCZ, IX3-RFACA.2. Objective position 3, focus 0 um (bottom), near limit 10500 um for all six objectives, mirror turret
2 (`MU2`) at position 4, left port `BIL 1`; `MU1` and the right port `BIR` are not fitted. No ZDC. `FL?` got no answer.
Moving anything does need a login (`L 1,0`, then `OPE 0`).

Olympus's `msl_pm.dll` found no microscope when loaded from Python, but did from a small program with `gtlib.config` in
the same folder. So the driver needs a helper program. **The one I compiled on this PC was removed by the antivirus
(Trellix) within a minute, as "Known Malicious".** Do not rebuild it here until IT has allowed it, or use Edward's
existing `IX83NetworkControl.exe`.

## To confirm on the rig

- The AOTF levels used with 546 nm. (Filter wheel 4, "SF 569/25", and the large spiral are the usual positions.)
- Data root agreed with Edward: `E:\ImageData`. It still has to be entered in `instrument.json`.
- The ELL6 (USB serial DM00GKWZA) was given COM6, which the OBIS 488 already uses; being renumbered to COM20.
- `C:\ProgramData\LabImageCatalog\instrument.json` and the user files don't exist on this PC yet; the server
  refuses to acquire without them (use `--dev-identity` until then). Needs the image folder and instrument code.

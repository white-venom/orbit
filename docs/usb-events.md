# USB and peripheral events (`orbit.usb`)

What Orbit records when someone plugs a pen drive, USB disk, phone, keyboard, mouse, printer, camera, audio or network device into a PC, and how accurate each record is. Windows: `agent/collectors/usb.ps1`. Linux: `orbit.usb` in `agent/linux/collectors/orbit_collect.py`. Backend: `app/pc_data.py` (ingest), `app/usb_events.py` (titles). Shown on the device's Events tab (filter "USB").

## Kinds

| Kind | Meaning | Time on the event |
|---|---|---|
| `usb_connected` | plugged in while the PC was on | exact (event log or the device history Windows keeps), else the moment Orbit noticed |
| `usb_removed` | unplugged | same; a device pulled while the PC was off or asleep gets the power-on time and a window |
| `usb_at_boot` | plugged in while the PC was off, asleep or hibernating; seen when it came back | the power-on time; the real plug time is **between** `window_from` (last time Orbit looked) and `window_to` |
| `usb_unseen` | plugged in **and** removed while Orbit was not watching (agent stopped, PC rebooted) | `window_from` = plug time, `window_to` = removal time, both from Windows' device history |

Plain titles (built in `app/usb_events.py`, so wording needs no agent update): "Pen drive SanDisk Cruzer Blade 32 GB plugged in (user ravi)", "Keyboard Logitech K120 unplugged", "Storage ... was plugged in while the PC was off — seen at boot 09:02", "... while the PC was asleep — seen after sleep 13:00", "... while the PC was hibernating — seen after hibernate 13:00". Times in titles are India time. `usb_at_boot_headline()` gives the short form for any class ("Keyboard was plugged in while the PC was asleep").

## Detail fields (`DeviceEvent.detail`)

`class` (storage, phone, keyboard, mouse, printer, camera, audio, network, hub, other), `name`, `vendor`, `product`, `vid`, `pid`, `serial`, `unique_serial` (false when Windows made up the id because the device has no serial number: such a device cannot be recognised across ports), `size_bytes`, `drive`, `label`, `fs`, `user` (the signed-in user when it happened; empty at boot), `source` (`live`, `log`, `boot`, `registry`), `window_from`, `window_to` (UTC), `power_on` (only on events dated at a power-on: `boot`, `fast_startup`, `hibernate`, `sleep`; empty on rows from older agents, read as "off"). Event `key` is `usb:<kind>:<vid><pid>:<hash of device>:<minute>`; the backend keeps each key once per PC, so a re-sent event is dropped. Old 0.2.4 `usb_connected` rows (vendor / model / serial / size_gb) still display.

The item also carries `power`: `{boot_at, on_at, how, log}` = the last real boot (UTC), the power-on found since the previous run (empty on a normal minute), its kind, and whether the System log could be read (`ok`, `denied`, `missing`, `error`). It is for troubleshooting; the backend reads only `events`.

## How it works (Windows)

The collector runs every minute as SYSTEM and keeps `C:\ProgramData\Orbit\state\usb-state.json` (the devices seen last time, the last snapshot and boot time, the event-log bookmarks, the System log bookmark). One plug is reported once, by merging three layers:

1. **Event logs**, read by record-id bookmark so the original timestamp is kept: Partition/Diagnostic 1006 (storage: maker, model, serial, size; size 0 = removal), Kernel-PnP 400 / 410 / 420, DriverFrameworks-UserMode 2003 / 2100 / 2101, Security 6416 (also gives the user).
2. **The present set** (PnP): what is plugged in now against the saved set, registry arrival / removal times for the exact time.
3. **Power-on reconciliation**: after a power-on, devices present now but not in the last snapshot are `usb_at_boot` (window = last snapshot, or the power-on before, to this power-on). A stopped agent is handled the same way. Devices whose registry arrival date is newer than the last snapshot but that are gone now are `usb_unseen` (or a connected + removed pair when Orbit was watching).

**Power-on** is the latest of:

- **A real boot**: `LastBootUpTime`, converted from the PC's local time to UTC with the PC's own time zone (never re-labelled as UTC: that made every run look like a reboot on India-time PCs, an early-build bug). It counts when it is more than 5 s after the last snapshot (the value jitters by about a second between reads).
- **The System log**, read newest first back to the record read last time (a few records a minute; after a boot a few hundred, about 25 ms): Kernel-Boot 27 (`BootType` 0 = boot, 1 = **Fast Startup**, 2 = resume from hibernate), Kernel-Power 107 (resumed; state 5 = hibernate, else sleep) and Power-Troubleshooter 1 (its `WakeTime`). Matched by provider, id and named data only, so any Windows language works. **Fast Startup** (on by default on Windows 10/11: "Shut down" really hibernates the system part) and sleep / hibernate **do not change `LastBootUpTime`**, so these marks are the only way to see that the PC was off.

Marks within 3 minutes are one power-on, dated at the earliest; the strongest kind names it (boot > fast_startup > hibernate > sleep). Fast Startup is "off" in the title, like a real start. A plug counts as "while off / asleep" when its time (log record or registry arrival) is from 30 s before the power-on to 120 s after it (45 s after a sleep, because the user is already at the desk). Later plugs are normal `usb_connected` events at their own time, with the user.

Removal records logged before the power-on (or during the start) for a device that is still plugged in are shutdown noise and dropped; for a device that is gone they are kept at their log time. A device gone after a power-on is `usb_removed` at the power-on with a window, unless Windows recorded its removal well after the power-on (a removal stamped in the first 30 s after a Fast Startup / hibernate / sleep resume is the resume itself, not the real time).

Built-in devices (non-removable ports: laptop camera, built-in Bluetooth, internal hubs, root hubs) are ignored. Once a day, as SYSTEM, the collector makes sure the logs exist: enables the DriverFrameworks log, enlarges the Partition/Diagnostic and Kernel-PnP logs to 8 MB, turns on the "Plug and Play Events" audit policy (Security 6416). The result is in the item (`setup`). Without admin rights the setup is skipped and only layers 2 and 3 plus the default logs are used.

Linux: `/sys/bus/usb/devices`, `lsblk -J -b`, the kernel log (through the root part `usbklog`, written by the root timer) and the boot id; same kinds and fields.

## Accuracy limits (say these honestly)

- Plugged in **while the PC was off or asleep**: the plug time is unknown, only the window (last snapshot to power-on). The power-on time is shown.
- Plugged in **and** removed while the PC was off: no trace at all (nothing to read).
- A stick plugged within 2 minutes of the start (45 s of a wake from sleep) counts as plugged in while off.
- A device pulled out while the PC was off is dated at the power-on. If Windows logged a removal at the shutdown for it, that shutdown time is shown instead.
- **Modern Standby** laptops (S0 low power) are not treated as asleep: USB keeps working there, so a plug shows as a normal plug when the PC wakes.
- **Linux**: a suspend / resume is not detected (the boot id stays the same); a stick plugged in while a Linux PC is suspended shows as a normal plug at the resume time.
- If the System log cannot be read (`power.log` not `ok`), Fast Startup / sleep power-ons are missed: such plugs show as normal plugs at the power-on time.
- Charging-only phones (no data mode) often create no USB device and so no event.
- Cheap sticks have no serial number: `unique_serial` is false, and the same stick in another port looks like a new device.
- A device removed and re-plugged between two runs while the logs are off looks like one continuous plug.
- Admins can clear event logs or turn off the audit policy: Orbit reports `cleared` (a log's record numbers went backwards) in the item, but an alert on log clearing is a later item. The registry device history still survives a cleared log.
- Built-in card readers count as internal and are not reported when a card is inserted.
- `usb_unseen` after a reboot needs the registry history (SYSTEM); a user-mode test run has no times.

## Real-PC checks (ops lab, acceptance test)

Run on a Windows 10/11 PC with the agent installed (SYSTEM), Fast Startup on (the default), and look at the device's Events tab (USB filter) and the item's `power` field in Zabbix after each step:

1. **Normal minute, no change**: leave the PC on for 10 minutes. No USB events; `power.on_at` stays empty; `power.boot_at` is the real start time (UTC).
2. **Plug / unplug while on**: pen drive in, wait 1 min, out. One `usb_connected` and one `usb_removed`, each at its own time, with the user. Repeat 2 hours later: a second pair appears (not dropped).
3. **Shut down (Fast Startup), plug, power on**: Start > Shut down, plug the pen drive into the off PC, power on. One `usb_at_boot` "while the PC was off", `power_on` = `fast_startup`, window from the last run before the shutdown.
4. **Restart with the drive out**: unplug while off after a full shutdown (`shutdown /s /t 0`), power on. One `usb_removed` at the power-on, `power_on` = `boot`.
5. **Sleep**: Start > Sleep, plug in, wake. One `usb_at_boot` "while the PC was asleep — seen after sleep". Plug a second stick 2 minutes after the wake: a normal `usb_connected`.
6. **Hibernate** (if enabled): same as 5, "after hibernate".
7. **Plug + unplug while the agent is stopped** (stop the Zabbix agent service 5 min): one `usb_unseen` with both times.
8. **Keyboard / mouse / phone**: each shows its class; a built-in camera or Bluetooth is never reported.
9. **Daily setup**: the item's `setup.ok` shows all four flags true.
10. **Restart without any change**: no USB events at all.

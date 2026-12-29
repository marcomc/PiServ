# VNC Touchscreen Output

## Purpose

Keep VNC aligned with the desktop output shown on the physical Freenove
touchscreen.

## Current State

PiServ keeps the Raspberry Pi OS `wayvnc.service` startup path. The PiServ
oneshot `piserv-wayvnc-output.service` runs after the vendor control service
and selects Wayland output `DSI-1` through the control socket. It is tied to
both vendor VNC services so it runs again after either one restarts.

On 2026-12-29, WayVNC 0.10.2-1+rpt3 used the systemd runtime directory
`/run/wayvnc`. The old socket under `/tmp` was absent. The output list
below showed HDMI selected and the touchscreen available. Reapply the
baseline when upgrading from the old socket path, then verify the selector.

## Verify

Run:

```sh
ssh admin@PiServ.local 'sudo systemctl is-active wayvnc.service'
ssh admin@PiServ.local 'sudo wayvncctl -S /run/wayvnc/wayvncctl.sock output-list'
ssh admin@PiServ.local \
  'sudo systemctl show piserv-wayvnc-output.service -p Result --value'
```

Expected results are an active service, an output list whose `DSI-1` line starts
with `*`, and `success` from the one-shot output-selector service. The selector
is expected to be inactive after it completes because it does not use
`RemainAfterExit`.

## Apply

Reapply the project baseline:

```sh
ansible-playbook ansible/playbooks/piserv-base.yml
```

For an immediate runtime switch during diagnosis:

```sh
ssh admin@PiServ.local \
  'sudo wayvncctl -S /run/wayvnc/wayvncctl.sock output-set DSI-1'
```

## Operator Access

TigerVNC 1.16.2 is installed on the operator Mac. Its PiServ connection
acceptance test passed on 2026-07-28.

On the operator Mac, `piserv` resolves to PiServ's Tailscale hostname and
address. The direct LAN endpoints are `PiServ.local` and `<piserv-lan-ip>`,
where the placeholder means PiServ's current DHCP address.

## Direct TigerVNC Validation

The installed TigerVNC client successfully connected to PiServ through every
tested endpoint on 2026-07-28:

- Direct LAN address
- mDNS hostname: `piserv.local`
- Tailscale address
- Tailscale hostname

The certificate prompt, `admin` PAM authentication, and `DSI-1` desktop
display all passed for the tested connections.

## 2026-07-14 Incident Note

The PiServ `--output DSI-1` startup wrapper did not reliably select the
touchscreen and was removed. PiServ now leaves the vendor WayVNC startup path
unchanged and uses a separate one-shot selector after `wayvnc-control.service`
starts. It completed successfully after a plain service restart and made
`DSI-1` active without an Ansible fallback command.

The PiServ service passed direct TCP and RFB banner checks from the operator
Mac:

```sh
nc -vz -w 3 <piserv-lan-ip> 5900
```

The TCP check succeeded. A separate raw RFB read returned `RFB 003.008` with
security types `19`, `129`, and `5` while `DSI-1` was active.

The previous RealVNC Viewer was removed from the operator Mac. It was
unsupported on macOS `26.5.2`, and its current third-party-server licensing
does not fit PiServ's WayVNC service. It failed at `getaddrinfo` for
`PiServ.local` and with `System-65` for the direct LAN IP, while `piserv`
completed RFB 3.8, RA2/AES-256, and PAM authentication through Tailscale.

The iPad Viewer, macOS mDNS, and direct LAN TCP all reached PiServ
successfully. Validate TigerVNC before making any further PiServ-side change.

PiServ authentication, firewall policy, and its mDNS hostname remain
unchanged. The operator confirmed that the VNC image matches the physical
touchscreen, blue fan LEDs remain on, and the other case LEDs are off.

The vendor `wayvnc` 0.9.1-1+rpt5 process exited with `SIGSEGV` during manual
restart diagnostics. Systemd eventually recovered the service, although one
diagnostic sequence included multiple failed restart attempts. No core dump was
retained. This behavior is independent of PiServ's selector.

## Vendor Update Validation

Run this only when `apt-cache policy wayvnc` shows a candidate newer than
`0.9.1-1+rpt5`. Do not repeatedly restart the current package to monitor the
known issue.

1. Apply the WayVNC update through the normal system-update path.
2. Run the following sequence three times, waiting for each iteration to
   complete:

   ```sh
   ssh admin@PiServ.local 'sudo systemctl restart wayvnc.service'
   ssh admin@PiServ.local 'sudo systemctl is-active wayvnc.service'
   ssh admin@PiServ.local \
     'sudo systemctl show wayvnc.service -p NRestarts --value'
   ssh admin@PiServ.local \
     'sudo wayvncctl -S /run/wayvnc/wayvncctl.sock output-list'
   ssh admin@PiServ.local 'nc -z -w 3 127.0.0.1 5900'
   ```

3. Each iteration must report `active`, `0` restarts, an active `DSI-1` output,
   and successful TCP port `5900` access. Check the matching journal interval
   contains no `SIGSEGV`:

   ```sh
   ssh admin@PiServ.local \
     'sudo journalctl -u wayvnc.service --since "10 minutes ago" --no-pager'
   ```

4. When all three iterations pass, remove the related TODO item and update this
   runbook, the decision record, and changelog with the validated version. If
   any iteration fails, retain the TODO and capture the journal evidence for an
   upstream issue.

## Recovery

If the display name changes, identify the current Wayland outputs with:

```sh
ssh admin@PiServ.local \
  'sudo -u admin env XDG_RUNTIME_DIR=/run/user/1000 WAYLAND_DISPLAY=wayland-0 wlr-randr'
```

Update `base_vnc_output` in the PiServ playbook only after confirming the
replacement output is the physical touchscreen.

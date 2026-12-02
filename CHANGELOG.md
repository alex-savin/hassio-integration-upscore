# Changelog

## 0.1.2 — 2026-12-02

- Legrand and EcoFlow UPSes show their brand (as UPS Core 0.13.0 knows it).
- An APC's model is named without the firmware it appends to it ("Back-UPS
  XS 1500G", not "Back-UPS XS 1500G FW:866.L8 .D USB FW:L8"): UPS Core
  0.13.3's `model`, or the product cut the same way from an older node.

## 0.1.1 — 2026-12-01

- Each UPS's brand is its manufacturer: CyberPower, APC, Eaton... (from
  UPS Core 0.12.3, or by the UPS's USB vendor ID), not what it reports
  ("CPS").
- Each UPS's device is named with the node it is plugged into, such as
  "CP1500PFCLCDa (srv-a)", so two UPSes of one model no longer share a
  name (or entity IDs ending in `_2`). Existing entity IDs are kept.
- The hosts the UPSes feed are an option, off by default: the UPSes alone.
  Turned off, their devices are removed; Configure, Show the hosts brings
  them back.

## 0.1.0 — 2026-12-01

- The first version: every UPS of a UPS Core cluster as a device with its
  readings, flags, self-tests and beeper; an event entity per UPS and
  `upscore_event` on the bus; each host's power and state. Found by
  zeroconf and through the UPS Core app; pushed over the node's event
  stream.

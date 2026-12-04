# Changelog

## 0.5.1 — 2026-12-04

- The battery's verdict knows a UPS without a battery: "replace", and its
  repair says "the UPS reports no battery connected" (UPS Core 0.17.0).
- The "Battery health" sensor's attributes carry `replaced_at`: when the
  battery was last marked new in UPS Core's console (UPS Core 0.17.0).
- The UPSes' devices are looked up the way Home Assistant asks from
  2026.11 on (`async_get_device_by_identifier`); the old call warned and
  stops working in 2027.8.

## 0.5.0 — 2026-12-03

- Each UPS gets a "Learned runtime" sensor (UPS Core 0.16.0 on the UPS's
  node): the runtime its battery gave on its last deep discharge (a deep
  self-test, or an outage that ran it low), at the present load, in
  minutes. The "Runtime" sensor stays the UPS's own estimate, which
  assumes a new battery. Unknown until the node has learned one; which
  discharge it came from (`self_test`, `learned_at`) and its load
  (`load_w`) as attributes. A node upgraded while Home Assistant runs
  gets the sensor then.

## 0.4.0 — 2026-12-03

- Each UPS's battery gets a verdict, as a "Battery health" sensor: good,
  watch, replace, or unknown until something says (UPS Core 0.15.0 on the
  UPS's node: the UPS's replace flag, its last self-test, and the wear
  measured over outages; why, and the wear, as attributes). A node
  upgraded while Home Assistant runs gets the sensor then.
- A battery to watch or replace raises a repair (Settings, Repairs)
  naming the UPS and why: a warning for watch, an error for replace. It
  changes with the verdict and goes once the battery is judged good again.

## 0.3.0 — 2026-12-02

- Entity IDs begin with `upscore_`. A UPS's: its node, its model, then
  the entity's name, `sensor.upscore_srv_a_cp1500pfclcd_charge`; a second
  UPS of the same model on that node, `..._srv_a_cp1500pfclcd_2_charge`.
  The cluster's: `sensor.upscore_home_power_upses_on_battery`. This names
  new entities;
  ones Home Assistant already has keep their IDs, as it always keeps them.
  Its "Recreate entity ID" gives an entity the new one; automations that
  name the old one then need the new.

## 0.2.0 — 2026-12-02

- Only the cluster and its UPSes: nodes no longer get devices of their
  own (they had no entities). Each UPS's device is under the cluster's
  and keeps the node in its name, "CP1500PFCLCD (srv-a)", and in a new
  diagnostic sensor, Node. The old node devices are removed when the
  integration starts.
- The cluster's device (a service now, as in the MQTT Core and DNS Core
  integrations) shows the cluster: UPSes, UPSes on battery, Members alive,
  Members and Leader, and Shared settings, a problem while a live member's
  settings are out of sync or have diverged (which members, as an
  attribute). Without a cluster, the members' figures are unavailable.

## 0.1.3 — 2026-12-02

- A node renamed (UPS Core 0.14.1 renames it while it runs) keeps its
  device: the device takes the new name, and its UPSes' devices are named
  with it ("CP1500PFCLCD (srv-b)") and stay under it, without a reload.
  Each node's device is now known by its node ID as well as its name. Entity
  IDs are kept, as Home Assistant always keeps them; their names follow the
  device's. A node renamed before this version left its old device behind:
  remove it from the device's page.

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

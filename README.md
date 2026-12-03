# UPS Core for Home Assistant

A Home Assistant integration for UPS Core: every UPS of a UPS Core
cluster, pushed to Home Assistant the moment it changes, with what each
host draws, the cluster's events, and the UPSes' self-tests and beeper.

## What you get

- **A device per UPS** of the cluster, named with the node it is plugged
  into ("CP1500PFCLCD (srv-a)"): its state, charge, runtime, load, power,
  voltages, frequencies and temperature; mains, low battery, charging,
  replace battery, overload and its connection; buttons for its self-tests
  and for silencing its alarm, and a beeper switch where the UPS has one;
  its node, as a diagnostic sensor; its battery's health, good, watch or
  replace (UPS Core 0.15.0), with a repair in Settings, Repairs while it is
  watch or replace; and a learned runtime (UPS Core 0.16.0), what its
  battery gave on its last deep discharge at the present load, where the
  UPS's own runtime assumes a new battery. Watts the UPS does not measure
  (load x its rating) are marked `estimated`.
- **The cluster** (a service, the UPSes' devices under it): how many UPSes
  it watches and how many are on battery, how many members are alive, its
  members and leader, and whether every live member shares its settings.
  Nodes have no device of their own.
- **An event entity per UPS**, and every event of the cluster on Home
  Assistant's bus as `upscore_event` (mains lost and back, the battery, a
  self-test's result...), for automations.
- **A device per host** of the cluster's rules: what its BMC reads it
  draws, and whether it is on.
- **Push, not polling:** the integration follows the node's event stream
  (`local_push`) and resumes it without losing events after a dropped
  connection; the hosts and members are read once a minute.

## Setting it up

Settings, Devices and services, Add integration, UPS Core. Home Assistant
finds UPS Core nodes on the network (zeroconf) and the UPS Core app on its
own host (the Supervisor). Give one node's address and its admin's user
and password: they are used once to make an API token for Home Assistant
(it reads the UPSes, hosts, events and members, and runs the self-tests and
the beeper) and never stored. One entry follows the whole cluster.

UPS Core serves plain HTTP for now: keep it on a network you trust.

## Requirements

- UPS Core 0.12.0 or later.
- Home Assistant 2026.11 or later.

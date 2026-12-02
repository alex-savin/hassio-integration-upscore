# Changelog

## 0.1.0 — 2026-12-01

- The first version: every UPS of a UPS Core cluster as a device with its
  readings, flags, self-tests and beeper; an event entity per UPS and
  `upscore_event` on the bus; each host's power and state. Found by
  zeroconf and through the UPS Core app; pushed over the node's event
  stream.

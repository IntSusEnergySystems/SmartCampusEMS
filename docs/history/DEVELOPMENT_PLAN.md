# Smart Campus EMS — Development Plan

Living roadmap for the homemade Pi-side EMS in `EMS/`.  
Eniris reference material lives in `eniris/` and is out of scope here.

## Goals

1. **Replace Eniris locally** for B49 (and later B52): read SMA inverter + site meter over Modbus TCP, publish to Smart Campus MQTT.
2. **Resilient operation** on `<PI_B49>`: systemd auto-restart, SQLite spool when offline, per-device fault isolation.
3. **Control path** for SMA (power limit, battery discharge, restore) via MQTT commands — CLI/MQTT only for now.
4. **Shared contracts** with server/website agents: topic names, JSON payloads, channel keys (`sma_b49`, `eem_b49`).

## Architecture (summary)

```
Modbus TCP (LAN)          Smart Campus EMS (Pi)              MQTT TLS :8883
10.0.0.41 SMA  ──┐       ┌─────────────────────┐           smartcampus/<site>/telemetry
10.0.0.11 EEM  ──┼──────►│ collector loop      ├──────────►  smartcampus/<site>/command (sub)
                 │       │ drivers + spool     │◄──────────  smartcampus/<site>/command/feedback
                 │       └─────────────────────┘
                 │              │ SSH fallback (optional JSONL)
                 └──────────────┘
```

- **Config:** `config/config.yaml` (gitignored) + `config/devices.<site>.yaml`
- **Drivers:** `sma_tripower`, `eem_ma371` — raw socket Modbus per `docs/`
- **Transport:** MQTT primary; SSH append-only fallback
- **Spool:** `data/spool.sqlite` — replay on reconnect

## Status legend

| Symbol | Meaning |
|--------|---------|
| ✅ | Done in repo |
| 🚧 | In progress |
| 📋 | Planned |
| ⏸ | Blocked / external dependency |

## Done

- ✅ Package layout `src/smartcampus_ems/` with `python -m smartcampus_ems`
- ✅ Raw-socket Modbus helpers (`read_holding`, `write_u32`, `val32`, `tag`, `f32_lo_hi`)
- ✅ SMA Tripower driver — full B49 channel set + control actions (`power_limit`, `battery_discharge`, `restore`)
- ✅ EEM-MA371 driver — instantaneous + energy totals
- ✅ MQTT transport (TLS 8883, QoS 1, auto-reconnect, command subscription)
- ✅ SSH fallback transport (best-effort JSON lines)
- ✅ SQLite spool for offline telemetry
- ✅ Device registry: `config/devices.b49.yaml`, stub `devices.b52.yaml`
- ✅ Sample config + gitignore for secrets/spool
- ✅ systemd unit `smartcampus-ems.service`, `install_pi.sh`, `update.sh`
- ✅ Eniris demo moved to `eniris/mqtt_demo_25-03-21/` (reference)
- ✅ README differentiation Eniris vs Smart Campus EMS

## TODO / Next

### Site onboarding

- 📋 **B52:** fill `devices.b52.yaml` IPs after on-site survey; route via EWON or local LAN
- 📋 Verify Pi can reach B52 devices from university network (VPN / EWON port forward)

### Devices

- 📋 Additional SMA sites / SolarEdge (Modbus 1502 on EWON)
- 📋 EV chargers (Autel via Eniris showed group-level policies — evaluate direct integration)
- 📋 Battery capacity / SOC semantics — **capacity unknown** on B49; only inverter-reported SOC %

### Server / website (orchestrator)

- 📋 MQTT subscriber on `smartcampus/<site>/telemetry` → time-series store / dashboard
- 📋 Command publisher UI/API on `smartcampus/<site>/command`
- 📋 Ingest handler for SSH fallback JSONL (if enabled)
- 📋 Broker credentials provisioning for Pi (`config.yaml`)

### Robustness & ops

- 📋 TLS cert pinning (optional `mqtt.ca` in config)
- 📋 Retention / downsampling policy on server
- 📋 Alerting (interlock codes, device offline, spool backlog)
- 📋 Metrics: last successful poll per device, spool depth
- 📋 Eniris coexistence runbook: disable Eniris Modbus writes before Smart Campus control

### Control & product

- 📋 Web command UI (power limit slider, discharge setpoint)
- 📋 Command authorization / audit log on server
- 📋 Rate limiting on SMA writes

## Assumptions & caveats

- **Battery:** SMA reports SOC % and charge/discharge power; **nameplate kWh capacity is not read** — server should not infer energy without configuration.
- **Eniris conflict:** External setpoints and concurrent Eniris polling can override Pi commands; manual `%` mode is the verified reliable limit path.
- **EEM:** Read-only; positive P = import, negative P = export.
- **Poll default:** 60 s (configurable via `poll_interval_s`).

## References

| Document | Content |
|----------|---------|
| `docs/B49_local_network.md` | B49 LAN inventory; SMA registers, control sequences |
| `docs/EEM_MA371_modbus.md` | Phoenix meter tables 0x8000 / 0x8100 |
| `EMS/README.md` | Runbook, MQTT topics |
| `eniris/` | Legacy Eniris MQTT demo |

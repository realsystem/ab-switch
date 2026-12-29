# ab-switch

Layer-1 A/B failover for PoE IP cameras: relays move each camera's 8 conductors between an HP 2920-48G-PoE+
(primary, `NC`) and a Dell PowerConnect 5548P (cold standby, `NO`). An ESP32-C3 with W5500 Ethernet drives
them; a Python script does the break-before-make sequence.

**8 channels is the base build**; 4 and 16 are options. Channels carry 15 W (802.3af) or 30 W (802.3at); the
Dell standby gives at most 15.4 W per port. The board switches whenever told to: it does not sense PoE.

**Status: not built or tested on hardware.** See "What has been checked".

**Read [the findings](docs/01-hardware-review.md#1-changes-to-the-baseline-design) before ordering parts.**

| Path | Content |
|---|---|
| `docs/01-hardware-review.md` | design review, pin map, schematic, layout rules, failure behaviour |
| `docs/02-switch-parity.md` | HP vs Dell configuration checklist |
| `docs/03-bench-test.md` | tests before racking |
| `firmware/` | ESPHome configs: 8 channels (base), 4, 16 (generated) |
| `hardware/` | netlists and BOM CSVs: 8 channels (base), 4, 16 (generated) |
| `docs/04-bom.md` | bill of materials for all three sizes (generated) |
| `failover/` | `abswitch.py` and example config |
| `tools/generate.py` | generator for any size up to 16 |

## Firmware

    cp firmware/secrets.yaml.example firmware/secrets.yaml   # edit it
    esphome run firmware/cam-ab-8ch.yaml                     # or -4ch / -16ch; first flash over USB
    python3 tools/generate.py -n 12                          # other sizes

Home Assistant uses the native API. MQTT is optional: add `packages: [!include mqtt.yaml]` and the
`mqtt_*` secrets. REST (digest auth), used by the script:

    GET  /text_sensor/Camera%20Path            primary | standby | mixed
    POST /switch/All%20Cameras%20Standby/turn_on

Relay commands act at once, powered or not.

## Failover

    sudo apt install snmp ffmpeg                  # snmpset/snmpget; ffprobe is optional
    python3 -m venv .venv && .venv/bin/pip install -r failover/requirements.txt
    cp failover/config.example.yaml failover/config.yaml   # edit; passwords go in env variables
    export ABSW_WEB_PASSWORD=... ABSW_HP_PASSWORD=... ABSW_DELL_PASSWORD=... PDU_COMMUNITY=...
    A=".venv/bin/python failover/abswitch.py -c failover/config.yaml"
    $A dry_run failover
    $A failover_to_5548p            # --auto-rollback if the HP is known good
    $A rollback_to_2920
    $A status
    $A switch standby               # relays only: no PDU, switch or Frigate checks
    $A verify_standby               # boots the Dell, checks its config, powers it off

Run it from a host on the always-on switch.

`failover_to_5548p` still cuts power first, to spare the contacts; `switch` does not.

Sequence: preflight, primary PoE off, standby PoE off, wait at least 5 s, move relays (100 ms stagger),
standby on, then check management, PoE, Frigate `camera_fps` and each camera's MAC on its expected port
and VLAN. If the source will not power off or the relays do not move, cameras stay on the source switch.

| Exit | Meaning |
|---|---|
| 0 | done |
| 1 | refused or aborted; cameras on the source switch |
| 2 | switched, but verification failed |
| 3 | state unknown; check by hand |

## What has been checked

| Item | State |
|---|---|
| `esphome config`, 4/8/16 channels and MQTT, ESPHome 2026.12.3 | passes |
| `esphome compile` | **not run** (toolchain download blocked where this was written) |
| Script logic with simulated switches, PDU, controller, Frigate | 23 tests pass: `pytest tests` |
| Switch CLI commands and output parsing on real HP and Dell | **not run** |
| APC SNMP OIDs | as used on an AP7930 in `realsystem/homelab`; not run from this script |
| Relay pin numbers, PoE pairs on the 5548P | **verify** (docs/01, docs/03) |

This repository is public: keep `config.yaml` and `secrets.yaml` out of it (both are git-ignored).

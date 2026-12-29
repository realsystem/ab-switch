# Bench test plan

Run in order on the bench, one channel first, then all 8 (or 4 / 16). Do not rack the board until every step passes.
Equipment: multimeter, both switches, one spare camera, a 30 W PoE+ load, two PCs with gigabit NICs, inline PoE tester,
thermal camera or thermocouple, bench 5 V supply with current readout.

## A. Unpowered (no switches connected)

| # | Test | Pass |
|---|---|---|
| A1 | Visual check; coil and clamp diode polarity | matches netlist |
| A2 | Continuity `J_CAM` pin n to `J_PRI` pin n, n = 1..8 | under 1 ohm, all 8 |
| A3 | `J_CAM` to `J_SBY`, all 8 | open |
| A4 | Every pin against every other pin on the same jack, and `J_PRI` to `J_SBY` | open |
| A5 | Any jack pin to logic GND, +5 V, chassis | open (above 10 Mohm) |

## B. Relays powered, still no switches

| # | Test | Pass |
|---|---|---|
| B1 | Boot the controller | all relays released, path `primary` |
| B2 | Turn on "All Cameras Standby"; repeat A2/A3 | now `J_SBY` closed, `J_PRI` open |
| B3 | Coil voltage with all on | 4.5 V or more |
| B4 | Lower the supply until a relay drops | drop-in still works at 4.75 V |
| B5 | Unplug 5 V; unplug the controller; reboot it | all return to `primary` |
| B6 | Unplug its network for 30 minutes while on standby | no reboot, relays hold |
| B7 | Stop Home Assistant / leave no API client for 30 minutes | no reboot |

## C. PoE

| # | Test | Pass |
|---|---|---|
| C1 | On **each** switch, measure which pairs carry voltage with a tester | record it (HP expected 1-2 / 3-6; Dell not confirmed) |
| C2 | 15 W (802.3af) camera through the board on primary, then standby | powers up on both |
| C3 | 30 W (802.3at) load on primary | negotiates PoE+, full power for 1 hour, no PoE faults |
| C4 | Same 30 W load on standby | record what the Dell delivers (15.4 W limit) or test the injector path |
| C5 | Highest-draw camera, IR on, 1 hour | draw within budget |

## D. Link speed and integrity

For each channel, each path, each switch:

| # | Test | Pass |
|---|---|---|
| D1 | Gigabit PC pair, 1 m cords | negotiates 1000 full |
| D2 | Same with the real longest run (or an equal length) | negotiates 1000 full |
| D3 | `iperf3` both directions, 10 minutes | 900 Mbit/s or more |
| D4 | Switch port CRC/error counters after D3 | 0 |
| D5 | Force 100 full | links, 0 errors |
| D6 | Traffic on neighbouring channels at once | still 0 errors |
| D7 | Cable certifier, if you can borrow one | Cat5e channel pass, note the margin |

A link that falls back to 100M usually means pair 4-5 or 7-8 is wrong or poorly routed.

## E. Thermal

All channels energised for 4 hours in the closed enclosure with cameras or 30 W loads drawing power.

| # | Point | Pass |
|---|---|---|
| E1 | Relay bodies, driver, regulator | under 60 C and no more than 30 K above ambient |
| E2 | Coil voltage hot; release and re-energise | every relay pulls in |

## F. Live and cold switching (real switches, PDU, script, Frigate)

| # | Test | Pass |
|---|---|---|
| F0 | Live switching: 30 W load on one channel, `switch standby` / `switch primary`, 500 cycles, 10 s apart | every cycle powers up; contact resistance after is under 1 ohm; no PoE fault latched on either switch |
| F1 | `dry_run failover` and `dry_run rollback` | no errors, nothing switches |
| F2 | 1 failover + 1 rollback, watched | exit 0; record camera recovery time |
| F3 | 50 cycles in a loop, stop on non-zero exit | 50 of 50 |
| F4 | 72 hours on standby | no camera gaps in Frigate |
| F5 | PDU command that fails (wrong community) | aborts, relays not moved |
| F6 | Unplug the controller's network before a failover | refuses at preflight |
| F7 | Unplug one camera from the Dell side port | exit 2, camera named |
| F8 | Primary switch already dead (unplug it) | failover still completes |
| F9 | After F3, repeat A2 resistance on every contact | under 1 ohm |

Do F0 before anything valuable is connected. After racking, repeat F1 and F2, then quarterly.

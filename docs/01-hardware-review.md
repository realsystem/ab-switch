# Hardware and schematic review

Status: design review from datasheets and vendor documents. Nothing here has been built or measured.

Base build: **8 channels**. 4 and 16 are options. Every channel carries 802.3af (15 W) or 802.3at (30 W).
The board switches on command and does not sense or depend on PoE.

## 1. Changes to the baseline design

| # | Finding | Effect if unchanged | Change |
|---|---------|---------------------|--------|
| 1 | DS4E-M-DC5V is obsolete ([DigiKey](https://www.digikey.com/en/products/detail/panasonic-industry/DS4E-M-DC5V/570751)). | You design a board around old stock. | 4 x TX2-5V (DPDT) per channel, one relay per pair. |
| 2 | A ULN2803A drops about 1 V or more. With two DS4E coils (160 mA) on one output the coil sees about 3.7-3.9 V of 5 V; the relay's must-operate voltage is 3.5 V. | Works on the bench, fails warm or with a sagging supply. | TBD62083A (DMOS, same pinout). |
| 3 | HP switches put PoE on pins 1-2 and 3-6, the "data" pairs ([HPE](https://support.hpe.com/hpesc/public/docDisplay?docId=sf000049265en_us&docLocale=en_US)), not 4/5/7/8. At 1000BASE-T all four pairs carry data. | Wrong assumptions in testing and fault finding. | Treat all four pairs as data and possibly power. All 8 are switched, so the wiring is unaffected. |
| 4 | ESPHome's `api:` reboots the board after 15 min without a client ([docs](https://esphome.io/components/api/)). | Relays fall back to the primary switch while it is off: all cameras dark. | `reboot_timeout: 0s`. |
| 5 | Baseline drives a relay from GPIO8, a strapping pin. The driver input loads it, which can block serial download mode. The C3 also has too few safe pins for 8 or 16 channels. | Unreliable flashing; no room to grow. | MCP23017 on I2C drives all channels. |
| 6 | Cameras reach the NVR through a switch. | With the HP off, the NVR, controller or PDU may be unreachable. | Those three sit on the always-on switch (ICX6450), which has an uplink to both camera switches. |

**Check before using the 5548P as a cold standby:** `realsystem/homelab` records a 10G DAC from
`k3s-worker-1` to the 5548P (`te2/0/2`, `proxmox/ansible/guest-prep.yml`). If that link is live,
powering the 5548P off cuts it. Move the link, or set `standby.power.method: poe`.

## 2. Contacts and PoE ratings

| | 802.3af | 802.3at |
|---|---|---|
| Max current per pair set | 350 mA | 600 mA |
| Per contact (two conductors share) | 175 mA | 300 mA |
| PSE voltage | 44-57 V DC | 50-57 V DC |

- TX2-5V: 2 A at 30 V DC resistive, 220 V DC max switching, gold-clad, 10 uA / 10 mV minimum load
  ([Panasonic](https://industry.panasonic.eu/pd-374523/relays/relays/signal-relays-2a-or-less/tx-relays/tx2-5v)).
  Carrying PoE is well within rating.
- **Switching live:** the board has no interlock, so a relay may open while delivering PoE. Panasonic gives
  1 A as the maximum TX relay switching current at 60 V DC, resistive
  ([technical information](https://industry.panasonic.eu/storage/custom-upload/Components/Relays/technical_information_relay_en.pdf)).
  A 30 W port is 0.3 A per contact, 0.6 A if one contact of the pair opens last: inside the limit.
  A real PoE load is not purely resistive and live switching wears contacts, so test it (bench F) and let
  the script cut power first for routine failovers.
- Use the standard contact (TX2), not the AgPd `-1` version (1 A).
- The 5548P gives at most 15.4 W per port (802.3af), and without the MPS-600 supply that is on 24 ports
  ([Dell](https://i.dell.com/sites/content/shared-content/data-sheets/en/documents/powerconnect-5500-series-spec.pdf)).
  A 30 W camera works on the HP but may not on the Dell. The board passes either; the Dell limits it. For
  such a camera, put a PoE+ injector between its Dell port and `J_SBY` (PoE off on that port, injector on a
  standby PDU outlet), or accept reduced operation. Mark it `watts: 30` in the config until you do.

## 3. Coil drive and power

TX2-5V: 178 ohm, 28 mA, 140 mW, picks up at 75 % of nominal (3.75 V). A ULN2803A at 112 mA leaves about
4.0 V, still a thin margin. The TBD62083A leaves about 4.7 V. (TI also lists the ULN2803A as
discontinued in favour of the ULN2803C.)

| Channels | Relays | Coil current, all on | 5 V supply |
|---|---|---|---|
| **8 (base)** | 32 | 0.9 A | 2 A |
| 4 | 16 | 0.45 A | 2 A |
| 16 | 64 | 1.8 A | **4 A** |

The DS4E design would need 2.6 A for coils alone at 16 channels.

- Driver pin 9 to GND, pin 10 (clamp common) to +5 V coil rail.
- Coil current returns driver GND -> supply negative on its own wide trace. Join it to logic ground at
  one point, at the supply.
- 100 nF at every IC, 470 uF bulk on the coil rail, 10 uF + 100 nF at the W5500 and the ESP32 module.
- Power the ESP32 board and W5500 from the same 5 V supply through their own 3.3 V regulator (500 mA or more).
  Coils never run from the ESP32 board's regulator or USB.
- TX relays are polarised: observe coil polarity.
- The 5 V supply goes on an always-on, UPS-backed outlet. If it fails, relays release to primary.

## 4. Controller pin map (ESP32-C3)

| GPIO | Use | Note |
|---|---|---|
| 0 / 1 | I2C SDA / SCL | 4.7k pull-ups to 3.3 V |
| 2 | W5500 MISO | strapping: 10k pull-up (ESPHome warns about it; expected) |
| 3 / 4 | W5500 INT / RST | |
| 5 | unused | |
| 6 / 7 / 10 | W5500 CLK / MOSI / CS | 10k pull-up on CS |
| 8 | unused | strapping: 10k pull-up (DevKitM-1 also has its LED here) |
| 9 | BOOT button | strapping |
| 18 / 19 | USB | flashing and logs |
| 20 / 21 | unused | UART; 21 prints at boot |

MCP23017 (address 0x20): channel 1-8 = GPA0-7, channel 9-16 = GPB0-7. Its pins are inputs at power-on, so
relays stay released. Confirm the driver inputs stay low then, or add 100k pull-downs.

A WROOM-32 works too: change the pins in `tools/generate.py`. For more than 16 channels add a second
MCP23017 (0x21) and extend the generator.

## 5. Schematic

Netlists, one row per pin: `hardware/netlist-8ch.csv` (base), `-4ch`, `-16ch`. 4 channels uses U2 only;
16 adds a second driver (U3) and the MCP23017's port B.

Each channel has three jacks: `J_CAM` (patch panel), `J_PRI`, `J_SBY`, and four relays.

| Relay | Pole 1 | Pole 2 |
|---|---|---|
| Ka | pin 1 | pin 2 |
| Kb | pin 3 | pin 6 |
| Kc | pin 4 | pin 5 |
| Kd | pin 7 | pin 8 |

`COM` = camera, `NC` = primary (HP), `NO` = standby (Dell). The netlist uses TX2 pin numbers
(coil 1/12, COM 4/9, NC 3/10, NO 5/8). **Check them against the datasheet drawing before layout**; I could
not retrieve the drawing.

## 6. PCB layout

- 4 layers. Route each pair as a coupled 100 ohm differential pair; get width and gap from your fab's stackup.
  Match within a pair to 0.5 mm.
- Keep jack - relay - jack short and direct. Keep any untwisted or uncoupled part at 15 mm or less.
- Keep pairs apart by at least 3 x the intra-pair gap. No vias if it can be done; same count on both wires if not.
- **Cable-side copper must stay isolated from logic and chassis** (Ethernet expects 1500 Vrms). No ground or
  power plane under the jacks, relay contacts or pairs; at least 2 mm from coil/logic copper.
- Between nets of different ports or switches, 0.6 mm or more (IPC-2221 external uncoated, 51-100 V).
- Trace width 0.25 mm or more on 1 oz copper is ample for 300 mA.
- Shielded jacks: tie shields to chassis, not to logic ground.
- Relays are not rated as Cat5e/Cat6 parts. Gigabit through this board is proven only by the bench test.
  Orient neighbouring relays per the datasheet spacing note to limit magnetic interaction.
- The board adds two connections and a patch cord to each link; keep the whole run within 100 m.
- 1U: 8 channels (24 jacks) is comfortable; 16 channels needs all 48 jack positions, so consider two units.

## 7. Failure behaviour

| Event | Result |
|---|---|
| Relay command while ports are powered | The relays switch. Cameras lose power briefly and restart on the other switch. |
| 5 V coil supply lost | Relays release to primary. Cameras go dark if the primary is off. |
| Controller reboot, power loss or OTA update while on standby | Same: relays release. `abswitch.py status` reports the mismatch. Do not update firmware while on standby. |
| Controller loses network | Relays hold. |
| Controller crashes | The MCP23017 holds its outputs until the watchdog restarts the ESP32, which then releases them. |
| PDU outlet restores power to the primary during standby | Harmless: its contacts are open. Still set outlets to stay off after a power cut. |

The fail-safe therefore means "back to the HP", which is safe only while the HP is healthy. If the HP is
dead for good, move camera patch cords to the 5548P by hand rather than rely on the relays staying energised.

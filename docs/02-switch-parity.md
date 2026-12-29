# Switch configuration parity: HP 2920-48G-PoE+ vs Dell 5548P

Fill in the middle columns from the HP (the source of truth), then match the Dell. CLI lines are
examples: confirm syntax with `?` on your firmware. None were run on your switches.

## Topology first

    HP 2920  ----trunk----+
                          +---- ICX6450 (always on) ---- NVR, controller, PDU mgmt, script host
    Dell 5548P --trunk----+

Nothing needed for a failover may sit behind the HP or the Dell. Test by powering each off and pinging
the NVR, controller, PDU and both uplink partners.

## Checklist

| Item | Check | HP 2920 | Dell 5548P |
|---|---|---|---|
| VLAN IDs and names | camera and management VLANs exist on both | `show vlans` | `show vlan` |
| Camera access ports | same untagged VLAN per mapped port | `show vlans ports 1 detail` | `show interfaces switchport gigabitethernet 1/0/1` |
| Uplink trunk | same tagged VLANs, same native VLAN, also allowed on the ICX side | `show vlans ports <uplink> detail` | `show interfaces switchport ...` |
| LAG | LACP on both ends, or none on both | `show trunks`, `show lacp` | `show interfaces port-channel` |
| STP mode | RSTP/MSTP compatible with the ICX; same MST region if MSTP | `show spanning-tree` | `show spanning-tree` |
| Root bridge | neither camera switch can become root | priority | priority |
| Edge ports | camera ports are edge/portfast (avoids about 30 s of blocking) | `spanning-tree 1-8 admin-edge-port` | `spanning-tree portfast` |
| BPDU guard | on edge ports on both, or neither | | |
| PoE enabled | camera ports | `show power-over-ethernet brief` | `show power inline` |
| PoE budget | sum of camera maximums fits; cameras over 15.4 W need a plan on the Dell (injector or reduced operation) | | |
| PoE priority | same order | | |
| IGMP snooping | same, if cameras use multicast | `show ip igmp` | `show ip igmp snooping` |
| Port security, 802.1X, MAC limits | none that would block a moved camera | | |
| DHCP snooping / ARP protection | uplink trusted on both | | |
| Addressing | cameras keep IPs: DHCP server and gateway reachable through the Dell's trunk | | |
| QoS, jumbo MTU | match if used | | |
| Management | static IP, SSH enabled, NTP, syslog | | |
| Saved config | survives a power cycle | `write memory` | `copy running-config startup-config` |
| Firmware and config backup | stored off the switch | `show flash` | `show version` |

## Example baseline (VLAN 20 = cameras)

HP:

    vlan 20 untagged 1-8
    vlan 20 tagged <uplink>
    spanning-tree 1-8 admin-edge-port

Dell:

    vlan database
     vlan 20
    exit
    interface range gigabitethernet 1/0/1-8
     switchport mode access
     switchport access vlan 20
     spanning-tree portfast
     power inline auto
    exit
    interface gigabitethernet 1/0/<uplink>
     switchport mode trunk
     switchport trunk allowed vlan add 20
    exit

Put the lines that must exist into `standby.required_config` and run `abswitch.py verify_standby` monthly
and after any HP change. A cold standby drifts.

## Port map

| Camera | Channel | HP port | Dell port | VLAN | MAC | Class / max W |
|---|---|---|---|---|---|---|
| | 1 | | | | | |

## Dell 8132 (on demand)

No PoE, so it is never a camera switch. If it joins this network when powered on:

- Give it a high STP priority number so it cannot take over as root.
- Allow only the VLANs it needs on its trunk.
- Confirm its boot does not cause a topology change that interrupts camera or NVR ports (edge ports set).
- Keep NVR and controller paths independent of it.

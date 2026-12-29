"""Offline tests with a fake controller, PDU, switches and Frigate. No hardware."""
import copy
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "failover"), str(ROOT / "tools")]
import abswitch as ab  # noqa: E402
import generate  # noqa: E402

CFG = ab.load(ROOT / "failover" / "config.example.yaml")


class Rack:
    """Simulated rack. Records every action and any relay move made with PoE present."""

    def __init__(self):
        self.outlets = {3: True, 4: False}
        self.poe_enabled = {"primary": True, "standby": True}
        self.path = "primary"
        self.events, self.now = [], 0.0
        self.fail, self.hot_switched = set(), False

    def powered(self, side):
        return self.outlets[3 if side == "primary" else 4] and self.poe_enabled[side]

    def sleep(self, s):
        self.now += s


class Ctl:
    def __init__(self, r): self.r = r
    def path(self): return self.r.path
    def uptime(self): return 1000.0

    def move(self, side):
        self.r.events.append(f"move {side}")
        self.r.hot_switched |= self.r.powered("primary") or self.r.powered("standby")
        if f"move {side}" in self.r.fail:
            return  # command accepted, relays do not follow
        self.r.path = side


class Pdu:
    def __init__(self, r): self.r = r
    def state(self, o): return "on" if self.r.outlets[o] else "off"

    def set(self, o, on):
        self.r.events.append(f"outlet {o} {'on' if on else 'off'}")
        if f"outlet {o} {'on' if on else 'off'}" not in self.r.fail:
            self.r.outlets[o] = on


class Switch(ab.Switch):
    def __init__(self, r, side):
        super().__init__(CFG[side])
        self.r, self.side = r, side

    def reachable(self): return self.r.outlets[3 if self.side == "primary" else 4]
    def poe_report(self): return "ok"
    def missing_config(self): return []

    def set_poe(self, ports, on):
        self.r.events.append(f"poe {self.side} {on} {ports}")
        self.r.poe_enabled[self.side] = on

    def mac_table(self, vlan):
        return "\n".join(f" {vlan}  {c['mac']}  {self.port_token(c[self.side + '_port'])}  dynamic"
                         for c in CFG["cameras"] if c["name"] not in self.r.fail)


class Frigate:
    def __init__(self, r): self.r = r
    def rtsp_ok(self, camera): return True

    def fps(self):
        live = self.r.powered(self.r.path)
        return {c["name"]: 5.0 if live and c["name"] not in self.r.fail else 0.0
                for c in CFG["cameras"]}


def make(rack, cfg=CFG):
    return ab.Failover(cfg, Ctl(rack), Pdu(rack), {s: Switch(rack, s) for s in ab.SIDES},
                       Frigate(rack), sleep=rack.sleep, clock=lambda: rack.now)


def failover(r): return make(r).transfer("primary", "standby")


def test_failover_is_break_before_make():
    r = Rack()
    assert failover(r) == ab.OK
    assert r.events == ["outlet 3 off", "outlet 4 off", "move standby", "outlet 4 on"]
    assert not r.hot_switched and r.path == "standby" and r.now >= 10


def test_rollback():
    r = Rack()
    failover(r)
    r.events.clear()
    assert make(r).transfer("standby", "primary") == ab.OK
    assert r.events == ["outlet 4 off", "outlet 3 off", "move primary", "outlet 3 on"]
    assert not r.hot_switched


def test_dry_run_changes_nothing():
    r = Rack()
    assert make(r).transfer("primary", "standby", dry_run=True) == ab.OK
    assert r.events == []


def test_second_failover_does_not_cycle_power_or_relays():
    r = Rack()
    failover(r)
    r.events.clear()
    assert failover(r) == ab.OK
    assert r.events == ["outlet 4 on"] and r.outlets[4]


def test_primary_that_will_not_power_off_blocks_the_relays():
    r = Rack()
    r.fail.add("outlet 3 off")
    assert failover(r) == ab.ABORTED
    assert not any(e.startswith("move") for e in r.events)
    assert r.path == "primary" and r.powered("primary") and not r.powered("standby")


def test_relays_that_do_not_move_leave_cameras_on_primary():
    r = Rack()
    r.fail.add("move standby")
    assert failover(r) == ab.ABORTED
    assert r.path == "primary" and r.powered("primary") and not r.powered("standby")


def test_dead_camera_after_move_is_reported():
    r = Rack()
    # healthy at baseline, gone afterwards
    pdu_set = Pdu.set

    def set_and_break(self, o, on):
        pdu_set(self, o, on)
        if o == 4 and on:
            self.r.fail.add("cam2")

    Pdu.set = set_and_break
    try:
        assert failover(r) == ab.DEGRADED
    finally:
        Pdu.set = pdu_set


def test_camera_already_down_does_not_fail_the_run():
    r = Rack()
    r.fail.add("cam3")
    assert failover(r) == ab.OK


def test_poe_method_disables_camera_ports():
    cfg = copy.deepcopy(CFG)
    cfg["standby"]["power"] = {"method": "poe"}
    r = Rack()
    r.outlets[4] = True
    r.poe_enabled["standby"] = False
    assert make(r, cfg).transfer("primary", "standby") == ab.OK
    assert "1/0/8" in r.events[-1] and not r.hot_switched


def test_poe_plus_camera_down_on_af_switch_is_not_a_failure():
    cfg = copy.deepcopy(CFG)
    cfg["cameras"][1]["watts"] = 30
    r = Rack()
    fo = make(r, cfg)
    assert fo.over_budget("standby") == {"cam2"} and fo.over_budget("primary") == set()
    r.fail.add("unused")
    fo.frigate.fps = lambda: {c["name"]: 0.0 if c["name"] == "cam2" and r.path == "standby" else 5.0
                              for c in CFG["cameras"]}
    assert fo.transfer("primary", "standby") == ab.OK


def test_rejected_poe_command_is_an_error():
    sw = ab.Switch(CFG["primary"])
    sw._session = lambda fn: "HP(config)# no power-over-ethernet\nInvalid input: no"
    with pytest.raises(ab.Failed):
        sw.set_poe(["1"], False)


def test_relay_only_move_ignores_power():
    r = Rack()
    make(r).move("standby")
    assert r.path == "standby" and r.events == ["move standby"]


def test_verify_standby_restores_power_state():
    r = Rack()
    assert make(r).verify_standby() == ab.OK
    assert r.events == ["outlet 4 on", "outlet 4 off"]


def test_cli_commands_and_mac_matching():
    hp, dell = ab.Switch(CFG["primary"]), ab.Switch(CFG["standby"])
    assert hp.poe_commands(["1"], False) == ["interface 1", "no power-over-ethernet", "exit"]
    assert dell.poe_commands(["1/0/1"], True)[1] == "power inline auto"
    assert hp.learned("  aabbcc-000001   1", "aa:bb:cc:00:00:01", "1")
    assert not hp.learned("  aabbcc-000001   11", "aa:bb:cc:00:00:01", "1")


def test_apc_pdu_command_and_states(tmp_path):
    pdu = ab.Pdu({"host": "x", "state": "echo {outlet}"})
    assert [pdu.state(o) for o in (1, 2, 3)] == ["on", "off", "unknown"]
    with pytest.raises(ab.Failed):
        ab.Pdu({"host": "x", "on": "false"}).set(1, True)


def test_eight_channels_is_the_base():
    assert generate.SIZES[0] == 8 and len(CFG["cameras"]) == 8
    text = generate.yaml_config(8)
    assert "PoE Present" not in text and "change_allowed" not in text


@pytest.mark.parametrize("n", [4, 8, 16])
def test_generated_files_are_current_and_wired_once(n):
    for path, text in generate.outputs(n).items():
        assert path.read_text() == text, f"run tools/generate.py ({path.name} is stale)"
    rows = [line.split(",") for line in generate.netlist(n).splitlines()[1:]]
    pins = [(ref, pin) for ref, pin, *_ in rows]
    assert len(pins) == len(set(pins)), "a component pin is used twice"
    assert len({r for r, *_ in rows if r.startswith("K")}) == 4 * n


@pytest.mark.parametrize("n", [4, 8, 16])
def test_bom_matches_netlist(n):
    refs = {line.split(",")[0] for line in generate.netlist(n).splitlines()[1:]}
    qty = {row[0]: row[1] for row in generate.bom_rows(n)}
    assert qty["K1.."] == sum(r.startswith("K") for r in refs)
    assert qty["J*_CAM/PRI/SBY"] == sum(r.startswith("J") for r in refs)


def test_bom_doc_is_current():
    assert (generate.ROOT / "docs" / "04-bom.md").read_text() == generate.bom_doc()

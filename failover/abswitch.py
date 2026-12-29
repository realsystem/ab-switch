#!/usr/bin/env python3
"""Break-before-make failover of PoE cameras between two switches.

    abswitch.py -c config.yaml dry_run [failover|rollback]
    abswitch.py -c config.yaml failover_to_standby [--auto-rollback]
    abswitch.py -c config.yaml rollback_to_primary
    abswitch.py -c config.yaml status
    abswitch.py -c config.yaml verify_standby
    abswitch.py -c config.yaml switch primary|standby   # relays only

Exit codes: 0 ok; 1 refused or aborted, cameras left on the source switch;
2 switched, but verification failed; 3 state unknown, check by hand.
"""
import argparse
import fcntl
import json
import logging
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import quote

import requests
import yaml

log = logging.getLogger("abswitch")

OK, ABORTED, DEGRADED, UNKNOWN = 0, 1, 2, 3
SIDES = ("primary", "standby")
# Path the relays are on -> name of the ESPHome script that gets there.
GO = {"primary": "All Cameras Standby/turn_off", "standby": "All Cameras Standby/turn_on"}
# APC switched rack PDU (AP79xx), SNMPv1. Override under pdu: for another make.
APC = {
    "on": "snmpset -v1 -c \"$PDU_COMMUNITY\" {host} 1.3.6.1.4.1.318.1.1.12.3.3.1.1.4.{outlet} i 1",
    "off": "snmpset -v1 -c \"$PDU_COMMUNITY\" {host} 1.3.6.1.4.1.318.1.1.12.3.3.1.1.4.{outlet} i 2",
    "state": "snmpget -v1 -c \"$PDU_COMMUNITY\" -Oqve {host} 1.3.6.1.4.1.318.1.1.12.3.5.1.1.4.{outlet}",
}


class Failed(Exception):
    pass


def secret(section, key="password_env"):
    name = section.get(key)
    if not name:
        return None
    if name not in os.environ:
        raise Failed(f"environment variable {name} is not set")
    return os.environ[name]


def mac_hex(text):
    return re.sub(r"[^0-9a-f]", "", text.lower())


class Controller:
    """The ESP32 relay board, over ESPHome's web_server REST API."""

    def __init__(self, cfg):
        self.url = cfg["url"].rstrip("/")
        self.http = requests.Session()
        if cfg.get("username"):
            self.http.auth = requests.auth.HTTPDigestAuth(cfg["username"], secret(cfg))

    def _call(self, method, path):
        try:
            r = self.http.request(method, f"{self.url}/{quote(path)}", timeout=5)
            r.raise_for_status()
            return r.json() if method == "GET" else None
        except (requests.RequestException, ValueError) as e:
            raise Failed(f"controller {method} {path}: {e}") from e

    def path(self):
        return self._call("GET", "text_sensor/Camera Path")["value"]

    def uptime(self):
        return float(self._call("GET", "sensor/Controller Uptime")["value"])

    def move(self, side):
        self._call("POST", f"switch/{GO[side]}")


class Pdu:
    def __init__(self, cfg):
        self.host = cfg["host"]
        self.commands = {k: cfg.get(k, APC[k]) for k in APC}
        self.env = dict(os.environ)
        if cfg.get("community_env"):
            self.env["PDU_COMMUNITY"] = secret(cfg, "community_env")

    def _run(self, action, outlet):
        cmd = self.commands[action].format(host=self.host, outlet=int(outlet))
        try:
            p = subprocess.run(["sh", "-c", cmd], env=self.env, capture_output=True,
                               text=True, timeout=20)
        except subprocess.TimeoutExpired as e:
            raise Failed(f"PDU {action} outlet {outlet}: timed out") from e
        if p.returncode:
            raise Failed(f"PDU {action} outlet {outlet}: {p.stderr.strip()}")
        return p.stdout.strip()

    def set(self, outlet, on):
        self._run("on" if on else "off", outlet)

    def state(self, outlet):
        out = self._run("state", outlet).lower()
        return {"1": "on", "2": "off", "on": "on", "off": "off"}.get(out, "unknown")


class Switch:
    """CLI access to one switch through netmiko. driver is the CLI style:
    cli_a uses "no power-over-ethernet", cli_b uses "power inline never"."""

    DEVICE = {"cli_a": "hp_procurve", "cli_b": "dell_powerconnect"}  # netmiko platform ids

    def __init__(self, cfg):
        self.cfg = cfg
        self.driver = cfg["driver"]
        if self.driver not in self.DEVICE:
            raise Failed(f"unknown switch driver {self.driver!r}")

    def _session(self, fn):
        from netmiko import ConnectHandler  # imported late: tests and status need no SSH

        try:
            with ConnectHandler(device_type=self.DEVICE[self.driver], host=self.cfg["host"],
                                username=self.cfg["username"], password=secret(self.cfg),
                                conn_timeout=10) as conn:
                return fn(conn)
        except Failed:
            raise
        except Exception as e:  # netmiko and paramiko raise many unrelated types
            raise Failed(f"switch {self.cfg['host']}: {e}") from e

    def show(self, command):
        return self._session(lambda c: c.send_command(command, read_timeout=60))

    def reachable(self):
        try:
            self.show("show system" if self.driver == "cli_b" else "show system-information")
            return True
        except Failed as e:
            log.debug("%s", e)
            return False

    def port_token(self, port):
        return f"gi{port}" if self.driver == "cli_b" else str(port)

    def poe_commands(self, ports, on):
        out = []
        for p in ports:
            if self.driver == "cli_a":
                out += [f"interface {p}", "power-over-ethernet" if on else "no power-over-ethernet", "exit"]
            else:
                out += [f"interface gigabitethernet {p}", f"power inline {'auto' if on else 'never'}", "exit"]
        return out

    def set_poe(self, ports, on):
        # Deliberately not saved: a reboot returns to the startup configuration.
        out = self._session(lambda c: c.send_config_set(self.poe_commands(ports, on)))
        if re.search(r"invalid input|unrecognized|incomplete command|^%", out, re.I | re.M):
            raise Failed(f"switch {self.cfg['host']} rejected a PoE command:\n{out}")

    def poe_report(self):
        return self.show("show power inline" if self.driver == "cli_b"
                         else "show power-over-ethernet brief")

    def mac_table(self, vlan):
        return self.show(f"show mac address-table vlan {vlan}" if self.driver == "cli_b"
                         else f"show mac-address vlan {vlan}")

    def learned(self, table, mac, port):
        want, token = mac_hex(mac), self.port_token(port).lower()
        for line in table.splitlines():
            words = line.lower().split()
            if any(mac_hex(w) == want for w in words) and token in words:
                return True
        return False

    def missing_config(self):
        """Lines from required_config (regexes) that the running config lacks."""
        wanted = self.cfg.get("required_config", [])
        if not wanted:
            return []
        text = self.show("show running-config")
        return [w for w in wanted if not re.search(w, text, re.M)]


class Frigate:
    def __init__(self, cfg):
        self.url = cfg["url"].rstrip("/")
        self.cfg = cfg
        self.http = requests.Session()
        self.http.verify = cfg.get("verify_tls", True)

    def fps(self):
        """{camera: camera_fps} from /api/stats."""
        try:
            if self.cfg.get("username") and not self.http.cookies:
                self.http.post(f"{self.url}/api/login", timeout=10, json={
                    "user": self.cfg["username"], "password": secret(self.cfg)}).raise_for_status()
            r = self.http.get(f"{self.url}/api/stats", timeout=10)
            r.raise_for_status()
            return {k: float(v.get("camera_fps", 0)) for k, v in r.json()["cameras"].items()}
        except (requests.RequestException, ValueError, KeyError) as e:
            raise Failed(f"frigate: {e}") from e

    def rtsp_ok(self, camera):
        """Optional: pull the go2rtc restream with ffprobe (set rtsp_base)."""
        base = self.cfg.get("rtsp_base")
        if not base:
            return True
        try:
            p = subprocess.run(
                ["ffprobe", "-v", "error", "-rtsp_transport", "tcp", "-show_entries",
                 "stream=codec_type", "-of", "csv=p=0", f"{base.rstrip('/')}/{camera}"],
                capture_output=True, text=True, timeout=20)
        except (subprocess.TimeoutExpired, OSError):
            return False
        return p.returncode == 0 and "video" in p.stdout


class Failover:
    def __init__(self, cfg, controller, pdu, switches, frigate,
                 sleep=time.sleep, clock=time.monotonic):
        self.cfg, self.ctl, self.pdu, self.sw, self.frigate = cfg, controller, pdu, switches, frigate
        self.sleep, self.clock = sleep, clock
        t = cfg.get("timeouts", {})
        self.settle = max(5, t.get("settle", 5))  # never shorter than the 5 s discharge wait
        self.t_power, self.t_boot = t.get("power", 30), t.get("boot", 300)
        self.t_streams, self.poll = t.get("streams", 240), t.get("poll", 5)
        self.cameras = cfg["cameras"]
        self.min_fps = cfg["frigate"].get("min_fps", 1.0)

    # --- helpers -----------------------------------------------------------
    def wait(self, what, check, timeout):
        end = self.clock() + timeout
        last = None
        while True:
            try:
                if check():
                    return
            except Failed as e:
                last = e
            if self.clock() >= end:
                raise Failed(f"timed out waiting for {what}" + (f" ({last})" if last else ""))
            self.sleep(self.poll)

    def method(self, side):
        return self.cfg[side]["power"]["method"]

    def poe_ports(self, side):
        return [c[f"{side}_port"] for c in self.cameras]

    def over_budget(self, side):
        """Cameras that need more than this switch can give one port."""
        limit = self.cfg[side].get("max_port_watts", 30)
        return {c["name"] for c in self.cameras if c.get("watts", 15.4) > limit}

    def power(self, side, on):
        word = "on" if on else "off"
        log.info("%s switch: PoE %s via %s", side, word, self.method(side))
        if self.method(side) == "pdu":
            outlets = self.cfg[side]["power"]["outlets"]
            for o in outlets:
                self.pdu.set(o, on)
            for o in outlets:
                self.wait(f"PDU outlet {o} {word}", lambda o=o: self.pdu.state(o) == word, self.t_power)
        else:
            self.sw[side].set_poe(self.poe_ports(side), on)

    def power_off(self, side):
        self.power(side, False)
        self.sleep(self.settle)

    def move(self, side):
        log.info("relays -> %s", side)
        self.ctl.move(side)
        self.wait(f"all relays on {side}", lambda: self.ctl.path() == side, self.t_power)

    def healthy(self):
        fps = self.frigate.fps()
        return {c["name"] for c in self.cameras
                if fps.get(c["name"], 0) >= self.min_fps and self.frigate.rtsp_ok(c["name"])}

    # --- checks ------------------------------------------------------------
    def preflight(self, source, target):
        """Return (blocking, warnings). Read-only."""
        bad, warn = [], []
        try:
            if self.ctl.uptime() < 15:
                bad.append("controller booted less than 15 s ago")
            path = self.ctl.path()
            if path != source:
                warn.append(f"relays report '{path}', expected '{source}'")
        except Failed as e:
            bad.append(str(e))
        for side in (source, target):
            if self.method(side) == "pdu":
                for o in self.cfg[side]["power"]["outlets"]:
                    try:
                        if self.pdu.state(o) == "unknown":
                            bad.append(f"PDU outlet {o} ({side}): state unreadable")
                    except Failed as e:
                        bad.append(str(e))
            elif not self.sw[side].reachable():
                bad.append(f"{side} switch is not reachable, so its PoE cannot be switched")
        if self.method(source) == "pdu" and not self.sw[source].reachable():
            warn.append(f"{source} switch does not answer SSH (expected if it has failed)")
        for name in sorted(self.over_budget(target)):
            warn.append(f"{name} needs more power than the {target} switch gives per port; "
                        "it may stay down or run with features off")
        try:
            down = {c["name"] for c in self.cameras} - self.healthy()
            if down:
                warn.append(f"already not streaming in Frigate: {', '.join(sorted(down))}")
        except Failed as e:
            warn.append(str(e))
        return bad, warn

    def verify(self, side, expected):
        """Problems after a move. expected = cameras that must come back."""
        self.wait(f"{side} switch management", self.sw[side].reachable, self.t_boot)
        expected = expected - self.over_budget(side)
        problems, polls = [], []

        def streams():  # two good polls in a row, so one lucky sample does not pass
            polls.append(expected <= self.healthy())
            return polls[-2:] == [True, True]

        try:
            self.wait("Frigate streams", streams, self.t_streams)
        except Failed as e:
            try:
                missing = expected - self.healthy()
            except Failed:
                missing = expected
            problems.append(f"{e}; missing: {', '.join(sorted(missing)) or 'none now (flapping)'}")
        sw = self.sw[side]
        try:
            log.info("PoE on %s:\n%s", side, sw.poe_report())
            tables = {v: sw.mac_table(v) for v in {c["vlan"] for c in self.cameras}}
            for c in self.cameras:
                if c["name"] in expected and not sw.learned(tables[c["vlan"]], c["mac"], c[f"{side}_port"]):
                    problems.append(f"{c['name']}: MAC not learned in VLAN {c['vlan']} on port "
                                    f"{c[f'{side}_port']} (cabling or VLAN)")
        except Failed as e:
            problems.append(str(e))
        return problems

    # --- the sequence ------------------------------------------------------
    def transfer(self, source, target, dry_run=False):
        bad, warn = self.preflight(source, target)
        for w in warn:
            log.warning("%s", w)
        for b in bad:
            log.error("%s", b)
        if bad:
            return ABORTED
        moved = self.ctl.path() == target
        if dry_run:
            if moved:
                log.info("dry run: relays are already on %s; would power it on and verify", target)
            else:
                log.info("dry run: would power off %s, power off %s, wait %ss, move relays, "
                         "power on %s, verify", source, target, self.settle, target)
            return OK
        try:
            baseline = self.healthy()
        except Failed:
            baseline = set()
        # With no usable baseline every camera has to come back.
        expected = baseline or {c["name"] for c in self.cameras}

        if moved:  # finishing an earlier run: cycling power again would only add an outage
            log.info("relays are already on %s", target)
        else:
            rc = self.cut_over(source, target)
            if rc != OK:
                return rc
        try:
            self.power(target, True)
            problems = self.verify(target, expected)
        except Failed as e:
            problems = [str(e)]
        for p in problems:
            log.error("%s", p)
        if problems:
            return DEGRADED
        log.info("done: cameras are on the %s switch", target)
        return OK

    def cut_over(self, source, target):
        """Both switches off, then move the relays."""
        try:
            self.power_off(source)
            self.power_off(target)
        except Failed as e:
            log.error("%s. Relays not moved; restoring %s.", e, source)
            return self.restore(source)
        try:
            self.move(target)
        except Failed as e:
            log.error("%s. Returning relays to %s.", e, source)
            try:
                self.move(source)
            except Failed as e2:
                log.error("%s", e2)
                self.restore(source)
                return UNKNOWN
            return self.restore(source)
        return OK

    def restore(self, side):
        try:
            self.power(side, True)
        except Failed as e:
            log.error("could not restore %s: %s", side, e)
            return UNKNOWN
        return ABORTED

    def status(self):
        path = self.ctl.path()
        log.info("relay path: %s", path)
        try:
            log.info("streaming: %s of %s", len(self.healthy()), len(self.cameras))
        except Failed as e:
            log.warning("%s", e)
        return path

    def verify_standby(self):
        """Boot the cold standby while the relays isolate it, check its config, switch it off."""
        if self.ctl.path() != "primary":
            log.error("relays are not on primary; refusing")
            return ABORTED
        sw, result = self.sw["standby"], OK
        was_on = sw.reachable()
        try:
            if not was_on:
                self.power("standby", True)
            self.wait("standby management", sw.reachable, self.t_boot)
            missing = sw.missing_config()
            for m in missing:
                log.error("standby config lacks: %s", m)
            result = DEGRADED if missing else OK
            log.info("standby PoE:\n%s", sw.poe_report())
        except Failed as e:
            log.error("%s", e)
            result = DEGRADED
        if not was_on:
            self.power("standby", False)
        return result


def load(path):
    cfg = yaml.safe_load(Path(path).read_text())
    for key in ("controller", "primary", "standby", "cameras", "frigate"):
        if key not in cfg:
            raise Failed(f"config: missing '{key}'")
    for side in SIDES:
        power = cfg[side].get("power", {})
        if power.get("method") not in ("pdu", "poe"):
            raise Failed(f"config: {side}.power.method must be pdu or poe")
        if power["method"] == "pdu" and not (power.get("outlets") and "pdu" in cfg):
            raise Failed(f"config: {side} needs power.outlets and a pdu: section")
    for c in cfg["cameras"]:
        for key in ("name", "mac", "vlan", "primary_port", "standby_port"):
            if key not in c:
                raise Failed(f"config: camera {c.get('name', '?')} lacks '{key}'")
    return cfg


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-c", "--config", default="config.yaml")
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("dry_run").add_argument("direction", nargs="?", default="failover",
                                           choices=["failover", "rollback"])
    f = sub.add_parser("failover_to_standby")
    f.add_argument("--auto-rollback", action="store_true",
                   help="roll back if verification fails (needs a working primary)")
    sub.add_parser("rollback_to_primary")
    sub.add_parser("status")
    sub.add_parser("verify_standby")
    sub.add_parser("switch", help="move the relays only: no PDU, switch or Frigate access").add_argument(
        "side", choices=SIDES)
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    try:
        cfg = load(a.config)
        lock = open(f"{a.config}.lock", "w")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log.error("another run holds the lock")
            return ABORTED
        fo = Failover(cfg, Controller(cfg["controller"]),
                      Pdu(cfg["pdu"]) if "pdu" in cfg else None,
                      {s: Switch(cfg[s]) for s in SIDES}, Frigate(cfg["frigate"]))
        intent = Path(f"{a.config}.state.json")
        if a.cmd == "status":
            path = fo.status()
            if intent.exists():
                wanted = json.loads(intent.read_text())["path"]
                if wanted != path:
                    log.error("last run left the cameras on %s, relays now report %s "
                              "(controller restarted?)", wanted, path)
                    return DEGRADED
            return OK
        if a.cmd == "switch":
            fo.move(a.side)
            intent.write_text(json.dumps({"path": a.side}))
            return OK
        if a.cmd == "verify_standby":
            return fo.verify_standby()
        if a.cmd == "dry_run":
            src, dst = SIDES if a.direction == "failover" else SIDES[::-1]
            return fo.transfer(src, dst, dry_run=True)
        src, dst = SIDES if a.cmd == "failover_to_standby" else SIDES[::-1]
        rc = fo.transfer(src, dst)
        if rc in (OK, DEGRADED):
            intent.write_text(json.dumps({"path": dst}))
        if rc == DEGRADED and getattr(a, "auto_rollback", False):
            log.warning("auto rollback")
            if fo.transfer(dst, src) == OK:
                intent.write_text(json.dumps({"path": src}))
                return ABORTED
            return UNKNOWN
        return rc
    except (Failed, KeyError, OSError, yaml.YAMLError) as e:
        log.error("%s", e)
        return UNKNOWN


if __name__ == "__main__":
    sys.exit(main())

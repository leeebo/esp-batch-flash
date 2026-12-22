"""Offline fixture contract. Sources supply synthetic enumeration snapshots only."""

from dataclasses import dataclass

from .delivery import require


@dataclass(frozen=True)
class Endpoint:
    topology: str
    mac: str
    phase: str
    port: str
    board: str
    firmware: str = ""


class Fixture:
    """Bind a slot to a topology, independent of transient port names.

    A source accepts (binding, phase) and yields snapshots in observation order.
    Empty snapshots model the gap between enumerations. No device I/O occurs.
    """

    def __init__(self, topologies=None, source=None):
        self.paths = (
            dict(topologies)
            if topologies is not None
            else {f"S{i}": f"fixture/1/{i}" for i in range(1, 9)}
        )
        require(
            all(self.paths.values())
            and len(set(self.paths.values())) == len(self.paths),
            "AMBIGUOUS_TOPOLOGY",
        )
        self.source = source

    def bind(self, slot, mac, manifest, fault):
        require(slot in self.paths, "UNKNOWN_TOPOLOGY")
        return Binding(
            self.paths[slot],
            mac,
            manifest["board"],
            manifest["firmware"]["version"],
            fault,
            self.source,
        )


@dataclass(frozen=True)
class Binding:
    topology: str
    mac: str
    board: str
    firmware: str
    fault: str
    source: object

    def snapshots(self, phase):
        yield []
        address = self.topology
        if self.fault == "moved" and phase == "app":
            address += "/other"
        device = Endpoint(
            address, self.mac, phase, phase + "-" + address, self.board, self.firmware
        )
        if self.fault == "ambiguous" and phase == "rom":
            yield [device, device]
        else:
            yield [device]

    def match(self, phase):
        stream = (
            self.snapshots(phase) if self.source is None else self.source(self, phase)
        )
        for index, snapshot in enumerate(stream):
            require(index < 32, "ENUMERATION_TIMEOUT")
            at_slot = [e for e in snapshot if e.topology == self.topology]
            same_unit = [e for e in snapshot if e.mac == self.mac]
            if not at_slot and not same_unit:
                continue
            require(len(at_slot) <= 1 and len(same_unit) <= 1, "AMBIGUOUS_TOPOLOGY")
            require(at_slot, "TOPOLOGY_CHANGED")
            endpoint = at_slot[0]
            require(endpoint.mac == self.mac, "IDENTITY_CHANGED")
            require(endpoint.board == self.board, "WRONG_BOARD")
            require(endpoint.phase == phase and endpoint.port, "WRONG_PHASE")
            require(
                sum(e.port == endpoint.port for e in snapshot) == 1, "AMBIGUOUS_PORT"
            )
            if phase == "app":
                require(endpoint.firmware == self.firmware, "FIRMWARE_MISMATCH")
            return endpoint
        raise ValueError("ENUMERATION_TIMEOUT")

"""Clock offset estimation between the Mac and the SUT.

A probe is (before_ms, server_ms, after_ms) on the Mac clock around one remote timestamp read.
The lowest round-trip probe bounds the asymmetry: uncertainty is half that round trip.
Probes must run over a persistent ssh connection, otherwise connection setup falls inside the
round trip and biases the estimate (observed: about 390 ms with new connections, 323 ms persistent).
"""


def best_probe(probes):
    """Offset = server minus Mac midpoint, from the lowest round-trip probe."""
    if not probes:
        raise ValueError("no clock probes")
    before, server, after = min(probes, key=lambda p: p[2] - p[0])
    rtt = after - before
    midpoint = (before + after) / 2
    return {"offset_ms": server - midpoint, "rtt_ms": rtt, "uncertainty_ms": rtt / 2}

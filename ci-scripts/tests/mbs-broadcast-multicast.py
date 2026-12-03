# SPDX-License-Identifier: LicenseRef-CSSL-1.0

"""Check a broadcast session and a multicast session of the same cell at the same time.

Use the deployment of doc/MBS_Tutorial.md with the broadcast session created and
announced by all three UEs, and the multicast session of mbs-multicast.py, which ue1
and ue2 joined. Twenty packets are sent on each, interleaved. The broadcast session
is received by every UE on its broadcast interface oaimbs_ue1, the multicast session
by its members on oaitun_ue1, the interface of the PDU session it is associated with:
ue1 and ue2 must deliver all forty, ue3 the twenty of the broadcast session.
"""

import subprocess
import time


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True, stderr=subprocess.STDOUT)


def logs(container):
    started = docker("inspect", "--format", "{{.State.StartedAt}}", container).strip()
    return docker("logs", "--since", started, container)


def received():
    def rx(n, interface):
        return int(docker("exec", f"mbs-ue{n}", "cat", f"/sys/class/net/{interface}/statistics/rx_packets"))

    return [rx(n, "oaimbs_ue1") + rx(n, "oaitun_ue1") for n in (1, 2, 3)]


def main():
    for n in (1, 2, 3):
        if "MBS: broadcast session with service ID" not in logs(f"mbs-ue{n}"):
            raise RuntimeError(f"UE {n} has not announced the broadcast session")
    if "Distribution setup response" not in logs("mbs-gnb"):
        raise RuntimeError("No multicast session with members: run mbs-multicast.py first")

    before = received()
    for packet in range(1, 21):
        # broadcast: to the broadcast session's group; multicast: to the multicast session's group
        docker("exec", "mbs-as", "sendip", "-p", "ipv4", "-is", "192.168.77.20", "-id", "239.0.0.25", "239.0.0.25")
        docker("exec", "mbs-as", "sendip", "-p", "ipv4", "-is", "192.168.77.20", "-id", "239.0.0.26", "239.0.0.26")
        time.sleep(0.2)
    time.sleep(2)
    delta = [a - b for a, b in zip(received(), before)]
    expected = [40, 40, 20]
    for n, (count, exp) in enumerate(zip(delta, expected), 1):
        print(f"ue{n}: {count} of {exp}")
    return 0 if delta == expected else 1


if __name__ == "__main__":
    raise SystemExit(main())

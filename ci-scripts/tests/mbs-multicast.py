# SPDX-License-Identifier: LicenseRef-CSSL-1.0

"""Create a multicast session, let two UEs join it, and check that only they receive it.

Use the deployment of doc/MBS_Tutorial.md once all three UEs are registered. The script
creates a multicast MBS session at the core, lets ue1 and ue2 join it over their telnet
servers (ciUE mbs_join), waits until the gNB has the session's shared tunnel (Distribution
Setup), and sends twenty packets from the application server to the session's group.
ue1 and ue2 must receive all twenty on oaitun_ue1, ue3, which did not join, none.

The session stays, with ue1 and ue2 as members; its TMGI is printed for the next steps of
the tutorial and for mbs-broadcast-multicast.py.
"""

import argparse
import json
import re
import socket
import subprocess
import time

SOURCE = "192.168.77.20"  # mbs-as, the application server
GROUP = "239.0.0.26"
UE_TELNET = {1: "192.168.78.201", 2: "192.168.78.202", 3: "192.168.78.203"}


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True, stderr=subprocess.STDOUT)


def logs(container):
    started = docker("inspect", "--format", "{{.State.StartedAt}}", container).strip()
    return docker("logs", "--since", started, container)


def received(n):
    return int(docker("exec", f"mbs-ue{n}", "cat", "/sys/class/net/oaitun_ue1/statistics/rx_packets"))


def create_session():
    request = {"mbsSession": {"ssm": {"sourceIpAddr": {"ipv4Addr": SOURCE}, "destIpAddr": {"ipv4Addr": GROUP}},
                              "tmgiAllocReq": True, "serviceType": "MULTICAST", "anyUeInd": True,
                              "snssai": {"sst": 1},
                              "mbsServiceArea": {"tais": [{"plmnId": {"mcc": "999", "mnc": "70"}, "tac": "000001"}]}}}
    answer = json.loads(docker("exec", "mbs-cn", "curl", "-s", "--http2-prior-knowledge", "-X", "POST",
                               "-H", "Content-Type: application/json", "-d", json.dumps(request),
                               "127.0.0.4:7777/nmbsmf-mbssession/v1/mbs-sessions"))
    tmgi = answer["mbsSession"]["tmgi"]
    mcc, mnc = tmgi["plmnId"]["mcc"], tmgi["plmnId"]["mnc"]
    # TS 24.008 10.5.6.13: MBS Service ID, then MCC digit 2|1, MNC digit 3|MCC digit 3, MNC digit 2|1
    mnc3 = mnc[2] if len(mnc) == 3 else "f"
    return tmgi["mbsServiceId"].lower() + mcc[1] + mcc[0] + mnc3 + mcc[2] + mnc[1] + mnc[0]


def ue_command(n, command):
    """Sends a command to the UE's telnet server and reads its answer, so that the connection is closed cleanly"""
    with socket.create_connection((UE_TELNET[n], 9090), timeout=5) as s:
        s.sendall((command + "\n").encode())
        time.sleep(1)
        s.settimeout(0.5)
        try:
            while s.recv(4096):
                pass
        except socket.timeout:
            pass
        s.shutdown(socket.SHUT_RDWR)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payload-bytes", type=int, choices=range(0, 1401), default=0, metavar="0..1400")
    args = parser.parse_args()

    tmgi = create_session()
    print(f"The core allocated TMGI {tmgi}", flush=True)
    for n in (1, 2):
        ue_command(n, f"ciUE mbs_join {tmgi}")
    for _ in range(30):
        if re.search(r"Distribution setup response", logs("mbs-gnb")):
            break
        time.sleep(1)
    else:
        raise RuntimeError("The gNB did not get the shared tunnel of the session (no Distribution Setup Response)")
    time.sleep(3)  # the RRC reconfiguration of the second member

    before = [received(n) for n in (1, 2, 3)]
    for packet in range(1, 21):
        command = ["exec", "mbs-as", "sendip", "-p", "ipv4", "-is", SOURCE, "-id", GROUP]
        if args.payload_bytes:
            command += ["-d", "m" * args.payload_bytes]
        docker(*command, GROUP)
        time.sleep(0.2)
    time.sleep(2)
    delta = [received(n) - b for n, b in zip((1, 2, 3), before)]
    for n, count in enumerate(delta, 1):
        print(f"ue{n}: {count} of 20{' (did not join)' if n == 3 else ''}")
    print(f"TMGI {tmgi}")
    return 0 if delta == [20, 20, 0] else 1


if __name__ == "__main__":
    raise SystemExit(main())

<!-- SPDX-License-Identifier: CC-BY-4.0 -->

# MBS tutorial

> This work is part of the ESA activity **AD-SAT** (*Provision of Broadband
> Control Centre Services for Autonomous Driving over Satellite
> Constellations*, activity 3F.049) with Frequentis AG. See the
> [project page](https://connectivity.esa.int/?p=26285).

One gNB sends a single transmission on a G-RNTI and several UEs receive it. This
tutorial runs both MBS service types in one cell, over rfsimulator in Docker:
a broadcast session that every UE receives, and a multicast session that two of
the three UEs join. Both are created by the core, and both run at the same time
at the end.

[[_TOC_]]

## Where this is today

MBS has two service types. A **broadcast** session is sent to everyone in the
service area: receivers do not join, the network does not know they exist,
and they find the session by reading what the cell announces, so they can be
idle. A **multicast** session is sent only to UEs that joined it. They are
known individually, which is what makes HARQ feedback and retransmission
possible, and each is told about the session in its own RRCReconfiguration.

**Broadcast** comes from the core:

* **The core creates a broadcast session.** It allocates a TMGI, distributes
  the session to a multicast group with one common TEID shared by every gNB
  in the area, and announces it with `BroadcastSessionSetup` over NGAP.
* **The cell announces it.** The MCCH lists the sessions of the cell, each
  with its TMGI, its G-RNTI and the configuration of its radio bearer. SIB20
  says where the MCCH is (every 16 radio frames, in the first 10 slots, changed
  only every 64 radio frames) and gives the CORESET of the PDCCHs; SIB1 names
  the search space. The MCCH and the sessions are both scheduled with DCI
  format 4_0, the MCCH on the MCCH-RNTI and each session on its G-RNTI.
* **Receivers configure themselves** from that, with no signalling of their
  own. The gNB does not know who receives, transmits whether or not anybody
  is connected, and a UE keeps receiving in RRC_IDLE.

HARQ feedback is off, because a broadcast session has no members to report
with, and the session is sent at a fixed MCS for the same reason: 9 unless
`mbs_broadcast_mcs` in the `MACRLCs` section says otherwise.

**Multicast** comes from the core too, and only reaches the UEs that join:

* **The core creates a multicast session** with its TMGI. Nothing is on the
  air yet.
* **A UE joins** with a PDU Session Modification Request naming the TMGI
  (TS 23.247 §7.2.1.3). The core checks the UE's MBS subscription and
  associates the session with the UE's PDU session over NGAP.
* **The gNB creates the group** with the first member, and gives each member
  the G-RNTI, the search space and the bearer of the group in an
  RRCReconfiguration.
* **The gNB asks for the session's data** with Distribution Setup
  (TS 38.413 §8.18.1): the core answers with the multicast group and TEID of
  the session's shared tunnel, and the gNB joins it as for broadcast. With the
  last member gone it gives the tunnel back with Distribution Release.
* **Every member acknowledges each transport block** on its own PUCCH. After a
  NACK, only that UE gets the block again, point-to-point on its C-RNTI.

The group is scheduled with DCI format 4_2, in a search space of its own:
broadcast and multicast run side by side in the cell. The remaining gaps are
listed under [Known gaps](#known-gaps).

## Get the code

```bash
git clone --branch mbs https://github.com/AlexStolt/openairinterface5g.git ~/openairinterface5g
```

## What this needs

* **A core that can create an MBS session** — see the next section. Upstream
  Open5GS cannot: it has no MB-SMF, so there is nothing to allocate a TMGI or
  set up the shared tunnel.
* **A monolithic gNB.** The MRB's PDCP PDUs have to reach the RLC entity that
  transmits them, and `nr_rlc_mrb_recv_sdu()` only works when PDCP and RLC
  run in the same process. Neither a CU/DU nor a CU-CP/CU-UP split can carry
  the MRB payload yet: broadcast setup signalling over F1AP and E1AP is
  implemented, F1-U delivery of the MRB is not.
* **SIB20 switched on in the gNB**, with `du_sibs = [20];` in its
  configuration. A cell that schedules any other SIB also has to schedule one
  of SIB2 to SIB14, hence `cu_sibs = [2];` next to it. The configuration file
  of this tutorial has both.
* Three subscribers, IMSI `999700123456701`, `702` and `703`, allowed to use
  MBS (`mbs_allowed`, the MBS subscription data of TS 23.247 §6.4.2, which the
  core checks when a UE joins). They are in `subscribers.json` next to the
  compose file and are imported automatically.
* Docker with the compose plugin, Python 3, and `nc` (netcat) on the host, the
  last one to tell a UE to join or leave over its telnet server
  (`sudo apt install netcat-openbsd` on Ubuntu).

## The core network

The core is the Open5GS fork of 5G-MAG, which adds the MBS functions. A ready
image is on Docker Hub; the next section pulls it together with the gNB and
UE images, so continue at [Build the images](#build-the-images).

The image is built from commit `71802f518` of the branch
`feature/mbs-multicast-distribution-release` of 5G-MAG's Open5GS: their
multicast branch `feature/mbs-multicast` (join and leave with the subscription
check, Distribution Setup, activation and deactivation), with the Distribution
Release towards the MB-SMF, the MB-UPF forwarding on deactivation and the
joined sessions in the HANDOVER REQUEST on top. The commit is also in the
image's label `org.opencontainers.image.revision`. To build the core yourself:

```bash
git clone --branch feature/mbs-multicast-distribution-release https://github.com/5G-MAG/open5gs.git
cd open5gs && git checkout 71802f518
```

This core reads the TMGI of a multicast join with its length octet, as
TS 24.501 codes it; the UE needs the fix of the next section for that. The
older image `phinetech/open5gs_core:mbs-mc` reads it without and does not work
with the UE images below.

Build it the way Open5GS documents (`meson` and `ninja`); the fork adds no
extra steps. The MBS functions are not separate daemons — the MB-SMF and
MB-UPF are merged into `open5gs-smfd` and `open5gs-upfd`, which is why the
session API below is served by the SMF.

**Do not mix binaries with upstream Open5GS.** The fork changes shared
libraries in incompatible ways, and because every daemon loads the same ones,
an upstream binary next to the fork's libraries will crash at startup. Build
everything from the fork.

For MBS you need nine network functions:

```
open5gs-nrfd  open5gs-scpd  open5gs-amfd  open5gs-smfd  open5gs-upfd
open5gs-ausfd open5gs-udmd  open5gs-udrd  open5gs-pcfd
```

`open5gs-pcfd` is easy to overlook and not optional: the AMF asks it for an AM
policy during registration, and without it every UE is rejected with cause 95,
"semantically incorrect message", which says nothing about the real problem.
It also needs MongoDB to be up before it starts, so the compose file waits for
the database to answer before starting the core.

The core also needs a `tun` interface for the user plane (`ogstun`, as
Open5GS documents). The MB-UPF routes the session's multicast group into it
by itself (`upf.mbs.multicast_router` in `core.yaml`); for that it needs the
kernel's multicast routing to itself, so do not run a routing daemon such as
`smcrouted` next to it.

Package the result however you like. The compose file expects the image as
`open5gs_core:mbs-mc`; to use another name, set `CN_IMG`. What it expects of
that image:

* the core reachable at `192.168.77.10`, with the AMF listening for NGAP and
  the SMF's service-based interface on `127.0.0.4:7777`;
* its configuration read from `/container/open5gs/core.yaml`, which the
  compose file mounts from `core.yaml` next to it. That file is an ordinary
  Open5GS configuration with two MBS additions: `smf.mbsServiceArea`, where a
  broadcast session created without a service area is delivered, and
  `nrf.serving`, the PLMN of the TMGIs. If your packaging reads its
  configuration somewhere else, change the mount to match.

The subscribers are imported into MongoDB on first start, by
`provision-subscribers.sh` in the same directory.

## Build the images

Ready gNB and UE images are on Docker Hub, next to the core. Pull the three
and tell the compose file their names in a `.env` file next to it, which
`docker compose` reads in every terminal; then continue at
[Start everything](#start-everything):

```bash
docker pull phinetech/open5gs_core:mbs-mc-71802f518
docker pull phinetech/oai-gnb:mbs-b4ff5c0799
docker pull phinetech/oai-nr-ue:mbs-b4ff5c0799
cat > ~/openairinterface5g/ci-scripts/yaml_files/5g_rfsimulator_mbs/.env <<'EOF'
CN_IMG=phinetech/open5gs_core:mbs-mc-71802f518
REGISTRY=phinetech/
TAG=mbs-b4ff5c0799
EOF
```

To use images of your own instead, remove that `.env`.

They are built from commit `b4ff5c0799` of the branch `mbs-tutorial-images`
of https://github.com/phinetech/openairinterface5g: the branch `mbs` of this
tutorial with two UE fixes on top, one broadcast HARQ process per transport
block in turn (without it a UE can crash under broadcast traffic) and the
length octet of the TMGI in the MBS containers (without it the core above
finds no session for a multicast join).

To build them yourself, check out that commit and build on the shared
`ran-base` and `ran-build` images; see [docker/README.md](../docker/README.md).

```bash
cd ~/openairinterface5g
git remote add phinetech https://github.com/phinetech/openairinterface5g.git
git fetch phinetech mbs-tutorial-images && git checkout b4ff5c0799
docker build . -f docker/Dockerfile.base.ubuntu  --tag ran-base:latest
docker build . -f docker/Dockerfile.build.ubuntu --tag ran-build:latest
docker build . -f docker/Dockerfile.gNB.ubuntu   --tag oai-gnb:mbs
docker build . -f docker/Dockerfile.nrUE.ubuntu  --tag oai-nr-ue:mbs
```

The compose file picks those up through `TAG`, which defaults to `mbs`. After
a code change, build `ran-build` and both images again.

## Start everything

```bash
cd ~/openairinterface5g/ci-scripts/yaml_files/5g_rfsimulator_mbs
docker compose up -d
```

The log lines shown in this tutorial leave out the timestamp and the log level
letter at the start of each line, and the `[SCTP n]` of NGAP messages; the
values (TMGI, G-RNTI, TEID) differ from run to run.

Wait until each UE has an address:

```bash
for n in 1 2 3; do docker exec mbs-ue$n ip -4 addr show oaitun_ue1; done
```

If no `oaitun_ue1` appears and the UE log ends in a registration reject,
check the core first — see the note on `open5gs-pcfd` above.

## Create the broadcast session

The MB-SMF allocates the TMGI and tells the gNB over NGAP. The application
server `mbs-as` (`192.168.77.20`) sends to `239.0.0.25`; together they are the
source-specific multicast address of the session.

```bash
docker exec mbs-cn curl -s --http2-prior-knowledge -X POST \
  -H 'Content-Type: application/json' \
  -d '{"mbsSession":{"ssm":{"sourceIpAddr":{"ipv4Addr":"192.168.77.20"},
       "destIpAddr":{"ipv4Addr":"239.0.0.25"}},"tmgiAllocReq":true,
       "serviceType":"BROADCAST","snssai":{"sst":1},
       "mbsServiceArea":{"tais":[{"plmnId":{"mcc":"999","mnc":"70"},"tac":"000001"}]}}}' \
  127.0.0.4:7777/nmbsmf-mbssession/v1/mbs-sessions
```

The gNB log now shows the session arriving and the group being created, with
the first free MTCH LCID, 32:

```bash
docker logs mbs-gnb 2>&1 | grep -E "Broadcast session|MBS: broadcast bearer|joined group|listening for the broadcast|PTM RLC entity|added MBS broadcast session|added MRB"
```

```
[NGAP]   Broadcast session setup: TMGI 53016499f907 (6 octets)
[NGAP]   Broadcast session user plane: group 232.0.0.4 source 192.168.77.10 C-TEID 0x000043ef
[NGAP]   Broadcast session setup acknowledged
[E1AP]   MBS: broadcast bearer context for TMGI 53016499f907, MRB 1, SST 1
[GTPU]   MBS: joined group 232.0.0.4 from 192.168.77.10 on 192.168.77.101, port 2152
[GTPU]   MBS: listening for the broadcast session on TEID 0x43ef
[RLC]    9329: added PTM RLC entity of MRB 1 on LCID 32
[NR_MAC] added MBS broadcast session G-RNTI 9329: LCID 32, HARQ feedback disabled, PTM HARQ processes 0x0000, DCI 4_0
[PDCP]   100009329: added MRB 1 (SN size 12)
```

Nothing is sent to the UEs for it. The gNB puts it on the MCCH from the next
modification period on, at most 640 ms later, and flags the change in the
PDCCHs of the MCCH. Each UE then reads the MCCH again and says so in its own
log:

```
[NR_RRC] MBS: MCCH acquired
[RLC]    0000: added PTM RLC entity of MRB 32 on LCID 32
[NR_RRC] MBS: broadcast sessions are delivered on oaimbs_ue1 (169.254.0.1)
[PDCP]   0: added MRB 32 (SN size 12)
[NR_RRC] MBS: broadcast session with service ID 530164 announced on G-RNTI 9329, MTCH on LCID 32
```

Wait for this last line on all three UEs before sending:

```bash
for n in 1 2 3; do docker logs mbs-ue$n 2>&1 | grep "broadcast session with service ID"; done
```

Note the group address the core chose (`232.0.0.4` above) is not the one the
application sends to: the core distributes the session to a group of its own.

## Send broadcast traffic and watch it arrive

What a UE receives on a broadcast session is written to its broadcast
interface, `oaimbs_ue1` (address 169.254.0.1, link-local and not routed): a
broadcast session belongs to no PDU session, so it does not go to
`oaitun_ue1`. Counting the packets the interface took in is enough. Read the
counter before sending:

```bash
for n in 1 2 3; do
  docker exec mbs-ue$n cat /sys/class/net/oaimbs_ue1/statistics/rx_packets > /tmp/ue$n.before
done
```

Send twenty packets from the application server:

```bash
for i in $(seq 20); do
  docker exec mbs-as sendip -p ipv4 -is 192.168.77.20 -id 239.0.0.25 239.0.0.25
  sleep 0.2
done
```

Count what each UE received:

```bash
for n in 1 2 3; do
  after=$(docker exec mbs-ue$n cat /sys/class/net/oaimbs_ue1/statistics/rx_packets)
  echo "ue$n: $((after - $(cat /tmp/ue$n.before))) of 20"
done
```

All three receive the same packets from **one** transmission on the G-RNTI,
and the three counts are the same for that reason.

Expect 20 of 20. Broadcast has no feedback: the gNB does not know who is
listening, so nothing is retransmitted and what is lost stays lost.

To check the first batch automatically, run `python3 ci-scripts/tests/mbs-broadcast.py`
from the repository root instead of the counter and send loops above. Use a fresh
session, wait for all three UEs to announce it, and send no warm-up traffic: the
check expects the session's first PTM transmissions.

The gNB counts what it sent in its periodic statistics, and does so with no
UE in the cell as well:

```
MBS broadcast session G-RNTI 9329: 20 PTM transmissions, 460 bytes, MCS 9
```

### Receive-only UE

A broadcast session needs nothing from the UE: one preconfigured, or told
about the session at application level, "does not need to interact with
network" (TS 23.247 §7.3.1). Start the UE with `--mbs-receive-only` and it
camps on the cell without random access or registration, so its uplink is
never used. It reads SIB20 and the MCCH, receives the announced sessions,
and delivers them on `oaimbs_ue1` as above. Such a UE needs no subscriber in
the core, and any unicast traffic of the application goes over another
network.

For a broadcast with something to watch — the ASCII Star Wars movie on two
UEs, and a third UE that is switched on while it plays and joins it — see
the [MBS video broadcast tutorial](MBS_Video_Broadcast_Tutorial.md).

## Multicast

A multicast session is created the same way, with `"serviceType":"MULTICAST"`,
and with `"anyUeInd":true`, so that any UE whose subscription allows MBS may
join it. The application server sends to `239.0.0.26` for it. The TMGI the
core allocates is what the UEs join, so the command keeps it in `TMGI`: the
MBS Service ID the core reports, followed by the PLMN 999/70 as it is coded in
a TMGI (`99f907`).

```bash
TMGI=$(docker exec mbs-cn curl -s --http2-prior-knowledge -X POST \
  -H 'Content-Type: application/json' \
  -d '{"mbsSession":{"ssm":{"sourceIpAddr":{"ipv4Addr":"192.168.77.20"},
       "destIpAddr":{"ipv4Addr":"239.0.0.26"}},"tmgiAllocReq":true,
       "serviceType":"MULTICAST","anyUeInd":true,"snssai":{"sst":1},
       "mbsServiceArea":{"tais":[{"plmnId":{"mcc":"999","mnc":"70"},"tac":"000001"}]}}}' \
  127.0.0.4:7777/nmbsmf-mbssession/v1/mbs-sessions \
  | python3 -c 'import json, sys; print(json.load(sys.stdin)["mbsSession"]["tmgi"]["mbsServiceId"].lower() + "99f907")')
echo "TMGI $TMGI"
```

Nothing is on the air yet: a multicast session reaches the cell with its
first member. ue1 and ue2 join, over the telnet server of each UE; ue3 does
not:

```bash
echo "ciUE mbs_join $TMGI" | nc -q1 192.168.78.201 9090
echo "ciUE mbs_join $TMGI" | nc -q1 192.168.78.202 9090
```

Each UE confirms, with its telnet prompt after it:

```
UE 0 asked to join multicast MBS session TMGI a018ad99f907
softmodem_5Gue>
```

With the first member, the gNB creates the group and asks the core for the
session's data:

```bash
docker logs mbs-gnb 2>&1 | grep -E "multicast group for TMGI|[Dd]istribution setup"
```

```
[NR_MAC] MBS: multicast group for TMGI a018ad99f907 on G-RNTI 1782, MRB 2
[NGAP]   MBS: distribution setup request for multicast session a018ad99f907
[NGAP]   Distribution setup response: shared NG-U transport on 232.0.0.5 from 192.168.77.10, TEID 0xfacb
```

Count on `oaitun_ue1` this time: a multicast session is associated with the
PDU session of each member. Send twenty packets and compare:

```bash
for n in 1 2 3; do
  docker exec mbs-ue$n cat /sys/class/net/oaitun_ue1/statistics/rx_packets > /tmp/ue$n.before
done
for i in $(seq 20); do
  docker exec mbs-as sendip -p ipv4 -is 192.168.77.20 -id 239.0.0.26 239.0.0.26
  sleep 0.2
done
for n in 1 2 3; do
  after=$(docker exec mbs-ue$n cat /sys/class/net/oaitun_ue1/statistics/rx_packets)
  echo "ue$n: $((after - $(cat /tmp/ue$n.before))) of 20"
done
```

Expect 20 of 20 on ue1 and ue2, and 0 on ue3, which did not join. Members
acknowledge every transport block, and a NACK is answered with a
retransmission to that UE alone, point-to-point.

To do the same automatically on a fresh deployment, run
`python3 ci-scripts/tests/mbs-multicast.py` from the repository root instead
of the steps of this section: it creates the session, lets ue1 and ue2 join,
and checks 20/20/0.

## Broadcast and multicast together

The broadcast session (DCI 4_0) and the multicast session (DCI 4_2) are now
both in the cell, each with its own G-RNTI and MTCH LCID. A UE decodes one
PDSCH per slot, so the gNB sends one of them per slot, the two taking turns.
Send to both at once:

```bash
cd ~/openairinterface5g
python3 ci-scripts/tests/mbs-broadcast-multicast.py
```

It sends twenty packets on each, interleaved. ue1 and ue2 receive all forty,
the broadcast session's on `oaimbs_ue1` and the multicast session's on
`oaitun_ue1`; ue3 receives the twenty of the broadcast session.

## Leave the multicast session

ue2 leaves; ue1 keeps receiving, and the gNB releases ue2's G-RNTI and bearer
in an RRCReconfiguration:

```bash
echo "ciUE mbs_leave $TMGI" | nc -q1 192.168.78.202 9090
```

When ue1 leaves as well, the group has no member left: the gNB takes the
session off the air, leaves its tunnel and gives it back with Distribution
Release.

```bash
echo "ciUE mbs_leave $TMGI" | nc -q1 192.168.78.201 9090
sleep 3
docker logs mbs-gnb 2>&1 | grep -E "last member|[Dd]istribution release"
```

```
[NR_MAC] MBS: last member left, multicast group for TMGI a018ad99f907 on G-RNTI 1782 released
[NGAP]   MBS: distribution release request for multicast session a018ad99f907
[NGAP]   Distribution release response
```

The same happens when the last member's UE is released by the gNB rather than
leaving.

## Release the session

Delete the session at the core:

```bash
docker exec mbs-cn curl -s --http2-prior-knowledge -X DELETE \
  127.0.0.4:7777/nmbsmf-mbssession/v1/mbs-sessions/1
```

The core sends `BroadcastSessionReleaseRequest`. The gNB leaves the group and
removes the session from the MCCH from its next modification period on, and
every UE stops receiving it when it reads the changed MCCH:

```bash
sleep 2
docker logs mbs-gnb 2>&1 | grep -E "Broadcast Session Release|broadcast user plane released|broadcast session for TMGI .* released"
docker logs mbs-ue1 2>&1 | grep "not announced anymore"
```

```
[NGAP]   Broadcast Session Release initiating message
[E1AP]   MBS: broadcast user plane released, TEID 0x43ef
[NR_MAC] MBS: broadcast session for TMGI 53016499f907 released, G-RNTI 9329
[NR_RRC] MBS: broadcast session with MTCH on LCID 32 not announced anymore
```

A session created afterwards is announced and received like the first one.
The gNB can also release a session without the core, through the telnet
command `rrc release_mbs_broadcast`.

## Stop

```bash
cd ~/openairinterface5g/ci-scripts/yaml_files/5g_rfsimulator_mbs
docker compose down -v
```

`-v` throws away the MongoDB volume, so the subscribers are imported again on
the next start.

## Unit tests

The DCI formats, the MCCH and SIB20 have unit tests that need no deployment.
They build on the host, which needs OAI's build dependencies
(`./build_oai -I` in `cmake_targets` installs them once), and building all
the tests takes a while:

```bash
cd ~/openairinterface5g
mkdir -p build && cd build
cmake .. -GNinja -DENABLE_TESTS=ON && ninja tests
ctest -R 'DciFormat|McchMessage' --output-on-failure
```

They pack DCI formats 4_0, 4_1 and 4_2 with the gNB code and read them back
with the UE code, check the MCCH change notification, and decode the
MCCH-Message and SIB20 the gNB encodes.

## Known gaps

* **The MCCH is sent on one beam**, that of the first SSB, in the first slot
  of its window that has room, and fits in one transport block (no RLC
  segmentation). Its schedule is fixed (`nr_radio_config.h`), the CFR is the
  initial DL BWP, and `searchSpaceMCCH` and `searchSpaceMTCH` are the same
  search space, which may not be zero.
* **The UE keeps one RLC entity per LCID for all its MBS sessions**, rather
  than per G-RNTI and LCID. The gNB therefore holds back the LCID of a
  released broadcast session for three MCCH modification periods before
  giving it to another session.
* **Multicast needs a monolithic gNB too**: F1AP Multicast Context Setup and
  the multicast part of UE Context Modification (TS 38.473) are not
  implemented. NACK-only HARQ-ACK, PTM retransmissions and a CFR smaller than
  the BWP (TS 38.213 §18) are not either.
* **An OAI UE whose registration is rejected stops reading system
  information**, so it does not find a broadcast session either, although
  the broadcast interface needs no registration.

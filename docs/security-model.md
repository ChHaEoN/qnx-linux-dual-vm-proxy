# Phase 5 — Security model (cybersecurity overlay)

> **Study-level only; not 21434 evidence. TARA here is illustrative,
> not the work-product a real programme would audit.**

> Where KVM comes up here: the `startup-qemu-virt` that booted QNX under KVM was rebuilt by this project, is not a
> QNX-supported configuration, and no timing claim attaches to the boot.

> **Status:** study-level scaffold. Phase 4 has closed; Phase 5 has not started as a
> dedicated phase. §2 below has been pre-populated with a
> Phase 1 starting-point TARA (cloud twin only, pre-IPC) by the
> Cyber-Analysis agent — see [tara/phase1-cloud-tara.md](tara/phase1-cloud-tara.md)
> for the full underlying analysis. Likelihood/Impact ratings are
> qualitative L/M/H using ISO/SAE 21434 vocabulary.

This document is the cybersecurity-overlay deliverable. It pairs with
the FuSa overlay (the Phase-1 FMEA worksheet in
[`fusa/phase1-cloud-bringup-fmea.md`](fusa/phase1-cloud-bringup-fmea.md)) — both
are **study-level** artefacts, not certification evidence. The aim is
to demonstrate that the project can be discussed in ISO/SAE 21434 and
ISO 26262 vocabulary without overclaiming compliance.

---

## 1. Scope of analysis

Boundary of the system under analysis:

> **Topology note (ADR-002, ratified 2026-06-11):** the bullets below and the
> STRIDE tables in §2 are a pre-Phase-4 scaffold written against the original
> two-VM-over-`br0` cloud design, which the QHV pivot **falsified** for the
> cloud leg. Per [ADR-002](phase2-topology-decision.md) the cloud leg is
> QNX-host ↔ QNX-guest over the `qvm` `virtio-console` vdev (no `br0`/tap,
> host `io-sock` down); the `br0`/virtio-net heterogeneous path lives on
> **Phase 3 / Orin** only. The `br0`-based threats below therefore apply to the
> Orin leg (Phase 3+); the cloud-leg threat model is reconciled in the Gate
> Addendum of [tara/phase1-cloud-tara.md](tara/phase1-cloud-tara.md). These
> tables are re-derived against the measured system when Phase 5 starts.

- The QNX Safety guest (in QEMU)
- The Linux Compute side — **Phase 3 / Orin only** (L4T native); there is no Linux guest on the cloud leg (ADR-002)
- The IPC channel between them: cloud leg = QNX-host ↔ QNX-guest over the `qvm` `virtio-console` vdev; Orin leg = virtio-net via host bridge `br0`
- The host — as built: the Windows PC running QEMU TCG (cloud leg), L4T running QEMU (Orin plain leg), or the QNX Hypervisor host, which replaces L4T while it runs (Orin native, Phase 3b); Linux on Graviton was the design — included as **trusted base**, not as part of attack surface
- The QNX IFS build pipeline on the cloud-twin x86_64 build host

Out of scope:

- AWS account-level security (IAM, network ACLs) — repo policy only states "do not commit `.pem`/`.env`"
- Physical security of the boards (the Orin, the Pi 4 and the Pi 5) and of their switch
- Any CAN or vehicle-network attack surface (none in this design); the boards' Ethernet switch and the Orin's
  cloud link are in scope from the 2026-12-20 amendment below
- DRIVE OS production security posture (this is a personal project, not a customer engagement)

---

## 2. STRIDE threat model (per-component skeleton)

> Phase 1 cloud-twin starting-point ratings populated by the
> Cyber-Analysis agent. The Mitigation column references mechanisms
> Cyber-Design **will specify** in Phase 5 — these are placeholders,
> not commitments produced by Cyber-Analysis. Ratings are L/M/H per
> ISO/SAE 21434-style qualitative scales (see TARA doc for the rubric).

### 2.1 QNX Safety guest

| Threat | STRIDE | Likelihood | Impact | Mitigation |
|---|---|---|---|---|
| Spoofed `linux-client` connecting to `qnx-server` | **S**poofing | M — single-host attacker on `br0` can craft any source MAC/IP; no auth in Phase 1 | M — wrong commands reach Safety guest; *cyber-FuSa candidate* if Phase 2 IPC carries any safety-relevant payload | Static IP allow-list on QNX side; future: mTLS |
| Frame replay | **T**ampering | L — Phase 1 has no live IPC traffic to replay; rises to M in Phase 2 once `qnx-server` is up | M — duplicate command may re-arm a Safety action; *cyber-FuSa candidate* | Sequence-number monotonicity check |
| Repudiation of message origin | **R**epudiation | L — same-host attack surface; logs sit on host fs | L — no audit obligation in study scope | Log sequence + timestamp pairs at server |
| Frame disclosure (eavesdrop on `br0`) | **I**nformation Disclosure | M — anyone with root on the runtime host can `tcpdump br0`; cleartext virtio-net | L — Phase 1 boot traffic carries no secrets; rises to M only if SSH keys or NCEULA-restricted blobs ever traverse `br0` | Threat is host-internal; encryption deferred |
| Flooding causing buffer exhaustion | **D**enial of Service | M — co-resident Linux guest can saturate `tap-qnx` trivially; no rate limiting | M — QNX boot or Phase 2 listener stalls; *cyber-FuSa candidate* (loss-of-availability of Safety guest is a hazard pattern) | Rate limit on accept(); bounded queue |
| Privilege escalation via virtio-net driver | **E**levation of Privilege | L — QNX virtio-net is mature, KVM virtio backend is well-audited; no public 0-day on Phase 1 baseline | H — guest→host break = full runtime-host compromise = both VMs lost; *cyber-FuSa candidate* | QNX guest runs as least-privileged user; rely on QEMU isolation |

### 2.2 Linux Compute side

| Threat | STRIDE | Likelihood | Impact | Mitigation |
|---|---|---|---|---|
| Spoofed `qnx-server` peer (rogue process binds to expected port) | **S**poofing | M — Linux cloudimg ships with broad userspace; any local process can bind unprivileged ports | M — `linux-client` mis-routes commands; *cyber-FuSa candidate* in Phase 2 | Static peer-IP pinning; future: mTLS |
| Tampered cloudimg (supply-chain) | **T**ampering | L — Ubuntu cloudimg fetched over HTTPS with apt signing; checksum verified on download | H — compromised guest kernel = persistent foothold in runtime host's KVM scheduling domain | Pin cloudimg SHA256 in `bootstrap-runtime-host.sh`; signed apt repos |
| Repudiation of guest-side command origin | **R**epudiation | L — single-developer scope | L — no audit need in study scope | Same as §2.1 |
| Cleartext payload eavesdrop via host `tcpdump` | **I**nformation Disclosure | M — root-on-host trivially captures bridge traffic | L (Phase 1 boot only) → M (Phase 2 IPC payloads) | Encryption deferred; payload kept non-secret in Phase 1 |
| Inbound `br0` flood from QNX side or external | **D**enial of Service | M — no firewalling in `setup-bridge.sh`; bridge is open within host namespace | L — Linux kernel network stack absorbs reasonable load; M only at sustained line-rate | Bounded socket buffers; future: nftables on `br0` |
| Container/guest-kernel exploit reaching host | **E**levation of Privilege | L — Ubuntu kernel CVE patch latency; KVM hardened | H — full runtime-host compromise; *cyber-FuSa candidate* | Keep host & guest kernels patched; KVM isolation as trust boundary |

### 2.3 Host bridge `br0`

| Threat | STRIDE | Likelihood | Impact | Mitigation |
|---|---|---|---|---|
| Misbehaving guest spoofs the *other* guest's MAC on the bridge | **S**poofing | H — Linux bridge does not validate source MAC by default; trivial with `ip link set address` inside a guest | M — peer guest receives forged frames; *cyber-FuSa candidate* in Phase 2 | Future: bridge MAC-filter / ebtables rules |
| Tampered bridge config (`brctl` / `ip link` after bring-up) | **T**ampering | M — anyone with `CAP_NET_ADMIN` on the host can reconfigure; SSH access = root in this lab | H — silent re-routing of all inter-VM IPC; *cyber-FuSa candidate* | Bridge bring-up by systemd unit; config diff tripwire (deferred) |
| Repudiation of bridge config changes | **R**epudiation | M — no auditd by default | L — single-developer scope | Future: auditd rules on `ip`/`brctl` |
| Promiscuous capture on `br0` | **I**nformation Disclosure | H — `tcpdump -i br0` is one command; bridge is by design a shared L2 domain | L (Phase 1) → M (Phase 2 once payloads carry semantically meaningful data) | Bridge is host-internal only; no external exposure; payload encryption deferred |
| Broadcast / ARP flood across bridge | **D**enial of Service | M — no storm control on Linux bridges by default | M — both guests degrade simultaneously; *cyber-FuSa candidate* (common-cause loss) | Future: Linux bridge `flood` controls / port rate limits |
| Bridge → host kernel pivot via L2 stack vuln | **E**levation of Privilege | L — Linux bridging is mature code | H — host kernel compromise = full collapse of trust model; *cyber-FuSa candidate* | Keep host kernel patched; bridge attack surface is the trusted base per §1 scope |

### 2.4 IFS build pipeline

| Threat | STRIDE | Likelihood | Impact | Mitigation |
|---|---|---|---|---|
| Attacker authenticates to build host with stolen SSH key | **S**poofing | M — SSH key sits on dev workstation (Macbook); no hardware-backed key in Phase 1 | H — attacker can build & sign arbitrary IFS that the runtime host will boot trustingly | Future: hardware-backed SSH (Secure Enclave / YubiKey); `.ssh/config` hardening |
| Tampered `mkqnximage` inputs (build script, config, kernel-args) | **T**ampering | L — repo is single-developer git; PRs reviewed by self | H — silently malicious IFS reaches both twins; *cyber-FuSa candidate* (corrupted Safety guest = direct hazard) | Git history as audit; future: signed commits |
| Accidental commit of QNX SDK / IFS binary (NCEULA breach) | **R**epudiation / compliance | M — easy to mistype `git add`; `.gitignore` is conservative but not absolute | M — license breach (legal/operational impact, not safety); reputational | `.gitignore` covers `*.bin`/`*.img`/`*.vmdk`/`output/`/`qnx800/`; manual audit per Phase boundary (see §4) |
| `scp` of IFS over untrusted network leaks binary | **I**nformation Disclosure | L — scp uses SSH; AWS internal traffic only | M — NCEULA breach if intercepted blob redistributed | Default SSH transport; do not put IFS on public buckets |
| Build-host CPU starvation / runaway build | **D**enial of Service | L — single-tenant t3.medium | L — delayed build only; no safety impact | Cost discipline; teardown.sh |
| Compromised build host produces backdoored IFS | **E**levation of Privilege | L — t3.medium is single-purpose; hardened Ubuntu | H — every downstream guest boots untrusted code; *cyber-FuSa candidate* | Build host treated as part of TCB; future: ephemeral build host per release |

---

## 3. Secure-boot framing

The project does **not** implement a secure-boot chain. This section
exists so the gap is documented rather than glossed over.

| Layer | Real DRIVE OS | Cloud twin | HW twin |
|---|---|---|---|
| Hardware root of trust | Tegra fuses | None | Orin Nano fuses exist but not used by this project |
| First-stage bootloader | NVIDIA-signed | None: QEMU loads the IFS with `-kernel`, no firmware chain | JetPack UEFI (default) |
| OS kernel signature check | Yes | No | No (the project enables no secure-boot feature of the firmware and extends no measurement) |
| Hypervisor signature check | Yes | No (`qvm` inside the host IFS, unsigned) | n/a on the plain leg (no HV); No for native `qvm` (Phase 3b: unsigned, entered by kexec from L4T) |
| Guest IPL signature check | Yes | No (mkqnximage IFS, unsigned) | No (same IFS) |

**What the project can study (not implement):** the bootloader chain
paradigm itself. This project boots an unsigned IFS and has no secure-boot
chain of any kind; see [drive-os-comparison.md](drive-os-comparison.md).

---

## 4. NCEULA compliance audit

The QNX Everywhere NCEULA imposes specific redistribution constraints
that are **directly checkable in the repo**:

| Check | Pass criterion | Tool |
|---|---|---|
| No QNX SDK files committed | `find . -path ./.git -prune -o -size +50k -print` returns no QNX-derived files | one-liner |
| No QNX IFS / disk images committed | `git log --all --diff-filter=A --name-only` shows no `*.bin`, `*.img`, `*.vmdk` ever staged | git-fsck-equivalent |
| No QNX kernel / qcc-built ELFs | `find . -name '*.elf' -o -name '*.qnx*'` empty | grep |
| `.gitignore` covers all of the above | spot-check | manual |

The Cybersecurity Agent runs this audit at every Phase boundary.

---

## 5. Supply-chain hygiene

| Concern | Mitigation in this repo |
|---|---|
| AWS credentials leak via committed `.pem` | `.gitignore` excludes `*.pem`, `*.key`, `.env` |
| Hard-coded EC2 instance IDs in scripts | All scripts read from env or take args; `.ec2-instance-id` is `.gitignore`'d |
| Unauthenticated package install | `bootstrap-*.sh` uses `apt-get` (signed repos) only; no `curl | bash` patterns |
| Third-party github code injected without review | `joexue/qemu-virt` is the only third-party BSP candidate; pinned to a specific commit when used (Phase 2+) |

---

## 6. ISO/SAE 21434 framing (study-level)

The project's threat model and supply-chain hygiene map onto 21434
work-product categories like this — for *study*, **not** as
compliance evidence:

| 21434 work product | This project's analogue |
|---|---|
| TARA (threat analysis & risk assessment) | §2 STRIDE table above (qualitative, no risk values) |
| Cybersecurity concept | §1 scope + §3 secure-boot gap framing |
| Supplier capability evaluation | n/a — no suppliers; all components are open-source or under NCEULA |
| Vulnerability management | Project is personal; no real CVE intake; framing only |

The intent is that the project owner can fluently discuss what each
21434 work product *is* and how a real DRIVE OS programme would
produce it, without claiming to have produced one here.

---

## 2026-05-07 amendment — build-host pivot

> **Study-level only; not 21434 evidence. TARA here is illustrative,
> not the work-product a real programme would audit.**

The 2026-05-07 [findings.md](findings.md) entry pivots the primary
build host from "AWS t3.medium x86_64 Ubuntu" to "**local Windows
PC**", with EC2 retained as a documented fallback. As a side effect,
the dev workstation (formerly: Macbook macOS) and the build host
(formerly: separate EC2 instance) collapse into a **single Windows
machine** that now plays both roles. The runtime host (c7g.large
Graviton) is unchanged.

The detailed amendment to the threat catalogue — including the new
threat IDs **T22..T28**, the revised feasibility ratings for **T16,
T20, T21**, and the new asset **A11** (Windows user-profile
directory) — lives in [tara/phase1-cloud-tara.md](tara/phase1-cloud-tara.md)
under the same date heading. Only the STRIDE rows that change because
of the pivot are restated below; the §2 tables above are otherwise
unchanged.

The pivot is best understood as a **friction/cost optimisation whose
net security effect is non-obvious**: it removes the SSH-between-two-hosts
boundary and the entire EC2-build-host attack surface (IMDS, IAM-role,
keypair, snapshot exfiltration), but it adds Windows-native surfaces
(NTFS ACLs, Defender / SmartScreen telemetry, optional consumer
cloud-sync clients, Windows-native QNX SW Center installer supply
chain) and it concentrates source-tree + build-environment + IFS
production + scp credentials onto a **single foothold target**. See
the TARA amendment §H for the full honest-framing paragraph.

### Revised STRIDE rows (delta only)

The rows below replace the corresponding rows in §2.1–§2.4 *only when
the primary path (Windows build host) is in use*. The fallback path
(EC2 build host) retains the §2 ratings.

#### 2.4 IFS build pipeline — revised rows

| Threat | STRIDE | Likelihood | Impact | Mitigation |
|---|---|---|---|---|
| Attacker authenticates to build host with stolen SSH key (revised: T16) | **S**poofing | **H** — single Windows PC holds private key, source tree, SDP install, and scp credentials in one place; `%USERPROFILE%\.ssh\` ACL hardening is not enforced by ssh on Windows the way 0600 is on POSIX | H — attacker can build & sign arbitrary IFS that the runtime host will boot trustingly, *and* ship it in the same session | Cyber-Design to specify; Cyber-Analysis does not propose |
| Build-host CPU starvation / runaway build (revised: T20) | **D**enial of Service | M — multi-tenant developer PC (browser, IDE, video calls) vs. previous single-purpose t3.medium | L — delivery delay only; integrity unaffected | Cyber-Design to specify |
| Compromised build host produces backdoored IFS (revised: T21) | **E**levation of Privilege | M — general-purpose Windows PC has materially broader attack surface than single-purpose hardened Ubuntu EC2 (web browsing, email, third-party software updates, USB, OEM utilities) | H — every downstream guest boots untrusted code; *cyber-FuSa candidate* | Cyber-Design to specify; treat build host as part of TCB |

#### 2.4 IFS build pipeline — new rows

| Threat | STRIDE | Likelihood | Impact | Mitigation |
|---|---|---|---|---|
| QNX Software Center Windows-native installer supply-chain compromise (T22) | **T**ampering | L — vendor-distribution attack; one-shot per release | H — malicious SDP install tree → backdoored IFS → *cyber-FuSa candidate* | Cyber-Design to specify |
| Windows Defender / third-party AV quarantines `mkqnximage` artefact mid-build, producing a truncated IFS (T23) | **T**ampering (against A1 integrity; non-malicious actor) | H — on-access scanning of large generated binaries is a known integrity-failure mode; no attacker required | H — corrupted Safety guest IFS may boot into a degraded state; *cyber-FuSa candidate* | Cyber-Design to specify; coordinate with FuSa-Design |
| OneDrive / Dropbox / iCloud-for-Windows silently syncs SDP install tree, repo, IFS, or `%USERPROFILE%\.ssh\` to a personal cloud account (T24) | **I**nformation Disclosure | H — default Windows installs increasingly redirect `Documents` to OneDrive without prominent UI; automatic / continuous | M — NCEULA breach (A8 / A1 redistribution) and key-material exposure if `.ssh` is in a synced root; chains into T16 | Cyber-Design to specify; coordinate with NCEULA audit (§4) |
| Windows local-privilege-escalation pivot into build pipeline (T25) | **E**levation of Privilege | M — known LPE attack surface from third-party services / UAC-bypass on consumer Windows | H — chains into T21; *cyber-FuSa candidate* | Cyber-Design to specify |
| NTFS ACL / Win32-OpenSSH key-permission mismatch exposes `%USERPROFILE%\.ssh\id_*` to other local accounts or services (T26) | **S**poofing | H — Win32-OpenSSH does not enforce 0600-equivalent permissions automatically; many tutorials skip the `icacls` step | M — chains into T16 / T21 once on runtime host | Cyber-Design to specify |
| Windows SmartScreen / Defender cloud-protection auto-submission of build artefacts to Microsoft (T27) | **I**nformation Disclosure | H — automatic by default for unfamiliar binaries on consumer Windows | M — NCEULA: blob copy on Microsoft infrastructure outside developer's licensed possession | Cyber-Design to specify; coordinate with NCEULA audit (§4) |
| Single-machine compromise yields source + build env + IFS production + scp credentials in one foothold (T28; topology blast-radius amplifier) | **E**levation of Privilege | H (post-foothold; gating rate is the upstream foothold threat) | H — *cyber-FuSa candidate*; structural delta from the Phase 0 two-host model | Cyber-Design to specify; modelling-choice question OQ-7 in TARA amendment |

### What this amendment does NOT demonstrate

- It remains a **study-level** STRIDE delta, not 21434 audit evidence.
- The new Windows-native ratings are **enumerated, not measured**. T23 (AV quarantine), T24 (cloud-sync), T26 (NTFS ACL drift), and T27 (SmartScreen submission) have not been verified against a default-configured Windows 11 build host in this repo. The ratings are expert-judgement, consistent with the rest of §2.
- The **net security delta** vs. the old EC2 topology has not been quantified. This amendment lists added surfaces; the TARA amendment §H lists removed surfaces. They are **not** netted into a single verdict, because doing so would require a probability-weighted attack-tree model the project does not have. The honest framing is: the pivot is a cost / friction optimisation whose security effect is non-obvious, and the single biggest open concern is the topology blast-radius concentration captured in T28.

---

## 2026-12-20 amendment — three boards, the switch, updates and the cloud link

> **Study-level only; not 21434 evidence. TARA here is illustrative,
> not the work-product a real programme would audit.**

The current direction spreads the study over three boards on one Ethernet
switch with no uplink ([architecture.md](architecture.md#three-boards)). The
Orin runs the ADAS side on L4T and is the only board with a cloud link. The
Raspberry Pi 4 runs the QNX Hypervisor: its QNX host draws the instrument
cluster, and one Debian guest runs containers. The Raspberry Pi 5 runs Android
Automotive and is reached over adb. The build PC joins the switch on board days.
These paths are new to this model:

- vehicle values that cross the switch between machines: the cluster's feed and
  its backup to the Pi 4, and the VHAL's values to the Pi 5;
- updates: release statements signed by the owner and checked by the updater on
  the Orin; a payload with two slots and a fallback on the Pi 5; and an unsigned
  app update pushed over SSH into the Pi 4's Linux guest;
- a cloud link on the Orin, with the twin's desired state as a downlink and a
  limited set of cockpit settings in it;
- one time for the boards, taken from the Orin over NTP;
- S-CORE's shared-memory files inside the Orin and inside the QNX host.

The §2 tables above cover none of them. The rows below are the STRIDE view;
threat IDs **T35–T50**, assets **A18–A28**, feasibility and risk are in the
[TARA's three-board addendum](tara/phase1-cloud-tara.md#three-board-addendum-2026-12-20--the-switch-updates-and-the-cloud-link).

Assumptions the rows rest on: the switch is an ordinary one with no port
security, and any host on it reaches every other; the cluster's feed is not
authenticated (the cluster checks a datagram's form and order, not its sender);
the Pi 5 runs a development build whose adb can give a root shell, and no project
mechanism is credited for narrowing who may connect; the project enables no
secure-boot feature on any of the three boards.

### Boards' switch and the cluster's feed (A18, A19, A27)

| Threat | STRIDE | Likelihood | Impact | Mitigation |
|---|---|---|---|---|
| Any host on the switch sends the cluster's feed or its backup to the Pi 4's QNX host (T35) | **S**poofing | H — for a host on the switch; reaching the switch is the gate | M — a well-formed false value is drawn; *cyber-FuSa candidate* | none credited; the drop rules reject malformed datagrams only, and SIM marks every picture as simulated |
| A flood from the switch on the Pi 4 host's one port (T36) | **D**enial of Service | H — for a host on the switch | H — the cluster's feed and the Linux guest share the host's port: common-cause loss of both; *cyber-FuSa candidate* | none credited against the flood; without a feed the cluster shows NO DATA, not an old value |
| ARP spoofing or a man in the middle between the Orin, the Pi 4 and the Pi 5 (T37) | **T**ampering / **I**nformation disclosure | H — for a host on the switch | M — the feed, adb traffic and VHAL values are clear text; *cyber-FuSa candidate* | none credited |
| A host on the switch answers as the Orin's time server, or the Orin's own network sources are spoofed (T49) | **S**poofing / **T**ampering | H — for a host on the switch | M — the boards share a false time; a lapsed release statement can pass its expiry check | none credited: NTP here has no authentication; the boards take time from the Orin's address only, which a host on the switch can take |

### Pi 5: adb and the VHAL (A20, A23)

| Threat | STRIDE | Likelihood | Impact | Mitigation |
|---|---|---|---|---|
| A root shell over adb from any host on the switch writes VHAL properties, the payload slots and the verifier's inputs (T38) | **E**levation of Privilege | H — a development build, no key check credited | H — the cockpit can show false values, and the payload's signature check is bypassed by writing behind it; *cyber-FuSa candidate* | none credited; the bridge's own refusals bound only what the bridge writes |

### Update paths (A21, A22, A23, A26)

| Threat | STRIDE | Likelihood | Impact | Mitigation |
|---|---|---|---|---|
| Theft or misuse of a release signing key, a file on the build PC (T40) | **T**ampering | M — a foothold on the PC (T16, T21, T28) | H — a validly signed statement for a malicious image; *cyber-FuSa candidate* | the release kind is signed only after a cloud gate's PASS record; one ledger per key and kind; neither binds the key to hardware |
| Replay of an older valid statement, a downgrade, or a freeze (T41) | **T**ampering | L — with the updater's checks | M — an older app runs, or a fix is withheld until a statement expires | a sequence per kind (anti-rollback), an expiry (`not_after`), a test statement refused while a release is installed, on the Orin; the Pi 5's verifier checks neither sequence nor expiry, so an older signed payload can be pushed again |
| A substituted image in the registry or on the path (T42) | **T**ampering | L — the manifest or the statement names the image by digest | H — *cyber-FuSa candidate* | images pinned by digest, listed in the updater's manifest or named in a signed statement |
| An update cut by power loss, or an image that fails its start or check (T43) | **D**enial of Service (non-malicious) | H — a power cut needs no attacker | M — the wrong app, or none, runs; *cyber-FuSa candidate* | the Orin and the Pi 4's guest: a journal, a reconcile step and rollback to the recorded image; the Pi 5: one trial start, then the previous slot, then the vendor copy. No OS image has A/B slots |
| Whoever holds the guest's SSH key writes its manifest, its images and its updater (T48) | **T**ampering | M — a foothold on the PC that holds the key | M — any image runs in the Linux guest | none against the key's holder: the guest's updates are not signed; the manifest's digests bind an image to what that holder wrote, no more |

### Cloud link and downlink (A24, A25)

| Threat | STRIDE | Likelihood | Impact | Mitigation |
|---|---|---|---|---|
| A compromised operator or account writes the twin's desired state: an image request, a rate, a narrowing, a scenario, or a cockpit setting (T44) | **T**ampering | L — needs the operator's credentials | M — bounded: an image must still be listed in the updater's manifest or named in a signed statement; cockpit keys are allowlisted and range-checked, a local change wins, a stale value expires, and the cockpit part is off by default | the allowlist and the checks named; no signing of desired documents |
| Theft of the twin's device credentials on the Orin, then a false vehicle in the twin (T45) | **S**poofing | M — a foothold on the Orin | L — the twin only, no vehicle effect | mutual TLS to the broker; the breaker cuts the twin's traffic on an alarm (for cost, not trust) |
| The Orin as a pivot between its cloud link and the switch (T39) | **E**levation of Privilege | L — a remote compromise of the Orin first | H — every host on the switch is then reachable; *cyber-FuSa candidate* | none credited between the link and the switch |
| What the uplink discloses (T46) | **I**nformation disclosure | M — read access to the cloud account | L — allowlisted signals of a simulated drive | the frozen allowlist; the `Monitor` branch excluded |

### Inside a board: S-CORE's files (A28)

| Threat | STRIDE | Likelihood | Impact | Mitigation |
|---|---|---|---|---|
| Any local user of the Orin or of the QNX host writes S-CORE's control file or plants an offer (T50) | **T**ampering / **D**enial of Service | M — needs a foothold on that board | M — a false or missing feed on the cluster; *cyber-FuSa candidate* | none credited: the files are open to every local user, and the configurations name no allowed provider or consumer |

The build PC on the switch on board days (T47) adds the PC's foothold (T28)
to all three boards at once: the signing keys, adb and the board consoles sit
on one machine.

### What this amendment does NOT demonstrate

- It is a **study-level** STRIDE delta, not 21434 audit evidence. Every rating
  is expert judgement; no threat was attempted, scanned for or measured.
- A mitigation named here is credited **as the project's code is written**;
  this amendment does not show that it holds against an attacker.
- No board, link or guest isolation is claimed: the switch gives none, and
  §3's secure-boot gap applies to all three boards.
- Nothing here nets the three-board arrangement against the earlier ones.

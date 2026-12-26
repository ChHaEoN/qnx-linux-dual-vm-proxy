# sdv/boardday: the cloud-on board-day preflight

`pf-cloud-day.sh` reads, on the Orin, whether the board is set up as a cloud-on board day needs before the day starts:
the cloud reached through the Wi-Fi, the Ethernet out or on the boards' switch with no uplink, no forwarding between the
two links, and nothing listening on the Wi-Fi side. It reads; it changes nothing.

A day with the Pi 5 up ends with another check, `sdv/aaos/port_closed.py`: the Pi 5's adb network port refuses a
connection (`sdv/aaos/README.md`, the Orin form).

## Command

    orin "bash -s -- --shape out|link [--eth IF] [--connector-env F] [--registry-file F]" < sdv/boardday/pf-cloud-day.sh

The script is fed over the session's stdin from the day's tree, so it is in no deploy set and leaves nothing on the
board; its sha256 at that tree goes in the day's record. A day with the Ethernet out runs it with `--shape out`; a day
on the boards' switch with `--shape link`, and a day that tests an OTA update adds `--registry-file`.

- `--shape` is the day's declared shape, written into the day's runbook line and never guessed by the script:
  - `out`: the Ethernet has no cable (no carrier, or down; no IPv4 address; no global IPv6 address), and no Pi is on a
    link to the Orin;
  - `link`: the Ethernet is on the boards' switch, which has no uplink (carrier; exactly one IPv4 address, inside an
    RFC 1918 /24; no global IPv6 address; no route on it with a gateway, none a default).

  A reading that does not match the declared shape is NOT.
- `--eth` names the Ethernet (default `enP8p1s0`). The Wi-Fi is the one interface with `/sys/class/net/<if>/wireless`;
  none, or more than one, is NOT, and an `--eth` that names the Wi-Fi makes PF-3 and PF-8 NOT.
- `--connector-env` names the board's `connector.env` (default `$HOME/sdv-device/connector.env`); its
  `SDV_TWIN_ENDPOINT` is the IoT endpoint, read and never printed.
- `--registry-file`, on an OTA day only, names ota-lite's root-only registry file, read through `sudo -n`. Its
  `registry` host, and the ECR API and S3 hosts of that host's region, are routed too.

## The checks

| id | check | PASS when |
|---|---|---|
| PF-1 | the Wi-Fi is the uplink | the Wi-Fi is up, has carrier and an IPv4 address; every IPv4 and IPv6 default route names it and no other device, and there is an IPv4 one |
| PF-2 | the cloud's endpoints route through the Wi-Fi | every address `getent ahosts` gives for each host, `ip route get` names the Wi-Fi; a host that does not resolve, or an address with no route, is NOT |
| PF-3 | the Ethernet as declared | as `--shape` above |
| PF-4 | no forwarding between the links | no family forwards (IPv4: `net.ipv4.ip_forward` and the Wi-Fi's and the Ethernet's own `net.ipv4.conf.<if>.forwarding` all 0; IPv6: `net.ipv6.conf.all.forwarding` 0); or, for each family that forwards, the FORWARD policy is DROP and no ACCEPT rule in FORWARD, DOCKER-USER, DOCKER-FORWARD or any chain a jump or goto from them reaches can carry the Wi-Fi to the Ethernet or back, and `nft list ruleset` has no forward hook outside iptables-nft's tables |
| PF-5 | the Ethernet in no bridge | the Ethernet has no master and is not among `br0`'s ports |
| PF-6 | nothing listening on the Wi-Fi side | every listener is bound to loopback, `br0`, `docker0` or (link shape) the Ethernet; a wildcard or Wi-Fi listener passes only as `sshd` tcp 22 or the DHCP client udp 68 on the Wi-Fi |
| PF-7 | the Ethernet rule restated | always PASS: it prints the rule (the Ethernet goes in only on the owner's word, with the Orin off); in the link shape it also says whether the Ethernet's `carrier_down_count` reads zero (observed, no verdict, no count) |
| PF-8 | the record line | `links: wifi <W> uplink; ethernet <E> out|link (no uplink)` |

Each check prints one line, `PF-n PASS <check>` or `PF-n NOT <check>: <why>`. The last line is `pf: ALL PASS` with exit
0, or `pf: NOT <n> of 8` with exit 2. A usage error (no `--shape`, an unknown shape, an unknown or repeated argument, an
`--eth` that is not an interface name) is exit 3, before anything is read. The day's record line is PF-8's words plus the
PC's `COM3: wired, captured`, which this script does not see.

The root reads (`iptables -S`, `ip6tables -S`, `nft list ruleset`, `ss -Hltunp`, the registry file) go through
`sudo -n` only. A refusal, or a read that fails, is NOT, never read as empty. In `iptables -S`'s lines a quoted value (a
comment, a log prefix) is one word and a string option's value is dropped, so a comment's words are never read as the
rule's options; a quote left open is NOT. A chain reached by a jump is judged rule by rule on its own, not narrowed by
the jump's `-i` or `-o`: stricter than the jump, never looser. Nothing printed holds an address, a host name, an SSID,
a MAC or the board's hostname: only interface names, process names and port numbers, and a process name in an
address's form is printed as `?`. The script runs no write: no `ip` change, no `sysctl` write, no `iptables` or `nft`
change, no `nmcli`.

The script is one brace group, which bash reads whole before it runs any of it, and it closes its own stdin before
it reads anything. A feed cut short is then a syntax error that runs nothing and prints no check, and no child (a
`sudo` that relays its stdin, say) can read the rest of the feed. Take the verdict from the last line, not from the
exit code alone: a feed cut before the group opens (the first line alone) runs nothing and exits 0 with no output.

The Pis' default routes are not read here: on a link-shape day they are runbook lines through their own readers; on an
out-shape day they are `n/a: no Pi on a link to the Orin`.

## Tests

`tests/test_sdv_boardday.py` feeds the script to bash on stdin with stubs first on `PATH` (each logs its call and
answers from a canned file; `sudo` passes through or refuses) and a scratch sysfs in `PF_SYSFS`, the script's only
test seam. It holds one PASS per shape, NOT cases for each check (each failure the table above names, and the further
ones the script adds), the exit codes, a `sudo` that reads its stdin, a feed cut short, that the output holds none of
the canned addresses, hosts, SSID or MAC, and that no write command is called. Skipped where no bash is found.

## Does not show

- Nothing about the Wi-Fi's load, or how its driver behaves under it.
- Not that the cable went in with the Orin off: the script cannot see it, and PF-7 only restates the rule.
- Not isolation: a route and a ruleset read at one moment, not a guarantee that nothing crosses later (Docker can add
  rules when the stack starts, after the preflight). No freedom-from-interference or security claim. Only the filter
  table's rules are read (`iptables -S`), and the nft forward hooks only by their table's family and name. Tables of
  nft's netdev and bridge families are not read (a netdev ingress `fwd` from the Wi-Fi to the Ethernet passes PF-4), nor
  an iptables-legacy ruleset beside the one `iptables` shows.
- Not IPv6 forwarding by an interface's own switch: IPv6 is judged by `net.ipv6.conf.all.forwarding` alone, the global
  switch the kernel's IPv6 forward path tests (not verified on the board's kernel); an interface override that later
  kernels may add is not read.
- Not that the endpoints answer or that TLS works (the board preflight and the connector own that).
- Not the Pis' state.
- No figure: the script prints words only.
- The forms the script parses (iproute2's, `ss`'s, `iptables -S`'s and `nft`'s output) are written from the tools'
  usual output and tested on stubs. The script has run on the board, functionally. With no `nft`, or with another
  process name or binding of the DHCP client than the allowlist's, it gives a NOT, not a PASS.

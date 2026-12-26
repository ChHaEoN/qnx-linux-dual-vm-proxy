# sdv/orinboot -- the Orin's network steps at boot

Two units do the Orin's network steps at boot: the bridge `br0` with `tap-qnx`, and the Orin's address on the boards'
switch.

| file | what it is |
|---|---|
| `sdv-link.sh`, `sdv-link.service` | `up`, `down`, `check`, `yield`: the address on the switch, from `/etc/sdv-local/link.conf`. The unit waits for `network-online.target`. NetworkManager is told to leave the interface alone, until `down` or the next boot. An `unreachable` route behind the interface's own keeps what is meant for the boards from leaving by the Wi-Fi while the interface is down. |
| `sdv-link.dispatcher` | NetworkManager's hook: after an address change it calls `sdv-link.sh yield`, which takes the link away when its subnet now overlaps another interface's. |
| `sdv-bridge.service` | runs `scripts/orin/setup-bridge-orin.sh` as it is, for the login named in `/etc/sdv-local/bridge.env`. |
| `install-orinboot.sh` | `install`, `remove`, `check`. |

    sudo sh install-orinboot.sh install --link FILE --bridge-user NAME
    sudo systemctl start sdv-bridge sdv-link      # or the next boot
    sudo sh install-orinboot.sh check

`FILE` holds `LINK_IF`, `ORIN_LINK_ADDR` and `LINK_PREFIX` as `KEY=VALUE` lines; other lines are ignored. No address is in
any file here and none is printed.

## What it leaves alone
The Wi-Fi's settings and the default route. The script refuses, before it changes anything, a wireless interface, a bridge's port,
the interface of the default route, and a subnet that overlaps another interface's. `check` says the last two as well.
When such an overlap comes later, the hook takes the link away; `systemctl restart sdv-link` brings it back once the
overlap is gone. With no such interface it waits a
bounded time in the background, changes nothing and ends well, so the boot goes on.

For a session that needs the interface down: `systemctl stop sdv-link`, then `ip link set dev IF down`; for several boots,
`systemctl disable sdv-link`. The hand tools that set the same address refuse while it is set; they are not needed then.

## What it does not show
That a board on the switch answers; that NetworkManager calls the hook (the tests call the script, after an address
change made with `ip`; an address set by other means than NetworkManager is seen only by `check`); anything about the QNX side. The tests run
the real `ip` in a network namespace, with a stand-in `nmcli`: `tests/test_sdv_orinboot.py`.

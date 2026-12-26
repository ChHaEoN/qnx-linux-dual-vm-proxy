# sdv/cpp/keeper: `sdv-stack-keeper`, which brings the databroker back

The stack's containers run with `--restart no`. A databroker that ends takes the lamp's stand-in and the witness with it, and leaves
the CAN provider running, which keeps every frame it cannot deliver. The keeper starts what ended again, and never lets those kept
values out: the databroker would stamp them as new.

    sdv-stack-keeper --run LABEL --databroker 127.0.0.1:PORT --can IFACE [--auth DIR [--renew TOOL]] [--after-start /PROGRAM [ARG...]]

[`sdv/vehicle`](../../vehicle/README.md) starts it as the part `keeper`, [`sdv/showall`](../../showall/README.md) right after its stack.

## What it does

It takes the containers whose label `sdv.stack.run` is `LABEL` by their IDs, and no other: the databroker, the lamp's stand-in, the CAN
provider, its spare one when there are tokens, and the witness, also one that had ended before it began. It keeps neither the recorder nor the connector.

- **It begins after an outage that it did not see.** A CAN provider whose process is older than the databroker's kept values over the
  databroker's end: it is killed and started again. What it passed on between the databroker's start and the keeper's is not taken back.

- **The databroker has ended, or has not answered for 1 s.** The CAN provider is killed at once, and what it kept goes with it. The
  databroker is started, with a wait before each further try that doubles from 1 s to 16 s. While its own closed connections hold its
  port, for up to a minute, it is not started and no try is spent; a databroker of `up --standing` leaves none (sdv/stack/README.md). After the tenth try it says `the tries are spent: the databroker does not come back` and ends
  with 1. Once the databroker has answered, its next end has ten tries again. One that came back five times and never held for a
  minute is given up at its next end, with a line that says so. A databroker that only stood still goes on by itself; after 30 s it
  is ended and started like one that ended.
- **The databroker answers again.** Whatever of the lamp, the CAN provider and the witness does not run is started, in this order, each with tries
  of its own. When these are spent the program says so, and that one stays as it is until the next outage of the databroker, or for the CAN
  provider of the interface: an outage gives each its ten tries anew.
- **The CAN interface went down, or was removed and made again.** The CAN provider's socket went with it, and its container runs on and
  hears nothing: it is killed, and started again when the interface is up. While the interface is away it is not started.
- **More frames come than the CAN provider can pass on.** It writes one value after the other and drops none, so after a flood it gives
  old values, each stamped as new, and a source that was held and sends what it missed gives old values itself. The keeper counts the DBC's
  two frames, in every form and by the kernel's time of each. When more of them wait in a reader that takes 140 a second, twice the DBC's own
  rate, than the car sends in the half second after which its functions drop a speed (`WAITING_MAX`), the CAN provider is killed. Frames that
  the keeper's own socket had no room for count as too many. The provider is started again when no more than that wait, or when ten seconds
  brought no more than that reader takes: a second sender may stay on the bus. What the provider wrote before it was killed stays in the
  databroker, and its readers drop it by its age.
- **The CAN provider stands still while frames come.** It does no work for 1 s and the interface counts frames: it is killed and started again.
- **The databroker's tokens come to half of their life.** With `--renew`, [`vss_auth.py`](../../vssauth/README.md) signs new ones for as long
  as the last. A renewal that fails is said, and tried again after 1, 2, 4 and at most 256 s; `status` shows the part `keeper` as failed
  until one succeeds.
- **The CAN provider holds an older token than the one in its file**, by a renewal of this program's or by hand. It reads its token once, so
  the stack has a second one with the name's end `-next`, made and not started. That one is started beside the first; when it has passed
  values on for two seconds the first is killed and waits for the next time. One that ends, or passes nothing on within a minute, is
  killed, the first stays, and the next try comes after 1, 2, 4 and at most 1024 s. On a bus without frames the change is made after half
  a minute. With no second one (`docker container prune` takes it, as it does not run), or when none came to work before the first one's
  token ends, the first is killed and started again with the new token: the values then stand still for one start. When the databroker or the bus goes meanwhile both are killed, and one is started again.
- **The lamp's stand-in and the witness hold a stream of an older token.** The databroker ends an open stream when its token ends, and
  the two end with it. Once the CAN provider has the new token each is killed and started again, long before that. Docker tells of the
  kill first, so [`sdv-fault-watch`](../faultlog/README.md) writes no fault for it. The light has no writer for one start of its container.
- A minute after a start that held, the last try's too, the next end begins the waits anew. For a container that had ended by itself it then says
  `NAME works again`.
- It ends no container that it could not start again: the CAN provider that stands still with its tries spent is left and reported.
- When this program was itself held for over half a second, it draws no conclusion from the silence of the others.

While both CAN providers run, the databroker gets each value twice, and now and then an older one after a newer one.

While `vss_auth.py` signs, this program does nothing else: an end of the databroker is seen only after it.

"Answers" is an HTTP/2 PING on a connection that stays open, every 200 ms. It asks for no signal and needs no token. With `--auth` and
a token deployment ([`sdv/vssauth`](../../vssauth/README.md)) the connection is TLS and only the holder of the deployment's certificate
answers: another program on the port counts as a databroker that stands still.

`--after-start` is the command of the stack's `SDV_AFTER_START`: it runs with the container's name after each start. Each change is
one line on standard error, `sdv-stack-keeper: ...`.

A container that a person stops is started again too. To keep one stopped, end `vehicle.py`'s part `watch` first, then this
program (SIGTERM; `vehicle.py status` then shows both parts as failed).

## Tests

`tests/test_sdv_keeper.py`, with processes in the place of containers and a databroker that answers PING alone.

## What this does not show

- How long the change of the CAN provider takes on the Orin; the tests change processes that stand in for it.
- That a value in the databroker is right or young: the databroker of a run that began anew is empty until the CAN provider writes. A
  second sender on the bus, or a frame of another length with the DBC's id, is taken by the CAN provider as it comes.
- A supervisor for itself: `vehicle.py`'s part `watch` starts it again when it ends, but not once it gave the databroker up.
- Any other program: each reader of the databroker connects again by itself.
- How long the vehicle is without values.

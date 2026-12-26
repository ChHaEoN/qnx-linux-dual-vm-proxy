# QM-FEED: the QM scene and navigation feed (QCQ1) and the map pack (QCM1)

The cluster's QM layer: what is around the car and where it is going, as one UDP datagram form from one sender, and the road
geometry once, as a file on the card. This page is the reference for the two layouts, their rules and what they do not show.
The C readers are [cl_qm.h](cl_qm.h) and [cl_map.h](cl_map.h); the Python references are [clqm.py](clqm.py) and
[clmap.py](clmap.py); [qm-play.jsonl](qm-play.jsonl) is a made-up drive over the made-up map the tests use.

Every number below is a design value, a threshold or a property of a file format. None is a measurement.

## QCQ1, the datagram

UDP over IPv4, port 7194, little-endian, integers only, no float. A fixed head of 128 bytes, then sections: at least 128 and at
most 1200 bytes, so never a fragment. One datagram per 50 ms. Everything in the head survives whatever the lists do.
That tick and a real clock are part of the form: a sender that sends faster, or that writes anything but its own monotonic clock of that moment
into bytes 16..23, is shut out by the order rule for up to a second after a few lost datagrams.

Map frame: x east, y north, centimetres, heading counter-clockwise from +x. Car frame: base_link at this datagram's pose (x
ahead, y left, centimetres).

| bytes | field | present bit |
|---|---|---|
| 0..3, 4 | magic `QCQ1`, u8 version 1 | |
| 5 | u8 number of sections, 0..8 | |
| 6..7 | u16 flags: b0 pose, b1 map, b2 route, b3 turn, b4 remaining, b5 arrival, b6 street, b7 limit, b8 simulated, b9 a list was cut; b10..b15 zero | |
| 8..15 | u64 seq, from 1 at each sender start | |
| 16..23 | u64 the sender's monotonic clock [ns], for the order rule of a socket's reader | |
| 24..27 | u32 map id, not 0 | b1 |
| 28..31 | u32 route id, not 0 | b2 |
| 32..35, 36..39 | i32 x, i32 y in the map frame [cm], within +-10,000,000 | b0 |
| 40..41 | u16 heading [0.01 degree], 0..35999 | b0 |
| 42..43 | i16 speed along the car [cm/s], only to move the scene between datagrams; 0 too when the sender's seconds are not the wall's (T1 of [the sender](../cpp/scene/README.md)) | b0 |
| 44..45 | i16 yaw rate [mrad/s], left positive, same use | b0 |
| 46..47 | u16 age of the pose [ms] | b0 |
| 48..51 | u32 distance to the turn [dm] | b3 |
| 52..55, 56..59 | u32 route remaining [dm], u32 time remaining [s] | b4 |
| 60..61 | u16 arrival, minute of the local day, 0..1439 | b5 |
| 62..63 | u16 age of the remaining message [ms] | b4 |
| 64 | u8 turn: 1 left, 2 right, 3 U-turn, 4 arrive | b3 |
| 65 | u8 speed limit of the car's lane [km/h], 1..250 | b7 |
| 66 | u8 street name length in bytes, 1..40 | b6 |
| 68..107 | street entered by the turn, UTF-8, cut at a character, rest zero | b6 |
| 67, 108..127 | zero | |

An absent field is all zero bytes. Rules between fields: b3 and b4 need b2; b2 needs b1; b5 needs b4; b6 needs b3; b7 needs b1
and b0; sections need b0.

Sections follow the head with no gap. Each begins: u8 type, u8 count, u16 body length in bytes (a multiple of 4), u16 age [ms],
u16 zero. Types are in rising order, each at most once; type 0 is not a type.

| type | body | limit |
|---|---|---|
| 1 path | per point i16 x, i16 y in the car frame [cm]; first point nearest | 2..60 points |
| 2 objects | per object, 12 bytes: u8 class (0 other, 1 car, 2 truck, 3 bus, 4 motorbike, 5 bicycle), u8 zero, i16 x, i16 y (box centre, car frame, cm), u16 heading relative to the car [0.01 degree, 0..35999], u8 length, u8 width, u8 height [dm, 1..255], u8 zero | 0..32 objects, nearest first |
| 3 speed | i16 the car's speed [cm/s], u16 zero; sent only while the head's speed is 0 by T1; for the comparison with the vehicle feed, never to move the scene | count 1; with another count, length or a non-zero u16 it is skipped |
| 4..255 | skipped by its length | free for later |

A present objects section with count 0 means "the source is alive and sees nothing"; no section means "no source". A class above
5 is taken as 0, so a later sender may add classes without breaking a frozen reader. A new list is a new section type under
version 1; a change of the head is version 2 with a new magic.

### The drop rules

In this order, each a pass over the whole datagram: 1 length outside 128..1200; 2 magic; 3 version; 4 b10..b15 set; 5 a non-zero
reserved head byte; 6 a non-zero byte in an absent field; 7 a rule between fields broken; 8 a head value out of range; 9 the
street name: length 0 or over 40, not UTF-8, a byte below 0x20, 0x7F, or a non-zero byte after its end; 10 seq 0; 11 more than 8
sections; 12 a section header or body past the end, or a body length not a multiple of 4; 13 types not rising; 14 the reserved
u16 of a section not zero; 15 type 1 or 2 with a count out of range or a length that does not match it; 16 an object with a
non-zero reserved byte, a heading out of range or a size of 0; 17 bytes left after the last section. A dropped datagram changes
nothing but its counter.

### The reader's step

`cl_qm_step_live`, `cl_qm_step` and `cl_qm_tick` run on the caller's clock and read none of their own.

- Rule 18, for a socket (`cl_qm_step_live`, which `qnx-cluster-scene` calls): one sender is followed, by the vehicle feed's rule
  ([README.md](README.md), the order rule) at this feed's tick of 50 ms. A sender is its address and port.
  - While it sends, every datagram of another sender is dropped and counted, whatever its seq. So are a repeat, a late one, and
    one whose seq or clock is further on than the time that passed allows.
  - A sender that started again on the same host is taken once 250 ms passed since the last accepted datagram.
  - One whose clock began anew, since its host started again, is taken once 1000 ms passed. It is shown when it has lasted 50 ms:
    with its second or third datagram. So is the first sender of all.
  - Another sender's datagrams are counted in `others` too, once the one followed is heard again: a restart alone counts none.
    `qnx-cluster-scene` then says "a datagram of another sender is refused", at most once a minute, which the fault record takes
    as `sender-refused` (security).
- Rule 18 for datagrams that are one sender's, a file's or a test's (`cl_qm_step`): a seq not above the last accepted one is
  dropped, unless 1000 ms passed with nothing accepted. Never for a socket: whoever counts higher would be followed.
- QM fresh: the last accepted datagram has a pose, arrived less than 500 ms ago, and its pose age plus the time since it arrived
  is at most 500 ms. This is the bit the cluster's mode logic takes.
- Each part has its own age plus time since arrival: objects and path at most 1000 ms, the remaining values (remaining, time,
  arrival) at most 3000 ms. Past it that part alone is absent. The rest of the head (map, route, turn, distance, street, limit)
  lives with the pose. Nothing is held over from an older datagram.
- A map id that differs from the loaded pack's, or no pack: lanes and buildings are not drawn, the path and the objects are, and
  the reader is told by one bit (`map_ok`). Never another map.
- Of two senders at once the one accepted first holds the feed, so one left over from an earlier run keeps a new one out until
  it ends. That is meant: a rule by which a newer sender takes over a live one would let any sender do so. End the old one.
- The rule does not tell who is the right sender. Which address may send is the filter's (`--peer`, `--ends`). A program on the
  sender's own host, or one that forges its address, can still be the first, come into a silence, or go on from the right one's
  port with its next seq and clock. Only an authenticated datagram would keep those out; the form has none.
- The simulated and cut flags follow the last accepted datagram and have no age of their own: once set they stay set when the
  feed stops. A reader shows the cut mark only beside a list it draws.
- A list or the remaining values can outlive the pose, so do not apply the datagram's rules between fields to the view.
- A datagram without a pose ends QM fresh at once.
- The clock must never go backward (CLOCK_MONOTONIC; elapsedRealtime on Android). An earlier time is taken as the latest seen,
  so on a clock that is set back nothing would age.

## QCM1, the map pack

One file per map, `<map id in hex>.qcm`, at most 512 KiB, little-endian. A pack is made from a pinned map file and copied to the
card; this tree holds none. The tests use the small made-up map of `clmap.sample_pack`.

| part | form |
|---|---|
| head, 64 bytes | 0 magic `QCM1`; 4 u8 version 1, 5..7 zero; 8 u32 map id; 12 u32 file length; 16 u32 FNV-1a 32 of every byte after the head; then u32 counts: 20 lines, 24 points, 28 lanes, 32 successors, 36 buildings, 40 text bytes; 44 u32 credit length (the credit opens the text); 48..63 zero |
| lines, 8 bytes each | u32 first point, u16 count (2 up), u8 kind (1 edge, 2 divider, 3 solid, 4 dashed, 5 inside a junction, not drawn), u8 zero |
| buildings, 8 bytes each | u32 first point, u16 count (3 up), u16 height [dm], 0 = not known |
| lanes, 32 bytes each, rising id | u32 lanelet id; u32 first centre point; u16 count; u8 turn (0 none, 1 left, 2 right, 3 U-turn); u8 limit (0 none); u32 length [cm]; u32 name offset; u8 name length, 3 zero; u32 first successor; u16 successor count, u16 zero |
| successors | u32 lane index each |
| points | i32 x, i32 y [cm], map frame |
| text | UTF-8: the credit, then the street names |

Parts follow in this order with no gap. `cl_map_open` checks every count, offset and index against the file once and refuses the
whole file otherwise, in this order: 1 size under 64 or over 512 KiB; 2 magic; 3 version; 4 a non-zero reserved byte; 5 map id 0;
6 the file length field is not the length; 7 the parts do not fill the file exactly; 8 the hash; 9 credit length 0 or past the
text; 10 a line; 11 a building; 12 a lane; 13 a successor index. After that the drawing code reads it by index without checks. Not checked: the coordinates (any int32: subtract in 64 bits),
the lengths in cm, and the text (the credit and the names may not be valid UTF-8, and a name has up to 255 bytes, more than the
feed's street).

The turn of a lane is set only where a lane before it has two or more successors; a bend with no choice gives no instruction.
The credit is never empty, and a reader that draws the pack draws it.
A pack made from OpenStreetMap data carries "© OpenStreetMap contributors" (ODbL; the licence text stays with the file); a pack
made from a CARLA map carries that map's credit.

## What this does not show

No ASIL and nothing certified: this is the QM layer, and its loss touches no safety value. Every value in a test is made up, and
the objects of a real sender are the simulator's own truth, not a perception output. There is no timing claim here. These files
define bytes and their checks; the sender, the map converter and any drawing are other programs.

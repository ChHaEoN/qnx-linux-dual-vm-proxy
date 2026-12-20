# sdv/mappack: Lanelet2 map to the QM feed's map pack

`lanelet_pack.py` turns a Lanelet2 `.osm` file (Autoware's form) into one QCM1 pack, the static map the QM scene feed
refers to. The pack's layout, its encoder and its thirteen refusals are in `sdv/cluster/clmap.py` and
`sdv/cluster/QM-FEED.md`; this tool only reads a map and hands those parts to `clmap`. Python 3.11 or later, standard library
only.

```
python3 sdv/mappack/lanelet_pack.py LANELET_MAP.osm --sha256 HEX64 --out OUTDIR --credit "TEXT"
python3 sdv/mappack/lanelet_pack.py LANELET_MAP.osm --sha256 HEX64 --out OUTDIR --osm EXTRACT.osm
```

The pack is written to `OUTDIR/<map id in hex>.qcm`. It is never put in git: it is made from a pinned map and copied to the
card with the day's files. At the end one line of counts is printed, and no path.

## What it reads and makes

- Nodes with `local_x`, `local_y` (metres, x east, y north); written in centimetres. Only `type=lanelet`, `subtype=road`
  relations become lanes, in rising id order.
- A bound way may be drawn either way round: as in Lanelet2 the roles decide, and both bounds are taken in the direction that
  has the left one on the left.
- Centre line: the midpoint of the two bounds at equal fractions of their lengths, simplified to 5 cm. Its end points are the
  midpoints of the bounds' end nodes.
- Successors: lane B follows lane A when B's two bounds start where A's two bounds end (same position in cm).
- Junction lane: a lane after a choice, or one that leads into a lane with two or more lanes before it; not one whose two
  bounds are both painted (solid or dashed). The roads into and out of a junction are not junction lanes.
- Turn: set only where a lane before it has two or more successors; the heading change from the end of the lane before to the
  start of the lane after (each over at least 50 cm) is left or right from 45 degrees, a U-turn from 150. A bend with no choice
  gives no instruction.
- Limit: `speed_limit` as plain km/h, 1..250. The averaged limit of a junction lane is left out.
- Lines: each bound way once. Kind 5 (not drawn) for a way only junction lanes use, or `type=virtual`; 3 or 4 for a
  `subtype` of solid or dashed; else 2 (divider) where two lanes share the way, 1 (edge) where one uses it.
- The map id is the first four bytes of the file's sha256, little-endian (0 becomes 1). The pin is checked before the file is
  parsed.

With `--osm EXTRACT` (an OpenStreetMap extract):

- The map frame must be the transverse Mercator plane (WGS84, scale 1) centred on the extract's `<bounds>`, as it is for a map
  built from that extract. The lanelet map's own latitude and longitude are not used: a map with a local projector carries
  made-up ones. When fewer than four in five of the lanes' middles are within 5 m of a named street, the extract is refused.
- Buildings: closed ways tagged `building` near the lanes. A height only where a `height` tag has one. Multipolygon relations
  are not read.
- Street names: a lane's own `name` tag first, else the nearest named `highway` way to the lane's middle within 15 m; a lane
  that turns takes the name of the lane it leads into. Names are cut at 40 bytes at a character.
- The credit is "(c) OpenStreetMap contributors" (with the copyright sign). The data is under the Open Database Licence (ODbL);
  `<id>.qcm.odbl.txt` is written beside the pack with the notice and the link to the licence, and travels with it.

Without `--osm` the caller gives `--credit`: a pack's credit is never empty.

## Refusals

Each is a `PackError` with a `rule`, printed as `refused: RULE: text`, exit status 2.

| rule | when |
|---|---|
| `pin` | the file is not the pinned sha256, or the pin is not 64 hex digits |
| `xml-size` | the file is over 128 MiB |
| `xml` | not well-formed; any DOCTYPE or entity declaration (no external entity is ever read); a number that is not one |
| `lanelet` | a road lanelet without exactly one left and one right way, a missing way, fewer than two nodes, a duplicate id |
| `bounds` | the two bounds of a lanelet enclose nothing, so there is no left and right |
| `geometry` | a bound node without `local_x`/`local_y`, a value not finite or out of range (latitude and longitude included), a lane with no length, a line of more than 65535 points |
| `id` | a lanelet id above u32 |
| `size` | the pack would pass 512 KiB |
| `no-lanes` | no road lanelet in the file |
| `credit` | neither `--osm` nor `--credit` |
| `projection` | `--osm` and the extract has no `<bounds>`, or the lanes are not on its streets |

## Readings where the design was silent

- A lane's start and end are matched by both bounds' end positions, not by node ids, so duplicate nodes at one position still join.
  Lanelet2's own routing graph joins by node id, so a map with duplicate nodes has successors here that a route never takes.
- A lane with a turn and no name tag takes its successor's name; with no named successor, the nearest street to its middle.
- Buildings are kept when one corner is within 100 m of the lanes' box.

## Tests

`tests/test_sdv_mappack.py`: a made-up junction map, checked against an independent reading of its XML in the test; every
refusal; the `--osm` form; the command line. The two real maps are tested only when their files are named in the
environment variables `SDV_CLQ2_REAL_MAP_TOWN`, `SDV_CLQ2_REAL_MAP_DUS` and `SDV_CLQ2_REAL_OSM_DUS`, and are skipped
otherwise. `SDV_CLQ2_REAL_ROUTES` names a JSON file of stored routes over them (its form is in the test), checked with them.

## What this does not show

No real map's content is in the repo, and no pack. It says nothing about drawing, the sender, or timing. Buildings and names
come from OpenStreetMap and keep its credit. Nothing here is certified or measured.

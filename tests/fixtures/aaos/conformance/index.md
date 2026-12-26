# tests/fixtures/aaos/conformance: device text for the conformance check

Each file is the reply text of one `adb shell` command, as `tests/test_sdv_vhal_conformance.py`'s fake runner answers
it. No test runs adb. Three sources:

- **RECORDED form**: the text `cmd car_service` printed on the AAOS emulator image (Android 15 userdebug), with the
  recorder's command line and exit-status line taken off, every `ElapsedRealtimeNanos` written as 0 and every sample
  rate as 0.000000. Nothing else is changed.
- **RECORDED form, Android 17**: the text `cmd car_service` printed on Google's `aosp_cf_x86_64_auto` build 16968706
  (Android 17) under Cuttlefish, written as above (`ElapsedRealtimeNanos` 0). Android 17 prints `SystemStatus:
  ...(0x..), VendorStatus: N, ` where API 35 prints `Status: ...(0x..), `; the `value17-` files hold that shape. The
  `config17-` file is HVAC_TEMPERATURE_SET's config there, AOSP's impl/current reference config (configArray and area
  limits), unchanged.
- **HAND-WRITTEN**: written from `sdv/aaos/vhal_map.py`'s `ROWS` (id, name, value type, access, change mode) in the form
  the emulator image prints (a unit word after a float, an enum as `NAME(0x..)`, the gear rows' configArray), not a
  copy of a reply. The value lines' values are made up.

| file | command | source |
|---|---|---|
| `config-0x1140050e.txt` | `cmd car_service get-carpropertyconfig 0x1140050e` | RECORDED form |
| `config-0x11400600.txt` | `cmd car_service get-carpropertyconfig 0x11400600` | RECORDED form |
| `config-0x11400601.txt` | `cmd car_service get-carpropertyconfig 0x11400601` | RECORDED form |
| `config-0x11400602.txt` | `cmd car_service get-carpropertyconfig 0x11400602` | RECORDED form |
| `config-0x11400603.txt` | `cmd car_service get-carpropertyconfig 0x11400603` | RECORDED form |
| `config-0x11200604.txt` | `cmd car_service get-carpropertyconfig 0x11200604` | RECORDED form |
| `config-0x11400605.txt` | `cmd car_service get-carpropertyconfig 0x11400605` | RECORDED form |
| `config-0x15600503.txt` | `cmd car_service get-carpropertyconfig 0x15600503` | RECORDED form |
| `config-0x11600207.txt` | `cmd car_service get-carpropertyconfig 0x11600207` | HAND-WRITTEN (R1) |
| `config-0x11600208.txt` | `cmd car_service get-carpropertyconfig 0x11600208` | HAND-WRITTEN (R2) |
| `config-0x11600209.txt` | `cmd car_service get-carpropertyconfig 0x11600209` | HAND-WRITTEN (R3) |
| `config-0x11400400.txt` | `cmd car_service get-carpropertyconfig 0x11400400` | HAND-WRITTEN (R4) |
| `config-0x11400401.txt` | `cmd car_service get-carpropertyconfig 0x11400401` | HAND-WRITTEN (R5) |
| `config-0x11400e03.txt` | `cmd car_service get-carpropertyconfig 0x11400e03` | HAND-WRITTEN (R6) |
| `value-0x1140050e.txt` | `cmd car_service get-property-value 0x1140050e` | RECORDED form |
| `value-0x11400600.txt` | `cmd car_service get-property-value 0x11400600` | RECORDED form |
| `value-0x11400601.txt` | `cmd car_service get-property-value 0x11400601` | RECORDED form |
| `value-0x11400602.txt` | `cmd car_service get-property-value 0x11400602` | RECORDED form |
| `value-0x11400603.txt` | `cmd car_service get-property-value 0x11400603` | RECORDED form |
| `value-0x11200604.txt` | `cmd car_service get-property-value 0x11200604` | RECORDED form |
| `value-0x11400605.txt` | `cmd car_service get-property-value 0x11400605` | RECORDED form |
| `value-0x15600503-area-0x1.txt` | `cmd car_service get-property-value 0x15600503 0x1` | RECORDED form |
| `value-0x15600503-area-0x4.txt` | `cmd car_service get-property-value 0x15600503 0x4` | RECORDED form |
| `value-0x15600503-area-0x10.txt` | `cmd car_service get-property-value 0x15600503 0x10` | RECORDED form (its line of the all-areas reply) |
| `value-0x15600503-area-0x40.txt` | `cmd car_service get-property-value 0x15600503 0x40` | RECORDED form (its line of the all-areas reply) |
| `value-0x15600503-area-0x20.txt` | `cmd car_service get-property-value 0x15600503 0x20` | RECORDED form (its line of the all-areas reply) |
| `config17-0x15600503.txt` | `cmd car_service get-carpropertyconfig 0x15600503` | RECORDED form, Android 17 (AOSP's impl/current config) |
| `value17-0x11400600.txt` | `cmd car_service get-property-value 0x11400600` | RECORDED form, Android 17 |
| `value17-0x15600503-area-0x1.txt` | `cmd car_service get-property-value 0x15600503 0x1` | RECORDED form, Android 17 |
| `value-0x11600207.txt` | `cmd car_service get-property-value 0x11600207` | HAND-WRITTEN (R1) |
| `value-0x11600208.txt` | `cmd car_service get-property-value 0x11600208` | HAND-WRITTEN (R2) |
| `value-0x11600209.txt` | `cmd car_service get-property-value 0x11600209` | HAND-WRITTEN (R3) |
| `value-0x11400400.txt` | `cmd car_service get-property-value 0x11400400` | HAND-WRITTEN (R4) |
| `value-0x11400401.txt` | `cmd car_service get-property-value 0x11400401` | HAND-WRITTEN (R5) |
| `value-0x11400e03.txt` | `cmd car_service get-property-value 0x11400e03` | HAND-WRITTEN (R6) |

Not recorded on any device, and so built by the fake in the test's own code: the replies of
`cmd car_service set-property-value` (the fake prints nothing), of the debug `--set` (the map's success prefix), and
a value line after a set (the fixture's line with its value replaced). Nothing here is a result: no figure from any
run.

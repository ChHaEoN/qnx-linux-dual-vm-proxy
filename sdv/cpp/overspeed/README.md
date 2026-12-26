# overspeed: the overspeed-warning app's binary

`sdv-overspeed-warning` reads `Vehicle.Speed` from the databroker and says when it is above the image's limit. What the
app is, how its image is made and how it is updated: `sdv/apps/overspeed-warning/README.md`.

| File | What it holds |
|---|---|
| `overspeed.hpp`, `overspeed.cpp` | the config's rules, the freshness bound, the decision and the lifecycle state; no I/O, no clock |
| `sdv_overspeed_warning.cpp` | the loop, the databroker calls, the log |

Build and pin it as `sdv/cpp/README.md` says. Test: `tests/test_sdv_overspeed.py`.

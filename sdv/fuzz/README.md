# sdv/fuzz: fuzz targets for our own readers, in C, C++ and Python

Each target takes one run of bytes, as another board, a file or the cloud could send it, through the code that reads it, with
AddressSanitizer and UndefinedBehaviorSanitizer. Where two programs read or write the same form, the target holds them to one
answer.

| target | what it feeds | what must hold |
|---|---|---|
| `fz_json` | the two JSON readers, the contract reader, a claim frame's fields | what the strict reader takes, it writes back and reads again; the other reader takes it too. Without `sdv/ctlcpp`, only the strict reader and its rule are built, and neither `fz_client` nor `fz_ctl` |
| `fz_cluster` | the cluster's feeds (QCF1, QCF2), backup (QCB1), link (QCS1, UDP and shared memory) and scene (QCQ1), in runs with their arrivals | a decoded link record encodes to its own bytes; a scene is inside its limits |
| `fz_draw` | the two renderers and the show, on any state or view and on a run of datagrams | every frame is drawn |
| `fz_scene` | a map pack and a recording, through the scene sender | the C++ and the C pack readers give one answer; the cluster accepts every datagram the sender makes |
| `fz_senders` | databroker points, CAN frames, stamps and the odometer's file, through the feeder's, the backup's and the car state's rules | the cluster accepts every datagram; the lateral acceleration and the distance stay in range |
| `fz_ota` | a release statement, a payload list, a hand-over | what the Orin's push takes, the Pi 5's verifier takes |
| `fz_tools` | the output of `ip`, `docker` and `adb`, `/proc` files, serials, status files, scripts | no fault |
| `fz_bridge` | the claim bridge: a run header, the databroker's notes, the monitor's replies | no fault |
| `fz_display` | the Display's service on the Orin: a request head, telemetry records, databroker points, the cockpit agent's report | an answer's body is as long as its header says; the reader accepts every record the writer makes |
| `fz_http` | the same service on its sockets: a request in parts, too long, cut off, with more behind it | the peer reads the answer to the head alone, however the bytes were cut |
| `fz_client` | the claim node's client: the monitor's bytes on the link, in parts, changed, stray or cut off, between Controls | each Control is replied, dropped, lost, queued or outstanding, and in one of these only |
| `fz_apps` | the overspeed warning's configuration and values, `am`'s answer and `/proc/net/tcp` in the live record's sender, the drive state's lines | a warning only above the limit; the words for the Pi 5's shell are of plain characters; a line's numbers are in their ranges |
| `fz_feed` | QCF1, QCF2 and QCB1 datagrams, whole but for at most one rule, with their arrivals, through the show | the rule broken is the drop counted; a value on the screen is no older than its rule allows |
| `fz_look` | the cluster's settled look: any view, level and size, the opening, a QM area beside it | an unknown value changes no pixel; QM data stay in the QM area; a wrong target is refused |
| `fz_render` | the plain renderer: any state, view and size | a state outside its range looks as an unknown one; nothing is written outside the picture |
| `fz_street` | the street scene's program: whole QCQ1 datagrams and map packs, its socket and its arguments, with a GL that draws nothing | the rule broken is the drop counted; every draw is inside its buffers; no shape is dropped |
| `fz_ctl` | the claim node's contract with one field changed, its frames, injections, message and command line | an injected value is past its limit; a frame gives its fields back |
| `fz_contract` | the claim bridge's contract file and run header with one field changed, the log's text forms | nothing but the bridge's own errors leaves the start; a line of the log is JSON of the same value |
| `fz_drive` | the drive state's program: a recording or a pipe cut anywhere, writes that fail, a clock that jumps | what is written is what the last lines say; a request is never found without its level, nor an engaged state after a tick that did not know it |
| `fz_gw` | the gateway to LoLa on sockets: two senders, pauses, absent receivers, its arguments | after a pause nothing old is published; every datagram is in one count; each receiver gets all |
| `fz_update` | ota-lite's update record, a statement's `information` and `am`'s answer, in the cockpit's sender | what the check of a signed statement takes, the driver can be shown; the shell gets plain characters; an answer counts for its own offer only |
| `fz_hold` | the hold's link, the lines of the car and its controls, the request's file | nothing opens without the code; a drive is never held back for a car that is not parked |
| `fz_fault` | the fault record: a line, other programs' lines, a directory somebody else wrote | a line that is taken is the one the program writes; its words are of the plain form |
| `fz_accepted` | the Pi 5 verifier past the signature: its record, its marks, a whole slot | a slot whose signature is not good is never taken nor started |
| `fz_misc` | the Pi 4's sign, the two addresses' file, a token's end, and a frame-checked core where `sdv/safecore` is in the tree | another length is no sign and no frame; a takeover request sounds and ends in manual only |
| `fz_kuksa` | a databroker's answer on the wire | no fault; built only where gRPC's headers are installed |

`seeds.py OUT` writes the first inputs, made of the tests' fixtures. `build.sh OUT` makes a program of each target that replays
files once (gcc and g++, no new dependency; `fz_ota`, `fz_update` and `fz_accepted` need OpenSSL's headers): `tests/test_sdv_fuzz.py` does this, in
hosted CI for two targets only unless `SDV_FUZZ_ALL=1` is set. A long run needs clang:

    python3 sdv/fuzz/seeds.py seeds
    FZ_ENGINE=libfuzzer sdv/fuzz/build.sh out
    mkdir -p corpus && out/fz_scene -max_total_time=3600 -max_len=16384 corpus seeds/fz_scene

One expression of a target reads the input at most once: g++ and clang take the arguments of a call in different orders, and an
input one of them found would be another input to the other. A test looks for it.

An input that breaks a rule is left as `crash-*`; `out/fz_scene FILE` plays it again. When the fault is fixed, the input goes
into `seeds.py`.

`py_fuzz.py` holds the Python targets and their long run (standard library only). An input that raises is a fault:

| target | what it feeds | what must hold |
|---|---|---|
| `py_config` | messages of the `config` shadow, through the connector's settings and its cockpit view | the path set never widens; the updater reads what the connector spools, and the cockpit agent its desired file |
| `py_files` | the cockpit's report, outcome and desired files, the status files, the VHAL tool's replies | the connector accepts every report the agent makes |
| `py_cloud` | an alarm's event, a local run's capture, a twin's document for the Display | an alarm always trips the breaker; what is written is JSON |
| `py_release` | a release statement, a gate record, a manifest, a spool record | what is no such text is refused by name |
| `py_sink` | the tap's lines and a witness log at the AAOS bridge's sink, the cockpit agent's ledger | what reaches the shell is made of the shell's own characters; a ledger reads back as itself |
| `py_wish` | messages of the `wish` and `config` shadows, through the connector's join, settings and cockpit view | no order comes from `config`; one that was acknowledged does not come again |
| `py_update` | the update record, the user's answer, the vehicle's file, the records ota-lite keeps, a board's answer to `sw_ident.py` | an update is allowed only on a file that says all it needs; a match has a verified statement |
| `py_view` | the twin view's inputs: what a collect read, a stored series, the marks beside them | no script and no literal of the state directory on the page |

`py_sink`'s three texts are written by the car's own programs only. Their readers end on a text nested deeper than Python's calls go, and the
witness log's on a time that no float holds. No writer makes such a text, so the target passes over those ends.

    python3 sdv/fuzz/py_fuzz.py py_cloud --seconds 3600 --corpus corpus-py seeds/py_cloud
    python3 sdv/fuzz/py_fuzz.py py_cloud corpus-py/crash-NAME

Does not demonstrate: that the code has no fault, that a sender on the network is who it says it is, or anything of the
programs' screens and timing. Only `fz_http`, `fz_client`, `fz_gw` and a part of `fz_street` go through sockets, in one process. Nothing here is built for a board.
In the libFuzzer build `drive_core.cpp` has no sanitizer and no coverage, since clang 18 ends on that file; the replay build has the sanitizers.

# sdv/cpp: the C++ base, sdvcpp

The shared base of the Orin side's C++ components (the cpp-rewrite plan's CPP-0, in the project's local design notes;
not in this tree): one static C++17 library, `libsdvcpp.a`, every later C++ binary links, the toolchain build image it
is built in, and the tests that hold it to the Python it ports. The Python in sdv/aaos stays byte for byte and stays the
reference; nothing here replaces a component yet.

## What is here

| file | what it is |
|---|---|
| `lib/include/sdvcpp/*.hpp`, `lib/*.cpp` | the library: the strict JSON reader and the compact writer, json.dumps byte for byte (`json`); SHA-256 (`sha256`, ctlcore's, copied); Python's str operations the ports' messages are made of (`text`); the runner, posix_spawn with no shell, a process group of its own killed whole at the timeout, the fixed environment (`run`); the guarded read (O_NOFOLLOW, O_NONBLOCK, S_ISREG, a size bound), the non-blocking flock and the JSONL log (`fs`); vhal_form's serial_kind and vhal_orin's route_device, find_server, listeners and server_argv (`vhal`); the kuksa.val.v2 client, GetValue, Subscribe and PublishValue over gRPC (`kuksa`); the clock seam (`clock`) |
| `lib/clock_real.cpp`, `lib/clock_virtual.cpp` | the two clock objects (CPP.O11 (a)): a binary links one beside the library, the real clock in the deployed binary, a clock driven over a control socket (`SDVCPP_CLOCK_FD`) in its `-test` variant; the library holds neither |
| `proto/val.proto`, `proto/types.proto` | the kuksa.val.v2 API (Apache-2.0, [licences.md](../licences.md)), written back from the descriptors the pinned kuksa-client 0.6.0 wheel carries (the wheel holds no .proto file), so upstream's comments and header are absent: CPP.O3 (a) named the wheel, else the databroker repository at the pinned tag, and these are to be replaced by upstream's at that tag once a download is allowed; the tests compile them and compare the result with the wheel's descriptors |
| `src/sdvcpp_selftest.cpp` | the self-test: FIPS 180-4's SHA-256 examples and hand cases of every part; the build runs it before any binary leaves the container |
| `src/sdvcpp_vectors.cpp` | the vector driver: one JSON case per line in, one JSON reply per line out; the tests drive the library through it |
| `CMakeLists.txt` | the project: ctlcpp's flags (`-O2 -Wall -Wextra -Werror -ffp-contract=off`), no build type, no CPU-model flag; `-static-libstdc++ -static-libgcc` and every library pkg-config names for grpc++ and protobuf linked by its archive (c-ares as `libcares_static.a`), so a binary needs glibc only; a link map per binary; every target defined by one function, `sdvcpp_target`, and each package's `targets.cmake` included (Package targets, below) |
| `Dockerfile.build`, `build_image.py` | the toolchain build image `sdv-cppbuild`, one per arch, FROM Autoware 2.1.0 by the arch's manifest digest, the fifteen gRPC and protobuf .debs of one snapshot installed with no network from a checked directory outside the repo; `build_image.py build` builds the project in it by its ID and checks each binary (its `--sources`, `NEEDED`, its highest `GLIBC_` version at most 2.39, its two link maps), `--extract` puts the arch's binaries in `~/.cache/sdvcpp/<arch>/<target>/<sources_sha256>/`, `--twice` compares two builds |

The build image is pinned in [images.json](../stack/images.json) (`cppbuild`: each arch's ID, config digest and
labels, among them the base's g++, CMake and OpenSSL versions the probe read before the build), built locally and never
pushed. The binaries are pinned beside it (`cppbuild.binaries`: per arch and target, the sources digest and the deployed
binary's sha256, from a build run twice with equal bytes); the deploy set's manifest takes the arm64 ones. A change under
sdv/cpp that moves a target's sources digest means a rebuild of both arches and a new pin. The steps, in WSL from the repo
root:

    python3 sdv/cpp/build_image.py build-image --arch amd64 --debs DIR     (and arm64, slow under QEMU)
    python3 sdv/cpp/build_image.py pin --arch amd64 --image ID             the cppbuild member, by hand into images.json
    python3 sdv/cpp/build_image.py build --arch amd64 --image ID --extract --twice
                                                         ID is cppbuild.amd64.id; --unpinned for another image of the arch

`--targets T,T` builds only the targets named (default: every target of the tree), and the self-test runs in the build
only when `sdvcpp_selftest` is among them. `python3 sdv/cpp/build_image.py sources` prints each target's sources digest.

## Package targets

A later package's binaries live in a directory of their own, `sdv/cpp/<pkg>/` (any name in `[a-z0-9_-]+` but `lib`,
`proto` and `src`), and a package touches no shared file here (no shared file of `sdv/cpp`, and no key of
`cppbuild.binaries` but its own). The directory holds:

- `targets.json`: `{"targets": ["<t>", ...]}`, one or more target names, each in `[a-z0-9_-]+` and unique across the
  tree (CPP-0's `sdvcpp_selftest` and `sdvcpp_vectors` included); a name may not start with `-`, end in `-test` or
  `_main` (`sdvcpp_target` derives those), or be one CMake or `CMakeLists.txt` already uses (`sdvcpp`, `sdvcpp_proto`,
  `sdvcpp_clock_real`, `sdvcpp_clock_virtual`, `gen`, `proto`, and CMake's own: `all`, `clean`, `help`, `install`,
  `test` and the rest of `RESERVED_NAMES` in `build_image.py`);
- `targets.cmake`: one `sdvcpp_target(<t> SOURCES <file>...)` call for each name in `targets.json` (a call may span
  lines; nothing follows it on its line), blank lines and whole-line `#` comments, and nothing else: no `set()`
  (`PARENT_SCOPE` and `CACHE` included), no flag, no directory property, no other target touched. Each `<file>` is a
  relative path inside the package directory: no `.` or `..` part, not absolute, no `$` or quote, each name in
  `[A-Za-z0-9_.+-]`, and a regular file there whose suffix is one of `SOURCE_SUFFIXES` in `build_image.py` (CMake's
  C++ source suffixes and the header suffixes, case counting; CMake compiles no `.c` here, as C++ is the project's only
  language), all of which the `#include` check reads (`CXX_SUFFIXES`: these and `.c`). `CMakeLists.txt` includes each
  package's `targets.cmake` in sorted order;
- the package's sources, headers and anything else it keeps there. Its sources and private headers stay inside it: a C
  or C++ file there may `#include` a file of the package, of `lib/include` (`<sdvcpp/...>`) or of the system. An
  `#include`, `#include_next` or `#import` with a `..` part or an absolute path on one line of a C or C++ file is
  refused, `%:` for `#`, a byte order mark, blanks and `/* */` comments before and after the `#` and any line end (LF,
  CR LF, CR) included; a directive the check cannot see (for example a line splice, an included file of another
  suffix, an inline `.incbin`) is not, so a package keeps its sources and headers inside its directory by the contract.

`sdvcpp_target` (`CMakeLists.txt`) is the one place a binary is defined, CPP-0's two too: the deployed binary `<t>` with
the real clock and `<t>-test` with the virtual clock, each with its link map (`<t>.map`, `<t>-test.map`), from one
object set of the sources, compiled with the project's flags, including `lib/include`, the package directory and
protoc's kuksa headers, linked with `libsdvcpp.a` statically; the target's sources digest is compiled in as the macro
`SDVCPP_SOURCES`. Each target's main answers `--sources` itself: called with that one argument it prints the macro
`SDVCPP_SOURCES` (the digest, a string literal `sdvcpp_target` defines for the target's objects) and a newline and
exits 0, before anything else, in both variants (the `-test` one with no clock control socket). The build runs every
binary with `--sources` in the container and refuses another answer. A target whose digest the build does not pass is
not defined, so a build of any subset configures. A target that needs more than this is a change of `sdvcpp_target`,
not of the fragment.

A package target's sources digest is sha256sum's lines over `CMakeLists.txt`, every file under `lib/`, `proto/*.proto`
and every regular file under `sdv/cpp/<pkg>/` (`targets.json` and `targets.cmake` among them), in LC_ALL=C path order;
CPP-0's two take `src/<t>.cpp` in place of the package directory. So a package's targets share one digest, a change in
one package directory moves no other target's digest, and a change of `CMakeLists.txt` moves every digest (the flags are
in it). `build_image.py` refuses by name, before anything is staged, a symbolic link, an empty package directory, one
without `targets.json` or `targets.cmake`, a target name off the pattern, reserved or named twice, a file name with a
control character or a backslash or not UTF-8, a fragment that holds anything but its calls or names a source outside
its directory or of another suffix, and an `#include` the check reads with a `..` part or an absolute path. The build
script computes each digest again in the container by the same rule, refuses again what a staged tree can show (a link,
a name off the pattern or twice, a package directory without its two files) and stops on a difference, all with exit 3.
Nothing generated may sit in a package directory: `build_image.py` refuses a `__pycache__` directory and a `.pyc` or
`.pyo` file there, and one directly under `sdv/cpp` (a plain `import build_image` leaves one: remove it; the tests load
it with no bytecode), each by its name. `cppbuild.binaries` holds exactly the tree's targets; the tests fail on a stray
or a missing key, and the tests that run a binary (`--sources`, `NEEDED` and `GLIBC_`, the two link maps) take every
target of the tree, a package's too.

The kuksa client's tests need a Python with grpcio, grpc_tools and kuksa-client 0.6.0: `SDVCPP_GRPC_PYTHON`, or the one
running the tests, or WSL's `~/sdv-cache/probe-venv` (CI's pinned venv has no gRPC), and under `SDVCPP_REQUIRED=1` its
absence is a failure.

[tests/test_sdv_cpp_base.py](../../tests/test_sdv_cpp_base.py) holds the library to the Python it ports: the JSON reader
and writer to json.loads and json.dumps, sha256 to hashlib, serial_kind to vhal_form's, route_device, find_server,
listeners and server_argv to vhal_orin's on one fixture set (a stub `ip` and `docker`, a fake /sys/class/net and
/proc/net/tcp), the kuksa client to a fake databroker on loopback, and the runner, read, flock, log and clock rules on
their own cases. It runs the binaries in WSL when the cache holds this tree's; it skips otherwise, and
`SDVCPP_REQUIRED=1` turns a skip into a failure. Hosted CI builds none of these binaries and skips those tests.

Where the C++ is stricter than the Python it says so in its header: the JSON reader refuses a duplicate key, NaN, an int
outside int64 and a lone surrogate, which json.loads takes; serial_kind's refusal never echoes the serial; route_device
refuses where /sys/class/net cannot be read, where pathlib raises; listeners takes only a regular file at net/tcp
(through a link, as the Python reads it); the kuksa client takes HOST:PORT only (a host that names one of gRPC's
resolver schemes, such as `unix`, is refused, and the channel is made for `dns:///` and the target) and its Status
carries the gRPC code's name, never gRPC's text, which names the address. Where it is equal only in part it says so too:
route_device's "not a unicast route" text for a nested `type` (a list or an object) is the Python's for ASCII and
Latin-1 code points only. Where it differs it says so: run_query gives the tool the runner's fixed environment (PATH and
LANG=C only: no HOME, no DOCKER_* variable), where vhal_orin's runner passes the caller's, and route_device takes an
answer of at most 1 MiB, where the Python reads any length. Both builds of a binary are compared by `--twice` (CPP.O4): when they differ, the deploy set pins the binary of the day
it was built, by its sha256.

## What comes next

The C++ components of the plan (each its own package) link `libsdvcpp.a`, and the deploy set carries their arm64
binaries; the board proof of a binary is folded into the next board day (CPP.O12).

## What this does not demonstrate

- That any binary runs on the Orin: the arm64 binaries are built in WSL under QEMU's user emulation, where the build runs
  the self-test and `--sources` once; they are never run on arm64 hardware here, and the tests run none of them.
- That agreement on the tests' cases is agreement on every input.
- Anything about speed: no binary is timed, and a wait in a test only bounds when an event may come.
- That the build image's .debs are the archive's own beyond their sha256 lines (their snapshot is recorded; nothing is
  fetched at build time).
- Any licence decision: every row it adds to licences.md is to be confirmed.

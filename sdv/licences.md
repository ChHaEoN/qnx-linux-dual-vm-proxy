# Third-party inputs of the SDV study

The repository keeps project source, pins and build recipes. Third-party
archives, wheels, images, maps and generated catalogues are fetched or supplied
at build/run time and are not vendored here; one third-party file is vendored,
modified, in two versions, each with its own row below (Autoware's diagnostic
graph, autoware_launch 0.52.0 and 0.53.0), and Gradle's wrapper, three files,
is vendored unmodified, with its own row below, Inter 4.1's outlines are
vendored, modified, as text and as the cluster's glyph atlases, with their own
row below, and so are the kuksa.val.v2 protocol files, written back from the
wheel's descriptors. MIT in [LICENSE](../LICENSE) and the scope note in
[NOTICE](../NOTICE) do not relicense those inputs.

A licence cell that names a licence was read from what the cell or its row
names. Every other cell is **to be confirmed**: it has not been checked against
the pinned project's own licence files, its image's component notices or its
bundled dependencies' licences. No image was pulled or built for this inventory. The tables record
each input's pin and use.
"To be confirmed" is not a claim that an input has no licence, or that one
licence covers a whole container.

## Catalogues, images and source inputs

| Input | Version or pin source | Licence | Use |
|---|---|---|---|
| COVESA Vehicle Signal Specification | v6.0, commit `20c609bf95c73b51d483fb8f81a099d1d5b73066`; archive SHA in [generate.py](vss/generate.py) | to be confirmed | Source-tag archive; only its spec tree is extracted during generation; catalogue not vendored. |
| kuksa-databroker | 0.7.1; revision `a79e2420b319cedccd98298e2a75ee78cfca4b87`, image digest in [images.json](stack/images.json) | to be confirmed | Pulled by digest for the slice stack; not vendored. |
| kuksa-can-provider | 0.5.0; revision `d03dd7db364dd1ce9f7d0c614d80ebf6642ad167`, image digest in [images.json](stack/images.json) | to be confirmed | Pulled by digest for the slice stack; not vendored. |
| kuksa-csv-provider | 0.4.6; revision `30a92880914bedd7f7adf06cb7707719daab3fd4`, image digest in [images.json](stack/images.json) | to be confirmed | Pulled by digest for the slice stack; not vendored. |
| kuksa-mock-provider | 0.4.1; revision `eb60bbff8451d14537f0c56a173c6e927e80b859`, image digest in [images.json](stack/images.json) | to be confirmed | Pulled by digest for the slice stack; not vendored. |
| Python / Debian base image | 3.12.14-slim-trixie; digest in [images.json](stack/images.json) | to be confirmed, per bundled component | Pulled at local image build time; base and OS packages not vendored. |
| Eclipse Mosquitto | 2.0.22; test_only digest in [images.json](stack/images.json) | to be confirmed | Optional local broker tests; not a deployed stack component. |
| Autoware universe / ROS Jazzy | 1.9.0; index `sha256:2c3ae9b76b205f2bad7b4906e2096cd9929f44627aa87813faa6e366c21cc274` in [images.json](stack/images.json) | to be confirmed, per package | Pulled for planning simulation and as rosvss/carlaif's image base; no image vendored. |
| autoware_launch `config/system/diagnostics/autoware-main.yaml` | 0.52.0, as the Autoware image above holds it (its index digest in [images.json](stack/images.json)) | Apache-2.0, declared as Apache License 2.0 in autoware_launch's package.xml; [licence text](carlaif/config/LICENSE-Apache-2.0.txt). The installed package ships no NOTICE file. | Vendored, modified, at [carlaif/config/autoware-main-sdv.yaml](carlaif/config/autoware-main-sdv.yaml), the changes stated in its header (its `files:` by absolute path in the image, one `timeout: 3.0`); the diagnostic graph the CARLA 1.0 runs are to take. |
| Autoware universe / ROS Jazzy | 2.1.0; index `sha256:56b7bb2cc3e7259857ba8ed07430598b7d599e6cd79ad6c29612abce08e0a3ba` in [images.json](stack/images.json) (its `autoware2` entry) | to be confirmed, per package | Pulled by its index digest, amd64 only, for the CARLA 1.0 path's planning simulation, as carla10's client image base and as scenenode's image base (its nodes link rclcpp, nav_msgs and four of the Autoware message packages); no image vendored. |
| autoware_launch `config/system/diagnostics/autoware-main.yaml` | 0.53.0, as the Autoware 2.1.0 image above holds it (its index digest in [images.json](stack/images.json)) | Apache-2.0, declared as Apache License 2.0 in autoware_launch's package.xml; [licence text](carlaif/config/LICENSE-Apache-2.0.txt), the file the 0.52.0 copy's row names. The installed package ships no NOTICE file. | Vendored, modified, at [carlaif/config/autoware-main-sdv2.yaml](carlaif/config/autoware-main-sdv2.yaml), the changes stated in its header (its `files:` by absolute path in the image, one `timeout: 3.0`); the diagnostic graph the CARLA 1.0 runs on Autoware 2.1.0 are to take. |
| autoware_carla_interface | commit `94b8fbd3a8e4df661568270494369b06eb913d66`, tree `472ed962c44bdd6da71d32a5b8253a7fee6a5fc4`, [pin.json](carlaif/pin.json) | to be confirmed | Pinned package supplied to the interface build; source is staged outside the repo. |
| CARLA server, client and simulation assets | 0.9.16, 0.10.0 and 1.0; client wheel hashes in [requirements-live.lock](feeder/requirements-live.lock), [wheel.lock](carlaif/wheel.lock) and [wheel.lock](carla10/wheel.lock) | to be confirmed separately for code, engine and assets | Simulator supplied outside the repo; wheels installed at build/run time. Map/frame fixtures carry names and hashes, not assets. |
| CARLA 1.0 server image (`carlasim/carla`) | release 1.0; manifest and config digests in [images.json](stack/images.json) | to be confirmed separately for code, engine and assets | Pulled once by tag and run by digest as a server; its client wheel is copied out of it for the 1.0 client image; not vendored, bundled or pushed. |
| Cyclone DDS / rmw_cyclonedds_cpp | Autoware image's package set; [ros-env.json](aw/ros-env.json) selects the RMW, no independent version pin | to be confirmed | Middleware supplied by the Autoware image; XML configuration is project source. |
| Amazon Root CA 1 | sha256 in [ca.json](connector/ca.json) | to be confirmed | Fetched at run time for the connector's TLS trust; not vendored. |
| Autoware `sample-map-planning` (release 1.9.0's map archive) | map-file sha256 in [sample-lanelet-102.json](ctl/scenarios/sample-lanelet-102.json) | to be confirmed | Supplied outside the repo for the Autoware planning simulation; the scenario binds it by hash; no map file vendored. |
| zenoh (`eclipse/zenoh-bridge-ros2dds`) | Pinned by digest in [images.json](stack/images.json); run by digest with its own entrypoint, never pulled, bundled, deployed or scanned by the stack | to be confirmed | Transport bridge image; no zenoh source, generated code or binary is vendored. |
| Inter (the typeface) | 4.1, its release archive `Inter-4.1.zip` (sha256 in [inter-outlines.txt](cluster/fonts/inter-outlines.txt)); static TTFs Light, Regular, Medium and SemiBold | SIL Open Font License 1.1, checked against the archive's own LICENSE.txt, which is [cluster/fonts/OFL-Inter.txt](cluster/fonts/OFL-Inter.txt); it declares no Reserved Font Name | Vendored, modified: the outlines of the characters the cluster renderer v2 writes, converted to text at [cluster/fonts/inter-outlines.txt](cluster/fonts/inter-outlines.txt), and rasterised from it into the glyph atlases of [cluster/cl_font_inter.h](cluster/cl_font_inter.h) by [clfont.py](cluster/clfont.py); more characters for the street scene at [cluster/scene/fonts/scene-outlines.txt](cluster/scene/fonts/scene-outlines.txt), turned into [cluster/scene/scene_font.hpp](cluster/scene/scene_font.hpp) by [scenefont.py](cluster/scene/scenefont.py); no font file is vendored. |
| python-build-standalone | Runtime supplied to the setup harness in the upload bundle | to be confirmed, including its bundled libraries | Python environment unpacked outside the repo; no interpreter vendored. |
| OpenCV and NumPy for camera-file tests | Pins below; the camera path also uses the host's python3-opencv package | to be confirmed | Installed into the test venv or supplied by the host; no package vendored. |
| AWS CLI, Docker Engine / containerd, host Python and native C toolchain | Host-provided; Docker's required major is checked by the harness | to be confirmed, per component | Operator/host tools; no executable or SDK vendored. |
| GitHub checkout, setup-python, cache, upload-artifact and download-artifact actions | v4, v5, v4, v4 and v4 in [tooling.yml](../.github/workflows/tooling.yml) | to be confirmed | CI actions fetched by GitHub, not copied into the repository. |
| ruff, pytest and mypy | 0.16.8, 9.1.1 and 1.18.2 | to be confirmed | Installed only in the CI tooling environment. |
| C++ toolchain of the Autoware image (g++, CMake, colcon, libstdc++) | The Autoware 2.1.0 image's own, by its amd64 manifest digest in [images.json](stack/images.json) (its `autoware2` entry), colcon-core 0.21.3 among them; versions recorded as the sdv-scenenode image's labels | to be confirmed | Host-provided build tool for sdv/scenenode, used inside a local image; libstdc++ and libgcc are linked statically into local test drivers only; not redistributed or vendored. |
| Rust toolchain (rustc, cargo, rust-std, clippy, rustfmt) and rustup | 1.100.0, pinned in [rust-toolchain.toml](claimrs/rust-toolchain.toml); rustup-init from static.rust-lang.org | to be confirmed | Host-provided build tool for sdv/claimrs, installed in WSL only; nothing from it is vendored or redistributed. |
| Android Emulator | Operator-supplied SDK tool | to be confirmed | Emulator host for the AAOS bridge; no executable vendored. |
| Android SDK Platform-Tools (`adb`) | Operator-supplied SDK tool | to be confirmed | Bridge-to-emulator transport; no executable vendored. |
| Debian's `adb` package and its dependencies, in the adb tool image | 1:34.0.5-12 from the Debian snapshot 20261201T000000Z, pinned in [adb_image.json](aaos/adb_image.json) | to be confirmed, per package | Built into a local arm64 image on the PC for the AAOS bridge's board form; not vendored; the image is not committed. |
| Android Automotive OS system image | Operator-supplied SDK image (emulator form) or operator-built AOSP image (board form) | to be confirmed, per bundled component | Bridge target on the PC (emulator form) or on a Raspberry Pi 5 (board form); no image or display material vendored. |
| JDK, and the Android SDK's `platforms;android-35` (with its optional `android.car.jar`) and `build-tools;35.0.0` | Operator-supplied, found through `JAVA_HOME` and `ANDROID_HOME`; compileSdk 35 and build-tools 35.0.0 in [build.gradle.kts](aaos/cockpit-app/app/build.gradle.kts); no JDK version is pinned in the tree | to be confirmed, per component | Host-provided build tools for the cockpit app; the app is compiled against `android.car.jar` (`useLibrary`), which is not packaged into its APK; nothing from them is vendored or redistributed. |
| Gradle wrapper (`gradlew`, `gradlew.bat`, `gradle-wrapper.jar`) | Gradle 8.14.9; the distribution's sha256 in [gradle-wrapper.properties](aaos/cockpit-app/gradle/wrapper/gradle-wrapper.properties) | Apache-2.0 (the licence header in `gradlew` and `gradlew.bat`) | Vendored, unmodified, as Gradle's wrapper task wrote them, at [aaos/cockpit-app/](aaos/cockpit-app/); the wrapper fetches the pinned Gradle distribution at build time; the distribution is not vendored. |
| Android Gradle plugin | 8.13.2; it and its dependencies by sha256 in [verification-metadata.xml](aaos/cockpit-app/gradle/verification-metadata.xml) | to be confirmed, per bundled component | Resolved from Google's Maven repository at build time for the cockpit app; not vendored. |
| Kotlin (Gradle plugin and standard library) | 2.4.21; by sha256 in [verification-metadata.xml](aaos/cockpit-app/gradle/verification-metadata.xml) | to be confirmed | Resolved from Maven Central at build time; the standard library is packaged into the cockpit app's APK, which is not committed. |
| JUnit | 4.13.2; by sha256 in [verification-metadata.xml](aaos/cockpit-app/gradle/verification-metadata.xml) | to be confirmed | The cockpit app's JVM tests only; resolved at build time; not vendored or packaged. |
| LiteRT-LM (`litertlm-android`, `litertlm-jvm`) | 0.19.1; by sha256 in [verification-metadata.xml](aaos/cockpit-app/gradle/verification-metadata.xml) | Apache-2.0 (its POM and the archive's LICENSE); its native library bundles other projects under their own licences, listed in the archive's THIRD_PARTY_NOTICE.txt, which were not checked one by one | The cockpit app's assistant, only in a build with `-PcockpitAssistant=true`: the Android form is packaged into that APK, the JVM form runs the PC's test. Neither the LICENSE nor the THIRD_PARTY_NOTICE.txt is packaged with the APK, so they go beside any copy handed on. Resolved from Google's Maven repository at build time; not vendored; the APK is not committed. |
| Gson, with Error Prone annotations | 2.14.0 and 2.48.0, LiteRT-LM's dependencies; by sha256 in [verification-metadata.xml](aaos/cockpit-app/gradle/verification-metadata.xml) | Apache-2.0 (their POMs) | Packaged into the assistant build's APK only; resolved at build time; not vendored. |
| kotlin-reflect | 2.4.0, LiteRT-LM's dependency; by sha256 in [verification-metadata.xml](aaos/cockpit-app/gradle/verification-metadata.xml) | Apache-2.0 (its POM) | Packaged into the assistant build's APK only; resolved at build time; not vendored. |
| kotlinx.coroutines (`-android`, `-core-jvm`), with JetBrains annotations | 1.11.0 and 23.0.0, LiteRT-LM's dependencies; by sha256 in [verification-metadata.xml](aaos/cockpit-app/gradle/verification-metadata.xml) | Apache-2.0 (their POMs) | Packaged into the assistant build's APK only; resolved at build time; not vendored. |
| granite-embedding-311m-multilingual-r2, IBM's model as LiteRT's organisation on Hugging Face converted it | `granite-embedding-311m-r2_wi8fc.litertlm`; size and sha256 in [Embedder.kt](aaos/cockpit-app/assistant/src/main/kotlin/sdv/cockpit/assistant/Embedder.kt) | Apache-2.0 (the LICENSE file of the converted model's repository) | Supplied by the operator into the assistant's files directory; in neither the repository nor the APK. The head's weights in the repository were trained on its output from this project's own phrases. |
| Hamcrest core | 1.3, JUnit's dependency; by sha256 in [verification-metadata.xml](aaos/cockpit-app/gradle/verification-metadata.xml) | to be confirmed | The cockpit app's JVM tests only; resolved at build time; not vendored or packaged. |
| Feeder aarch64 wheels | [recorder lock](stack/recorder/requirements.aarch64.lock) and [sim lock](sim/requirements.aarch64.lock) | to be confirmed, per distribution | Supplied outside the repository for the feeder deploy set; no wheel vendored. |
| kuksa.val.v2 API (`val.proto`, `types.proto`) | kuksa-client 0.6.0's descriptors (its wheel's sha256 in [requirements.lock](bridge/requirements.lock)), written back as [sdv/cpp/proto](cpp/proto/) | Apache-2.0 (the wheel's metadata) | Vendored as written back from the wheel's descriptors, each file under an SPDX header naming Eclipse KUKSA; compiled into the C++ base's kuksa client at build time. |
| gRPC C++ (with upb and address_sorting) | 1.51.1; Ubuntu's .debs from one snapshot, by sha256 in the C++ build image's SHA256SUMS ([build_image.py](cpp/build_image.py)) | to be confirmed | Linked statically into the C++ base's binaries (sdv/cpp); the .debs are supplied outside the repo and installed only in a local build image; not vendored. |
| Protocol Buffers C++ runtime | 3.21.12, with protoc; as gRPC's row | to be confirmed | Linked statically into the C++ base's binaries; protoc generates the API's code at build time; not vendored. |
| Abseil C++ | 20220623.1; as gRPC's row | to be confirmed | Linked statically into the C++ base's binaries; not vendored. |
| RE2 | 20230301; as gRPC's row | to be confirmed | Linked statically into the C++ base's binaries; not vendored. |
| c-ares | 1.27.0; as gRPC's row | to be confirmed | Linked statically into the C++ base's binaries (its archive, libcares_static.a); not vendored. |
| OpenSSL | 3.0.13; the Autoware 2.1.0 image's own (its `autoware2` entry in [images.json](stack/images.json)) | to be confirmed | Linked statically into the C++ base's binaries (gRPC's TLS); not vendored. |
| zlib | 1.3; the Autoware 2.1.0 image's own | to be confirmed | Linked statically into the C++ base's binaries; not vendored. |
| Eclipse S-CORE communication (`mw::com`, LoLa) | v0.7.0, commit `e4fba937dbd9882455b42da53c331221581138e2`, the PIN of [build_score.py](score/build_score.py) | Apache-2.0 (its LICENSE and NOTICE) | Linked statically into `libcl_score.so` and `cl-gw` (sdv/score); built in a clone outside the repository; not vendored. |
| Eclipse S-CORE baselibs | 0.2.21, by communication's own lock file | Apache-2.0 (its LICENSE and NOTICE) | Linked statically into the same two files as communication's dependency; fetched by Bazel at build time; not vendored. |
| Eclipse S-CORE lifecycle (the launch manager) | v0.12.1, commit `f7b11caa0be010d32376f1467e2a78e7aae4426b`, the PIN of [build_lifecycle.py](score/build_lifecycle.py); with baselibs 0.2.22, communication 0.6.0 and logging 0.2.11, by its own lock file | Apache-2.0 (its LICENSE and NOTICE) | `launch_manager`, unedited, and its client library linked statically into `lc-super` (sdv/score); built in a clone outside the repository; not vendored. Both also hold libacl and, for arm64, GCC's libraries, as the next two rows. |
| FlatBuffers | 25.12.19, by lifecycle's lock file | Apache-2.0 | Its headers are compiled into `launch_manager`, which reads its configuration with them; fetched by Bazel at build time; not vendored. |
| libacl (Ubuntu's `libacl1-dev`) | 2.3.1-1, by baselibs' `acl-deb` rule | LGPL-2.1-or-later (the library, by the package's copyright file) | Linked statically into the Linux builds (amd64, arm64) of the same two files as baselibs' dependency; the QNX build has none; fetched by Bazel at build time; its copyright file and the licence's text go with the binaries; not vendored. |
| GCC runtime libraries (libstdc++, libgcc) | 12.2.0, of the arm64 toolchain communication's lock file pins | GPL-3.0-or-later WITH GCC-exception-3.1 (the toolchain's COPYING3 and COPYING.RUNTIME) | Linked statically into the arm64 Linux builds of the same two files; the amd64 builds take the host's; fetched by Bazel at build time; not vendored. |
| Yocto Project layers (bitbake, openembedded-core, meta-yocto, meta-openembedded, meta-virtualization) | 6.0.5 (Wrynose), each at the commit in [layers.txt](yocto/layers.txt) | MIT for the metadata, GPL-2.0-only for bitbake (each repository's own statement); per package for what they build | Cloned by [build.sh](yocto/build.sh) to build the Linux guest's image; the build writes the image's own licence list and SPDX file; not vendored. |
| kuksa-client's archive and the protocol files of kuksa-proto | 0.6.0 by sha256 and commit `28bf76ae57085dad425eedd95bc7bd442e1314a7`, both in [the recipe](yocto/meta-sdv/recipes-devtools/python/python3-kuksa-client_0.6.0.bb) | Apache-2.0 (the archive's LICENSE; the protocol files' headers) | Fetched by the Yocto build and installed in the guest's image; not vendored. |

Local project images inherit the base and locked dependencies above. The
recorder additionally stages the pinned upstream `recorder.py` from
`sources.csv-recorder` in [images.json](stack/images.json); that source's licence
is **to be confirmed** at its recorded revision. The drill's derived image uses
the app's base and lock, as [build_drill.py](drill/build_drill.py) describes.
No QNX component is supplied by these recipes; the operator supplies it under
its own licence, outside the repository.

## Locked Python distributions

Every distribution in the lock files of the groups below is listed, including
transitive dependencies. Versions and wheel hashes remain authoritative in those locks;
the group identifies the build or run that installs them. All are installed
from wheels at build/run time, never vendored as source or binaries here.

| Group | Lock and use |
|---|---|
| L1 | [sdv/apps/hard-brake-hazard/requirements.aarch64.lock](apps/hard-brake-hazard/requirements.aarch64.lock) |
| L2 | [sdv/apps/hard-brake-hazard/requirements.lock](apps/hard-brake-hazard/requirements.lock) |
| L3 | [sdv/bridge/requirements.aarch64.lock](bridge/requirements.aarch64.lock) |
| L4 | [sdv/bridge/requirements.lock](bridge/requirements.lock) |
| L5 | [sdv/carlaif/wheel.lock](carlaif/wheel.lock) |
| L6 | [sdv/cloud/breaker/requirements-dev.lock](cloud/breaker/requirements-dev.lock) |
| L7 | [sdv/connector/requirements.aarch64.lock](connector/requirements.aarch64.lock) |
| L8 | [sdv/connector/requirements.lock](connector/requirements.lock) |
| L9 | [sdv/feeder/requirements-live.lock](feeder/requirements-live.lock) |
| L10 | [sdv/rosvss/requirements.lock](rosvss/requirements.lock) |
| L11 | [sdv/sim/requirements.aarch64.lock](sim/requirements.aarch64.lock) |
| L12 | [sdv/sim/requirements.lock](sim/requirements.lock) |
| L13 | [sdv/stack/recorder/requirements.aarch64.lock](stack/recorder/requirements.aarch64.lock) |
| L14 | [sdv/stack/recorder/requirements.lock](stack/recorder/requirements.lock) |
| L15 | [sdv/vss/requirements.lock](vss/requirements.lock) |
| L16 | [orin-native/edge-llm/requirements-dry.lock](../orin-native/edge-llm/requirements-dry.lock) |
| L17 | [sdv/carla10/wheel.lock](carla10/wheel.lock) |

| Distribution | Version(s) | Installed by | Licence |
|---|---|---|---|
| annotated-types | 0.8.0 | L15 | to be confirmed |
| anytree | 2.13.0 | L15 | to be confirmed |
| argparse-addons | 0.12.0 | L3, L4, L9, L11, L12 | to be confirmed |
| attrs | 26.1.0 | L15 | to be confirmed |
| awscrt | 0.36.1 | L7, L8 | to be confirmed |
| awsiotsdk | 1.31.0 | L7, L8 | to be confirmed |
| bitstruct | 8.23.0 | L3, L4, L9, L11, L12 | to be confirmed |
| boto3 | 1.43.111 | L6 | to be confirmed |
| botocore | 1.43.111 | L6 | to be confirmed |
| cantools | 44.1.0 | L3, L4, L9, L11, L12 | to be confirmed |
| carla | 1.0, 0.10.0, 0.9.16 | L5, L9, L17 | to be confirmed |
| case-converter | 1.2.0 | L15 | to be confirmed |
| click | 8.5.0 | L15 | to be confirmed |
| cmd2 | 4.2.4 | L1, L2, L3, L4, L7, L8, L10, L13, L14 | to be confirmed |
| crccheck | 1.3.1 | L3, L4, L9, L11, L12 | to be confirmed |
| graphene | 3.4.3 | L15 | to be confirmed |
| graphql-core | 3.2.13 | L15 | to be confirmed |
| graphql-relay | 3.2.0 | L15 | to be confirmed |
| grpcio | 1.84.0 | L1, L2, L3, L4, L7, L8, L10, L13, L14 | to be confirmed |
| grpcio-tools | 1.82.1 | L1, L2, L3, L4, L7, L8, L10, L13, L14 | to be confirmed |
| jmespath | 1.1.0 | L6 | to be confirmed |
| jsonpath-ng | 1.8.0 | L1, L2, L3, L4, L7, L8, L10, L13, L14 | to be confirmed |
| jsonschema | 4.26.0 | L15 | to be confirmed |
| jsonschema-specifications | 2025.9.1 | L15 | to be confirmed |
| kuksa-client | 0.6.0 | L1, L2, L3, L4, L7, L8, L10, L13, L14 | to be confirmed |
| markdown-it-py | 4.2.0 | L1, L2, L3, L4, L7, L8, L10, L13, L14, L15 | to be confirmed |
| mdurl | 0.1.2 | L1, L2, L3, L4, L7, L8, L10, L13, L14, L15 | to be confirmed |
| numpy | 2.5.3 | L15, L16 | to be confirmed |
| opencv-python-headless | 4.14.0.94 | L16 | to be confirmed |
| packaging | 26.3 | L3, L4, L9, L11, L12 | to be confirmed |
| pandas | 3.0.6 | L15 | to be confirmed |
| prompt-toolkit | 3.0.53 | L1, L2, L3, L4, L7, L8, L10, L13, L14 | to be confirmed |
| protobuf | 7.36.2 | L1, L2, L3, L4, L7, L8, L10, L13, L14 | to be confirmed |
| pydantic | 2.13.5 | L15 | to be confirmed |
| pydantic-core | 2.46.5 | L15 | to be confirmed |
| pygments | 2.21.0 | L1, L2, L3, L4, L7, L8, L10, L13, L14, L15 | to be confirmed |
| pyparsing | 3.3.3 | L15 | to be confirmed |
| pyperclip | 1.11.0 | L1, L2, L3, L4, L7, L8, L10, L13, L14 | to be confirmed |
| python-can | 4.6.1 | L3, L4, L9, L11, L12 | to be confirmed |
| python-dateutil | 2.9.0.post0 | L6, L15 | to be confirmed |
| pyyaml | 6.0.3 | L15 | to be confirmed |
| rdflib | 7.6.0 | L15 | to be confirmed |
| referencing | 0.37.0 | L15 | to be confirmed |
| rich | 15.0.0 | L1, L2, L3, L4, L7, L8, L10, L13, L14, L15 | to be confirmed |
| rich-argparse | 1.8.0 | L1, L2, L3, L4, L7, L8, L10, L13, L14 | to be confirmed |
| rich-click | 1.9.9 | L15 | to be confirmed |
| rpds-py | 2026.6.3 | L15 | to be confirmed |
| s3transfer | 0.19.2 | L6 | to be confirmed |
| setuptools | 84.0.0 | L1, L2, L3, L4, L7, L8, L10, L13, L14 | to be confirmed |
| six | 1.17.0 | L6, L15 | to be confirmed |
| textparser | 0.26.2 | L3, L4, L9, L11, L12 | to be confirmed |
| typing-extensions | 4.16.0 | L1, L2, L3, L4, L7, L8, L9, L10, L11, L12, L13, L14, L15 | to be confirmed |
| typing-inspection | 0.4.4 | L15 | to be confirmed |
| urllib3 | 2.8.0 | L6 | to be confirmed |
| vss-tools | 6.0.0 | L15 | to be confirmed |
| wcwidth | 0.9.1 | L1, L2, L3, L4, L7, L8, L10, L13, L14 | to be confirmed |
| websockets | 17.1 | L1, L2, L3, L4, L7, L8, L10, L13, L14 | to be confirmed |
| wrapt | 1.17.3 | L3, L4, L9, L11, L12 | to be confirmed |

This inventory does not establish licence compatibility or permission to redistribute an input.

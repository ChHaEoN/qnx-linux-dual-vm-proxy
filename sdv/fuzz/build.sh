#!/usr/bin/env bash
# build.sh -- the fuzz targets, with AddressSanitizer and UndefinedBehaviorSanitizer (sdv/fuzz/README.md).
#
#     build.sh OUT_DIR [TARGET...]            replay programs with g++ (CXX, CC): no new dependency
#     FZ_ENGINE=libfuzzer build.sh OUT_DIR    fuzzers with clang++; fz_kuksa too where gRPC's headers are installed
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd); sdv=$(dirname "$here")
[ $# -ge 1 ] || { sed -n '2,6p' "$0" >&2; exit 2; }
mkdir -p "$1"; out=$(cd "$1" && pwd); shift
flags="-g -O1 -fno-omit-frame-pointer -fno-sanitize-recover=all"
if [ "${FZ_ENGINE:-replay}" = libfuzzer ]; then
    CC=${CC:-clang}; CXX=${CXX:-clang++}; main=; san="-fsanitize=address,undefined,float-cast-overflow,fuzzer-no-link"; engine="-fsanitize=fuzzer --rtlib=compiler-rt --unwindlib=libgcc"
else
    CC=${CC:-gcc}; CXX=${CXX:-g++}; main=$here/replay.cpp; san="-fsanitize=address,undefined,float-cast-overflow"; engine=
fi
c=$sdv/cluster; p=$sdv/cpp
declare -A src=(
    [fz_json]="$p/lib/json.cpp"
    [fz_cluster]="$c/cl_feed.c $c/cl_step.c $c/cl_backup.c $c/cl_link.c $c/cl_qm.c"
    [fz_draw]="$c/cl_feed.c $c/cl_step.c $c/cl_backup.c $c/cl_render.c $c/cl_r2.c $c/cl_r2_static.c $c/cl_show.c $c/cl_net.c $c/cl_layer.c $c/cl_mode.c $c/cl_budget.c"
    [fz_scene]="$p/scene/scene_core.cpp $p/lib/json.cpp $p/lib/text.cpp $p/lib/fs.cpp $p/lib/sha256.cpp $p/lib/clock_real.cpp $c/cl_map.c $c/cl_qm.c $c/cl_step.c $c/cl_feed.c"
    [fz_senders]="$p/clfeed/feed.cpp $p/clbackup/clbackup_core.cpp $p/carstate/carstate.cpp $p/lib/json.cpp $p/lib/sha256.cpp $p/lib/fs.cpp $p/lib/text.cpp $p/lib/clock_real.cpp $c/cl_feed.c $c/cl_backup.c $c/cl_step.c"
    [fz_ota]="$here/ota_verify.c $p/otapi5/otapi5_check.cpp $p/lib/json.cpp $p/lib/text.cpp $p/lib/fs.cpp $p/lib/sha256.cpp $p/lib/run.cpp $p/lib/clock_real.cpp $sdv/../tests/fixtures/ota-pi5/boringssl_shim.c -lcrypto"
    [fz_tools]="$p/lib/vhal.cpp $p/lib/json.cpp $p/lib/text.cpp $p/lib/fs.cpp $p/lib/run.cpp $p/lib/sha256.cpp $p/lib/clock_real.cpp $p/appstatus/appstatus_core.cpp $p/cockpitorin/checks.cpp $p/bridge/core.cpp"
    [fz_display]="$p/display/http.cpp $p/display/telemetry.cpp $p/display/record.cpp $p/display/cockpit.cpp $p/lib/json.cpp $p/lib/text.cpp $p/lib/fs.cpp $p/lib/clock_real.cpp"
    [fz_http]="$p/display/http.cpp $p/lib/json.cpp $p/lib/text.cpp $p/lib/fs.cpp $p/lib/clock_real.cpp"
    [fz_apps]="$p/overspeed/overspeed.cpp $p/cockpitpush/cockpitpush.cpp $p/lib/json.cpp $p/lib/text.cpp"
    [fz_update]="$p/cockpitpush/cockpitpush.cpp $p/otapi5/otapi5_check.cpp $p/lib/json.cpp $p/lib/text.cpp $p/lib/fs.cpp $p/lib/run.cpp $p/lib/sha256.cpp $p/lib/clock_real.cpp -lcrypto"
    [fz_bridge]="$p/bridge/core.cpp $p/lib/json.cpp $p/lib/text.cpp $p/lib/fs.cpp $p/lib/run.cpp $p/lib/sha256.cpp $p/lib/clock_real.cpp"
    [fz_feed]="$c/cl_feed.c $c/cl_step.c $c/cl_backup.c $c/cl_render.c $c/cl_r2.c $c/cl_r2_static.c $c/cl_show.c $c/cl_net.c $c/cl_layer.c $c/cl_mode.c $c/cl_budget.c"
    [fz_look]="$c/cl_r2.c $c/cl_r2_static.c $c/cl_render.c"
    [fz_render]="$c/cl_render.c"
    [fz_street]="$c/scene/scene.cpp $c/scene/scene_car.cpp $c/scene/scene_geom.cpp $c/scene/scene_mesh.cpp $c/scene/scene_ui.cpp $c/cl_qm.c $c/cl_step.c $c/cl_feed.c $c/cl_map.c $c/cl_layer.c"
    [fz_contract]="$p/bridge/core.cpp $p/lib/json.cpp $p/lib/text.cpp $p/lib/fs.cpp $p/lib/run.cpp $p/lib/sha256.cpp $p/lib/clock_real.cpp"
    [fz_drive]="$p/drivestate/drive_core.cpp $p/lib/json.cpp $p/lib/text.cpp $p/lib/fs.cpp"
    [fz_gw]=""
    [fz_hold]="$p/hold/hold_core.cpp $p/hold/hold_link.cpp $p/lib/json.cpp $p/lib/fs.cpp $p/lib/sha256.cpp $p/lib/text.cpp"
    [fz_fault]="$p/faultlog/record.cpp $p/faultlog/lines.cpp"
    [fz_accepted]="$here/ota_accepted.c -lcrypto"
    [fz_misc]="$p/display/pi4.cpp $p/keeper/tokens.cpp $p/lib/json.cpp $p/lib/fs.cpp $p/lib/text.cpp $p/lib/run.cpp $p/lib/clock_real.cpp"
)
inc="-I$here -I$p/lib -I$p/lib/include -I$sdv/cluster -I$sdv/cluster/scene -I$sdv/score -I$here/gl"
for d in scene clfeed clbackup carstate otapi5 appstatus cockpitorin bridge display overspeed cockpitpush drivestate hold faultlog keeper; do inc="$inc -I$p/$d"; done
names=("$@")
[ $# -gt 0 ] || names=(fz_json fz_cluster fz_draw fz_scene fz_senders fz_ota fz_tools fz_bridge fz_display fz_http fz_apps
                       fz_feed fz_look fz_render fz_street fz_contract fz_drive fz_gw fz_update
                       fz_hold fz_fault fz_accepted fz_misc)
if [ -d "$sdv/safecore" ]; then                           # a part of fz_misc
    src[fz_misc]+=" $sdv/safecore/sc_core.c $sdv/safecore/sc_e2e.c $sdv/safecore/sc_adapter.c"; inc="$inc -I$sdv/safecore -DFZ_SAFECORE"
fi
if [ -d "$sdv/ctlcpp" ]; then                             # ctlcore: a part of fz_json, and the whole of two targets
    src[fz_json]+=" $sdv/ctlcpp/src/ctlcore/*.cpp"; inc="$inc -I$sdv/ctlcpp/include -DFZ_CTLCORE"
    src[fz_client]="$sdv/ctlcpp/src/ctlcore/*.cpp"; src[fz_ctl]=${src[fz_client]}
    [ $# -gt 0 ] || names+=(fz_client fz_ctl)
else
    echo "fz_json: no sdv/ctlcpp here: built without ctlcore's reader; no fz_client, no fz_ctl" >&2
fi
if [ $# = 0 ] && [ "${FZ_ENGINE:-replay}" = libfuzzer ] && pkg-config --exists grpc++ protobuf 2>/dev/null; then names+=(fz_kuksa); fi
mkdir -p "$out/obj"
declare -A made=()                                       # source -> object: a file two targets hold is compiled once
for t in "${names[@]}"; do
    objs=(); libs=(); extra=
    if [ "$t" = fz_kuksa ]; then
        gen=$out/obj/proto; mkdir -p "$gen/kuksa/val/v2" "$gen/in/kuksa/val/v2"
        cp "$p"/proto/*.proto "$gen/in/kuksa/val/v2/"
        protoc -I "$gen/in" --cpp_out="$gen" --grpc_out="$gen" --plugin=protoc-gen-grpc="$(command -v grpc_cpp_plugin)" "$gen"/in/kuksa/val/v2/*.proto
        files="$gen/kuksa/val/v2/*.cc $p/lib/text.cpp"; extra="-I$gen"; read -r -a libs <<< "$(pkg-config --libs grpc++ protobuf)"
    else
        files=${src[$t]}
    fi
    for f in $here/$t.cpp $main $files; do
        case $f in
            -l*) libs+=("$f"); continue ;;
            *.c) cmd="$CC -std=gnu99 -D_GNU_SOURCE" ;;
            # clang 18 ends on this file with an error of its own: g++ makes it, without the sanitizers
            */drive_core.cpp) if [ -z "$main" ]; then o=$out/obj/drive_core.o; g++ -std=c++17 -ffp-contract=off -g -O1 $inc -c "$f" -o "$o"; objs+=("$o"); continue; fi; cmd="$CXX -std=c++17 -ffp-contract=off" ;;
            *) cmd="$CXX -std=c++17 -ffp-contract=off" ;;
        esac
        o=${made[$f]:-}
        if [ -z "$o" ]; then
            o=$out/obj/${#made[@]}-$(basename "$f").o; made[$f]=$o
            $cmd $flags $san $inc $extra -c "$f" -o "$o"
        fi
        objs+=("$o")
    done
    $CXX $flags $san $engine "${objs[@]}" "${libs[@]}" -pthread -lm -o "$out/$t"
    echo "$t"
done

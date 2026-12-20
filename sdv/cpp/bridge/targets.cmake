# targets.cmake -- the claim bridge's targets (sdv/cpp/bridge; the cpp-rewrite plan's CPP-B), one sdvcpp_target call for
# each name of targets.json and nothing else (sdv/cpp/README.md, Package targets). sdv/cpp/build_image.py builds them with
# the project's flags and static link line; each has its -test variant with the virtual clock.
#
# sdv-claim-bridge: the deployed binary, the bridge in broker mode (main.cpp over the core and the broker adapter).
sdvcpp_target(sdv-claim-bridge SOURCES main.cpp core.cpp broker.cpp bridge.hpp)

# bridgecpp_vectors: tier 1's driver, one JSON case per line in, one JSON reply per line out.
sdvcpp_target(bridgecpp_vectors SOURCES vectors.cpp core.cpp broker.cpp bridge.hpp)

# bridgecpp_drive: tier 2's driver, an event script played through the core on the virtual schedule.
sdvcpp_target(bridgecpp_drive SOURCES drive.cpp core.cpp broker.cpp bridge.hpp)

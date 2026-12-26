# The drive-state producer's targets (sdv/cpp/README.md, "Package targets"): sdv-drive-state, the cluster feed v2's producer of the
# engagement and the takeover level, and the vector driver of its rules, which only the tests run.
sdvcpp_target(sdv-drive-state SOURCES sdv_drive_state.cpp drive_core.cpp drive_clear.cpp)
sdvcpp_target(drive_vectors SOURCES drive_vectors.cpp drive_core.cpp)

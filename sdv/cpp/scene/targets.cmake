# CL-Q2's targets (sdv/cpp/README.md, "Package targets"): the QM feed's sender sdv-scene-send, in replay form, and
# scene_vectors, the vector driver the tests drive, never deployed; both hold scene_core.
sdvcpp_target(sdv-scene-send SOURCES sdv_scene_send.cpp scene_core.cpp)
sdvcpp_target(scene_vectors SOURCES scene_vectors.cpp scene_core.cpp)

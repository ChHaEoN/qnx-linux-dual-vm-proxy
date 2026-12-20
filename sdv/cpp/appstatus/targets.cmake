# CPP-A's targets (sdv/cpp/README.md, "Package targets"): the deployed sender sdv-app-status (sdv/aaos/app_status.py
# stays the reference, never deployed) and appstatus_vectors, the vector driver the tests drive, never deployed; both
# hold appstatus_core.
sdvcpp_target(sdv-app-status SOURCES sdv_app_status.cpp appstatus_core.cpp)
sdvcpp_target(appstatus_vectors SOURCES appstatus_vectors.cpp appstatus_core.cpp)

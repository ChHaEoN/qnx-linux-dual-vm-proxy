# The hold's targets (sdv/cpp/README.md, "Package targets"): sdv-hold, the word "parked and cannot be driven" and the hold of the car
# behind it, on the vehicle's side and on the guest's, and the vector driver of its rules, which only the tests run.
sdvcpp_target(sdv-hold SOURCES sdv_hold.cpp hold_core.cpp hold_link.cpp)
sdvcpp_target(hold_vectors SOURCES hold_vectors.cpp hold_core.cpp hold_link.cpp)

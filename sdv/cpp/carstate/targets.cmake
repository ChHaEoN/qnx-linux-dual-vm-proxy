# CL-P1's target (sdv/cpp/README.md, "Package targets"): sdv-car-state, the cluster feed v2's producer of lateral
# acceleration, odometer, trip, range and outside temperature, on the Orin's loopback databroker.
sdvcpp_target(sdv-car-state SOURCES sdv_car_state.cpp carstate.cpp)

# The Display's egress on the Orin (README.md): the service, and the tests' driver of its record rules.
sdvcpp_target(sdv-display-egress SOURCES sdv_display_egress.cpp record.cpp cockpit.cpp pi4.cpp telemetry.cpp http.cpp link.cpp)
sdvcpp_target(display_vectors SOURCES display_vectors.cpp record.cpp cockpit.cpp pi4.cpp telemetry.cpp)

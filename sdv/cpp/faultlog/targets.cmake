# The fault record's targets (sdv/cpp/README.md, "Package targets"): the record's own program, and the Orin's watch that writes to it.
sdvcpp_target(sdv-fault-log SOURCES sdv_fault_log.cpp record.cpp lines.cpp)
sdvcpp_target(sdv-fault-watch SOURCES sdv_fault_watch.cpp record.cpp lines.cpp)

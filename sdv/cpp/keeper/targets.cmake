# The keeper's target (sdv/cpp/README.md, "Package targets"): sdv-stack-keeper, which starts the databroker's side of the stack again.
sdvcpp_target(sdv-stack-keeper SOURCES sdv_stack_keeper.cpp bus.cpp link.cpp tokens.cpp)

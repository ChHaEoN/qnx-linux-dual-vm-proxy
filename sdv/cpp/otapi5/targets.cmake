# sdv/cpp/otapi5/targets.cmake -- CPP-C's two targets (README.md, "Package targets"): the push sdv-ota-pi5 and its vector driver.
sdvcpp_target(sdv-ota-pi5 SOURCES sdv_ota_pi5.cpp otapi5_check.cpp otapi5.hpp)
sdvcpp_target(otapi5_vectors SOURCES otapi5_vectors.cpp otapi5_check.cpp otapi5.hpp)
# The Orin's own programs as one signed set (sdv/ota/PLATFORM.md); here because it reads the same release statement.
sdvcpp_target(sdv-platform-switch SOURCES platform_switch.cpp otapi5_check.cpp otapi5.hpp)

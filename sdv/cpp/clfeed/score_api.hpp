// score_api.hpp -- the four functions of libcl_score.so that cl-feed calls (sdv/cpp/clfeed).
//
// A package of sdv/cpp includes nothing outside its directory, and the library is loaded with dlopen, so the types of
// sdv/score/cl_score.h are written here again. What each function promises is in that header; tests/test_sdv_score_orin.py
// compiles both headers together and assigns each function to its type here.
#ifndef CLFEED_SCORE_API_HPP
#define CLFEED_SCORE_API_HPP

#include <cstddef>
#include <cstdint>

struct cl_score_tx;

extern "C" {
typedef int (*cl_score_init_fn)(const char* config_path);
typedef cl_score_tx* (*cl_score_tx_open_fn)(const char* instance);
typedef int (*cl_score_send_fn)(cl_score_tx* tx, const unsigned char* buf, std::size_t len, std::uint64_t stamp_ns);
typedef void (*cl_score_tx_close_fn)(cl_score_tx* tx);
}

#endif

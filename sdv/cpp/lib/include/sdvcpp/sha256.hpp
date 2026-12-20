// sha256.hpp -- SHA-256 (FIPS 180-4), standard library only (sdv/cpp, sdvcpp; the cpp-rewrite plan's CPP-0).
//
// The library's own copy of ctlcore's (sdv/ctlcpp is not shared: merged C++ is not moved). sdvcpp_selftest holds it to
// FIPS 180-4's published examples; the tests hold it to hashlib.
#ifndef SDVCPP_SHA256_HPP
#define SDVCPP_SHA256_HPP

#include <string>

namespace sdv {

std::string sha256_hex(const std::string& bytes);    // 64 lowercase hex digits

}  // namespace sdv

#endif

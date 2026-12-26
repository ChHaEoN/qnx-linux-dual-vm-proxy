// sdvcpp_selftest.cpp -- the C++ base's self-test (sdv/cpp).
//
// Run by the build (build_image.py's BUILD_SH) after each build and before any binary leaves the container: a failure
// fails the build. It needs no network and no file outside the container's own: FIPS 180-4's published SHA-256 examples,
// hand cases of the JSON reader and writer (each output written as json.dumps writes it), of Python's str operations and
// of serial_kind and server_argv, and the runner on /bin/sh. The Python equality of every port is the test module's
// (tests/test_sdv_cpp_base.py), not this file's. Prints each failure and, last, "sdvcpp_selftest: ok" or exits 1.
#include <cerrno>
#include <csignal>
#include <cstdio>
#include <cstring>
#include <string>
#include <vector>

#include "sdvcpp/clock.hpp"
#include "sdvcpp/json.hpp"
#include "sdvcpp/run.hpp"
#include "sdvcpp/sha256.hpp"
#include "sdvcpp/text.hpp"
#include "sdvcpp/vhal.hpp"

#ifndef SDVCPP_SOURCES
#error "SDVCPP_SOURCES names the sources digest (build_image.py passes it)"
#endif

namespace {

int failures = 0;

void check(bool ok, const std::string& what) {
    if (!ok) {
        ++failures;
        std::printf("FAIL %s\n", what.c_str());
    }
}

void eq(const std::string& got, const std::string& want, const std::string& what) {
    check(got == want, what + ": got [" + got + "], want [" + want + "]");
}

void sha256_cases() {
    eq(sdv::sha256_hex("abc"), "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad", "sha256 abc");
    eq(sdv::sha256_hex(""), "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855", "sha256 empty");
    eq(sdv::sha256_hex("abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq"),
       "248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1", "sha256 two blocks");
    eq(sdv::sha256_hex(std::string(1000000, 'a')), "cdc76e5c9914fb9281a1c7e284d73e67f1809a48a497200e046d39ccc7112cd0",
       "sha256 a million a");
}

void json_cases() {
    struct Case { const char* in; const char* out; const char* sorted; };
    const Case cases[] = {
        {"{\"b\":1,\"a\":[1,2.5,-0.0,1e16,1e-05,0.1,true,null]}", "{\"b\":1,\"a\":[1,2.5,-0.0,1e+16,1e-05,0.1,true,null]}",
         "{\"a\":[1,2.5,-0.0,1e+16,1e-05,0.1,true,null],\"b\":1}"},
        {" [\"\\u00e9\", \"\\ud83d\\ude00\", \"\\/\\b\\f\\n\\r\\t\", \"\\u007f\"] ",
         "[\"\\u00e9\",\"\\ud83d\\ude00\",\"/\\b\\f\\n\\r\\t\",\"\\u007f\"]", nullptr},
        {"[100.0,1e22,5e-324,1.7976931348623157e308,0.30000000000000004,123456789.125]",
         "[100.0,1e+22,5e-324,1.7976931348623157e+308,0.30000000000000004,123456789.125]", nullptr},
        {"{\"x\":-9223372036854775808,\"\\u00e9\":{},\"A\":[]}", "{\"x\":-9223372036854775808,\"\\u00e9\":{},\"A\":[]}",
         "{\"A\":[],\"x\":-9223372036854775808,\"\\u00e9\":{}}"},
    };
    for (const auto& c : cases) {
        sdv::json::Value v;
        std::string err;
        check(sdv::json::parse(c.in, v, err), std::string("json parse ") + c.in + ": " + err);
        eq(sdv::json::dump(v), c.out, std::string("json dump ") + c.in);
        if (c.sorted != nullptr) eq(sdv::json::dump(v, true), c.sorted, std::string("json sorted ") + c.in);
    }
    const char* refused[] = {"{\"a\":1,\"a\":2}", "NaN", "[1,]", "1 2", "", "\"\\ud800\"", "9223372036854775808", "1e400",
                             "\"\xff\"", "\"\x01\"", "{\"a\" 1}", "01", "[\"a\"", "tru"};
    for (const char* t : refused) {
        sdv::json::Value v;
        std::string err;
        check(!sdv::json::parse(t, v, err), std::string("json refuses ") + t);
    }
    sdv::json::Limits lim;
    lim.max_bytes = 4;
    sdv::json::Value v;
    std::string err;
    check(!sdv::json::parse("12345", v, err, lim) && err.find("too large") != std::string::npos, "json size bound");
    check(!sdv::json::parse(std::string(65, '[') + std::string(65, ']'), v, err) && err.find("too deep") != std::string::npos,
          "json depth bound");
    check(sdv::json::parse(std::string(64, '[') + std::string(64, ']'), v, err), "json depth 64 taken");
}

void text_cases() {
    using sdv::text::Str;
    Str s = sdv::text::decode_utf8_replace(std::string("a\xe2\x82\xff" "b\xf0\x9f\x98\x80\xc0", 10));
    check(s == Str{U'a', U'\uFFFD', U'\uFFFD', U'b', U'\U0001F600', U'\uFFFD'}, "utf-8 with replacement");
    check(sdv::text::split(sdv::text::from_ascii("  a\tb \x0b c\n")).size() == 3, "str.split()");
    check(sdv::text::splitlines(sdv::text::from_ascii("a\r\nb\rc\n\nd")).size() == 5, "str.splitlines()");
    eq(sdv::text::printable(Str{U'a', U'\x07', U'\u00e9', U'~'}), "a??~", "_printable");
}

void vhal_cases() {
    sdv::vhal::SerialKind k;
    std::string why;
    check(sdv::vhal::serial_kind("192.0.2.2:5555", k, why) && k == sdv::vhal::SerialKind::Network, "serial network");
    check(sdv::vhal::serial_kind("emulator-5554", k, why) && k == sdv::vhal::SerialKind::Local, "serial local");
    check(!sdv::vhal::serial_kind("256.1.1.1:5555", k, why) && why.find("256") == std::string::npos, "serial refused");
    std::vector<std::string> argv;
    check(sdv::vhal::server_argv("/usr/bin/docker", "sha256:" + std::string(64, 'a'), "0123456789abcdef", 1000, 1000, "/h", "",
                                 argv, why) && argv.size() == 35 && argv.back() == "server",
          "server_argv");
    check(!sdv::vhal::server_argv("/usr/bin/docker", "adb:latest", "0123456789abcdef", 1000, 1000, "/h", "", argv, why),
          "server_argv refuses a tag");
}

void run_cases() {
    sdv::run::Options o;
    o.argv = {"/bin/sh", "-c", "echo $0 \"$1\"; echo \"${HOME-unset}\"; printenv LANG PATH; exit 3", "x", "a b"};
    o.timeout_s = 30;
    sdv::run::Result r = sdv::run::run(o);
    check(r.how == sdv::run::Result::How::Exited && r.code == 3, "run exit 3");
    eq(r.out, "x a b\nunset\nC\n/usr/sbin:/usr/bin:/sbin:/bin\n", "run argv and the fixed environment");
    o.argv = {"sh"};
    check(sdv::run::run(o).how == sdv::run::Result::How::SpawnFailed, "run refuses a relative program");
    o.argv = {"/bin/sh", "-c", "sleep 5"};
    o.timeout_s = 0.2;
    check(sdv::run::run(o).how == sdv::run::Result::How::TimedOut, "run times out");
    struct sigaction unkept {}, old {};
    unkept.sa_flags = SA_NOCLDWAIT;
    sigaction(SIGCHLD, &unkept, &old);
    o.argv = {"/bin/true"};
    r = sdv::run::run(o);
    sigaction(SIGCHLD, &old, nullptr);
    check(r.how == sdv::run::Result::How::SpawnFailed && r.spawn_errno == ECHILD, "run refuses while no child's end is kept");
}

}  // namespace

int main(int argc, char** argv) {
    if (argc == 2 && std::strcmp(argv[1], "--sources") == 0) {
        std::printf("%s\n", SDVCPP_SOURCES);
        return 0;
    }
    sdv::clock::init();
    sha256_cases();
    json_cases();
    text_cases();
    vhal_cases();
    run_cases();
    std::int64_t t0 = sdv::clock::mono_ns();
    sdv::clock::sleep_ns(1000000);
    check(sdv::clock::mono_ns() - t0 >= 1000000, std::string("the ") + sdv::clock::kind() + " clock sleeps");
    if (failures != 0) {
        std::printf("sdvcpp_selftest: %d failed\n", failures);
        return 1;
    }
    std::printf("sdvcpp_selftest: ok\n");
    return 0;
}

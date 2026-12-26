// fz_ota.cpp -- the OTA texts: the Orin's readers of a statement, a payload list and a hand-over, and the Pi 5 verifier's
// readers of the first two (ota_verify.c). What the Orin's push takes, the verifier takes.
#include <vector>

#include "fz.hpp"
#include "otapi5.hpp"

extern "C" {
int fz_device_statement(const std::uint8_t* data, std::size_t len);
int fz_device_list(char* text, std::size_t len, char* run, std::size_t room);
}

extern "C" int LLVMFuzzerTestOneInput(const std::uint8_t* data, std::size_t size) {
    Bytes in(data, size);
    const unsigned how = in.num<std::uint8_t>() % 3;
    const std::string text = in.rest();
    std::vector<char> buf(text.begin(), text.end());                       // its own block: one byte past it is seen
    buf.push_back('\0');                                 // as the verifier's file reader adds
    std::string refused, out;
    if (how == 0) {
        sdv::json::Value st;
        const bool device = fz_device_statement(reinterpret_cast<const std::uint8_t*>(buf.data()), text.size()) != 0;
        if (otapi5::release_parse(text, "statement", st, refused) && otapi5::canonical(st, out, refused) && out == text &&
            otapi5::statement_form_ok(st))
            FZ_CHECK(device);
    } else if (how == 1) {
        otapi5::Payload p;
        char run[256];
        const bool device = fz_device_list(buf.data(), text.size(), run, sizeof run) != 0;
        if (otapi5::parse_list(text, p, refused)) FZ_CHECK(device && p.run == run);
    } else {
        std::string statement, signature;
        if (otapi5::parse_handover(text, statement, signature, refused)) FZ_CHECK(signature.size() == otapi5::SIG_BYTES);
    }
    return 0;
}

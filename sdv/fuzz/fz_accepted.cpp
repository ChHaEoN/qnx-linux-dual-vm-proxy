// fz_accepted.cpp -- the Pi 5 verifier past the signature (ota_accepted.c): the record of accepted releases, the pending mark and the
// slot's link as another program may have left them, and a whole slot whose signature is good, or is not. A slot whose signature is
// not good is never taken and never started; the record that is written fits its bound.
#include "fz.hpp"

extern "C" {
void fz_accepted_files(const char* root, const char* keys);
void fz_accepted_slot(const char* root, const char* keys, int good);
}

namespace {

std::string sized(Bytes& in) {
    const std::uint16_t n = in.num<std::uint16_t>();
    return in.part(n);
}

}  // namespace

extern "C" int LLVMFuzzerTestOneInput(const std::uint8_t* data, std::size_t size) {
    static const std::string root = folder("ota"), slot = folder("ota/a"), keys = folder("ota-keys");
    static const char* const left[] = {"accepted", "pending", "current", "previous", "trial", ".pending.tmp", ".current.tmp", ".previous.tmp",
                                       ".accepted.tmp", "a/statement.json", "a/statement.sig", "a/payload.lst", "a/run.sh"};
    static const bool made = [] {
        const std::string key("\x30\x2a\x30\x05\x06\x03\x2b\x65\x70\x03\x21\x00", 12);       // an ed25519 key's DER head
        for (const char* name : {"/test-ed25519.der", "/release-ed25519.der"}) write_file(keys + name, key + std::string(32, '\0'));
        return true;
    }();
    if (!made || size == 0) return 0;
    for (const char* name : left) ::unlink((root + "/" + name).c_str());
    Bytes in(data, size);
    const unsigned how = in.num<std::uint8_t>() % 3;
    if (how == 0) {
        write_file(root + "/accepted", sized(in));
        const std::string pending = sized(in), link = in.part(30).c_str();
        if (!pending.empty()) write_file(root + "/pending", pending);
        if (!link.empty()) FZ_CHECK(::symlink(link.c_str(), (root + "/current").c_str()) == 0);
        fz_accepted_files(root.c_str(), keys.c_str());
    } else {
        write_file(slot + "/statement.json", sized(in));
        write_file(slot + "/statement.sig", std::string(64, '\0'));
        write_file(slot + "/payload.lst", sized(in));
        write_file(slot + "/run.sh", sized(in));
        write_file(root + "/accepted", in.rest());
        fz_accepted_slot(root.c_str(), keys.c_str(), how == 1);
    }
    return 0;
}

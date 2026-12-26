// fz_misc.cpp -- small readers: the Pi 4's sign (QCH1) at the Display's egress, the file of the two addresses (cl_ends.h), the end of
// a token in the keeper, and, where sdv/safecore is in the tree (FZ_SAFECORE), its core behind the check of its frames. A sign and a frame of another length are none;
// an address fits its place; a takeover request sounds and ends in manual only, and engaged is never shown on an old message.
#include "fz.hpp"
#include "pi4.hpp"
#include "tokens.hpp"
extern "C" {
#include "cl_ends.h"
#ifdef FZ_SAFECORE
#include "sc_adapter.h"
#endif
}

#ifdef FZ_SAFECORE
namespace {

std::uint8_t g_shown, g_ask, g_sound;
std::uint8_t shown() { return g_shown; }
void show(std::uint8_t ask) { g_ask = ask; }
void sound(std::uint8_t on) { g_sound = on; }

void core(Bytes& in) {
    const sc_port port = {shown, show, sound};
    const std::uint8_t way = in.num<std::uint8_t>() & 1 ? SC_WAY_PLAIN : SC_WAY_FRAMES;
    sc_adapter a;
    std::uint32_t now = 0;
    sc_adapter_init(&a, way);
    g_shown = g_ask = g_sound = 0;
    for (int k = 0; k < 256 && in.left() > 0; ++k) {
        const std::uint8_t op = in.num<std::uint8_t>();
        if ((op & 3) == 0) {
            std::string f = in.part(op >> 4);
            if (op & 4) f.append(256, '\0');                                   // a length that eight bits do not hold
            const std::string own(f);                                          // its own block: a byte past it is seen
            const std::uint8_t said = sc_adapter_frame(&a, reinterpret_cast<const std::uint8_t*>(own.data()), own.size());
            FZ_CHECK(way == SC_WAY_PLAIN ? said == SC_ADAPTER_OFF : (said == SC_E2E_LENGTH) == (own.size() != SC_E2E_LEN));
        } else if ((op & 3) == 1) {
            const std::uint8_t engagement = in.num<std::uint8_t>();
            const std::uint8_t level = in.num<std::uint8_t>();
            (void)sc_adapter_plain(&a, engagement, level);
        } else {
            now += (op & 4) ? in.num<std::uint32_t>() : (op >> 3);
            g_shown = (op & 8) ? g_ask : in.num<std::uint8_t>();
            const std::uint8_t was = a.core.st;
            const sc_out out = sc_adapter_tick(&a, now, &port);
            FZ_CHECK(out.ask <= SC_SHOW_TAKEOVER && g_ask == out.ask && g_sound == out.sound);
            if (out.ask == SC_SHOW_TAKEOVER) FZ_CHECK(out.sound == 1);
            if (was == SC_SHOW_TAKEOVER) FZ_CHECK(out.ask == SC_SHOW_TAKEOVER || out.ask == SC_SHOW_MANUAL);
            if (out.ask == SC_SHOW_ENGAGED) FZ_CHECK(a.core.msg_age_ms <= SC_AGE_MAX_MS);
        }
    }
}

}  // namespace
#endif

extern "C" int LLVMFuzzerTestOneInput(const std::uint8_t* data, std::size_t size) {
    Bytes in(data, size);
    const unsigned how = in.num<std::uint8_t>() % 4;
    if (how == 0) {
        const std::string d = in.rest();
        const auto s = sdv::display::sign_of(reinterpret_cast<const unsigned char*>(d.data()), d.size());
        if (d.size() != sdv::display::SIGN_BYTES) FZ_CHECK(s == sdv::display::Sign::None);
    } else if (how == 1) {
        cl_ends e;
        if (cl_ends_read((file_of(in.rest()) + "/net/tcp").c_str(), &e) == 0)
            for (const char* host : {e.host, e.peer}) FZ_CHECK(::strnlen(host, CL_ENDS_BYTES) > 0 && ::strnlen(host, CL_ENDS_BYTES) < CL_ENDS_BYTES);
    } else if (how == 2) {
        static const std::string dir = folder("tokens"), one = folder("tokens/kuksa-can-provider");
        write_file(one + "/token", in.rest());
        const sdv::keeper::Tokens t(dir, "/nonexistent", "/nonexistent");
        (void)t.end();
        (void)t.stamp();
    } else {
#ifdef FZ_SAFECORE
        core(in);
#endif
    }
    return 0;
}

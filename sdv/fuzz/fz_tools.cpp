// fz_tools.cpp -- what the Orin's programs read back from other programs and from files: ip, docker and adb output, /proc's
// socket table, serials, CPU lists, mount tables, status files and scripts.
#include "appstatus_core.hpp"
#include "bridge.hpp"
#include "cockpitorin.hpp"
#include "fz.hpp"
#include "sdvcpp/text.hpp"
#include "sdvcpp/vhal.hpp"

using namespace sdv;

extern "C" int LLVMFuzzerTestOneInput(const std::uint8_t* data, std::size_t size) {
    Bytes in(data, size);
    const unsigned how = in.num<std::uint8_t>() % 9;
    const std::string text = in.rest();
    std::string a, b;
    int asked = 0;
    const vhal::Runner answers = [&](const std::vector<std::string>&, double) { return vhal::Answer{"", asked++ & 1, text}; };
    const vhal::Runner good = [&](const std::vector<std::string>&, double) { return vhal::Answer{"", 0, text}; };
    vhal::SerialKind kind{};
    std::optional<vhal::Server> server;
    switch (how) {
    case 0:
        vhal::serial_kind(text, kind, a);
        cockpitorin::cpu_list_fault(text);
        cockpitorin::plain_path(text);
        cockpitorin::no_address(text, text.substr(0, 9));
        break;
    case 1: vhal::route_device(good, "/sbin/ip", "192.0.2.2", "/sys/class/net", a, b); break;
    case 2:
        vhal::find_server(good, "docker", server, a);
        vhal::find_server(answers, "docker", server, a);
        break;
    case 3: vhal::listeners(file_of(text), 5555); break;
    case 4: appstatus::completion_code(text); break;
    case 5:
        try {
            appstatus::read_status(file_of(text) + "/net/tcp");
        } catch (const appstatus::Refused&) {
        }
        try {
            appstatus::read_link(file_of(text) + "/net/tcp");
        } catch (const appstatus::Refused&) {
        }
        break;
    case 6: bridgecpp::mount_points(file_of(text) + "/net/tcp"); break;
    case 7: {
        json::Value v;
        if (!json::parse(text, v, a)) break;
        bridgecpp::pyrepr(v);
        try {
            bridgecpp::parse_script(v);
        } catch (const bridgecpp::PyError&) {
        }
        break;
    }
    default: {
        text::utf8(text::strip(text::decode_utf8_replace(text)));
        text::printable(text::decode_utf8_replace(text));
        double x = 0;
        bridgecpp::py_float(text, x);
        appstatus::py_path(text);
        break;
    }
    }
    return 0;
}

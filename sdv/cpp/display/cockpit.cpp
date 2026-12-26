// cockpit.cpp -- whether the Pi 5 is alive, from the cockpit agent's report (sdv/cpp/display). See cockpit.hpp.
#include "cockpit.hpp"

#include <sys/stat.h>

#include "sdvcpp/fs.hpp"
#include "sdvcpp/json.hpp"

namespace sdv {
namespace display {

bool pi5_alive(const std::string& report, std::int64_t now_ns) {
    struct stat st {};                                   // before the read: a file put in its place between is judged by the older time
    if (::lstat(report.c_str(), &st) != 0) return false;
    const std::int64_t age_ns = now_ns - (static_cast<std::int64_t>(st.st_mtim.tv_sec) * 1000000000 + st.st_mtim.tv_nsec);
    if (age_ns < 0 || age_ns > static_cast<std::int64_t>(REPORT_MAX_AGE_S) * 1000000000) return false;
    std::string text, err;
    json::Value doc;
    if (fs::read_regular(report, REPORT_MAX_BYTES, text) != fs::ReadError::None || !json::parse(text, doc, err) || !doc.is_object()) return false;
    const json::Value* link = doc.get("cockpit_link");
    return link != nullptr && link->is_string() && link->s == "up";
}

}  // namespace display
}  // namespace sdv

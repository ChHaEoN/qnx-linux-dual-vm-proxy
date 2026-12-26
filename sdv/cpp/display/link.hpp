// link.hpp -- where the service may listen (sdv/cpp/display): loopback, and one address on the boards' switch.
//
// An address that is not loopback needs the laptops that may read named beside it. The interface is the one the kernel's
// route to each laptop leaves through, and it must be: on-link with no gateway and neither wireless nor standing on a
// wireless interface (vhal::route_device's checks), the one that holds the address, and without a default route in any
// table, since the switch has no uplink. The socket is then tied to it: SO_BINDTODEVICE, so a packet for the address that
// comes in on another interface is not taken (Linux would take it otherwise), SO_DONTROUTE and a TTL of 1, so no answer
// leaves the link. The checks are made once, at the start; the socket's own ties hold for as long as it lives.
#ifndef DISPLAY_LINK_HPP
#define DISPLAY_LINK_HPP

#include <string>
#include <vector>

#include <netinet/in.h>

namespace sdv {
namespace display {

// One IPv4 to listen on, server.py's check_bind: loopback, private, link-local or documentation. "" or why not.
std::string check_address(const std::string& text, in_addr* out);
bool is_loopback(in_addr a);

// The switch's interface for this address and these laptops, the Pi 4 among them when it is named. "" and *dev, or why not; no text holds an address.
std::string find_interface(const std::string& bind, const std::vector<std::string>& clients, std::string* dev);

// A listening socket; dev is empty for loopback. -1 with why.
int listen_on(in_addr addr, int port, const std::string& dev, std::string* why);

}  // namespace display
}  // namespace sdv

#endif

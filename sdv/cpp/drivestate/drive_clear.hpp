// drive_clear.hpp -- one call to the databroker that sdvcpp's client has not: a path is given no value (sdv/cpp/drivestate).
//
// It is PublishValue with a datapoint that holds none. The databroker takes that for every type and stamps it on receipt, so a
// reader finds the path without a value, as before anything was written. An older timestamp would not do: the databroker does
// not serve the one it is given.
#ifndef SDV_DRIVE_CLEAR_HPP
#define SDV_DRIVE_CLEAR_HPP

#include <string>

#include "sdvcpp/kuksa.hpp"

namespace sdv {
namespace drive {

// The target, the token and the status are the client's (kuksa.hpp).
kuksa::Status clear_value(const std::string& target, const std::string& path, double timeout_s);

}  // namespace drive
}  // namespace sdv

#endif

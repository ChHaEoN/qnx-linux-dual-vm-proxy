// otapi5.hpp -- sdv-ota-pi5, the Orin's push of the Pi 5's payload over adb, in C++ (sdv/cpp/otapi5; the cpp-rewrite
// plan's CPP-C). sdv/ota/ota_pi5.py is the reference, never deployed; this is its port, linked on sdvcpp.
//
// The checks the push runs on the Orin before any adb call, each a port of the Python's with its refusal texts:
//   - the release statement (release.py's parse and verify for a test statement under the pinned test key): its size,
//     the signature's length, the key an Ed25519 key whose 44-byte SubjectPublicKeyInfo hashes to the pin, the signature
//     over the bytes as they came (OpenSSL 3's libcrypto, EVP Ed25519, linked statically: no openssl CLI; the key file
//     read as PEM, else as DER, as `openssl pkey -pubin` reads either; no OpenSSL configuration file is ever loaded:
//     init_crypto), the parse (no duplicate key), the canonical encoding, the statement's form, and not_after still
//     ahead. The form is checked by hand, rule for rule as release.schema.json decides, not by a JSON Schema validator:
//     a statement outside it is refused with the fixed text FORM_REFUSED, where release.py names the schema's failing
//     paths (D-C3). The reader is sdvcpp's strict one: a statement json.loads takes and it refuses (NaN, Infinity,
//     -Infinity, an int outside int64, a lone surrogate escape, nesting over 64, a duplicate key in an object never
//     closed) is refused as "is not JSON" (or "holds a duplicate key") at the first parse, where release.py refuses it
//     later or otherwise, and pi5-status.json's image_id is then null. These two classes are the documented exceptions
//     to byte for byte (README): compared by exit code and refusal step only. None of them verifies, so the hook's path,
//     whose statement ota-lite verified, never meets them;
//   - the payload directory (pi5_payload.py's load): payload.lst in its format, every listed file a regular file within
//     its bound and of its sha256, no file the list does not name; the bytes checked are the bytes sent;
//   - the serial file (ota_pi5.read_serial_file) and the hand-over frame ota-lite writes on stdin (plan 6.3):
//     "sdv-ota-pi5-handover/1 <len S> <len G> <sha256 of S>\n", then S (at most HANDOVER_S_MAX bytes), then G (exactly
//     SIG_BYTES), then EOF.
// "Inside the repo" is ota_manifest.inside(path, root) with the root handed in (--repo: ota-lite passes its own
// ota_manifest.REPO), both resolved as os.path.realpath(strict=False) resolves them: each `..` applied to the prefix
// already resolved, links followed as they come, the rest kept as written past a part that does not exist.
// Every refusal names the rule, never a serial, an address or a fingerprint.
#ifndef SDV_OTAPI5_HPP
#define SDV_OTAPI5_HPP

#include <cstddef>
#include <cstdint>
#include <map>
#include <string>
#include <utility>
#include <vector>

#include "sdvcpp/json.hpp"

namespace otapi5 {

// --- release.py --------------------------------------------------------------------------------------------------------
constexpr std::size_t STATEMENT_MAX = 4096;            // release.MAX_BYTES
constexpr std::size_t SIG_BYTES = 64;                  // release.SIG_BYTES
constexpr std::size_t KEY_FILE_MAX = 65536;            // the public key's PEM file (openssl reads any size: a bound here)
extern const char* const FORM_REFUSED;                 // the fixed text of a statement outside the form

// release.parse: one JSON object, UTF-8, no duplicate key, at most STATEMENT_MAX bytes; false with ReleaseRefused's text
bool release_parse(const std::string& data, const std::string& what, sdv::json::Value& out, std::string& refused);
// release.canonical's bytes of a parsed value; false (with its text) when it holds a float
bool canonical(const sdv::json::Value& v, std::string& out, std::string& refused);
// release.parse_time: YYYY-MM-DDTHH:MM:SSZ, a real UTC date and time, as seconds since the epoch
bool parse_time(const std::string& text, std::int64_t& epoch_s);
// release.schema.json's decision on a statement, then not_after a real date and time
bool statement_form_ok(const sdv::json::Value& st);
// release.verify(data, sig, pub, now, pin, allow_test=True): the statement, or false with the first refusal's text.
// pin is the pin in key_pin's form, "sha256:<64 hex>" (the manifest's; push-verified's --test-key-pin is the hex, prefixed here).
bool verify(const std::string& data, const std::string& sig, const std::string& pub_path, const std::string& pin,
            std::int64_t now_ns, sdv::json::Value& st, std::string& refused);
bool image_id_ok(const sdv::json::Value* v);           // ota_lite.image_id_ok

// --- pi5_payload.py ----------------------------------------------------------------------------------------------------
constexpr std::size_t PAYLOAD_MAX_FILES = 16;
constexpr std::size_t PAYLOAD_MAX_ROWS = 32;
constexpr std::size_t PAYLOAD_MAX_FILE_BYTES = 1u << 20;
constexpr std::size_t PAYLOAD_MAX_LIST_BYTES = 64u << 10;
extern const char* const LIST_NAME;                    // "payload.lst"

struct Payload {
    std::string digest;                                // "sha256:" and the hex of payload.lst's bytes
    std::string fingerprint;
    std::vector<std::string> vhal;
    std::vector<std::pair<std::string, std::string>> files;   // (sha256 hex, name), in the list's order
    std::string run;
    std::map<std::string, std::string> bodies;         // the bytes checked, by name (payload.lst's under its own)
};
bool parse_list(const std::string& data, Payload& p, std::string& refused);
// pi5_payload.load: false with PayloadRefused's text; an OSError the Python raises (a directory that cannot be listed)
// is thrown as OsError
bool load_payload(const std::string& dir, Payload& p, std::string& refused);

// --- the hand-over (plan 6.3) ------------------------------------------------------------------------------------------
constexpr std::size_t HANDOVER_S_MAX = 65536;
constexpr std::size_t HANDOVER_HEAD_MAX = 128;         // the header line, its LF included
extern const char* const HANDOVER_FORMAT;              // "sdv-ota-pi5-handover/1"
// The frame from fd (read to its EOF); false with the refusal's text (a fixed text, naming no byte of the frame).
bool read_handover(int fd, std::string& statement, std::string& signature, std::string& refused);
bool parse_handover(const std::string& frame, std::string& statement, std::string& signature, std::string& refused);

// An exact read of a regular file, opened O_NOFOLLOW | O_NONBLOCK; false with "<what> cannot be opened as a regular file
// (<strerror>)", "<what> is not a regular file" or "<what> is over N bytes"; a read that fails throws OsError
bool read_bounded(const std::string& path, std::size_t limit, const std::string& what, std::string& out, std::string& refused);

// --- what an OSError is in the Python ----------------------------------------------------------------------------------
struct OsError {
    std::string kind;                                  // the OSError subclass Python raises for the errno
};
std::string errno_kind(int e);                         // FileNotFoundError, PermissionError, IsADirectoryError, ... OSError
std::string strerror_text(int e);                      // os.strerror(e)

// --- paths -------------------------------------------------------------------------------------------------------------
std::string resolve(const std::string& path);          // Path(path).resolve() (not strict)
bool inside_repo(const std::string& path, const std::string& repo);   // ota_manifest.inside(path, repo)
std::string expand(const std::string& path, const std::string& home);   // ota_lite.expand

void init_crypto();                                    // libcrypto initialised with no configuration file read

}  // namespace otapi5

#endif

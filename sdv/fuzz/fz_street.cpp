// fz_street.cpp -- the street scene's program from the network to its draw calls: whole QCQ1 datagrams with at most one rule
// broken, whole map packs of any shape, the geometry made of them and every frame drawn. GL is this file's own: it draws
// nothing, reads each byte a call names and holds each draw to the buffers it reads (gl/GLES3/gl3.h).
//
// The input is a u8 of choices and a pack, then steps: a u16 of milliseconds and a datagram, a frame, or the program's own
// socket. A good datagram is accepted unless its seq is not new; one broken rule gives that rule's drop; the scene is fresh
// by the pose's age alone; every frame inside the size bounds is drawn, and no shape is dropped for want of room.
#include <cmath>
#include <map>
#include <vector>

#include "scene_app.cpp"                                         // its reader, its arguments and its socket are local to it
#include "scene_geom.hpp"

#include "fz.hpp"

namespace {

// --- GL ---------------------------------------------------------------------------------------------------------------------

struct Attribute {
    bool on = false;
    GLuint buffer = 0, divisor = 0;
    std::size_t bytes = 0, stride = 0, offset = 0;
};
struct Array {
    GLuint elements = 0;
    std::map<GLuint, Attribute> at;
};
struct Gl {
    std::map<GLuint, std::vector<unsigned char>> buffers;
    std::map<GLuint, Array> arrays;
    GLuint next = 1, array = 0, vertices = 0, uniform = 0;
    unsigned char sum = 0;
    GLuint& bound(GLenum t) { return t == GL_ARRAY_BUFFER ? vertices : t == GL_ELEMENT_ARRAY_BUFFER ? arrays[array].elements : uniform; }
    void read(const void* p, std::size_t n) {                    // each byte, so that AddressSanitizer sees one too many
        for (std::size_t i = 0; i < n; ++i) sum = static_cast<unsigned char>(sum + static_cast<const unsigned char*>(p)[i]);
    }
    // Every enabled attribute has its bytes for `vertex` vertices and `instance` instances.
    void draw(std::size_t vertex, std::size_t instance) {
        for (const auto& kv : arrays[array].at) {
            const Attribute& a = kv.second;
            const std::size_t n = a.divisor ? instance : vertex;
            if (a.on && n != 0) FZ_CHECK(buffers.count(a.buffer) == 1 && a.offset + (n - 1) * a.stride + a.bytes <= buffers[a.buffer].size());
        }
    }
};
Gl g_gl;

void names(GLsizei n, GLuint* out) {
    for (GLsizei i = 0; i < n; ++i) out[i] = g_gl.next++;
}

template <typename T>
std::size_t past_last(const unsigned char* p, std::size_t n) {
    T most = 0;
    for (std::size_t i = 0; i < n; ++i) {
        T v;
        std::memcpy(&v, p + i * sizeof v, sizeof v);
        most = std::max(most, v);
    }
    return n == 0 ? 0 : std::size_t{most} + 1;
}

}  // namespace

extern "C" {
GLenum glGetError(void) { return GL_NO_ERROR; }
void glGenBuffers(GLsizei n, GLuint* out) {
    names(n, out);
    for (GLsizei i = 0; i < n; ++i) g_gl.buffers[out[i]];
}
void glDeleteBuffers(GLsizei n, const GLuint* of) {
    for (GLsizei i = 0; i < n; ++i) g_gl.buffers.erase(of[i]);
}
void glBindBuffer(GLenum target, GLuint b) {
    FZ_CHECK(b == 0 || g_gl.buffers.count(b) == 1);
    g_gl.bound(target) = b;
}
void glBindBufferBase(GLenum target, GLuint, GLuint b) { glBindBuffer(target, b); }
void glBufferData(GLenum target, GLsizeiptr n, const void* data, GLenum) {
    FZ_CHECK(n >= 0 && g_gl.bound(target) != 0);
    std::vector<unsigned char>& b = g_gl.buffers[g_gl.bound(target)];
    b.assign(static_cast<std::size_t>(n), 0);
    if (data != nullptr && n != 0) std::memcpy(b.data(), data, b.size());
}
void glBufferSubData(GLenum target, GLintptr at, GLsizeiptr n, const void* data) {
    std::vector<unsigned char>& b = g_gl.buffers[g_gl.bound(target)];
    FZ_CHECK(at >= 0 && n >= 0 && static_cast<std::size_t>(at) + static_cast<std::size_t>(n) <= b.size());
    std::memcpy(b.data() + at, data, static_cast<std::size_t>(n));
}
void glGenVertexArrays(GLsizei n, GLuint* out) { names(n, out); }
void glDeleteVertexArrays(GLsizei n, const GLuint* of) {
    for (GLsizei i = 0; i < n; ++i) g_gl.arrays.erase(of[i]);
}
void glBindVertexArray(GLuint a) { g_gl.array = a; }
void glEnableVertexAttribArray(GLuint i) { g_gl.arrays[g_gl.array].at[i].on = true; }
void glVertexAttribPointer(GLuint i, GLint n, GLenum type, GLboolean, GLsizei stride, const void* offset) {
    Attribute& a = g_gl.arrays[g_gl.array].at[i];
    a.buffer = g_gl.vertices;
    a.bytes = static_cast<std::size_t>(n) * (type == GL_FLOAT ? 4 : 1);
    a.stride = static_cast<std::size_t>(stride);
    a.offset = reinterpret_cast<std::size_t>(offset);
}
void glVertexAttribDivisor(GLuint i, GLuint d) { g_gl.arrays[g_gl.array].at[i].divisor = d; }
void glDrawArrays(GLenum, GLint first, GLsizei n) {
    FZ_CHECK(first >= 0 && n >= 0);
    g_gl.draw(static_cast<std::size_t>(first) + static_cast<std::size_t>(n), 1);
}
void glDrawElementsInstanced(GLenum, GLsizei n, GLenum type, const void* offset, GLsizei instances) {
    const std::size_t at = reinterpret_cast<std::size_t>(offset), each = type == GL_UNSIGNED_SHORT ? 2 : 4, count = static_cast<std::size_t>(n);
    const std::vector<unsigned char>& b = g_gl.buffers[g_gl.arrays[g_gl.array].elements];
    FZ_CHECK(n >= 0 && n % 3 == 0 && instances >= 0 && at % each == 0 && at + count * each <= b.size());
    g_gl.draw(each == 2 ? past_last<std::uint16_t>(b.data() + at, count) : past_last<std::uint32_t>(b.data() + at, count),
              static_cast<std::size_t>(instances));
}
void glDrawElements(GLenum mode, GLsizei n, GLenum type, const void* offset) { glDrawElementsInstanced(mode, n, type, offset, 1); }
void glTexImage2D(GLenum, GLint, GLint, GLsizei w, GLsizei h, GLint, GLenum form, GLenum, const void* data) {
    FZ_CHECK(w > 0 && h > 0 && w <= 4096 && h <= 4096);
    g_gl.read(data, static_cast<std::size_t>(w) * static_cast<std::size_t>(h) * (form == GL_RED ? 1 : 4));
}
void glTexSubImage2D(GLenum t, GLint level, GLint, GLint, GLsizei w, GLsizei h, GLenum form, GLenum type, const void* data) {
    glTexImage2D(t, level, 0, w, h, 0, form, type, data);
}
void glUniform3fv(GLint, GLsizei n, const GLfloat* v) { g_gl.read(v, static_cast<std::size_t>(n) * 12); }
void glUniform4fv(GLint, GLsizei n, const GLfloat* v) { g_gl.read(v, static_cast<std::size_t>(n) * 16); }
void glGetIntegerv(GLenum what, GLint* out) { std::memset(out, 0, sizeof *out * (what == GL_VIEWPORT ? 4 : 1)); }
void glGetShaderiv(GLuint, GLenum, GLint* out) { *out = GL_TRUE; }
void glGetProgramiv(GLuint, GLenum, GLint* out) { *out = GL_TRUE; }
void glGenTextures(GLsizei n, GLuint* out) { names(n, out); }
void glGenFramebuffers(GLsizei n, GLuint* out) { names(n, out); }
GLenum glCheckFramebufferStatus(GLenum) { return GL_FRAMEBUFFER_COMPLETE; }
const GLubyte* glGetString(GLenum) { return reinterpret_cast<const GLubyte*>("none"); }
GLuint glCreateProgram(void) { return g_gl.next++; }
GLuint glCreateShader(GLenum) { return g_gl.next++; }
GLuint glGetUniformBlockIndex(GLuint, const GLchar*) { return 0; }
GLint glGetUniformLocation(GLuint, const GLchar*) { return 0; }
}

namespace {

using namespace sdv::scene;

template <typename T>
void put(std::string& d, std::size_t at, T v) { std::memcpy(&d[at], &v, sizeof v); }     // the hosts it runs on are little-endian
template <typename T>
void add(std::string& d, T v) { d.append(reinterpret_cast<const char*>(&v), sizeof v); }

// --- the pack ----------------------------------------------------------------------------------------------------------------

std::uint32_t fnv1a(const std::string& s, std::size_t from) {
    std::uint32_t h = 2166136261u;
    for (std::size_t i = from; i < s.size(); ++i) h = (h ^ static_cast<unsigned char>(s[i])) * 16777619u;
    return h;
}

// A pack cl_map_open takes: every list inside its part. Lists may share points; a place is near the last one, or anywhere.
std::string pack(Bytes& in, std::uint32_t id) {
    const unsigned n_lines = in.num<std::uint8_t>() % 12, n_buildings = in.num<std::uint8_t>() % 8, n_lanes = in.num<std::uint8_t>() % 8;
    const unsigned n_points = 3 + in.num<std::uint8_t>() % 120, n_succ = n_lanes ? in.num<std::uint8_t>() % 6 : 0;
    const std::string text = "(c) a made-up map, Musterstra\xC3\x9F" "e" + in.part(in.num<std::uint8_t>() % 40);
    std::string d(CL_MAP_HEAD_BYTES, '\0');
    auto list = [&](unsigned least) {
        const unsigned first = in.num<std::uint8_t>() % (n_points - least + 1);
        add<std::uint32_t>(d, first);
        add(d, static_cast<std::uint16_t>(least + in.num<std::uint8_t>() % (n_points - first - least + 1)));
    };
    for (unsigned i = 0; i < n_lines; ++i) {
        list(2);
        add(d, static_cast<std::uint8_t>(1 + in.num<std::uint8_t>() % 5));
        add(d, std::uint8_t{0});
    }
    for (unsigned i = 0; i < n_buildings; ++i) {
        list(3);
        add(d, in.num<std::uint16_t>());
    }
    for (unsigned i = 0; i < n_lanes; ++i) {
        add<std::uint32_t>(d, 10 + i);
        list(2);
        add(d, static_cast<std::uint8_t>(in.num<std::uint8_t>() % 4));
        add(d, static_cast<std::uint8_t>(in.num<std::uint8_t>() % (CL_MAP_LIMIT_MAX + 1)));
        add(d, in.num<std::uint32_t>());
        const std::uint32_t off = in.num<std::uint8_t>() % static_cast<std::uint32_t>(text.size() + 1);
        add(d, off);
        add<std::uint32_t>(d, in.num<std::uint8_t>() % static_cast<std::uint32_t>(std::min<std::size_t>(text.size() - off, 255) + 1));
        const std::uint32_t first = in.num<std::uint8_t>() % (n_succ + 1);
        add(d, first);
        add<std::uint32_t>(d, in.num<std::uint8_t>() % (n_succ - first + 1));
    }
    for (unsigned i = 0; i < n_succ; ++i) add<std::uint32_t>(d, in.num<std::uint8_t>() % n_lanes);
    const unsigned how = in.num<std::uint8_t>();
    std::int32_t x = 0, y = 0;
    for (unsigned i = 0; i < n_points; ++i) {
        if (how < 245) {                                         // a town of any size but the last kinds': a wide one takes long
            x += in.num<std::int8_t>() * (1 + static_cast<std::int32_t>(how % 8));
            y += in.num<std::int8_t>() * (1 + static_cast<std::int32_t>(how % 8));
        } else {
            x = in.num<std::int32_t>();
            y = in.num<std::int32_t>();
        }
        add(d, x);
        add(d, y);
    }
    d += text;
    d.replace(0, 4, CL_MAP_MAGIC);
    d[4] = CL_MAP_VERSION;
    const std::uint32_t head[] = {id, static_cast<std::uint32_t>(d.size()), 0, n_lines, n_points, n_lanes, n_succ, n_buildings,
                                  static_cast<std::uint32_t>(text.size()), 1 + in.num<std::uint8_t>() % static_cast<std::uint32_t>(text.size())};
    for (std::size_t i = 0; i < 10; ++i) put(d, 8 + 4 * i, head[i]);
    put(d, 16, fnv1a(d, CL_MAP_HEAD_BYTES));
    return d;
}

void layer(const Layer& l, std::uint32_t vertices) {
    std::uint64_t sum = 0;
    for (std::uint32_t i = 0; i < l.n_index; ++i) FZ_CHECK(l.index[i] < vertices);
    for (int i = 0; i < l.n_tile; ++i) {
        FZ_CHECK(std::uint64_t{l.tile[i].first} + l.tile[i].count <= l.n_index && l.tile[i].count % 3 == 0);
        FZ_CHECK(l.tile[i].count == 0 || (l.tile[i].x0 <= l.tile[i].x1 && l.tile[i].y0 <= l.tile[i].y1));
        sum += l.tile[i].count;
    }
    FZ_CHECK(sum == l.n_index);                                  // every triangle in one tile, so that a frame can reach it
}

void geometry(const cl_map& map) {
    Geometry g;
    const GeomResult r = build_geometry(map, &g);
    FZ_CHECK(r != GeomResult::NoMemory);
    if (r != GeomResult::Ok) return;
    layer(g.lines, g.n_line_v);
    layer(g.buildings, g.n_building_v);
    FZ_CHECK(g.field_w >= kFieldMin && g.field_w <= kFieldMax && g.field_h >= kFieldMin && g.field_h <= kFieldMax && g.texel_m > 0);
    for (std::uint32_t i = 0; i < g.n_line_v; ++i) {
        const LineVertex& v = g.line_v[i];
        FZ_CHECK(std::isfinite(v.x) && std::isfinite(v.y) && std::isfinite(v.nx) && std::isfinite(v.ny) && std::isfinite(v.s));
    }
    for (std::uint32_t i = 0; i < g.n_building_v; ++i) {
        const BuildingVertex& v = g.building_v[i];
        FZ_CHECK(std::isfinite(v.x) && std::isfinite(v.y) && std::isfinite(v.z) && std::isfinite(v.from) && std::isfinite(v.to) && v.height > 0);
    }
}

// --- the datagram --------------------------------------------------------------------------------------------------------------

std::int16_t around(Bytes& in, unsigned how) { return how & 1 ? in.num<std::int16_t>() : static_cast<std::int16_t>(in.num<std::int8_t>() * 40); }

// A datagram the receiver takes, then one rule broken or none; the rule, 0 for none, goes to *drop.
std::string datagram(Bytes& in, std::uint64_t seq, std::uint32_t map_id, int* drop) {
    std::string d(CL_QM_HEAD_BYTES, '\0');
    unsigned f = in.num<std::uint16_t>() & 0x3FFu;
    if (!(f & CL_QM_F_MAP)) f &= ~static_cast<unsigned>(CL_QM_F_ROUTE);
    if (!(f & CL_QM_F_ROUTE)) f &= ~static_cast<unsigned>(CL_QM_F_TURN | CL_QM_F_REMAIN);
    if (!(f & CL_QM_F_REMAIN)) f &= ~static_cast<unsigned>(CL_QM_F_ARRIVAL);
    if (!(f & CL_QM_F_TURN)) f &= ~static_cast<unsigned>(CL_QM_F_STREET);
    if ((f & (CL_QM_F_MAP | CL_QM_F_POSE)) != (CL_QM_F_MAP | CL_QM_F_POSE)) f &= ~static_cast<unsigned>(CL_QM_F_LIMIT);
    d.replace(0, 4, CL_QM_MAGIC);
    d[4] = CL_QM_VERSION;
    put(d, 6, static_cast<std::uint16_t>(f));
    put(d, 8, seq);
    put(d, 16, std::uint64_t{1} << 40);
    const unsigned how = in.num<std::uint8_t>();
    if (f & CL_QM_F_MAP) put(d, 24, how & 8 ? map_id : map_id + 1);
    if (f & CL_QM_F_ROUTE) put(d, 28, std::uint32_t{7});
    if (f & CL_QM_F_POSE) {
        const bool far = how >> 4 == 15;
        put(d, 32, far ? in.num<std::int32_t>() % (CL_QM_XY_ABS_MAX + 1) : std::int32_t{in.num<std::int16_t>()});
        put(d, 36, far ? in.num<std::int32_t>() % (CL_QM_XY_ABS_MAX + 1) : std::int32_t{in.num<std::int16_t>()});
        put(d, 40, static_cast<std::uint16_t>(in.num<std::uint16_t>() % (CL_QM_HEADING_MAX + 1)));
        put(d, 42, in.num<std::int16_t>());
        put(d, 44, in.num<std::int16_t>());
        put(d, 46, how & 2 ? in.num<std::uint16_t>() : std::uint16_t{in.num<std::uint8_t>()});
    }
    if (f & CL_QM_F_TURN) {
        put(d, 48, how & 4 ? in.num<std::uint32_t>() : std::uint32_t{in.num<std::uint16_t>()});
        d[64] = static_cast<char>(1 + in.num<std::uint8_t>() % 4);
    }
    if (f & CL_QM_F_REMAIN) {
        put(d, 52, in.num<std::uint32_t>());
        put(d, 56, in.num<std::uint32_t>());
        put(d, 62, in.num<std::uint16_t>());
    }
    if (f & CL_QM_F_ARRIVAL) put(d, 60, static_cast<std::uint16_t>(in.num<std::uint16_t>() % (CL_QM_ARRIVAL_MAX + 1)));
    if (f & CL_QM_F_LIMIT) d[65] = static_cast<char>(1 + in.num<std::uint8_t>() % CL_QM_LIMIT_MAX);
    if (f & CL_QM_F_STREET) {
        static const char* const letters[] = {"a", "W", "1", " ", "-", "\xC3\x9F", "\xC3\xBC", "\xE4\xB8\xAD", "\xF0\x9F\x9A\x97"};
        std::string s;
        for (int n = 1 + in.num<std::uint8_t>() % 40; n > 0; --n) {
            const std::string c = letters[in.num<std::uint8_t>() % 9];
            if (s.size() + c.size() > CL_QM_STREET_MAX) break;
            s += c;
        }
        d[66] = static_cast<char>(s.size());
        d.replace(68, s.size(), s);
    }
    std::size_t objects = 0, sections = 0;
    unsigned n_objects = 0;
    if (f & CL_QM_F_POSE) {
        const unsigned which = in.num<std::uint8_t>();
        auto section = [&](unsigned type, unsigned count, std::size_t bytes) {
            sections = sections ? sections : d.size();
            ++d[5];
            add(d, static_cast<std::uint8_t>(type));
            add(d, static_cast<std::uint8_t>(count));
            add(d, static_cast<std::uint16_t>(bytes));
            add(d, which & 8 ? in.num<std::uint16_t>() : std::uint16_t{in.num<std::uint8_t>()});
            add(d, std::uint16_t{0});
        };
        if (which & 1) {
            const unsigned n = CL_QM_PATH_MIN + in.num<std::uint8_t>() % (CL_QM_PATH_MAX - CL_QM_PATH_MIN + 1);
            section(CL_QM_SEC_PATH, n, 4u * n);
            for (unsigned i = 0; i < 2 * n; ++i) add(d, around(in, which >> 4));
        }
        if (which & 2) {
            n_objects = in.num<std::uint8_t>() % (CL_QM_OBJ_MAX + 1);
            section(CL_QM_SEC_OBJECTS, n_objects, std::size_t{CL_QM_OBJ_BYTES} * n_objects);
            objects = d.size();
            for (unsigned i = 0; i < n_objects; ++i) {
                add<std::uint16_t>(d, in.num<std::uint8_t>() % 7);
                add(d, around(in, which >> 5));
                add(d, around(in, which >> 5));
                add(d, static_cast<std::uint16_t>(in.num<std::uint16_t>() % (CL_QM_HEADING_MAX + 1)));
                for (int k = 0; k < 3; ++k) add(d, static_cast<std::uint8_t>(1 + in.num<std::uint8_t>() % 255));
                add(d, std::uint8_t{0});
            }
        }
        if (which & 4) {
            const unsigned n = in.num<std::uint8_t>() % 16;
            section(3 + n, n, 4u * n);
            d.append(4u * n, 'x');
        }
    }

    const int rule = in.num<std::uint8_t>() % 48;
    const unsigned with = in.num<std::uint8_t>();
    const char bad = static_cast<char>(with == 0 ? 1 : with);
    *drop = rule;
    switch (rule) {
    case CL_QM_DROP_LENGTH: d.resize(with & 1 ? with / 2 : CL_QM_MAX_BYTES + 1 + with, '\0'); break;
    case CL_QM_DROP_MAGIC: d[with % 4] = static_cast<char>(d[with % 4] ^ bad); break;
    case CL_QM_DROP_VERSION: d[4] = static_cast<char>(d[4] ^ bad); break;
    case CL_QM_DROP_FLAGS: d[7] = static_cast<char>(d[7] | 4 << with % 6); break;
    case CL_QM_DROP_RESERVED: d[with % 21 == 0 ? 67 : 107 + with % 21] = bad; break;
    case CL_QM_DROP_ABSENT:
        if (!(f & CL_QM_F_MAP)) d[24] = bad;
        else if (!(f & CL_QM_F_TURN)) d[64] = bad;
        else if (!(f & CL_QM_F_LIMIT)) d[65] = bad;
        else *drop = 0;
        break;
    case CL_QM_DROP_DEPEND:
        if (f & CL_QM_F_MAP) *drop = 0;
        else d[6] = static_cast<char>(d[6] | CL_QM_F_ROUTE);
        break;
    case CL_QM_DROP_RANGE:
        if (f & CL_QM_F_POSE) put(d, 40, static_cast<std::uint16_t>(CL_QM_HEADING_MAX + 1 + with));
        else if (f & CL_QM_F_MAP) put(d, 24, std::uint32_t{0});
        else *drop = 0;
        break;
    case CL_QM_DROP_STREET:
        if (f & CL_QM_F_STREET) d[68] = static_cast<char>(with & 1 ? 0xFF : 0x07);
        else *drop = 0;
        break;
    case CL_QM_DROP_SEQ_ZERO: put(d, 8, std::uint64_t{0}); break;
    case CL_QM_DROP_SECTIONS:
        if (f & CL_QM_F_POSE) d[5] = static_cast<char>(CL_QM_MAX_SECTIONS + 1 + with % 200);
        else *drop = 0;
        break;
    case CL_QM_DROP_BOUNDS:
        if (sections) put(d, sections + 2, static_cast<std::uint16_t>(with & 1 ? 0xFFFC : 0xFFFF));
        else *drop = 0;
        break;
    case CL_QM_DROP_ORDER_TYPES:
        if (sections) d[sections] = 0;
        else *drop = 0;
        break;
    case CL_QM_DROP_SEC_RESERVED:
        if (sections) d[sections + 6 + with % 2] = bad;
        else *drop = 0;
        break;
    case CL_QM_DROP_SEC_COUNT:
        if (objects) d[objects - 7] = static_cast<char>(n_objects + 1 + with % 200);
        else *drop = 0;
        break;
    case CL_QM_DROP_OBJECT:
        if (n_objects) d[objects + CL_QM_OBJ_BYTES * (with % n_objects) + (with & 1 ? 1 : 9)] = static_cast<char>(with & 1);
        else *drop = 0;
        break;
    case CL_QM_DROP_TRAILING: d.append(1 + with % 40, '\0'); break;
    default: *drop = 0;
    }
    return d;
}

// --- the program's own readers -----------------------------------------------------------------------------------------------------

int udp(const char* host, std::uint16_t* port) {
    sockaddr_in at = {};
    socklen_t n = sizeof at;
    const int fd = socket(AF_INET, SOCK_DGRAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
    at.sin_family = AF_INET;
    at.sin_addr.s_addr = inet_addr(host);
    FZ_CHECK(fd >= 0 && bind(fd, reinterpret_cast<sockaddr*>(&at), sizeof at) == 0 && getsockname(fd, reinterpret_cast<sockaddr*>(&at), &n) == 0);
    *port = ntohs(at.sin_port);
    return fd;
}

// Datagrams through the socket, the peer's and another's: the other's are counted and never reach the step, or
// with no peer named are a second sender's, dropped while the one that is followed sends.
void sockets(Bytes& in) {
    static std::uint16_t port = 0, good_port = 0, other_port = 0;
    static const int to = udp("127.0.0.1", &port), good = udp("127.0.0.2", &good_port), other = udp("127.0.0.3", &other_port);
    sockaddr_in at = {};
    at.sin_family = AF_INET;
    at.sin_addr.s_addr = inet_addr("127.0.0.1");
    at.sin_port = htons(port);
    Feed feed;
    std::uint64_t start = 0, sent = 0, foreign = 0, accepted = 0;
    cl_qm_init(&feed.qm);
    feed.fd = to;
    feed.peer = in.num<std::uint8_t>() % 4 ? inet_addr("127.0.0.2") : 0;
    const auto from = [](const char* host, std::uint16_t p) { return static_cast<std::uint64_t>(ntohl(inet_addr(host))) << 16 | p; };
    feed.qm.run.have = 1;                                                       // the good one is followed: it was heard at 0
    feed.qm.run.from = from("127.0.0.2", good_port);
    feed.qm.run.first.mono_ns = feed.qm.run.last.mono_ns = std::uint64_t{1} << 40;
    cl_run run = feed.qm.run;
    for (int n = in.num<std::uint8_t>() % 40; n > 0; --n) {
        int drop = 0;
        const bool stray = in.num<std::uint8_t>() % 4 == 0;
        const std::string d = datagram(in, sent + 1, 5, &drop);
        FZ_CHECK(sendto(stray ? other : good, d.data(), d.size(), 0, reinterpret_cast<sockaddr*>(&at), sizeof at) == static_cast<ssize_t>(d.size()));
        ++sent;
        if (stray && feed.peer != 0) ++foreign;
        else if (drop == 0) {
            const int r = cl_run_take(&run, 0, stray ? from("127.0.0.3", other_port) : from("127.0.0.2", good_port), sent, std::uint64_t{1} << 40);
            FZ_CHECK(r == CL_ORDER_DROP || (r == CL_ORDER_NEXT && !stray));
            accepted += r == CL_ORDER_NEXT;
        }
    }
    FZ_CHECK(now_ms(&start));
    FZ_CHECK(feed.take(start));
    std::uint64_t dropped = 0;
    for (const auto k : feed.qm.drops) dropped += k;
    FZ_CHECK(feed.foreign == foreign && feed.qm.accepted == accepted && accepted + dropped + foreign == sent);
}

void arguments(Bytes& in) {
    static const char* const words[] = {"--software", "--pack", "--bind", "--peer", "--size", "127.0.0.1", "10.0.0.5", "203.0.113.5", "1920x1080", "0x0"};
    std::vector<std::string> args = {"scene"};
    while (in.left() != 0 && args.size() < 20) {
        const unsigned w = in.num<std::uint8_t>();
        args.push_back(w < 200 ? words[w % 10] : in.part(w % 16).c_str());
    }
    std::vector<char*> argv;
    for (std::string& a : args) argv.push_back(&a[0]);
    argv.push_back(nullptr);
    Args a;
    if (parse(static_cast<int>(args.size()), argv.data(), &a) != nullptr) return;          // why not, or null: taken
    const std::uint32_t h = ntohl(a.bind);
    FZ_CHECK(h >> 24 == 127 || h >> 24 == 10 || h >> 20 == 0xAC1 || h >> 16 == 0xC0A8);
    FZ_CHECK((a.width == 0 && a.height == 0) || (a.width >= 320 && a.width <= kTargetMax && a.height >= 180 && a.height <= kTargetMax));
}

// --- the frames ---------------------------------------------------------------------------------------------------------------------

void frame(Scene& scene, const cl_qm_ctx& qm, bool map_set, Bytes& in) {
    static const int sizes[][2] = {{1920, 1080}, {1280, 720}, {16, 16}, {4096, 16}, {16, 4096}, {15, 100}, {100, 4097}, {-1, 100}};
    const unsigned how = in.num<std::uint8_t>();
    const int* size = sizes[how % 8];
    Layout layout;
    layout.anim_q = how & 32 ? in.num<std::uint16_t>() % 1001 : how & 64 ? 1000 : 0;
    Options opt;
    opt.hide = how & 128 ? in.num<std::uint32_t>() : 0;
    opt.measure = how & 16;
    Extras extras;
    if (how & 8) {
        extras.n_lights = in.num<std::uint8_t>() % (kLightsMax + 1);
        extras.n_people = in.num<std::uint8_t>() % (kPeopleMax + 1);
        for (LightIn& l : extras.light) l = {in.num<std::int8_t>() * 0.5f, in.num<std::int8_t>() * 0.2f, in.num<std::int8_t>() * 2.0f, static_cast<Lamp>(in.num<std::uint8_t>() % 5)};
        for (PersonIn& p : extras.person) p = {in.num<std::int8_t>() * 0.5f, in.num<std::int8_t>() * 0.2f, in.num<std::int8_t>() * 2.0f, 1 + in.num<std::uint8_t>() / 128.0f};
    }
    Report rep;
    const bool drawn = scene.draw(qm, layout, how & 8 ? &extras : nullptr, size[0], size[1], opt, &rep);
    FZ_CHECK(drawn == (how % 8 < 5));
    if (!drawn) return;
    FZ_CHECK(rep.ui_dropped == 0 && rep.draw_calls >= 1);
    FZ_CHECK((rep.look == Look::Live || rep.look == Look::Partial) == (qm.qm_fresh != 0) && (rep.look == Look::Absent) == !qm.have_last);
    if (qm.qm_fresh) FZ_CHECK(((rep.missing & kMissingMap) != 0) == !(map_set && qm.map_ok) && ((rep.missing & kMissingObjects) != 0) == !qm.view.has_objects);
}

}  // namespace

extern "C" int LLVMFuzzerTestOneInput(const std::uint8_t* data, std::size_t size) {
    static const std::unique_ptr<Scene> scene = Scene::create();
    FZ_CHECK(scene != nullptr);
    Bytes in(data, size);
    const unsigned how = in.num<std::uint8_t>();
    if (how % 16 == 15) {
        arguments(in);
        return 0;
    }
    if (how % 16 == 14) {
        sockets(in);
        return 0;
    }
    const std::uint32_t id = 1 + how / 16;
    std::string bytes = pack(in, id);
    const unsigned cut = in.num<std::uint8_t>();
    bool open = false;                                   // the byte changed is one of the head that no hash covers: the map's id, the credit's length
    if (cut == 255) {
        const std::size_t at = in.num<std::uint16_t>() % bytes.size();
        open = (at >= 8 && at < 12) || (at >= 44 && at < 48);
        bytes[at] = static_cast<char>(bytes[at] ^ (1 + in.num<std::uint8_t>() % 255));
    }
    cl_map map;
    const auto held = read_pack((file_of(bytes) + "/net/tcp").c_str(), &map);
    FZ_CHECK(open || (held != nullptr) == (cut != 255));         // no other byte changed passes: the hash, or the head's own rules
    if (held && how % 16 >= 8) {
        geometry(map);
        return 0;
    }
    const bool set = held && scene->set_map(&map) == MapResult::Ok;
    cl_qm_ctx qm;
    cl_qm_init(&qm);
    if (set) cl_qm_set_pack(&qm, map.map_id);
    std::uint64_t now = 1000, last_ms = 0, last = 0, accepted = 0, dropped = 0;
    while (in.left() != 0) {
        const unsigned kind = in.num<std::uint8_t>();
        const unsigned dt = in.num<std::uint16_t>();
        now += kind & 128 ? dt : dt % 128;
        if (kind % 4 == 0) {
            cl_qm_tick(&qm, now);
        } else {
            int drop = 0;
            const unsigned order = in.num<std::uint8_t>();
            const std::uint64_t next = order < 200 ? last + 1 + order % 4 : order < 232 ? last : in.num<std::uint8_t>(), seq = next == 0 ? 1 : next;
            const std::string d = datagram(in, seq, id, &drop);
            if (drop == 0 && accepted != 0 && seq <= last && now - last_ms < CL_QM_RESTART_MS) drop = CL_QM_DROP_SEQ_ORDER;
            FZ_CHECK(cl_qm_step(&qm, now, reinterpret_cast<const unsigned char*>(d.data()), d.size()) == drop);
            if (drop == 0) {
                ++accepted;
                last = seq;
                last_ms = now;
            } else {
                ++dropped;
            }
        }
        std::uint64_t all = 0;
        for (const auto n : qm.drops) all += n;
        FZ_CHECK(qm.accepted == accepted && all == dropped);
        const bool pose = accepted != 0 && (qm.last.flags & CL_QM_F_POSE) && now - last_ms < CL_QM_FRESH_MS && now - last_ms + qm.last.pose_age_ms <= CL_QM_FRESH_MS;
        FZ_CHECK((qm.qm_fresh != 0) == pose && (!qm.map_ok || (pose && set && qm.last.map_id == id)));
        if (kind & 64) frame(*scene, qm, set, in);
    }
    scene->set_map(nullptr);
    return 0;
}

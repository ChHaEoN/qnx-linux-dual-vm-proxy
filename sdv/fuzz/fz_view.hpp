// fz_view.hpp -- any view of the cluster's renderer v2, for the targets that draw it (sdv/fuzz).
#ifndef SDV_FUZZ_FZ_VIEW_HPP
#define SDV_FUZZ_FZ_VIEW_HPP

extern "C" {
#include "cl_r2.h"
}

#include "fz.hpp"

// Bytes of the input laid over a plain structure, then the fields a producer promises put in their sets.
inline cl_view any_view(Bytes& in) {
    cl_view v;
    std::memset(&v, 0, sizeof v);
    const std::string raw = in.part(sizeof v);
    std::memcpy(static_cast<void*>(&v), raw.data(), raw.size());
    v.source %= 4;
    v.drive %= 4;
    v.card %= 4;
    v.chip %= 6;
    v.n_trail %= CL_V_TRAIL_MAX + 1;
    v.q.n_obj %= CL_V_OBJ_MAX + 1;
    v.q.light_state %= 3;
    v.q.nav_turn %= 3;
    v.q.street[sizeof v.q.street - 1] = '\0';
    return v;
}

#endif

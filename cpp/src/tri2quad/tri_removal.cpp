// T032: _tri_removal.py — WorkingMesh, SweepContext (the conforming
// per-layer sweep), the removeTrianglesFun ops for the non-sweep path, and
// handle_isolated_tris. Python sets of row or quad ids are std::set here
// (ascending); the order-sensitive sites write tie records (ADR 0001):
// _tri_removal.py edge_insertion, SweepContext.outer_tris_on_edge and
// SweepContext.elems_on_edge.
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <limits>
#include <tuple>

#include "quadmesh/error.hpp"
#include "quadmesh/tri2quad_detail.hpp"

namespace quadmesh::detail {

namespace {

const std::set<int> kEmpty;

template <class M>
const std::set<int>& get_set(const M& m, int k) {
    auto it = m.find(k);
    return it == m.end() ? kEmpty : it->second;
}

std::vector<int> intersect(const std::set<int>& a, const std::set<int>& b) {
    std::vector<int> out;
    std::set_intersection(a.begin(), a.end(), b.begin(), b.end(), std::back_inserter(out));
    return out;
}

// _corner_sines: signed sine of each corner of a polygon.
std::vector<double> corner_sines(const std::vector<XY>& poly) {
    const int k = static_cast<int>(poly.size());
    std::vector<double> out(k);
    for (int i = 0; i < k; ++i) {
        const XY& o = poly[i];
        const XY& a = poly[(i + 1) % k];
        const XY& b = poly[(i + k - 1) % k];
        const double e1x = a[0] - o[0], e1y = a[1] - o[1];
        const double e2x = b[0] - o[0], e2y = b[1] - o[1];
        const double n = std::hypot(e1x, e1y) * std::hypot(e2x, e2y);
        out[i] = n > 0.0 ? (e1x * e2y - e1y * e2x) / n : -1.0;
    }
    return out;
}

// _signed_area: 0.5 * (x @ roll(y,-1) - roll(x,-1) @ y).
double signed_area_poly(const std::vector<XY>& p) {
    const int k = static_cast<int>(p.size());
    double d1 = 0.0, d2 = 0.0;
    for (int i = 0; i < k; ++i) d1 += p[i][0] * p[(i + 1) % k][1];
    for (int i = 0; i < k; ++i) d2 += p[(i + 1) % k][0] * p[i][1];
    return 0.5 * (d1 - d2);
}

double min_of(const std::vector<double>& v) {
    double m = std::numeric_limits<double>::infinity();
    for (double x : v) m = std::min(m, x);
    return m;
}

constexpr double kPi = 3.14159265358979323846;

int index_of(const std::vector<int>& vs, int v) {
    const auto it = std::find(vs.begin(), vs.end(), v);
    return it == vs.end() ? -1 : static_cast<int>(it - vs.begin());
}

std::vector<int> swapped(std::vector<int> vs, int old_v, int new_v) {
    std::replace(vs.begin(), vs.end(), old_v, new_v);
    return vs;
}

// Signed angle from the next edge to the previous edge at corner i.
double signed_angle(const std::vector<XY>& p, int i) {
    const int k = static_cast<int>(p.size());
    const XY &o = p[i], &a = p[(i + 1) % k], &b = p[(i + k - 1) % k];
    const double e1x = a[0] - o[0], e1y = a[1] - o[1], e2x = b[0] - o[0], e2y = b[1] - o[1];
    return std::atan2(e1x * e2y - e1y * e2x, e1x * e2x + e1y * e2y);
}
double corner_angle(const std::vector<XY>& p, int i) { return std::fabs(signed_angle(p, i)); }

// SweepContext._angle_at: interior angle in [0, 2 pi), reflex corners kept.
double angle_at(const std::vector<XY>& p, int i, double sign) {
    const double m = std::fmod(sign * signed_angle(p, i), 2.0 * kPi);
    return m < 0.0 ? m + 2.0 * kPi : m;
}

// Python round(x, 9): correctly rounded decimal.
double round9(double x) {
    char buf[64];
    std::snprintf(buf, sizeof buf, "%.9f", x);
    return std::strtod(buf, nullptr);
}

// Outer triangles after a vertex split: a fan from the new vertex over
// w[0..sw], a fan from b over w[sw..], and the bridge (n, w[sw], b).
std::vector<Tri3> bridge_tris(const std::vector<int>& w, int sw, int b, int n) {
    const int k = static_cast<int>(w.size()) - 1;
    std::vector<Tri3> out;
    for (int j = 0; j < sw; ++j) out.push_back({n, w[j], w[j + 1]});
    for (int j = sw; j < k; ++j) out.push_back({w[j], w[j + 1], b});
    out.push_back({n, w[sw], b});
    return out;
}

// Port guard: every new triangle keeps a vertex on the outer ring of its layer.
bool all_touch(const std::vector<Tri3>& tris, const std::set<int>& ring) {
    return std::all_of(tris.begin(), tris.end(), [&](const Tri3& t) {
        return ring.count(t[0]) || ring.count(t[1]) || ring.count(t[2]);
    });
}

}  // namespace

// ---- WorkingMesh -------------------------------------------------------------

int WorkingMesh::add_quad(const Elem& q) {
    const int idx = static_cast<int>(quads.size());
    quads.push_back(q);
    for (int k = 0; k < 4; ++k) v2q[q[k]].insert(idx);
    return idx;
}

int WorkingMesh::add_point(Point xyz) {
    const int idx = n_pts;
    extra.push_back(xyz);
    ++n_pts;
    return idx;
}

const std::set<int>& WorkingMesh::quads_with(int v) const { return get_set(v2q, v); }

void WorkingMesh::replace_vertex_in_quad(int qi, int old_v, int new_v) {
    Elem& q = quads[qi];
    for (int k = 0; k < 4; ++k)
        if (q[k] == old_v) q[k] = new_v;
    auto it = v2q.find(old_v);
    if (it != v2q.end()) it->second.erase(qi);
    v2q[new_v].insert(qi);
}

void WorkingMesh::flush_points_to(std::vector<Point>& dst) {
    if (extra.empty()) return;
    dst.insert(dst.end(), extra.begin(), extra.end());
    extra.clear();
    base = n_pts;
}

// ---- SweepContext ------------------------------------------------------------

SweepContext::SweepContext(Mesh& dom, WorkingMesh& work, std::unordered_set<int>& consumed,
                           std::unordered_set<int>& refused, const PairSet& boundary_edges, TieLog* log)
    : dom_bdy(boundary_edges), d_(dom), w_(work), consumed_(consumed), refused_(refused), log_(log) {
    const int nl = d_.layers.n_layers();
    for (int li = 0; li < nl; ++li) {
        for (int e : d_.layers.OE[li]) elem_layer_.emplace(e, std::make_pair(li, 'O'));
        for (int e : d_.layers.IE[li]) elem_layer_.emplace(e, std::make_pair(li, 'I'));
    }
    for (int r = 0; r < d_.n_elems(); ++r) {
        const Elem& row = d_.elems[r];
        for (int k = 0; k < 3; ++k) v2t_[row[k]].insert(r);
    }
    for (auto k : dom_bdy) {
        dom_bdy_verts.insert(static_cast<int>(k >> 32));
        dom_bdy_verts.insert(static_cast<int>(k & 0xffffffffu));
    }
    orig_bdy_verts_ = dom_bdy_verts;
    layer_idx = nl - 1;
}

XY SweepContext::xy(int v) const {
    if (v < d_.n_verts()) return xy_of(d_.points[v]);
    return xy_of(w_.get_extra_point(v));
}

Tri3 SweepContext::tri_row(int r) const {
    const Elem& e = d_.elems[r];
    return {e[0], e[1], e[2]};
}

bool SweepContext::live(int r) const {
    if (consumed_.count(r) && !refused_.count(r)) return false;
    const Tri3 t = tri_row(r);
    return t[0] != t[1] && t[1] != t[2] && t[0] != t[2];
}

bool SweepContext::outer(int r) const {
    auto it = elem_layer_.find(r);
    return it != elem_layer_.end() && it->second.first < layer_idx && live(r);
}

std::vector<int> SweepContext::outer_tris_on_edge(int u, int v) const {
    std::vector<int> out;
    for (int r : intersect(get_set(v2t_, u), get_set(v2t_, v)))
        if (outer(r)) out.push_back(r);
    if (log_ && out.size() > 1) log_->record("SPEC-07", "_tri_removal.py:outer_tris_on_edge", out, -1);
    return out;
}

bool SweepContext::is_ring_edge(int u, int v) const {
    if (layer_idx == 0) return dom_bdy.count(pair_key(u, v)) > 0;
    return !outer_tris_on_edge(u, v).empty();
}

bool SweepContext::is_ring_vert(int v) const {
    if (layer_idx == 0) return dom_bdy_verts.count(v) > 0;
    for (int r : get_set(v2t_, v))
        if (outer(r)) return true;
    return false;
}

std::vector<int> SweepContext::elem_verts(const El& el) const {
    if (el.first == 'q') {
        const Elem& q = w_.quads[el.second];
        return {q[0], q[1], q[2], q[3]};
    }
    const Tri3 t = tri_row(el.second);
    return {t[0], t[1], t[2]};
}

std::vector<SweepContext::El> SweepContext::elems_on_edge(int u, int v) const {
    std::vector<El> out;
    for (int qi : intersect(w_.quads_with(u), w_.quads_with(v))) {
        const Elem& q = w_.quads[qi];
        for (int j = 0; j < 4; ++j) {
            const int a = q[j], b = q[(j + 1) % 4];
            if ((a == u && b == v) || (a == v && b == u)) {
                out.push_back({'q', qi});
                break;
            }
        }
    }
    std::vector<int> tl;
    for (int r : intersect(get_set(v2t_, u), get_set(v2t_, v)))
        if (live(r)) {
            out.push_back({'t', r});
            tl.push_back(r);
        }
    if (log_ && tl.size() > 1) log_->record("SPEC-07", "_tri_removal.py:elems_on_edge", tl, -1);
    return out;
}

void SweepContext::set_row(int r, const Tri3& v) { d_.elems[r] = make_tri(v[0], v[1], v[2]); }

void SweepContext::retire_tri(int r) {
    const Tri3 t = tri_row(r);
    for (int v : t) {
        auto it = v2t_.find(v);
        if (it != v2t_.end()) it->second.erase(r);
    }
    d_.elems[r] = make_tri(0, 0, 0);
}

void SweepContext::replace_vertex(const El& el, int old_v, int new_v) {
    if (el.first == 'q') {
        w_.replace_vertex_in_quad(el.second, old_v, new_v);
        return;
    }
    Tri3 t = tri_row(el.second);
    for (int& x : t)
        if (x == old_v) x = new_v;
    set_row(el.second, t);
    auto it = v2t_.find(old_v);
    if (it != v2t_.end()) it->second.erase(el.second);
    v2t_[new_v].insert(el.second);
}

std::vector<XY> SweepContext::poly(const std::vector<int>& verts) const {
    std::vector<XY> p;
    p.reserve(verts.size());
    for (int v : verts) p.push_back(xy(v));
    return p;
}

Tri3 SweepContext::ccw(const Tri3& t) const {
    if (signed_area_poly({xy(t[0]), xy(t[1]), xy(t[2])}) < 0.0) return {t[2], t[1], t[0]};
    return t;
}

void SweepContext::write_tri(int r, const Tri3& t) {
    for (int v : tri_row(r)) {
        auto it = v2t_.find(v);
        if (it != v2t_.end()) it->second.erase(r);
    }
    set_row(r, t);
    for (int v : t) v2t_[v].insert(r);
}

int SweepContext::append_tri(const Tri3& t) {
    const int nid = d_.n_elems();
    d_.elems.push_back(make_tri(t[0], t[1], t[2]));
    for (int v : t) v2t_[v].insert(nid);
    return nid;
}

void SweepContext::set_kind(int r, int li, char kind) {
    if (kind == 0) {
        elem_layer_.erase(r);
        return;
    }
    elem_layer_[r] = {li, kind};
    if (li >= 0 && li < d_.layers.n_layers())
        (kind == 'O' ? d_.layers.OE : d_.layers.IE)[static_cast<std::size_t>(li)].push_back(r);
}

// MATLAB keeps Domain triangulated next to the quad it emits: row r takes t1,
// a new row takes t2, and both count as consumed.
int SweepContext::shadow_split(int r, const Tri3& t1, const Tri3& t2) {
    write_tri(r, ccw(t1));
    const int nid = append_tri(ccw(t2));
    consumed_.insert(r);
    consumed_.insert(nid);
    return nid;
}

int SweepContext::split_outer(int r, int x, int y, int m) {
    const Tri3 row = tri_row(r);
    Tri3 keep = row, nw = row;
    for (int& v : keep)
        if (v == y) v = m;
    for (int& v : nw)
        if (v == x) v = m;
    write_tri(r, keep);
    const int nid = append_tri(nw);
    const auto it = elem_layer_.find(r);
    if (it != elem_layer_.end()) set_kind(nid, it->second.first, 'I');
    dirty = true;
    return nid;
}

void SweepContext::split_ring_edge(int x, int y, int m, std::optional<int> outer_row) {
    if (outer_row) {
        split_outer(*outer_row, x, y, m);
    } else {
        dom_bdy.erase(pair_key(x, y));
        dom_bdy.insert(pair_key(x, m));
        dom_bdy.insert(pair_key(m, y));
        dom_bdy_verts.insert(m);
    }
    dirty = true;
}

void SweepContext::ring_vertex_lists(int m) {
    if (layer_idx <= 0) return;
    const auto li = static_cast<std::size_t>(layer_idx);
    d_.layers.OV[li].push_back(m);
    d_.layers.IV[li - 1].push_back(m);
}

void SweepContext::sync() {
    if (!dirty) return;
    w_.flush_points_to(d_.points);
    const int n = d_.n_elems();
    for (int r : consumed_) {
        if (refused_.count(r) || r >= n) continue;
        const Elem& e = d_.elems[r];
        if (e[0] != 0 || e[1] != 0 || e[2] != 0) retire_tri(r);
    }
    d_.build_adjacencies();
    dirty = false;
}

std::pair<bool, std::optional<int>> SweepContext::ring_target(int x, int y) const {
    if (layer_idx == 0) return {dom_bdy.count(pair_key(x, y)) > 0, std::nullopt};
    const auto o = outer_tris_on_edge(x, y);
    if (o.size() != 1) return {false, std::nullopt};
    return {true, o[0]};
}

// Share of a full turn that the elements at v must fill: 1 inside the domain,
// the measured interior angle over 2 pi on the domain boundary.
double SweepContext::valence_target(int v) const {
    if (!dom_bdy_verts.count(v)) return 1.0;
    double tot = 0.0;
    for (const El& el : star(v)) {
        const std::vector<int> vs = elem_verts(el);
        tot += corner_angle(poly(vs), index_of(vs, v));
    }
    return tot / (2.0 * kPi);
}

// Change of the summed valence deviation caused by one plan: each touched
// vertex is scored on nq + nt / 2 against 4 * valence_target.
double SweepContext::valence_cost(const std::vector<Shape>& removed, const std::vector<Shape>& added,
                                  bool new_on_bdy) const {
    std::set<int> affected;
    for (const auto* list : {&removed, &added})
        for (const Shape& e : *list) affected.insert(e.second.begin(), e.second.end());
    auto count = [](const std::vector<Shape>& list, char kind, int v) {
        int n = 0;
        for (const Shape& e : list)
            if (e.first == kind && std::find(e.second.begin(), e.second.end(), v) != e.second.end()) ++n;
        return n;
    };
    double cost = 0.0;
    for (int v : affected) {
        const int dq = count(added, 'q', v) - count(removed, 'q', v);
        const int dt = count(added, 't', v) - count(removed, 't', v);
        int nq = 0, nt = 0;
        double target, before = 0.0;
        if (v == NEW) {
            target = 4.0 * (new_on_bdy ? 0.5 : 1.0);
        } else {
            nq = static_cast<int>(w_.quads_with(v).size());
            for (int r : get_set(v2t_, v)) nt += live(r) ? 1 : 0;
            target = 4.0 * valence_target(v);
            before = std::fabs(nq + nt / 2.0 - target);
        }
        cost += std::fabs((nq + dq) + (nt + dt) / 2.0 - target) - before;
    }
    return cost;
}

// Lowest valence cost, then the best worst corner, then MATLAB's own choice,
// then the order of the list.
const SweepContext::Plan* SweepContext::pick(const std::vector<Plan>& plans) {
    const Plan* best = nullptr;
    auto key = [](const Plan& p) { return std::make_tuple(round9(p.cost), -p.worst, p.pref); };
    for (const Plan& p : plans)
        if (!best || key(p) < key(*best)) best = &p;
    return best;
}

std::optional<std::pair<XY, double>> SweepContext::bisect_point(int a, int b, int c,
                                                                std::optional<int> outer_row) const {
    const XY pa = xy(a), pb = xy(b), pc = xy(c);
    const XY mid{0.5 * (pa[0] + pb[0]), 0.5 * (pa[1] + pb[1])};
    if (!outer_row) return std::make_pair(mid, min_of(corner_sines({pa, mid, pb, pc})));
    std::vector<int> apex;
    for (int v : tri_row(*outer_row))
        if (v != a && v != b) apex.push_back(v);
    if (apex.size() != 1) return std::nullopt;
    const XY pz = xy(apex[0]);
    std::optional<std::pair<XY, double>> best;
    for (double t : {0.15, 0.25, 1.0 / 3.0, 0.5}) {
        const XY pm{mid[0] + t * (pz[0] - mid[0]), mid[1] + t * (pz[1] - mid[1])};
        const double worst = std::min(std::min(min_of(corner_sines({pa, pm, pb, pc})),
                                               min_of(corner_sines({pa, pz, pm}))),
                                      min_of(corner_sines({pm, pz, pb})));
        if (worst > MIN_SINE && (!best || worst > best->second)) best = std::make_pair(pm, worst);
    }
    return best;
}

std::optional<SweepContext::Plan> SweepContext::bisect_plan(int r, int a, int b, int c, bool flat_ok) const {
    const auto [ok, outer_row] = ring_target(a, b);
    if (!ok) return std::nullopt;
    auto got = bisect_point(a, b, c, outer_row);
    if (!got) {
        if (!flat_ok) return std::nullopt;
        const XY pa = xy(a), pb = xy(b);
        got = std::make_pair(XY{0.5 * (pa[0] + pb[0]), 0.5 * (pa[1] + pb[1])}, 0.0);
    }
    std::vector<Shape> removed{{'t', {a, b, c}}}, added{{'q', {a, NEW, b, c}}};
    if (outer_row) {
        const Tri3 row = tri_row(*outer_row);
        int z = -1;
        for (int v : row)
            if (z < 0 && v != a && v != b) z = v;
        removed.push_back({'t', {row[0], row[1], row[2]}});
        added.push_back({'t', {a, NEW, z}});
        added.push_back({'t', {NEW, b, z}});
    }
    Plan plan;
    plan.is_bisect = true;
    plan.r = r;
    plan.tri = {a, b, c};
    plan.outer_row = outer_row;
    plan.pn = got->first;
    plan.worst = got->second;
    plan.cost = valence_cost(removed, added, !outer_row);
    return plan;
}

void SweepContext::apply_bisect(const Plan& plan) {
    const auto [a, b, c] = plan.tri;
    const int m = w_.add_point({plan.pn[0], plan.pn[1], 0.0});
    w_.add_quad({a, m, b, c});
    const int nid = shadow_split(plan.r, {a, m, c}, {m, b, c});
    set_kind(nid, layer_idx, 'O');
    split_ring_edge(a, b, m, plan.outer_row);
    ring_vertex_lists(m);
    dirty = true;
}

std::optional<std::pair<int, std::vector<SweepContext::El>>> SweepContext::fan(int r, int b, int start) const {
    El prev{'t', r};
    int cur = start;
    std::vector<El> elems;
    for (int it = 0; it < MAX_FAN; ++it) {
        if (is_ring_edge(b, cur)) {
            if (elems.empty()) return std::nullopt;
            return std::make_pair(cur, elems);
        }
        std::vector<El> nxt;
        for (const El& e : elems_on_edge(b, cur))
            if (e != prev) nxt.push_back(e);
        if (nxt.size() != 1) return std::nullopt;
        const El el = nxt[0];
        if (el == El{'t', r} || std::find(elems.begin(), elems.end(), el) != elems.end()) return std::nullopt;
        const std::vector<int> vs = elem_verts(el);
        if (std::count(vs.begin(), vs.end(), b) != 1) return std::nullopt;
        const int k = static_cast<int>(vs.size());
        const int i = static_cast<int>(std::find(vs.begin(), vs.end(), b) - vs.begin());
        const int n0 = vs[(i + k - 1) % k], n1 = vs[(i + 1) % k];
        if (cur != n0 && cur != n1) return std::nullopt;
        const int nx = n0 == cur ? n1 : n0;
        elems.push_back(el);
        prev = el;
        cur = nx;
    }
    return std::nullopt;
}

// Triangles of the layer outside that touch b, walked from ring edge (b, s)
// (MATLAB edgeInsertion.m:L150-L153). nullopt when the walk closes on itself
// or is not manifold.
std::optional<SweepContext::Sector> SweepContext::outer_sector(int b, int s, int t1) const {
    auto layer_of = [&](int t) {
        const auto it = elem_layer_.find(t);
        return it == elem_layer_.end() ? -1 : it->second.first;
    };
    const int li = layer_of(t1);
    Sector sec{{t1}, {s}};
    int cur = t1;
    for (int it = 0; it < MAX_FAN; ++it) {
        std::vector<int> third;
        for (int v : tri_row(cur))
            if (v != b && v != sec.w.back()) third.push_back(v);
        if (third.size() != 1) return std::nullopt;
        sec.w.push_back(third[0]);
        if (third[0] == s) return std::nullopt;
        std::vector<int> nxt;
        for (int t : outer_tris_on_edge(b, third[0]))
            if (std::find(sec.rows.begin(), sec.rows.end(), t) == sec.rows.end() && layer_of(t) == li)
                nxt.push_back(t);
        if (nxt.empty()) return sec;
        if (nxt.size() > 1) return std::nullopt;
        sec.rows.push_back(nxt[0]);
        cur = nxt[0];
    }
    return std::nullopt;
}

// Outer ring vertices of the sector's layer; *layer receives that layer.
std::set<int> SweepContext::outer_ring_verts(const Sector& sec, int* layer) const {
    const auto it = elem_layer_.find(sec.rows[0]);
    const int li = it == elem_layer_.end() ? layer_idx - 1 : it->second.first;
    if (layer) *layer = li;
    if (li == 0) return {dom_bdy_verts.begin(), dom_bdy_verts.end()};
    const std::vector<int>& ov = d_.layers.OV[static_cast<std::size_t>(li)];
    return {ov.begin(), ov.end()};
}

// SweepContext._vertex_split_plans: every valid way to close CCW triangle
// (b, p, q) whose ring contact is vertex b. A new vertex goes on ring edge
// (b, s) of one side and replaces b in the elements between; in layer > 0 the
// outer sector becomes two fans and one bridge.
void SweepContext::vertex_split_plans(int r, int b, int p, int q, std::vector<Plan>& plans) const {
    for (auto [side, start] : {std::make_pair('A', p), std::make_pair('B', q)}) {
        const auto f = fan(r, b, start);
        if (!f) continue;
        const int s = f->first;
        const std::vector<El>& elems = f->second;
        const auto [ok, outer_row] = ring_target(b, s);
        if (!ok) continue;
        std::optional<Sector> sector;
        if (outer_row) {
            sector = outer_sector(b, s, *outer_row);
            if (!sector) continue;
        }
        const XY pb = xy(b), ps = xy(s);
        struct Old {
            std::vector<int> vs;
            double sign;
            std::vector<double> o_sin;
        };
        std::vector<Old> olds;
        for (const El& el : elems) {
            std::vector<int> vs = elem_verts(el);
            const std::vector<XY> pl = poly(vs);
            const double sign = signed_area_poly(pl) >= 0.0 ? 1.0 : -1.0;
            std::vector<double> cs = corner_sines(pl);
            for (double& x : cs) x *= sign;
            olds.push_back({vs, sign, cs});
        }
        const std::vector<int> quad = side == 'A' ? std::vector<int>{b, NEW, p, q} : std::vector<int>{b, p, q, NEW};

        std::vector<std::pair<int, std::vector<Tri3>>> bridges;
        int sw_matlab = 0;
        double old_min = std::numeric_limits<double>::infinity(), psign = 1.0;
        std::vector<Shape> removed{{'t', {b, p, q}}}, added{{'q', quad}};
        for (std::size_t i = 0; i < elems.size(); ++i) {
            removed.push_back({elems[i].first, olds[i].vs});
            added.push_back({elems[i].first, swapped(olds[i].vs, b, NEW)});
        }
        if (sector) {
            const std::set<int> ov = outer_ring_verts(*sector, nullptr);
            // switchVertID - 1 (edgeInsertion.m:L180).
            sw_matlab = (static_cast<int>(sector->rows.size()) + 3) / 2 - 1;
            for (int sw = 1; sw <= static_cast<int>(sector->rows.size()); ++sw) {
                std::vector<Tri3> fresh = bridge_tris(sector->w, sw, b, NEW);
                if (all_touch(fresh, ov)) bridges.push_back({sw, std::move(fresh)});
            }
            if (bridges.empty()) continue;
            for (int t : sector->rows) {
                const Tri3 row = tri_row(t);
                removed.push_back({'t', {row[0], row[1], row[2]}});
                const Tri3 c = ccw(row);
                old_min = std::min(old_min, min_of(corner_sines({xy(c[0]), xy(c[1]), xy(c[2])})));
            }
            psign = signed_area_poly({pb, xy(sector->w[0]), xy(sector->w[1])}) >= 0.0 ? 1.0 : -1.0;
        } else {
            bridges.push_back({0, {}});
        }
        std::vector<double> costs;
        for (const auto& br : bridges) {
            std::vector<Shape> add = added;
            for (const Tri3& t : br.second) add.push_back({'t', {t[0], t[1], t[2]}});
            costs.push_back(valence_cost(removed, add, !outer_row));
        }
        for (double t : {0.5, 1.0 / 3.0, 0.25, 1.0 / 6.0}) {
            const XY pn{pb[0] + t * (ps[0] - pb[0]), pb[1] + t * (ps[1] - pb[1])};
            auto at = [&](int v) { return v == NEW ? pn : xy(v); };
            double worst = std::numeric_limits<double>::infinity();
            bool valid = true;
            for (const Old& o : olds) {
                std::vector<XY> pl;
                for (int v : o.vs) pl.push_back(v == b ? pn : xy(v));
                if (o.sign * signed_area_poly(pl) <= 0.0) valid = false;
                if (!valid) break;
                const std::vector<double> n_sin = corner_sines(pl);
                for (std::size_t k = 0; k < n_sin.size(); ++k) {
                    if (!(o.o_sin[k] > 0.0)) continue;
                    const double ns = o.sign * n_sin[k];
                    if (ns <= std::min(MIN_SINE, o.o_sin[k])) valid = false;
                    worst = std::min(worst, ns);
                }
                if (!valid) break;
            }
            if (!valid) continue;
            std::vector<XY> quad_pts;
            for (int v : quad) quad_pts.push_back(at(v));
            if (signed_area_poly(quad_pts) <= 0.0) continue;
            const double qmin = min_of(corner_sines(quad_pts));
            if (qmin <= MIN_SINE) continue;
            worst = std::min(worst, qmin);
            for (std::size_t i = 0; i < bridges.size(); ++i) {
                const auto& [sw, fresh] = bridges[i];
                double w_tri = worst;
                bool bad = false;
                if (sw >= 2) {  // sw == 1 is the plain split of (b, s, w1)
                    for (const Tri3& tr : fresh) {
                        const std::vector<XY> tp{at(tr[0]), at(tr[1]), at(tr[2])};
                        if (psign * signed_area_poly(tp) <= 0.0) bad = true;
                        double mn = std::numeric_limits<double>::infinity();
                        for (double x : corner_sines(tp)) mn = std::min(mn, psign * x);
                        if (mn <= std::min(MIN_SINE, old_min)) bad = true;
                        if (bad) break;
                        w_tri = std::min(w_tri, mn);
                    }
                }
                if (bad) continue;
                Plan plan;
                plan.r = r;
                plan.tri = {b, p, q};
                plan.side = side;
                plan.s = s;
                plan.elems = elems;
                plan.outer_row = outer_row;
                plan.pn = pn;
                plan.sector = sector;
                plan.fresh = fresh;
                plan.worst = w_tri;
                plan.cost = costs[i];
                plan.pref = sw == sw_matlab ? 0 : 1;
                plans.push_back(std::move(plan));
            }
        }
    }
}

// SweepContext._apply_vertex_split: MATLAB edgeInsertion bookkeeping.
void SweepContext::apply_vertex_split(const Plan& plan) {
    const auto [b, p, q] = plan.tri;
    const int s = plan.s;
    const int n = w_.add_point({plan.pn[0], plan.pn[1], 0.0});
    for (const El& el : plan.elems) replace_vertex(el, b, n);
    if (plan.side == 'A') w_.add_quad({b, n, p, q});
    else w_.add_quad({b, p, q, n});
    // MATLAB form [V1 V2 V3 V4] = [tbVertID V2 V3 npID] (edgeInsertion.m:L145).
    const int v1 = b, v2 = plan.side == 'A' ? q : p, v3 = plan.side == 'A' ? p : q, v4 = n;
    std::set<int> nbv{s, n, b};
    if (plan.sector) nbv.insert(plan.sector->w.back());
    auto hits = [&](const Tri3& t) {
        return static_cast<int>(nbv.count(t[0]) + nbv.count(t[1]) + nbv.count(t[2]));
    };
    const int nid = shadow_split(plan.r, {v1, v2, v4}, {v2, v3, v4});
    set_kind(nid, layer_idx, hits({v2, v3, v4}) <= 1 ? 'I' : char(0));
    if (!plan.sector) {
        split_ring_edge(b, s, n, std::nullopt);
        dirty = true;
        return;
    }
    int li = 0;
    (void)outer_ring_verts(*plan.sector, &li);
    std::vector<int>& oe = d_.layers.OE[static_cast<std::size_t>(li)];
    std::vector<int>& ie = d_.layers.IE[static_cast<std::size_t>(li)];
    std::vector<int> old = plan.sector->rows;
    std::sort(old.begin(), old.end());
    std::stable_partition(old.begin(), old.end(),
                          [&](int t) { return std::find(oe.begin(), oe.end(), t) != oe.end(); });
    for (std::vector<int>* list : {&oe, &ie})
        list->erase(std::remove_if(list->begin(), list->end(),
                                   [&](int e) { return std::find(old.begin(), old.end(), e) != old.end(); }),
                    list->end());
    std::vector<Tri3> fresh = plan.fresh;
    for (Tri3& t : fresh)
        for (int& v : t)
            if (v == NEW) v = n;
    std::vector<int> ids;
    for (std::size_t i = 0; i < fresh.size(); ++i) {
        if (i < old.size()) {
            write_tri(old[i], ccw(fresh[i]));
            ids.push_back(old[i]);
        } else {
            ids.push_back(append_tri(ccw(fresh[i])));
        }
    }
    for (std::size_t i = 0; i < fresh.size(); ++i) set_kind(ids[i], li, hits(fresh[i]) == 1 ? 'O' : 'I');
    ring_vertex_lists(n);
    dirty = true;
}

// ---- last-resort closer (SweepContext.close_by_insertion) --------------------

std::vector<SweepContext::El> SweepContext::star(int v) const {
    std::vector<El> out;
    for (int qi : w_.quads_with(v)) out.push_back({'q', qi});
    for (int t : get_set(v2t_, v))
        if (live(t)) out.push_back({'t', t});
    return out;
}

// b must keep its position: every original domain-boundary vertex, and an
// inserted one unless the boundary is straight through it in layer 0.
bool SweepContext::b_fixed(int b, int s_np, std::optional<int> s_mv) const {
    if (orig_bdy_verts_.count(b)) return true;
    if (!dom_bdy_verts.count(b)) return false;
    if (layer_idx > 0 || !s_mv) return true;
    const XY pb = xy(b), p1 = xy(s_np), p2 = xy(*s_mv);
    const XY e1{p1[0] - pb[0], p1[1] - pb[1]}, e2{p2[0] - pb[0], p2[1] - pb[1]};
    const double n = std::hypot(e1[0], e1[1]) * std::hypot(e2[0], e2[1]);
    return !(n > 0.0 && std::fabs(e1[0] * e2[1] - e1[1] * e2[0]) <= 1e-12 * n &&
             e1[0] * e2[0] + e1[1] * e2[1] < 0.0);
}

// SweepContext._insertion_plans: MATLAB edgeInsertion CASE 1 / 2 with no angle
// gate. A plan is kept only if no element inverts, no quad crosses itself and
// the angles around the new vertex and around b still close.
void SweepContext::insertion_plans(int r, int b, int p, int q, std::vector<Plan>& plans) const {
    const auto fan_a = fan(r, b, p), fan_b = fan(r, b, q);
    for (char side : {'A', 'B'}) {
        const auto& f = side == 'A' ? fan_a : fan_b;
        const auto& other = side == 'A' ? fan_b : fan_a;
        if (!f) continue;
        const int s = f->first;
        const std::vector<El>& elems = f->second;
        const auto [ok, outer_row] = ring_target(b, s);
        if (!ok) continue;
        std::optional<Sector> sector;
        if (outer_row) {
            sector = outer_sector(b, s, *outer_row);
            if (!sector) continue;
        }
        std::optional<int> s_mv;
        if (other) s_mv = other->first;
        if (sector) {
            if (s_mv && *s_mv != sector->w.back()) continue;  // non-manifold around b
            s_mv = sector->w.back();
        }
        const bool fixed = b_fixed(b, s, s_mv);
        if (!fixed && !s_mv) continue;
        const double f3 = 1.0 / 3.0;  // edgeInsertion.m:L63-L65
        auto toward = [&](const XY& o, const XY& d) {
            return XY{(1.0 - f3) * o[0] + f3 * d[0], (1.0 - f3) * o[1] + f3 * d[1]};
        };
        const XY pb = xy(b);
        const XY pn = toward(pb, xy(s));
        const XY pb2 = fixed ? pb : toward(pb, xy(*s_mv));
        auto at = [&](int v) { return v == NEW ? pn : v == b ? pb2 : xy(v); };
        auto pts_of = [&](const std::vector<int>& vs) {
            std::vector<XY> pl;
            for (int v : vs) pl.push_back(at(v));
            return pl;
        };
        using Signed = std::pair<std::vector<int>, double>;
        auto sign_of = [&](const std::vector<int>& vs) { return signed_area_poly(poly(vs)) >= 0.0 ? 1.0 : -1.0; };
        auto bad = [&](const std::vector<Signed>& polys) {
            for (const auto& [vs, sign] : polys) {
                const std::vector<XY> pl = pts_of(vs);
                if (sign * signed_area_poly(pl) <= 0.0) return true;
                if (vs.size() == 4 && (segments_cross(pl[0], pl[1], pl[2], pl[3]) ||
                                       segments_cross(pl[1], pl[2], pl[3], pl[0])))
                    return true;
            }
            return false;
        };

        std::vector<std::pair<int, std::vector<Tri3>>> bridges;
        int sw_matlab = 0;
        double psign = 1.0;
        std::set<int> ov;
        if (sector) {
            ov = outer_ring_verts(*sector, nullptr);
            // switchVertID - 1 (edgeInsertion.m:L180).
            sw_matlab = (static_cast<int>(sector->rows.size()) + 3) / 2 - 1;
            for (int sw = 1; sw <= static_cast<int>(sector->rows.size()); ++sw)
                bridges.push_back({sw, bridge_tris(sector->w, sw, b, NEW)});
            psign = signed_area_poly({pb, xy(sector->w[0]), xy(sector->w[1])}) >= 0.0 ? 1.0 : -1.0;
        } else {
            bridges.push_back({0, {}});
        }

        const std::vector<int> quad = side == 'A' ? std::vector<int>{b, NEW, p, q} : std::vector<int>{b, p, q, NEW};
        std::vector<Signed> checks{{quad, 1.0}}, kept_b;
        std::vector<Shape> removed{{'t', {b, p, q}}}, added{{'q', quad}};
        for (const El& el : elems) {
            const std::vector<int> vs = elem_verts(el);
            checks.push_back({swapped(vs, b, NEW), sign_of(vs)});
            removed.push_back({el.first, vs});
            added.push_back({el.first, checks.back().first});
        }
        double b_total = 0.0;
        for (const El& el : star(b)) {
            const std::vector<int> vs = elem_verts(el);
            const double sign = sign_of(vs);
            b_total += angle_at(poly(vs), index_of(vs, b), sign);
            const bool gone = el == El{'t', r} || std::find(elems.begin(), elems.end(), el) != elems.end() ||
                              (el.first == 't' && sector &&
                               std::find(sector->rows.begin(), sector->rows.end(), el.second) != sector->rows.end());
            if (gone) continue;
            kept_b.push_back({vs, sign});
            if (!fixed) checks.push_back({vs, sign});
        }
        if (bad(checks)) continue;
        if (sector)
            for (int t : sector->rows) {
                const Tri3 row = tri_row(t);
                removed.push_back({'t', {row[0], row[1], row[2]}});
            }
        const double n_total = outer_row ? 2.0 * kPi : kPi;
        for (const auto& [sw, fresh] : bridges) {
            std::vector<Signed> tri_checks;
            for (const Tri3& t : fresh) tri_checks.push_back({{t[0], t[1], t[2]}, psign});
            if (bad(tri_checks)) continue;
            auto total_at = [&](std::initializer_list<const std::vector<Signed>*> lists, int v) {
                double tot = 0.0;
                for (const auto* list : lists)
                    for (const auto& [vs, sg] : *list) {
                        const int i = index_of(vs, v);
                        if (i >= 0) tot += angle_at(pts_of(vs), i, sg);
                    }
                return tot;
            };
            const std::vector<Signed> quad_only{{quad, 1.0}};
            if (std::fabs(total_at({&checks, &tri_checks}, NEW) - n_total) > 1e-6 ||
                std::fabs(total_at({&quad_only, &kept_b, &tri_checks}, b) - b_total) > 1e-6)
                continue;
            double worst = std::numeric_limits<double>::infinity();
            for (const auto* list : {&checks, &tri_checks})
                for (const auto& [vs, sg] : *list) {
                    std::vector<XY> pl = pts_of(vs);
                    if (sg <= 0.0) std::reverse(pl.begin(), pl.end());
                    worst = std::min(worst, min_of(corner_sines(pl)));
                }
            std::vector<Shape> add = added;
            for (const Tri3& t : fresh) add.push_back({'t', {t[0], t[1], t[2]}});
            Plan plan;
            plan.r = r;
            plan.tri = {b, p, q};
            plan.side = side;
            plan.s = s;
            plan.elems = elems;
            plan.outer_row = outer_row;
            plan.pn = pn;
            if (!fixed) plan.pb = pb2;
            plan.sector = sector;
            plan.fresh = fresh;
            plan.worst = worst;
            plan.cost = valence_cost(removed, add, !outer_row);
            plan.pref = sw == sw_matlab ? 0 : 1;
            plan.guard = !sector || all_touch(fresh, ov);
            plan.convex = min_of(corner_sines(pts_of(quad))) > 0.0;
            plans.push_back(std::move(plan));
        }
    }
}

bool SweepContext::close_by_insertion(int r) {
    const auto [a, b, c] = ccw(tri_row(r));
    std::vector<Plan> plans;
    for (const Tri3& t : {Tri3{a, b, c}, Tri3{b, c, a}, Tri3{c, a, b}})
        if (is_ring_vert(t[0])) insertion_plans(r, t[0], t[1], t[2], plans);
    if (plans.empty()) return false;
    auto key = [](const Plan& p) {
        return std::make_tuple(!p.guard, !p.convex, round9(p.cost), p.pref, -p.worst);
    };
    const Plan* best = &plans.front();
    for (const Plan& p : plans)
        if (key(p) < key(*best)) best = &p;
    if (best->pb) {  // edgeInsertion.m:L133
        const int v = best->tri[0];
        Point& pt = v < d_.n_verts() ? d_.points[v] : w_.extra.at(v - w_.base);
        pt[0] = (*best->pb)[0];
        pt[1] = (*best->pb)[1];
    }
    apply_vertex_split(*best);
    return true;
}

// SweepContext.route: a valid ring-edge bisection and every valid vertex split
// compete in one pool; without a bisection the best vertex split wins, then a
// flat midpoint bisection, then close_by_insertion.
std::optional<bool> SweepContext::route(int r, bool refuse_boundary_merge) {
    if (!live(r)) return std::nullopt;
    const auto [a, b, c] = ccw(tri_row(r));
    const std::array<Tri3, 3> sides{Tri3{a, b, c}, Tri3{b, c, a}, Tri3{c, a, b}};
    std::vector<Tri3> ring;
    for (const Tri3& s : sides)
        if (is_ring_edge(s[0], s[1])) ring.push_back(s);
    if (layer_idx == 0 && ring.size() >= 2 && refuse_boundary_merge) return false;
    std::stable_sort(ring.begin(), ring.end(), [&](const Tri3& s1, const Tri3& s2) {
        const XY p0 = xy(s1[0]), p1 = xy(s1[1]), q0 = xy(s2[0]), q1 = xy(s2[1]);
        return std::hypot(p0[0] - p1[0], p0[1] - p1[1]) > std::hypot(q0[0] - q1[0], q0[1] - q1[1]);
    });
    std::vector<Plan> plans;
    for (const Tri3& s : ring)
        if (auto plan = bisect_plan(r, s[0], s[1], s[2])) plans.push_back(std::move(*plan));
    for (const Tri3& s : sides)
        if (is_ring_vert(s[0])) vertex_split_plans(r, s[0], s[1], s[2], plans);
    if (plans.empty())
        for (const Tri3& s : ring)
            if (auto plan = bisect_plan(r, s[0], s[1], s[2], true)) plans.push_back(std::move(*plan));
    if (const Plan* best = pick(plans)) {
        best->is_bisect ? apply_bisect(*best) : apply_vertex_split(*best);
        return true;
    }
    if (close_by_insertion(r)) return true;
    return std::nullopt;
}

// ---- non-sweep removeTrianglesFun ops -----------------------------------------

void edge_removal(Mesh& domain, WorkingMesh& work, int tri, int bdy_edge_idx) {
    const int eid = domain.elem2edge[tri][bdy_edge_idx];
    const int va = domain.edge2vert[eid][0], vb = domain.edge2vert[eid][1];
    Point mid;
    for (int k = 0; k < 3; ++k) mid[k] = 0.5 * (domain.points[va][k] + domain.points[vb][k]);
    domain.points[va] = mid;
    for (Elem& row : domain.elems)
        for (int k = 0; k < 4; ++k)
            if (row[k] == vb) row[k] = va;
    const std::set<int> qs = work.quads_with(vb);
    for (int qi : qs) work.replace_vertex_in_quad(qi, vb, va);
}

std::optional<int> edge_bisection(Mesh& domain, WorkingMesh& work, int tri, int bdy_edge_idx) {
    const int eid = domain.elem2edge[tri][bdy_edge_idx];
    int va = domain.edge2vert[eid][0], vb = domain.edge2vert[eid][1];
    Point mid;
    for (int k = 0; k < 3; ++k) mid[k] = 0.5 * (domain.points[va][k] + domain.points[vb][k]);
    const int np_id = work.add_point(mid);
    std::array<int, 3> conn{domain.elems[tri][0], domain.elems[tri][1], domain.elems[tri][2]};
    auto pos = [&](int v) {
        for (int k = 0; k < 3; ++k)
            if (conn[k] == v) return k;
        return -1;
    };
    bool found = false;
    for (int it = 0; it < 3; ++it) {
        const int ia = pos(va), ib = pos(vb);
        if (ia < 0 || ib < 0) return std::nullopt;
        if ((ia + 1) % 3 == ib) {
            found = true;
            break;
        }
        if ((ib + 1) % 3 == ia) {
            std::swap(va, vb);
            found = true;
            break;
        }
        std::rotate(conn.begin(), conn.begin() + 1, conn.end());
    }
    if (!found) return std::nullopt;
    int ia = pos(va);
    if (conn[(ia + 1) % 3] != vb) {
        std::swap(va, vb);
        ia = pos(va);
    }
    work.add_quad({conn[ia], np_id, conn[(ia + 1) % 3], conn[(ia + 2) % 3]});
    domain.elems[tri] = make_tri(0, 0, 0);
    return np_id;
}

std::optional<int> split_opposing_tri(Mesh& domain, int edge_id, int np_id, int consumed_tri) {
    const Edge pr = domain.edge2elem[edge_id];
    int opp = -1;
    for (int e : pr)
        if (e != consumed_tri && e >= 0) {
            opp = e;
            break;
        }
    if (opp < 0) return std::nullopt;
    const Elem oc = domain.elems[opp];
    const int va = domain.edge2vert[edge_id][0], vb = domain.edge2vert[edge_id][1];
    std::vector<int> apex;
    for (int k = 0; k < 3; ++k)
        if (oc[k] != va && oc[k] != vb) apex.push_back(oc[k]);
    if (apex.size() != 1) return std::nullopt;
    const int n = domain.n_verts();
    for (int v : {apex[0], va, vb, np_id})
        if (v >= n) return std::nullopt;
    auto ccw_tri = [&](Tri3 t) {
        const Point &p0 = domain.points[t[0]], &p1 = domain.points[t[1]], &p2 = domain.points[t[2]];
        const double area = 0.5 * ((p1[0] - p0[0]) * (p2[1] - p0[1]) - (p2[0] - p0[0]) * (p1[1] - p0[1]));
        if (area < 0) std::swap(t[0], t[2]);
        return t;
    };
    const Tri3 t1 = ccw_tri({apex[0], va, np_id});
    const Tri3 t2 = ccw_tri({apex[0], np_id, vb});
    domain.elems[opp] = make_tri(t1[0], t1[1], t1[2]);
    const int nid = domain.n_elems();
    domain.elems.push_back(make_tri(t2[0], t2[1], t2[2]));
    return nid;
}

std::optional<int> edge_insertion(Mesh& domain, WorkingMesh& work, int tri, int bdy_vert, TieLog* log) {
    const std::array<int, 3> conn{domain.elems[tri][0], domain.elems[tri][1], domain.elems[tri][2]};
    auto in_conn = [&](int v) { return conn[0] == v || conn[1] == v || conn[2] == v; };
    if (!in_conn(bdy_vert)) bdy_vert = conn[0];
    const std::vector<int>& edges = domain.get_vertex_edges(bdy_vert);  // Python set: ascending
    if (edges.empty()) return std::nullopt;
    std::vector<int> others;
    for (int e : edges) {
        const int u = domain.edge2vert[e][0], v = domain.edge2vert[e][1];
        const int other = u == bdy_vert ? v : u;
        if (in_conn(other) && other != bdy_vert) others.push_back(other);
    }
    if (others.empty()) return std::nullopt;
    if (log && others.size() > 1) log->record("SPEC-07", "_tri_removal.py:301", others, others[0]);
    const int other = others[0];
    Point nx;
    for (int k = 0; k < 3; ++k)
        nx[k] = (2.0 / 3.0) * domain.points[bdy_vert][k] + (1.0 / 3.0) * domain.points[other][k];
    const int np_id = work.add_point(nx);
    int third = -1;
    for (int v : conn)
        if (v != bdy_vert && v != other) {
            third = v;
            break;
        }
    work.add_quad({bdy_vert, np_id, other, third});
    domain.elems[tri] = make_tri(0, 0, 0);
    return np_id;
}

std::optional<bool> route_leftover_tri(Mesh& domain, WorkingMesh& work, int tri, bool on_mesh_boundary,
                                       bool can_remove_edges, const std::unordered_set<int>& sub_b_edges,
                                       const std::unordered_set<int>& sub_b_verts,
                                       bool refuse_boundary_merge, bool preserve_boundary_verts,
                                       SweepContext* ctx, TieLog* log) {
    if (ctx) return ctx->route(tri, refuse_boundary_merge);
    const Elem edge_ids = domain.elem2edge[tri];
    std::vector<int> bdy_local;
    for (int i = 0; i < 3; ++i)
        if (sub_b_edges.count(edge_ids[i])) bdy_local.push_back(i);
    const int n_bdy = static_cast<int>(bdy_local.size());
    std::vector<int> bverts;
    for (int k = 0; k < 3; ++k)
        if (sub_b_verts.count(domain.elems[tri][k])) bverts.push_back(domain.elems[tri][k]);
    const bool on_domain_boundary = preserve_boundary_verts && on_mesh_boundary;
    auto collapse_safe = [&](int li) {
        const int e = edge_ids[li];
        const int va = domain.edge2vert[e][0], vb = domain.edge2vert[e][1];
        for (const Elem& q : work.quads) {
            const bool ha = std::find(q.begin(), q.end(), va) != q.end();
            const bool hb = std::find(q.begin(), q.end(), vb) != q.end();
            if (ha && hb) return false;
        }
        return true;
    };
    if (!on_mesh_boundary && n_bdy >= 1) {
        const int eid = edge_ids[bdy_local[0]];
        auto np_id = edge_bisection(domain, work, tri, bdy_local[0]);
        if (np_id) split_opposing_tri(domain, eid, *np_id, tri);
    } else if (n_bdy == 0) {
        if (bverts.empty()) return std::nullopt;
        edge_insertion(domain, work, tri, bverts[0], log);
    } else if (on_mesh_boundary && (n_bdy == 2 || n_bdy == 3)) {
        if (refuse_boundary_merge) return false;
        if (bverts.empty()) return std::nullopt;
        edge_insertion(domain, work, tri, bverts[0], log);
    } else if (on_mesh_boundary && n_bdy == 1 && can_remove_edges && !on_domain_boundary &&
               collapse_safe(bdy_local[0])) {
        edge_removal(domain, work, tri, bdy_local[0]);
    } else if (on_mesh_boundary && n_bdy == 1) {
        if (!edge_bisection(domain, work, tri, bdy_local[0])) return std::nullopt;
    } else {
        return std::nullopt;
    }
    return true;
}

std::unordered_set<int> handle_isolated_tris(const std::vector<Tri3>& layer_conn,
                                             const std::vector<int>& layer_global_ids,
                                             const std::unordered_set<int>& consumed,
                                             const std::vector<Point>& pts, WorkingMesh& work) {
    std::vector<std::uint64_t> order;
    std::unordered_map<std::uint64_t, std::vector<int>> e2t;
    for (int i = 0; i < static_cast<int>(layer_conn.size()); ++i) {
        const int a = layer_conn[i][0], b = layer_conn[i][1], c = layer_conn[i][2];
        for (auto k : {pair_key(a, b), pair_key(b, c), pair_key(a, c)}) {
            if (!e2t.count(k)) order.push_back(k);
            e2t[k].push_back(i);
        }
    }
    std::unordered_map<int, std::vector<int>> adj;
    for (auto k : order) {
        const auto& t = e2t[k];
        if (t.size() == 2) {
            adj[t[0]].push_back(t[1]);
            adj[t[1]].push_back(t[0]);
        }
    }
    std::unordered_map<int, int> g2l;
    for (int i = 0; i < static_cast<int>(layer_global_ids.size()); ++i) g2l[layer_global_ids[i]] = i;
    std::unordered_set<int> local_consumed;
    for (int g : consumed) {
        auto it = g2l.find(g);
        if (it != g2l.end()) local_consumed.insert(it->second);
    }
    work.tris.emplace();
    for (const Tri3& t : layer_conn) work.tris->push_back(t);
    std::unordered_set<int> newly;
    const int n = static_cast<int>(layer_conn.size());
    for (int li = 0; li < n; ++li) {
        if (local_consumed.count(li)) continue;
        bool has_nb = false;
        for (int nb : adj[li]) has_nb = has_nb || !local_consumed.count(nb);
        if (has_nb) continue;
        walk_isolated_tri(work, li, pts, 4);
        const auto& tn = (*work.tris)[li];
        if (!tn) continue;
        const int a = (*tn)[0], b = (*tn)[1], c = (*tn)[2];
        std::vector<int> new_nbs;
        for (auto k : {pair_key(a, b), pair_key(b, c), pair_key(a, c)}) {
            auto it = e2t.find(k);
            if (it == e2t.end()) continue;
            for (int nb : it->second)
                if (nb != li && !local_consumed.count(nb)) new_nbs.push_back(nb);
        }
        if (new_nbs.empty()) continue;
        const int nb = new_nbs[0];
        if (!(*work.tris)[nb]) continue;
        const std::set<int> va((*work.tris)[li]->begin(), (*work.tris)[li]->end());
        const std::set<int> vb((*work.tris)[nb]->begin(), (*work.tris)[nb]->end());
        std::vector<int> shared, ua, ub;
        for (int x : va) (vb.count(x) ? shared : ua).push_back(x);
        for (int x : vb)
            if (!va.count(x)) ub.push_back(x);
        if (shared.size() != 2 || ua.empty() || ub.empty()) continue;
        work.add_quad({ua[0], shared[0], ub[0], shared[1]});
        local_consumed.insert(li);
        local_consumed.insert(nb);
        newly.insert(layer_global_ids[li]);
        newly.insert(layer_global_ids[nb]);
    }
    return newly;
}

}  // namespace quadmesh::detail

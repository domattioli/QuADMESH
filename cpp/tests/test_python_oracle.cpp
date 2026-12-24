// The layer sweep against the stored output of the Python sweep with
// convex_quads=False, element by element. Cases and their generator:
// tests/python_oracle/. tests/test_python_oracle.py checks that the stored
// output is still what Python gives.
#include <catch_amalgamated.hpp>

#include <algorithm>
#include <cmath>
#include <filesystem>
#include <vector>

#include "quadmesh/json.hpp"
#include "quadmesh/tri2quad.hpp"

using namespace quadmesh;
namespace fs = std::filesystem;

namespace {

std::vector<fs::path> case_files() {
    std::vector<fs::path> out;
    for (const auto& f : fs::directory_iterator(QUADMESH_ORACLE_CASES))
        if (f.path().extension() == ".json") out.push_back(f.path());
    std::sort(out.begin(), out.end());
    return out;
}

// Same options as STAGES in tests/python_oracle/oracle.py.
Tri2QuadOptions options_of(const std::string& stage) {
    Tri2QuadOptions o;
    if (stage == "match") {
        o.remove_boundary_tris = false;
    } else if (stage == "refuse") {
        o.refuse_boundary_merge = true;
    } else if (stage == "no_edge_removal") {
        o.can_remove_edges = false;
    } else if (stage == "flat_match") {
        o.remove_boundary_tris = false;
        o.point_insert = false;
    } else if (stage == "flat_squeeze") {
        o.minimize_boundary_change = false;
    } else if (stage != "core" && stage != "flat_core") {
        FAIL("stage without C++ options: " << stage);
    }
    return o;
}

}  // namespace

TEST_CASE("tri2quad gives the stored Python elements", "[tri2quad][oracle]") {
    const auto files = case_files();
    REQUIRE(files.size() >= 8);
    for (const fs::path& f : files) {
        const json::Value c = json::parse_file(f);
        std::vector<Point> pts;
        std::vector<Elem> tris;
        for (const auto& p : c["points"].arr) pts.push_back({p[0].as_double(), p[1].as_double(), 0.0});
        for (const auto& t : c["triangles"].as_int_matrix()) tris.push_back(make_tri(t[0], t[1], t[2]));
        for (const auto& [stage, want] : c["stages"].obj) {
            DYNAMIC_SECTION(f.stem().string() << " " << stage) {
                const bool layers = stage.rfind("flat", 0) != 0;
                const Mesh in(pts, tris, "oracle", MeshOptions{true, layers});
                const Mesh out = tri2quad(in, options_of(stage));
                std::vector<Elem> rows;
                for (const auto& r : want["elements"].as_int_matrix())
                    rows.push_back({r[0], r[1], r[2], r.size() == 4 ? r[3] : -1});
                REQUIRE(out.elems == rows);
                REQUIRE(out.points.size() == want["points"].size());
                double worst = 0.0;
                for (std::size_t v = 0; v < out.points.size(); ++v)
                    for (std::size_t k = 0; k < 2; ++k)
                        worst = std::max(worst, std::abs(out.points[v][k] - want["points"][v][k].as_double()));
                CHECK(worst <= 1e-12);
            }
        }
    }
}

"""Score the validity of converted meshes. Independent of quadmesh internals.

Work in progress: a measuring tool of the 2026-12-23 swarm, without tests.
Meshes: the four bundled with chilmesh, ``--rand N`` synthetic ones, and every
``.npz`` file (points and triangles) in the folder given with ``--corpus``.

python scripts/score_mesh_validity.py [--mode raw|full|fullpb|fan] [--names glob,...] [--rand N]
    [--corpus dir] [--json out] [--save dir]
python scripts/score_mesh_validity.py --compare before.json after.json
raw = tri2quad(mesh); full = run_pipeline(preserve_boundary=False); fullpb = run_pipeline(preserve_boundary=True); fan = fullpb + fan_valence4
Columns: nq quads, nt triangles, itri interior triangles, inv signed area<=0, noncvx quads with a corner
scaled Jacobian <= 1e-9 (inv included), low = 0<sj<0.2, sjmin, med median min-corner SJ, dbl directed edges used twice
(overlap), hang hanging nodes, loops boundary loops in/out, bvlost input boundary vertices lost, dA relative area
error against input, s seconds.
"""
import argparse, collections, fnmatch, glob, json, os, time, warnings
import numpy as np
CORPUS = None  # folder with extra .npz meshes, set by --corpus
DATA = ["Block_O.14", "annulus_200pts.fort.14", "donut_domain.fort.14", "structuredMesh1.14"]

def tri_corpus():
    out = {}
    for f in sorted(glob.glob(os.path.join(CORPUS, "*.npz"))) if CORPUS else []:
        out[os.path.basename(f)[:-4]] = f
    for d in DATA:
        out[d] = d
    return out

def load(name):
    """-> (points Nx2, tris Mx3)"""
    f = tri_corpus().get(name, name)
    if name.startswith("rand"):
        return rand_mesh(int(name[4:]))
    if f.endswith(".npz"):
        z = np.load(f)
        p = z["points"] if "points" in z.files else z["p"]
        t = z["elements"] if "elements" in z.files else z["t"]
        t = np.asarray(t, int)[:, :3]
    else:
        import importlib.resources as r
        from chilmesh import CHILmesh
        m = CHILmesh.read_from_fort14(str(r.files("chilmesh").joinpath("data", f)))
        p, t = np.asarray(m.points), np.asarray(m.connectivity_list, int)[:, :3]
    return np.asarray(p, float)[:, :2], t

def rand_mesh(seed):
    """Random annulus / channel / square domain, graded random Delaunay. Deterministic per seed."""
    from scipy.spatial import Delaunay
    g = np.random.default_rng(seed); kind = seed % 3
    n = int(g.integers(12, 60))
    if kind == 0:
        ri = g.uniform(.2, .6); a = np.linspace(0, 2*np.pi, n, endpoint=False); k = max(6, int(n*ri))
        b = np.linspace(0, 2*np.pi, k, endpoint=False)
        bd = np.r_[np.c_[np.cos(a), np.sin(a)], ri*np.c_[np.cos(b), np.sin(b)]]
        inside = lambda q, e: (np.hypot(*q.T) < 1-e) & (np.hypot(*q.T) > ri+e); area = np.pi*(1-ri*ri); lo, hi = -1, 1
        keep = lambda c: (np.hypot(*c.T) > ri*np.cos(np.pi/k)*.999)
    else:
        w = 1.0 if kind == 1 else g.uniform(.15, .4)
        nx, ny = n//2+2, max(2, int((n//2+2)*w))
        x, y = np.linspace(0, 1, nx), np.linspace(0, w, ny+1)
        bd = np.r_[np.c_[x, 0*x], np.c_[x, 0*x+w], np.c_[0*y[1:-1], y[1:-1]], np.c_[0*y[1:-1]+1, y[1:-1]]]
        inside = lambda q, e: (q[:, 0] > e) & (q[:, 0] < 1-e) & (q[:, 1] > e) & (q[:, 1] < w-e); area = w; lo, hi = 0, 1
        keep = lambda c: np.ones(len(c), bool)
    h = np.sqrt(area/ (n*n/12)); pts = [tuple(q) for q in bd]; tries = g.uniform(lo, hi, (6000, 2))
    if kind == 2: tries[:, 1] *= w
    tries = tries[inside(tries, .5*h)]
    P = np.array(pts); grade = g.uniform(0, .8)
    for q in tries:
        if np.min(np.hypot(*(P-q).T)) > h*(1-grade*abs(q[0])*.9): P = np.r_[P, [q]]
    d = Delaunay(P); t = d.simplices
    u, v, w3 = P[t[:, 0]], P[t[:, 1]], P[t[:, 2]]
    A = (v[:, 0]-u[:, 0])*(w3[:, 1]-u[:, 1])-(v[:, 1]-u[:, 1])*(w3[:, 0]-u[:, 0])
    ok = (np.abs(A) > 1e-9) & keep(P[t].mean(1)); t, A = t[ok].copy(), A[ok]
    t[A < 0] = t[A < 0][:, ::-1]
    used = np.unique(t); m = -np.ones(len(P), int); m[used] = np.arange(len(used))
    return P[used], m[t]

def rows(cl):
    out = []
    for r in np.asarray(cl):
        u = list(dict.fromkeys(int(x) for x in r if int(x) >= 0)); out.append(u)
    return out

def loops(el):
    d = collections.Counter((a, b) for r in el for a, b in zip(r, r[1:]+r[:1]))
    b = [e for e in d if (e[1], e[0]) not in d]
    par = {}
    def f(x):
        while par.setdefault(x, x) != x: par[x] = par[par[x]]; x = par[x]
        return x
    for a, c in b: par[f(a)] = f(c)
    return len({f(a) for a, _ in b}), b, d

def score(P0, T0, P, cl):
    P = np.asarray(P, float)[:, :2]; el = rows(cl); q = [r for r in el if len(r) == 4]; t = [r for r in el if len(r) == 3]
    bad = [r for r in el if len(r) not in (3, 4)]
    def area(r): x = P[r]; return .5*float(np.sum(x[:, 0]*np.roll(x[:, 1], -1)-np.roll(x[:, 0], -1)*x[:, 1]))
    A = np.array([area(r) for r in el])
    sj = []
    for r in q:
        x = P[r]; e = np.roll(x, -1, 0)-x; b = np.roll(e, 1, 0); L = np.hypot(*e.T)*np.hypot(*b.T)
        c = b[:, 0]*e[:, 1]-b[:, 1]*e[:, 0]; sj.append(float(np.min(np.where(L > 0, c/np.where(L > 0, L, 1), -1))))
    sj = np.array(sj) if sj else np.zeros(0)
    li, b0, _ = loops([list(map(int, r)) for r in T0]); lo, b1, d = loops(el)
    bs = {tuple(sorted(e)) for e in b1}
    itri = sum(1 for r in t if not any(tuple(sorted(e)) in bs for e in zip(r, r[1:]+r[:1])))
    A0 = float(np.sum([.5*((P0[r[1], 0]-P0[r[0], 0])*(P0[r[2], 1]-P0[r[0], 1])-(P0[r[1], 1]-P0[r[0], 1])*(P0[r[2], 0]-P0[r[0], 0])) for r in T0]))
    from scipy.spatial import cKDTree
    used = np.unique([v for r in el for v in r]); tr = cKDTree(P[used])
    bv = np.unique([v for e in b0 for v in e]); float(np.sqrt(abs(A0)/max(1, len(T0))))
    bvl = int(np.sum(tr.query(P0[bv])[0] > 1e-9*max(1, np.abs(P0).max())))
    hang = 0
    bvs = np.unique([v for e in b1 for v in e]); bt = cKDTree(P[bvs])
    for a, c in b1:
        x, y = P[a], P[c]; m, l = (x+y)/2, np.hypot(*(y-x))
        for i in bt.query_ball_point(m, l/2+1e-12):
            v = bvs[i]
            if v in (a, c): continue
            z = P[v]; cr = abs((y[0]-x[0])*(z[1]-x[1])-(y[1]-x[1])*(z[0]-x[0]))/max(l*l, 1e-300)
            if cr < 1e-9: hang += 1
    return dict(nv=int(len(used)), nq=len(q), nt=len(t), itri=itri, badrow=len(bad), inv=int(np.sum(A <= 0)), noncvx=int(np.sum(sj <= 1e-9)),
        low=int(np.sum((sj > 1e-9) & (sj < .2))), sjmin=round(float(sj.min()), 4) if len(sj) else None, med=round(float(np.median(sj)), 4) if len(sj) else None,
        dbl=sum(1 for v in d.values() if v > 1), hang=hang, loops=f"{li}/{lo}", bvlost=bvl, dA=float(f"{(A.sum()-A0)/A0:.2e}"))

def convert(P, T, mode, **kw):
    from chilmesh import CHILmesh
    from quadmesh import tri2quad
    from quadmesh.pipeline import run_pipeline
    m = CHILmesh(connectivity=T, points=np.c_[P, np.zeros(len(P))])
    if mode == "raw": return tri2quad(m, **kw)
    if mode == "full": return run_pipeline(m, preserve_boundary=False, **kw)
    if mode == "fullpb": return run_pipeline(m, preserve_boundary=True, **kw)
    if mode == "fan": return run_pipeline(m, preserve_boundary=True, fan_valence4=True, **kw)
    raise SystemExit(mode)

def compare(before, after):
    """Print the totals of two --json files and every mesh that got worse."""
    a, b = (json.load(open(p)) for p in (before, after))
    ks = ("nq", "nt", "itri", "inv", "noncvx", "low", "dbl", "hang", "bvlost")
    for tag, d in (("before", a), ("after", b)):
        print(f"{tag:7s}", {k: sum(v.get(k, 0) or 0 for v in d.values()) for k in ks}, len(d), "meshes")
    for n in b:
        if "error" in b[n]:
            print("error", n, b[n]["error"])
        elif n in a and "error" not in a[n]:
            for k in ks[1:]:
                if b[n][k] > a[n][k]:
                    print("worse", n, k, a[n][k], "->", b[n][k])


if __name__ == "__main__":
    a = argparse.ArgumentParser(); a.add_argument("--mode", default="full"); a.add_argument("--names", default="*"); a.add_argument("--rand", type=int, default=0)
    a.add_argument("--json"); a.add_argument("--save"); a.add_argument("--corpus"); a.add_argument("--compare", nargs=2)
    a = a.parse_args(); warnings.simplefilter("ignore"); CORPUS = a.corpus
    if a.compare: compare(*a.compare); raise SystemExit
    import quadmesh; print("quadmesh", os.path.dirname(quadmesh.__file__), "mode", a.mode)
    names = [n for n in tri_corpus() if any(fnmatch.fnmatch(n, g) for g in a.names.split(","))] + [f"rand{i}" for i in range(a.rand)]
    res = {}; hdr = None
    for n in names:
        P, T = load(n); t0 = time.time()
        try:
            o = convert(P, T, a.mode); r = score(P, T, o.points, o.connectivity_list); r["s"] = round(time.time()-t0, 1)
            if a.save: os.makedirs(a.save, exist_ok=True); np.savez(f"{a.save}/{n}.npz", points=o.points, connectivity=o.connectivity_list)
        except Exception as e:
            r = dict(error=f"{type(e).__name__}: {str(e)[:110]}")
        r["ntri_in"] = len(T); res[n] = r
        if "error" in r: print(f"{n:24s} {r['error']}"); continue
        if hdr is None: hdr = [k for k in r if k != "ntri_in"]; print(f"{'mesh':24s} "+" ".join(f"{k:>7s}" for k in hdr))
        print(f"{n:24s} "+" ".join(f"{str(r[k]):>7s}" for k in hdr), flush=True)
    ok = [r for r in res.values() if "error" not in r]
    print("TOTAL", {k: sum(r[k] for r in ok) for k in ("nq", "nt", "itri", "inv", "noncvx", "low", "dbl", "hang", "bvlost")}, "errors", len(res)-len(ok))
    if a.json: json.dump(res, open(a.json, "w"), indent=1)

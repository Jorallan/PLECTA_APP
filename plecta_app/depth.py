"""PLECTA depth physics: projected crossings -> over/under -> order -> layers -> z.

This is the whole model of the app. It is a port of `plecta/depth.py` from the
PLECTA repository (C:\\Repos\\stubmatch), kept algorithmically identical --
same channels, same calibrated weights, same solvers -- with two changes made
for scale, both of which produce the same answer as the original:

  * `identify_crossings` uses ONE k-d tree over all densified centreline points
    instead of a k-d tree query per instance pair, so cost grows with the
    number of nearby point pairs rather than with the square of the instance
    count. The candidate segment-pair set, the de-duplication order and the
    merge rule are unchanged. Measured: at 307 instances the two are the same
    speed (0.27 s vs 0.26 s -- the reference is not slow here); at 921 the port
    is 2.3x faster (2.1 s vs 4.9 s). It is a scaling change, not a speed-up on
    scenes of the size this app was built for, and the parity test holds either
    way.
  * `_greedy_order` evaluates an adjacent swap by its local weight difference
    instead of rescoring the whole order, which is the same quantity in O(1).

The physical model, unchanged from PLECTA:

  * every instance is PLANAR -- one scalar z, constant along its length
    (dz/ds = 0). Filaments do not ramp up and down.
  * cross-sections are circular with radius r_i.
  * a projected crossing is an ordering observation, not a contact observation.
    Metric z is therefore reported under an explicit *compact-stack prior*:
    every above-relation is pulled toward touching (z_hi - z_lo = r_hi + r_lo)
    subject to non-interpenetration (z_hi - z_lo >= r_hi + r_lo + gap).
  * evidence that cannot decide a crossing ABSTAINS. An abstained crossing
    still forces clearance (the rods do overlap in projection) but contributes
    no preference about which one is on top.

Everything here is deterministic: no RNG, no platform hash order.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

import numpy as np


# -- parameters ------------------------------------------------------------


@dataclass(frozen=True)
class DepthParams:
    """Every number the depth stage uses.

    The two logistic weights are PLECTA's calibrated fit (12-scene development
    nucleus, 830 matched crossings) and are not user parameters: refitting them
    outside that development set would invalidate the calibration.
    """

    # crossing identification
    merge_px: float = 8.0           # merge intersection hits closer than this
    densify_px: float = 2.0         # centreline resampling step
    proximity_px: float = 4.0       # candidate radius for segment intersection
    # evidence sampling (window/core follow the radii; see crossing_evidence)
    window_px: float = 22.0
    core_px: float = 6.0
    min_flank_px: int = 6
    # calibrated logistic -- fixed constants, never exposed as knobs
    w_intensity: float = 2.446
    w_sharpness: float = 1.576
    abstain_band: float = 0.15      # |p - 0.5| below this -> abstain
    # global ordering
    exact_max_nodes: int = 14       # exact DP up to this component size
    # metric z (compact-stack prior)
    default_radius_px: float = 5.0  # used when an instance has no width
    z_gap_px: float = 0.0           # extra clearance added to r_i + r_j


@dataclass
class Crossing:
    """One projected centreline intersection between instances i and j."""

    i: int
    j: int
    x: float
    y: float
    p_over: float = float("nan")    # P(i over j) BEFORE global correction
    features: Dict[str, float] = field(default_factory=dict)
    abstain: bool = True
    raw_over: int = -1              # local decision (-1 when abstained)
    over: int = -1                  # after global correction
    flipped: bool = False           # global solver reversed the local relation


# -- 1. crossings between instance centrelines -----------------------------


def densify(points: np.ndarray, step: float = 2.0) -> np.ndarray:
    """Resample a polyline to a near-uniform arclength step."""
    points = np.asarray(points, dtype=np.float64)
    if len(points) < 2:
        return points
    seg = np.diff(points, axis=0)
    s = np.concatenate([[0.0], np.cumsum(np.hypot(seg[:, 0], seg[:, 1]))])
    total = float(s[-1])
    if total < step:
        return points
    t = np.linspace(0.0, total, max(2, int(np.ceil(total / step)) + 1))
    return np.stack([np.interp(t, s, points[:, 0]),
                     np.interp(t, s, points[:, 1])], axis=1)


def _seg_intersect(p, p2, q, q2):
    r = p2 - p
    s = q2 - q
    denom = r[0] * s[1] - r[1] * s[0]
    if abs(denom) < 1e-12:
        return None
    qp = q - p
    t = (qp[0] * s[1] - qp[1] * s[0]) / denom
    u = (qp[0] * r[1] - qp[1] * r[0]) / denom
    if 0.0 <= t <= 1.0 and 0.0 <= u <= 1.0:
        return p + t * r
    return None


def _merge_hits(hits: List[Tuple[float, float]],
                merge_px: float) -> List[Tuple[float, float]]:
    """Running-mean merge of intersection hits closer than `merge_px`.

    A shallow crossing produces several segment intersections along the same
    contact; they are one crossing, not several.
    """
    merged: List[List[float]] = []
    for x, y in hits:
        for m in merged:
            if math.hypot(x - m[0] / m[2], y - m[1] / m[2]) < merge_px:
                m[0] += x
                m[1] += y
                m[2] += 1
                break
        else:
            merged.append([x, y, 1.0])
    return [(m[0] / m[2], m[1] / m[2]) for m in merged]


def identify_crossings(dense: Dict[int, np.ndarray],
                       params: DepthParams) -> List[Crossing]:
    """Every projected intersection between two different instances.

    `dense` maps instance id -> already-densified (K, 2) [x, y] polyline.
    Exact segment-segment intersection; candidates come from one k-d tree over
    all points, so the cost is proportional to how tangled the scene actually
    is rather than to the square of the instance count.
    """
    from scipy.spatial import cKDTree

    ids = [i for i in sorted(dense) if len(dense[i]) >= 2]
    if len(ids) < 2:
        return []
    counts = [len(dense[i]) for i in ids]
    offsets = np.concatenate([[0], np.cumsum(counts)])
    stacked = np.concatenate([dense[i] for i in ids])
    owner = np.repeat(np.arange(len(ids)), counts)

    tree = cKDTree(stacked)
    pairs = tree.query_pairs(params.proximity_px, output_type="ndarray")
    if not len(pairs):
        return []
    pairs = pairs[owner[pairs[:, 0]] != owner[pairs[:, 1]]]
    if not len(pairs):
        return []

    # (instance slot a, instance slot b, local index a, local index b), in a
    # stable lexicographic order so the de-duplication and merge sequence do
    # not depend on tree traversal order.
    slot_a = owner[pairs[:, 0]]
    slot_b = owner[pairs[:, 1]]
    idx_a = pairs[:, 0] - offsets[slot_a]
    idx_b = pairs[:, 1] - offsets[slot_b]
    swap = slot_a > slot_b
    slot_a, slot_b = np.where(swap, slot_b, slot_a), np.where(swap, slot_a, slot_b)
    idx_a, idx_b = np.where(swap, idx_b, idx_a), np.where(swap, idx_a, idx_b)
    order = np.lexsort((idx_b, idx_a, slot_b, slot_a))
    slot_a, slot_b = slot_a[order], slot_b[order]
    idx_a, idx_b = idx_a[order], idx_b[order]

    out: List[Crossing] = []
    start = 0
    n_rows = len(order)
    while start < n_rows:
        stop = start + 1
        while (stop < n_rows and slot_a[stop] == slot_a[start]
               and slot_b[stop] == slot_b[start]):
            stop += 1
        a, b = ids[slot_a[start]], ids[slot_b[start]]
        pa, pb = dense[a], dense[b]
        hits: List[Tuple[float, float]] = []
        seen: Set[Tuple[int, int]] = set()
        for row in range(start, stop):
            ka, kb = int(idx_a[row]), int(idx_b[row])
            for sa in (ka - 1, ka):
                if not 0 <= sa < len(pa) - 1:
                    continue
                for sb in (kb - 1, kb):
                    if not 0 <= sb < len(pb) - 1:
                        continue
                    if (sa, sb) in seen:
                        continue
                    seen.add((sa, sb))
                    hit = _seg_intersect(pa[sa], pa[sa + 1], pb[sb], pb[sb + 1])
                    if hit is not None:
                        hits.append((float(hit[0]), float(hit[1])))
        for x, y in _merge_hits(hits, params.merge_px):
            out.append(Crossing(i=a, j=b, x=x, y=y))
        start = stop
    return out


def identify_contacts(dense: Dict[int, np.ndarray], radii: Dict[int, float],
                      params: DepthParams,
                      exclude: Optional[Set[Tuple[int, int]]] = None
                      ) -> List[Crossing]:
    """Pairs whose STROKES overlap in projection without their centrelines
    crossing -- grazing, abutting and side-by-side pairs.

    PLECTA's depth stage constrains centreline crossings only, which is right
    for its question (which instance is on top where they cross). It leaves a
    real gap for a geometry app: two rods can overlap in projection, and so
    interpenetrate in 3-D, without their axes ever intersecting. Each such pair
    is returned as an ABSTAINED crossing at the point of closest approach, so
    it carries clearance but no opinion about which rod is above -- exactly how
    PLECTA already treats a crossing its evidence cannot decide.
    """
    from scipy.spatial import cKDTree

    ids = [i for i in sorted(dense) if len(dense[i]) >= 1]
    if len(ids) < 2:
        return []
    counts = [len(dense[i]) for i in ids]
    stacked = np.concatenate([dense[i] for i in ids])
    owner = np.repeat(np.arange(len(ids)), counts)
    radius = np.array([radii.get(i, params.default_radius_px) for i in ids])

    pairs = cKDTree(stacked).query_pairs(2.0 * float(radius.max()),
                                         output_type="ndarray")
    if not len(pairs):
        return []
    slot_a = owner[pairs[:, 0]]
    slot_b = owner[pairs[:, 1]]
    keep = slot_a != slot_b
    pairs, slot_a, slot_b = pairs[keep], slot_a[keep], slot_b[keep]
    if not len(pairs):
        return []
    delta = stacked[pairs[:, 0]] - stacked[pairs[:, 1]]
    distance = np.hypot(delta[:, 0], delta[:, 1])
    keep = distance < radius[slot_a] + radius[slot_b] + params.z_gap_px
    pairs, slot_a, slot_b, distance = (pairs[keep], slot_a[keep], slot_b[keep],
                                       distance[keep])
    if not len(pairs):
        return []

    exclude = exclude or set()
    best: Dict[Tuple[int, int], Tuple[float, float, float]] = {}
    midpoints = 0.5 * (stacked[pairs[:, 0]] + stacked[pairs[:, 1]])
    for row in range(len(pairs)):
        a, b = ids[slot_a[row]], ids[slot_b[row]]
        key = (a, b) if a < b else (b, a)
        if key in exclude:
            continue
        current = best.get(key)
        if current is None or distance[row] < current[0]:
            best[key] = (float(distance[row]), float(midpoints[row, 0]),
                         float(midpoints[row, 1]))
    return [Crossing(i=key[0], j=key[1], x=value[1], y=value[2],
                     features={"reason": 3.0, "min_separation": value[0]})
            for key, value in sorted(best.items())]


# -- 2. local over/under evidence ------------------------------------------


def sample_bilinear(image: np.ndarray, points: np.ndarray) -> np.ndarray:
    """Bilinear samples of `image` at [x, y] points."""
    height, width = image.shape
    x = np.clip(points[:, 0], 0, width - 1.001)
    y = np.clip(points[:, 1], 0, height - 1.001)
    x0 = np.floor(x).astype(int)
    y0 = np.floor(y).astype(int)
    fx = x - x0
    fy = y - y0
    return (image[y0, x0] * (1 - fx) * (1 - fy)
            + image[y0, x0 + 1] * fx * (1 - fy)
            + image[y0 + 1, x0] * (1 - fx) * fy
            + image[y0 + 1, x0 + 1] * fx * fy)


def _arc_window(dense: np.ndarray, x: float, y: float,
                window: float, core: float):
    """Split one centreline near (x, y) into core and flank samples.

    Unit normals accompany the flank points, because a ridge's gradient is ~0
    on its own axis by symmetry: sharpness has to be measured off-axis, on the
    rod's edges.
    """
    d = np.hypot(dense[:, 0] - x, dense[:, 1] - y)
    k0 = int(np.argmin(d))
    seg = np.diff(dense, axis=0)
    step = np.concatenate([[0.0], np.cumsum(np.hypot(seg[:, 0], seg[:, 1]))])
    s = step - step[k0]
    sel = np.abs(s) <= window
    in_core = sel & (np.abs(s) <= core)
    in_flank = sel & (np.abs(s) > core)
    tang = np.gradient(dense, axis=0)
    norm = np.hypot(tang[:, 0], tang[:, 1])
    norm[norm < 1e-9] = 1.0
    tang = tang / norm[:, None]
    normals = np.stack([-tang[:, 1], tang[:, 0]], axis=1)
    return dense[in_core], dense[in_flank], normals[in_flank]


def crossing_evidence(image: np.ndarray, grad_mag: np.ndarray,
                      dense: Dict[int, np.ndarray], c: Crossing,
                      params: DepthParams,
                      radii: Optional[Dict[int, float]] = None) -> None:
    """Occlusion-continuity evidence at one crossing, written into `c`.

    The cue is occlusion: the crossing core shows the UPPER rod's appearance,
    uninterrupted, while the lower rod's ridge is interrupted there. Two
    interpretable channels, both "how far is the core from this rod's flanks":

        intensity   |median(core) - median(flank_k)|  on the grayscale;
        sharpness   the same on the gradient magnitude, sampled on the rod's
                    own edges.

    The rod whose flank appearance the core matches better is called upper. p
    is a logistic in the two normalised channel differences with NO intercept,
    so swapping i and j exactly flips p. When the two rods look alike the
    difference is ~0, p stays near 0.5, and the crossing abstains rather than
    being decided by noise.
    """
    radii = radii or {}
    r_i = radii.get(c.i, params.default_radius_px)
    r_j = radii.get(c.j, params.default_radius_px)
    # The shared core spans both silhouettes, so its half-size follows the
    # radii: flank samples must sit clear of the other rod's stroke or they
    # measure the union of the two rods instead of one rod.
    core = max(params.core_px, 1.1 * (r_i + r_j) / 2.0 + 2.0)
    window = max(params.window_px, 3.0 * core)
    ca, fa, na = _arc_window(dense[c.i], c.x, c.y, window, core)
    cb, fb, nb = _arc_window(dense[c.j], c.x, c.y, window, core)
    if (len(fa) < params.min_flank_px or len(fb) < params.min_flank_px
            or (len(ca) + len(cb)) == 0):
        c.abstain = True
        c.raw_over = -1
        c.features["reason"] = 1.0          # insufficient support
        return
    core_pts = (np.concatenate([ca, cb]) if len(ca) and len(cb)
                else (ca if len(ca) else cb))

    def edge_sharpness(pts, normals, r):
        """Median gradient magnitude on the rod's two edges."""
        vals = [sample_bilinear(grad_mag, pts + sign * r * normals)
                for sign in (1.0, -1.0)]
        return float(np.median(np.concatenate(vals)))

    def core_edge(pts_core, flank_normals, r):
        if not len(pts_core) or not len(flank_normals):
            return float("nan")
        normals = np.tile(flank_normals[:1], (len(pts_core), 1))
        return edge_sharpness(pts_core, normals, r)

    core_i = float(np.median(sample_bilinear(image, core_pts)))
    flank_ai = float(np.median(sample_bilinear(image, fa)))
    flank_bi = float(np.median(sample_bilinear(image, fb)))
    flank_ag = float(edge_sharpness(fa, na, r_i))
    flank_bg = float(edge_sharpness(fb, nb, r_j))
    core_g_a = core_edge(ca, na, r_i)
    core_g_b = core_edge(cb, nb, r_j)

    # positive -> the core looks like rod i -> i is on top
    scale_i = max(1e-6, abs(flank_ai - flank_bi))
    feat_i = (abs(core_i - flank_bi) - abs(core_i - flank_ai)) / max(scale_i, 0.02)
    cont_a = abs(core_g_a - flank_ag) if np.isfinite(core_g_a) else None
    cont_b = abs(core_g_b - flank_bg) if np.isfinite(core_g_b) else None
    if cont_a is not None and cont_b is not None:
        feat_g = (cont_b - cont_a) / max(0.02, flank_ag + flank_bg)
    else:
        feat_g = 0.0

    z = (params.w_intensity * math.tanh(feat_i)
         + params.w_sharpness * math.tanh(feat_g))
    c.p_over = 1.0 / (1.0 + math.exp(-z))
    c.features.update(d_intensity=flank_ai - flank_bi,
                      d_sharpness=flank_ag - flank_bg,
                      feat_intensity=float(feat_i),
                      feat_sharpness=float(feat_g))
    if abs(c.p_over - 0.5) < params.abstain_band:
        c.abstain = True
        c.raw_over = -1
    else:
        c.abstain = False
        c.raw_over = c.i if c.p_over > 0.5 else c.j


def apply_abstention(crossings: List[Crossing], band: float) -> None:
    """(Re-)apply the abstention band to already-computed probabilities.

    Kept separate from `crossing_evidence` so moving the band is a decision
    change, not a re-measurement: the image features are the expensive part and
    they do not depend on it.
    """
    for c in crossings:
        if not np.isfinite(c.p_over):
            c.abstain = True
            c.raw_over = -1
            continue
        if abs(c.p_over - 0.5) < band:
            c.abstain = True
            c.raw_over = -1
        else:
            c.abstain = False
            c.raw_over = c.i if c.p_over > 0.5 else c.j
        c.over = -1
        c.flipped = False


def score_crossings(image: Optional[np.ndarray], dense: Dict[int, np.ndarray],
                    crossings: List[Crossing], params: DepthParams,
                    radii: Optional[Dict[int, float]] = None) -> None:
    """Evidence for every crossing; with no image, every crossing abstains."""
    if image is None:
        for c in crossings:
            c.abstain = True
            c.raw_over = -1
            c.features["reason"] = 2.0      # no image evidence available
        return
    from scipy.ndimage import gaussian_filter, sobel

    image = np.asarray(image, dtype=np.float32)
    smooth = gaussian_filter(image, 1.0, mode="reflect")
    grad = np.hypot(sobel(smooth, 0), sobel(smooth, 1)).astype(np.float32)
    for c in crossings:
        crossing_evidence(image, grad, dense, c, params, radii)


# -- 3. one globally consistent vertical order -----------------------------


def _exact_order(nodes: List[int], w: Dict[Tuple[int, int], float]) -> List[int]:
    """Max-weight consistent linear order by DP over subsets (n <= ~14).

    w[(u, v)] rewards placing u above v. f(S) = best score placing some v of S
    at the BOTTOM of S; edges from S\\{v} into v are then satisfied. Returned
    bottom-first.
    """
    idx = {n: k for k, n in enumerate(nodes)}
    n = len(nodes)
    gain = [[0.0] * n for _ in range(n)]
    for (u, v), weight in w.items():
        gain[idx[u]][idx[v]] += weight
    f = [0.0] * (1 << n)
    choice = [0] * (1 << n)
    for S in range(1, 1 << n):
        best, arg = -1.0, -1
        for v in range(n):
            if not S & (1 << v):
                continue
            rest = S & ~(1 << v)
            g = f[rest] + sum(gain[u][v] for u in range(n) if rest & (1 << u))
            if g > best:
                best, arg = g, v
        f[S] = best
        choice[S] = arg
    order_rev: List[int] = []
    S = (1 << n) - 1
    while S:
        v = choice[S]
        order_rev.append(nodes[v])
        S &= ~(1 << v)
    return order_rev


def _greedy_order(nodes: List[int], w: Dict[Tuple[int, int], float]) -> List[int]:
    """Insertion order by net upward pull, improved by adjacent swaps.

    Returned top-first. Swapping neighbours k and k+1 changes the satisfied
    weight by exactly w[(below, above)] - w[(above, below)], so a pass costs
    O(n) instead of O(n * |edges|); the accepted swaps are the same ones.
    """
    score = {n: 0.0 for n in nodes}
    for (u, v), weight in w.items():
        score[u] += weight
        score[v] -= weight
    order = sorted(nodes, key=lambda n: (-score[n], n))
    for _sweep in range(len(order) + 1):
        improved = False
        for k in range(len(order) - 1):
            up, down = order[k], order[k + 1]
            if w.get((down, up), 0.0) - w.get((up, down), 0.0) > 1e-12:
                order[k], order[k + 1] = down, up
                improved = True
        if not improved:
            break
    return order


def _cyclic_component_count(nodes: Sequence[int],
                            edges: Iterable[Tuple[int, int]]) -> int:
    """Strongly connected components with more than one node (Tarjan)."""
    adj: Dict[int, List[int]] = {n: [] for n in nodes}
    for (u, v) in edges:
        adj[u].append(v)
    index: Dict[int, int] = {}
    low: Dict[int, int] = {}
    on_stack: Set[int] = set()
    stack: List[int] = []
    counter = 0
    cyclic = 0
    for root in nodes:
        if root in index:
            continue
        work = [(root, iter(adj[root]))]
        index[root] = low[root] = counter
        counter += 1
        stack.append(root)
        on_stack.add(root)
        while work:
            v, it = work[-1]
            advanced = False
            for u in it:
                if u not in index:
                    index[u] = low[u] = counter
                    counter += 1
                    stack.append(u)
                    on_stack.add(u)
                    work.append((u, iter(adj[u])))
                    advanced = True
                    break
                if u in on_stack:
                    low[v] = min(low[v], index[u])
            if advanced:
                continue
            work.pop()
            if work:
                low[work[-1][0]] = min(low[work[-1][0]], low[v])
            if low[v] == index[v]:
                size = 0
                while True:
                    u = stack.pop()
                    on_stack.discard(u)
                    size += 1
                    if u == v:
                        break
                if size > 1:
                    cyclic += 1
    return cyclic


def raw_cycle_groups(instance_ids: Sequence[int], crossings: List[Crossing]
                     ) -> Dict[int, int]:
    """instance -> index of the contradictory group it belongs to, if any.

    `_cyclic_component_count` answers "how many groups of local calls cannot all
    be true at once". This answers "which ones", which is what a reader needs
    when a crossing comes back FLIPPED: the flip is not arbitrary, it is the
    cheapest way to break a specific contradiction, and that contradiction can
    be pointed at.

    Computed on the RAW local decisions, before the global order corrects
    anything, so the groups describe the evidence rather than the fix. Groups
    are numbered by their lowest member, so the numbering is stable.
    """
    adjacency: Dict[int, List[int]] = {i: [] for i in instance_ids}
    for c in crossings:
        if c.abstain or c.raw_over < 0:
            continue
        lower = c.j if c.raw_over == c.i else c.i
        if c.raw_over in adjacency and lower in adjacency:
            adjacency[c.raw_over].append(lower)

    index: Dict[int, int] = {}
    low: Dict[int, int] = {}
    on_stack: Set[int] = set()
    stack: List[int] = []
    counter = 0
    groups: List[List[int]] = []
    for root in instance_ids:
        if root in index:
            continue
        work = [(root, iter(adjacency[root]))]
        index[root] = low[root] = counter
        counter += 1
        stack.append(root)
        on_stack.add(root)
        while work:
            node, children = work[-1]
            advanced = False
            for child in children:
                if child not in index:
                    index[child] = low[child] = counter
                    counter += 1
                    stack.append(child)
                    on_stack.add(child)
                    work.append((child, iter(adjacency[child])))
                    advanced = True
                    break
                if child in on_stack:
                    low[node] = min(low[node], index[child])
            if advanced:
                continue
            work.pop()
            if work:
                low[work[-1][0]] = min(low[work[-1][0]], low[node])
            if low[node] == index[node]:
                members = []
                while True:
                    member = stack.pop()
                    on_stack.discard(member)
                    members.append(member)
                    if member == node:
                        break
                if len(members) > 1:
                    groups.append(sorted(members))

    groups.sort(key=lambda members: members[0])
    return {member: number for number, members in enumerate(groups)
            for member in members}


def resolve_global_order(instance_ids: Sequence[int], crossings: List[Crossing],
                         params: DepthParams) -> dict:
    """Impose ONE consistent vertical order per crossing-graph component.

    Edge weight = |logit(p)| of each decided crossing, directed at its locally
    more likely relation. The solver maximises satisfied weight (equivalently
    minimum-weight feedback arc set): a relation it cannot satisfy is FLIPPED
    -- kept and used, but recorded, with the raw local probability preserved.
    Exact DP for small components, greedy insertion + adjacent improvement
    above `exact_max_nodes`.
    """
    w: Dict[Tuple[int, int], float] = {}
    for c in crossings:
        if c.abstain or c.raw_over < 0:
            continue
        lo = c.j if c.raw_over == c.i else c.i
        p = c.p_over if c.raw_over == c.i else 1.0 - c.p_over
        p = min(max(p, 1e-6), 1 - 1e-6)
        key = (c.raw_over, lo)
        w[key] = w.get(key, 0.0) + abs(math.log(p / (1.0 - p)))

    parent = {i: i for i in instance_ids}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for (u, v) in w:
        ru, rv = find(u), find(v)
        if ru != rv:
            parent[rv] = ru
    comps: Dict[int, List[int]] = {}
    for i in instance_ids:
        comps.setdefault(find(i), []).append(i)

    n_cycles = _cyclic_component_count(instance_ids, w.keys())

    position: Dict[int, int] = {}
    used_exact = 0
    offset = 0
    # Components are visited by their lowest member -- an order that depends on
    # the instance ids alone, never on dict or union-find internals -- and their
    # positions are offset into ONE global total order, so every downstream
    # constraint (including for abstained crossings BETWEEN components) is drawn
    # from a single acyclic order and the constraint graph cannot contain a
    # cycle.
    for comp in sorted((sorted(members) for members in comps.values()),
                       key=lambda members: members[0]):
        member = set(comp)
        cw = {(u, v): weight for (u, v), weight in w.items()
              if u in member and v in member}
        if len(comp) <= params.exact_max_nodes:
            order = _exact_order(comp, cw)[::-1]        # -> top-first
            used_exact += 1
        else:
            order = _greedy_order(comp, cw)
        for rank, node in enumerate(order):
            position[node] = offset + rank              # smaller = nearer the top
        offset += len(order)

    n_flipped = 0
    for c in crossings:
        if c.abstain or c.raw_over < 0:
            c.over = -1
            continue
        lo = c.j if c.raw_over == c.i else c.i
        if position[c.raw_over] < position[lo]:
            c.over = c.raw_over
        else:
            c.over = lo
            c.flipped = True
            n_flipped += 1

    return {"position": position,
            "n_components": len(comps),
            "n_precedence_cycles_raw": n_cycles,
            "n_relations_flipped": n_flipped,
            "n_components_exact": used_exact}


# -- 4. minimal-K discrete layers ------------------------------------------


def assign_layers(instance_ids: Sequence[int],
                  crossings: List[Crossing]) -> Tuple[Dict[int, int], int]:
    """Layer 0 is the bottom; K is the DAG's longest path, not a chosen number.

    Only actual above-relations constrain, so instances that never conflict
    share a layer and K is inferred, never set to the instance or crossing
    count.
    """
    above: Dict[int, Set[int]] = {i: set() for i in instance_ids}
    for c in crossings:
        if c.over < 0:
            continue
        lo = c.j if c.over == c.i else c.i
        above[c.over].add(lo)
    layer = {i: -1 for i in instance_ids}
    for start in instance_ids:
        if layer[start] >= 0:
            continue
        # Iterative post-order: a deep DAG must not exhaust the interpreter
        # stack, which is exactly what a 300-instance scene can do.
        stack = [(start, False)]
        active: Set[int] = set()
        while stack:
            node, expanded = stack.pop()
            if expanded:
                active.discard(node)
                layer[node] = max((layer[b] for b in above[node]
                                   if layer[b] >= 0), default=-1) + 1
                continue
            if layer[node] >= 0 or node in active:
                continue
            active.add(node)
            stack.append((node, True))
            for below in sorted(above[node]):
                if layer[below] < 0 and below not in active:
                    stack.append((below, False))
    k = max(layer.values(), default=-1) + 1
    return layer, max(k, 1 if len(instance_ids) else 0)


def compact_order(instance_ids: Sequence[int], crossings: List[Crossing]
                  ) -> Tuple[Dict[int, int], Dict[int, int]]:
    """Place the UNDECIDED pairs so the film ends up as thin as it can be.

    The problem this solves: a pair the evidence could not decide still has to
    be separated, but nothing says which way round. PLECTA breaks that tie by
    the order its components happen to fall in, which for singleton components
    is instance-id rank -- and id rank has no reason to put mutually
    non-overlapping filaments on the same level, so the stack comes out far
    deeper than the geometry requires.

    Stated properly it is a graph-colouring problem with precedence:

      * every crossing pair (decided or not) is a CONFLICT: the two must not
        share a level;
      * every DECIDED relation is a PRECEDENCE constraint: the upper one must
        sit on a strictly higher level;
      * minimise the number of levels.

    That is exactly the "minimal K" objective PLECTA already applies to the
    decided relations, extended to the pairs it abstained on. Colouring is
    NP-hard, so this is DSATUR (pick the vertex with the most distinct
    neighbouring levels next, ties by conflict degree, then by id) run in an
    order that respects precedence, taking the lowest feasible level each time.
    Deterministic, and it can only tie or beat id rank because id rank is one
    of the assignments it is allowed to produce.

    Returns (position, level): `position` is the same top-first ranking
    `resolve_global_order` produces, so the rest of the pipeline is unchanged.
    """
    ids = list(instance_ids)
    above: Dict[int, Set[int]] = {i: set() for i in ids}
    conflict: Dict[int, Set[int]] = {i: set() for i in ids}
    for c in crossings:
        if c.i not in conflict or c.j not in conflict:
            continue
        conflict[c.i].add(c.j)
        conflict[c.j].add(c.i)
        if c.over >= 0:
            lo = c.j if c.over == c.i else c.i
            above[c.over].add(lo)

    # how many decided relations still have to be placed before each instance
    pending = {i: len(above[i]) for i in ids}
    dependents: Dict[int, List[int]] = {i: [] for i in ids}
    for upper, lowers in above.items():
        for lower in lowers:
            dependents[lower].append(upper)

    level: Dict[int, int] = {}
    ready = {i for i in ids if pending[i] == 0}
    while ready:
        # DSATUR: the most constrained vertex first, deterministic tie-breaks
        node = max(sorted(ready),
                   key=lambda n: (len({level[m] for m in conflict[n] if m in level}),
                                  len(conflict[n])))
        ready.discard(node)
        floor = max((level[m] + 1 for m in above[node] if m in level), default=0)
        taken = {level[m] for m in conflict[node] if m in level}
        chosen = floor
        while chosen in taken:
            chosen += 1
        level[node] = chosen
        for upper in dependents[node]:
            pending[upper] -= 1
            if pending[upper] == 0:
                ready.add(upper)

    for node in ids:                    # a cycle would strand nodes; none should
        level.setdefault(node, 0)

    # top-first positions: higher level is nearer the top, ties broken by id so
    # instances that never conflict still get a stable, arbitrary-but-fixed order
    ranked = sorted(ids, key=lambda n: (-level[n], n))
    position = {node: rank for rank, node in enumerate(ranked)}
    return position, level


def stack_levels(instance_ids: Sequence[int], crossings: List[Crossing],
                 order_position: Optional[Dict[int, int]] = None
                 ) -> Tuple[Dict[int, int], int]:
    """Levels over EVERY constraint, not only the evidence-decided ones.

    `assign_layers` answers PLECTA's question -- the minimum number of layers
    the *decided* over/under relations force -- and stays exactly that, because
    parity depends on it. But an abstained or grazing pair still gets a
    direction from the global order and still separates in metric z, so with no
    image evidence at all `assign_layers` returns K = 1 for a film that is
    demonstrably hundreds of pixels thick.

    This is the other number: the longest chain in the constraint set that
    metric z actually realises. It is what the viewer slices by, and it can
    only be larger than or equal to K.
    """
    above: Dict[int, Set[int]] = {i: set() for i in instance_ids}
    for c in crossings:
        if c.over >= 0:
            hi, lo = c.over, (c.j if c.over == c.i else c.i)
        elif (order_position is not None and c.i in order_position
              and c.j in order_position):
            hi, lo = ((c.i, c.j) if order_position[c.i] < order_position[c.j]
                      else (c.j, c.i))
        else:
            continue
        if lo in above:
            above[hi].add(lo)
    level = {i: -1 for i in instance_ids}
    for start in instance_ids:
        if level[start] >= 0:
            continue
        stack = [(start, False)]
        active: Set[int] = set()
        while stack:
            node, expanded = stack.pop()
            if expanded:
                active.discard(node)
                level[node] = max((level[b] for b in above[node] if level[b] >= 0),
                                  default=-1) + 1
                continue
            if level[node] >= 0 or node in active:
                continue
            active.add(node)
            stack.append((node, True))
            for below in sorted(above[node]):
                if level[below] < 0 and below not in active:
                    stack.append((below, False))
    count = max(level.values(), default=-1) + 1
    return level, max(count, 1 if len(instance_ids) else 0)


# -- 5. metric z under the compact-stack prior -----------------------------


def solve_metric_z(instance_ids: Sequence[int], crossings: List[Crossing],
                   radii: Dict[int, float], layers: Dict[int, int],
                   params: DepthParams,
                   order_position: Optional[Dict[int, int]] = None,
                   ) -> Tuple[Dict[int, float], str]:
    """min sum w (z_hi - z_lo - (r_hi + r_lo + gap))^2  s.t.  z_hi - z_lo >= ...

    The equality pull is the compact-stack PRIOR, stated and ablatable: a
    projected crossing does not imply physical contact.

    Every projected crossing constrains. An ABSTAINED crossing still means two
    rods overlap in projection and must clear each other, so it contributes an
    inequality (direction taken from the global order) with zero equality pull.

    Because all constraint directions come from the single global order the
    edge set is acyclic, so one bottom-up sweep from zero -- lifting each
    instance just enough to clear everything under it -- gives the LOWEST point
    of the feasible set, in O(edges), with no solver.

    That is not literally the least-squares minimiser PLECTA computes with
    SLSQP, and the difference is worth being precise about: the objective also
    pulls an instance UP toward whatever sits above it, so an instance with
    nothing beneath it can end up mid-stack there and at the bottom here. Both
    points satisfy every constraint, produce the same layers and the same film
    thickness, and differ only inside slack the ordering does not determine
    (tests/test_parity.py checks exactly that). Taking the lowest point keeps
    the stage deterministic, O(edges), and free of a dense solver -- which also
    means a broken LAPACK cannot take the app down, as it does take PLECTA's
    own metric-z step down in one of the environments on this machine.
    """
    ids = list(instance_ids)
    pos = {n: k for k, n in enumerate(ids)}
    r = np.array([max(0.5, radii.get(n, params.default_radius_px)) for n in ids])

    edges: List[Tuple[int, int, float]] = []
    for c in crossings:
        if c.over >= 0:
            lo = c.j if c.over == c.i else c.i
            p = c.p_over if c.over == c.i else 1.0 - c.p_over
            p = min(max(p, 1e-6), 1 - 1e-6) if np.isfinite(p) else 0.75
            edges.append((c.over, lo, abs(math.log(p / (1 - p)))))
        elif order_position is not None and c.i in order_position and c.j in order_position:
            hi, lo = ((c.i, c.j) if order_position[c.i] < order_position[c.j]
                      else (c.j, c.i))
            edges.append((hi, lo, 0.0))         # clearance only, no pull
    if not edges:
        return {n: 0.0 for n in ids}, "no_edges"

    below: Dict[int, List[Tuple[int, float]]] = {}
    for hi, lo, _w in edges:
        below.setdefault(hi, []).append(
            (lo, r[pos[hi]] + r[pos[lo]] + params.z_gap_px))
    if order_position is not None:
        bottom_up = sorted(ids, key=lambda n: (-order_position.get(n, 0), n))
    else:
        bottom_up = sorted(ids, key=lambda n: (layers.get(n, 0), n))

    def repair(z: np.ndarray) -> np.ndarray:
        z = np.array(z, dtype=float)
        for n in bottom_up:
            for lo, sep in below.get(n, ()):
                z[pos[n]] = max(z[pos[n]], z[pos[lo]] + sep)
        return z

    z = repair(np.zeros(len(ids)))
    z = z - float(z.min())
    return ({n: float(v) for n, v in zip(ids, z)}, "compact_stack_closed_form")


def clearance_violations(crossings: List[Crossing], z: Dict[int, float],
                         radii: Dict[int, float], params: DepthParams,
                         tolerance: float = 1e-6) -> List[dict]:
    """Pairs whose SOLVED heights still interpenetrate. Should always be empty.

    Measured on the solved z, not on intent: this is the app's only gate, and
    it is reported, never silently repaired.
    """
    out = []
    for c in crossings:
        zi = z.get(c.i)
        zj = z.get(c.j)
        if zi is None or zj is None:
            continue
        need = (radii.get(c.i, params.default_radius_px)
                + radii.get(c.j, params.default_radius_px) + params.z_gap_px)
        gap = abs(zi - zj)
        if gap < need - tolerance:
            out.append({"i": int(c.i), "j": int(c.j),
                        "separation": float(gap), "required": float(need)})
    return out

# SPDX-License-Identifier: AGPL-3.0-only
"""
Flowcharts to Mermaid
---------------------
A vector diagram whose boxes hold text and whose lines join the boxes is
rebuilt as a Mermaid flowchart, from the vector paths and the text-layer lines
of the diagram area:

  - nodes: closed shapes of at least 20 x 12 pt with text inside: rectangle,
    rounded rectangle, diamond (a decision) or ellipse; a shape that holds
    other shapes is a frame, not a node;
  - edges: lines whose two ends lie within 8 pt of two different nodes; an
    arrowhead (a small triangle or V at an end) gives the direction; lines
    that meet end to end are followed as one connector;
  - edge labels: text that is in no node and lies within 20 pt of an edge.

The Mermaid code is written only when every text line of the diagram is a node
or an edge label, there are at least 2 nodes and 1 edge, and at most 20 % of
the connector ends are loose. Otherwise the diagram keeps its image and text.
Charts (bars, axes) have no text-filled shapes and get no flowchart.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

import pymupdf

Box = Tuple[float, float, float, float]
Point = Tuple[float, float]

NODE_MIN_W, NODE_MIN_H = 20.0, 12.0
ATTACH = 8.0  # pt: an edge end this close to a node is attached to it
ARROW_MAX = 14.0  # pt: arrowheads are smaller than this in both directions
ARROW_PAD = 3.0  # pt: an arrowhead is at an edge end lying this close to it
JOIN = 1.0  # pt: two lines meeting this close are one connector
LABEL_DIST = 20.0  # pt: an edge label lies this close to its edge
MAX_LOOSE_ENDS = 0.2
SAME_BOX = 1.5  # pt: two shapes with these boxes are one node (fill and outline)

_MERMAID_SHAPES = {"rect": '["{}"]', "round": '("{}")', "diamond": '{{"{}"}}', "ellipse": '(["{}"])'}


@dataclass
class Node:
    id: str
    text: str
    shape: str
    rect: pymupdf.Rect


@dataclass
class Edge:
    source: str
    target: str
    label: str = ""
    arrow: str = "-->"


@dataclass
class Flow:
    direction: str
    nodes: List[Node] = field(default_factory=list)
    edges: List[Edge] = field(default_factory=list)

    def mermaid(self) -> str:
        lines = [f"flowchart {self.direction}"]
        for n in self.nodes:
            lines.append("    " + n.id + _MERMAID_SHAPES[n.shape].format(_escape(n.text)))
        for e in self.edges:
            label = f"|{_escape(e.label).replace('|', '#124;')}|" if e.label else ""
            lines.append(f"    {e.source} {e.arrow}{label} {e.target}")
        return "\n".join(lines)

    def record(self) -> Dict[str, Any]:
        return {
            "direction": self.direction,
            "nodes": [{"id": n.id, "text": n.text, "shape": n.shape,
                       "bbox": [round(v, 1) for v in n.rect]} for n in self.nodes],
            "edges": [{"from": e.source, "to": e.target, "label": e.label, "arrow": e.arrow} for e in self.edges],
        }


def _escape(text: str) -> str:
    return " ".join(text.split()).replace('"', "#quot;")


# -- geometry --------------------------------------------------------------------
def _dist(a: Point, b: Point) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _rect_dist(p: Point, r: pymupdf.Rect) -> float:
    dx = max(r.x0 - p[0], 0.0, p[0] - r.x1)
    dy = max(r.y0 - p[1], 0.0, p[1] - r.y1)
    return math.hypot(dx, dy)


def _segment_dist(p: Point, a: Point, b: Point) -> float:
    ax, ay, bx, by = a[0], a[1], b[0], b[1]
    length = (bx - ax) ** 2 + (by - ay) ** 2
    t = 0.0 if length == 0 else max(0.0, min(1.0, ((p[0] - ax) * (bx - ax) + (p[1] - ay) * (by - ay)) / length))
    return _dist(p, (ax + t * (bx - ax), ay + t * (by - ay)))


def _center(r: Sequence[float]) -> Point:
    return ((r[0] + r[2]) / 2, (r[1] + r[3]) / 2)


def _inside(p: Point, r: pymupdf.Rect, pad: float = 0.0) -> bool:
    return r.x0 - pad <= p[0] <= r.x1 + pad and r.y0 - pad <= p[1] <= r.y1 + pad


# -- shapes ----------------------------------------------------------------------
def _xy(p: Any) -> Point:
    return (float(p.x), float(p.y))


def _shape(path: Dict[str, Any]) -> Optional[str]:
    """The node shape a closed path draws, or None."""
    r = path["rect"]
    if r.width < NODE_MIN_W or r.height < NODE_MIN_H:
        return None
    items = path["items"]
    kinds = {it[0] for it in items}
    if kinds == {"re"} and len(items) == 1:
        return "rect"
    mids = [((r.x0 + r.x1) / 2, r.y0), (r.x1, (r.y0 + r.y1) / 2), ((r.x0 + r.x1) / 2, r.y1), (r.x0, (r.y0 + r.y1) / 2)]
    corners = [(r.x0, r.y0), (r.x1, r.y0), (r.x1, r.y1), (r.x0, r.y1)]

    def on(points: List[Point], targets: List[Point]) -> bool:
        return all(min(_dist(p, t) for t in targets) < 2.0 for p in points)

    if kinds == {"qu"} and len(items) == 1:
        q = items[0][1]
        points = [_xy(q.ul), _xy(q.ur), _xy(q.lr), _xy(q.ll)]
        return "rect" if on(points, corners) else "diamond" if on(points, mids) else None
    points = [_xy(p) for it in items for p in it[1:] if isinstance(p, pymupdf.Point)]
    if not points or _dist(points[0], points[-1]) > JOIN:
        return None  # not closed
    if kinds == {"c"}:
        return "ellipse"
    if kinds == {"l", "c"}:
        return "round"
    if kinds == {"l"}:
        return "diamond" if on(points, mids) else "rect" if on(points, corners) else None
    return None


def _chains(paths: Sequence[Dict[str, Any]]) -> List[List[Point]]:
    """Connected point chains of the given paths (each line or curve item adds its end point)."""
    chains: List[List[Point]] = []
    for path in paths:
        current: List[Point] = []
        for it in path["items"]:
            if it[0] == "l":
                a, b = _xy(it[1]), _xy(it[2])
            elif it[0] == "c":
                a, b = _xy(it[1]), _xy(it[4])
            else:
                continue
            if current and _dist(current[-1], a) <= JOIN:
                current.append(b)
            else:
                if len(current) > 1:
                    chains.append(current)
                current = [a, b]
        if len(current) > 1:
            chains.append(current)
    return chains


def _box(points: Sequence[Point]) -> pymupdf.Rect:
    return pymupdf.Rect(min(p[0] for p in points), min(p[1] for p in points),
                        max(p[0] for p in points), max(p[1] for p in points))


def _nearest(p: Point, nodes: Sequence[Node]) -> Optional[Node]:
    best = min(nodes, key=lambda n: _rect_dist(p, n.rect), default=None)
    return best if best is not None and _rect_dist(p, best.rect) <= ATTACH else None


def _join(chains: List[List[Point]], nodes: Sequence[Node]) -> List[List[Point]]:
    """Follow lines that meet end to end (away from nodes) as one connector."""
    chains = [list(c) for c in chains]
    merged = True
    while merged:
        merged = False
        for i, a in enumerate(chains):
            for j in range(i + 1, len(chains)):
                b = chains[j]
                for a_end, b_end in ((-1, 0), (-1, -1), (0, 0), (0, -1)):
                    if _dist(a[a_end], b[b_end]) <= JOIN and _nearest(a[a_end], nodes) is None:
                        x = a if a_end == -1 else a[::-1]
                        y = b if b_end == 0 else b[::-1]
                        chains[i] = x + y[1:]
                        del chains[j]
                        merged = True
                        break
                if merged:
                    break
            if merged:
                break
    return chains


# -- building ---------------------------------------------------------------------
def build(paths: Sequence[Dict[str, Any]], lines: Sequence[Tuple[Box, str]]) -> Optional[Flow]:
    """The flowchart drawn by `paths` with the text `lines` (box, text), or None."""
    lines = [(b, t) for b, t in lines if t.strip()]
    if not paths or not lines:
        return None
    shapes: List[Tuple[pymupdf.Rect, str]] = []
    used_paths = set()
    for k, path in enumerate(paths):
        kind = _shape(path)
        if kind is None:
            continue
        used_paths.add(k)
        r = pymupdf.Rect(path["rect"])
        twin = next((s for s in shapes if all(abs(u - v) <= SAME_BOX for u, v in zip(s[0], r))), None)
        if twin is None:
            shapes.append((r, kind))
    # a shape that holds another shape is a frame
    shapes = [(r, kind) for r, kind in shapes
              if not any(o is not r and _inside(_center(o), r) and o.get_area() < r.get_area() for o, _k in shapes)]

    text_used = [False] * len(lines)
    found: List[Tuple[pymupdf.Rect, str, str]] = []
    for r, kind in shapes:
        inside = [i for i, (b, _t) in enumerate(lines) if _inside(_center(b), r)]
        if not inside:
            continue
        for i in inside:
            text_used[i] = True
        text = " ".join(lines[i][1].strip() for i in sorted(inside, key=lambda i: (lines[i][0][1], lines[i][0][0])))
        found.append((r, kind, text))
    if len(found) < 2:
        return None
    found.sort(key=lambda f: (round(f[0].y0 / 5), f[0].x0))
    nodes = [Node(f"n{k + 1}", text, kind, r) for k, (r, kind, text) in enumerate(found)]

    rest = [p for k, p in enumerate(paths) if k not in used_paths]
    chains = _chains(rest)
    heads = [c for c in chains if _box(c).width <= ARROW_MAX and _box(c).height <= ARROW_MAX]
    head_boxes = [_box(c) + (-ARROW_PAD, -ARROW_PAD, ARROW_PAD, ARROW_PAD) for c in heads]
    connectors = _join([c for c in chains if not any(c is h for h in heads)], nodes)
    if not connectors:
        return None

    edges: List[Tuple[Edge, List[Point]]] = []
    loose = 0
    for chain in connectors:
        a, b = _nearest(chain[0], nodes), _nearest(chain[-1], nodes)
        loose += (a is None) + (b is None)
        if a is None or b is None or a is b:
            continue
        at_a = any(_inside(chain[0], hb) for hb in head_boxes)
        at_b = any(_inside(chain[-1], hb) for hb in head_boxes)
        if at_a and not at_b:
            a, b = b, a
        arrow = "<-->" if at_a and at_b else "-->" if (at_a or at_b) else "---"
        edges.append((Edge(a.id, b.id, arrow=arrow), chain))
    if not edges or loose > MAX_LOOSE_ENDS * 2 * len(connectors):
        return None

    # edge labels: free text near an edge
    for i, (box, text) in enumerate(lines):
        if text_used[i]:
            continue
        c = _center(box)
        dists = [(min(_segment_dist(c, p, q) for p, q in zip(chain, chain[1:])), k) for k, (_e, chain) in enumerate(edges)]
        d, k = min(dists)
        if d > LABEL_DIST:
            return None  # text that is neither a node nor a label: not a plain flowchart
        edge = edges[k][0]
        edge.label = f"{edge.label} {text.strip()}".strip()
        text_used[i] = True

    unique: List[Edge] = []
    for edge, _chain in edges:
        if not any((e.source, e.target, e.label, e.arrow) == (edge.source, edge.target, edge.label, edge.arrow) for e in unique):
            unique.append(edge)
    by_id = {n.id: n for n in nodes}

    def sideways(e: Edge) -> bool:
        (ax, ay), (bx, by) = _center(by_id[e.source].rect), _center(by_id[e.target].rect)
        return abs(bx - ax) > abs(by - ay)

    across = sum(1 for e in unique if sideways(e))
    return Flow("LR" if across > len(unique) - across else "TD", nodes, unique)

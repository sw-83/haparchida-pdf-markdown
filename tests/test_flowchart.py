# SPDX-License-Identifier: AGPL-3.0-only
import json
import re
import tempfile
import unittest
from pathlib import Path

import fixtures
from pdf_markdown.converter import convert_many

_NODE_RE = re.compile(r'^\s*(n\d+)\W*"([^"]*)"')
_EDGE_RE = re.compile(r"^\s*(n\d+)\s+(-->|---|<-->)(?:\|([^|]*)\|)?\s+(n\d+)\s*$")


def parse(mermaid):
    """(direction, {label: shape line}, {(from, to, edge label)}) of a Mermaid flowchart."""
    lines = mermaid.strip().splitlines()
    names, shapes, edges = {}, {}, set()
    for line in lines[1:]:
        node, edge = _NODE_RE.match(line), _EDGE_RE.match(line)
        if edge:
            edges.add((edge.group(1), edge.group(4), edge.group(3) or "", edge.group(2)))
        elif node:
            names[node.group(1)] = node.group(2)
            shapes[node.group(2)] = line.strip()
    named = {(names[a], names[b], label, arrow) for a, b, label, arrow in edges}
    return lines[0].strip(), shapes, named


class FlowchartTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        root = Path(cls._tmp.name)
        inp = root / "in"
        fixtures.make_flowchart_pdf(inp / "flow.pdf")
        fixtures.make_diagram_pdf(inp / "chain.pdf")
        fixtures.make_bar_chart_pdf(inp / "bars.pdf")
        cls.out = root / "out"
        with fixtures.quiet():
            convert_many([str(inp)], str(cls.out))

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def note(self, slug):
        return (self.out / slug / f"{slug}.md").read_text(encoding="utf-8")

    def mermaid(self, slug):
        found = re.findall(r"```mermaid\n(.*?)```", self.note(slug), flags=re.S)
        return found[0] if found else None

    def diagrams(self, slug):
        record = json.loads((self.out / slug / f"{slug}.json").read_text(encoding="utf-8"))
        return [i for i in record["items"] if i["kind"] == "diagram"]

    def test_decision_flowchart_becomes_mermaid(self):
        direction, shapes, edges = parse(self.mermaid("flow"))
        self.assertEqual(direction, "flowchart TD")
        self.assertEqual(edges, {
            ("Start", "Check plans", "", "-->"),
            ("Check plans", "Complete?", "", "-->"),
            ("Complete?", "Issue permit", "yes", "-->"),
            ("Complete?", "Request documents", "no", "-->"),
            ("Request documents", "Check plans", "", "-->"),
        })
        self.assertIn('{"Complete?"}', shapes["Complete?"])
        self.assertIn('(["Start"])', shapes["Start"])
        self.assertIn('["Issue permit"]', shapes["Issue permit"])
        (item,) = self.diagrams("flow")
        self.assertEqual((len(item["flowchart"]["nodes"]), len(item["flowchart"]["edges"])), (5, 5))

    def test_a_chain_of_boxes_reads_left_to_right(self):
        direction, _shapes, edges = parse(self.mermaid("chain"))
        self.assertEqual(direction, "flowchart LR")
        labels = fixtures.FLOW_LABELS
        self.assertEqual(edges, {(labels[0], labels[1], "", "-->"), (labels[1], labels[2], "", "-->")})

    def test_a_bar_chart_gets_no_flowchart(self):
        self.assertIsNone(self.mermaid("bars"))
        (item,) = self.diagrams("bars")
        self.assertNotIn("flowchart", item)
        self.assertIn("North", self.note("bars"))


if __name__ == "__main__":
    unittest.main()

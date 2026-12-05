# SPDX-License-Identifier: AGPL-3.0-only
"""Optional 'related' links from local embeddings (a mock embedding server on loopback)."""
import csv
import hashlib
import json
import math
import re
import socket
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pymupdf

import fixtures
from pdf_markdown.cli import main as cli_main
from pdf_markdown.converter import LOG_NAME, convert_many
from pdf_markdown.llm import LocalEndpointError
from pdf_markdown.related import related_edges

FACADE_A = (
    "The facade of the north wing gets new windows with triple glazing. The window frames are oak, "
    "the sills are stone, and the facade insulation is renewed behind the cladding before the windows go in."
)
FACADE_B = (
    "New windows with triple glazing go into the north facade. The facade cladding is removed, the insulation "
    "behind it is renewed, and oak window frames with stone sills are set before the cladding returns."
)
SOUP = (
    "Slice two onions and a carrot, fry them in butter until soft, add lentils, cumin and stock, "
    "simmer the soup for forty minutes, then season it with lemon, salt and pepper and serve it warm."
)


def _vector(text, dims=256):
    v = [0.0] * dims
    for word in re.findall(r"[a-z]+", text.lower()):
        v[int(hashlib.md5(word.encode()).hexdigest(), 16) % dims] += 1.0
    norm = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / norm for x in v]


class _Embeddings(BaseHTTPRequestHandler):
    counts = {"texts": 0}

    def log_message(self, *args):
        pass

    def _send(self, payload):
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.endswith("/models"):
            self._send({"data": [{"id": "chat-model"}, {"id": "text-embedding-test"}]})
        elif self.path.endswith("/api/tags"):
            self._send({"models": [{"name": "llama3"}, {"name": "nomic-embed-text"}]})
        else:
            self.send_error(404)

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        texts = payload["input"] if isinstance(payload["input"], list) else [payload["input"]]
        type(self).counts["texts"] += len(texts)
        vectors = [_vector(t) for t in texts]
        if self.path.endswith("/embeddings"):
            self._send({"data": [{"index": i, "embedding": v} for i, v in enumerate(vectors)]})
        elif self.path.endswith("/api/embed"):
            self._send({"embeddings": vectors})
        else:
            self.send_error(404)


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _pdf(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_textbox(pymupdf.Rect(72, 72, 523, 400), text, fontsize=11, fontname="helv")
    doc.save(str(path))
    doc.close()
    return path


class RelatedEdgeTests(unittest.TestCase):
    def test_similar_documents_are_related(self):
        edges = related_edges({"a": [1.0, 0.0], "b": [0.9, 0.3], "c": [0.0, 1.0]}, model="m")
        self.assertEqual([(e.source, e.target, e.type) for e in edges], [("a", "b", "related")])
        self.assertIn("cosine 0.95", edges[0].reason)
        self.assertIn("m", edges[0].reason)

    def test_at_most_five_per_document(self):
        vectors = {f"d{i}": [1.0, 0.001 * i] for i in range(8)}
        edges = related_edges(vectors, model="m")
        per_doc = {}
        for e in edges:
            for slug in (e.source, e.target):
                per_doc[slug] = per_doc.get(slug, 0) + 1
        self.assertLessEqual(max(per_doc.values()), 5)
        self.assertEqual(edges, related_edges(dict(reversed(list(vectors.items()))), model="m"))  # order-free


class RelatedLibraryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.port = _free_port()
        cls.server = ThreadingHTTPServer(("127.0.0.1", cls.port), _Embeddings)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls._tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls._tmp.name)
        cls.inp = cls.root / "in"
        _pdf(cls.inp / "facade_a.pdf", FACADE_A)
        _pdf(cls.inp / "facade_b.pdf", FACADE_B)
        _pdf(cls.inp / "soup.pdf", SOUP)

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls._tmp.cleanup()

    def edges(self, out):
        with open(out / "_library" / "edges.csv", encoding="utf-8") as fh:
            return [r for r in csv.DictReader(fh) if r["type"] == "related"]

    def test_convert_with_related_links_the_similar_notes(self):
        out = self.root / "out_openai"
        with fixtures.quiet():
            convert_many([str(self.inp)], str(out), related=True, embed="openai",
                         embed_url=f"http://127.0.0.1:{self.port}/v1")
        pairs = {tuple(sorted((r["source"], r["target"]))) for r in self.edges(out)}
        self.assertEqual(pairs, {("facade_a", "facade_b")})
        note = (out / "facade_a" / "facade_a.md").read_text(encoding="utf-8")
        self.assertIn("**Related (similar content):** [[facade_b|facade b]]", note)
        self.assertNotIn("Related", (out / "soup" / "soup.md").read_text(encoding="utf-8"))
        self.assertTrue((out / "_library" / ".vectors.json").is_file())

        before = _Embeddings.counts["texts"]
        with fixtures.quiet():
            convert_many([str(self.inp)], str(out), related=True, embed="openai",
                         embed_url=f"http://127.0.0.1:{self.port}/v1")
        self.assertEqual(_Embeddings.counts["texts"], before)  # unchanged documents: vectors from the cache
        self.assertEqual(len(self.edges(out)), 1)

    def test_link_command_with_ollama(self):
        out = self.root / "out_ollama"
        with fixtures.quiet():
            convert_many([str(self.inp)], str(out))
            code = cli_main(["link", str(out), "--related", "--embed", "ollama",
                             "--embed-url", f"http://127.0.0.1:{self.port}"])
        self.assertEqual(code, 0)
        self.assertEqual({tuple(sorted((r["source"], r["target"]))) for r in self.edges(out)}, {("facade_a", "facade_b")})

    def test_a_higher_bar_drops_the_link(self):
        out = self.root / "out_strict"
        url = f"http://127.0.0.1:{self.port}/v1"
        with fixtures.quiet():
            convert_many([str(self.inp)], str(out), related=True, embed="openai", embed_url=url, related_min=0.999)
        self.assertEqual(self.edges(out), [])
        with fixtures.quiet():
            code = cli_main(["link", str(out), "--related", "--embed", "openai", "--embed-url", url, "--related-min", "0.5"])
        self.assertEqual(code, 0)
        self.assertGreaterEqual(len(self.edges(out)), 1)

    def test_the_bar_must_be_a_share(self):
        with fixtures.quiet(), self.assertRaises(SystemExit):
            cli_main(["link", str(self.root), "--related", "--related-min", "1.5"])

    def test_an_embedding_server_off_the_machine_is_refused(self):
        with self.assertRaises(LocalEndpointError):
            convert_many([str(self.inp)], str(self.root / "out_remote"), related=True, embed="openai",
                         embed_url="http://192.0.2.10/v1")

    def test_no_server_means_no_related_links(self):
        out = self.root / "out_down"
        with fixtures.quiet():
            stats = convert_many([str(self.inp)], str(out), related=True, embed="openai",
                                 embed_url=f"http://127.0.0.1:{_free_port()}/v1")
        self.assertEqual(stats["converted"], 3)
        self.assertEqual(self.edges(out), [])
        self.assertIn("related links skipped", (out / LOG_NAME).read_text(encoding="utf-8").lower())


if __name__ == "__main__":
    unittest.main()

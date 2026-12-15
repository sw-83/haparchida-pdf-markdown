# SPDX-License-Identifier: AGPL-3.0-only
"""LLM back ends and the correction stage, tested against mock servers on 127.0.0.1."""

import json
import os
import re
import socket
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import fixtures
from pdf_markdown.cli import main as cli_main
from pdf_markdown.converter import convert_many
from pdf_markdown.core import configure_tesseract, parse_frontmatter
from pdf_markdown.llm import LocalEndpointError, get_llm_handler, is_loopback_url, require_loopback
from pdf_markdown.llm_check import LLM_REJECTED_MARKER
from pdf_markdown.outcome_audit import scan_outputs

# The mocks echo the page text and append one marker word, so the LLM output check accepts it
LMSTUDIO_TEXT = "MOCKEDLMSTUDIO"
OLLAMA_TEXT = "MOCKEDOLLAMA"
DESCRIPTION = "A photo of a sign at an exit."
_PAGE_RE = re.compile(r"BEGIN PAGE TEXT\n(.*?)\nEND PAGE TEXT", re.S)
_REF_RE = re.compile(r"BEGIN PDF TEXT LAYER\n(.*?)\nEND PDF TEXT LAYER", re.S)


def _answer(server, prompt, marker):
    if "Describe this figure" in prompt:
        return server.description
    m = _PAGE_RE.search(prompt)
    text = m.group(1) if m else ""
    ref = _REF_RE.search(prompt)
    if ref and server.restore:  # a model that restores missing text from the text layer, keeping placeholders
        kept = re.findall(r"\[\[(?:TABLE|FIGURE) p\d+-\d+\]\]", text)
        text = "\n\n".join([ref.group(1)] + kept)
    if server.tamper:  # a model that invents a value
        text += " 1999"
    if server.drop_placeholders:
        text = re.sub(r"\[\[(TABLE|FIGURE) p\d+-\d+\]\]", "", text)
    return f"{text}\n\n{marker}"


class _MockHandler(BaseHTTPRequestHandler):
    server_version = "Mock"

    def log_message(self, *args):  # keep test output quiet
        pass

    def _send(self, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.server.requests.append(("GET", self.path, None, dict(self.headers)))
        if self.path == "/api/v0/models" and self.server.native_models is not None:
            self._send({"data": self.server.native_models})
        elif self.path == "/v1/models":
            self._send({"data": [{"id": "mock-embed-model"}, {"id": "whisper-small"}, {"id": "mock-text-model"}]})
        elif self.path == "/api/tags":
            self._send({"models": [{"name": "qwen2.5:7b"}]})
        else:
            self.send_error(404)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        payload = json.loads(self.rfile.read(length).decode("utf-8"))
        self.server.requests.append(("POST", self.path, payload, dict(self.headers)))
        has_image = bool(payload.get("images")) or not isinstance(
            (payload.get("messages") or [{"content": ""}])[-1]["content"], str
        )
        if has_image and self.server.reject_images:  # a text-only model refuses image content
            self.send_error(400)
            return
        if self.path == "/v1/chat/completions":
            if payload.get("max_tokens") == 120:  # page-type tie-break
                answer = "1"
            else:
                content = payload["messages"][-1]["content"]
                prompt = content if isinstance(content, str) else content[0]["text"]
                answer = _answer(self.server, prompt, LMSTUDIO_TEXT)
            self._send({"choices": [{"message": {"content": answer}}]})
        elif self.path == "/api/generate":
            self._send({"response": _answer(self.server, payload.get("prompt", ""), OLLAMA_TEXT)})
        else:
            self.send_error(404)


class MockServer:
    """Mock LM Studio + Ollama + OpenAI-compatible server. `native_models` set = LM Studio's native list."""

    def __init__(self, native_models=None, tamper=False, restore=False, drop_placeholders=False, description=DESCRIPTION,
                 reject_images=False):
        self.options = dict(native_models=native_models, tamper=tamper, restore=restore,
                            drop_placeholders=drop_placeholders, description=description, reject_images=reject_images)

    def __enter__(self):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _MockHandler)
        self.httpd.requests = []
        for key, value in self.options.items():
            setattr(self.httpd, key, value)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()

    @property
    def requests(self):
        return self.httpd.requests

    def posts(self):
        return [r for r in self.requests if r[0] == "POST" and r[2].get("max_tokens") != 120]


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def run(pdf, out, **kwargs):
    with fixtures.quiet():
        stats = convert_many([str(pdf)], str(out), **kwargs)
    slug = Path(pdf).stem
    fm, body = parse_frontmatter((Path(out) / slug / f"{slug}.md").read_text(encoding="utf-8"))
    return stats, fm, body


VISION = [{"id": "mock-vl-7b", "type": "vlm", "state": "loaded"}]


class GuardTests(unittest.TestCase):
    def test_loopback_detection(self):
        for url in ("http://127.0.0.1:1234/v1", "http://localhost:11434", "http://[::1]:8080", "http://127.5.0.1"):
            self.assertTrue(is_loopback_url(url), url)
        for url in (
            "http://192.0.2.5:1234/v1",
            "http://198.51.100.2:11434",
            "http://example.com/v1",
            "http://0.0.0.0:1234",
            "ftp://127.0.0.1/",
            "not a url",
        ):
            self.assertFalse(is_loopback_url(url), url)

    def test_require_loopback_raises(self):
        with self.assertRaises(LocalEndpointError):
            require_loopback("http://example.com:1234/v1")

    def test_handlers_refuse_remote_urls(self):
        for backend in ("lmstudio", "ollama", "openai"):
            with self.assertRaises(LocalEndpointError):
                get_llm_handler(backend, base_url="http://203.0.113.7:1234")

    def test_off_means_no_handler_and_openai_needs_a_url(self):
        self.assertIsNone(get_llm_handler("off"))
        with mock.patch.dict(os.environ, {"PDF_MARKDOWN_LLM_URL": ""}), self.assertRaises(ValueError):
            get_llm_handler("openai")

    def test_remote_url_stops_before_any_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdf = fixtures.make_text_table_pdf(Path(tmp) / "in" / "a.pdf")
            out = Path(tmp) / "out"
            with self.assertRaises(LocalEndpointError), fixtures.quiet():
                convert_many([str(pdf)], str(out), llm_backend="lmstudio", llm_url="http://203.0.113.7:1234/v1")
            self.assertFalse(out.exists())


class TextPageTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.pdf = fixtures.make_text_table_pdf(self.root / "in" / "a.pdf")

    def tearDown(self):
        self._tmp.cleanup()

    def convert(self, srv, **kwargs):
        return run(self.pdf, self.root / "out", llm_backend="lmstudio", llm_url=f"http://127.0.0.1:{srv.port}/v1",
                   force=True, **kwargs)

    def test_auto_leaves_a_clean_text_page_verbatim(self):
        with MockServer() as srv:
            _stats, fm, body = self.convert(srv)
            self.assertEqual(srv.posts(), [])
        self.assertEqual(fm["llm"], "lmstudio")
        self.assertNotIn(LMSTUDIO_TEXT, body)

    def test_all_sends_the_page_without_its_table(self):
        with MockServer() as srv:
            _stats, fm, body = self.convert(srv, llm_pages="all")
            posts = srv.posts()
        self.assertEqual(len(posts), 1)
        prompt = posts[0][2]["messages"][-1]["content"]
        self.assertIn("[[TABLE p1-1]]", prompt)
        self.assertNotIn("Office 2", prompt)  # tables never go to the model
        self.assertTrue(all(p[2]["model"] == "mock-text-model" for p in posts))  # never the embedding model
        self.assertIn(LMSTUDIO_TEXT, body)
        self.assertIn("| Office 1 | 24.5 | 1 |", body)
        self.assertNotIn("llm_rejected_pages", fm)
        self.assertEqual(fm["llm_corrected_pages"], [1])  # provenance: the reader sees which text the model wrote
        self.assertIn("*(Page type: `table` · corrected by the local LLM (checked))*", body)

    def test_invented_value_keeps_the_plain_text(self):
        with MockServer(tamper=True) as srv:
            _stats, fm, body = self.convert(srv, llm_pages="all")
        self.assertEqual(fm["llm_rejected_pages"], [1])
        self.assertIn(LLM_REJECTED_MARKER, body)
        self.assertIn("added: `1999`", body)
        self.assertNotIn(LMSTUDIO_TEXT, body)
        self.assertNotIn("llm_corrected_pages", fm)
        self.assertNotIn("corrected by the local LLM", body)
        self.assertIn("**LLM output not used on pages:** 1", body)
        self.assertEqual(scan_outputs(self.root / "out")["llm_rejected"], [("a", [1])])
        with fixtures.quiet() as buf:
            self.assertEqual(cli_main(["audit", str(self.root / "out")]), 0)
        self.assertIn("LLM output was not used (plain text kept): 1", buf.getvalue())

    def test_dropped_placeholder_keeps_the_plain_text(self):
        with MockServer(drop_placeholders=True) as srv:
            _stats, fm, body = self.convert(srv, llm_pages="all")
        self.assertEqual(fm["llm_rejected_pages"], [1])
        self.assertIn("lost: `[[TABLE p1-1]]`", body)
        self.assertIn("| Office 2 | 18.0 | 1 |", body)

    def test_offline_server_falls_back(self):
        with fixtures.quiet() as buf:
            stats = convert_many([str(self.pdf)], str(self.root / "out"), llm_backend="lmstudio",
                                 llm_url=f"http://127.0.0.1:{free_port()}/v1")
        self.assertEqual(stats["converted"], 1)
        self.assertIn("not reachable", buf.getvalue())
        md = (self.root / "out" / "a" / "a.md").read_text(encoding="utf-8")
        self.assertEqual(parse_frontmatter(md)[0]["llm"], "off")

    def test_fallback_output_is_redone_once_the_server_is_up(self):
        out = self.root / "out"
        offline = f"http://127.0.0.1:{free_port()}/v1"

        def go(url):
            with fixtures.quiet():
                return convert_many([str(self.pdf)], str(out), llm_backend="lmstudio", llm_url=url)

        def llm_field():
            return parse_frontmatter((out / "a" / "a.md").read_text(encoding="utf-8"))[0]["llm"]

        go(offline)
        self.assertEqual(llm_field(), "off")
        self.assertEqual(go(offline)["cached"], 1)  # still offline: nothing better is possible
        with MockServer() as srv:
            url = f"http://127.0.0.1:{srv.port}/v1"
            self.assertEqual(go(url)["converted"], 1)
            self.assertEqual(llm_field(), "lmstudio")
            self.assertEqual(go(url)["cached"], 1)
        self.assertEqual(go(offline)["cached"], 1)  # server gone again: the LLM version is kept
        self.assertEqual(llm_field(), "lmstudio")


class MissingTextTests(unittest.TestCase):
    def test_model_may_restore_text_from_the_text_layer_only(self):
        from pdf_markdown.extractors import text_layer

        real = text_layer.assemble

        def lossy(blocks, elements, **_kw):  # an extraction that drops the first block
            return real(blocks[1:], elements)

        with tempfile.TemporaryDirectory() as tmp:
            pdf = fixtures.make_captioned_figure_pdf(Path(tmp) / "in" / "a.pdf")
            with MockServer(restore=True) as srv, mock.patch.object(text_layer, "assemble", lossy):
                _s, fm, body = run(pdf, Path(tmp) / "out", llm_backend="lmstudio", image_text="off",
                                   llm_url=f"http://127.0.0.1:{srv.port}/v1")
                prompt = srv.posts()[0][2]["messages"][-1]["content"]
            self.assertIn("BEGIN PDF TEXT LAYER", prompt)
            self.assertNotIn("coverage_warnings", fm)  # restored, so no warning is left
            self.assertIn("This example report describes a small office building", body)
            with MockServer(restore=True, tamper=True) as srv, mock.patch.object(text_layer, "assemble", lossy):
                _s, fm, body = run(pdf, Path(tmp) / "out", llm_backend="lmstudio", image_text="off", force=True,
                                   llm_url=f"http://127.0.0.1:{srv.port}/v1")
            self.assertEqual(fm["coverage_warnings"], [1])  # 1999 is not on the page: rejected
            self.assertEqual(fm["llm_rejected_pages"], [1])


class OcrPageTests(unittest.TestCase):
    def test_vision_model_gets_the_page_image(self):
        with MockServer(native_models=VISION) as srv, tempfile.TemporaryDirectory() as tmp:
            pdf = fixtures.make_scan_pdf(Path(tmp) / "in" / "scan.pdf")
            _s, fm, body = run(pdf, Path(tmp) / "out", llm_backend="lmstudio", llm_url=f"http://127.0.0.1:{srv.port}/v1")
            posts = srv.posts()
        self.assertEqual(len(posts), 1)
        content = posts[0][2]["messages"][-1]["content"]
        self.assertTrue(content[1]["image_url"]["url"].startswith("data:image/png;base64,"))
        self.assertIn(LMSTUDIO_TEXT, body)
        self.assertNotIn("llm_rejected_pages", fm)

    def test_text_model_corrects_the_ocr_draft(self):
        with MockServer() as srv, tempfile.TemporaryDirectory() as tmp:
            pdf = fixtures.make_scan_pdf(Path(tmp) / "in" / "scan.pdf")
            _s, _fm, body = run(pdf, Path(tmp) / "out", llm_backend="lmstudio", llm_url=f"http://127.0.0.1:{srv.port}/v1")
            posts = srv.posts()
        if configure_tesseract():  # without an OCR draft there is nothing to correct
            self.assertEqual(len(posts), 1)
            self.assertIsInstance(posts[0][2]["messages"][-1]["content"], str)
            self.assertIn(LMSTUDIO_TEXT, body)

    def test_model_that_refuses_images_is_asked_once(self):
        for backend, url in (("openai", "http://127.0.0.1:{}/v1"), ("ollama", "http://127.0.0.1:{}")):
            with MockServer(reject_images=True) as srv, tempfile.TemporaryDirectory() as tmp:
                for name in ("s1", "s2"):
                    fixtures.make_scan_pdf(Path(tmp) / "in" / f"{name}.pdf")
                with fixtures.quiet() as buf:
                    convert_many([str(Path(tmp) / "in")], str(Path(tmp) / "out"), llm_backend=backend,
                                 llm_url=url.format(srv.port), llm_model="text-only-model")
                posts = [r for r in srv.requests if r[0] == "POST"]
            with_image = [r for r in posts if r[2].get("images") or not isinstance(r[2].get("messages", [{"content": ""}])[-1]["content"], str)]
            self.assertEqual(len(with_image), 1, backend)  # asked once, then text-only
            self.assertEqual(buf.getvalue().count("does not accept images"), 1, backend)
            if configure_tesseract():
                self.assertEqual(len(posts), 3, backend)  # the refused request, then one per page

    def test_out_of_scope_drawing_is_never_sent(self):
        with MockServer(native_models=VISION) as srv, tempfile.TemporaryDirectory() as tmp:
            pdf = fixtures.make_drawing_pdf(Path(tmp) / "in" / "plan.pdf")
            _s, fm, body = run(pdf, Path(tmp) / "out", llm_backend="lmstudio", llm_pages="all",
                               llm_url=f"http://127.0.0.1:{srv.port}/v1")
            self.assertEqual(srv.posts(), [])
        self.assertEqual(fm["not_converted_pages"], [1])


class PromptTests(unittest.TestCase):
    def test_prompts_name_only_the_placeholders_on_the_page(self):
        from pdf_markdown.correction import SYSTEM_PROMPT, ocr_page_prompt, text_page_prompt

        self.assertNotIn("[[", SYSTEM_PROMPT)  # models copy examples into their answer
        prompt = text_page_prompt("Intro\n\n[[TABLE p2-1]]\n\nMore")
        self.assertIn("1 placeholder line(s) for tables and figures: [[TABLE p2-1]]", prompt)
        self.assertNotIn("FIGURE", prompt)
        self.assertNotIn("placeholder", text_page_prompt("Plain text only"))
        self.assertNotIn("[[", ocr_page_prompt("OCR draft", with_image=False))


class DescribeImageTests(unittest.TestCase):
    def convert(self, description):
        with MockServer(native_models=VISION, description=description) as srv, tempfile.TemporaryDirectory() as tmp:
            pdf = fixtures.make_captioned_figure_pdf(Path(tmp) / "in" / "fig.pdf")
            return run(pdf, Path(tmp) / "out", llm_backend="lmstudio", describe_images=True, image_text="off",
                       llm_url=f"http://127.0.0.1:{srv.port}/v1")

    def test_checked_description_is_added(self):
        _s, fm, body = self.convert(DESCRIPTION)
        self.assertIn(f"*Description (local model, checked):* {DESCRIPTION}", body)
        self.assertNotIn("llm_rejected_pages", fm)

    def test_description_with_invented_values_is_left_out(self):
        _s, fm, body = self.convert("A sign; the exit is 42 m away.")
        self.assertNotIn("42 m away", body.split(LLM_REJECTED_MARKER)[0])
        self.assertIn("figure description from the local LLM named values that are not in the figure", body)
        self.assertEqual(fm["llm_rejected_pages"], [1])


class DescribeWithoutVisionModelTests(unittest.TestCase):
    def test_log_says_why_no_figure_was_described(self):
        text_only = [{"id": "small-text-model", "type": "llm", "state": "loaded"}]
        with MockServer(native_models=text_only) as srv, tempfile.TemporaryDirectory() as tmp:
            pdf = fixtures.make_captioned_figure_pdf(Path(tmp) / "in" / "fig.pdf")
            _s, _fm, body = run(pdf, Path(tmp) / "out", llm_backend="lmstudio", describe_images=True, image_text="off",
                                llm_url=f"http://127.0.0.1:{srv.port}/v1")
            log = (Path(tmp) / "out" / "_pdf_markdown.log").read_text(encoding="utf-8")
        self.assertNotIn("*Description (local model", body)
        self.assertRegex(log, r"Figure descriptions: 0 of [1-9]\d* figure\(s\) in 'fig.pdf' \(no answer from the model")


class LMStudioNativeModelListTests(unittest.TestCase):
    """LM Studio lists every downloaded model in /v1/models; only loaded ones may be used."""

    MODELS = [
        {"id": "big-vision-vl-30b", "type": "vlm", "state": "not-loaded"},
        {"id": "diffusion_models@q8_0", "type": "llm", "state": "not-loaded"},
        {"id": "small-text-model", "type": "llm", "state": "loaded"},
        {"id": "text-embedding-x", "type": "embeddings", "state": "loaded"},
    ]

    def handler(self, srv):
        return get_llm_handler("lmstudio", base_url=f"http://127.0.0.1:{srv.port}/v1")

    def test_only_loaded_models_are_used(self):
        with MockServer(native_models=self.MODELS) as srv:
            h = self.handler(srv)
            self.assertTrue(h.check_server())
            self.assertEqual(h.select_model("refine"), "small-text-model")
            self.assertIsNone(h.select_model("vision"))
            self.assertIsNone(h.generate("describe", images=[b"\x89PNG"]))  # no vision model: no request

    def test_loaded_vision_model_is_used_for_images(self):
        models = self.MODELS + [{"id": "qwen2.5-vl-7b", "type": "vlm", "state": "loaded"}]
        with MockServer(native_models=models) as srv:
            self.assertEqual(self.handler(srv).select_model("vision"), "qwen2.5-vl-7b")

    def test_nothing_loaded_means_offline(self):
        models = [dict(m, state="not-loaded") for m in self.MODELS]
        with MockServer(native_models=models) as srv:
            self.assertFalse(self.handler(srv).check_server())

    def test_tie_break_answer(self):
        with MockServer() as srv:
            self.assertEqual(self.handler(srv).classify_text_and_layout("sample", 1, 100), 1)


class OpenAICompatibleTests(unittest.TestCase):
    def test_generic_server_with_api_key(self):
        with MockServer() as srv, tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict(os.environ, {"PDF_MARKDOWN_LLM_API_KEY": "local-test-key"}):
            pdf = fixtures.make_text_table_pdf(Path(tmp) / "in" / "a.pdf")
            _s, fm, body = run(pdf, Path(tmp) / "out", llm_backend="openai", llm_pages="all",
                               llm_url=f"http://127.0.0.1:{srv.port}/v1")
            requests = list(srv.requests)
        self.assertEqual(fm["llm"], "openai")
        self.assertIn(LMSTUDIO_TEXT, body)
        self.assertNotIn("/api/v0/models", [r[1] for r in requests])  # no LM Studio specifics
        self.assertTrue(all(r[3].get("Authorization") == "Bearer local-test-key" for r in requests))
        self.assertNotIn("local-test-key", body)

    def test_cli_needs_a_url_for_openai(self):
        with mock.patch.dict(os.environ, {"PDF_MARKDOWN_LLM_URL": ""}), tempfile.TemporaryDirectory() as tmp:
            pdf = fixtures.make_text_table_pdf(Path(tmp) / "a.pdf")
            with fixtures.quiet():
                self.assertEqual(cli_main(["convert", str(pdf), "-o", str(Path(tmp) / "o"), "--llm", "openai"]), 2)


class OllamaTests(unittest.TestCase):
    def test_refine_and_images_as_plain_base64(self):
        with MockServer() as srv, tempfile.TemporaryDirectory() as tmp:
            pdf = fixtures.make_text_table_pdf(Path(tmp) / "in" / "a.pdf")
            _s, _fm, body = run(pdf, Path(tmp) / "out", llm_backend="ollama", llm_pages="all",
                                llm_url=f"http://127.0.0.1:{srv.port}")
            posts = srv.posts()
            self.assertIn(OLLAMA_TEXT, body)
            self.assertEqual(posts[0][1], "/api/generate")
            self.assertEqual(posts[0][2]["model"], "qwen2.5:7b")
            handler = get_llm_handler("ollama", base_url=f"http://127.0.0.1:{srv.port}", model="qwen2.5vl:7b")
            handler.generate("x", images=[b"\x89PNG\r\n"])
            self.assertEqual(srv.requests[-1][2]["images"], ["iVBORw0K"])

    def test_model_override(self):
        with MockServer() as srv:
            handler = get_llm_handler("ollama", base_url=f"http://127.0.0.1:{srv.port}", model="custom:1b")
            self.assertEqual(handler.select_model("refine"), "custom:1b")


if __name__ == "__main__":
    unittest.main()


class CorrectionChoiceTests(unittest.TestCase):
    def test_a_decoded_garbled_page_is_not_sent_as_ocr(self):
        """A garbled page whose text layer was decoded holds exact text: in auto mode it goes to
        the model only when its coverage check failed, like a text page."""
        from pdf_markdown.correction import wants_correction
        from pdf_markdown.extractors.common import PageResult

        plain = PageResult(0, "garbled")
        plain.body = "read by OCR"
        decoded = PageResult(0, "garbled")
        decoded.body = "decoded text"
        decoded.ocr_prep = {"decoded": 0.98}
        self.assertTrue(wants_correction(plain, "auto"))
        self.assertFalse(wants_correction(decoded, "auto"))
        self.assertTrue(wants_correction(decoded, "all"))

# SPDX-License-Identifier: AGPL-3.0-only
"""MCP server: each tool through an in-memory MCP client session (skipped without the `mcp` SDK)."""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path

import fixtures
from pdf_markdown.mcp_server import PathNotAllowed, resolve_inside

try:
    from mcp.shared.memory import create_connected_server_and_client_session

    from pdf_markdown.mcp_server import build_server

    HAVE_MCP = True
except ImportError:
    HAVE_MCP = False


class RootTests(unittest.TestCase):
    def test_paths_must_stay_inside_the_roots(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "allowed"
            (root / "sub").mkdir(parents=True)
            self.assertEqual(resolve_inside(str(root / "sub" / "a.pdf"), [root]), root / "sub" / "a.pdf")
            for bad in (str(root.parent / "other.pdf"), str(root / ".." / "other.pdf"), "/etc/passwd"):
                with self.assertRaises(PathNotAllowed):
                    resolve_inside(bad, [root])
            (root / "link").symlink_to(root.parent)  # a link that leads out of the root
            with self.assertRaises(PathNotAllowed):
                resolve_inside(str(root / "link" / "x.pdf"), [root])


@unittest.skipUnless(HAVE_MCP, "MCP SDK not installed (pip install 'mcp>=1.27,<2')")
class ToolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls._tmp.name).resolve()
        cls.pdf = fixtures.make_text_table_pdf(cls.root / "in" / "report.pdf")
        cls.scan = fixtures.make_scan_pdf(cls.root / "in" / "scan.pdf")
        cls.server = build_server([cls.root])

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def call(self, tool, **args):
        async def go():
            async with create_connected_server_and_client_session(self.server) as client:
                result = await client.call_tool(tool, args)
                return result

        result = asyncio.run(go())
        if result.isError:
            return {"error": " ".join(getattr(c, "text", "") for c in result.content)}
        data = result.structuredContent
        if data is None:
            data = json.loads(result.content[0].text)
        return data.get("result", data) if isinstance(data, dict) and set(data) == {"result"} else data

    def test_tools_are_listed(self):
        async def go():
            async with create_connected_server_and_client_session(self.server) as client:
                return [t.name for t in (await client.list_tools()).tools]

        names = set(asyncio.run(go()))
        self.assertEqual(
            names,
            {"inspect_pdf", "convert_pdf", "audit_output", "get_page_text", "check_correction", "correct_page",
             "get_document_record"},
        )

    def test_inspect(self):
        data = self.call("inspect_pdf", path=str(self.pdf))
        self.assertEqual(data["pages"][0]["type"], "table")
        self.assertEqual((data["versions"], data["layout"], data["pages"][0]["hidden"]), (1, "document", 0))

    def test_convert_and_audit(self):
        out = self.root / "out"
        data = self.call("convert_pdf", path=str(self.root / "in"), output_dir=str(out))
        self.assertEqual(data["stats"]["converted"], 2)
        self.assertIn("report/report.md", data["log"])
        self.assertTrue((out / "report" / "report.md").is_file())
        audit = self.call("audit_output", output_dir=str(out))
        self.assertEqual((audit["folders"], audit["failed_extractions"], audit["missing_files"]), (2, [], []))
        self.assertEqual(audit["record_problems"], [])
        rec = self.call("get_document_record", output_dir=str(out), slug="report")
        self.assertEqual(rec["slug"], "report")
        self.assertIn("links", rec)
        self.assertTrue(any(i["kind"] == "table" for i in rec["items"]))
        missing = self.call("get_document_record", output_dir=str(out), slug="../report")
        self.assertIn("error", missing)

    def test_page_text_and_correction_check(self):
        page = self.call("get_page_text", path=str(self.pdf), page=1)
        self.assertEqual(page["page_type"], "table")
        self.assertIn("[[TABLE p1-1]]", page["text"])
        self.assertIn("| Office 2 | 18.0 | 1 |", page["tables"]["[[TABLE p1-1]]"])
        self.assertTrue(page["coverage_ok"])
        good = self.call("check_correction", source=page["text"], corrected=page["text"].replace("\n", " "))
        self.assertTrue(good["ok"])
        bad = self.call("check_correction", source=page["text"], corrected=page["text"] + " 1999")
        self.assertEqual((bad["ok"], bad["added_values"]), (False, ["1999"]))
        scan = self.call("get_page_text", path=str(self.scan), page=1)
        self.assertTrue(scan["check_with_ocr"])

    def test_paths_outside_the_root_are_refused(self):
        data = self.call("inspect_pdf", path="/etc/hosts")
        self.assertIn("outside the allowed folders", data["error"])
        data = self.call("convert_pdf", path=str(self.pdf), output_dir=str(self.root.parent / "elsewhere"))
        self.assertIn("outside the allowed folders", data["error"])
        self.assertFalse((self.root.parent / "elsewhere").exists())

    def test_correct_page_with_a_local_server(self):
        from test_llm import LMSTUDIO_TEXT, MockServer

        with MockServer() as srv:
            data = self.call("correct_page", path=str(self.pdf), page=1, llm="lmstudio",
                             llm_url=f"http://127.0.0.1:{srv.port}/v1")
        self.assertTrue(data["ok"])
        self.assertIn(LMSTUDIO_TEXT, data["corrected"])
        self.assertIn("[[TABLE p1-1]]", data["corrected"])
        refused = self.call("correct_page", path=str(self.pdf), page=1, llm="lmstudio", llm_url="http://203.0.113.7:1/v1")
        self.assertIn("error", refused)


if __name__ == "__main__":
    unittest.main()

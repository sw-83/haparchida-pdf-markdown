# Third-Party Notices

PDF to Markdown contains only its own source code. It bundles no third-party code, models or binaries. The libraries below are installed by `pip install -r requirements.txt`, and the programs are installed separately by the user. Each is used under its own license. License names were taken from the package metadata of the tested versions; the license texts of the projects themselves are authoritative.

## Direct Python dependencies (`requirements.txt`)

| Package | Tested versions | License | Project |
| :--- | :--- | :--- | :--- |
| PyMuPDF (includes MuPDF) | 1.27.2, 2.2 | GNU AGPL-3.0, or Artifex commercial license | https://github.com/pymupdf/PyMuPDF |
| pdfplumber | 0.11.9, 0.11.11 | MIT | https://github.com/jsvine/pdfplumber |
| Pillow | 12.2, 13.0 | MIT-CMU (HPND) | https://github.com/python-pillow/Pillow |
| pytesseract | 0.3.13 | Apache-2.0 | https://github.com/madmaze/pytesseract |

PyMuPDF is the reason this project is licensed under the AGPL-3.0. Anyone who needs other license terms for PyMuPDF must obtain a commercial license from Artifex.

The data-linkage features add no packages: the sidecar parsers (CSL-JSON, BibTeX, RIS, CSV), the XML readers, the online lookup and the embedding client use the Python standard library only.

## Packages installed with them

These are pulled in by the packages above; the exact set depends on the versions pip resolves.

| Package | Installed by | License |
| :--- | :--- | :--- |
| pdfminer.six | pdfplumber | MIT |
| pypdfium2 (includes PDFium) | pdfplumber | BSD-3-Clause and Apache-2.0 |
| charset-normalizer | pdfminer.six | MIT |
| cryptography | pdfminer.six | Apache-2.0 or BSD-3-Clause |
| packaging | pytesseract | Apache-2.0 or BSD-2-Clause |
| pymupdf_layout, pymupdf4llm (empty compatibility packages in 2.x) | PyMuPDF 2.x | part of PyMuPDF |
| onnxruntime | PyMuPDF 2.x | MIT |
| NumPy | PyMuPDF 2.x | BSD-3-Clause (with bundled parts under 0BSD, MIT, Zlib, CC0-1.0) |
| networkx | PyMuPDF 2.x | BSD-3-Clause |
| psutil | PyMuPDF 2.x | BSD-3-Clause |
| PyYAML | PyMuPDF 2.x | MIT |
| tabulate | PyMuPDF 2.x | MIT |

## Optional Python packages

| Package | Used for | License | Project |
| :--- | :--- | :--- | :--- |
| EasyOCR | `--engine alt` on OCR pages; installs PyTorch and downloads OCR models on first use | Apache-2.0 | https://github.com/JaidedAI/EasyOCR |
| mcp (MCP Python SDK) | The optional MCP server (`requirements-mcp.txt`); tested with 1.30.0 | MIT | https://github.com/modelcontextprotocol/python-sdk |

The MCP SDK pulls in, among others (exact set by version): anyio, pydantic, pydantic-core, pydantic-settings, typing-inspection, annotated-types, jsonschema, referencing, rpds-py, attrs, httpx-sse, h11 and PyJWT (MIT); starlette, sse-starlette, uvicorn, httpx, httpcore, click, idna and python-dotenv (BSD-3-Clause); python-multipart (Apache-2.0); typing_extensions (PSF-2.0); and certifi (MPL-2.0).

## External programs (not bundled)

| Program | Used for | License | Project |
| :--- | :--- | :--- | :--- |
| Tesseract OCR | OCR of scanned, outlined-text and garbled pages, text inside images, and highlights on scans; orientation and script detection (`osd` data) | Apache-2.0 | https://github.com/tesseract-ocr/tesseract |
| LM Studio | Optional local LLM and embedding server (`--llm lmstudio`, `--related --embed lmstudio`) and MCP client | Proprietary; see the LM Studio terms | https://lmstudio.ai |
| Ollama | Optional local LLM and embedding server (`--llm ollama`, `--related --embed ollama`) | MIT | https://github.com/ollama/ollama |

Other OpenAI-compatible local servers (for example the llama.cpp server, vLLM, LocalAI, Jan or GPT4All, for `--llm openai`) and MCP clients (for example Claude Desktop, for the MCP server) are not used by the code: the converter only talks to them over HTTP or stdio. Each is installed by the user under its own license or terms.

Language and embedding models that you run in LM Studio, Ollama or another server have their own licenses and terms of use. Check them before you use a model's output.

## Online services (optional, `--lookup`)

The converter does not go online unless you choose `--lookup`. It then sends the DOI of a document to one of these services and stores the answer in the output folder. Only bibliographic metadata is requested (title, authors, date, journal, publisher, type, subjects), no abstracts or full texts.

| Service | Used for | License or terms | Project |
| :--- | :--- | :--- | :--- |
| Crossref REST API | Optional online service for `--lookup crossref` | Crossref's terms of use for its REST API and metadata | https://www.crossref.org |
| OpenAlex API | Optional online service for `--lookup openalex` | Data under CC0-1.0; OpenAlex's terms of use | https://openalex.org |

Check the current terms of the service before large batch runs.

## Test data (not included)

- **Duplex Apartment**: BSI (2020) "Duplex Apartment Test Files," buildingSMART International. URL: `https://github.com/buildingsmart-community/Community-Sample-Test-Files`; License: `CC-BY-4.0`. Its 47 product documents were used unchanged for the recorded test run in `docs/test-results.md`; neither the dataset nor the outputs are part of this repository.

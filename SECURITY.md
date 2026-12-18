# Security & Privacy Policy

## Scope
PDF to Markdown runs locally. It reads PDF files (and the sidecar metadata files you name) and writes Markdown notes, JSON records, chunk files, images, tables, a folder catalog, a cache file and a log into the output folder you choose. It stores no credentials and sends no telemetry.

- **Local servers only:** with `--llm`, it sends page text and page images only to an LLM server on the same computer; with `--related`, it sends text chunks only to an embedding server on the same computer. Any non-loopback address is refused before a request is made, a server that answers with a redirect is refused too, and proxy settings are ignored for these requests.
- **Online lookup (opt-in):** `--lookup crossref|openalex` is the only feature that goes online. It sends the DOI of a document (and, if you set `PDF_MARKDOWN_LOOKUP_EMAIL`, that contact address) to the chosen service, never any text of the PDF. It is off by default, and the MCP server never uses it.
- **Hidden text:** text that a reader cannot see (white on white, tiny, covered, outside the page, under an unapplied redaction) can hold content that was meant to be removed, or instructions aimed at AI tools ("prompt injection"). The converter keeps it out of the converted text, the chunks and the LLM input, and lists it apart as inert code with a warning. Check such text before you pass the document to an AI tool in another way.
- **XML in PDFs:** XMP metadata and XFA form data are read with the Python standard library. XML with a DOCTYPE or ENTITY declaration is refused, so entity expansion cannot be abused.

- **MCP server (optional):** it talks to the MCP client over stdio and reads and writes only inside the `--root` folders it was started with; any other path, including one reached through a symbolic link, is refused.
- **Attachments:** files attached to PDF annotations can be any file. They are listed by default and written to `attachments/` only with `--save-attachments`. Do not open attachments from PDFs you do not trust.
- **CSV files:** a table cell that a spreadsheet program could run as a formula (it starts with `=`, `@`, a tab or a carriage return, or with `+` or `-` and is not a number) gets a leading `'`.
- **API key:** `PDF_MARKDOWN_LLM_API_KEY` is sent only to the local LLM and embedding servers and is never written to notes, records, the cache or the log.

## Reporting a Vulnerability or Privacy Issue
If you find a security bug, an unintended data exposure, or unsafe file handling:

1. **Do not** open a public issue that contains confidential PDFs, converted notes or personal data.
2. Report privately through **GitHub Security Advisories** (*Security → Advisories → Report a vulnerability*).
3. Include your operating system, Python version, the package versions (`pip list`), the command you ran, and steps to reproduce with a synthetic PDF. Redact any log lines you share.

## User Responsibility
Converted notes and chunk files contain the full text of your PDFs. Annotation notes and JSON records contain the author names stored in the PDF, and form sections contain the values typed into forms. Keep the output folder as private as the PDFs themselves. Do not convert into a public repository or a shared folder unless the PDFs may be shared. Check your organization's information-security policy before converting work documents, and before using a local LLM on them.

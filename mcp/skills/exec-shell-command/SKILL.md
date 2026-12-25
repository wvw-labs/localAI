---
name: exec-shell-command
description: Available tools and conventions when using exec_shell_command. Verwenden, wenn Shell-Befehle auf diesem System ausgefuehrt werden.
---

Base: Alpine Linux, non-root user `dev`, pip installs go to `--user` (already on `PATH`).

## Web Access & Content Extraction
- **curl** - HTTP requests, API calls, downloading files
- **markitdown** - convert websites, PDFs and Office Documents into Markdown
  - `markitdown https://www.heise.de/newsticker` - parse a Website
  - `markitdown https://de.wikipedia.org/wiki/Large_Language_Model` - get a Wikipedia article
  - `markitdown datei.pdf` - convert PDF into Markdown
  - `markitdown dokument.docx` - convert Word-Document into Markdown

## Document-Conversion (local)
- **poppler-utils** - PDF-Tools:
  - `pdftotext file.pdf out.txt` - extract Text
  - `pdftoppm file.pdf page -png` - extract pages as images
  - `pdfinfo file.pdf` - get Metadata (Number of Pages, Page Size, etc.)
  - `pdfimages file.pdf img` - extract embedded images

## Search & Navigation
- **ripgrep** (`rg`) - fast recursive text search, respects `.gitignore`. Prefer over `grep -r`.
- **tree** - directory structure overview
- **jq** - query and transform JSON
- **yq** - same as `jq` but for YAML (configs, k8s manifests, etc.)

## Version Control
- **git** - clone, diff, log, blame
- **openssh-client** - SSH support for git
- **ca-certificates** - required for HTTPS/TLS to work reliably

## Python
- **python3 / pip3** - `pip install --user <package>` works out of the box
- **build-base + python3-dev** - C extensions compile on musl (numpy, pandas, lxml, etc.)

## Shell
- **bash** - default shell (`CMD ["/bin/bash"]`)

## Database
- Postgresql 18 - use "PGPASSWORD=postgres psql -h postgres -U postgres -d postgres"
- MySQL - use "mariadb client, host: mysql, user: root, pass: admin"

## Web Development
- running Apache Webserver with PHP

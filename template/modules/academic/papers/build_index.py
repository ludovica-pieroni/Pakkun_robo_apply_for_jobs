#!/usr/bin/env python3
"""Build a searchable index of the candidate's published papers.

Reads CV_latex/own-bib.bib (or CV/own-bib.bib) and any PDFs in papers/ named
after their DOI with "/" replaced by "_", then writes:
  - papers/text/<name>.txt : extracted text for fast grep/reading
  - papers/INDEX.md        : structured index for OpenClaw memory_search

Run whenever a paper is added:
    python3 papers/build_index.py
"""

import argparse
import json
import re
import shutil
import subprocess
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

PAPERS_DIR = Path(__file__).resolve().parent
WORKSPACE = PAPERS_DIR.parent
TEXT_DIR = PAPERS_DIR / "text"
INDEX_FILE = PAPERS_DIR / "INDEX.md"

ABSTRACT_START = re.compile(r"^\s*(abstract|a b s t r a c t)\b[:.]?\s*", re.IGNORECASE)
ABSTRACT_END = re.compile(
    r"^\s*(keywords?|key words|index terms|jel|msc|1\.?\s+introduction|introduction\s*$|"
    r"article history|copyright|©|acknowledg)",
    re.IGNORECASE,
)
MAX_ABSTRACT_CHARS = 1800


def bib_file():
    for candidate in (WORKSPACE / "CV_latex" / "own-bib.bib", WORKSPACE / "CV" / "own-bib.bib"):
        if candidate.exists():
            return candidate
    return WORKSPACE / "CV_latex" / "own-bib.bib"


def clean_latex(text):
    text = text.replace("\\&", "&").replace("--", "-")
    text = re.sub(r"[{}]", "", text)
    return re.sub(r"\s+", " ", text).strip()


def parse_bib(text):
    """Minimal dependency-free BibTeX entry parser."""
    entries = []
    for match in re.finditer(r"@(\w+)\s*\{\s*([^,\s]+)\s*,", text):
        entry = {"ENTRYTYPE": match.group(1).lower(), "ID": match.group(2).strip()}
        pos, depth = match.end(), 1
        start = pos
        while pos < len(text) and depth > 0:
            ch = text[pos]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
            pos += 1
        body = text[start:pos - 1]
        for field_match in re.finditer(r"(\w+)\s*=\s*(\{(?:[^{}]|\{[^{}]*\})*\}|\"[^\"]*\"|\d+)", body):
            key = field_match.group(1).lower()
            val = field_match.group(2).strip().strip("{}\"").strip()
            entry[key] = clean_latex(val)
        entries.append(entry)
    return entries


def _clean_doi(raw):
    doi = (raw or "").strip()
    return re.sub(r"^https?://(?:dx\.)?doi\.org/", "", doi, flags=re.IGNORECASE).strip()


def target_pdf_path(entry):
    doi = _clean_doi(entry.get("doi"))
    if doi:
        return PAPERS_DIR / (doi.replace("/", "_") + ".pdf")
    return PAPERS_DIR / f"{entry['ID']}.pdf"


def find_pdf(entry):
    doi = _clean_doi(entry.get("doi"))
    if doi:
        candidate = PAPERS_DIR / (doi.replace("/", "_") + ".pdf")
        if candidate.exists():
            return candidate
    by_key = PAPERS_DIR / f"{entry['ID']}.pdf"
    return by_key if by_key.exists() else None


def _download_pdf(url, dest_path, timeout=20):
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return False
    req = urllib.request.Request(url, headers={"User-Agent": "PakkunJobHunter/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read()
            if b"%PDF-" not in data[:1024]:
                return False
            dest_path.write_bytes(data)
            return True
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return False


def _candidate_pdf_urls(entry, unpaywall_email=""):
    urls = []
    eprint = (entry.get("eprint") or "").strip()
    if eprint and (
        "arxiv" in (entry.get("archiveprefix") or "").lower()
        or re.match(r"^\d{4}\.\d{4,5}(v\d+)?$", eprint)
    ):
        urls.append(f"https://arxiv.org/pdf/{eprint}.pdf")

    direct_url = (entry.get("url") or "").strip()
    if direct_url:
        if "arxiv.org/abs/" in direct_url:
            clean_abs = direct_url.split("?", 1)[0].split("#", 1)[0].rstrip("/")
            urls.append(clean_abs.replace("/abs/", "/pdf/") + ".pdf")
        elif direct_url.lower().endswith(".pdf"):
            urls.append(direct_url)

    doi = _clean_doi(entry.get("doi"))
    if doi:
        encoded_doi = urllib.parse.quote(doi, safe="")
        try:
            oa_url = f"https://api.openalex.org/works/https://doi.org/{encoded_doi}"
            req = urllib.request.Request(oa_url, headers={"User-Agent": "PakkunJobHunter/1.0"})
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            best = data.get("best_oa_location") or {}
            if best.get("pdf_url"):
                urls.append(best["pdf_url"])
        except Exception:
            pass
        if unpaywall_email:
            try:
                up_url = f"https://api.unpaywall.org/v2/{encoded_doi}?email={urllib.parse.quote(unpaywall_email)}"
                req = urllib.request.Request(up_url, headers={"User-Agent": "PakkunJobHunter/1.0"})
                with urllib.request.urlopen(req, timeout=15) as resp:
                    data = json.loads(resp.read().decode("utf-8", errors="replace"))
                best = data.get("best_oa_location") or {}
                if best.get("url_for_pdf"):
                    urls.append(best["url_for_pdf"])
            except Exception:
                pass
    return urls


def fetch_missing_pdfs(entries, unpaywall_email=""):
    """Attempt to download open-access PDFs for entries lacking a local file."""
    downloaded, missing = [], []
    PAPERS_DIR.mkdir(exist_ok=True)
    for e in entries:
        if find_pdf(e):
            continue
        dest = target_pdf_path(e)
        ok = False
        for url in _candidate_pdf_urls(e, unpaywall_email=unpaywall_email):
            if _download_pdf(url, dest):
                ok = True
                break
        if ok:
            downloaded.append(dest.name)
        else:
            missing.append((e["ID"], e.get("title", ""), e.get("doi", ""), dest.name))
    return downloaded, missing


def extract_pdf_text(pdf_path):
    if not shutil.which("pdftotext"):
        return ""
    TEXT_DIR.mkdir(exist_ok=True)
    text_path = TEXT_DIR / (pdf_path.stem + ".txt")
    subprocess.run(["pdftotext", str(pdf_path), str(text_path)], check=True)
    return text_path.read_text(encoding="utf-8", errors="replace")


def extract_abstract(text):
    lines = text.splitlines()
    collecting, buf = False, []
    for line in lines[:180]:
        if not collecting:
            if ABSTRACT_START.match(line):
                collecting = True
                rest = ABSTRACT_START.sub("", line).strip()
                if rest:
                    buf.append(rest)
        else:
            if ABSTRACT_END.match(line):
                break
            if line.strip():
                buf.append(line.strip())
            elif buf and len(" ".join(buf)) > 200:
                break
    abstract = unicodedata.normalize("NFKC", re.sub(r"(\w)-\s+(\w)", r"\1\2", " ".join(buf)))
    return abstract[:MAX_ABSTRACT_CHARS].strip()


def main():
    parser = argparse.ArgumentParser(description="Build a searchable index of the candidate's published papers.")
    parser.add_argument("--fetch", action="store_true", help="attempt to download open-access PDFs for missing papers")
    parser.add_argument("--email", default="", help="optional contact email for Unpaywall API when --fetch is used")
    args = parser.parse_args()

    bib = bib_file()
    entries = parse_bib(bib.read_text(encoding="utf-8")) if bib.exists() else []
    if args.fetch and entries:
        downloaded, missing = fetch_missing_pdfs(entries, unpaywall_email=args.email)
        if downloaded:
            print(f"Downloaded {len(downloaded)} open-access PDF(s): {', '.join(downloaded)}")
        if missing:
            print(f"Missing/paywalled PDF(s) ({len(missing)}) — ask candidate to upload to papers/:")
            for key, title, doi, expected in missing:
                doi_note = f" (DOI: {doi})" if doi else ""
                print(f"  - [{key}] {title}{doi_note} -> papers/{expected}")

    lines = [
        "# Publications Index",
        "",
        "Generated by `python3 papers/build_index.py`. Search with `memory_search` to match a vacancy's topic to papers.",
        "",
    ]
    if not entries:
        lines.append("_No BibTeX entries yet. Add entries to `CV_latex/own-bib.bib` and re-run `python3 papers/build_index.py`._")
    else:
        lines += ["| BibTeX key | Year | Title | Venue | DOI |", "| --- | --- | --- | --- | --- |"]
        for e in entries:
            venue = e.get("journal") or e.get("booktitle") or e.get("publisher") or ""
            lines.append(f"| `{e['ID']}` | {e.get('year', '')} | {e.get('title', '')} | {venue} | {e.get('doi', '')} |")
        for e in entries:
            lines += ["", f"## {e['ID']}: {e.get('title', '')}", ""]
            if e.get("author"):
                lines.append(f"- Authors: {e['author']}")
            venue = e.get("journal") or e.get("booktitle") or ""
            if venue:
                lines.append(f"- Venue: {venue} ({e.get('year', '')})")
            if e.get("doi"):
                lines.append(f"- DOI: https://doi.org/{e['doi']}")
            pdf = find_pdf(e)
            abstract = e.get("abstract", "")
            if pdf:
                lines.append(f"- PDF: `papers/{pdf.name}`")
                if not abstract:
                    abstract = extract_abstract(extract_pdf_text(pdf))
            if abstract:
                lines.append(f"- Abstract: {abstract}")

    INDEX_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote {INDEX_FILE} ({len(entries)} entries)")


if __name__ == "__main__":
    main()

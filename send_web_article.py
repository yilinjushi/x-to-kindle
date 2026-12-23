"""
send_web_article.py — Fetch a shared web article, convert text content to DOCX, and email it to Kindle.

Usage:
    python send_web_article.py --url https://example.com/article
"""

import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse

import requests
from bs4 import BeautifulSoup
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Pt
from playwright.sync_api import sync_playwright
from readability import Document as ReadabilityDocument

from app_config import (
    CHROME_EXE,
    GMAIL_APP_PASSWORD,
    GMAIL_USER,
    KINDLE_EMAIL,
    LAUNCH_ARGS,
    OUTDIR,
    PYTHON_EXE,
    SENT_WEB_HISTORY_FILE,
    USER_AGENT,
    ensure_parent_dir,
    load_json_file,
)
from archive import save_article_archive
from tweet_to_docx import make_all_black, title_to_filename


TRACKING_QUERY_PREFIXES = ("utm_", "fbclid", "gclid", "igshid", "mc_", "ref")
SEND_EMAIL_SCRIPT = Path(__file__).resolve().parent / "send_email.py"
WEB_OUTDIR = OUTDIR / "web"

# Below this, extraction almost certainly got a notice or a fragment, not the article.
MIN_WEB_TEXT_CHARS = 500
CHALLENGE_WAIT_SECONDS = 30
# Bot-check and login walls are short; long articles may legitimately mention these phrases.
BLOCK_PAGE_MAX_CHARS = 2000
BLOCK_PAGE_PATTERN = re.compile(
    r"just a moment|attention required|performing security verification|verify(ing)? you are (not a bot|human)"
    r"|protect against malicious bots|enable javascript and cookies|access denied"
    r"|环境异常|完成验证后即可继续访问|人机验证|安全验证",
    re.IGNORECASE,
)


class ContentError(RuntimeError):
    """The fetched page does not contain the article."""


def normalize_url(url: str) -> str:
    parsed = urlparse(url.strip())
    query = [
        (key, value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        if not any(key.lower().startswith(prefix) for prefix in TRACKING_QUERY_PREFIXES)
    ]
    cleaned = parsed._replace(
        scheme=parsed.scheme.lower(),
        netloc=parsed.netloc.lower(),
        fragment="",
        query=urlencode(query, doseq=True),
    )
    normalized = urlunparse(cleaned)
    return normalized[:-1] if normalized.endswith("/") else normalized


def load_sent_history() -> dict[str, dict]:
    history = load_json_file(SENT_WEB_HISTORY_FILE, [])
    return {
        item["url"]: item
        for item in history
        if isinstance(item, dict) and item.get("url")
    }


def save_sent_history(history: dict[str, dict]) -> None:
    ensure_parent_dir(SENT_WEB_HISTORY_FILE)
    with open(SENT_WEB_HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(list(history.values()), f, ensure_ascii=False, indent=2)


def fetch_html(url: str) -> str:
    try:
        response = requests.get(
            url,
            headers={"User-Agent": USER_AGENT},
            timeout=30,
        )
        response.raise_for_status()
        if "charset" not in response.headers.get("content-type", "").lower():
            # requests assumes ISO-8859-1 here, which garbles UTF-8 pages.
            response.encoding = response.apparent_encoding
        return response.text
    except requests.HTTPError as exc:
        status_code = exc.response.status_code if exc.response is not None else None
        if status_code not in {401, 403, 429}:
            raise
        print(f"HTTP {status_code} from direct fetch, falling back to Playwright...")
    except requests.RequestException as exc:
        print(f"Direct fetch failed ({exc}), falling back to Playwright...")

    return fetch_html_with_playwright(url)


def _playwright_launch_kwargs() -> dict:
    kwargs = {"headless": True, "args": LAUNCH_ARGS}
    if CHROME_EXE:
        kwargs["executable_path"] = CHROME_EXE
    return kwargs


def _playwright_goto(page, url: str) -> None:
    page.goto(url, wait_until="domcontentloaded", timeout=60000)
    try:
        page.wait_for_load_state("networkidle", timeout=20000)
    except Exception:
        pass  # domcontentloaded already fired; proceed with whatever is loaded


def fetch_html_with_playwright(url: str) -> str:
    with sync_playwright() as p:
        browser = p.chromium.launch(**_playwright_launch_kwargs())
        context = browser.new_context(user_agent=USER_AGENT)
        page = context.new_page()
        _playwright_goto(page, url)
        for _ in range(CHALLENGE_WAIT_SECONDS):
            if not BLOCK_PAGE_PATTERN.search(page.title()):
                break
            page.wait_for_timeout(1000)
        html = page.content()
        context.close()
        browser.close()
        return html


def extract_article(html: str, fallback_title: str | None = None) -> tuple[str, list[str]]:
    readable = ReadabilityDocument(html)
    content_html = readable.summary(html_partial=True)
    title = readable.short_title() or fallback_title or "article"

    soup = BeautifulSoup(content_html, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()

    paragraphs = []
    for node in soup.find_all(["p", "h1", "h2", "h3", "blockquote", "li"]):
        text = re.sub(r"\s+", " ", node.get_text(" ", strip=True)).strip()
        if text and len(text) >= 20:
            paragraphs.append(text)

    if not paragraphs:
        fallback_soup = BeautifulSoup(html, "html.parser")
        text = fallback_soup.get_text("\n", strip=True)
        paragraphs = [
            re.sub(r"\s+", " ", line).strip()
            for line in text.splitlines()
            if len(re.sub(r"\s+", " ", line).strip()) >= 40
        ]

    return title.strip(), paragraphs


def content_problem(title: str, paragraphs: list[str]) -> str | None:
    """Say why this is not the article body, or None if it looks fine."""
    text = " ".join(paragraphs)
    if len(text) < BLOCK_PAGE_MAX_CHARS and BLOCK_PAGE_PATTERN.search(f"{title} {text}"):
        return "bot-check or blocked page"
    total_chars = sum(len(p) for p in paragraphs)
    if total_chars < MIN_WEB_TEXT_CHARS:
        return f"only {total_chars} chars extracted (minimum {MIN_WEB_TEXT_CHARS})"
    return None


def fetch_article(url: str, fallback_title: str | None = None) -> tuple[str, list[str], str]:
    """Return title, paragraphs and HTML; raise ContentError if the article can't be read."""
    html = fetch_html(url)
    title, paragraphs = extract_article(html, fallback_title)
    problem = content_problem(title, paragraphs)
    if problem:
        print(f"Direct result rejected ({problem}); retrying in a browser...")
        html = fetch_html_with_playwright(url)
        title, paragraphs = extract_article(html, fallback_title)
        problem = content_problem(title, paragraphs)
    if problem:
        raise ContentError(problem)
    return title, paragraphs, html


def extract_image_urls(html: str, base_url: str) -> list[str]:
    readable = ReadabilityDocument(html)
    soup = BeautifulSoup(readable.summary(html_partial=True), "html.parser")
    urls = []
    for image in soup.find_all("img"):
        source = image.get("src") or image.get("data-src")
        if source:
            absolute = urljoin(base_url, source)
            if absolute.startswith(("http://", "https://")) and absolute not in urls:
                urls.append(absolute)
    return urls


def build_docx(title: str, url: str, paragraphs: list[str], output_path: Path) -> None:
    doc = Document()

    heading = doc.add_heading(title or "(no title)", level=1)
    heading.alignment = WD_ALIGN_PARAGRAPH.LEFT

    meta = doc.add_paragraph()
    meta.add_run(url).font.size = Pt(9)
    doc.add_paragraph()

    for paragraph in paragraphs:
        p = doc.add_paragraph(paragraph)
        p.paragraph_format.space_after = Pt(6)

    make_all_black(doc)
    doc.save(output_path)


def send_docx(filepath: Path, title: str, send_to: str) -> bool:
    python_exe = PYTHON_EXE or sys.executable
    subject = title[:60] if title else filepath.stem
    result = subprocess.run(
        [
            python_exe,
            str(SEND_EMAIL_SCRIPT),
            "--to",
            send_to,
            "--subject",
            subject,
            "--attach",
            str(filepath),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if result.returncode == 0:
        print(f"Sent: {subject!r} → {send_to}")
        return True

    print(f"Email error: {result.stderr.strip()}", file=sys.stderr)
    return False


def main() -> None:
    parser = argparse.ArgumentParser(description="Send a shared web article to Kindle")
    parser.add_argument("--url", required=True, help="Web article URL")
    parser.add_argument("--title", default="", help="Optional title override from Shortcut")
    parser.add_argument("--source", default="manual", help="Optional source label")
    args = parser.parse_args()

    if not KINDLE_EMAIL:
        print("ERROR: KINDLE_EMAIL is required.", file=sys.stderr)
        sys.exit(1)
    if not GMAIL_USER or not GMAIL_APP_PASSWORD:
        print("ERROR: GMAIL_USER and GMAIL_APP_PASSWORD are required.", file=sys.stderr)
        sys.exit(1)

    normalized_url = normalize_url(args.url)
    history = load_sent_history()
    if normalized_url in history:
        print("SKIP: this web article was already sent before.")
        return

    try:
        title, paragraphs, html = fetch_article(args.url, args.title or None)
    except ContentError as exc:
        print(f"::error::Article not readable, nothing sent or archived: {normalized_url} ({exc})")
        sys.exit(1)
    image_urls = extract_image_urls(html, normalized_url)

    WEB_OUTDIR.mkdir(parents=True, exist_ok=True)
    url_digest = hashlib.sha1(normalized_url.encode("utf-8")).hexdigest()[:10]
    output_path = WEB_OUTDIR / f"{title_to_filename(title)}-{url_digest}.docx"
    build_docx(title, normalized_url, paragraphs, output_path)
    total_chars = sum(len(p) for p in paragraphs)
    print(f"Prepared {len(paragraphs)} paragraph(s), {total_chars} chars")

    archive_path = save_article_archive(
        url=normalized_url,
        title=title,
        text="\n\n".join(paragraphs),
        source=args.source,
        chars=total_chars,
        image_urls=image_urls,
    )
    print(f"Archived: {archive_path}")

    if send_docx(output_path, title, KINDLE_EMAIL):
        history[normalized_url] = {
            "url": normalized_url,
            "title": title,
            "source": args.source,
            "chars": total_chars,
        }
        save_sent_history(history)
        print(f"History updated: {SENT_WEB_HISTORY_FILE}")
    else:
        sys.exit(1)


if __name__ == "__main__":
    main()

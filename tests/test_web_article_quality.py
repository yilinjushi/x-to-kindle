"""Pages that were once saved and sent as if they were articles."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import send_web_article as web

CHALLENGE = [
    "Performing security verification",
    "This website uses a security service to protect against malicious bots. "
    "This page is displayed while the website verifies you are not a bot.",
    "Verification successful. Waiting for example.com to respond",
]
COPYRIGHT_ONLY = ["原创声明：本文系作者授权腾讯云开发者社区发表，未经许可，不得转载。", "如有侵权，请联系删除。"]
BODY = "This is a real paragraph of the article, long enough to be kept by the extractor. "


def page(paragraphs, title="A story"):
    return f"<html><head><title>{title}</title></head><body><article>{''.join(f'<p>{p}</p>' for p in paragraphs)}</article></body></html>"


GOOD_PAGE = page([BODY * 3] * 5)


class ContentProblemTests(unittest.TestCase):
    def test_rejects_known_bad_pages(self):
        self.assertIsNotNone(web.content_problem("Just a moment...", CHALLENGE))
        self.assertIsNotNone(web.content_problem("Just a moment...", CHALLENGE * 3))
        self.assertIsNotNone(web.content_problem("centos配置", COPYRIGHT_ONLY))
        self.assertIsNotNone(web.content_problem("Docs", []))

    def test_accepts_articles_including_ones_about_bot_checks(self):
        self.assertIsNone(web.content_problem("A story", [BODY] * 10))
        self.assertIsNone(web.content_problem("人机验证为什么越来越难", [BODY] * 40))


class FetchArticleTests(unittest.TestCase):
    def test_blocked_direct_fetch_recovers_in_browser(self):
        with patch.object(web, "fetch_html", return_value=page(CHALLENGE, "Just a moment...")), patch.object(
            web, "fetch_html_with_playwright", return_value=GOOD_PAGE
        ), patch("builtins.print"):
            title, paragraphs, html = web.fetch_article("https://example.com/a")
        self.assertEqual(title, "A story")
        self.assertEqual(html, GOOD_PAGE)
        self.assertGreater(len("".join(paragraphs)), 500)

    def test_unreadable_page_fails_without_sending_archiving_or_recording(self):
        blocked = page(CHALLENGE, "Just a moment...")
        with tempfile.TemporaryDirectory() as temporary, patch.object(
            web, "WEB_OUTDIR", Path(temporary)
        ), patch.object(web, "KINDLE_EMAIL", "a@example.com"), patch.object(
            web, "GMAIL_USER", "b@example.com"
        ), patch.object(web, "GMAIL_APP_PASSWORD", "x"), patch.object(
            web, "load_sent_history", return_value={}
        ), patch.object(web, "fetch_html", return_value=blocked), patch.object(
            web, "fetch_html_with_playwright", return_value=blocked
        ), patch.object(web, "send_docx") as send, patch.object(web, "save_article_archive") as archive, patch.object(
            web, "save_sent_history"
        ) as record, patch.object(sys, "argv", ["x", "--url", "https://example.com/a"]), patch("builtins.print"):
            with self.assertRaises(SystemExit) as raised:
                web.main()
        self.assertEqual(raised.exception.code, 1)
        for mock in (send, archive, record):
            mock.assert_not_called()

    def test_utf8_page_without_declared_charset_is_not_garbled(self):
        text = "It’s “quoted” — 中文正文。" * 20
        response = web.requests.Response()
        response.status_code = 200
        response._content = text.encode("utf-8")
        response.headers["content-type"] = "text/html"
        response.encoding = "ISO-8859-1"
        with patch.object(web.requests, "get", Mock(return_value=response)):
            self.assertEqual(web.fetch_html("https://example.com/a"), text)


if __name__ == "__main__":
    unittest.main()

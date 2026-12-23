# X Bookmarks to Kindle

This project fetches your X bookmarks, archives them, converts the long-form ones to DOCX, and emails each new one to Kindle.

Every extracted article is also preserved as Markdown with locally downloaded images and published as a framework-free static blog from `site/`.

## Public reading archive

- Durable source: Markdown under `archive/<year>/` in the private repository `yilinjushi/x-to-kindle-archive`, and images under `site/assets/`
- Workflows check the private repository out to `archive-repo/` with the `ARCHIVE_DEPLOY_KEY` deploy key and point `ARCHIVE_DIR` at `archive-repo/archive`. Local runs write to `archive/` (gitignored) unless `ARCHIVE_DIR` is set.
- Published output: plain HTML and CSS under `site/`
- Rebuild locally: `python build_site.py`
- Cloudflare Pages output directory: `site`
- No build command is required because the delivery workflows regenerate the HTML before committing.
- To publish recent bookmarks without sending them to Kindle, run the `Publish Bookmarks To Blog` workflow.
- Blog synchronization is on demand: the 同步 button in the site header calls the Pages Function `functions/api/sync.js`, which dispatches `Publish Bookmarks To Blog` (scan the latest 50 bookmarks, archive at most 10 new ones). It refuses while a run is in progress or within 3 minutes of the last one. The Pages project needs the encrypted variable `GITHUB_TOKEN`: a fine-grained token for `yilinjushi/x-to-kindle` with Actions: Read and write, plus `SYNC_PASSWORD`, which the button asks for once and remembers in the browser. Kindle delivery keeps its own 3-day cadence.
- Blog sync includes short posts and skips URLs already present in the archive, independently of Kindle sent history. Manual runs default to 15 bookmarks; increase `count` for a larger backlog.
- Any failed extraction or email makes the run fail visibly; successes are still committed, so the next run retries only what is missing. Deleted or unreadable posts only raise a warning.

## Knowledge base

The private archive repository only stores source articles. They are compiled into a searchable knowledge base in another private repository, which pulls new files from `archive/` every 3 days. The old `wiki/` there stopped on 2026-11-10 and is read-only.

## What counts as a long article

- Any native X Article is always eligible.
- Regular bookmarked posts are only sent when their extracted text length is at least `MIN_TEXT_CHARS`. Shorter posts are archived and published, but not sent.
- The default threshold is `1200` characters and can be changed with an environment variable.

## Duplicate protection

- Sent items are tracked by URL in `state/sent_articles.json`.
- If a bookmarked URL already exists there, it is skipped.
- This is more reliable than checking only whether a DOCX filename already exists.

## Local run

1. Install dependencies: `pip install -r requirements.txt`
2. Install Playwright Chromium: `python -m playwright install chromium`
3. Put your X login state in `x_session.json`
4. Set environment variables:
   `KINDLE_EMAIL`, `GMAIL_USER`, `GMAIL_APP_PASSWORD`
5. Run: `python fetch_bookmarks.py`

## GitHub Actions setup

The repository is public, so credentials live only in these repository secrets:

- `KINDLE_EMAIL`: your Send-to-Kindle email address
- `GMAIL_USER`: the Gmail sender account
- `GMAIL_APP_PASSWORD`: the Gmail app password
- `X_SESSION_JSON`: the full contents of your local `x_session.json`
- `ARCHIVE_DEPLOY_KEY`: private SSH key whose public half is a write-enabled deploy key on `yilinjushi/x-to-kindle-archive`

The workflow in `.github/workflows/kindle-delivery.yml` runs every 3 days at `11:00 UTC` (`19:00` UTC+8), starting 2026-09-25.

It also supports manual runs through `workflow_dispatch`.

## iPhone Share Shortcut Flow

For single web articles shared from iPhone:

- Use `.github/workflows/send-web-to-kindle.yml`
- Trigger it with `workflow_dispatch`
- Provide the article URL as the `url` input
- Sent web URLs are tracked in `state/sent_web_articles.json`.
- Bot-check pages and extractions under 500 characters are retried in a browser. If that fails too, the run fails and nothing is sent, archived or recorded, so the URL can be shared again.

## Tests

`python -m pytest -q` (needs `pip install -r requirements.txt pytest`). The `Tests` workflow runs them on every push that touches code.

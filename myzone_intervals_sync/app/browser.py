"""Headless Chromium logins for websites with no public API (Myzone, Stages Cloud).

Discovery mode logs in, browses a few pages and saves every JSON response it sees
(URL, status and a trimmed body) so the real data endpoints can be mapped. Request
headers, cookies and anything that looks like a password or token are not saved.
"""

from __future__ import annotations

import json
import logging
import re
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

log = logging.getLogger(__name__)
SECRET = re.compile(r"(pass(word)?|token|secret|session|cookie|auth)", re.I)
EMAIL_SEL = "input[type=email], input[name*=email i], input[id*=email i], input[name=Username], input[name*=user i]"
PASS_SEL = "input[type=password]"


def _redact(obj):
    if isinstance(obj, dict):
        return {k: ("<redacted>" if SECRET.search(k) else _redact(v)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_redact(v) for v in obj[:20]]  # keep the shape, not the whole history
    return obj


@contextmanager
def browser(storage_path: Path):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        log.info("Starting headless browser")
        b = p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"])
        ctx = b.new_context(
            storage_state=str(storage_path) if storage_path.exists() else None,
            user_agent=(
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
            locale="en-GB",
            timezone_id="Europe/London",
        )
        try:
            yield ctx
        finally:
            storage_path.parent.mkdir(parents=True, exist_ok=True)
            ctx.storage_state(path=str(storage_path))
            b.close()


def goto(page, url: str, attempts: int = 3) -> None:
    """Navigate with retries: some sites reset the first connection from a new client."""
    for n in range(1, attempts + 1):
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
            try:
                page.wait_for_load_state("networkidle", timeout=20000)
            except Exception:
                pass  # pages with constant background polling never go idle
            return
        except Exception as e:
            if n == attempts:
                raise
            log.warning("Loading %s failed (%s), retry %d/%d", url, str(e).splitlines()[0], n, attempts - 1)
            time.sleep(5 * n)


def login(page, url: str, email: str, password: str) -> None:
    log.info("Opening %s", url)
    goto(page, url)
    if not page.locator(PASS_SEL).count():
        log.info("Already signed in at %s", url)
        return
    log.info("Signing in at %s", page.url)
    page.locator(EMAIL_SEL).first.fill(email)
    page.locator(PASS_SEL).first.fill(password)
    page.locator(PASS_SEL).first.press("Enter")
    page.wait_for_load_state("networkidle")
    if page.locator(PASS_SEL).count():
        raise RuntimeError(f"Sign-in at {url} did not get past the password form")
    log.info("Signed in, now at %s", page.url)


def discover(
    ctx,
    name: str,
    login_url: str,
    email: str,
    password: str,
    visit: list[str],
    out_dir: Path,
    click_texts: tuple[str, ...] = (),
) -> Path:
    found: list[dict] = []

    def on_response(resp):
        ctype = resp.headers.get("content-type", "")
        if "json" not in ctype and not resp.url.lower().endswith(".fit"):
            return
        entry = {"url": resp.url, "method": resp.request.method, "status": resp.status, "content_type": ctype}
        if resp.request.post_data and not SECRET.search(resp.request.post_data or ""):
            entry["post_data"] = resp.request.post_data[:500]
        try:
            entry["body"] = _redact(resp.json()) if "json" in ctype else "<binary>"
        except Exception:
            entry["body"] = "<unreadable>"
        found.append(entry)

    page = ctx.new_page()
    page.on("response", on_response)
    page.on("framenavigated", lambda f: found.append({"navigated": f.url}) if f == page.main_frame else None)
    page.on("download", lambda d: found.append({"download": d.url, "filename": d.suggested_filename}))
    login(page, login_url, email, password)
    for url in visit:
        log.info("Discovery: visiting %s", url)
        try:
            goto(page, url)
            links = page.eval_on_selector_all(
                "a[href], [onclick], form[action]",
                "els => els.map(e => ({tag: e.tagName, text: (e.innerText||e.title||'').trim().slice(0,60),"
                " href: e.getAttribute('href'), onclick: e.getAttribute('onclick'),"
                " action: e.getAttribute('action')}))",
            )
            found.append({"page": page.url, "links": links[:300]})
            for text in click_texts:
                loc = page.get_by_text(text, exact=False)
                if loc.count():
                    log.info("Discovery: clicking '%s'", text)
                    loc.first.click()
                    try:
                        page.wait_for_load_state("networkidle", timeout=20000)
                    except Exception:
                        pass
        except Exception as e:  # keep going: partial results are still useful
            log.warning("Discovery visit %s failed: %s", url, e)
    found.append({"final_url": page.url, "title": page.title()})
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{name}-{datetime.now():%Y%m%d-%H%M%S}.json"
    out.write_text(json.dumps(found, indent=2, default=str))
    log.info("Discovery for %s saved %d responses to %s", name, len(found), out)
    return out

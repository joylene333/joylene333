"""
Downloads the PDFs of one category from the UAE Federal Tax Authority's Legislation page.

    python download_legislation.py                                  # Corporate Tax, into .\\downloads
    python download_legislation.py --category "VAT" --out C:\\Data\\VAT

Steps: open the page, choose the category, click Search, wait for the filtered list, go through every page
of it (--pages 1 for the first page only), then download the PDF of every row whose category tag matches
(rows of other categories are never downloaded). Files that
are already in the folder are skipped, so it can be run again to fetch only new ones.

Needs: pip install playwright. It uses the Edge already installed on Windows (--browser msedge, the
default there); elsewhere it uses Playwright's Chromium (python -m playwright install chromium).
"""

import argparse
import base64
import re
import sys
from pathlib import Path
from urllib.parse import unquote, urljoin, urlparse

from playwright.sync_api import sync_playwright

URL = "https://tax.gov.ae/en/Legislation.aspx"
CATEGORY = "#ctrlContentArea_ctlOpenData_ddlCategory"
SEARCH = "#ctrlContentArea_ctlOpenData_btnSearch"
FOUND = "#ctrlContentArea_ctlOpenData_lblResults_Screenreader"   # "12 Items found"
ROWS = ".commonTableNew > .row:not(.headerTable)"
NEXT = "#ctl00_ctrlContentArea_ctlOpenData_pgList_ctl00_LinkButtonNext"
PAGE_COUNT = ".pageCount"   # "Entries : 20 out of 52"


def safe_name(url: str) -> str:
    name = unquote(Path(urlparse(url).path).name) or "document.pdf"
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .") or "document.pdf"


def entries(page) -> tuple[int, int]:
    """How many rows the list has shown so far, and how many there are: one page alone has no count."""
    count = page.locator(PAGE_COUNT)
    if count.count() == 0:
        return 1, 1
    match = re.search(r"(\d+)\s*out of\s*(\d+)", count.first.inner_text())
    return (int(match.group(1)), int(match.group(2))) if match else (1, 1)


def fetch_in_page(page, url: str) -> tuple[int, bytes]:
    """
    Fetches a file through the page itself, so it goes the way the browser goes: its proxy (as on most work
    networks), its certificates and the site's cookies.
    """
    result = page.evaluate(
        """async url => {
            const response = await fetch(url, { credentials: 'include' });
            const bytes = new Uint8Array(await response.arrayBuffer());
            let text = '';
            for (let i = 0; i < bytes.length; i += 0x8000) text += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
            return { status: response.status, data: btoa(text) };
        }""",
        url)
    return result["status"], base64.b64decode(result["data"])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--category", default="Corporate Tax", help='the Category to choose (default "Corporate Tax")')
    parser.add_argument("--out", default="downloads", help="folder for the PDFs (default .\\downloads)")
    parser.add_argument("--pages", type=int, default=0, help="read only this many pages of the list (default: all)")
    parser.add_argument("--browser", default="msedge" if sys.platform == "win32" else "",
                        help="msedge or chrome to use an installed browser; empty for Playwright's Chromium")
    parser.add_argument("--executable", default="", help="path of a Chromium-based browser to use instead")
    parser.add_argument("--show", action="store_true", help="show the browser window while it works")
    args = parser.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as p:
        launch = {"headless": not args.show}
        if args.executable:
            launch["executable_path"] = args.executable
        elif args.browser:
            launch["channel"] = args.browser
        browser = p.chromium.launch(**launch)
        page = browser.new_page()
        page.set_default_timeout(60_000)

        # The page's own content is enough: its chat, survey and read-aloud add-ons need not finish loading.
        page.goto(URL, wait_until="domcontentloaded")
        page.wait_for_selector(FOUND, state="attached")
        before = page.locator(FOUND).inner_text().strip()
        print(f"Opened the page: {before} in all categories")

        # 1. The category. Matching the option's text means a renamed value on the site does not break it.
        options = page.locator(f"{CATEGORY} option").all_inner_texts()
        if args.category.strip().lower() not in (o.strip().lower() for o in options):
            print(f'No category "{args.category}". The page offers: {", ".join(o.strip() for o in options)}')
            return 2
        label = next(o.strip() for o in options if o.strip().lower() == args.category.strip().lower())
        page.select_option(CATEGORY, label=label)

        # 2. Search. The list is replaced in place, so wait for the result itself: every row now listed carries
        #    the chosen category (or the page says nothing was found).
        page.click(SEARCH)
        page.wait_for_function(
            """([rows, label]) => {
                const tags = [...document.querySelectorAll(rows + ' .tag_category')].map(t => t.textContent.trim().toLowerCase());
                const empty = document.querySelectorAll(rows).length === 0;
                return (tags.length > 0 && tags.every(t => t === label.toLowerCase())) || empty;
            }""",
            arg=[ROWS, label])
        found = page.locator(FOUND).inner_text().strip()
        print(f'Category "{label}": {found}')

        # 3. The PDF links of the rows of that category only, page after page of the list.
        downloads = []
        skipped = []
        page_number = 1
        while True:
            rows = page.locator(ROWS).all()
            print(f"  page {page_number}: {len(rows)} rows")
            for row in rows:
                tag = row.locator(".tag_category")
                category = tag.first.inner_text().strip() if tag.count() else ""
                title = row.locator(".col-md-7 .d-flex").first.inner_text().split("\n")[0].strip()
                links = row.locator(".downloadlinks a[href]")
                for i in range(links.count()):
                    href = links.nth(i).get_attribute("href") or ""
                    if ".pdf" not in href.lower():
                        continue
                    if category.lower() != label.lower():
                        skipped.append(f"{title} ({category})")
                        continue
                    url = urljoin(page.url, href)
                    if url not in (u for _, u in downloads):
                        downloads.append((title, url))
            # "Entries : 20 out of 52" says how far the list has come.
            shown, total = entries(page)
            if shown >= total or (args.pages and page_number >= args.pages):
                break
            # Go to the next page by its number (the site's own Next link does not always move on); a pager that
            # shows only some numbers gets its Next link instead.
            # The list is replaced in place: what it showed before (counter and first row) tells when it has moved on.
            look = "([count, rows]) => (document.querySelector(count)?.textContent || '') + '|' + (document.querySelector(rows)?.textContent || '')"
            before = page.evaluate(look, [PAGE_COUNT, ROWS])
            number = page.locator(".pagination a", has_text=re.compile(rf"^\s*{page_number + 1}\s*$"))
            following = number if number.count() else page.locator(f"{NEXT}[href]")
            if following.count() == 0:
                print(f"  no way to page {page_number + 1} was found; stopping at {shown} of {total}")
                break
            following.first.click()
            page_number += 1
            page.wait_for_function(f"([count, rows, before]) => ({look})([count, rows]) !== before",
                                   arg=[PAGE_COUNT, ROWS, before])
        if skipped:
            print(f"Left out {len(skipped)} rows of other categories: {skipped}")
        print(f"{len(downloads)} PDFs to download into {out.resolve()}")

        # 4. Download, through the browser itself.
        saved = 0
        for title, url in downloads:
            target = out / safe_name(url)
            if target.exists() and target.stat().st_size > 0:
                print(f"  already there: {target.name}")
                continue
            status, body = fetch_in_page(page, url)
            if status != 200 or not body.startswith(b"%PDF"):
                print(f"  FAILED ({status}): {title} <{url}>")
                continue
            target.write_bytes(body)
            saved += 1
            print(f"  saved {target.name} ({len(body) // 1024} KB)")

        browser.close()
    print(f"Done: {saved} downloaded, {len(downloads) - saved} already there or failed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

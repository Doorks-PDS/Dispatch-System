"""Atlas text browser for public product catalogs and developer documentation."""
import re
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

# Only public documentation and product pages are browsable. No account cookies or forms.
SITES = {
    "www.seclock.com": ("/catalog/products/",),
    "www.trudoor.com": ("/products/", "/collections/"),
    "www.adamsrite.com": ("/en/products/", "/en/solutions/"),
    "us.beasensors.com": ("/en/product/",),
    "www.doorcontrolsusa.com": ("/products/", "/product/"),
    "docs.github.com": ("/en/",),
    "render.com": ("/docs/",),
    "developers.openai.com": ("/api/", "/codex/"),
}
OPEN = re.compile(r"(?:(?:atlas|please|can you|could you)[, ]+)*(?:browse|open|visit|read|look at|go to)(?: the (?:page|website|link))?\s+(https://\S+)\s*", re.I)
LINK = re.compile(r"(?:please )?(?:follow|open|read|visit)(?: the)? link\s*#?(\d{1,2})[.!? ]*", re.I)


def reference_url(value):
    try:
        url = urlsplit(value)
        allowed = SITES.get(url.hostname, ())
        if (url.scheme != "https" or url.port not in (None, 443) or url.username is not None or
                url.password is not None or url.query or not url.path.startswith(allowed) or
                not re.fullmatch(r"/[a-z0-9/_.,~-]{1,500}", url.path, re.I) or ".." in url.path):
            return ""
        return urlunsplit(("https", url.hostname, url.path, "", ""))
    except ValueError:
        return ""


class Page(HTMLParser):
    def __init__(self, base):
        super().__init__()
        self.base = base
        self.skipped = 0
        self.tag = self.anchor = ""
        self.words, self.paragraphs, self.links = [], [], {}
        self.title = ""

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript", "svg", "template", "form"):
            self.skipped += 1
        if self.skipped:
            return
        if tag in ("title", "h1", "h2", "p", "a"):
            # An inline anchor can interrupt a paragraph.
            self.flush()
            self.tag = tag
            if tag == "a":
                self.anchor = reference_url(urljoin(self.base, dict(attrs).get("href") or ""))

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "svg", "template", "form"):
            self.skipped = max(0, self.skipped - 1)
        if not self.skipped and tag == self.tag:
            self.flush()

    def handle_data(self, data):
        if self.tag and not self.skipped:
            self.words.append(data)

    def flush(self):
        value = " ".join(" ".join(self.words).split())
        if value:
            if self.tag == "title":
                self.title = value[:140]
            elif self.tag == "a":
                if self.anchor and self.anchor != self.base:
                    self.links.setdefault(self.anchor, value[:100])
            elif len(self.paragraphs) < 12 and len(value) >= 12:
                self.paragraphs.append(value[:300])
        self.words, self.tag, self.anchor = [], "", ""


def read_page(url):
    with httpx.Client(timeout=6, follow_redirects=False, headers={"User-Agent":"AtlasReferenceReader/1.0","Accept":"text/html"}) as client:
        for _ in range(4):
            with client.stream("GET", url) as reply:
                if reply.is_redirect:
                    url = reference_url(urljoin(url, reply.headers.get("location", "")))
                    if not url:
                        raise ValueError("The destination is outside the supported public catalogs and documentation.")
                    continue
                reply.raise_for_status()
                if reply.headers.get("content-type","").split(";")[0].lower() != "text/html":
                    raise ValueError("This browser can read HTML pages.")
                data = bytearray()
                for chunk in reply.iter_bytes(32768):
                    data.extend(chunk)
                    if len(data) > 1600000:
                        raise ValueError("This page exceeds the browser size limit.")
                page = Page(url)
                page.feed(data.decode("utf-8", errors="replace"))
                page.close()
                page.flush()
                return page
    raise ValueError("The page redirected too many times.")


def handle(request, payload):
    text = payload.message.strip()
    direct, follow = OPEN.fullmatch(text), LINK.fullmatch(text)
    if not (direct or follow):
        return None
    if direct:
        url = reference_url(direct[1])
    else:
        previous = getattr(request.state, "atlas_browser_links", [])
        index = int(follow[1]) - 1
        if index < 0 or index >= len(previous):
            return {"answer":"Open a catalog or documentation page first, then choose one of its numbered links."}
        url = reference_url(previous[index])
    if not url:
        return {"answer":"Atlas can open public product pages from SECLOCK, TruDoor, Adams Rite, Door Controls USA and BEA, and documentation from GitHub, Render and OpenAI. Paste a direct page URL without a query string."}
    try:
        page = read_page(url)
    except httpx.HTTPError:
        return {"answer":"I couldn’t load that public page. Check the link or try another source."}
    except ValueError as error:
        return {"answer":str(error)}
    links = list(page.links.items())[:8]
    title = page.title or urlsplit(page.base).hostname
    # Short attributed excerpt; the user can open the original for the full text.
    snippet = " ".join(" ".join(page.paragraphs).split()[:24])
    if not snippet and not links:
        return {"answer": "I reached the page, but it returned no readable catalog content. It may need JavaScript or a supplier login.",
                "atlas_browser_links": [], "research_sources": [{"title":title,"url":page.base}]}
    lines = [title, page.base]
    if snippet:
        lines.append("Page excerpt\n“" + snippet + "…”")
    if links:
        lines.append("\n".join(f"{i}. {label}" for i, (_, label) in enumerate(links, 1)))
        lines.append("Open link 1–" + str(len(links)) if len(links)>1 else "Open link 1")
    return {"answer":"\n\n".join(lines), "atlas_browser_links":[u for u,_ in links],
            "research_sources":[{"title":title,"url":page.base}]}

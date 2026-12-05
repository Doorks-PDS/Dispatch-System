"""Extract catalog suggestions from a public product page already fetched by the reader."""
from html import unescape
from html.parser import HTMLParser
import json
import re
from urllib.parse import urljoin, urlsplit, urldefrag


def clean(value):
    if not isinstance(value, (str, int, float)):
        return ""
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", str(value))).split())


class ProductPage(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.meta = {}
        self.specs = {}
        self.documents = []
        self.heading = ""
        self.title = ""
        self.label = ""
        self.capture = None
        self.chunks = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        key = (attrs.get("property") or attrs.get("name") or attrs.get("itemprop") or "").lower()
        if key and tag in {"meta", "link"}:
            self.meta.setdefault(key, attrs.get("content") or attrs.get("href") or "")
        if tag == "script" and (attrs.get("type") or "").strip().lower() == "application/ld+json":
            target = "json"
        elif tag in {"h1", "title", "dt", "dd", "th", "td"}:
            target = tag
        elif key in {"sku", "mpn", "brand", "manufacturer"} and not self.capture:
            target = key
        else:
            return
        self.capture = (tag, target)
        self.chunks = []

    def handle_data(self, data):
        if self.capture:
            self.chunks.append(data)

    def handle_endtag(self, tag):
        if not self.capture or tag != self.capture[0]:
            return
        target = self.capture[1]
        raw = "".join(self.chunks)
        value = clean(raw) if target != "json" else ""
        self.capture = None
        if target == "json":
            try:
                self.documents.append(json.loads(raw))
            except (ValueError, RecursionError):
                pass
        elif target == "h1" and not self.heading:
            self.heading = value
        elif target == "title":
            self.title = value
        elif target in {"dt", "th"}:
            self.label = value.lower().rstrip(" :")
        elif target in {"td", "dd"}:
            if self.label:
                self.specs.setdefault(self.label, value)
                self.label = ""
            elif target == "td":
                self.label = value.lower().rstrip(" :")
        elif value:
            self.meta.setdefault(target, value)


def extract(html, url):
    page = ProductPage()
    page.feed(html)
    meta = page.meta
    products, nodes = [], {}
    stack = list(reversed(page.documents))
    while stack:
        node = stack.pop()
        if isinstance(node, list):
            stack.extend(reversed(node))
        if not isinstance(node, dict):
            continue
        if isinstance(node.get("@id"), str) and len(node) > 1:
            nodes[node["@id"]] = node
        types = node.get("@type", [])
        if isinstance(types, str):
            types = [types]
        if isinstance(types, list) and any(str(t).split("/")[-1] == "Product" for t in types):
            products.append(node)
        for key in ("@graph", "mainEntity", "hasVariant"):
            if isinstance(node.get(key), (list, dict)):
                stack.append(node[key])

    def same_page(node):
        candidate = node.get("url") or node.get("@id")
        try:
            return isinstance(candidate, str) and not candidate.startswith("#") and urldefrag(urljoin(url, candidate))[0].rstrip("/") == url.rstrip("/")
        except ValueError:
            return False

    matched = [p for p in products if same_page(p)]
    if len(matched) != 1 and page.heading:
        matched = [p for p in products if clean(p.get("name")).casefold() == page.heading.casefold()]
    product = matched[0] if len(matched) == 1 else products[0] if len(products) == 1 else {}
    brand = product.get("brand") or product.get("manufacturer")
    if isinstance(brand, list):
        brand = next(iter(brand), "")
    if isinstance(brand, dict):
        brand = brand.get("name") or nodes.get(str(brand.get("@id")), {}).get("name")
    picture = product.get("image") or meta.get("og:image:secure_url") or meta.get("og:image") or meta.get("twitter:image")
    if isinstance(picture, list):
        picture = next(iter(picture), "")
    if isinstance(picture, dict):
        picture = picture.get("url") or picture.get("contentUrl")
    try:
        image = urljoin(url, picture) if isinstance(picture, str) and picture.strip() else ""
        if urlsplit(image).scheme != "https":
            image = ""
    except ValueError:
        image = ""
    specs = page.specs if len(products) <= 1 else {}
    part = (product.get("mpn") or product.get("sku") or meta.get("mpn") or meta.get("sku") or
            meta.get("product:retailer_item_id") or next((specs[k] for k in
            ("manufacturer part number", "manufacturer part #", "part number", "part #", "mpn", "model number", "sku") if specs.get(k)), ""))
    description = (product.get("description") or product.get("name") or page.heading or
                   meta.get("og:description") or meta.get("description") or meta.get("og:title") or page.title)
    return {"part_number": clean(part)[:160], "manufacturer": clean(brand or meta.get("product:brand") or
            meta.get("brand") or specs.get("manufacturer") or specs.get("brand"))[:160],
            "description": clean(description)[:1500], "image_url": image[:1500],
            "supplier": clean(meta.get("og:site_name"))[:160]}

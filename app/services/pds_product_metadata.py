"""Extract catalog suggestions from a public product page already fetched by the reader."""
from html import unescape
from html.parser import HTMLParser
import json
import re
from urllib.parse import urljoin, urlsplit, urldefrag, parse_qs, unquote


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
        self.store_products = []
        self.inertia_summary = {}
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
        elif tag == "script" and attrs.get("id") == "inertia-page" and attrs.get("type") == "application/json":
            target = "inertia"
        elif tag == "script" and (attrs.get("type") or "").strip().lower() == "application/json" and (
                "product" in (attrs.get("id") or "").lower() or "data-product-json" in attrs):
            target = "store_product"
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
        value = clean(raw) if target not in ("json", "store_product", "inertia") else ""
        self.capture = None
        if target == "inertia":
            try:
                doc = json.loads(raw)
            except (ValueError, RecursionError):
                return
            if isinstance(doc, dict) and doc.get("component") == "Catalog/Products/Show":
                props = doc.get("props")
                if isinstance(props, dict) and isinstance(props.get("summary"), dict):
                    self.inertia_summary = props["summary"]
        elif target in ("json", "store_product"):
            try:
                documents = self.documents if target == "json" else self.store_products
                documents.append(json.loads(raw))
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


def extract(html, url, *, selection=None):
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
    # Product options can be rendered by JavaScript from a public Shopify product block.
    # Match the current product and selected variant before using an embedded SKU.
    page_url = urlsplit(url)
    slug = page_url.path.rstrip("/").rsplit("/", 1)[-1]
    if (page_url.hostname in ("seclock.com", "www.seclock.com") and
            page_url.path.startswith("/catalog/products/") and page.inertia_summary and
            clean(page.inertia_summary.get("slug")).casefold() == unquote(slug).casefold()):
        summary = page.inertia_summary
        descriptions = summary.get("descriptions")
        entries = descriptions.get("product-description") if isinstance(descriptions, dict) else None
        description = next((clean(row.get("short")) or clean(row.get("long"))
                            for row in entries if isinstance(row, dict) and (row.get("short") or row.get("long"))),
                           "") if isinstance(entries, list) else ""
        vendor = summary.get("vendor")
        brand_name = clean(vendor.get("display_name")) if isinstance(vendor, dict) else ""
        product = {**product, "sku": clean(summary.get("sku")) or product.get("sku"),
                   "brand": brand_name or product.get("brand"),
                   "description": description or product.get("description") or summary.get("product_line")}
    stores = [s for s in page.store_products if isinstance(s, dict) and s.get("handle") == slug
              and isinstance(s.get("variants"), list) and s["variants"]]
    if len(stores) == 1:
        store = stores[0]
        variant_id = parse_qs(page_url.query).get("variant", [""])[0]
        choices = [v for v in store["variants"] if isinstance(v, dict) and
                   (not variant_id or str(v.get("id")) == variant_id)]
        variant = choices[0] if len(choices) == 1 else {}
        product = {**product, "name": store.get("title") or product.get("name"),
                   "brand": store.get("vendor") or product.get("brand"),
                   "sku": variant.get("sku"), "mpn": variant.get("mpn")}
        if len(store["variants"]) > 1 or variant_id:
            meta = {k: v for k, v in meta.items() if k not in ("mpn", "sku", "product:retailer_item_id")}
            page.specs = {}
        if selection is not None and not (variant.get("sku") or variant.get("mpn")):
            selection["unresolved"] = True
    elif selection is not None and len(products) > 1 and len(matched) != 1:
        selection["unresolved"] = True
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
            ("manufacturer part number", "manufacturer part #", "part number", "part no.", "part #", "p/n", "mpn", "model number", "model", "sku") if specs.get(k)), ""))
    description = (product.get("description") or product.get("name") or page.heading or
                   meta.get("og:description") or meta.get("description") or meta.get("og:title") or page.title)
    return {"part_number": clean(part)[:160], "manufacturer": clean(brand or meta.get("product:brand") or
            meta.get("brand") or specs.get("manufacturer") or specs.get("brand"))[:160],
            "description": clean(description)[:1500], "image_url": image[:1500],
            "supplier": clean(meta.get("og:site_name"))[:160]}

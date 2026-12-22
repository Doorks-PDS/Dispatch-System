"""Extract catalog suggestions from a public product page already fetched by the reader."""
from decimal import Decimal
from html import unescape
from html.parser import HTMLParser
import json
import re
from urllib.parse import urljoin, urlsplit, parse_qs, unquote


def clean(value):
    if not isinstance(value, (str, int, float)):
        return ""
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", str(value))).split())


def public_price(offer):
    """One public unit offer only. Never substitute MSRP, ranges, cost or internal prices."""
    if not isinstance(offer,dict) or clean(offer.get('priceCurrency')).upper()!='USD':
        return ''
    raw=clean(offer.get('price'))
    if not re.fullmatch(r'[0-9]{1,8}(?:[.][0-9]{1,2})?',raw) or Decimal(raw)<=0:
        return ''
    return format(Decimal(raw),'.2f')


def blocked(title):
    return bool(re.search(r"(?i)\b(?:sign[ -]?in|log[ -]?in|access denied|access .*restricted|"
                          r"just a moment|verify (?:you are|you're) human|enable javascript|"
                          r"(?:page|product|item) not found|request blocked|captcha)\b",title))


class ProductPage(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.meta = {}
        self.specs = {}
        self.documents = []
        self.store_products = []
        self.variation_forms = []
        self.visible_codes = set()
        self.inertia_summary = {}
        self.app_product = {}
        self.heading = ""
        self.title = ""
        self.label = ""
        self.capture = None
        self.chunks = []

    def app_data(self, raw):
        # Only parse known, inert JSON envelopes. Never execute marketplace scripts or
        # search arbitrary nested objects such as recommendations or cart items.
        try:
            doc=json.loads(raw)
        except (TypeError,ValueError,RecursionError):
            return
        props=doc.get("props") if isinstance(doc,dict) else None
        if not isinstance(props,dict):
            return
        if doc.get("component")=="Catalog/Products/Show" and isinstance(props.get("summary"),dict):
            self.inertia_summary=props["summary"]
        page=props.get("pageProps")
        if isinstance(page,dict) and isinstance(page.get("product"),dict):
            self.app_product=page["product"]

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = set((attrs.get("class") or "").lower().split())
        if tag == "form" and "data-product_variations" in attrs:
            try:
                choices = json.loads(attrs["data-product_variations"])
            except (TypeError, ValueError, RecursionError):
                choices = []
            # A false or empty list means the store resolves options interactively.
            self.variation_forms.append(choices if isinstance(choices, list) else [])
        if attrs.get("data-page"):
            self.app_data(attrs["data-page"])
        mime=(attrs.get("type") or "").partition(";")[0].strip().lower()
        key = (attrs.get("property") or attrs.get("name") or attrs.get("itemprop") or "").lower()
        if key and tag in {"meta", "link"}:
            self.meta.setdefault(key, attrs.get("content") or attrs.get("href") or "")
        if tag == "script" and mime == "application/ld+json":
            target = "json"
        elif tag == "script" and attrs.get("id") in ("inertia-page","__NEXT_DATA__") and mime == "application/json":
            target = "inertia"
        elif tag == "script" and mime == "application/json" and (
                "product" in (attrs.get("id") or "").lower() or "data-product-json" in attrs):
            target = "store_product"
        elif not self.capture and (key=="description" and tag!="meta" or
                re.search(r"\bproduct(?:__|-)description\b",attrs.get("class") or "",re.I)):
            target="product_copy"
        elif tag in {"h1", "title", "dt", "dd", "th", "td"}:
            target = tag
        elif tag in {"span","strong","b"} and "sku" in classes and not self.capture:
            target = "visible_code"
        elif key in {"sku", "mpn", "brand", "manufacturer","model"} and tag not in {"meta","link"} and not self.capture:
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
            self.app_data(raw)
        elif target in ("json", "store_product"):
            try:
                documents = self.documents if target == "json" else self.store_products
                documents.append(json.loads(raw))
            except (ValueError, RecursionError):
                pass
        elif target == "visible_code":
            if value and value.casefold() not in {"n/a", "na", "none", "sku", "unavailable"}:
                self.visible_codes.add(value)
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
    products, nodes, main = [], {}, []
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
        if isinstance(node.get("mainEntity"), dict):
            main.append((node, node["mainEntity"]))
        for key in ("@graph", "mainEntity", "hasVariant"):
            if isinstance(node.get(key), (list, dict)):
                stack.append(node[key])

    page_url = urlsplit(url)
    slug = unquote(page_url.path.rstrip("/").rsplit("/", 1)[-1])
    query=parse_qs(page_url.query)
    requested_sku=query.get("sku",[])
    requested_variant=query.get("variant",[])
    if selection is not None:
        selection["blocked"]=blocked(page.heading or page.title) or blocked(page.title) and not page.heading

    def same_page(node):
        candidate = node.get("url") or node.get("@id")
        if not candidate or not isinstance(candidate,str) or candidate.startswith("#"):
            return None
        try:
            other=urlsplit(urljoin(url,candidate))
            if (other.hostname,other.path.rstrip("/"))!=(page_url.hostname,page_url.path.rstrip("/")):
                return False
            params=parse_qs(other.query)
            return all(params[key]==query[key] for key in ("sku","variant") if key in query and key in params)
        except ValueError:
            return False

    possible=[p for p in products if same_page(p) is not False]
    if requested_sku:
        possible=[p for p in possible if requested_sku==[clean(p.get("sku"))]]
    if requested_variant:
        possible=[p for p in possible if requested_variant==[clean(p.get("productID"))] or
                  (isinstance(p.get("url"),str) and parse_qs(urlsplit(p["url"]).query).get("variant")==requested_variant)]
    declared = [item for parent,item in main if same_page(parent) is not False]
    preferred = [p for p in possible if any(p is item or isinstance(item.get("@id"),str)
                 and item["@id"] and item["@id"] == p.get("@id") for item in declared)]
    matched=preferred if len(preferred)==1 else [p for p in possible if same_page(p)]
    if len(matched)!=1 and page.heading:
        matched=[p for p in possible if clean(p.get("name")).casefold()==page.heading.casefold()]
    product=matched[0] if len(matched)==1 else possible[0] if len(possible)==1 else {}
    app=page.app_product
    if app and (app.get("slug") or app.get("handle"))==slug:
        if isinstance(app.get("variants"),list) and app["variants"]:
            page.store_products.append(dict(app,handle=slug))
        elif not requested_variant and (not requested_sku or requested_sku==[clean(app.get("sku"))]):
            product={**product,**app,"mpn":app.get("manufacturerPartNumber") or app.get("mpn"),
                     "name":app.get("name") or app.get("title")}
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
        choices = [v for v in store["variants"] if isinstance(v, dict) and
                   (not requested_variant or requested_variant==[str(v.get("id"))])
                   and (not requested_sku or requested_sku==[str(v.get("sku"))])]
        variant = choices[0] if len(choices) == 1 else {}
        product = {**product, "name": store.get("title") or product.get("name"),
                   "brand": store.get("vendor") or product.get("brand"),
                   "sku": variant.get("sku"), "mpn": variant.get("mpn"),
                   "description": store.get("description") or product.get("description"),
                   "image": variant.get("featured_image") or variant.get("image") or
                            ((store.get("featured_image") or store.get("images") or product.get("image"))
                             if len(store["variants"])==1 else ""),
                   "offers": None}
        if len(store["variants"]) > 1 or requested_variant or requested_sku:
            meta = {k: v for k, v in meta.items() if k not in ("mpn", "sku", "product:retailer_item_id","og:image","og:image:secure_url","twitter:image")}
            page.specs = {}
        if selection is not None and not (variant.get("sku") or variant.get("mpn")):
            selection["unresolved"] = True
    elif (products and not product) or len(stores)>1:
        if selection is not None:
            selection["unresolved"] = True
        meta={k:v for k,v in meta.items() if k not in ("sku","mpn","product:retailer_item_id")}
        page.specs={}
    # WooCommerce publishes selectable options in a passive JSON attribute.
    # A parent SKU, generic photo or first listed variation is not a selection.
    if page.variation_forms:
        variants=page.variation_forms[0] if len(page.variation_forms)==1 else []
        filters={k:v for k,v in query.items() if k.startswith('attribute_')}
        variation_id=query.get('variation_id',[])
        choices=[]
        for item in variants:
            if not isinstance(item,dict):
                continue
            if variation_id and variation_id!=[clean(item.get('variation_id'))]:
                continue
            if requested_variant and requested_variant!=[clean(item.get('variation_id'))]:
                continue
            if requested_sku and requested_sku!=[clean(item.get('sku'))]:
                continue
            attributes=item.get('attributes')
            if filters and (not isinstance(attributes,dict) or
                    any([clean(attributes.get(k))]!=v for k,v in filters.items())):
                continue
            choices.append(item)
        choice=choices[0] if len(choices)==1 else {}
        verified=bool(choice and (clean(choice.get("sku")) or clean(choice.get("mpn"))))
        if selection is not None:
            if verified:
                selection.pop("unresolved",None)
            else:
                selection["unresolved"]=True
        product={**product, "sku":choice.get("sku"), "mpn":choice.get("mpn"),
                 "image":choice.get("image") if verified else "", "offers":None}
        meta={k:v for k,v in meta.items() if k not in ("sku","mpn","model","product:retailer_item_id",
              "og:image","og:image:secure_url","twitter:image","price","product:price:amount")}
        page.specs={}
    offers=product.get("offers")
    if isinstance(offers,list):
        offers=offers[0] if len(offers)==1 else None
    if isinstance(offers,dict) and set(offers)=={"@id"} and isinstance(offers["@id"], str):
        offers=nodes.get(offers["@id"],{})
    if not isinstance(offers,dict):
        offers={}
    if offers.get("sku") and clean(offers["sku"])!=clean(product.get("sku")):
        offers={}
    seller=offers.get("seller")
    if isinstance(seller,dict):
        seller=seller.get("name")
    if selection is not None and not selection.get("unresolved"):
        price=public_price(offers)
        if not price and not product.get("offers") and not stores and len(products)<=1:
            price=public_price(dict(price=meta.get("product:price:amount") or meta.get("price"),
                                    priceCurrency=meta.get("product:price:currency") or meta.get("pricecurrency")))
        gated=re.search(r"\b(?:sign[ -]?in|log[ -]?in)\b[^<>]{0,60}\b(?:cost|price|pricing)\b",html,re.I)
        if price and not gated:
            selection["public_price"]=price
    brand = product.get("brand") or product.get("manufacturer")
    if isinstance(brand, list):
        brand = next(iter(brand), "")
    if isinstance(brand, dict):
        brand = brand.get("name") or nodes.get(str(brand.get("@id")), {}).get("name")
    picture = product.get("image") or meta.get("og:image:secure_url") or meta.get("og:image") or meta.get("twitter:image")
    if selection is not None and selection.get("unresolved"):
        picture=""
    if isinstance(picture, list):
        picture = next(iter(picture), "")
    if isinstance(picture, dict):
        picture = picture.get("url") or picture.get("contentUrl") or picture.get("src")
    try:
        image = urljoin(url, picture) if isinstance(picture, str) and picture.strip() else ""
        parsed_image=urlsplit(image)
        if (parsed_image.scheme!="https" or not parsed_image.hostname or parsed_image.username
                or parsed_image.password or parsed_image.port not in (None,443)):
            image = ""
    except ValueError:
        image = ""
    specs = page.specs if len(products) <= 1 else {}
    manufacturer_number=next((specs[k] for k in ("manufacturer part number","manufacturer part #","manufacturer part no.","manufacturer part no","mfr part no","mfr part no.",
        "mfr. part #","mfr part #","mfr part number","mfr. part no.","mpn") if specs.get(k)),"")
    part = (product.get("mpn") or meta.get("mpn") or manufacturer_number or product.get("sku") or
            meta.get("sku") or meta.get("product:retailer_item_id") or next((specs[k] for k in
            ("part number","part no.","part #","p/n","sku") if specs.get(k)), ""))
    if not part and page.heading and not (products or stores or page.variation_forms or requested_variant or requested_sku):
        if len(page.visible_codes)==1:
            part=next(iter(page.visible_codes))
        elif not page.visible_codes:
            part=meta.get("model") or specs.get("model number")
    name=product.get("name") or page.heading
    description=(product.get("description") or meta.get("product_copy") or
                 (name if clean(name).casefold()!=clean(part).casefold() else "") or
                 meta.get("og:description") or meta.get("description") or meta.get("og:title") or page.title)
    return {"part_number": clean(part)[:160], "manufacturer": clean(brand or meta.get("product:brand") or
            meta.get("brand") or specs.get("manufacturer") or specs.get("brand"))[:160],
            "description": clean(description)[:1500], "image_url": image[:1500],
            "supplier": clean(seller or meta.get("og:site_name"))[:160]}


async def read_page(url):
    """Read an already validated HTTPS page, allowing a store to normalize its trailing slash."""
    import httpx
    from fastapi import HTTPException
    original = httpx.URL(url)
    current = original
    headers = {"User-Agent":"Mozilla/5.0 (compatible; DoorksProductReader/2.0; +https://www.doorks.com)",
               "Accept":"text/html,application/xhtml+xml"}
    async with httpx.AsyncClient(timeout=12, follow_redirects=False, trust_env=False) as client:
        for attempt in range(2):
            async with client.stream("GET", current, headers=headers) as response:
                if response.status_code in (301,302,303,307,308):
                    location=response.headers.get("location","")
                    if re.search(r"/(?:log-?in|sign-?in)(?:[/?#]|$)",location,re.I):
                        raise HTTPException(422,"The supplier requires sign-in. Upload a screenshot of the selected product")
                    # Never follow a different host, product, port, or changed variant selection.
                    try:
                        target=current.join(location)
                        slash=current.copy_with(path=current.path.rstrip("/") if current.path.endswith("/") else current.path+"/")
                    except (ValueError,httpx.InvalidURL):
                        target=slash=None
                    if attempt or not target or target!=slash or target==original:
                        raise HTTPException(400,"Open the product and paste its final HTTPS link.")
                    current=target
                    continue
                if response.status_code in (401,403,429):
                    raise HTTPException(422,"The supplier requires sign-in or limits public reading. Upload a screenshot of the selected product")
                response.raise_for_status()
                media=response.headers.get("content-type","").partition(";")[0].strip().lower()
                if media not in {"text/html","application/xhtml+xml"}:
                    raise HTTPException(400,"URL does not point to an HTML product page")
                content=bytearray()
                async for chunk in response.aiter_bytes():
                    content.extend(chunk[:2_500_000-len(content)])
                    if len(content)>=2_500_000:
                        break
                encoding=(response.charset_encoding or "utf-8").lower()
                if encoding not in {"utf-8","iso-8859-1","windows-1252","cp1252"}:
                    encoding="utf-8"
                return content.decode(encoding,"replace")

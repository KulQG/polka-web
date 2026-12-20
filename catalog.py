import json
import math
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

ORIGIN = "https://lk.lib-nn.ru"
PAGE_SIZE = 25
NETWORK_ERRORS = (OSError, ValueError, UnicodeError)
REQUEST_SLOTS = threading.BoundedSemaphore(6)
EDITION_POOL = ThreadPoolExecutor(max_workers=6)
VOID_TAGS = set("area base br col embed hr img input link meta param source track wbr".split())


class Node:
    def __init__(self, tag, attributes=()):
        self.tag = tag
        self.attributes = dict(attributes)
        self.children = []

    def find(self, class_name=None, *, tag=None, element_id=None):
        for child in self.children:
            if isinstance(child, str):
                continue
            if (not class_name or class_name in child.attributes.get("class", "").split()) and (
                not tag or tag == child.tag
            ) and (not element_id or element_id == child.attributes.get("id")):
                yield child
            yield from child.find(class_name, tag=tag, element_id=element_id)

    def text(self):
        if self.tag in ("script", "style"):
            return ""
        return " ".join(" ".join(
            child if isinstance(child, str) else child.text() for child in self.children
        ).split())

    def text_of(self, class_name):
        child = next(self.find(class_name), None)
        return child.text() if child else ""


class Markup(HTMLParser):
    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.root = Node("")
        self.stack = [self.root]
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.handle_startendtag(tag, attrs)
        if tag not in VOID_TAGS:
            self.stack.append(self.stack[-1].children[-1])

    def handle_startendtag(self, tag, attrs):
        self.stack[-1].children.append(Node(tag, attrs))

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                return

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def request(path, params=None, *, ajax=False):
    headers = {"User-Agent": "Polka-NN/1.0", "Accept": "application/json" if ajax else "text/html"}
    if ajax:
        headers["X-Requested-With"] = "XMLHttpRequest"
    url = ORIGIN + path + ("?" + urlencode(params) if params else "")
    with REQUEST_SLOTS, urlopen(Request(url, headers=headers), timeout=12) as response:
        return response.read(4_000_000).decode("utf-8-sig")


def normalize(value):
    return " ".join(re.findall(r"[\w]+", value.casefold().replace("ё", "е")))


def short_address(value):
    return re.sub(r"^г\.?\s*Нижний Новгород,\s*", "", value, flags=re.I)


def address_key(value):
    value = normalize(short_address(value))
    value = re.sub(r"\b(?:ул(?:ица)?|пр(?:оспект)?|пер(?:еулок)?|д(?:ом)?(?=\s+\d))\s+", "", value)
    return value.replace(" ", "")


def number(value):
    return int(value) if re.fullmatch(r"[0-9]+", str(value)) else None


def coordinates(row):
    try:
        latitude, longitude = (float(row.attributes[f"data-shui-{axis}"])
                               for axis in ("latitude", "longitude"))
    except (KeyError, ValueError, TypeError):
        return {"latitude": None, "longitude": None}
    if not (math.isfinite(latitude) and math.isfinite(longitude)
            and abs(latitude) <= 85 and abs(longitude) <= 180 and (latitude or longitude)):
        return {"latitude": None, "longitude": None}
    return {"latitude": latitude, "longitude": longitude}


def display_name(name):
    # The catalogue uses codes such as “06:ф2” in its internal branch directory.
    return "" if re.match(r"^\d{1,3}\s*:", name) else name


def parse_libraries(root):
    dialog = next(root.find(element_id="SetupQueryFundDialog-View"), None)
    if dialog is None:
        return {}
    libraries = {}
    for entry in dialog.find("shui-row"):
        branch_id = number(entry.attributes.get("data-shui-id"))
        address = short_address(entry.text_of("shui-address"))
        if branch_id and address:
            district = entry.text_of("shui-cbs")
            district = re.sub(r'^["«]?Централизованная библиотечная система["»]?\s*', "", district)
            libraries[branch_id] = {
                "id": branch_id, "address": address, "key": address_key(address),
                "name": display_name(entry.text_of("shui-name")), "district": district, **coordinates(entry),
            }
    return libraries


def directories(libraries):
    # Several branches can share an address, but the upstream search accepts their IDs.
    return sorted(libraries.values(), key=lambda branch: (
        normalize(branch["address"]), normalize(branch["name"]), branch["id"],
    ))


def author_suggestions(query):
    response = json.loads(request("/suggest_plain.ajax", {
        "queryCatalogue": 1, "queryField": "author", "queryFilter": query,
        "resultPageSize": 50, "resultPageNumber": 1,
    }, ajax=True))
    return response.get("suggestions", [])


def matches_author(query, value):
    actual = normalize(value).split()
    if not actual:
        return False
    wanted = normalize(query).split()
    if not wanted or not any(token == actual[0] for token in wanted):
        return False
    return all(token in actual or (len(token) == 1 and any(part.startswith(token) for part in actual[1:]))
               for token in wanted)


def search_path(title, author_choice, address_ids, page):
    conditions = []
    if author_choice:
        conditions.append({
            "fieldTag": "author", "operator": "EQUALS",
            "value": {"id": str(author_choice["id"]), "alias": author_choice["alias"]},
        })
    if title:
        conditions.append({
            "fieldTag": "title", "operator": "MORPHOLOGICALLY_EQUALS", "value": {"alias": title},
        })
    if conditions:
        conditions[0]["logic"] = None
    return {
        "searchType": "COMBINED", "queryCatalogue": 1,
        "queryForm": json.dumps(conditions, ensure_ascii=False),
        "queryFund": json.dumps({"enabled": True, "libraries": address_ids}) if address_ids else "",
        "resultShowMode": "WEBFORM", "resultPageSize": PAGE_SIZE,
        "resultPageNumber": page, "resultSortTag": "title", "resultSortDir": "ASCENDING",
    }


def parse_search(root):
    pane = next(root.find(element_id="paneResult_COMBINED"), None)
    if pane is None:
        raise ValueError("Не найден блок результатов")
    editions = []
    for row in pane.find("shui-search-result-row"):
        paths = (urlsplit(link.attributes.get("href", "")).path for link in row.find(tag="a"))
        fund_path = next((path for path in paths if re.fullmatch(r"/fund/1/[0-9]+", path)), "")
        title = row.text_of("shui-record-title")
        if not title or not fund_path:
            continue
        fields = {}
        for element in row.find("shui-record-value"):
            label, _, value = element.text().partition(":")
            fields[label.strip()] = value.strip()
        record = int(fund_path.rsplit("/", 1)[1])
        work_title = re.split(r"\s+:\s+|\s+/\s+", title, maxsplit=1)[0].strip(" «»")
        editions.append({
            "id": record, "title": title, "workTitle": work_title,
            "author": fields.get("Автор(ы)", ""), "year": fields.get("Год", ""),
            "publisher": fields.get("Издательство", ""), "url": f"{ORIGIN}/card/1/{record}",
        })
    status = " ".join(row.text() for row in list(pane.find("shui-fix-row"))[:1])
    totals = re.search(r"из\s+([\d\s]+?)(?:\s+Страница|$)", status)
    pages = re.search(r"Страница\s+\d+\s+из\s+(\d+)", status)
    return editions, int("".join(totals[1].split())) if totals else len(editions), int(pages[1]) if pages else 1


def parse_fund(root, libraries):
    listing = next(root.find("shui-library-list"), None)
    if listing is None:
        raise ValueError("Не найден список филиалов")
    holdings = []
    for row in listing.find("shui-library-instance-info"):
        branch_id = number(row.attributes.get("data-shui-id"))
        if branch_id is None:
            continue
        branch = libraries.get(branch_id, {})
        position = ({"latitude": branch["latitude"], "longitude": branch["longitude"]}
                    if branch.get("latitude") is not None else coordinates(row))
        address = short_address(row.text_of("shui-library-address")) or branch.get("address", "")
        holdings.append({
            "id": branch_id, "name": display_name(row.text_of("shui-library-name")) or branch.get("name", ""),
            "address": address, "key": branch.get("key") or address_key(address) or f"id-{branch_id}",
            "district": branch.get("district") or row.text_of("shui-library-cbs"),
            "funded": number(row.attributes.get("data-shui-funded")),
            "available": number(row.attributes.get("data-shui-available")), "timestamp": "",
            **position,
        })
    return holdings


CACHE = {}
CACHE_LOCK = threading.Lock()
# The catalogue gives one availability snapshot per edition and branch.
# A short shared cache keeps repeated searches from issuing the same requests.
def cached(key, ttl, load):
    now = time.monotonic()
    with CACHE_LOCK:
        for old_key, (expiry, _) in list(CACHE.items()):
            if expiry <= now:
                del CACHE[old_key]
        entry = CACHE.get(key)
    if entry:
        return entry[1]
    result = load()
    with CACHE_LOCK:
        if len(CACHE) >= 512:
            del CACHE[next(iter(CACHE))]
        CACHE[key] = (time.monotonic() + ttl, result)
    return result


def library_directory():
    def fetch():
        libraries = parse_libraries(Markup(request("/")).root)
        if not libraries:
            raise ValueError("Каталог не вернул адреса")
        return libraries
    return cached("libraries", 3600, fetch)


def availability(record, branch):
    def fetch():
        response = json.loads(request("/library_fund_info.ajax", {
            "catalogue": 1, "record": record, "library": branch,
        }, ajax=True))
        available = number(response.get("available"))
        if available is None:
            raise ValueError("Каталог не вернул остаток")
        return available, number(response.get("funded")), str(response.get("timestamp") or "")
    return cached(("availability", record, branch), 30, fetch)


def load_holdings(record, libraries, address_ids):
    try:
        html = cached(("fund", record), 90, lambda: request(f"/fund/1/{record}"))
        holdings = parse_fund(Markup(html).root, libraries)
    except NETWORK_ERRORS:
        return {"id": record, "holdings": [], "error": True}
    checked = []
    for holding in holdings:
        if address_ids and holding["id"] not in address_ids:
            continue
        holding = holding.copy()
        if holding["available"] is None:
            try:
                available, funded, timestamp = availability(record, holding["id"])
                holding.update(available=available, timestamp=timestamp)
                if funded is not None:
                    holding["funded"] = funded
            except NETWORK_ERRORS:
                pass
        checked.append(holding)
    return {"id": record, "holdings": checked, "error": False}

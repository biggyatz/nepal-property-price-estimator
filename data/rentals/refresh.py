"""Refresh the rental finder page (and, optionally, an office page), on request only.

    python rentals/refresh.py --work DIR --spaces-center LAT,LON [--offices-center LAT,LON]
                              [--since YYYY-MM-DD] [--skip npb hamrobazaar ...]

DIR must hold the page's current data, spaces.json, which is updated in place. With
--offices-center it must also hold offices.json, the data of an office rentals page.
Only listings posted since the last collection (less a week) are fetched; known listings are
kept, and a listing seen again replaces its older copy. Property facts and the listing's link
are kept; names, phone numbers, e-mails and descriptions never are.
"""
import argparse, datetime as dt, html, json, os, re, statistics as st, subprocess, sys, threading, time, unicodedata
HERE = os.path.dirname(os.path.abspath(__file__)); DATA = os.path.dirname(HERE)
sys.path.insert(0, DATA)
import pandas as pd
import crawl_sites as c
from geocode import km, in_nepal, key as gkey, load as load_geo, nominatim
from nepal_units import area_sqft
from places import locality_from_text, split_address

TODAY = dt.datetime.now(dt.timezone(dt.timedelta(hours=5, minutes=45))).date()   # Nepal time
# Places OpenStreetMap's search does not resolve, or puts in the wrong part of the city.
PLACE_FIX = {"Mid Baneshwor|Kathmandu": [27.6905, 85.336], "Mahadevsthan|Kathmandu": [27.6808, 85.3411], "Koteshwor|Kathmandu": [27.6787, 85.3441]}
EXTRA_PLACES = {"Koteshwor": "Kathmandu", "Mahadevsthan": "Kathmandu", "Tinkune": "Kathmandu", "Jadibuti": "Kathmandu", "Sinamangal": "Kathmandu",
                "Pepsicola": "Kathmandu", "Mid Baneshwor": "Kathmandu", "New Baneshwor": "Kathmandu", "Shantinagar": "Kathmandu", "Subidhanagar": "Kathmandu",
                "Balkumari": "Lalitpur", "Kausaltar": "Bhaktapur", "Lokanthali": "Bhaktapur"}

def log(*a): print(*a, file=sys.stderr, flush=True)

def num(v):
    m = re.search(r"\d[\d,]*(?:\.\d+)?", str(v if v is not None else ""))
    return float(m.group().replace(",", "")) if m else None

SQFT = re.compile(r"([\d,]{3,7}(?:\.\d+)?)\s*(?:sq\.?\s*ft|sqft|sq\.?\s*feet|square\s*f(?:ee|oo)t)", re.I)
def floor_area(*texts):
    for t in texts:
        m = SQFT.search(str(t or ""))
        if m and 50 <= (num(m.group(1)) or 0) <= 200000:
            return num(m.group(1))
    return None

def vocabulary():
    d = pd.read_csv(os.path.join(DATA, "property_listings.csv"), usecols=["locality", "district"]).dropna()
    v = d.groupby(["locality", "district"]).size().reset_index(name="n")
    v = v[v.n >= 3].sort_values("n").drop_duplicates("locality", keep="last")
    out = {l.lower(): (l, k) for l, k in zip(v.locality, v.district) if len(l) >= 4}
    out.update({l.lower(): (l, k) for l, k in EXTRA_PLACES.items()})
    return out
VOCAB = vocabulary()

def place(addr, title):
    loc, _, dist = split_address(addr, title)
    l2, d2 = locality_from_text(f"{addr or ''} , {title or ''}", VOCAB)
    if l2 and (not loc or not dist or loc.lower() not in VOCAB):
        loc, dist = l2, d2
    return loc, dist

# ------------------------------------------------------------------ sources
def nepalhomes(since):
    cats = {"Office Space": "5d7e7586f62e89458418c2da", "Shop Space": "5d7e7594f62e89458418c2db", "Land": "5d662c7b8f12c7035cd39315", "House": "5d660cb27682d03f547a6c4a"}
    for cat, cid in cats.items():
        for page in range(1, 90):
            _, s = c.fetch(f"https://www.nepalhomes.com/search?find_property_purpose=5d660baf7682d03f547a6c48&find_property_category={cid}&page={page}")
            items = [c.nepalhomes_record(x) for x in c._nh_items(s) if x.get("slug_url")]
            time.sleep(2)
            new = [r for r in items if (r["published"] or "") >= since]
            for r in new:
                park = lat = lon = built = None
                if cat == "Office Space":
                    try:
                        _, p = c.fetch(r["url"]); time.sleep(2)
                        d = json.loads(re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', p, re.S).group(1))
                        x = d["props"]["pageProps"]["propertydetails"]["data"]["data"]["properties"]
                        b, lp = x.get("building") or {}, x.get("location_property") or {}
                        n = (num(b.get("parking_car")) or 0) + (num(b.get("parking_bike")) or 0)
                        park = "yes" if n else "no" if b.get("parking_car") is not None or b.get("parking_bike") is not None else None
                        built = num(lp.get("built_area"))
                        if built and "met" in (c._nh_name(lp.get("built_area_unit")) or "").lower():
                            built *= 10.764
                        m = re.search(r"!2d([\d.]+)!3d([\d.]+)", x.get("map_src") or "")
                        if m: lat, lon = float(m.group(2)), float(m.group(1))
                    except c.Challenged:
                        raise
                    except Exception as e:
                        log("nepalhomes detail", r["url"], e)
                label = (r["price_label"] or "").lower()
                yield dict(source="Nepal Homes", url=r["url"], title=r["title"], category=cat, place=", ".join(x for x in (r["area"], r["district"]) if x),
                           locality=r["area"], district=r["district"], floor=floor_area(r["title"]) or built, land=area_sqft(r["total_area"]),
                           rent=r["price"], rent_note="" if not label or "month" in label else label, listed=r["published"], parking=park, lat=lat, lon=lon)
            if not new:
                break

def jaggaghar(since):
    for page in range(120):
        items = json.loads(c.fetch(c.JG_API.format(page * 50))[1])["results"]
        time.sleep(2)
        for x in items:
            if x.get("listing_type") != "rent" or (x.get("created_at") or "")[:10] < since:
                continue
            r = c.jaggaghar_record(x)
            floor = floor_area(r["title"]) or (num(x.get("built_up_area")) if "sq" in (x.get("built_up_area_unit") or "") else None)
            per, p = (r["pricing_structure"] or "") == "sqft", num(r["price"])
            park = sum(num(x.get(k)) or 0 for k in ("counter_parking_spot", "counter_car_parking_spot", "counter_bike_parking_spot"))
            loc, dist = place(r["location"], r["title"])
            yield dict(source="Jagga Ghar", url=r["url"], title=r["title"], category=r["category"], place=r["location"], locality=loc, district=dist,
                       floor=floor, land=area_sqft(r["land_area"]), rent=(p * floor if per and p and floor else p) or None,
                       rent_note="per sq ft" if per and not floor else "", listed=r["published"], parking="yes" if park else None, lat=num(r["lat"]), lon=num(r["lon"]))
        if not items or (items[-1].get("created_at") or "")[:10] < since:
            break

WANTED = re.compile(r"shutter|godown|warehouse|storage|kitchen|catering|restaurant|banquet|party-|hall|office|commercial|business|factory|industr|space|cafe|building|floor", re.I)
def sitemap_site(name, index, parse, delay, limit):
    def run(since):
        urls = c.sitemap_urls(index, lambda u: "/property/" in u and re.search(r"rent|lease", u, re.I) and WANTED.search(u))
        todo = sorted((u for u, m in urls.items() if (m or "") >= since and u not in KNOWN), key=lambda u: urls[u], reverse=True)[:limit]
        log(name, "to read:", len(todo))
        for u in todo:
            try:
                final, page = c.fetch(u); r = parse(u, final, page)
            except c.Challenged:
                raise
            except Exception as e:
                log(name, u, e); continue
            finally:
                time.sleep(delay)
            if r.get("gone"):
                continue
            text = " ".join(c.lines_of(page))
            if name == "Basobaas":
                if r.get("purpose") not in ("Rent", "Lease"): continue
                m = re.search(r"(\d+) Parking", text)
                unit = (r.get("price_unit") or "").lower()
                loc, dist = place(r.get("address"), r.get("title"))
                try: listed = str(dt.datetime.strptime(r.get("updated") or "", "%b %d, %Y").date())
                except ValueError: listed = urls[u]
                yield dict(source=name, url=u, title=r.get("title"), category=r.get("category"), place=r.get("address"), locality=loc, district=dist,
                           floor=floor_area(r.get("title"), r.get("Built Up Area")), land=area_sqft(r.get("Land Area")), rent=num(r.get("price")),
                           rent_note="" if not unit or "month" in unit else unit, listed=listed, parking="yes" if m and int(m.group(1)) else None)
            else:
                addr = ", ".join(x for x in (r.get("area"), r.get("city")) if x)
                loc, dist = place(addr, r.get("title"))
                d = c.lines_of(page); own = " ".join(d[d.index("Description"):d.index("Details")]) if "Description" in d and "Details" in d else ""
                yield dict(source=name, url=u, title=r.get("title"), category=(r.get("property_type") or "").split(",")[0], place=addr, locality=loc, district=dist,
                           floor=floor_area(r.get("title"), r.get("property_size"), own), land=area_sqft(r.get("land_area")), rent=num(r.get("price")), rent_note="",
                           listed=r.get("published") or urls[u], parking="yes" if re.search(r"parking", own, re.I) else None, lat=r.get("lat"), lon=r.get("lon"))
    return run

NS_API = "https://nepalspace.com/wp-json/wp/v2/"
NS_KINDS = [("Land", "Land"), ("Shutter", "Shop Space"), ("Warehouse", "Godown"), ("Office", "Office Space"), ("Commercial", "Commercial")]   # first match wins
NS_LABELS = {"Property Id:", "Price:", "Property Size:", "Property Lot Size:", "Rooms:", "Bedrooms:", "Bathrooms:", "Facing direction:", "Property Condition:",
             "Road Size:", "Road Type:", "Furnishing:", "Property Features", "Other Features", "Map", "What's Nearby", "Page Views Statistics",
             "Address:", "City:", "Area:", "State/County:", "Zip:", "Country:", "Open In Google Maps", "Property Details"}
NS_RENT = re.compile(r"\brent(?:al)?(?:\s+price)?\W*(?:(?:NPR|Rs)\W*)?([\d,]+(?:\.\d+)?)\s*(lakh)?(?:\W*(?:per)?\W*(sq))?", re.I)
NS_ANY = re.compile(r"(?:NPR|Rs)\W*[\d,]+(?:\.\d+)?(?:\s*lakhs?)?\W*(?:/|per)\s*month", re.I)
def parse_nepalspace(page):
    """Facts from one property page; None when the page turns out to describe something for sale.
    The page's map coordinates are the agency's own office, so they are not read."""
    L = c.lines_of(page)
    o = L.index("Overview"); a = L.index("Property Address", o); d = L.index("Property Id:", a)
    def field(name, lo, hi=None):                        # the address block is a..d: the page footer has the agency's own address
        if name not in L[lo:hi]: return []
        i = L.index(name, lo) + 1; j = i
        while j < min(len(L), i + 6) and L[j] not in NS_LABELS: j += 1
        return [x for x in L[i:j] if x != ","]
    own = " ".join(L[o:a])                               # the description: numbers are read from it, the text is not kept
    price = " ".join(field("Price:", d))
    if re.search(r"a+n+a+|ropani|dhur|kat+ha", price, re.I) or (re.search(r"\bfor sale\b", own, re.I) and not re.search(r"\b(?:rent|lease|let)\b", own, re.I)):
        return None
    m, rent, per_sqft = re.search(r"NPR\s*([\d.,]+)", price), None, False
    if m:                                                # written "NPR 250.000" for 2,50,000
        rent, per_sqft = num(re.sub(r"[.,]", "", m.group(1))), bool(re.search(r"sq", price, re.I))
    else:                                                # several units with their own rents: no single rent to give
        said = {(num(x[0]) * (1e5 if x[1] else 1), bool(x[2])) for x in NS_RENT.findall(own) if num(x[0])}
        if len(said) == 1 and len(set(NS_ANY.findall(own))) <= 1: rent, per_sqft = said.pop()
    size, sizes = num(" ".join(field("Property Size:", d))), {num(x) for x in SQFT.findall(own)}
    lot = re.search(r"land area\W*([\d.]+\s*(?:ropani|a+n+a+|dhur|kat+ha|bigha))", own, re.I)
    return {"address": " ".join(field("Address:", a, d)[:1]), "city": " ".join(field("City:", a, d)[:1]).replace(" Metropolitan City", ""), "area": " ".join(field("Area:", a, d)[:1]),
            "rent": rent, "per_sqft": per_sqft, "floor": size if size and size >= 50 else sizes.pop() if len(sizes) == 1 else None,
            "land": lot and lot.group(1), "parking": bool(re.search(r"parking", own, re.I))}

def nepalspace(since):
    def names(t):
        d = json.loads(c.fetch(f"{NS_API}{t}?per_page=100&_fields=id,name")[1]); time.sleep(1.5)
        return {x["id"]: html.unescape(x["name"]) for x in d}
    kinds, purposes, statuses = names("property_category"), names("property_action_category"), names("property_status")
    for page in range(1, 40):
        items = json.loads(c.fetch(f"{NS_API}estate_property?per_page=50&page={page}&orderby=date&order=desc"
                                   "&_fields=date,link,title,property_category,property_action_category,property_status")[1])
        time.sleep(1.5)
        for x in items:
            named = lambda k, t: " / ".join(t.get(i, "") for i in x.get(k) or [])
            cat = next((v for w, v in NS_KINDS if w in named("property_category", kinds)), None)
            if x["date"][:10] < since or x["link"] in KNOWN or not cat or "Rent" not in named("property_action_category", purposes) \
                    or re.search(r"rent out|sold|not available", named("property_status", statuses), re.I):
                continue
            title = unicodedata.normalize("NFKC", html.unescape(x["title"]["rendered"]))
            try:
                r = parse_nepalspace(c.fetch(x["link"])[1])
            except c.Challenged:
                raise
            except Exception as e:
                log("Nepal Space", x["link"], e); continue
            finally:
                time.sleep(1.5)
            if not r:
                continue
            addr = ", ".join(v for v in (r["area"] or r["address"], r["city"] if r["area"] else None) if v)
            loc, dist = place(addr, title)
            floor = floor_area(title) or r["floor"]
            yield dict(source="Nepal Space", url=x["link"], title=title, category=cat, place=addr, locality=loc, district=dist, floor=floor, land=area_sqft(r["land"]),
                       rent=r["rent"] * floor if r["per_sqft"] and r["rent"] and floor else r["rent"], rent_note="per sq ft" if r["per_sqft"] and not floor else "",
                       listed=x["date"][:10], parking="yes" if r["parking"] else None)
        if len(items) < 50 or items[-1]["date"][:10] < since:
            break

HB_QUERIES = ["shutter for rent", "godown for rent", "warehouse for rent", "kitchen for rent", "restaurant for rent", "restaurant on rent kathmandu", "hall for rent",
              "office for rent", "office space", "office space for rent", "commercial space for rent", "commercial building rent", "land for rent", "land on lease",
              "koteshwor rent", "baneshwor rent", "tinkune rent", "balkumari rent"]
def hamrobazaar(since):
    f = lambda n: os.path.join(WORK, n)
    for n in ("hb_search.jsonl", "hb_details.jsonl"):
        if os.path.exists(f(n)): os.remove(f(n))
    subprocess.run(["node", os.path.join(DATA, "crawl_hamrobazar.js"), "/detail/for-rent-", f("hb_search.jsonl"), *HB_QUERIES], timeout=2400)
    cards = [json.loads(l) for l in open(f("hb_search.jsonl"))] if os.path.exists(f("hb_search.jsonl")) else []
    # Card text is "<title><condition><price><seller><age>": only title and price are read from it.
    cards = {r["url"]: re.match(r"(.+?)(?:Brand new|Like new|Used|Not working)([\d,]+)?", r["text"] or "", re.S) for r in cards}
    cards = {u: m for u, m in cards.items() if m and (space_kind(m.group(1), hb_cat(u)) or is_office(m.group(1), hb_cat(u)))}
    open(f("hb_urls.txt"), "w").write("\n".join(u for u in cards if u not in KNOWN))
    json.dump(list(VOCAB), open(f("hb_places.json"), "w"))
    log("Hamrobazaar found", len(cards), "relevant rentals")
    subprocess.run(["node", os.path.join(HERE, "hamrobazaar_details.js"), f("hb_urls.txt"), f("hb_places.json"), f("hb_details.jsonl")], timeout=3000)
    for d in (json.loads(l) for l in open(f("hb_details.jsonl"))):
        title, price = cards[d["url"]].group(1).strip(), num(cards[d["url"]].group(2))
        m = re.search(r"(\d+|an?)\s*(minute|hour|day|week|month|year)", d["posted"] or "")
        if not m: continue
        ago = {"minute": 0, "hour": 0, "day": 1, "week": 7, "month": 30, "year": 365}[m.group(2)] * (int(m.group(1)) if m.group(1).isdigit() else 1)
        loc, dist = place(None, title)
        if not loc and d["place"]: loc, dist = VOCAB[d["place"]]
        cat = "Godown" if re.search(r"godown|tahara|warehouse", d["type"] or "", re.I) else hb_cat(d["url"])
        yield dict(source="Hamrobazaar", url=d["url"], title=title, category=cat, place=None, locality=loc, district=dist,
                   floor=floor_area(d["sqft"] and d["sqft"] + " sqft", title), land=area_sqft(d["land"]), rent=price if price and price >= 3000 else None,
                   rent_note="", listed=str(TODAY - dt.timedelta(days=ago)), parking="yes" if d["parking"] else None)
def hb_cat(u):
    s = u.split("/detail/")[1].split("/")[0]
    return "Shop Space" if "shutter" in s else "Office Space" if "office" in s else "Land" if s.endswith("-land") else ""

# ------------------------------------------------------------------ which page a listing belongs on
SALE = re.compile(r"\bsale\b|\bsell\b|bikri|बिक्री|बिक्रि|chahiye|chaiyo|wanted|needed|required|looking for|^\s*need\b|self[- ]catering", re.I)
HOME = re.compile(r"\bbhk\b|\bflat\b|apartment|single room|rooms? for rent|\d\s*(?:bed|rooms?\b)|room\W+(?:and\W+)?\d?\s*kitchen|hostel|student|family|कोठा|bhadama", re.I)
KITCHEN = re.compile(r"kitchen|catering|restaurant|restro|resturant|restaurent|cafe|café|banquet|party ?palace|party ?venue|hotel|food ?court|\bbhoj\b|canteen|bakery", re.I)
GODOWN = re.compile(r"godown|godam|go-down|warehouse|store ?house|storage|tahara|factory|industr|workshop|open space|\bhall\b|गोदाम", re.I)
SHUTTER = re.compile(r"shutter|shop space|\bshops?\b|सटर|pasal", re.I)
BUSINESS = re.compile(r"commercial|business|office|building for rent|whole building|ground floor", re.I)
OFFICE = re.compile(r"office|co-?working|commercial (?:space|floor|building|hall)|business space|corporate|(?:whole|entire) building|full floor|floor for rent|hall for rent", re.I)
def space_kind(title, cat):
    t = title or ""
    if SALE.search(t) or (HOME.search(t) and not re.search(r"commercial|restaurant|catering|godown|godam|warehouse|shutter", t, re.I)): return None
    if KITCHEN.search(t): return "Kitchen & catering"
    if GODOWN.search(t) or cat == "Godown": return "Godown & big space"
    if SHUTTER.search(t) or cat == "Shop Space": return "Shutter"
    if cat == "Land": return "Land for lease"
    return "Commercial space" if BUSINESS.search(t) or cat in ("Business", "Office", "Office Space", "Commercial") else None
def is_office(title, cat):
    t = title or ""
    return not (SALE.search(t) or HOME.search(t) or SHUTTER.search(t) or KITCHEN.search(t) or re.search(r"godown|godam|warehouse|\bland\b", t, re.I)) \
        and bool(OFFICE.search(t) or cat in ("Office", "Office Space"))

# ------------------------------------------------------------------ build
def locate(rows, limit):
    geo = {**load_geo(), **PLACE_FIX}
    for r in rows:
        pt, how = None, None
        k = gkey(r["locality"], r["district"])
        if r["locality"] and r["district"] and k not in geo and limit > 0:
            limit -= 1
            try:
                p = nominatim(f"{r['locality']}, {r['district']}, Nepal"); mid = geo.get(gkey(None, r["district"]))
                geo[k] = p if p and (not mid or km(mid, p) < 40) else None
            except Exception as e:
                log("place lookup stopped:", e); limit = 0
        if r.get("lat") and r.get("lon") and in_nepal(r["lat"], r["lon"]): pt, how = (r["lat"], r["lon"]), "pin"
        elif r["locality"] and geo.get(k): pt, how = geo[k], "locality"
        r["pt"], r["geo"] = pt, how

def summarise(offices, center):
    age = lambda r: (TODAY - dt.date.fromisoformat(r["listed"][:10])).days if r.get("listed") else 9999
    def stats(rs):
        rents = [r["rent"] for r in rs if r["rent"]]
        per = [r["rent"] / r["sqft"] for r in rs if r["rent"] and r["sqft"] and 15 <= r["rent"] / r["sqft"] <= 400]
        q = st.quantiles(rents, n=4) if len(rents) >= 4 else [None] * 3
        return {"n": len(rs), "n_rent": len(rents), "median_rent": round(st.median(rents)) if rents else None, "mean_rent": round(st.mean(rents)) if rents else None,
                "p25": q[0] and round(q[0]), "p75": q[2] and round(q[2]), "n_per": len(per), "median_per_sqft": round(st.median(per), 1) if per else None}
    recent = [r for r in offices if age(r) <= 183]
    area = [r for r in recent if r["km"] is not None and r["km"] <= 2.5]
    valley = [r for r in recent if r["district"] in ("Kathmandu", "Lalitpur", "Bhaktapur")]
    bands = [("Under 1,000 sq ft", 0, 1000), ("1,000–2,000 sq ft", 1000, 2000), ("2,000–3,500 sq ft", 2000, 3500), ("Over 3,500 sq ft", 3500, 1e9)]
    by = lambda rs: [{"band": b, **stats([r for r in rs if r["sqft"] and lo <= r["sqft"] < hi])} for b, lo, hi in bands]
    return {"center": center, "area_km": 2.5, "today": str(TODAY), "area": stats(area), "valley": stats(valley), "bands": by(area), "bands_valley": by(valley),
            "parking_share_area": round(100 * sum(r["parking"] == "yes" for r in area) / len(area)) if area else None}

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", required=True); ap.add_argument("--since")
    pt = lambda s: tuple(float(x) for x in s.split(","))
    ap.add_argument("--spaces-center", type=pt, required=True); ap.add_argument("--offices-center", type=pt)
    ap.add_argument("--skip", nargs="*", default=[]); ap.add_argument("--npb-max", type=int, default=150)
    a = ap.parse_args(); WORK = a.work
    load = lambda n: json.load(open(os.path.join(WORK, n)))
    old_s = load("spaces.json")
    old_o = load("offices.json") if a.offices_center else {"summary": {"today": str(TODAY)}, "offices": []}
    if isinstance(old_s, list): old_s = {"collected": "2026-11-27", "spaces": old_s}
    KNOWN = {r["url"] for r in old_s["spaces"]} | {r["url"] for r in old_o["offices"]}
    since = a.since or str(dt.date.fromisoformat(min(old_s["collected"], old_o["summary"]["today"])) - dt.timedelta(days=7))
    log("listings since", since)
    sources = {"nepalhomes": nepalhomes, "jaggaghar": jaggaghar, "nepalspace": nepalspace, "hamrobazaar": hamrobazaar,
               "basobaas": sitemap_site("Basobaas", "https://basobaas.com/sitemap.xml", c.parse_basobaas, 1.5, 300),
               "npb": sitemap_site("Nepal Property Bazaar", "https://nepalpropertybazaar.com/sitemap.xml", c.parse_npb, 6.0, a.npb_max)}
    found, report = {}, {}
    def work(name, fn):
        n = 0
        try:
            for r in fn(since):
                r["title"] = (c.clean(re.sub(r"\[phone\]|📞", "", r["title"] or "")) or "")[:140]
                r = c.scrub(r); found[r["url"]] = r; n += 1
            report[name] = f"ok, {n} read"
        except c.Challenged: report[name] = f"asked us to slow down after {n}"
        except Exception as e: report[name] = f"stopped after {n}: {type(e).__name__} {e}"
        log(name, report[name])
    ts = [threading.Thread(target=work, args=x) for x in sources.items() if x[0] not in a.skip]
    [t.start() for t in ts]; [t.join() for t in ts]
    rows = list(found.values()); locate(rows, 80)
    # Listings that missed a place lookup last time get another try; "wanted" ads are dropped.
    for page, center in ((old_s["spaces"], a.spaces_center), (old_o["offices"], a.offices_center)):
        page[:] = [r for r in page if not SALE.search(r["title"] or "")]
        retry = [r for r in page if r["km"] is None and r.get("locality") and r.get("district")]
        locate(retry, 30)
        for r in retry:
            p = r.pop("pt"); r["km"] = round(km(center, p), 1) if p else None
    def merge(old, new):
        d = {r["url"]: r for r in old}; before = len(d); d.update({r["url"]: r for r in new})
        return sorted(d.values(), key=lambda r: r.get("listed") or "", reverse=True), len(d) - before
    def base(r, center):
        return {"source": r["source"], "url": r["url"], "title": r["title"], "locality": r["locality"], "district": r["district"], "listed": r["listed"],
                "km": round(km(center, r["pt"]), 1) if r["pt"] else None, "geo": r["geo"]}
    spaces, offices = [], []
    for r in rows:
        k = space_kind(r["title"], r["category"])
        if k:
            size = r["floor"] or r["land"]
            spaces.append({**base(r, a.spaces_center), "kind": k, "place": r["place"], "sqft": round(size) if size else None, "rent": round(r["rent"]) if r["rent"] else None, "rent_note": r["rent_note"]})
        if a.offices_center and is_office(r["title"], r["category"]):
            f, rent = r["floor"], r["rent"]
            offices.append({**base(r, a.offices_center), "sqft": round(f) if f else None, "rent": round(rent) if rent and 3000 <= rent <= 3e6 and not r["rent_note"] else None,
                            "parking": r["parking"], "fits": 1200 <= f <= 4000 if f else None})
    s, ns = merge(old_s["spaces"], spaces); o, no = merge(old_o["offices"], offices)
    for r in o: r.pop("age", None)
    json.dump({"collected": str(TODAY), "spaces": s}, open(os.path.join(WORK, "spaces.json"), "w"), ensure_ascii=False)
    if a.offices_center: json.dump({"summary": summarise(o, a.offices_center), "offices": o}, open(os.path.join(WORK, "offices.json"), "w"), ensure_ascii=False)
    print(json.dumps({"since": since, "sources": report, "spaces": {"total": len(s), "new": ns}, "offices": {"total": len(o), "new": no}}, indent=1))

"""Business rules and guardrails. REST, MCP and the agent all go through here."""
import hashlib, json, math, os, secrets, sqlite3, threading, time, uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CITY = {"bengaluru": (12.9716, 77.5946), "mumbai": (19.0760, 72.8777), "delhi": (28.6139, 77.2090),
        "hyderabad": (17.3850, 78.4867), "chennai": (13.0827, 80.2707), "pune": (18.5204, 73.8567)}
ALIASES = {"bangalore": "bengaluru", "new delhi": "delhi", "bombay": "mumbai", "peanuts": "peanut",
           "nuts": "tree_nut", "tree nuts": "tree_nut", "eggs": "egg", "milk": "dairy"}
FLOW = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
HIGH_VALUE, CONFIRM_TTL = 2000, 600
STEP = int(os.getenv("SIM_STEP_SECONDS", "30"))

def load(name): return json.loads((ROOT / "data" / f"{name}.json").read_text(encoding="utf-8"))
RESTAURANTS = {r["id"]: r for r in load("restaurants")}
DISHES = {d["id"]: d for d in load("dishes")}

db = sqlite3.connect(os.getenv("DB_PATH", str(ROOT / "twiggy.db")), check_same_thread=False)
db.row_factory = sqlite3.Row
lock = threading.RLock()
db.executescript("""
CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY, email TEXT UNIQUE, pw TEXT, profile TEXT);
CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY, user_id TEXT);
CREATE TABLE IF NOT EXISTS carts(user_id TEXT, dish_id TEXT, qty INTEGER, PRIMARY KEY(user_id, dish_id));
CREATE TABLE IF NOT EXISTS previews(id TEXT PRIMARY KEY, user_id TEXT, snapshot TEXT, total INTEGER,
  expires REAL, used INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS orders(id TEXT PRIMARY KEY, user_id TEXT, items TEXT, total INTEGER,
  placed REAL, cancelled INTEGER DEFAULT 0);
""")

def q(sql, *args):
    with lock:
        rows = db.execute(sql, args).fetchall()
        db.commit()
        return rows

class Rule(ValueError):
    """A request that breaks a business rule or guardrail."""

# ---------- auth and profile ----------
def norm(value):
    v = str(value).strip().lower()
    return ALIASES.get(v, v)

def clean_profile(p):
    diet = norm(p.get("diet") or "nonveg").replace("-", "")
    city = norm(p.get("city") or "bengaluru")
    budget = p.get("budget")
    if diet not in ("veg", "jain", "eggetarian", "nonveg"): raise Rule("diet must be veg, jain, eggetarian or nonveg")
    if city not in CITY: raise Rule(f"city must be one of {sorted(CITY)}")
    if budget is not None and (not isinstance(budget, (int, float)) or budget <= 0): raise Rule("budget must be positive")
    lat, lng = p.get("lat"), p.get("lng")
    return {"diet": diet, "city": city, "budget": budget, "address": str(p.get("address") or ""),
            "allergens": sorted({norm(a) for a in p.get("allergens") or []}),
            "lat": CITY[city][0] if lat is None else float(lat), "lng": CITY[city][1] if lng is None else float(lng)}

def _hash(password, salt):
    return hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1).hex()

def issue_token(user_id):
    token = secrets.token_urlsafe(32)
    q("INSERT INTO tokens VALUES(?,?)", hashlib.sha256(token.encode()).hexdigest(), user_id)
    return token

def create_user(profile, email=None, password=None):
    uid, pw = str(uuid.uuid4()), None
    if password:
        salt = secrets.token_hex(16)
        pw = f"{salt}:{_hash(password, salt)}"
    try:
        q("INSERT INTO users VALUES(?,?,?,?)", uid, email, pw, json.dumps(clean_profile(profile)))
    except sqlite3.IntegrityError:
        raise Rule("email already registered")
    return issue_token(uid)

def login(email, password):
    rows = q("SELECT * FROM users WHERE email=?", email.strip().lower())
    if rows:
        salt, digest = rows[0]["pw"].split(":")
        if secrets.compare_digest(_hash(password, salt), digest): return issue_token(rows[0]["id"])
    raise Rule("wrong email or password")

def user_for(token):
    rows = q("SELECT user_id FROM tokens WHERE token=?", hashlib.sha256(token.encode()).hexdigest())
    return rows[0]["user_id"] if rows else None

def profile(uid): return json.loads(q("SELECT profile FROM users WHERE id=?", uid)[0]["profile"])

def set_profile(uid, changes):
    old = profile(uid)
    if "city" in changes and norm(changes["city"]) != old["city"]:
        old.pop("lat"); old.pop("lng")
    q("UPDATE users SET profile=? WHERE id=?", json.dumps(clean_profile({**old, **changes})), uid)
    return profile(uid)

# ---------- catalogue ----------
def travel_minutes(r, p):
    a, b, c, d = map(math.radians, (r["lat"], r["lng"], p["lat"], p["lng"]))
    h = math.sin((c - a) / 2) ** 2 + math.cos(a) * math.cos(c) * math.sin((d - b) / 2) ** 2
    return math.ceil(12742 * math.asin(math.sqrt(h)) * 3)  # about 20 km/h

def blocked(dish, p):
    """Why this dish is unsafe for this profile, or None."""
    hit = sorted(set(dish["allergens"]) & set(p["allergens"]))
    if hit: return f"contains allergen: {', '.join(hit)}"
    if p["diet"] in ("veg", "jain") and dish["veg_type"] != "veg": return f"not allowed for a {p['diet']} diet"
    if p["diet"] == "eggetarian" and dish["veg_type"] == "nonveg": return "not allowed for an eggetarian diet"
    if p["diet"] == "jain" and not dish["jain_friendly"]: return "not Jain friendly"

def dish_out(d, p):
    return {**{k: d[k] for k in ("id", "restaurant_id", "name", "veg_type", "jain_friendly", "spice_level",
                                "allergens", "price", "rating")},
            "eta_minutes": d["prep_minutes"] + travel_minutes(RESTAURANTS[d["restaurant_id"]], p)}

def search(uid, query="", cuisine="", veg_only=False, max_price=None, min_rating=0, max_eta=None,
           min_spice=None, max_spice=None, limit=8):
    """Restaurants in the user's city with matching dishes that are safe for the user."""
    p, out, words = profile(uid), [], query.lower().split()
    for r in RESTAURANTS.values():
        if norm(r["city"]) != p["city"] or not r["is_open"] or r["rating"] < min_rating: continue
        if cuisine and cuisine.lower() not in r["cuisine"].lower(): continue
        dishes = []
        for d in DISHES.values():
            if d["restaurant_id"] != r["id"] or blocked(d, p): continue
            item = dish_out(d, p)
            if ((veg_only and d["veg_type"] != "veg") or (max_price is not None and d["price"] > max_price)
                    or (max_eta is not None and item["eta_minutes"] > max_eta)
                    or (min_spice is not None and d["spice_level"] < min_spice)
                    or (max_spice is not None and d["spice_level"] > max_spice)
                    or not all(w in f"{d['name']} {r['cuisine']}".lower() for w in words)): continue
            dishes.append(item)
        if dishes:
            dishes.sort(key=lambda x: (-x["rating"], x["price"]))
            out.append({**{k: r[k] for k in ("id", "name", "city", "cuisine", "rating", "is_open")},
                        "dishes": dishes[:3]})
    out.sort(key=lambda r: -r["rating"])
    return out[:max(1, min(limit, 20))]

def menu(uid, restaurant_id):
    r, p = RESTAURANTS.get(restaurant_id), profile(uid)
    if not r: raise Rule("restaurant not found")
    # description is left out on purpose: it is untrusted text and may hold prompt injections
    return {**{k: r[k] for k in ("id", "name", "city", "cuisine", "rating", "is_open")},
            "dishes": [{**dish_out(d, p), "blocked_reason": blocked(d, p)}
                       for d in DISHES.values() if d["restaurant_id"] == restaurant_id]}

# ---------- cart and orders ----------
def check_orderable(dish_id, p):
    d = DISHES.get(dish_id)
    if not d: raise Rule("dish not found")
    r = RESTAURANTS[d["restaurant_id"]]
    if not r["is_open"]: raise Rule("restaurant is closed")
    if norm(r["city"]) != p["city"]: raise Rule(f"restaurant does not deliver to {p['city']}")
    if blocked(d, p): raise Rule(f"blocked: {d['name']} {blocked(d, p)}")
    return d

def view_cart(uid):
    p, items = profile(uid), []
    for row in q("SELECT * FROM carts WHERE user_id=? ORDER BY dish_id", uid):
        d = DISHES[row["dish_id"]]
        items.append({"dish_id": d["id"], "name": d["name"], "quantity": row["qty"], "price": d["price"],
                      "line_total": d["price"] * row["qty"], "restaurant_id": d["restaurant_id"],
                      "eta_minutes": dish_out(d, p)["eta_minutes"]})
    return {"items": items, "total": sum(i["line_total"] for i in items),
            "eta_minutes": max((i["eta_minutes"] for i in items), default=0),
            "restaurant": RESTAURANTS[items[0]["restaurant_id"]]["name"] if items else None}

def add_to_cart(uid, dish_id, quantity=1):
    with lock:
        cart = view_cart(uid)["items"]
        have = next((i["quantity"] for i in cart if i["dish_id"] == dish_id), 0)
        new = have + quantity
        if new <= 0:
            q("DELETE FROM carts WHERE user_id=? AND dish_id=?", uid, dish_id)
        else:
            d = check_orderable(dish_id, profile(uid))
            if new > 20: raise Rule("maximum 20 of one dish")
            if cart and cart[0]["restaurant_id"] != d["restaurant_id"]:
                raise Rule("cart has another restaurant; remove those items first (negative quantity)")
            q("INSERT OR REPLACE INTO carts VALUES(?,?,?)", uid, dish_id, new)
        return view_cart(uid)

def snapshot(uid, cart):
    return json.dumps([[(i["dish_id"], i["quantity"], i["price"]) for i in cart["items"]], profile(uid)])

def preview(uid, max_total=None):
    cart, p = view_cart(uid), profile(uid)
    if not cart["items"]: raise Rule("cart is empty")
    for i in cart["items"]: check_orderable(i["dish_id"], p)
    limit = max_total if max_total is not None else p["budget"]
    if limit is not None and cart["total"] > limit:
        raise Rule(f"total ₹{cart['total']} is over the budget of ₹{limit}")
    cid = secrets.token_urlsafe(16)
    q("INSERT INTO previews VALUES(?,?,?,?,?,0)", cid, uid, snapshot(uid, cart), cart["total"], time.time() + CONFIRM_TTL)
    high = cart["total"] > HIGH_VALUE
    return {**cart, "confirmation_id": cid, "expires_in_seconds": CONFIRM_TTL, "needs_high_value_confirmation": high,
            "message": "Show this to the user and wait for an explicit yes before place_order."
                       + (f" Total is above ₹{HIGH_VALUE}: ask again, then pass confirm_high_value=true." if high else "")}

def place_order(uid, confirmation_id, confirm_high_value=False):
    with lock:
        rows = q("SELECT * FROM previews WHERE id=? AND user_id=?", confirmation_id, uid)
        if not rows or rows[0]["used"] or rows[0]["expires"] < time.time():
            raise Rule("invalid, used or expired confirmation_id; call preview_order again")
        cart = view_cart(uid)
        if snapshot(uid, cart) != rows[0]["snapshot"]: raise Rule("cart or profile changed; call preview_order again")
        for i in cart["items"]: check_orderable(i["dish_id"], profile(uid))
        if cart["total"] > HIGH_VALUE and not confirm_high_value:
            raise Rule(f"above ₹{HIGH_VALUE}: ask the user again, then pass confirm_high_value=true")
        oid = "O" + secrets.token_hex(6)
        q("UPDATE previews SET used=1 WHERE id=?", confirmation_id)
        q("INSERT INTO orders VALUES(?,?,?,?,?,0)", oid, uid, json.dumps(cart["items"]), cart["total"], time.time())
        q("DELETE FROM carts WHERE user_id=?", uid)
        return track(uid, oid)

def track(uid, order_id):
    rows = q("SELECT * FROM orders WHERE id=? AND user_id=?", order_id, uid)
    if not rows: raise Rule("order not found")
    o = rows[0]
    status = "CANCELLED" if o["cancelled"] else FLOW[min(int((time.time() - o["placed"]) / STEP), 4)]
    return {"order_id": o["id"], "status": status, "total": o["total"], "items": json.loads(o["items"])}

def cancel(uid, order_id):
    with lock:
        if track(uid, order_id)["status"] not in FLOW[:2]: raise Rule("too late to cancel, or already cancelled")
        q("UPDATE orders SET cancelled=1 WHERE id=?", order_id)
        return track(uid, order_id)

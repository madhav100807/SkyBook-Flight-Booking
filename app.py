import os
import math
import html
import random
import string
import sqlite3
import re
import hmac
import hashlib
import secrets
from urllib.parse import urlparse, parse_qs
from datetime import date, datetime, timedelta
import urllib.parse
import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

APP_NAME = "SkyBook"

st.set_page_config(page_title=f"{APP_NAME} - Flight Booking", page_icon="✈️", layout="wide")

# ============================================================
# CONFIG  (MySQL env vars; falls back to SQLite if MySQL is unavailable)
# ============================================================
st.write("SkyBook app loaded successfully")
def get_setting(key, default=""):
    try:
        return st.secrets.get(key, os.getenv(key, default))
    except Exception:
        return os.getenv(key, default)


public_url = get_setting("MYSQL_PUBLIC_URL")

if public_url:
    db_url = urllib.parse.urlparse(public_url)
    MYSQL = dict(
        host=db_url.hostname,
        port=db_url.port or 3306,
        user=urllib.parse.unquote(db_url.username),
        password=urllib.parse.unquote(db_url.password),
        database=db_url.path.lstrip("/"),
    )
else:
    MYSQL = dict(
        host=get_setting("MYSQLHOST", "localhost"),
        port=int(get_setting("MYSQLPORT", "3306")),
        user=get_setting("MYSQLUSER", "root"),
        password=get_setting("MYSQLPASSWORD", ""),
        database=get_setting("MYSQLDATABASE", "SKYBOOK_DB"),
    )

SQLITE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "flights.db")


@st.cache_resource
def detect_backend():
    if os.getenv("DB_BACKEND", "").lower() == "sqlite":
        return "sqlite", "forced"
    try:
        import mysql.connector
        cfg = {k: v for k, v in MYSQL.items() if k != "database"}
        c = mysql.connector.connect(connection_timeout=3, **cfg)
        cur = c.cursor()
        cur.execute(f"CREATE DATABASE IF NOT EXISTS `{MYSQL['database']}`")
        c.commit()
        c.close()
        return "mysql", ""
    except Exception as e:  # noqa
        return "sqlite", str(e)


BACKEND, BACKEND_ERR = detect_backend()


def conn():
    if BACKEND == "mysql":
        import mysql.connector
        return mysql.connector.connect(**MYSQL)
    c = sqlite3.connect(SQLITE_FILE)
    c.row_factory = sqlite3.Row
    return c


class Tx:
    def __enter__(self):
        self.c = conn()
        self.cur = self.c.cursor(dictionary=True) if BACKEND == "mysql" else self.c.cursor()
        return self

    def execute(self, sql, params=()):
        if BACKEND != "mysql":
            sql = sql.replace("%s", "?")
        self.cur.execute(sql, params)
        return self.cur

    def __exit__(self, et, ev, tb):
        if et is None:
            self.c.commit()
        else:
            self.c.rollback()
        self.c.close()


def q(sql, params=()):
    with Tx() as t:
        return [dict(r) for r in t.execute(sql, params).fetchall()]


def ex(sql, params=()):
    with Tx() as t:
        return t.execute(sql, params).lastrowid


# ============================================================
# MASTER DATA
# ============================================================
FALLBACK_CITIES = {
    "DEL": ("Delhi", 28.5562, 77.1000),
    "BOM": ("Mumbai", 19.0896, 72.8656),
    "JAI": ("Jaipur", 26.8242, 75.8122),
    "BLR": ("Bengaluru", 13.1986, 77.7066),
    "CCU": ("Kolkata", 22.6547, 88.4467),
    "HYD": ("Hyderabad", 17.2403, 78.4294),
    "MAA": ("Chennai", 12.9941, 80.1709),
    "AMD": ("Ahmedabad", 23.0772, 72.6347),
    "PNQ": ("Pune", 18.5793, 73.9089),
    "GOI": ("Goa", 15.3808, 73.8314),
}
NOT_AIRPORTS = ("railway", "rail station", "bus station", "train station", "ferry")


@st.cache_resource
def load_airports():
    """Every commercial (IATA-coded) airport in the world. Needs:  python -m pip install airportsdata"""
    try:
        import airportsdata
        raw = airportsdata.load("IATA")
    except Exception:  # noqa
        return None
    cities, info = {}, {}
    for code, a in raw.items():
        name = (a.get("name") or "").strip()
        lat, lon = a.get("lat"), a.get("lon")
        if len(code) != 3 or not name or lat is None or lon is None:
            continue
        if any(w in name.lower() for w in NOT_AIRPORTS):
            continue
        cities[code] = ((a.get("city") or name).strip(), float(lat), float(lon))
        info[code] = (name, (a.get("country") or "").strip())
    return (cities, info) if cities else None


_loaded = load_airports()
if _loaded:
    CITIES, AIRPORT_INFO = _loaded
    ALL_AIRPORTS = True
else:  # package not installed -> small demo list
    CITIES = FALLBACK_CITIES
    AIRPORT_INFO = {c: (f"{v[0]} Airport", "IN") for c, v in FALLBACK_CITIES.items()}
    ALL_AIRPORTS = False

AIRLINES = [("6E", "IndiGo"), ("AI", "Air India"), ("SG", "SpiceJet"), ("QP", "Akasa Air")]
INTL_AIRLINES = [("EK", "Emirates"), ("QR", "Qatar Airways"), ("SQ", "Singapore Airlines"), ("LH", "Lufthansa"),
                 ("BA", "British Airways"), ("AF", "Air France"), ("TK", "Turkish Airlines"), ("EY", "Etihad Airways")]
SLOTS = ["05:50", "07:30", "09:15", "11:45", "14:20", "16:40", "18:25", "20:10", "21:55"]
LONG_HAUL_KM = 9500

LETTERS = "ABCDEF"
BUS_ROWS = range(1, 6)
ECO_ROWS = range(6, 31)
LEGROOM_ROWS = {6, 14, 15}          # extra legroom rows in economy
FREE_KG = {"Economy": 15, "Business": 25}
EXTRA_KG_RATE = 450
MEAL_PRICE = {"No meal": 0, "Veg": 250, "Non-Veg": 300, "Jain": 250}
AIRPORT_FEE = 350
GST = 0.05
CABIN_MULT = {"Economy": 1.0, "Business": 2.6}

# ---- connecting flights (international) ----
CONNECT_MIN_KM = 2500            # international routes shorter than this stay direct-only
HUBS = {                         # hub airport -> (airline code, airline name) that connects through it
    "DXB": ("EK", "Emirates"), "DOH": ("QR", "Qatar Airways"), "AUH": ("EY", "Etihad Airways"),
    "IST": ("TK", "Turkish Airlines"), "SIN": ("SQ", "Singapore Airlines"), "FRA": ("LH", "Lufthansa"),
    "LHR": ("BA", "British Airways"), "CDG": ("AF", "Air France"),
}

# ---- currency (indicative display rates, 1 unit = X INR; the booking is always charged in INR) ----
CURRENCIES = {
    "INR": ("₹", 1.0), "USD": ("$", 88.0), "EUR": ("€", 103.0), "GBP": ("£", 118.0),
    "AED": ("AED ", 24.0), "SGD": ("S$", 68.0), "AUD": ("A$", 58.0), "CAD": ("C$", 64.0),
}

COUNTRY_NAMES = {
    "IN": "India", "US": "United States", "GB": "United Kingdom", "AE": "UAE", "QA": "Qatar", "SG": "Singapore",
    "DE": "Germany", "FR": "France", "TR": "Turkey", "SA": "Saudi Arabia", "TH": "Thailand", "MY": "Malaysia",
    "ID": "Indonesia", "AU": "Australia", "CA": "Canada", "JP": "Japan", "CN": "China", "HK": "Hong Kong",
    "KR": "South Korea", "NP": "Nepal", "LK": "Sri Lanka", "BD": "Bangladesh", "MV": "Maldives", "IT": "Italy",
    "ES": "Spain", "NL": "Netherlands", "CH": "Switzerland", "RU": "Russia", "ZA": "South Africa", "EG": "Egypt",
    "KE": "Kenya", "NZ": "New Zealand", "BR": "Brazil", "MX": "Mexico", "OM": "Oman", "KW": "Kuwait",
    "BH": "Bahrain", "PK": "Pakistan", "IE": "Ireland", "SE": "Sweden", "VN": "Vietnam", "PH": "Philippines",
}

DDL = [
    """CREATE TABLE IF NOT EXISTS users (
        id {PK}, name VARCHAR(100) NOT NULL, email VARCHAR(120) NOT NULL UNIQUE,
        phone VARCHAR(15), salt VARCHAR(64), pw_hash VARCHAR(128), created_at VARCHAR(30))""",
    """CREATE TABLE IF NOT EXISTS flights (
        id {PK}, flight_no VARCHAR(10), airline VARCHAR(40), origin VARCHAR(5),
        destination VARCHAR(5), dep_time VARCHAR(5), arr_time VARCHAR(5),
        duration_min INT, base_fare INT)""",
    """CREATE TABLE IF NOT EXISTS bookings (
        id {PK}, pnr VARCHAR(12) NOT NULL UNIQUE, user_id INT, flight_id INT,
        travel_date VARCHAR(10), cabin VARCHAR(10), seat_pref VARCHAR(20), zone_pref VARCHAR(20),
        legroom INT, meal VARCHAR(20), contact_email VARCHAR(120), contact_phone VARCHAR(15),
        base_amount INT, baggage_amount INT, seat_amount INT, meal_amount INT, fees INT,
        tax INT, total INT, payment_mode VARCHAR(30), status VARCHAR(12), created_at VARCHAR(30))""",
    """CREATE TABLE IF NOT EXISTS passengers (
        id {PK}, booking_id INT, name VARCHAR(100), age INT, gender VARCHAR(10),
        seat VARCHAR(4), baggage_kg INT)""",
]


# columns added after the first release; applied automatically to an existing database
MIGRATIONS = [
    ("flights", "via", "VARCHAR(5)"), ("flights", "layover_min", "INT"), ("flights", "leg1_no", "VARCHAR(10)"),
    ("flights", "leg2_no", "VARCHAR(10)"), ("flights", "leg1_min", "INT"), ("flights", "leg2_min", "INT"),
    ("bookings", "currency", "VARCHAR(3)"), ("bookings", "fx_rate", "DOUBLE"),
    ("passengers", "passport_no", "VARCHAR(20)"), ("passengers", "nationality", "VARCHAR(3)"),
    ("passengers", "passport_expiry", "VARCHAR(10)"), ("passengers", "seat_source", "VARCHAR(10)"),
    ("passengers", "pref_result", "VARCHAR(10)"),
]


def km(a, b):
    _, la1, lo1 = CITIES[a]
    _, la2, lo2 = CITIES[b]
    p1, p2 = math.radians(la1), math.radians(la2)
    dp, dl = p2 - p1, math.radians(lo2 - lo1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))


def route_mode(o, d):
    """Which kinds of itineraries exist for a route: direct flights, connecting flights via a hub, or both."""
    dist = km(o, d)
    intl = AIRPORT_INFO[o][1] != AIRPORT_INFO[d][1]
    hubs = []
    if intl and dist > CONNECT_MIN_KM:
        cand = sorted((km(o, h) + km(h, d), h) for h in HUBS
                      if h in CITIES and h not in (o, d) and km(o, h) + km(h, d) <= dist * 1.6 + 1500)
        hubs = [h for _, h in cand[:2]]
    return dict(intl=intl, hubs=hubs, direct=(dist <= LONG_HAUL_KM or not hubs))


def ensure_route(o, d):
    """Create the daily flights for a route the first time someone searches it (deterministic per route)."""
    mode = route_mode(o, d)
    have = q("SELECT via FROM flights WHERE origin=%s AND destination=%s", (o, d))
    has_direct = any(not r["via"] for r in have)
    has_conn = any(r["via"] for r in have)

    if mode["direct"] and not has_direct:
        rnd = random.Random(f"{o}-{d}")
        dist = km(o, d)
        both_india = AIRPORT_INFO[o][1] == "IN" and AIRPORT_INFO[d][1] == "IN"
        airlines = AIRLINES if both_india else INTL_AIRLINES + AIRLINES
        dur = int(45 + dist / 850 * 60) + (120 if dist > LONG_HAUL_KM else 0)
        base = int(round((1700 + dist * 3.1) / 50) * 50) + (0 if AIRPORT_INFO[o][1] == AIRPORT_INFO[d][1] else 2000)
        with Tx() as t:
            for dep in sorted(rnd.sample(SLOTS, 3)):
                code, name = rnd.choice(airlines)
                h, m = map(int, dep.split(":"))
                tot = h * 60 + m + dur
                arr = f"{(tot // 60) % 24:02d}:{tot % 60:02d}"
                t.execute(
                    "INSERT INTO flights (flight_no, airline, origin, destination, dep_time, arr_time, duration_min, base_fare) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                    (f"{code}{rnd.randint(100, 999)}", name, o, d, dep, arr, dur,
                     base + rnd.choice([-200, 0, 0, 300, 500])),
                )

    if mode["hubs"] and not has_conn:
        rc = random.Random(f"{o}-{d}-conn")
        slots = sorted(rc.sample(SLOTS, len(mode["hubs"])))
        with Tx() as t:
            for hub, dep in zip(mode["hubs"], slots):
                code, name = HUBS[hub]
                d1, d2 = km(o, hub), km(hub, d)
                m1, m2 = int(45 + d1 / 850 * 60), int(45 + d2 / 850 * 60)
                lay = rc.choice([75, 100, 130, 170, 240])
                total = m1 + lay + m2
                h, m = map(int, dep.split(":"))
                tot = h * 60 + m + total
                arr = f"{(tot // 60) % 24:02d}:{tot % 60:02d}"
                base = int(round((1700 + (d1 + d2) * 3.1 * 0.85) / 50) * 50) + 2000
                n1, n2 = f"{code}{rc.randint(100, 499)}", f"{code}{rc.randint(500, 999)}"
                t.execute(
                    "INSERT INTO flights (flight_no, airline, origin, destination, dep_time, arr_time, duration_min, "
                    "base_fare, via, layover_min, leg1_no, leg2_no, leg1_min, leg2_min) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                    (n1, name, o, d, dep, arr, total, base + rc.choice([-200, 0, 300]),
                     hub, lay, n1, n2, m1, m2),
                )


def table_cols(t):
    if BACKEND == "mysql":
        return {r["Field"] for r in q(f"SHOW COLUMNS FROM {t}")}
    return {r["name"] for r in q(f"PRAGMA table_info({t})")}


def migrate():
    for t, col, ddl in MIGRATIONS:
        if col not in table_cols(t):
            ex(f"ALTER TABLE {t} ADD COLUMN {col} {ddl}")


@st.cache_resource
def init_db():
    pk = "INT AUTO_INCREMENT PRIMARY KEY" if BACKEND == "mysql" else "INTEGER PRIMARY KEY AUTOINCREMENT"
    with Tx() as t:
        for stmt in DDL:
            t.execute(stmt.replace("{PK}", pk))
    migrate()
    return True


init_db()

# ============================================================
# HELPERS
# ============================================================
esc = html.escape


def inr(x):
    return f"₹{x:,.0f}"


def H(s):
    return "".join(line.strip() for line in s.splitlines())


def city_label(code):
    return f"{CITIES[code][0]} ({code})"


def airport_option(code):
    return f"{CITIES[code][0]} ({code}) – {AIRPORT_INFO[code][0]}, {country_name(AIRPORT_INFO[code][1])}"


@st.cache_data
def airport_codes():
    """India first, then the rest of the world by country and city."""
    return sorted(CITIES, key=lambda c: (AIRPORT_INFO[c][1] != "IN", AIRPORT_INFO[c][1], CITIES[c][0], c))


def hash_pw(pw, salt):
    return hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), 120000).hex()


def seat_type(letter):
    return "Window" if letter in "AF" else "Aisle" if letter in "CD" else "Middle"


def zone_of(row):
    return "Front" if row <= 10 else "Middle" if row <= 20 else "Rear"


def blocked_seats(flight_id, tdate):
    """Seats already booked by other passengers (demo: ~30%)."""
    rnd = random.Random(f"{flight_id}-{tdate}")
    allseats = [f"{r}{l}" for r in range(1, 31) for l in LETTERS]
    return set(rnd.sample(allseats, int(len(allseats) * 0.3)))


def taken_seats(flight_id, tdate):
    rows = q(
        "SELECT p.seat FROM passengers p JOIN bookings b ON b.id=p.booking_id "
        "WHERE b.flight_id=%s AND b.travel_date=%s AND b.status='CONFIRMED'",
        (flight_id, tdate),
    )
    return blocked_seats(flight_id, tdate) | {r["seat"] for r in rows}


def cabin_rows(cabin):
    return BUS_ROWS if cabin == "Business" else ECO_ROWS


def free_in_cabin(taken, cabin):
    return [f"{r}{l}" for r in cabin_rows(cabin) for l in LETTERS if f"{r}{l}" not in taken]


def seat_score(seat, seat_pref, zone_pref, legroom):
    row, letter = int(seat[:-1]), seat[-1]
    s = 0
    if seat_pref != "No preference" and seat_type(letter) == seat_pref:
        s += 10
    if zone_pref != "No preference" and zone_of(row) == zone_pref:
        s += 6
    if legroom and row in LEGROOM_ROWS:
        s += 8
    return s


def auto_assign(taken, n, cabin, seat_pref, zone_pref, legroom):
    free = free_in_cabin(taken, cabin)
    if len(free) < n:
        return []
    score = {s: seat_score(s, seat_pref, zone_pref, legroom) for s in free}
    best, best_val = None, -1
    for r in cabin_rows(cabin):
        rs = sorted([s for s in free if int(s[:-1]) == r], key=lambda s: -score[s])
        if len(rs) >= n:
            pick = rs[:n]
            val = sum(score[s] for s in pick) + 5 * n   # bonus for sitting together in the same row
            if val > best_val:
                best, best_val = pick, val
    if best:
        return sorted(best, key=lambda s: (int(s[:-1]), s[-1]))
    top = sorted(free, key=lambda s: -score[s])[:n]
    return sorted(top, key=lambda s: (int(s[:-1]), s[-1]))


def seat_fee(seat, cabin):
    if cabin == "Business":
        return 0
    r = int(seat[:-1])
    if r in LEGROOM_ROWS:
        return 500
    if r <= 10:
        return 200
    return 0


def fare_per_pax(base, cabin, tdate):
    days = (tdate - date.today()).days
    mult = (1 + max(0, 14 - days) * 0.03) * CABIN_MULT[cabin]
    return int(round(base * mult / 10) * 10)


def compute_fare(fpp, n, cabin, bag_kgs, seats, meal):
    base = fpp * n
    extra_kg = sum(max(0, k - FREE_KG[cabin]) for k in bag_kgs)
    bag = extra_kg * EXTRA_KG_RATE
    seat_amt = sum(seat_fee(s, cabin) for s in seats)
    meal_amt = MEAL_PRICE[meal] * n
    fees = AIRPORT_FEE * n
    tax = round(GST * (base + bag + seat_amt + meal_amt + fees))
    return dict(base=base, bag=bag, extra_kg=extra_kg, seat=seat_amt, meal=meal_amt, fees=fees,
                tax=tax, total=base + bag + seat_amt + meal_amt + fees + tax)


def dur_txt(m):
    return f"{m // 60}h {m % 60:02d}m"


def is_intl(f):
    return AIRPORT_INFO[f["origin"]][1] != AIRPORT_INFO[f["destination"]][1]


def fno(f):
    """Flight number to display (two numbers for a connecting itinerary)."""
    return f"{f['leg1_no']} + {f['leg2_no']}" if f.get("via") else f["flight_no"]


def _clock(x):
    """Minutes since midnight of the departure day -> 'HH:MM (+N)'."""
    n = x // 1440
    return f"{(x // 60) % 24:02d}:{x % 60:02d}" + (f" (+{n})" if n else "")


def next_day_txt(f):
    h, m = map(int, f["dep_time"].split(":"))
    n = (h * 60 + m + f["duration_min"]) // 1440
    return f" (+{n})" if n else ""


def stops_text(f):
    if f.get("via"):
        return f"1 stop • {dur_txt(f['layover_min'])} layover in {CITIES[f['via']][0]} ({f['via']})"
    return "Non-stop" if km(f["origin"], f["destination"]) <= LONG_HAUL_KM else "1 stop"


def via_note(f):
    return f" &nbsp;|&nbsp; via {esc(CITIES[f['via']][0])} ({f['via']})" if f.get("via") else ""


def itinerary_html(f):
    """Leg-by-leg box for a connecting itinerary (empty string for a non-stop flight)."""
    if not f.get("via"):
        return ""
    h, m = map(int, f["dep_time"].split(":"))
    t0 = h * 60 + m
    a1 = t0 + f["leg1_min"]
    d2 = a1 + f["layover_min"]
    v, vc = f["via"], esc(CITIES[f["via"]][0])
    return H(f"""<div class='tk-seg'>
      <div><b>{f['leg1_no']}</b> &nbsp;{f['origin']} {f['dep_time']} → {v} {_clock(a1)}</div>
      <div class='tk-lay'>⏱ Layover {dur_txt(f['layover_min'])} at {vc} ({v}) — transit visa rules may apply</div>
      <div><b>{f['leg2_no']}</b> &nbsp;{v} {_clock(d2)} → {f['destination']} {_clock(t0 + f['duration_min'])}</div></div>""")


def country_name(c):
    return COUNTRY_NAMES.get(c, c or "-")


def country_label(c):
    return f"{COUNTRY_NAMES[c]} ({c})" if c in COUNTRY_NAMES else c


@st.cache_data
def nationality_codes():
    codes = {v[1] for v in AIRPORT_INFO.values() if v[1]} | {"IN"}
    return sorted(codes, key=lambda c: (c != "IN", country_name(c)))


def mask_pp(p):
    p = p or ""
    return "-" if not p else ("•" * len(p) if len(p) <= 4 else p[0] + "•" * (len(p) - 4) + p[-3:])


def mask_name(n):
    return " ".join(w[0] + "•••" for w in (n or "").split())


def passport_errors(pax, tdate):
    """Passport rules for international travel: valid number, nationality, 6 months validity, no duplicates."""
    errs, need, seen = [], tdate + timedelta(days=180), set()
    for i, p in enumerate(pax, 1):
        pn = (p.get("passport") or "").strip().upper()
        if not re.fullmatch(r"[A-Z0-9]{6,9}", pn):
            errs.append(f"Passenger {i}: enter a valid passport number (6-9 letters/digits).")
        elif pn in seen:
            errs.append(f"Passenger {i}: this passport number is already used for another passenger.")
        elif not p.get("nat"):
            errs.append(f"Passenger {i}: select nationality.")
        elif not p.get("pexp") or p["pexp"] < need:
            errs.append(f"Passenger {i}: passport must be valid for 6 months after travel (until {need:%d %b %Y}).")
        seen.add(pn)
    return errs


def money_in(x_inr, cur, rate=None):
    sym, r = CURRENCIES[cur]
    return f"{sym}{x_inr / (rate or r):,.2f}"


def currency_picker(intl, where):
    """'Show fares in' selector, only for international trips. The charge is always in INR."""
    if not intl:
        st.session_state.fx_cur = "INR"
        return "INR"
    opts = list(CURRENCIES)
    cur0 = st.session_state.get("fx_cur", "INR")
    cur = st.selectbox("Show fares in", opts, index=opts.index(cur0) if cur0 in opts else 0, key=f"fxsel_{where}",
                       help="Indicative rates for display. Payment is charged in INR.")
    st.session_state.fx_cur = cur
    return cur


def pref_result(seat, seat_pref, zone_pref, legroom):
    """Did the ALLOCATED seat satisfy the REQUESTED preference?  NONE / MET / PARTIAL / NOT_MET"""
    row, letter = int(seat[:-1]), seat[-1]
    checks = []
    if seat_pref != "No preference":
        checks.append(seat_type(letter) == seat_pref)
    if zone_pref != "No preference":
        checks.append(zone_of(row) == zone_pref)
    if legroom:
        checks.append(row in LEGROOM_ROWS)
    if not checks:
        return "NONE"
    return "MET" if all(checks) else "PARTIAL" if any(checks) else "NOT_MET"


_BADGE = {"MET": ("✔ Met", "#12703a"), "PARTIAL": ("◐ Partly met", "#7a5200"),
          "NOT_MET": ("✖ Not met", "#a31d1d"), "NONE": ("No preference", "#5b6b82")}


def pref_badge(r):
    t, c = _BADGE.get(r, ("—", "#5b6b82"))
    return f"<span style='color:{c};font-weight:600'>{t}</span>"


def req_pref_txt(seat_pref, zone_pref, legroom):
    parts = [x for x in (seat_pref, zone_pref) if x and x != "No preference"]
    if legroom:
        parts.append("Extra legroom")
    return " / ".join(parts) or "No preference"


def fare_rows_html(fr, cur="INR"):
    rows = [("Base fare", fr["base"])]
    if fr["bag"]:
        rows.append((f"Extra baggage ({fr['extra_kg']} kg)", fr["bag"]))
    if fr["seat"]:
        rows.append(("Seat selection", fr["seat"]))
    if fr["meal"]:
        rows.append(("Meal", fr["meal"]))
    rows.append(("Airport fee", fr["fees"]))
    rows.append(("GST (5%)", fr["tax"]))
    body = "".join(f"<div class='frow'><span>{a}</span><span>{inr(b)}</span></div>" for a, b in rows)
    fx = "" if cur == "INR" else (f"<div class='frow' style='font-size:13px;color:#5b6b82'><span>≈ in {cur} (indicative)</span>"
                                  f"<span>{money_in(fr['total'], cur)}</span></div>")
    return H(f"{body}<div class='frow tot'><span>Total</span><span>{inr(fr['total'])}</span></div>{fx}")


def bars_html(counts):
    """Theme-proof horizontal bar chart from {label: count}."""
    mx = max(counts.values()) if counts else 1
    rows = "".join(
        f"<div class='bar'><span class='bl'>{esc(str(k))}</span>"
        f"<span class='bt'><i style='width:{v / mx * 100:.0f}%'></i></span><b>{v}</b></div>"
        for k, v in counts.items())
    return H(f"<div class='bars'>{rows}</div>")


# ============================================================
# STYLE
# ============================================================
TICKET_CSS = """
.tk{background:#fff;border:1px solid #d5deee;border-radius:14px;overflow:hidden;color:#1f2d3d;font-family:'Segoe UI',Arial,sans-serif;margin:6px 0}
.tk-h{background:#1b3a7a;color:#fff;padding:12px 20px;display:flex;justify-content:space-between;align-items:center;border-bottom:4px solid #fb792b}
.tk-h b{font-size:18px}
.tk-st{padding:3px 12px;border-radius:20px;font-size:12px;font-weight:700}
.tk-st.ok{background:#d6f5e0;color:#12703a}.tk-st.no{background:#fde0e0;color:#a31d1d}
.tk-b{padding:16px 20px}
.tk-r{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}
.tk-c{font-size:30px;font-weight:700;color:#1b3a7a}.tk-s{font-size:13px;color:#5b6b82}
.tk-m{text-align:center;color:#5b6b82;font-size:13px}
.tk-g{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin:14px 0;padding:12px;background:#f2f5fa;border-radius:10px}
.tk-g small{display:block;color:#5b6b82;font-size:11px}.tk-g b{font-size:14px}
.tk table{width:100%;border-collapse:collapse;font-size:14px}
.tk th{background:#eaf0fb;color:#1b3a7a;text-align:left;padding:7px 10px;font-size:12px}
.tk td{padding:7px 10px;border-bottom:1px solid #e6ecf6}
.tk-seg{margin:12px 0 0;padding:10px 12px;border:1px dashed #b7c3da;border-radius:10px;font-size:13px;color:#1f2d3d;line-height:1.8}
.tk-lay{color:#a35a00;font-weight:600}
.tk-ft{display:flex;justify-content:space-between;align-items:flex-end;gap:12px;margin-top:10px}
.tk-qr{text-align:center;font-size:11px;color:#5b6b82;flex:none}
.tk-qr svg{display:block;width:104px;height:104px;margin:0 auto 2px;border:1px solid #d5deee;border-radius:6px}
.tk-f{display:flex;justify-content:space-between;padding:10px 20px;background:#fff7f0;border-top:1px dashed #f3b48a;font-size:14px}
"""

APP_CSS = """
.stApp{background:#f2f5fa}
.block-container{padding-top:1rem;max-width:1250px}
.hero{background:linear-gradient(120deg,#1b3a7a,#2f5fb3);border-radius:14px;padding:20px 28px;color:#fff;border-bottom:5px solid #fb792b;margin-bottom:14px}
.hero h1{margin:0;font-size:30px;color:#fff;font-weight:700}
.hero p{margin:4px 0 0;color:#dbe6ff;font-size:14px}
.fl{display:flex;justify-content:space-between;align-items:center;gap:10px;color:#1f2d3d}
.fl .al{font-weight:700;font-size:16px;color:#1b3a7a}.fl .fn{font-size:12px;color:#5b6b82}
.fl .tm{font-size:20px;font-weight:700}.fl .dur{font-size:12px;color:#5b6b82;font-weight:400}
.fl .rt{font-size:12px;color:#5b6b82}.sl{font-size:12px;color:#12703a;font-weight:600}.sl.low{color:#c0392b}
.pr{font-size:22px;font-weight:700;color:#fb792b}
.sumbox{background:#fff;border:1px solid #d5deee;border-left:5px solid #fb792b;border-radius:10px;padding:12px 18px;margin-bottom:12px;color:#1f2d3d}
.frow{display:flex;justify-content:space-between;padding:5px 0;font-size:14px;color:#1f2d3d;border-bottom:1px solid #eef2f9}
.frow.tot{font-weight:700;font-size:17px;color:#1b3a7a;border-bottom:none;border-top:2px solid #1b3a7a;margin-top:4px;padding-top:8px}
.seatmap{background:#fff;border:1px solid #d5deee;border-radius:30px 30px 8px 8px;padding:10px 8px;max-height:400px;overflow-y:auto;text-align:center}
.seatmap .nose{font-size:12px;color:#5b6b82;margin-bottom:6px}
.srow{display:flex;justify-content:center;align-items:center;gap:4px;margin:3px 0}
.rn{width:22px;font-size:11px;color:#5b6b82}.aisle{width:18px}
.seat,.hl{width:28px;height:26px;line-height:26px;font-size:11px;font-weight:600;border-radius:5px;display:inline-block;text-align:center}
.hl{color:#5b6b82;background:none}
.seat.free{background:#e7f6ec;color:#12703a;border:1px solid #9fd8b2}
.seat.leg{background:#e6f0ff;color:#1b3a7a;border:1px solid #8fb2ee}
.seat.taken{background:#dfe3ea;color:#aab2bf}
.seat.sel{background:#fb792b;color:#fff;border:1px solid #d85f14}
.legend{font-size:12px;color:#5b6b82;margin:6px 0}
.legend i{display:inline-block;width:11px;height:11px;border-radius:3px;margin:0 4px 0 10px;vertical-align:middle}

/* ---- Always-readable light palette (works even if browser / Windows is in dark mode) ---- */
:root{color-scheme:light}
html,.stApp,[data-testid="stAppViewContainer"],[data-testid="stMain"]{background:#f2f5fa !important}
.stApp{color:#1f2d3d !important}
[data-testid="stHeader"]{background:#f2f5fa !important}
[data-testid="stHeader"] *{color:#1f2d3d !important;fill:#1f2d3d !important}
[data-testid="stSidebar"],[data-testid="stSidebar"]>div:first-child{background:#ffffff !important}

/* text */
.stApp h1,.stApp h2,.stApp h3,.stApp h4,.stApp h5,.stApp h6,
.stApp label,.stApp label p,[data-testid="stWidgetLabel"] p,
[data-testid="stMetricLabel"] p,[data-testid="stMetricValue"],
[data-testid="stRadio"] p,[data-testid="stCheckbox"] p,
[data-testid="stMarkdownContainer"] p,[data-testid="stMarkdownContainer"] li{color:#1f2d3d !important;opacity:1 !important}
[data-testid="stCaptionContainer"],[data-testid="stCaptionContainer"] p{color:#5b6b82 !important;opacity:1 !important}
.stApp .hero h1{color:#ffffff !important}
.stApp .hero p{color:#dbe6ff !important}

/* inputs */
.stApp [data-baseweb="input"],.stApp [data-baseweb="base-input"],.stApp [data-baseweb="textarea"],
.stApp [data-baseweb="select"]>div{background:#ffffff !important;border-color:#cfd8e8 !important}
.stApp input,.stApp textarea{background:#ffffff !important;color:#1f2d3d !important;-webkit-text-fill-color:#1f2d3d !important;caret-color:#1f2d3d}
.stApp input::placeholder,.stApp textarea::placeholder{color:#8a97ad !important;-webkit-text-fill-color:#8a97ad !important}
.stApp [data-baseweb="select"] div,.stApp [data-baseweb="select"] span{color:#1f2d3d !important}
.stApp [data-baseweb="select"] svg{fill:#1f2d3d !important}
.stApp [data-baseweb="tag"],.stApp [data-baseweb="tag"] span{background:#fb792b !important;color:#ffffff !important}
.stApp [data-baseweb="tag"] svg{fill:#ffffff !important}
.stApp [data-testid="stNumberInput"] button{background:#eef2f9 !important;color:#1f2d3d !important}
[data-testid="stTickBarMin"],[data-testid="stTickBarMax"]{color:#5b6b82 !important}

/* cards, forms, tabs, expanders */
[data-testid="stVerticalBlockBorderWrapper"]{border-color:#cfd8e8 !important}
.stApp [data-testid="stForm"]{background:#ffffff !important;border-color:#d5deee !important}
.stApp button[data-baseweb="tab"] p{color:#5b6b82 !important}
.stApp button[data-baseweb="tab"][aria-selected="true"] p{color:#1b3a7a !important}
.stApp [data-testid="stExpander"] details{background:#ffffff !important;border-color:#d5deee !important}
.stApp [data-testid="stExpander"] summary,.stApp [data-testid="stExpander"] summary *{color:#1f2d3d !important}

/* alert boxes (success / error / warning / info) */
.stApp [data-testid="stAlertContainer"],.stApp [data-baseweb="notification"]{background:#ffffff !important;border:1px solid #d5deee !important;border-left:5px solid #fb792b !important}
.stApp [data-testid="stAlertContainer"] *{color:#1f2d3d !important}
.stApp [data-testid="stAlertContainer"]:has([data-testid="stAlertContentSuccess"]){background:#d6f5e0 !important;border-color:#9fd8b2 !important}
.stApp [data-testid="stAlertContainer"]:has([data-testid="stAlertContentError"]){background:#fde0e0 !important;border-color:#f0a8a8 !important}
.stApp [data-testid="stAlertContainer"]:has([data-testid="stAlertContentWarning"]){background:#fff4d6 !important;border-color:#f0d58a !important}
.stApp [data-testid="stAlertContainer"]:has([data-testid="stAlertContentInfo"]){background:#e6f0ff !important;border-color:#8fb2ee !important}
.stApp [data-testid="stAlertContentSuccess"] *{color:#12703a !important}
.stApp [data-testid="stAlertContentError"] *{color:#a31d1d !important}
.stApp [data-testid="stAlertContentWarning"] *{color:#7a5200 !important}
.stApp [data-testid="stAlertContentInfo"] *{color:#1b3a7a !important}

/* buttons */
.stApp [data-testid^="stBaseButton-secondary"],.stApp button[kind="secondary"],.stApp button[kind="secondaryFormSubmit"]{background:#ffffff !important;border:1px solid #cfd8e8 !important}
.stApp [data-testid^="stBaseButton-secondary"] p,.stApp [data-testid^="stBaseButton-secondary"] span,
.stApp button[kind="secondary"] p,.stApp button[kind="secondaryFormSubmit"] p{color:#1f2d3d !important}
.stApp [data-testid^="stBaseButton-secondary"]:hover,.stApp button[kind="secondary"]:hover{background:#eaf0fb !important;border-color:#1b3a7a !important}
.stApp [data-testid^="stBaseButton-primary"] p,.stApp [data-testid^="stBaseButton-primary"] span,
.stApp button[kind="primary"] p,.stApp button[kind="primaryFormSubmit"] p{color:#ffffff !important}
[data-testid="stHeader"] button,[data-testid="stToolbar"] button,[data-testid="stMainMenu"] button{background:transparent !important;border:none !important}

/* checkbox / radio when not selected */
.stApp label[data-baseweb="checkbox"]:has(input:not(:checked))>span:first-child{background:#ffffff !important;border-color:#8a97ad !important}
.stApp label[data-baseweb="radio"]:has(input:not(:checked))>div:first-child{background:#ffffff !important;border-color:#8a97ad !important}

/* simple bar charts (analytics) */
.bars{background:#fff;border:1px solid #d5deee;border-radius:10px;padding:10px 14px}
.bar{display:flex;align-items:center;gap:10px;margin:7px 0;font-size:13px;color:#1f2d3d}
.bar .bl{width:96px;font-weight:600}
.bar .bt{flex:1;background:#eef2f9;border-radius:6px;height:14px;display:block}
.bar .bt i{display:block;height:100%;background:#fb792b;border-radius:6px}
""" + TICKET_CSS

st.markdown(f"<style>{APP_CSS}</style>", unsafe_allow_html=True)

for k, v in dict(user=None, step="search", results=None, sel=None, draft=None, last_pnr=None).items():
    st.session_state.setdefault(k, v)


# ============================================================
# CLICKABLE SEAT MAP (airplane layout)
# ============================================================
SEAT_MAP_HTML = r'''<!DOCTYPE html>
<html><head><meta charset="utf-8"><meta name="color-scheme" content="light">
<style>
:root{color-scheme:light}
*{box-sizing:border-box}
html,body{margin:0;padding:0;background:transparent;font-family:'Segoe UI',Arial,sans-serif;color:#1f2d3d}
#scroll{height:500px;overflow-y:auto;overflow-x:hidden;padding:6px 0 10px}
#plane{position:relative;margin:0 54px;background:#fff;border:3px solid #b7c3da;
  border-radius:50% 50% 64px 64px / 180px 180px 64px 64px;padding:128px 12px 78px;
  box-shadow:0 2px 10px rgba(27,58,122,.10)}
.cockpit{position:absolute;top:44px;left:50%;transform:translateX(-50%);width:76px;height:26px;background:#35507f;
  border-radius:40px 40px 14px 14px / 26px 26px 14px 14px}
.cockpit:after{content:"";position:absolute;left:50%;top:0;bottom:0;width:3px;background:#fff;transform:translateX(-50%)}
.front{position:absolute;top:84px;left:0;right:0;text-align:center;font-size:11px;color:#5b6b82;letter-spacing:1px}
.wing{position:absolute;width:52px;height:150px;background:#cdd8ee;top:420px}
.wing.l{left:-55px;clip-path:polygon(100% 6%,0 58%,0 100%,100% 80%)}
.wing.r{right:-55px;clip-path:polygon(0 6%,100% 58%,100% 100%,0 80%)}
.fin{position:absolute;bottom:34px;width:34px;height:46px;background:#cdd8ee}
.fin.l{left:-37px;clip-path:polygon(100% 0,0 100%,100% 100%)}
.fin.r{right:-37px;clip-path:polygon(0 0,0 100%,100% 100%)}
#seats{display:grid;grid-template-columns:20px repeat(3,minmax(0,1fr)) 16px repeat(3,minmax(0,1fr));
  column-gap:4px;row-gap:5px;align-items:center}
.hl,.rn{text-align:center;font-size:11px;color:#5b6b82;font-weight:700}
.rn{font-weight:600}
.seat{height:28px;border-radius:8px 8px 5px 5px;display:flex;align-items:center;justify-content:center;
  font-size:11px;font-weight:700;border:1px solid transparent;cursor:pointer;user-select:none;
  transition:transform .08s,box-shadow .08s}
.seat.free{background:#e7f6ec;color:#12703a;border-color:#9fd8b2}
.seat.leg{background:#e6f0ff;color:#1b3a7a;border-color:#8fb2ee}
.seat.taken{background:#dfe3ea;color:#aab2bf;cursor:not-allowed}
.seat.sel{background:#fb792b;color:#fff;border-color:#d85f14}
.seat.free:hover,.seat.leg:hover{transform:translateY(-1px);box-shadow:0 2px 6px rgba(0,0,0,.18)}
.seat.sel:hover{box-shadow:0 2px 6px rgba(216,95,20,.5)}
#legend{display:flex;flex-wrap:wrap;gap:4px 12px;font-size:12px;color:#5b6b82;padding:6px 6px 0}
#legend i{display:inline-block;width:11px;height:11px;border-radius:3px;margin-right:4px;vertical-align:middle}
</style></head>
<body>
<div id="scroll"><div id="plane">
  <div class="cockpit"></div><div class="front">&#9992; FRONT</div>
  <div class="wing l"></div><div class="wing r"></div><div class="fin l"></div><div class="fin r"></div>
  <div id="seats"></div>
</div></div>
<div id="legend">
  <span><i style="background:#e7f6ec;border:1px solid #9fd8b2"></i>Available</span>
  <span><i style="background:#e6f0ff;border:1px solid #8fb2ee"></i>Extra legroom</span>
  <span><i style="background:#dfe3ea"></i>Booked</span>
  <span><i style="background:#fb792b"></i>Your seat</span>
  <span>&nbsp;&bull; Click a seat to select it</span>
</div>
<script>
const LETTERS = "ABCDEF";
function post(type, data) {
  window.parent.postMessage(Object.assign({isStreamlitMessage: true, type: type}, data || {}), "*");
}
function seatType(l) { return "AF".indexOf(l) >= 0 ? "Window" : "CD".indexOf(l) >= 0 ? "Aisle" : "Middle"; }
let firstRender = true;
function render(a) {
  const sc = document.getElementById("scroll");
  const prev = sc.scrollTop;
  const taken = new Set(a.taken || []), chosen = new Set(a.chosen || []), leg = new Set(a.legroom_rows || []);
  const g = document.getElementById("seats");
  g.innerHTML = "";
  const cell = (cls, txt) => {
    const d = document.createElement("div");
    d.className = cls;
    if (txt !== undefined && txt !== "") d.textContent = txt;
    g.appendChild(d);
    return d;
  };
  cell("rn");
  for (const l of LETTERS) { cell("hl", l); if (l === "C") cell("aisle"); }
  const rowEls = [];
  let firstSel = null;
  for (const r of (a.rows || [])) {
    rowEls.push(cell("rn", String(r)));
    for (const l of LETTERS) {
      const s = r + l;
      const st = chosen.has(s) ? "sel" : taken.has(s) ? "taken" : leg.has(r) ? "leg" : "free";
      const d = cell("seat " + st, l);
      d.title = s + " • " + seatType(l) + (leg.has(r) ? " • Extra legroom" : "") + (st === "taken" ? " • Booked" : "");
      if (st === "sel" && !firstSel) firstSel = d;
      if (st !== "taken") {
        d.addEventListener("click", () => post("streamlit:setComponentValue", {
          value: {seat: s, id: Date.now() + "-" + Math.random()}, dataType: "json"}));
      }
      if (l === "C") cell("aisle");
    }
  }
  if (rowEls.length) {
    const mid = rowEls[Math.floor(rowEls.length * 0.42)];
    const top = Math.max(60, mid.offsetTop - 24);
    document.querySelectorAll(".wing").forEach(w => w.style.top = top + "px");
  }
  if (firstRender) {
    firstRender = false;
    if (firstSel) {
      sc.scrollTop = firstSel.getBoundingClientRect().top - sc.getBoundingClientRect().top + sc.scrollTop - 200;
    }
  } else {
    sc.scrollTop = prev;
  }
}
window.addEventListener("message", (e) => {
  if (e.data && e.data.type === "streamlit:render") {
    render(e.data.args || {});
    post("streamlit:setFrameHeight", {height: 552});
  }
});
post("streamlit:componentReady", {apiVersion: 1});
post("streamlit:setFrameHeight", {height: 552});
</script></body></html>
'''

SEAT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "seat_map_component")


def _write_seat_component():
    try:
        os.makedirs(SEAT_DIR, exist_ok=True)
        p = os.path.join(SEAT_DIR, "index.html")

        with open(p, "w", encoding="utf-8") as fh:
            fh.write(SEAT_MAP_HTML)

    except OSError as e:
        st.error(f"Seat component file error: {e}")
        raise




seat_picker = components.declare_component(
    "skybook_seat_map",
    path=SEAT_DIR
)
def toggle_seat(cur, seat, n, free):
    """Click on a seat: un-select it if selected, otherwise select it (oldest pick is dropped if n seats are already chosen)."""
    cur = list(cur)
    if seat in cur:
        cur.remove(seat)
    elif seat in free:
        if len(cur) >= n:
            cur = cur[len(cur) - n + 1:]
        cur.append(seat)
    return cur


# ============================================================
# QR CODE (pure Python - no extra package) + SIGNED PNR VERIFICATION
# ============================================================
QR_PREFIX = "SKYBOOK"
# error-correction level M: version -> (EC codewords per block, [(blocks, data codewords per block), ...])
_QR_M = {1: (10, [(1, 16)]), 2: (16, [(1, 28)]), 3: (26, [(1, 44)]), 4: (18, [(2, 32)]), 5: (24, [(2, 43)]),
         6: (16, [(4, 27)]), 7: (18, [(4, 31)]), 8: (22, [(2, 38), (2, 39)]), 9: (22, [(3, 36), (2, 37)]),
         10: (26, [(4, 43), (1, 44)])}
_QR_ALIGN = {1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34], 7: [6, 22, 38], 8: [6, 24, 42],
             9: [6, 26, 46], 10: [6, 28, 50]}
_MASKS = [lambda x, y: (x + y) % 2 == 0, lambda x, y: y % 2 == 0, lambda x, y: x % 3 == 0,
          lambda x, y: (x + y) % 3 == 0, lambda x, y: (x // 3 + y // 2) % 2 == 0,
          lambda x, y: (x * y) % 2 + (x * y) % 3 == 0, lambda x, y: ((x * y) % 2 + (x * y) % 3) % 2 == 0,
          lambda x, y: ((x + y) % 2 + (x * y) % 3) % 2 == 0]


def _gf_tables():
    exp, log, x = [0] * 512, [0] * 256, 1
    for i in range(255):
        exp[i], log[x] = x, i
        x <<= 1
        if x & 0x100:
            x ^= 0x11D
    for i in range(255, 512):
        exp[i] = exp[i - 255]
    return exp, log


_EXP, _LOG = _gf_tables()


def _gmul(a, b):
    return 0 if a == 0 or b == 0 else _EXP[_LOG[a] + _LOG[b]]


def _rs_gen(deg):
    g = [1]
    for i in range(deg):
        ng = [0] * (len(g) + 1)
        for j, c in enumerate(g):
            ng[j] ^= c
            ng[j + 1] ^= _gmul(c, _EXP[i])
        g = ng
    return g


def _rs_rem(data, gen):
    res = [0] * (len(gen) - 1)
    for b in data:
        f = b ^ res[0]
        res = res[1:] + [0]
        if f:
            for i in range(len(res)):
                res[i] ^= _gmul(gen[i + 1], f)
    return res


def _fmt_bits(ecl, mask):
    data = (ecl << 3) | mask
    rem = data
    for _ in range(10):
        rem = (rem << 1) ^ ((rem >> 9) * 0x537)
    return ((data << 10) | rem) ^ 0x5412


def _qr_penalty(m):
    n, score = len(m), 0

    def runs(line):
        s_, run = 0, 1
        for i in range(1, n):
            if line[i] == line[i - 1]:
                run += 1
            else:
                if run >= 5:
                    s_ += run - 2
                run = 1
        return s_ + (run - 2 if run >= 5 else 0)

    cols = [list(c) for c in zip(*m)]
    for line in m:
        score += runs(line)
    for line in cols:
        score += runs(line)
    for y in range(n - 1):
        for x in range(n - 1):
            if m[y][x] == m[y][x + 1] == m[y + 1][x] == m[y + 1][x + 1]:
                score += 3
    p1 = [True, False, True, True, True, False, True, False, False, False, False]
    p2 = p1[::-1]
    for line in list(m) + cols:
        for i in range(n - 10):
            seg = line[i:i + 11]
            if seg == p1 or seg == p2:
                score += 40
    dark, total = sum(sum(r) for r in m), n * n
    score += max((abs(dark * 20 - total * 10) + total - 1) // total - 1, 0) * 10
    return score


def _qr_matrix(data):
    """Byte-mode QR code, error correction M, versions 1-10. Returns a square list of lists of bools."""
    for ver in range(1, 11):
        ecw, groups = _QR_M[ver]
        cap = sum(n * k for n, k in groups)
        ccbits = 8 if ver < 10 else 16
        if 4 + ccbits + 8 * len(data) <= cap * 8:
            break
    else:
        raise ValueError("QR payload too long")
    bits = []

    def put(v, n):
        bits.extend((v >> i) & 1 for i in range(n - 1, -1, -1))

    put(0b0100, 4)
    put(len(data), ccbits)
    for b in data:
        put(b, 8)
    put(0, min(4, cap * 8 - len(bits)))
    put(0, (-len(bits)) % 8)
    pad = 0xEC
    while len(bits) < cap * 8:
        put(pad, 8)
        pad ^= 0xEC ^ 0x11
    cw = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]
    blocks, pos = [], 0
    for n, k in groups:
        for _ in range(n):
            blocks.append(cw[pos:pos + k])
            pos += k
    gen = _rs_gen(ecw)
    ecs = [_rs_rem(b, gen) for b in blocks]
    out = [b[i] for i in range(max(len(b) for b in blocks)) for b in blocks if i < len(b)]
    out += [e[i] for i in range(ecw) for e in ecs]
    allbits = [(c >> i) & 1 for c in out for i in range(7, -1, -1)]

    size = ver * 4 + 17
    mod = [[False] * size for _ in range(size)]
    fn = [[False] * size for _ in range(size)]

    def setf(m, x, y, dark, mark=False):
        m[y][x] = dark
        if mark:
            fn[y][x] = True

    def draw_fmt(m, mask, mark=False):
        fb = _fmt_bits(0, mask)                      # 0 = error-correction level M
        g = lambda i: (fb >> i) & 1 == 1             # noqa
        for i in range(6):
            setf(m, 8, i, g(i), mark)
        setf(m, 8, 7, g(6), mark)
        setf(m, 8, 8, g(7), mark)
        setf(m, 7, 8, g(8), mark)
        for i in range(9, 15):
            setf(m, 14 - i, 8, g(i), mark)
        for i in range(8):
            setf(m, size - 1 - i, 8, g(i), mark)
        for i in range(8, 15):
            setf(m, 8, size - 15 + i, g(i), mark)
        setf(m, 8, size - 8, True, mark)

    for i in range(size):
        setf(mod, 6, i, i % 2 == 0, True)
        setf(mod, i, 6, i % 2 == 0, True)
    for cx, cy in ((3, 3), (size - 4, 3), (3, size - 4)):
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                x, y = cx + dx, cy + dy
                if 0 <= x < size and 0 <= y < size:
                    setf(mod, x, y, max(abs(dx), abs(dy)) not in (2, 4), True)
    ap = _QR_ALIGN[ver]
    for i, cy in enumerate(ap):
        for j, cx in enumerate(ap):
            if (i == 0 and j == 0) or (i == 0 and j == len(ap) - 1) or (i == len(ap) - 1 and j == 0):
                continue
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    setf(mod, cx + dx, cy + dy, max(abs(dx), abs(dy)) != 1, True)
    draw_fmt(mod, 0, True)
    if ver >= 7:
        rem = ver
        for _ in range(12):
            rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
        vb = (ver << 12) | rem
        for i in range(18):
            a, b = size - 11 + i % 3, i // 3
            setf(mod, a, b, (vb >> i) & 1 == 1, True)
            setf(mod, b, a, (vb >> i) & 1 == 1, True)
    k = 0
    for right in range(size - 1, 0, -2):
        if right <= 6:
            right -= 1
        for vert in range(size):
            for j in range(2):
                x = right - j
                y = size - 1 - vert if ((right + 1) & 2) == 0 else vert
                if not fn[y][x]:
                    mod[y][x] = k < len(allbits) and allbits[k] == 1
                    k += 1
    best, best_score = None, None
    for mask in range(8):
        m = [row[:] for row in mod]
        for y in range(size):
            for x in range(size):
                if not fn[y][x] and _MASKS[mask](x, y):
                    m[y][x] = not m[y][x]
        draw_fmt(m, mask)
        sc = _qr_penalty(m)
        if best is None or sc < best_score:
            best, best_score = m, sc
    return best


def qr_svg(text, border=2):
    """QR code of `text` as an inline SVG string."""
    m = _qr_matrix(text.encode("utf-8"))
    n = len(m)
    dim = n + 2 * border
    d = []
    for y, row in enumerate(m):
        x = 0
        while x < n:
            if row[x]:
                x0 = x
                while x < n and row[x]:
                    x += 1
                d.append(f"M{x0 + border},{y + border}h{x - x0}v1h-{x - x0}z")
            else:
                x += 1
    path = "".join(d)
    return (f"<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 {dim} {dim}' shape-rendering='crispEdges'>"
            f"<rect width='{dim}' height='{dim}' fill='#fff'/><path d='{path}' fill='#000'/></svg>")


@st.cache_resource
def qr_secret():
    """Signing key for QR codes: env SKYBOOK_QR_SECRET, else a random key kept in .qr_secret next to app.py."""
    env = os.getenv("SKYBOOK_QR_SECRET")
    if env:
        return env.encode()
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".qr_secret")
    try:
        if os.path.exists(p):
            with open(p, "rb") as fh:
                key = fh.read().strip()
            if key:
                return key
        key = secrets.token_hex(32).encode()
        with open(p, "wb") as fh:
            fh.write(key)
        return key
    except OSError:
        return secrets.token_hex(32).encode()


def qr_sig(pnr):
    return hmac.new(qr_secret(), pnr.encode(), hashlib.sha256).hexdigest()[:16]


def qr_payload(pnr):
    """Text inside the QR. Set SKYBOOK_BASE_URL (e.g. https://yourapp.com) so a phone camera opens the verify page."""
    sig = qr_sig(pnr)
    base = os.getenv("SKYBOOK_BASE_URL", "").rstrip("/")
    return f"{base}/?verify={pnr}&sig={sig}" if base else f"{QR_PREFIX}|{pnr}|{sig}"


def parse_qr(text):
    t = (text or "").strip()
    if t.upper().startswith(QR_PREFIX + "|"):
        parts = t.split("|")
        if len(parts) == 3:
            return parts[1].strip(), parts[2].strip().lower()
    if "verify=" in t:
        qs = parse_qs(urlparse(t).query)
        pnr = (qs.get("verify") or [""])[0]
        if pnr:
            return pnr.strip(), (qs.get("sig") or [""])[0].strip().lower()
    return None


def verify_ticket(pnr, sig):
    """-> (state, booking). The signature proves the QR was issued by this app; status is read live from the DB."""
    pnr = (pnr or "").strip()
    if not re.fullmatch(r"\d{10}", pnr) or not hmac.compare_digest(qr_sig(pnr).encode(), (sig or "").lower().encode()):
        return "INVALID", None
    rows = q(BOOKING_SQL + "WHERE b.pnr=%s", (pnr,))
    if not rows:
        return "NOT_FOUND", None
    b = rows[0]
    if b["status"] != "CONFIRMED":
        return "CANCELLED", b
    if date.fromisoformat(b["travel_date"]) < date.today():
        return "EXPIRED", b
    return "VALID", b


_VSTATE = {
    "VALID": ("✔ Valid ticket - confirmed booking", "#d6f5e0", "#12703a"),
    "CANCELLED": ("✖ Ticket cancelled - not valid for travel", "#fde0e0", "#a31d1d"),
    "EXPIRED": ("⚠ Journey date has already passed", "#fff4d6", "#7a5200"),
    "INVALID": ("✖ Invalid QR - signature mismatch or tampered code", "#fde0e0", "#a31d1d"),
    "NOT_FOUND": ("✖ Booking not found", "#fde0e0", "#a31d1d"),
}


def verification_card(state, b):
    """Public result: only what gate staff need (masked names, no passport / contact / payment details)."""
    title, bg, fg = _VSTATE[state]
    body = ""
    if b:
        pax = get_pax(b["id"])
        tdt = date.fromisoformat(b["travel_date"])
        route = f"{city_label(b['origin'])} → {city_label(b['destination'])}" + (f" via {b['via']}" if b.get("via") else "")
        rows = [("PNR", b["pnr"]), ("Flight", f"{b['airline']} {fno(b)}"), ("Route", route),
                ("Departure", f"{tdt.strftime('%a, %d %b %Y')} • {b['dep_time']}"), ("Class", b["cabin"]),
                ("Passengers", ", ".join(mask_name(p["name"]) for p in pax)),
                ("Seats", ", ".join(p["seat"] for p in pax))]
        body = "".join(f"<div class='frow'><span>{esc(a)}</span><b>{esc(str(v))}</b></div>" for a, v in rows)
    return H(f"<div class='sumbox' style='border-left-color:{fg}'>"
             f"<div style='background:{bg};color:{fg};font-weight:700;padding:8px 12px;border-radius:8px;margin-bottom:8px'>{title}</div>"
             f"{body}</div>")


def verify_page(pnr, sig):
    """Opened by scanning the QR (when SKYBOOK_BASE_URL is set). No login needed."""
    st.markdown("### Ticket verification")
    state, b = verify_ticket(pnr, sig)
    st.markdown(verification_card(state, b), unsafe_allow_html=True)
    if st.button("Open SkyBook"):
        st.query_params.clear()
        st.rerun()


def decode_qr_image(data):
    """Read a QR from image bytes (needs opencv-python-headless; returns '' if unavailable / not found)."""
    try:
        import cv2
        import numpy as np
        img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            return ""
        val, _, _ = cv2.QRCodeDetector().detectAndDecode(img)
        return val or ""
    except Exception:  # noqa
        return ""


def qr_verify_widget():
    import importlib.util
    st.subheader("Verify ticket via QR")
    st.caption("Scan the QR printed on the e-ticket, then paste its text here (or upload / scan the QR image).")
    txt = st.text_input("QR text", key="qr_text", placeholder=f"{QR_PREFIX}|1234567890|…")
    img_bytes = None
    if importlib.util.find_spec("cv2"):
        up = st.file_uploader("…or upload a QR image", type=["png", "jpg", "jpeg"], key="qr_up")
        if up is not None:
            img_bytes = up.getvalue()
        elif st.checkbox("Use camera", key="qr_use_cam"):
            cam = st.camera_input("Show the QR to the camera", key="qr_cam")
            if cam is not None:
                img_bytes = cam.getvalue()
    else:
        st.caption("Image / camera scanning needs `python -m pip install opencv-python-headless` "
                   "(pasting the QR text works without it).")
    if st.button("Verify QR", type="primary"):
        raw = txt.strip() or (decode_qr_image(img_bytes) if img_bytes else "")
        parsed = parse_qr(raw)
        if not raw:
            st.error("Paste the QR text or upload a QR image first.")
        elif not parsed:
            st.markdown(verification_card("INVALID", None), unsafe_allow_html=True)
        else:
            state, b = verify_ticket(*parsed)
            st.markdown(verification_card(state, b), unsafe_allow_html=True)


# ============================================================
# SEAT MAP + TICKET HTML
# ============================================================
def seat_map_html(cabin, taken, chosen):
    out = ["<div class='seatmap'><div class='nose'>✈ FRONT</div>"]
    hdr = "<span class='rn'></span>"
    for l in LETTERS:
        hdr += f"<span class='hl'>{l}</span>"
        if l == "C":
            hdr += "<span class='aisle'></span>"
    out.append(f"<div class='srow'>{hdr}</div>")
    for r in cabin_rows(cabin):
        cells = f"<span class='rn'>{r}</span>"
        for l in LETTERS:
            s = f"{r}{l}"
            cls = "sel" if s in chosen else "taken" if s in taken else (
                "leg" if (cabin == "Economy" and r in LEGROOM_ROWS) else "free")
            cells += f"<span class='seat {cls}' title='{s}'>{l}</span>"
            if l == "C":
                cells += "<span class='aisle'></span>"
        out.append(f"<div class='srow'>{cells}</div>")
    out.append("</div>")
    out.append(H("""<div class='legend'><i style='background:#e7f6ec;border:1px solid #9fd8b2'></i>Available
        <i style='background:#e6f0ff;border:1px solid #8fb2ee'></i>Extra legroom
        <i style='background:#dfe3ea'></i>Booked<i style='background:#fb792b'></i>Your seat</div>"""))
    return "".join(out)


def ticket_html(b, pax):
    tdt = date.fromisoformat(b["travel_date"])
    arr_next = next_day_txt(b)
    ok = b["status"] == "CONFIRMED"
    intl = is_intl(b)
    pp_head = "<th>Passport</th>" if intl else ""
    small = "font-size:11px;color:#5b6b82"

    def prow(i, p):
        row = int(p["seat"][:-1])
        extra = ", Extra legroom" if (b["cabin"] == "Economy" and row in LEGROOM_ROWS) else ""
        src = {"AUTO": "Auto-assigned", "MANUAL": "Chosen by passenger"}.get(p.get("seat_source"), "")
        src_html = f"<br><span style='{small}'>{src}</span>" if src else ""
        pp_cell = ""
        if intl:
            pp_cell = (f"<td>{esc(mask_pp(p.get('passport_no')))}<br><span style='{small}'>"
                       f"{esc(country_name(p.get('nationality')))} • exp {esc(p.get('passport_expiry') or '-')}</span></td>")
        return (f"<tr><td>{i + 1}</td><td>{esc(p['name'])}</td><td>{p['age']} / {esc(p['gender'][0])}</td>{pp_cell}"
                f"<td><b>{p['seat']}</b> ({seat_type(p['seat'][-1])}{extra}){src_html}</td>"
                f"<td>{pref_badge(p.get('pref_result'))}</td><td>{p['baggage_kg']} kg</td></tr>")

    prows = "".join(prow(i, p) for i, p in enumerate(pax))
    cur = b.get("currency") or "INR"
    fx = ""
    if cur != "INR" and b.get("fx_rate"):
        fx = (f" <span style='font-weight:400;color:#5b6b82;font-size:12px'>"
              f"(≈ {money_in(b['total'], cur, b['fx_rate'])} indicative @ ₹{b['fx_rate']:g}/{cur})</span>")
    st_cls = "ok" if ok else "no"
    req = esc(req_pref_txt(b["seat_pref"], b["zone_pref"], b["legroom"]))
    via_line = f"<br>1 stop via {b['via']}" if b.get("via") else ""
    try:
        qr = qr_svg(qr_payload(b["pnr"]))
    except ValueError:
        qr = qr_svg(f"{QR_PREFIX}|{b['pnr']}|{qr_sig(b['pnr'])}")
    return H(f"""<div class='tk'>
    <div class='tk-h'><b>✈ {APP_NAME} E-Ticket</b><span>PNR: <b>{b['pnr']}</b>
    &nbsp;<span class='tk-st {st_cls}'>{b['status']}</span></span></div>
    <div class='tk-b'>
    <div class='tk-r'>
      <div><div class='tk-c'>{b['origin']}</div><div class='tk-s'>{esc(CITIES[b['origin']][0])} • {b['dep_time']}</div></div>
      <div class='tk-m'>{esc(b['airline'])} {fno(b)}<br>────── ✈ ──────<br>{dur_txt(b['duration_min'])}{via_line}</div>
      <div style='text-align:right'><div class='tk-c'>{b['destination']}</div><div class='tk-s'>{esc(CITIES[b['destination']][0])} • {b['arr_time']}{arr_next}</div></div>
    </div>
    {itinerary_html(b)}
    <div class='tk-g'>
      <div><small>Date</small><b>{tdt.strftime('%a, %d %b %Y')}</b></div>
      <div><small>Class</small><b>{b['cabin']}</b></div>
      <div><small>Meal</small><b>{esc(b['meal'])}</b></div>
      <div><small>Requested preference</small><b>{req}</b></div>
    </div>
    <table><tr><th>#</th><th>Passenger</th><th>Age / Sex</th>{pp_head}<th>Allocated seat</th><th>Preference</th><th>Check-in baggage</th></tr>{prows}</table>
    <div class='tk-ft'>
      <div class='tk-s'>Contact: {esc(b['contact_email'])} • {esc(b['contact_phone'])} • Paid via {esc(b['payment_mode'])}</div>
      <div class='tk-qr'>{qr}<span>Scan to verify</span></div>
    </div>
    </div>
    <div class='tk-f'><span>Total paid</span><b>{inr(b['total'])}{fx}</b></div></div>""")


def ticket_file(b, pax):
    return f"<html><head><meta charset='utf-8'><style>body{{background:#f2f5fa;padding:20px}}{TICKET_CSS}</style></head><body>{ticket_html(b, pax)}</body></html>"


BOOKING_SQL = (
    "SELECT b.*, f.flight_no, f.airline, f.origin, f.destination, f.dep_time, f.arr_time, f.duration_min, "
    "f.via, f.layover_min, f.leg1_no, f.leg2_no, f.leg1_min, f.leg2_min "
    "FROM bookings b JOIN flights f ON f.id=b.flight_id "
)


def get_pax(bid):
    return q("SELECT * FROM passengers WHERE booking_id=%s ORDER BY id", (bid,))


# ============================================================
# AUTH (login / register page + sidebar)
# ============================================================
def auth_page():
    """Shown first when the website opens (and after logout). Nothing else is visible until login."""
    _, mid, _ = st.columns([1, 1.6, 1])
    with mid:
        st.markdown(f"### Welcome to {APP_NAME}")
        st.caption("Please log in or create an account to search and book flights.")
        t1, t2 = st.tabs(["Login", "Register"])
        with t1, st.form("login"):
            em = st.text_input("Email")
            pw = st.text_input("Password", type="password")
            if st.form_submit_button("Login", type="primary", width="stretch"):
                r = q("SELECT * FROM users WHERE email=%s", (em.strip().lower(),))
                if r and hash_pw(pw, r[0]["salt"]) == r[0]["pw_hash"]:
                    st.session_state.user = dict(id=r[0]["id"], name=r[0]["name"], email=r[0]["email"],
                                                 phone=r[0]["phone"] or "")
                    st.session_state.step = "search"
                    st.rerun()
                else:
                    st.error("Incorrect email or password.")
        with t2, st.form("register"):
            nm = st.text_input("Full name")
            em2 = st.text_input("Email ")
            ph = st.text_input("Mobile (10 digit)", max_chars=10)
            pw2 = st.text_input("Password (min 6)", type="password")
            if st.form_submit_button("Create account", type="primary", width="stretch"):
                if not nm.strip() or "@" not in em2 or not ph.isdigit() or len(ph) != 10 or len(pw2) < 6:
                    st.error("Please fill in all fields correctly.")
                elif q("SELECT id FROM users WHERE email=%s", (em2.strip().lower(),)):
                    st.error("This email is already registered.")
                else:
                    salt = secrets.token_hex(16)
                    uid = ex("INSERT INTO users (name,email,phone,salt,pw_hash,created_at) VALUES (%s,%s,%s,%s,%s,%s)",
                             (nm.strip(), em2.strip().lower(), ph, salt, hash_pw(pw2, salt),
                              datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
                    st.session_state.user = dict(id=uid, name=nm.strip(), email=em2.strip().lower(), phone=ph)
                    st.session_state.step = "search"
                    st.rerun()


def sidebar():
    """Only rendered after login."""
    with st.sidebar:
        st.markdown(f"### ✈️ {APP_NAME}")
        u = st.session_state.user
        st.success(f"Welcome, {u['name']}")
        st.caption(u["email"])
        if st.button("Logout", width="stretch"):
            for k in ("user", "sel", "draft", "results", "last_pnr"):
                st.session_state[k] = None
            st.session_state.step = "search"
            st.rerun()
        st.divider()
        if BACKEND == "mysql":
            st.caption("🟢 Database: MySQL")
        else:
            st.caption("🟡 Database: SQLite (could not connect to MySQL)")
            if BACKEND_ERR and BACKEND_ERR != "forced":
                with st.expander("Error detail"):
                    st.code(BACKEND_ERR)


def _match_codes(codes, query, current=None):
    """Exact word-prefix filter: 'agra' -> only Agra, not fuzzy letter matches."""
    query = (query or "").strip().lower()
    if not query:
        return codes
    out = []
    for c in codes:
        words = f"{CITIES[c][0]} {c} {AIRPORT_INFO[c][0]}".lower().replace("-", " ").replace("/", " ").split()
        if any(w.startswith(query) for w in words) or f"{CITIES[c][0]} {AIRPORT_INFO[c][0]}".lower().startswith(query):
            out.append(c)
    if current and current not in out:
        out.insert(0, current)
    return out


try:
    from streamlit_searchbox import st_searchbox
except ImportError:  # pip install streamlit-searchbox
    st_searchbox = None


def airport_input(col, label, key, codes):
    """Single box: type city / airport / code and only exact word-prefix matches are listed."""
    if st_searchbox is not None:
        with col:
            return st_searchbox(
                lambda term: [(city_label(c), c) for c in _match_codes(codes, term)[:30]] if (term or "").strip() else [],
                placeholder="Type city or code", label=label, key=key)
    # fallback if streamlit-searchbox is not installed (old two-box UI)
    qx = col.text_input(f"Search {label}", placeholder="Type city or code", key=key + "_q")
    return col.selectbox(label, _match_codes(codes, qx, st.session_state.get(key)), index=None,
                         placeholder="City or airport code", format_func=city_label, key=key)


# ============================================================
# STEP 1 : SEARCH
# ============================================================
def step_search():
    codes = airport_codes()
    if not ALL_AIRPORTS:
        st.warning("Only 10 demo airports are loaded. To unlock every airport in the world, run "
                   "`python -m pip install airportsdata` and restart the app.")
    with st.container(border=True):
        c1, c2, c3, c4, c5 = st.columns([2, 2, 1.6, 1.2, 1.5])
        # empty by default: type a city, airport name or 3-letter code (e.g. JAI) and the list filters as you type
        o = airport_input(c1, "From", "sf_from", codes)
        d = airport_input(c2, "To", "sf_to", codes)
        if o:
            c1.caption(f"✈ {AIRPORT_INFO[o][0]}, {country_name(AIRPORT_INFO[o][1])}")
        if d:
            c2.caption(f"✈ {AIRPORT_INFO[d][0]}, {country_name(AIRPORT_INFO[d][1])}")
        tdate = c3.date_input("Departure", value=None, min_value=date.today(),
                              max_value=date.today() + timedelta(days=120), key="sf_date")
        pax = c4.number_input("Passengers", min_value=1, max_value=6, value=None, step=1, placeholder="1-6",
                              key="sf_pax")
        cabin = c5.selectbox("Class", ["Economy", "Business"])
        if st.button("Search flights", type="primary"):
            if not (o and d and tdate and pax):
                st.error("Please fill From, To, Departure date and Passengers.")
            elif o == d:
                st.error("Origin and destination must be different.")
            else:
                st.session_state.results = dict(o=o, d=d, date=tdate, pax=int(pax), cabin=cabin)

    r = st.session_state.results
    if not r:
        st.info("Choose a route and date to search for flights.")
        return
    ensure_route(r["o"], r["d"])
    flights = q("SELECT * FROM flights WHERE origin=%s AND destination=%s ORDER BY dep_time", (r["o"], r["d"]))
    if not route_mode(r["o"], r["d"])["direct"]:      # long-haul: only connecting itineraries are sold
        flights = [f for f in flights if f["via"]]
    if r["date"] == date.today():
        cutoff = (datetime.now() + timedelta(hours=1)).strftime("%H:%M")
        flights = [f for f in flights if f["dep_time"] > cutoff]
    st.markdown(f"#### {city_label(r['o'])} → {city_label(r['d'])} • {r['date'].strftime('%d %b %Y')} • "
                f"{r['pax']} passenger(s) • {r['cabin']}")
    if not flights:
        st.warning("No flights found for this date. Please try another date.")
        return
    for f in flights:
        fpp = fare_per_pax(f["base_fare"], r["cabin"], r["date"])
        left = len(free_in_cabin(taken_seats(f["id"], r["date"].isoformat()), r["cabin"]))
        nxt = next_day_txt(f)
        with st.container(border=True):
            c1, c2, c3, c4 = st.columns([2.2, 4, 1.6, 1.6], vertical_alignment="center")
            c1.markdown(H(f"<div class='fl'><div><div class='al'>{esc(f['airline'])}</div>"
                          f"<div class='fn'>{fno(f)}</div></div></div>"), unsafe_allow_html=True)
            c2.markdown(H(f"<div class='fl'><div class='tm'>{f['dep_time']} <span class='dur'>── {dur_txt(f['duration_min'])} ──</span> "
                          f"{f['arr_time']}{nxt}</div></div><div class='rt'>{f['origin']} → {f['destination']} • {stops_text(f)}</div>"),
                        unsafe_allow_html=True)
            c3.markdown(H(f"<div class='pr'>{inr(fpp)}</div><div class='sl {'low' if left < 15 else ''}'>{left} seats left</div>"),
                        unsafe_allow_html=True)
            if c4.button("Book", key=f"book{f['id']}", type="primary", width="stretch", disabled=left < r["pax"]):
                st.session_state.sel = dict(flight=f, date=r["date"], pax=r["pax"], cabin=r["cabin"], fpp=fpp)
                st.session_state.step = "passengers"
                st.rerun()


# ============================================================
# STEP 2 : PASSENGERS + PREFERENCES
# ============================================================
def summary_box(sel):
    f = sel["flight"]
    st.markdown(H(f"<div class='sumbox'><b>{esc(f['airline'])} {fno(f)}</b> &nbsp;|&nbsp; "
                  f"{city_label(f['origin'])} → {city_label(f['destination'])} &nbsp;|&nbsp; "
                  f"{sel['date'].strftime('%a, %d %b %Y')} &nbsp;|&nbsp; {f['dep_time']} – {f['arr_time']} &nbsp;|&nbsp; "
                  f"{sel['cabin']} &nbsp;|&nbsp; {sel['pax']} passenger(s){via_note(f)}</div>"), unsafe_allow_html=True)


def step_passengers():
    sel = st.session_state.sel
    f, n, cabin, tdate, fpp = sel["flight"], sel["pax"], sel["cabin"], sel["date"], sel["fpp"]
    summary_box(sel)
    u = st.session_state.user
    intl = is_intl(f)
    nat_opts = nationality_codes() if intl else []
    left, right = st.columns([2.1, 1])
    with left:
        st.subheader("Passenger details")
        if intl:
            st.caption("International trip: passport details are required for every passenger.")
        pax = []
        for i in range(n):
            with st.container(border=True):
                st.markdown(f"**Passenger {i + 1}**")
                c1, c2, c3 = st.columns([3, 1, 1.5])
                name = c1.text_input("Full name (as per ID)", key=f"pn{i}")
                age = c2.number_input("Age", 2, 99, 25, key=f"pa{i}")
                gender = c3.selectbox("Gender", ["Male", "Female", "Other"], key=f"pg{i}")
                kg = st.slider(f"Check-in baggage (kg) — free {FREE_KG[cabin]} kg, extra {inr(EXTRA_KG_RATE)}/kg",
                               0, 40, 10, key=f"pk{i}")
                extra = {}
                if intl:
                    k1, k2, k3 = st.columns([2, 2, 1.6])
                    ppn = k1.text_input("Passport number", key=f"pp{i}", max_chars=9)
                    pnat = k2.selectbox("Nationality", nat_opts, format_func=country_label, key=f"pc{i}")
                    pexp = k3.date_input("Passport expiry", value=date.today() + timedelta(days=365 * 5),
                                         min_value=date.today(), max_value=date.today() + timedelta(days=365 * 12),
                                         key=f"pe{i}")
                    extra = dict(passport=ppn.strip().upper(), nat=pnat, pexp=pexp)
                pax.append(dict(name=name.strip(), age=int(age), gender=gender, kg=int(kg), **extra))
        c1, c2 = st.columns(2)
        email = c1.text_input("Contact email", value=u["email"])
        phone = c2.text_input("Contact mobile", value=u["phone"], max_chars=10)

        st.subheader("Seat preference (your request)")
        st.caption("This is only a request. The seat actually allocated to each passenger is shown below "
                   "and can be changed.")
        p1, p2, p3, p4 = st.columns(4)
        seat_pref = p1.selectbox("Seat type", ["No preference", "Window", "Aisle", "Middle"])
        zone_pref = p2.selectbox("Cabin zone", ["No preference", "Front", "Middle", "Rear"])
        meal = p3.selectbox("Meal", list(MEAL_PRICE))
        legroom = p4.checkbox("Extra legroom", disabled=cabin == "Business",
                              help="Rows 6, 14, 15 (+₹500/seat)")
        taken = taken_seats(f["id"], tdate.isoformat())
        suggested = auto_assign(taken, n, cabin, seat_pref, zone_pref, legroom and cabin == "Economy")
        if not suggested:
            st.error("Not enough seats available. Please choose another flight.")
            return
        ms_key = f"seatsel_{f['id']}_{tdate}_{'_'.join(suggested)}"
        st.session_state.setdefault(ms_key, list(suggested))
        click_req = st.session_state.pop("seat_click", None)
        if click_req and click_req["key"] == ms_key:
            st.session_state[ms_key] = toggle_seat(st.session_state[ms_key], click_req["seat"], n,
                                                   free_in_cabin(taken, cabin))
        m1, m2 = st.columns([1, 1])
        with m1:
            st.markdown("**Allocated seats** (auto-suggested from your preference)")
            chosen = st.multiselect(
                f"Change seats here if needed ({n} seat(s))",
                free_in_cabin(taken, cabin), max_selections=n,
                format_func=lambda s: f"{s} • {seat_type(s[-1])}" + (" • Extra legroom" if (cabin == "Economy" and int(s[:-1]) in LEGROOM_ROWS) else ""),
                key=ms_key)
            if len(chosen) == n:
                st.success("Seats: " + ", ".join(sorted(chosen, key=lambda s: (int(s[:-1]), s[-1]))))
            else:
                st.warning(f"Please select exactly {n} seat(s).")
        with m2:
            click = seat_picker(cabin=cabin, rows=list(cabin_rows(cabin)), taken=sorted(taken), chosen=list(chosen),
                                legroom_rows=sorted(LEGROOM_ROWS) if cabin == "Economy" else [],
                                key=f"seatmap_{f['id']}_{tdate}_{cabin}", default=None)
            if click and click.get("id") != st.session_state.get("seat_click_done"):
                st.session_state["seat_click_done"] = click.get("id")
                st.session_state["seat_click"] = dict(seat=click["seat"], key=ms_key)
                st.rerun()

    fr = compute_fare(fpp, n, cabin, [p["kg"] for p in pax], chosen, meal)
    with right:
        cur = currency_picker(intl, "p")
        with st.container(border=True):
            st.markdown("#### Fare summary")
            st.markdown(fare_rows_html(fr, cur), unsafe_allow_html=True)
        if st.button("Review & pay", type="primary", width="stretch"):
            if any(not p["name"] for p in pax):
                st.error("Please enter the names of all passengers.")
            elif "@" not in email or not phone.isdigit() or len(phone) != 10:
                st.error("Enter a valid email and a 10-digit mobile number.")
            elif len(chosen) != n:
                st.error(f"Please select exactly {n} seat(s).")
            elif intl and passport_errors(pax, tdate):
                st.error(passport_errors(pax, tdate)[0])
            else:
                st.session_state.draft = dict(pax=pax, email=email.strip(), phone=phone, seat_pref=seat_pref,
                                              zone_pref=zone_pref, legroom=int(legroom), meal=meal,
                                              suggested=list(suggested),
                                              seats=sorted(chosen, key=lambda s: (int(s[:-1]), s[-1])))
                st.session_state.step = "review"
                st.rerun()
        if st.button("← Back to flights", width="stretch"):
            st.session_state.step = "search"
            st.rerun()


# ============================================================
# STEP 3 : REVIEW + PAY
# ============================================================
def create_booking(sel, dr, pay_mode, currency="INR"):
    f, tdate = sel["flight"], sel["date"].isoformat()
    fr = compute_fare(sel["fpp"], sel["pax"], sel["cabin"], [p["kg"] for p in dr["pax"]], dr["seats"], dr["meal"])
    if is_intl(f):
        errs = passport_errors(dr["pax"], sel["date"])
        if errs:
            raise ValueError(errs[0])
    if currency not in CURRENCIES:
        currency = "INR"
    if set(dr["seats"]) & blocked_seats(f["id"], tdate):
        raise ValueError("The selected seat is no longer available. Please choose again.")
    with Tx() as t:
        rows = t.execute(
            "SELECT p.seat FROM passengers p JOIN bookings b ON b.id=p.booking_id "
            "WHERE b.flight_id=%s AND b.travel_date=%s AND b.status='CONFIRMED'", (f["id"], tdate)).fetchall()
        if set(dr["seats"]) & {dict(r)["seat"] for r in rows}:
            raise ValueError("The selected seat was just booked by someone else. Please choose again.")
        while True:
            pnr = "".join(random.choices(string.digits, k=10))
            if not t.execute("SELECT id FROM bookings WHERE pnr=%s", (pnr,)).fetchall():
                break
        cur = t.execute(
            "INSERT INTO bookings (pnr,user_id,flight_id,travel_date,cabin,seat_pref,zone_pref,legroom,meal,"
            "contact_email,contact_phone,base_amount,baggage_amount,seat_amount,meal_amount,fees,tax,total,"
            "payment_mode,status,created_at,currency,fx_rate) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (pnr, st.session_state.user["id"], f["id"], tdate, sel["cabin"], dr["seat_pref"], dr["zone_pref"],
             dr["legroom"], dr["meal"], dr["email"], dr["phone"], fr["base"], fr["bag"], fr["seat"], fr["meal"],
             fr["fees"], fr["tax"], fr["total"], pay_mode, "CONFIRMED", datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
             currency, float(CURRENCIES[currency][1])))
        bid = cur.lastrowid
        suggested = set(dr.get("suggested") or [])
        for p, seat in zip(dr["pax"], dr["seats"]):
            # requested preference (booking level) and allocated seat (per passenger) are stored separately
            t.execute("INSERT INTO passengers (booking_id,name,age,gender,seat,baggage_kg,passport_no,nationality,"
                      "passport_expiry,seat_source,pref_result) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                      (bid, p["name"], p["age"], p["gender"], seat, p["kg"], p.get("passport"), p.get("nat"),
                       p["pexp"].isoformat() if p.get("pexp") else None,
                       "AUTO" if seat in suggested else "MANUAL",
                       pref_result(seat, dr["seat_pref"], dr["zone_pref"], bool(dr["legroom"]))))
    return pnr


def step_review():
    sel, dr = st.session_state.sel, st.session_state.draft
    summary_box(sel)
    fr = compute_fare(sel["fpp"], sel["pax"], sel["cabin"], [p["kg"] for p in dr["pax"]], dr["seats"], dr["meal"])
    left, right = st.columns([2, 1])
    with left:
        st.subheader("Review booking")
        intl = is_intl(sel["flight"])
        lg = bool(dr["legroom"])
        trows = "".join(
            f"<tr><td>{esc(p['name'])}</td><td>{p['age']}</td><td>{esc(p['gender'])}</td>"
            + (f"<td>{esc(mask_pp(p.get('passport')))} ({esc(p.get('nat') or '')})</td>" if intl else "")
            + f"<td><b>{s}</b> ({seat_type(s[-1])})</td>"
            f"<td>{pref_badge(pref_result(s, dr['seat_pref'], dr['zone_pref'], lg))}</td><td>{p['kg']} kg</td></tr>"
            for p, s in zip(dr["pax"], dr["seats"]))
        pp_th = "<th>Passport</th>" if intl else ""
        st.markdown(H("<div class='tk'><table><tr><th>Passenger</th><th>Age</th><th>Gender</th>"
                      f"{pp_th}<th>Allocated seat</th><th>Your preference</th><th>Baggage</th></tr>{trows}</table></div>"),
                    unsafe_allow_html=True)
        st.caption(f"Meal: {dr['meal']} • Requested preference: {req_pref_txt(dr['seat_pref'], dr['zone_pref'], lg)} • "
                   f"Contact: {dr['email']}, {dr['phone']}")
        st.subheader("Payment")
        mode = st.radio("Payment mode", ["UPI", "Credit / Debit card", "Net banking", "Wallet"], horizontal=True)
        st.caption("Demo project — no real payment is processed.")
    with right:
        cur = currency_picker(is_intl(sel["flight"]), "r")
        with st.container(border=True):
            st.markdown("#### Fare summary")
            st.markdown(fare_rows_html(fr, cur), unsafe_allow_html=True)
        if cur != "INR":
            st.caption("Payment is processed in INR; the amount in other currencies is indicative.")
        if st.button(f"Pay {inr(fr['total'])} & confirm", type="primary", width="stretch"):
            try:
                st.session_state.last_pnr = create_booking(sel, dr, mode, cur)
                st.session_state.step = "ticket"
                st.rerun()
            except ValueError as e:
                st.error(str(e))
        if st.button("← Edit details", width="stretch"):
            st.session_state.step = "passengers"
            st.rerun()


# ============================================================
# STEP 4 : TICKET
# ============================================================
def step_ticket():
    b = q(BOOKING_SQL + "WHERE b.pnr=%s", (st.session_state.last_pnr,))[0]
    pax = get_pax(b["id"])
    st.success(f"Booking confirmed! Your PNR: {b['pnr']}")
    st.markdown(ticket_html(b, pax), unsafe_allow_html=True)
    c1, c2, _ = st.columns([1, 1, 3])
    c1.download_button("Download ticket", ticket_file(b, pax), file_name=f"ticket_{b['pnr']}.html",
                       mime="text/html", width="stretch")
    if c2.button("Book another flight", type="primary", width="stretch"):
        st.session_state.step = "search"
        st.session_state.sel = st.session_state.draft = None
        st.rerun()


# ============================================================
# MY BOOKINGS / PNR / ANALYTICS
# ============================================================
def tab_my_bookings():
    u = st.session_state.user
    rows = q(BOOKING_SQL + "WHERE b.user_id=%s ORDER BY b.id DESC", (u["id"],))
    if not rows:
        st.info("You have no bookings yet.")
        return
    for b in rows:
        pax = get_pax(b["id"])
        label = f"{b['pnr']}  •  {b['origin']} → {b['destination']}  •  {b['travel_date']}  •  {b['status']}"
        with st.expander(label):
            st.markdown(ticket_html(b, pax), unsafe_allow_html=True)
            c1, c2, _ = st.columns([1, 1, 3])
            c1.download_button("Download", ticket_file(b, pax), file_name=f"ticket_{b['pnr']}.html",
                               mime="text/html", key=f"dl{b['pnr']}", width="stretch")
            if b["status"] == "CONFIRMED" and date.fromisoformat(b["travel_date"]) >= date.today():
                if c2.button("Cancel ticket", key=f"cx{b['pnr']}", width="stretch"):
                    ex("UPDATE bookings SET status='CANCELLED' WHERE id=%s", (b["id"],))
                    st.toast(f"Cancelled. Refund of {inr(b['total'] * 0.8)} (80%) will be processed in 5-7 days.")
                    st.rerun()


def tab_pnr():
    pnr = st.text_input("10 digit PNR number", max_chars=10)
    if st.button("Check PNR status", type="primary"):
        r = q(BOOKING_SQL + "WHERE b.pnr=%s", (pnr.strip(),))
        if not r:
            st.error("PNR not found.")
        else:
            st.markdown(ticket_html(r[0], get_pax(r[0]["id"])), unsafe_allow_html=True)
    st.divider()
    qr_verify_widget()


def tab_analytics():
    rows = q("SELECT b.pnr, b.travel_date, b.cabin, b.total, b.status, b.created_at, f.origin, f.destination, "
             "f.airline, (SELECT COUNT(*) FROM passengers p WHERE p.booking_id=b.id) AS passengers "
             "FROM bookings b JOIN flights f ON f.id=b.flight_id")
    if not rows:
        st.info("No booking data yet. Analytics will appear after the first booking.")
        return
    df = pd.DataFrame(rows)
    ok = df[df.status == "CONFIRMED"]
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Bookings", len(df))
    c2.metric("Passengers", int(ok.passengers.sum()))
    c3.metric("Revenue", inr(ok.total.sum()))
    c4.metric("Cancelled", int((df.status == "CANCELLED").sum()))
    df["route"] = df.origin + "-" + df.destination
    a, b = st.columns(2)
    a.markdown("**Top routes**")
    a.markdown(bars_html(df.route.value_counts().head(10).to_dict()), unsafe_allow_html=True)
    b.markdown("**Airline wise bookings**")
    b.markdown(bars_html(df.airline.value_counts().to_dict()), unsafe_allow_html=True)
    st.download_button("Export bookings CSV (Power BI)", df.to_csv(index=False), file_name="bookings.csv",
                       mime="text/csv")


# ============================================================
# MAIN
# ============================================================
st.markdown(f"<div class='hero'><h1>✈ {APP_NAME}</h1>"
            f"<p>Search flights • Choose your seat • Instant e-ticket</p></div>", unsafe_allow_html=True)

_vq = st.query_params.get("verify")          # opened by scanning a ticket QR: public verification page
if _vq:
    verify_page(_vq, st.query_params.get("sig", ""))
    st.stop()

if not st.session_state.user:
    auth_page()
    st.stop()

sidebar()

t1, t2, t3, t4 = st.tabs(["Book flight", "My bookings", "PNR status", "Analytics"])
with t1:
    step = st.session_state.step
    if step == "passengers" and st.session_state.sel:
        step_passengers()
    elif step == "review" and st.session_state.draft:
        step_review()
    elif step == "ticket" and st.session_state.last_pnr:
        step_ticket()
    else:
        step_search()
with t2:
    tab_my_bookings()
with t3:
    tab_pnr()
with t4:
    tab_analytics()

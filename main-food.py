#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
City → Weather-aware schedule + Places + Diet & Cuisine-filtered Restaurants + Dish suggestions + Cost estimate.

Free data sources:
- Open-Meteo: geocoding + hourly & daily forecast (no API key)
- OpenStreetMap via Overpass: restaurants (no API key)
- OpenTripMap: points of interest (optional; set OPENTRIPMAP_API_KEY)

Examples:
  python main_food.py --city "Rome" --meal dinner --diet vegetarian --people 2 --cuisines italian,indian
  python main_food.py --city "Bangalore" --meal lunch --diet vegan --people 3 --cuisines indian,thai,mediterranean
"""

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple

try:
    import requests
except ImportError:
    print("Please: pip install requests", file=sys.stderr)
    sys.exit(1)

# -----------------------------
# Small HTTP helper with retry
# -----------------------------
def _get(url: str, params: dict = None, timeout: int = 20) -> Optional[requests.Response]:
    params = params or {}
    for i in range(3):
        try:
            r = requests.get(url, params=params, timeout=timeout)
            if r.status_code == 200:
                return r
            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(1.2 * (i + 1))
            else:
                return None
        except requests.RequestException:
            time.sleep(0.8 * (i + 1))
    return None

def clamp(n, lo, hi):
    return max(lo, min(hi, n))

# -----------------------------
# Geocoding + Weather (Open-Meteo)
# -----------------------------
def geocode_city(city: str) -> Optional[Tuple[float, float, str, str]]:
    r = _get("https://geocoding-api.open-meteo.com/v1/search",
             {"name": city, "count": 1, "language": "en", "format": "json"})
    if not r:
        return None
    data = r.json()
    if not data.get("results"):
        return None
    g = data["results"][0]
    return g["latitude"], g["longitude"], g.get("name", city), g.get("country_code", "")

def get_weather(lat: float, lon: float):
    params = {
        "latitude": lat,
        "longitude": lon,
        "hourly": "temperature_2m,precipitation_probability",
        "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max,weathercode",
        "timezone": "auto",
    }
    r = _get("https://api.open-meteo.com/v1/forecast", params)
    return r.json() if r else None

def summarize_weather(daily: dict) -> Optional[str]:
    try:
        tmax = daily["temperature_2m_max"][0]
        tmin = daily["temperature_2m_min"][0]
        pprec = daily["precipitation_probability_max"][0]
        code = daily["weathercode"][0]
    except Exception:
        return None
    weather_map = {
        0: "Clear sky", 1: "Mainly clear", 2: "Partly cloudy", 3: "Overcast",
        45: "Foggy", 48: "Rime fog", 51: "Light drizzle", 53: "Moderate drizzle", 55: "Dense drizzle",
        61: "Slight rain", 63: "Moderate rain", 65: "Heavy rain",
        71: "Slight snow", 73: "Moderate snow", 75: "Heavy snow",
        80: "Rain showers", 81: "Rain showers", 82: "Violent rain showers",
        95: "Thunderstorm", 96: "Thunder + hail", 99: "Thunder + heavy hail",
    }
    desc = weather_map.get(code, "Mixed conditions")
    tip = "Umbrella recommended." if pprec and pprec >= 40 else "Low chance of rain."
    return f"{desc}. High {tmax:.1f}°C / Low {tmin:.1f}°C. Precip. prob {pprec}%. {tip}"

def dress_recommendation(tmax: float, tmin: float, pprec_max: int) -> str:
    if tmax >= 30:
        rec = "Light breathable clothing, hat, sunscreen; hydrate."
    elif 22 <= tmax < 30:
        rec = "T-shirt/light layers; comfortable walking shoes."
    elif 14 <= tmax < 22:
        rec = "Light jacket/cardigan; long pants, comfy shoes."
    elif 8 <= tmax < 14:
        rec = "Warm layers + light coat; closed shoes."
    else:
        rec = "Warm coat, scarf, gloves."
    if pprec_max and pprec_max >= 40:
        rec += " Carry a compact umbrella or waterproof layer."
    return rec

# -----------------------------
# Places (OpenTripMap optional)
# -----------------------------
def get_places_opentripmap(lat: float, lon: float, radius_m: int = 5000, limit: int = 16) -> List[Dict]:
    api_key = os.getenv("OPENTRIPMAP_API_KEY")
    if not api_key:
        return []
    params = {
        "apikey": api_key,
        "radius": clamp(radius_m, 1000, 10000),
        "lon": lon,
        "lat": lat,
        "kinds": "interesting_places,cultural,museums,architecture,gardens_and_parks,view_points,other",
        "limit": clamp(limit, 5, 40),
        "rate": 2,
        "format": "json",
    }
    r = _get("https://api.opentripmap.com/0.1/en/places/radius", params)
    if not r:
        return []
    out = []
    for it in r.json():
        out.append({
            "name": it.get("name") or "Unknown",
            "kind": it.get("kinds", ""),
            "url": f"https://opentripmap.com/en/card/{it.get('xid')}" if it.get("xid") else "",
            "lat": it.get("point", {}).get("lat"),
            "lon": it.get("point", {}).get("lon"),
        })
    return out

# -----------------------------
# Restaurants (OSM Overpass)
# -----------------------------
OVERPASS_URL = "https://overpass-api.de/api/interpreter"
OSM_AMENITIES = ["restaurant", "cafe", "fast_food", "food_court"]

def _diet_match(tags: Dict, diet: str) -> bool:
    t = {k.lower(): (v.lower() if isinstance(v, str) else v) for k,v in (tags or {}).items()}
    cuisine = (t.get("cuisine") or "")
    if diet == "vegan":
        if t.get("diet:vegan") in ("yes","only","exclusive") or "vegan" in cuisine:
            return True
        return False
    if diet == "vegetarian":
        if t.get("diet:vegetarian") in ("yes","only","exclusive") or "vegetarian" in cuisine:
            return True
        # heuristics: many indian places are veggie-friendly
        if any(k in cuisine for k in ["indian","south_indian","punjabi","rajasthani","gujarati"]):
            return True
        return False
    return True

def _wanted_cuisines_filter(cuisine_tag: str, wanted: List[str]) -> bool:
    if not wanted:  # no preference
        return True
    tokens = re.split(r"[;,\s/|]+", (cuisine_tag or "").lower())
    tokens = [t for t in tokens if t]
    # loose containment (exact or substring like 'middle_eastern' in 'lebanese;arab')
    for w in wanted:
        w = w.lower().strip()
        if not w: continue
        if w in tokens: 
            return True
        if any(w in t or t in w for t in tokens):
            return True
    return False

def overpass_restaurants(lat: float, lon: float, radius_m: int = 4000, limit: int = 80,
                         diet: str = "non-vegetarian", wanted_cuisines: List[str] = None) -> List[Dict]:
    radius_m = clamp(radius_m, 800, 10000)
    body = "[out:json][timeout:30];(\n"
    for a in OSM_AMENITIES:
        body += f'  node["amenity"="{a}"](around:{radius_m},{lat},{lon});\n'
        body += f'  way["amenity"="{a}"](around:{radius_m},{lat},{lon});\n'
        body += f'  relation["amenity"="{a}"](around:{radius_m},{lat},{lon});\n'
    body += ");out tags center {};".format(limit)
    r = requests.post(OVERPASS_URL, data={"data": body}, timeout=45)
    if r.status_code != 200:
        return []
    results = []
    for el in r.json().get("elements", []):
        tags = el.get("tags", {}) or {}
        if not _diet_match(tags, diet):
            continue
        if not _wanted_cuisines_filter(tags.get("cuisine",""), wanted_cuisines or []):
            continue
        name = tags.get("name") or tags.get("brand") or "Unnamed"
        cuisine = tags.get("cuisine","")
        website = tags.get("website") or tags.get("contact:website") or ""
        results.append({
            "name": name,
            "type": tags.get("amenity"),
            "cuisine": cuisine,
            "lat": el.get("lat") or el.get("center",{}).get("lat"),
            "lon": el.get("lon") or el.get("center",{}).get("lon"),
            "diet_tags": {k:v for k,v in tags.items() if k.startswith("diet:")},
            "website": website
        })
    # dedupe by (name,cuisine)
    seen, uniq = set(), []
    for rinfo in results:
        key = (rinfo["name"].lower(), (rinfo.get("cuisine") or "").lower())
        if key in seen: 
            continue
        seen.add(key)
        uniq.append(rinfo)
    return uniq[:limit]

# -----------------------------
# Cuisine → dish ideas + rough cost model
# -----------------------------
DISH_KB = {
    "indian": {
        "vegan": ["Masala dosa","Idli sambar","Chana masala","Aloo gobi","Veg biryani (no ghee)"],
        "vegetarian": ["Paneer tikka","Palak paneer","Dal makhani","Veg thali","Paneer butter masala"],
        "non-vegetarian": ["Chicken biryani","Butter chicken","Mutton rogan josh","Tandoori chicken","Prawn curry"],
    },
    "italian": {
        "vegan": ["Arrabbiata","Puttanesca (no anchovies)","Funghi pizza (no cheese)","Minestrone","Grilled veggies & polenta"],
        "vegetarian": ["Margherita pizza","Pesto pasta","Gnocchi al gorgonzola","Parmigiana di melanzane","Four cheese pizza"],
        "non-vegetarian": ["Carbonara","Amatriciana","Bolognese","Prosciutto pizza","Seafood risotto"],
    },
    "chinese": {
        "vegan": ["Mapo tofu (vegan)","Veg chow mein","Garlic eggplant","Stir-fried greens","Tofu hotpot"],
        "vegetarian": ["Egg fried rice","Veg dumplings","Kung pao veggies","Ma lai tofu","Schezwan noodles"],
        "non-vegetarian": ["Kung pao chicken","Beef with broccoli","Sweet & sour pork","Dan dan noodles (pork)","Three cup chicken"],
    },
    "thai": {
        "vegan": ["Pad see ew (tofu, no egg)","Green curry (tofu)","Som tam","Tom yum (veg stock)","Veg fried rice"],
        "vegetarian": ["Pad thai (no fish sauce)","Massaman curry (veg)","Red curry (tofu)","Veg tom kha","Pineapple fried rice"],
        "non-vegetarian": ["Pad kra pao","Green curry (chicken)","Tom yum goong","Panang curry (beef)","Larb gai"],
    },
    "mediterranean": {
        "vegan": ["Falafel wrap","Hummus with pita","Tabbouleh","Mujadara","Stuffed vine leaves"],
        "vegetarian": ["Halloumi wrap","Fattoush","Shakshuka","Cheese manakish","Spanakopita"],
        "non-vegetarian": ["Chicken shawarma","Lamb kofta","Mixed grill","Gyro plate","Seafood mezze"],
    },
    "japanese": {
        "vegan": ["Kappa maki","Inari sushi","Veg tempura","Agedashi tofu (veg dashi)","Veg udon"],
        "vegetarian": ["Tamago sushi","Veg ramen (egg)","Okonomiyaki (veg)","Yasai donburi","Curry rice (veg)"],
        "non-vegetarian": ["Salmon sashimi","Tonkotsu ramen","Chicken katsu","Unagi don","Tempura set"],
    }
}

# normalize cuisine keywords → our KB keys
CUISINE_MAP = {
    "indian":"indian","south_indian":"indian","punjabi":"indian","rajasthani":"indian","gujarati":"indian",
    "italian":"italian","pizza":"italian","pasta":"italian",
    "chinese":"chinese","noodle":"chinese","sichuan":"chinese",
    "thai":"thai",
    "middle_eastern":"mediterranean","lebanese":"mediterranean","arab":"mediterranean","turkish":"mediterranean","mediterranean":"mediterranean","greek":"mediterranean",
    "japanese":"japanese","sushi":"japanese","ramen":"japanese",
}

def cuisine_bucket(cuisine_tag: str) -> Optional[str]:
    tokens = re.split(r"[;,\s/|]+", (cuisine_tag or "").lower())
    for t in tokens:
        t = t.strip()
        if not t: continue
        if t in CUISINE_MAP:
            return CUISINE_MAP[t]
    return None

# Rough USD per-person by cuisine tier (very broad)
COST_USD = {
    "indian": (8, 18),
    "italian": (12, 25),
    "chinese": (10, 20),
    "thai": (10, 22),
    "mediterranean": (10, 22),
    "japanese": (14, 30),
    "_default": (9, 22),
}

def estimate_cost_usd(cuisine_bucket_key: Optional[str], people: int) -> Tuple[int, int]:
    lo, hi = COST_USD.get(cuisine_bucket_key or "_default", COST_USD["_default"])
    return lo * people, hi * people

def pick_dishes_for_preferences(diet: str, wanted_cuisines: List[str], restaurants: List[Dict], need: int = 5) -> List[str]:
    # derive cuisine buckets from nearby restaurants, filtered by user preference if provided
    buckets = []
    for r in restaurants:
        b = cuisine_bucket(r.get("cuisine",""))
        if not b: continue
        if wanted_cuisines and b not in wanted_cuisines: 
            continue
        if b not in buckets:
            buckets.append(b)
    # if user gave cuisines explicitly but none were detected nearby, still honor their list
    if not buckets and wanted_cuisines:
        buckets = wanted_cuisines[:]

    dishes: List[str] = []
    for b in buckets:
        for d in DISH_KB.get(b, {}).get(diet, []):
            if d not in dishes:
                dishes.append(d)
            if len(dishes) >= need:
                return dishes
    # fallback global set by diet
    fallback = {
        "vegan": ["Chickpea curry","Tofu stir-fry","Vegan tacos","Lentil soup","Veg sushi rolls"],
        "vegetarian": ["Paneer tikka","Margherita pizza","Veg pad thai","Halloumi wrap","Mushroom risotto"],
        "non-vegetarian": ["Grilled chicken","Beef stir-fry","Salmon teriyaki","Chicken biryani","Lamb kebab"],
    }
    return dishes or fallback[diet]

# -----------------------------
# Scheduling logic (weather-aware)
# -----------------------------
def build_day_slots(hourly: dict) -> List[Tuple[str, int, float]]:
    """
    Return list of (HH:MM, precip_prob%, tempC) for today daylight-ish hours, ranked by dryness & comfort.
    """
    times = hourly.get("time", [])
    precs = hourly.get("precipitation_probability", [])
    temps = hourly.get("temperature_2m", [])
    if not times or not precs or not temps:
        return []
    slots = []
    today = times[0][:10]
    for t, p, temp in zip(times, precs, temps):
        if not t.startswith(today):
            continue
        # prefer 08:00–21:00 local
        hour = int(t[11:13])
        if 8 <= hour <= 21:
            slots.append((t[11:16], int(p or 0), float(temp)))
    # sort by precip ascending, then by |temp-22| (comfort)
    slots.sort(key=lambda x: (x[1], abs(x[2]-22.0)))
    return slots

def dress_from_daily(daily: dict) -> str:
    try:
        tmax = daily["temperature_2m_max"][0]
        tmin = daily["temperature_2m_min"][0]
        pprec = daily["precipitation_probability_max"][0]
    except Exception:
        return "Comfortable layers and walking shoes."
    return dress_recommendation(tmax, tmin, pprec)

# -----------------------------
# Output formatting
# -----------------------------
def print_report(city_name: str,
                 weather_summary: Optional[str],
                 dress_tip: str,
                 places: List[Dict],
                 restaurants: List[Dict],
                 dishes: List[str],
                 hourly: dict,
                 people: int,
                 wanted_buckets: List[str]):

    print(f"Name of the city: {city_name}\n")

    # Schedule
    print("Suggested day plan (weather-aware):")
    if not hourly:
        print("  - (Hourly forecast unavailable) Explore late morning / early evening for comfortable temps.\n")
    else:
        best_slots = build_day_slots(hourly)[:10]  # top 10 hour slots
        if not best_slots:
            print("  - Explore late morning / early evening for comfortable temps.\n")
        else:
            # Map top slots to first 8 places
            picks = places[:8] if places else []
            for i, (hhmm, precip, temp) in enumerate(best_slots[:len(picks)]):
                pname = picks[i]["name"] if i < len(picks) else f"Free time"
                print(f"  - {hhmm} → {pname}  (Rain: {precip}%, ~{temp:.0f}°C)")
            print()

    # Weather + Dress
    if weather_summary:
        print(f"Weather today: {weather_summary}")
    print(f"Dress code tip: {dress_tip}\n")

    # Places
    if places:
        print("Top places to visit (8+):")
        for p in places[: max(8, len(places))]:
            name = p["name"]
            extra = ""
            if p.get("url"):
                extra = f" — {p['url']}"
            print(f"  • {name}{extra}")
        print()
    else:
        print("Top places to visit: (Enable OPENTRIPMAP_API_KEY for rich POIs)\n")

    # Restaurants
    if restaurants:
        want = f" (filtered by cuisines: {', '.join(wanted_buckets)})" if wanted_buckets else ""
        print(f"Restaurants to consider (8–10){want}:")
        count = 0
        for r in restaurants:
            bucket = cuisine_bucket(r.get("cuisine",""))
            cost_lo, cost_hi = estimate_cost_usd(bucket, people)
            cuisines = r.get("cuisine") or "unspecified"
            print(f"  • {r['name']} — cuisine: {cuisines} — est. cost for {people}: ${cost_lo}–${cost_hi} — {r.get('website','')}")
            count += 1
            if count >= 10:
                break
        print()
    else:
        print("Restaurants: none found (Overpass may be rate-limiting—try again in ~1 min or widen cuisines).\n")

    # Dishes
    print("Dish suggestions (based on your preference & nearby cuisines):")
    for d in dishes[: max(5, len(dishes))]:
        print(f"  • {d}")

# -----------------------------
# Main
# -----------------------------
def main():
    parser = argparse.ArgumentParser(description="Weather-aware itinerary + restaurants + dishes + cost")
    parser.add_argument("--city", required=True)
    parser.add_argument("--meal", choices=["lunch","dinner"], required=True)
    parser.add_argument("--diet", choices=["vegan","vegetarian","non-vegetarian"], required=True)
    parser.add_argument("--people", type=int, default=2, help="Number of diners for cost estimate")
    parser.add_argument("--cuisines", type=str, default="", help="Comma-separated cuisines to prefer (e.g., 'indian,thai,mediterranean')")
    args = parser.parse_args()

    gc = geocode_city(args.city)
    if not gc:
        print(f"Could not find city “{args.city}”.", file=sys.stderr)
        sys.exit(1)
    lat, lon, canonical_name, _ = gc

    weather = get_weather(lat, lon) or {}
    daily = weather.get("daily", {}) or {}
    hourly = weather.get("hourly", {}) or {}

    weather_summary = summarize_weather(daily) if daily else None
    dress_tip = dress_from_daily(daily)

    # Places
    places = get_places_opentripmap(lat, lon, radius_m=5000, limit=16)

    # Restaurants
    wanted_raw = [w.strip().lower() for w in (args.cuisines or "").split(",") if w.strip()]
    # convert user's cuisine words (e.g., "mediterranian") to normalized buckets (best effort)
    normalize_map = {
        "mediteranian":"mediterranean","mediterannean":"mediterranean","mediteranean":"mediterranean",
        "mediterranian":"mediterranean",
    }
    wanted_raw = [normalize_map.get(w, w) for w in wanted_raw]
    wanted_buckets = []
    for w in wanted_raw:
        # map direct key or reverse-lookup in CUISINE_MAP
        if w in set(CUISINE_MAP.values()) or w in DISH_KB.keys():
            wanted_buckets.append(w)
        else:
            # try forward map
            wanted_buckets.append(CUISINE_MAP.get(w, w))
    restaurants = overpass_restaurants(
        lat=lat, lon=lon, radius_m=4500, limit=80, diet=args.diet, wanted_cuisines=wanted_buckets
    )

    # If too few restaurants, widen: drop cuisine filter
    if len(restaurants) < 8:
        restaurants = overpass_restaurants(lat=lat, lon=lon, radius_m=6000, limit=120, diet=args.diet, wanted_cuisines=[])

    # Dishes
    dishes = pick_dishes_for_preferences(args.diet, wanted_buckets, restaurants, need=5)

    # Print nicely
    print_report(
        city_name=canonical_name,
        weather_summary=weather_summary,
        dress_tip=dress_tip,
        places=places[: max(8, len(places))] if places else [],
        restaurants=restaurants,
        dishes=dishes,
        hourly=hourly,
        people=args.people,
        wanted_buckets=wanted_buckets,
    )

if __name__ == "__main__":
    main()

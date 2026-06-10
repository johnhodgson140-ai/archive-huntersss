import os
import json
import time
import logging
import re
import requests

from flask import Flask, render_template, request, redirect, url_for, flash
import anthropic

# ─── Load local .env file if present ───

def load_env_file(path=".env"):
    if not os.path.isfile(path):
        return
    with open(path, "r", encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if not key:
                continue
            if value and not value.startswith("paste_"):
                os.environ[key] = value


load_env_file()

# ─── Config ───
BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
SUPABASE_URL = os.environ.get("SUPABASE_URL", "").strip().rstrip("/")
SUPABASE_KEY = os.environ.get("SUPABASE_KEY", "").strip()
CLAUDE_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "").strip()

if not CLAUDE_API_KEY:
    raise SystemExit("Missing ANTHROPIC_API_KEY in environment or .env")

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("ArchiveHunterWeb")

claude_client = anthropic.Anthropic(api_key=CLAUDE_API_KEY)

USE_REMOTE_DB = bool(SUPABASE_URL and SUPABASE_KEY)
DB_STORE_FILE = os.path.join(os.path.dirname(__file__), "db_store.json")
LOCAL_DB_TABLES = ["users", "profiles", "hunts", "watched"]
WEB_USER_ID = "web-user"

# ─── Database helpers ───

def load_local_db():
    if not os.path.isfile(DB_STORE_FILE):
        return {table: [] for table in LOCAL_DB_TABLES}
    try:
        with open(DB_STORE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        log.error(f"Load local DB failed: {e}")
        return {table: [] for table in LOCAL_DB_TABLES}


def save_local_db(store):
    try:
        with open(DB_STORE_FILE, "w", encoding="utf-8") as f:
            json.dump(store, f, ensure_ascii=False, indent=2)
    except Exception as e:
        log.error(f"Save local DB failed: {e}")


def _normalize_query_value(value):
    if isinstance(value, str) and value.startswith("eq."):
        return value[3:]
    return value


def _matches_row(row, column, value):
    if column not in row:
        return False
    row_value = row.get(column)
    if isinstance(row_value, bool):
        return str(row_value).lower() == str(value).lower()
    return str(row_value).lower() == str(value).lower()


def local_get(table, params=None):
    store = load_local_db()
    rows = [dict(r) for r in store.get(table, [])]
    if not params:
        return rows
    for key, value in (params or {}).items():
        value = _normalize_query_value(value)
        if key == "order":
            if value.endswith(".asc"):
                rows.sort(key=lambda r: r.get(value.split(".")[0], ""))
            elif value.endswith(".desc"):
                rows.sort(key=lambda r: r.get(value.split(".")[0], ""), reverse=True)
            continue
        rows = [row for row in rows if _matches_row(row, key, value)]
    return rows


def local_insert(table, data):
    store = load_local_db()
    rows = store.get(table, [])
    ids = [r.get("id") for r in rows if isinstance(r.get("id"), int)]
    next_id = max(ids, default=0) + 1
    row = {**data, "id": next_id}
    rows.append(row)
    store[table] = rows
    save_local_db(store)
    return [row]


def local_update(table, data, match_col, match_val):
    store = load_local_db()
    rows = store.get(table, [])
    updated = []
    for row in rows:
        if _matches_row(row, match_col, _normalize_query_value(match_val)):
            row.update(data)
            updated.append(row)
    store[table] = rows
    save_local_db(store)
    return updated


def supa_get(table, params=None):
    if not USE_REMOTE_DB:
        return local_get(table, params)
    try:
        url = f"{SUPABASE_URL}/rest/v1/{table}"
        r = requests.get(url, headers={"apikey": SUPABASE_KEY, "Authorization": f"Bearer {SUPABASE_KEY}", "Content-Type": "application/json"}, params=params or {}, timeout=10)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        log.warning(f"Remote DB GET failed ({table}), falling back locally: {e}")
        return local_get(table, params)


def supa_insert(table, data):
    if not USE_REMOTE_DB:
        return local_insert(table, data)
    try:
        url = f"{SUPABASE_URL}/rest/v1/{table}"
        r = requests.post(url, headers={"apikey": SUPABASE_KEY, "Authorization": f"Bearer {SUPABASE_KEY}", "Content-Type": "application/json"}, json=data, timeout=10)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        log.warning(f"Remote DB INSERT failed ({table}), falling back locally: {e}")
        return local_insert(table, data)


def supa_update(table, data, match_col, match_val):
    if not USE_REMOTE_DB:
        return local_update(table, data, match_col, match_val)
    try:
        url = f"{SUPABASE_URL}/rest/v1/{table}?{match_col}=eq.{match_val}"
        r = requests.patch(url, headers={"apikey": SUPABASE_KEY, "Authorization": f"Bearer {SUPABASE_KEY}", "Content-Type": "application/json", "Prefer": "return=representation"}, json=data, timeout=10)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        log.warning(f"Remote DB UPDATE failed ({table}), falling back locally: {e}")
        return local_update(table, data, match_col, match_val)

# ─── Memory helpers ───

def load_memory_store():
    if not os.path.isfile(DB_STORE_FILE):
        return {}
    try:
        with open(DB_STORE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        log.error(f"Load memory store failed: {e}")
        return {}


def save_memory_store(store):
    try:
        with open(DB_STORE_FILE, "w", encoding="utf-8") as f:
            json.dump(store, f, ensure_ascii=False, indent=2)
    except Exception as e:
        log.error(f"Save memory store failed: {e}")


def get_user_memory(tid):
    store = load_memory_store()
    return store.get(str(tid), [])


def add_user_memory(tid, note):
    if not note or not note.strip():
        return []
    store = load_memory_store()
    user_notes = store.get(str(tid), [])
    user_notes.append({
        "text": note.strip(),
        "created_at": str(time.time())
    })
    store[str(tid)] = user_notes[-50:]
    save_memory_store(store)
    return user_notes


def build_memory_context(tid):
    notes = get_user_memory(tid)
    if not notes:
        return ""
    recent = notes[-6:]
    lines = [f"{i+1}. {item['text']}" for i, item in enumerate(recent)]
    return "User memory and training notes:\n" + "\n".join(lines) + "\n\n"


def build_training_context(tid):
    focus_text = (
        "Archive training focus: Hedi Slimane era Dior Homme tailoring, skinny denim, and leather pieces; "
        "Yves Saint Laurent / Saint Laurent archive boots, jackets, and runway pieces; "
        "YSL Tribute boots, Saint Laurent Paris, and rare YSL collector styles; "
        "Dior Homme Slimane era jackets, tees, and runway archive rare listings; "
        "Japanese auction sources, Mercari JP, Xianyu, Yahoo Auctions, and Grailed steals; "
        "Rare archive pieces from designers like Ann Demeulemeester, Rick Owens, Undercover, and Margiela.\n\n"
    )
    return focus_text + build_memory_context(tid)

# ─── AI helpers ───

def ask_claude(prompt, system=""):
    try:
        msg = claude_client.messages.create(
            model="claude-3.5",
            max_tokens=1000,
            system=system or "You are Archive Hunter website, an expert in archive fashion and auction intelligence.",
            messages=[{"role": "user", "content": prompt}]
        )
        return msg.content[0].text
    except Exception as e:
        log.error(f"Claude error: {e}")
        return "AI unavailable — check your ANTHROPIC_API_KEY and credits."


def parse_size(text):
    text = text.upper()
    patterns = [
        (r'UK\s*([0-9]{1,2}(?:\.[0-9]+)?)', "UK{}"),
        (r'US\s*([0-9]{1,2}(?:\.[0-9]+)?)', "US{}"),
        (r'EU\s*([0-9]{2}(?:\.[0-9]+)?)', "EU{}"),
        (r'JP\s*([0-9]{1,2}(?:\.[0-9]+)?)', "JP{}"),
        (r'IT\s*([0-9]{2}(?:\.[0-9]+)?)', "IT{}"),
        (r'FR\s*([0-9]{2}(?:\.[0-9]+)?)', "FR{}"),
        (r'W\s*([0-9]{2})\b', "W{}"),
    ]
    for regex, fmt in patterns:
        match = re.search(regex, text)
        if match:
            size = match.group(1).rstrip('.0')
            return fmt.format(size)
    generic = re.search(r'SIZE\s*([0-9]{1,2}(?:\.[0-9]+)?)', text)
    if generic:
        size = generic.group(1).rstrip('.0')
        if any(k in text for k in ['UK', 'US', 'EU', 'JP', 'IT', 'FR']):
            pass
        elif any(word in text for word in ['BOOT', 'BOOTS', 'SHOE', 'SNEAKER', 'CHELSEA', 'ANKLE']):
            return f"EU{size}"
        return size
    for s in ["XXXL", "XXL", "XL", "XS", "S", "M", "L"]:
        if s in text:
            return s
    return ""

# ─── User helpers ───

def get_user(tid):
    rows = supa_get("users", {"telegram_id": f"eq.{tid}"})
    if rows:
        return rows[0]
    result = supa_insert("users", {"telegram_id": tid, "settings": json.dumps({"currency": "GBP", "steal_threshold": 30})})
    return result[0] if result else {"telegram_id": tid}


def get_profiles(tid):
    return supa_get("profiles", {"telegram_id": f"eq.{tid}", "order": "created_at.asc"})


def get_active_profile(tid):
    user = get_user(tid)
    if user.get("active_profile"):
        rows = supa_get("profiles", {"id": f"eq.{user['active_profile']}"})
        if rows:
            return rows[0]
    profiles = get_profiles(tid)
    return profiles[0] if profiles else None


def get_hunts(tid):
    return supa_get("hunts", {"telegram_id": f"eq.{tid}", "active": "eq.true"})


def save_hunt(tid, data):
    hunt = {
        "telegram_id": tid,
        "name": data.get("name", "Unnamed hunt"),
        "designer": data.get("designer", ""),
        "piece": data.get("piece", ""),
        "max_price": data.get("max_price", 0),
        "currency": data.get("currency", "GBP"),
        "sizes": json.dumps(data.get("sizes", [])),
        "season": data.get("season", ""),
        "active": True,
    }
    return supa_insert("hunts", hunt)

# ─── Web app ───

app = Flask(__name__, template_folder="templates", static_folder="static")
app.secret_key = os.environ.get("FLASK_SECRET_KEY", "archive-hunter-web-secret")


@app.route("/", methods=["GET"])
def index():
    memories = get_user_memory(WEB_USER_ID)
    hunts = get_hunts(WEB_USER_ID)
    profiles = get_profiles(WEB_USER_ID)
    active_profile = get_active_profile(WEB_USER_ID)
    return render_template("index.html", memories=memories, hunts=hunts, profiles=profiles, active_profile=active_profile, result=None)


@app.route("/search", methods=["POST"])
def search():
    query = request.form.get("query", "").strip()
    if not query:
        flash("Enter a search query first.", "error")
        return redirect(url_for("index"))

    active_profile = get_active_profile(WEB_USER_ID)
    size = parse_size(query)
    profile_info = ""
    if active_profile:
        meas = json.loads(active_profile.get("measurements", "{}"))
        profile_info = f"Profile: {active_profile['name']}, {active_profile.get('height', '?')}cm, {active_profile.get('build', '?')}. Measurements: chest={meas.get('chest','?')}cm, waist={meas.get('waist','?')}cm, inseam={meas.get('inseam','?')}cm"

    analysis = ask_claude(
        f"{build_training_context(WEB_USER_ID)}Archive fashion search: '{query}'\n{profile_info}\n\n"
        f"Include auction sources like Yahoo Auctions, eBay auctions, Mercari JP, Xianyu, and Japanese auction marketplaces. "
        f"Give me: 1) Fair market value range in GBP 2) Best platforms or auctions to find this 3) What sizes to look for 4) Red flags to avoid 5) Best rep option if applicable. Be specific and practical.",
        "You are an archive fashion expert. Give concise, actionable intel."
    )

    memories = get_user_memory(WEB_USER_ID)
    hunts = get_hunts(WEB_USER_ID)
    profiles = get_profiles(WEB_USER_ID)
    active_profile = get_active_profile(WEB_USER_ID)
    return render_template("index.html", memories=memories, hunts=hunts, profiles=profiles, active_profile=active_profile, result=analysis, query=query, size=size)


@app.route("/remember", methods=["POST"])
def remember():
    note = request.form.get("memory_note", "").strip()
    if not note:
        flash("Enter a memory note to save.", "error")
        return redirect(url_for("index"))
    add_user_memory(WEB_USER_ID, note)
    flash("Memory saved. The site will use it in future searches.", "success")
    return redirect(url_for("index"))


@app.route("/hunt", methods=["POST"])
def hunt():
    designer = request.form.get("design" , "").strip()
    piece = request.form.get("piece", "").strip()
    max_price = request.form.get("max_price", "0").strip()
    sizes = request.form.get("sizes", "").strip()
    season = request.form.get("season", "").strip()

    if not designer and not piece:
        flash("Enter a designer or piece name for the hunt.", "error")
        return redirect(url_for("index"))

    try:
        max_price_val = int(re.sub(r"[^\d]", "", max_price) or "0")
    except ValueError:
        max_price_val = 0

    hunt_data = {
        "designer": designer,
        "piece": piece,
        "max_price": max_price_val,
        "currency": "GBP",
        "sizes": [s.strip() for s in sizes.split(",") if s.strip()],
        "season": season,
        "name": f"{designer} - {piece}".strip(" -"),
    }
    save_hunt(WEB_USER_ID, hunt_data)
    flash("Hunt created. The site will scan your archive targets.", "success")
    return redirect(url_for("index"))


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)

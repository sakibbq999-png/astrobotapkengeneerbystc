import os
import re
import io
import hmac
import time
import shutil
import hashlib
import sqlite3
import threading
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from functools import wraps
from urllib.parse import urlsplit

import psutil
import requests
from flask import (
    Flask, render_template, request, redirect, url_for,
    session, flash, send_file, jsonify
)
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename

# ==================== CONFIGURATION ====================
PLATFORM_NAME = os.getenv("PLATFORM_NAME", "ASTRO BOT HOST AND APK ENGINEER")
PLATFORM_SUBTITLE = os.getenv("PLATFORM_SUBTITLE", "BY STC")
BRAND_NAME = os.getenv("BRAND_NAME", "STC COMMUNITY")
POWERED_BY = os.getenv("POWERED_BY", "POWERED BY STC COMMUNITY")
OWNER_LINK = os.getenv("OWNER_LINK", "https://t.me/ownerstcsakib")
CHANNEL_LINK = os.getenv("CHANNEL_LINK", "https://t.me/stccommunitymain")

APK_API_URL = os.getenv("APK_API_URL", "https://api.apkcreatorx.cv/api/v1/build").strip()

# Binance Pay / Spot Auto-Verification (Configure in Render Environment Variables)
BINANCE_PAY_ID = os.getenv("BINANCE_PAY_ID", "").strip()
BINANCE_API_KEY = os.getenv("BINANCE_API_KEY", "").strip()
BINANCE_API_SECRET = os.getenv("BINANCE_API_SECRET", "").strip()
BINANCE_BASE_URL = "https://api.binance.com"

# Admin Account (Configure in Render Environment Variables)
ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "admin").strip()
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "admin123").strip()

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
DATA_DIR = os.getenv("DATA_DIR", os.path.join(BASE_DIR, "data"))
UPLOAD_BOTS_DIR = os.path.join(DATA_DIR, "upload_bots")
DB_PATH = os.getenv("DB_PATH", os.path.join(DATA_DIR, "astro_stc.db"))

os.makedirs(DATA_DIR, exist_ok=True)
os.makedirs(UPLOAD_BOTS_DIR, exist_ok=True)

app = Flask(__name__)
app.secret_key = os.getenv("SECRET_KEY") or "astro-stc-community-secret-key-2026"
app.config["MAX_CONTENT_LENGTH"] = 20 * 1024 * 1024  # 20 MB max upload

bot_processes = {}
PROCESS_LOCK = threading.Lock()
DB_LOCK = threading.Lock()

PACKAGE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+$")
ALLOWED_APK_EXTENSIONS = {".html", ".htm", ".zip", ".php"}
ALLOWED_ICON_EXTENSIONS = {".png", ".jpg", ".jpeg"}


# ==================== DATABASE ====================
def get_db():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with DB_LOCK:
        with get_db() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT UNIQUE NOT NULL,
                    email TEXT UNIQUE,
                    password_hash TEXT NOT NULL,
                    is_admin INTEGER DEFAULT 0,
                    is_banned INTEGER DEFAULT 0,
                    plan_name TEXT,
                    expires_at TEXT,
                    apk_builds_left INTEGER DEFAULT 0,
                    bot_file_limit INTEGER DEFAULT 0,
                    created_at TEXT
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS plans (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT UNIQUE NOT NULL,
                    price_usdt REAL NOT NULL,
                    duration_days INTEGER NOT NULL,
                    apk_build_limit INTEGER NOT NULL,
                    bot_file_limit INTEGER NOT NULL,
                    description TEXT DEFAULT ''
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS transactions (
                    tx_id TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    plan_id INTEGER,
                    plan_name TEXT,
                    amount REAL,
                    currency TEXT,
                    verified_at TEXT
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS bot_files (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    file_name TEXT NOT NULL,
                    file_type TEXT NOT NULL,
                    uploaded_at TEXT,
                    UNIQUE(user_id, file_name)
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT
                )
            """)

            if conn.execute("SELECT COUNT(*) FROM plans").fetchone()[0] == 0:
                conn.executemany(
                    """INSERT INTO plans (name, price_usdt, duration_days, apk_build_limit, bot_file_limit, description)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    [
                        ("Starter", 5.0, 30, 10, 2, "10 APK Builds • 2 Hosted Bots • 30 Days"),
                        ("Pro", 12.0, 30, 40, 8, "40 APK Builds • 8 Hosted Bots • 30 Days"),
                        ("Unlimited", 25.0, 30, 9999, 25, "Unlimited APK Builds • 25 Hosted Bots • 30 Days"),
                    ],
                )

            conn.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('free_mode', '0')")

            admin_exists = conn.execute(
                "SELECT id FROM users WHERE username = ?", (ADMIN_USERNAME,)
            ).fetchone()
            if not admin_exists:
                now = datetime.now(timezone.utc).isoformat()
                conn.execute(
                    """INSERT INTO users (username, email, password_hash, is_admin, plan_name, expires_at, apk_builds_left, bot_file_limit, created_at)
                       VALUES (?, ?, ?, 1, 'Owner Unlimited', ?, 99999, 999, ?)""",
                    (
                        ADMIN_USERNAME,
                        f"{ADMIN_USERNAME}@stccommunity.local",
                        generate_password_hash(ADMIN_PASSWORD),
                        (datetime.now(timezone.utc) + timedelta(days=3650)).isoformat(),
                        now,
                    ),
                )
            conn.commit()


try:
    init_db()
except Exception as _db_err:
    app.logger.exception("init_db failed: %s", _db_err)


# ==================== HELPERS ====================
def get_setting(key, default="0"):
    with get_db() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default


def set_setting(key, value):
    with DB_LOCK:
        with get_db() as conn:
            conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )
            conn.commit()


def get_current_user():
    uid = session.get("user_id")
    if not uid:
        return None
    try:
        with get_db() as conn:
            return conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
    except Exception:
        return None


def has_active_plan(user):
    if not user:
        return False, "Please login first."
    if user["is_admin"]:
        return True, "Admin / Owner Unlimited"
    if user["is_banned"]:
        return False, "Your account is banned."
    if get_setting("free_mode", "0") == "1":
        return True, "Free Mode Active"
    if not user["expires_at"]:
        return False, "No active plan. Please buy a plan."
    try:
        exp = datetime.fromisoformat(user["expires_at"])
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
    except ValueError:
        return False, "Invalid plan expiry."
    if datetime.now(timezone.utc) > exp:
        return False, "Your plan has expired. Please renew."
    return True, f"Active: {user['plan_name']} (until {exp.strftime('%Y-%m-%d')})"


def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        user = get_current_user()
        if not user:
            flash("Please login to access this page.", "warning")
            return redirect(url_for("login"))
        if user["is_banned"] and not user["is_admin"]:
            session.clear()
            flash("Your account has been banned.", "danger")
            return redirect(url_for("login"))
        return f(*args, **kwargs)
    return decorated


def admin_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        user = get_current_user()
        if not user or not user["is_admin"]:
            flash("Admin access required.", "danger")
            return redirect(url_for("dashboard"))
        return f(*args, **kwargs)
    return decorated


def get_user_folder(user_id):
    folder = os.path.join(UPLOAD_BOTS_DIR, str(user_id))
    os.makedirs(folder, exist_ok=True)
    return folder


# ==================== BINANCE AUTO-VERIFICATION ====================
def sign_binance_query(query_string: str) -> str:
    return hmac.new(
        BINANCE_API_SECRET.encode("utf-8"),
        query_string.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def verify_binance_payment(tx_id: str, expected_amount: float):
    tx_id_clean = (tx_id or "").strip()
    if not tx_id_clean:
        return False, "Transaction ID cannot be empty.", 0.0, ""

    if not BINANCE_API_KEY or not BINANCE_API_SECRET:
        return False, "Binance API Key / Secret is not configured in Render Environment Variables.", 0.0, ""

    with get_db() as conn:
        used = conn.execute(
            "SELECT tx_id FROM transactions WHERE tx_id = ?", (tx_id_clean,)
        ).fetchone()
    if used:
        return False, "This Order ID / Transaction ID has already been used.", 0.0, ""

    headers = {"X-MBX-APIKEY": BINANCE_API_KEY}
    timestamp = int(time.time() * 1000)

    try:
        qs = f"timestamp={timestamp}&recvWindow=15000&limit=100"
        sig = sign_binance_query(qs)
        url = f"{BINANCE_BASE_URL}/sapi/v1/pay/transactions?{qs}&signature={sig}"
        resp = requests.get(url, headers=headers, timeout=15)
        if resp.status_code == 200:
            payload = resp.json()
            for item in payload.get("data", []) or []:
                order_id = str(item.get("orderId", "")).strip()
                txn_id = str(item.get("transactionId", "")).strip()
                if tx_id_clean in (order_id, txn_id):
                    amount = float(item.get("amount", 0) or 0)
                    currency = str(item.get("currency", "USDT")).upper()
                    if amount > 0 and amount + 0.01 >= expected_amount:
                        return True, "Binance Pay payment verified!", amount, currency
                    return (
                        False,
                        f"Found payment of {amount} {currency}, but required {expected_amount} USDT.",
                        amount,
                        currency,
                    )
    except Exception:
        pass

    try:
        qs = f"timestamp={timestamp}&recvWindow=15000&status=1&limit=100"
        sig = sign_binance_query(qs)
        url = f"{BINANCE_BASE_URL}/sapi/v1/capital/deposit/hisrec?{qs}&signature={sig}"
        resp = requests.get(url, headers=headers, timeout=15)
        if resp.status_code == 200:
            deposits = resp.json()
            if isinstance(deposits, list):
                for dep in deposits:
                    d_tx = str(dep.get("txId", "")).strip()
                    if tx_id_clean == d_tx:
                        amount = float(dep.get("amount", 0) or 0)
                        coin = str(dep.get("coin", "USDT")).upper()
                        if amount + 0.01 >= expected_amount:
                            return True, "Binance deposit verified!", amount, coin
                        return (
                            False,
                            f"Found deposit of {amount} {coin}, but required {expected_amount} USDT.",
                            amount,
                            coin,
                        )
    except Exception:
        pass

    return (
        False,
        f"Payment not found yet. Send exact amount to Binance ID {BINANCE_PAY_ID} and wait 30-60s before retrying.",
        0.0,
        "",
    )


def activate_user_plan(user_id, plan_name, duration_days, apk_builds, bot_limit):
    now = datetime.now(timezone.utc)
    with DB_LOCK:
        with get_db() as conn:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            base = now
            old_builds = 0
            if row and row["expires_at"]:
                try:
                    old_exp = datetime.fromisoformat(row["expires_at"])
                    if old_exp.tzinfo is None:
                        old_exp = old_exp.replace(tzinfo=timezone.utc)
                    if old_exp > now:
                        base = old_exp
                        old_builds = row["apk_builds_left"] or 0
                except ValueError:
                    pass
            new_exp = base + timedelta(days=duration_days)
            conn.execute(
                """UPDATE users
                   SET plan_name = ?, expires_at = ?, apk_builds_left = ?, bot_file_limit = ?
                   WHERE id = ?""",
                (plan_name, new_exp.isoformat(), old_builds + apk_builds, bot_limit, user_id),
            )
            conn.commit()
    return new_exp


# ==================== BOT PROCESS MANAGER ====================
def process_key(user_id, file_name):
    return f"{user_id}:{file_name}"


def is_bot_running(user_id, file_name):
    key = process_key(user_id, file_name)
    with PROCESS_LOCK:
        info = bot_processes.get(key)
        if not info:
            return False
        proc = info.get("process")
        if proc and proc.poll() is None:
            return True
        lf = info.get("log_file")
        if lf and not lf.closed:
            try:
                lf.close()
            except Exception:
                pass
        bot_processes.pop(key, None)
        return False


def stop_bot_process(user_id, file_name):
    key = process_key(user_id, file_name)
    with PROCESS_LOCK:
        info = bot_processes.pop(key, None)
    if not info:
        return False
    proc = info.get("process")
    lf = info.get("log_file")
    if proc:
        try:
            parent = psutil.Process(proc.pid)
            for child in parent.children(recursive=True):
                try:
                    child.terminate()
                except Exception:
                    pass
            parent.terminate()
        except Exception:
            try:
                proc.terminate()
            except Exception:
                pass
    if lf and not lf.closed:
        try:
            lf.close()
        except Exception:
            pass
    return True


def install_requirements_if_present(user_folder, log_file):
    req_path = os.path.join(user_folder, "requirements.txt")
    if os.path.exists(req_path):
        log_file.write("[ASTRO STC] Found requirements.txt — installing packages...\n")
        log_file.flush()
        subprocess.run(
            [sys.executable, "-m", "pip", "install", "--quiet", "-r", req_path],
            cwd=user_folder,
            stdout=log_file,
            stderr=log_file,
            timeout=180,
        )


def start_bot_process(user_id, file_name, file_type):
    if is_bot_running(user_id, file_name):
        return False, "Bot is already running."

    user_folder = get_user_folder(user_id)
    script_path = os.path.join(user_folder, file_name)
    if not os.path.exists(script_path):
        return False, "File not found on server."

    log_path = os.path.join(user_folder, f"{file_name}.log")
    try:
        log_file = open(log_path, "a", encoding="utf-8", errors="ignore")
        log_file.write(f"\n--- [ASTRO STC] Starting {file_name} at {datetime.now(timezone.utc).isoformat()} ---\n")
        log_file.flush()

        if file_type == "py":
            cmd = [sys.executable, script_path]
            install_requirements_if_present(user_folder, log_file)
        elif file_type == "js":
            if shutil.which("node") is None:
                log_file.write("[ASTRO STC ERROR] Node.js is not installed on this server.\n")
                log_file.close()
                return False, "Node.js is not installed on this server."
            cmd = ["node", script_path]
        else:
            log_file.close()
            return False, "Unsupported runnable file type. Upload a .py or .js file."

        proc = subprocess.Popen(
            cmd,
            cwd=user_folder,
            stdout=log_file,
            stderr=log_file,
        )
        key = process_key(user_id, file_name)
        with PROCESS_LOCK:
            bot_processes[key] = {
                "process": proc,
                "log_file": log_file,
                "started_at": datetime.now(timezone.utc).isoformat(),
            }
        return True, f"Started {file_name} (PID: {proc.pid})"
    except Exception as e:
        return False, f"Failed to start: {e}"


# ==================== CONTEXT PROCESSOR ====================
@app.context_processor
def inject_globals():
    return {
        "platform_name": PLATFORM_NAME,
        "platform_subtitle": PLATFORM_SUBTITLE,
        "brand_name": BRAND_NAME,
        "powered_by": POWERED_BY,
        "owner_link": OWNER_LINK,
        "channel_link": CHANNEL_LINK,
        "current_user": get_current_user(),
        "binance_pay_id": BINANCE_PAY_ID,
    }


# ==================== ROUTES ====================
@app.route("/health")
def health():
    return jsonify({"status": "ok", "platform": PLATFORM_NAME, "brand": BRAND_NAME})


@app.route("/")
def index():
    plans = []
    try:
        with get_db() as conn:
            plans = conn.execute("SELECT * FROM plans ORDER BY price_usdt ASC").fetchall()
    except Exception as e:
        app.logger.exception("Failed to load plans on index: %s", e)
    return render_template("index.html", plans=plans)


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        if not username or not password or len(username) < 3 or len(password) < 6:
            flash("Username (min 3 chars) and password (min 6 chars) are required.", "danger")
            return render_template("register.html")
        try:
            with DB_LOCK:
                with get_db() as conn:
                    conn.execute(
                        """INSERT INTO users (username, email, password_hash, created_at)
                           VALUES (?, ?, ?, ?)""",
                        (username, email or None, generate_password_hash(password), datetime.now(timezone.utc).isoformat()),
                    )
                    conn.commit()
            flash("Account created! Please login.", "success")
            return redirect(url_for("login"))
        except sqlite3.IntegrityError:
            flash("Username or email already exists.", "danger")
    return render_template("register.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        with get_db() as conn:
            user = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        if user and check_password_hash(user["password_hash"], password):
            if user["is_banned"] and not user["is_admin"]:
                flash("Your account is banned.", "danger")
                return render_template("login.html")
            session["user_id"] = user["id"]
            flash(f"Welcome back, {user['username']}!", "success")
            return redirect(url_for("dashboard"))
        flash("Invalid username or password.", "danger")
    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    flash("You have been logged out.", "info")
    return redirect(url_for("index"))


@app.route("/dashboard")
@login_required
def dashboard():
    user = get_current_user()
    active, reason = has_active_plan(user)
    with get_db() as conn:
        bot_count = conn.execute("SELECT COUNT(*) FROM bot_files WHERE user_id = ?", (user["id"],)).fetchone()[0]
    return render_template("dashboard.html", user=user, active=active, reason=reason, bot_count=bot_count)


@app.route("/plans")
@login_required
def plans():
    user = get_current_user()
    with get_db() as conn:
        all_plans = conn.execute("SELECT * FROM plans ORDER BY price_usdt ASC").fetchall()
    return render_template("plans.html", plans=all_plans, user=user)


@app.route("/plans/verify", methods=["POST"])
@login_required
def verify_plan_payment():
    user = get_current_user()
    plan_id = request.form.get("plan_id", type=int)
    tx_id = request.form.get("tx_id", "").strip()
    if not plan_id or not tx_id:
        flash("Please select a plan and enter your Binance Order ID / TxID.", "danger")
        return redirect(url_for("plans"))

    with get_db() as conn:
        plan = conn.execute("SELECT * FROM plans WHERE id = ?", (plan_id,)).fetchone()
    if not plan:
        flash("Plan not found.", "danger")
        return redirect(url_for("plans"))

    ok, msg, amount, currency = verify_binance_payment(tx_id, float(plan["price_usdt"]))
    if not ok:
        flash(f"Verification failed: {msg}", "danger")
        return redirect(url_for("plans"))

    with DB_LOCK:
        with get_db() as conn:
            conn.execute(
                """INSERT INTO transactions (tx_id, user_id, plan_id, plan_name, amount, currency, verified_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (tx_id, user["id"], plan["id"], plan["name"], amount, currency, datetime.now(timezone.utc).isoformat()),
            )
            conn.commit()

    new_exp = activate_user_plan(
        user["id"], plan["name"], plan["duration_days"], plan["apk_build_limit"], plan["bot_file_limit"]
    )
    flash(f"Payment verified! {plan['name']} plan active until {new_exp.strftime('%Y-%m-%d %H:%M UTC')}.", "success")
    return redirect(url_for("dashboard"))


@app.route("/bot-hosting")
@login_required
def bot_hosting():
    user = get_current_user()
    active, reason = has_active_plan(user)
    with get_db() as conn:
        files = conn.execute(
            "SELECT * FROM bot_files WHERE user_id = ? ORDER BY uploaded_at DESC", (user["id"],)
        ).fetchall()
    file_list = [
        {
            "id": f["id"],
            "file_name": f["file_name"],
            "file_type": f["file_type"],
            "uploaded_at": f["uploaded_at"],
            "running": is_bot_running(user["id"], f["file_name"]),
        }
        for f in files
    ]
    return render_template("bot_hosting.html", files=file_list, active=active, reason=reason, user=user)


@app.route("/bot-hosting/upload", methods=["POST"])
@login_required
def upload_bot_file():
    user = get_current_user()
    active, reason = has_active_plan(user)
    if not active:
        flash(f"Plan required: {reason}", "danger")
        return redirect(url_for("plans"))

    bot_file = request.files.get("bot_file")
    req_file = request.files.get("requirements_file")

    if not bot_file or not bot_file.filename:
        flash("Please select a Python (.py) or Node.js (.js) bot file to upload.", "danger")
        return redirect(url_for("bot_hosting"))

    filename = secure_filename(bot_file.filename)
    ext = os.path.splitext(filename)[1].lower()
    if ext not in {".py", ".js"}:
        flash("Only .py (Python) or .js (Node.js) files are allowed as the main bot file.", "danger")
        return redirect(url_for("bot_hosting"))

    with get_db() as conn:
        current_count = conn.execute(
            "SELECT COUNT(*) FROM bot_files WHERE user_id = ?", (user["id"],)
        ).fetchone()[0]
        exists = conn.execute(
            "SELECT id FROM bot_files WHERE user_id = ? AND file_name = ?", (user["id"], filename)
        ).fetchone()
    if not user["is_admin"] and not exists and get_setting("free_mode", "0") != "1":
        if current_count >= (user["bot_file_limit"] or 0):
            flash(f"Bot file limit reached ({user['bot_file_limit']}). Upgrade your plan.", "danger")
            return redirect(url_for("plans"))

    user_folder = get_user_folder(user["id"])
    bot_file.save(os.path.join(user_folder, filename))

    if req_file and req_file.filename:
        req_name = secure_filename(req_file.filename)
        if req_name.lower().endswith(".txt"):
            req_file.save(os.path.join(user_folder, "requirements.txt"))
            flash("Uploaded requirements.txt alongside bot file.", "info")

    file_type = "py" if ext == ".py" else "js"
    with DB_LOCK:
        with get_db() as conn:
            conn.execute(
                """INSERT INTO bot_files (user_id, file_name, file_type, uploaded_at)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(user_id, file_name) DO UPDATE SET uploaded_at = excluded.uploaded_at""",
                (user["id"], filename, file_type, datetime.now(timezone.utc).isoformat()),
            )
            conn.commit()

    ok, msg = start_bot_process(user["id"], filename, file_type)
    flash(msg if ok else f"Uploaded, but failed to start: {msg}", "success" if ok else "warning")
    return redirect(url_for("bot_hosting"))


@app.route("/bot-hosting/action/<action>/<int:file_id>", methods=["POST"])
@login_required
def bot_action(action, file_id):
    user = get_current_user()
    with get_db() as conn:
        f = conn.execute(
            "SELECT * FROM bot_files WHERE id = ? AND user_id = ?", (file_id, user["id"])
        ).fetchone()
    if not f:
        flash("File not found.", "danger")
        return redirect(url_for("bot_hosting"))

    if action == "start":
        active, reason = has_active_plan(user)
        if not active:
            flash(f"Plan required: {reason}", "danger")
            return redirect(url_for("plans"))
        ok, msg = start_bot_process(user["id"], f["file_name"], f["file_type"])
        flash(msg, "success" if ok else "danger")
    elif action == "stop":
        stop_bot_process(user["id"], f["file_name"])
        flash(f"Stopped {f['file_name']}.", "info")
    elif action == "delete":
        stop_bot_process(user["id"], f["file_name"])
        user_folder = get_user_folder(user["id"])
        for path in [
            os.path.join(user_folder, f["file_name"]),
            os.path.join(user_folder, f"{f['file_name']}.log"),
        ]:
            if os.path.exists(path):
                try:
                    os.remove(path)
                except Exception:
                    pass
        with DB_LOCK:
            with get_db() as conn:
                conn.execute("DELETE FROM bot_files WHERE id = ?", (file_id,))
                conn.commit()
        flash(f"Deleted {f['file_name']}.", "info")

    return redirect(url_for("bot_hosting"))


@app.route("/bot-hosting/logs/<int:file_id>")
@login_required
def bot_logs(file_id):
    user = get_current_user()
    with get_db() as conn:
        f = conn.execute(
            "SELECT * FROM bot_files WHERE id = ? AND user_id = ?", (file_id, user["id"])
        ).fetchone()
    if not f:
        return jsonify({"error": "File not found"}), 404
    log_path = os.path.join(get_user_folder(user["id"]), f"{f['file_name']}.log")
    if not os.path.exists(log_path):
        return jsonify({"logs": "No logs generated yet."})
    with open(log_path, "r", encoding="utf-8", errors="ignore") as lf:
        content = lf.read()[-6000:]
    return jsonify({"logs": content or "Log file is empty."})


@app.route("/apk-builder", methods=["GET", "POST"])
@login_required
def apk_builder():
    user = get_current_user()
    active, reason = has_active_plan(user)

    if request.method == "POST":
        if not active:
            flash(f"Plan required: {reason}", "danger")
            return redirect(url_for("plans"))
        if not user["is_admin"] and get_setting("free_mode", "0") != "1":
            if (user["apk_builds_left"] or 0) <= 0:
                flash("You have no APK builds left. Please buy or renew a plan.", "danger")
                return redirect(url_for("plans"))

        app_name = request.form.get("app_name", "").strip()
        package_name = request.form.get("package_name", "").strip()
        website_url = request.form.get("website_url", "").strip()
        source_file = request.files.get("source_file")
        icon_file = request.files.get("icon_file")
        php_consent = request.form.get("php_consent")

        if not app_name:
            flash("App Name is required.", "danger")
            return redirect(url_for("apk_builder"))

        if package_name and not PACKAGE_RE.fullmatch(package_name):
            flash("Invalid package name format (example: com.stccommunity.app).", "danger")
            return redirect(url_for("apk_builder"))

        fields = {"app_name": (None, app_name)}
        if package_name:
            fields["package_name"] = (None, package_name)

        for key, default in [
            ("version_name", "1.0"),
            ("version_code", "1"),
            ("rotation", "auto"),
            ("appearance_mode", "auto"),
            ("fullscreen", "false"),
            ("hide_title_bar", "true"),
            ("show_loading", "true"),
            ("swipe_refresh", "true"),
        ]:
            val = request.form.get(key, default).strip()
            if val:
                fields[key] = (None, val)

        has_file = source_file and source_file.filename
        if has_file:
            fname = secure_filename(source_file.filename)
            ext = os.path.splitext(fname)[1].lower()
            if ext not in ALLOWED_APK_EXTENSIONS:
                flash("Source file must be .html, .htm, .zip, or .php.", "danger")
                return redirect(url_for("apk_builder"))
            data = source_file.read()
            if not data:
                flash("Uploaded source file is empty.", "danger")
                return redirect(url_for("apk_builder"))
            if ext == ".php":
                if not php_consent:
                    flash("Please check the PHP Consent box before building a PHP APK.", "warning")
                    return redirect(url_for("apk_builder"))
                fields["php"] = (fname, data, "application/octet-stream")
                fields["php_consent"] = (None, "yes")
            else:
                fields["html"] = (fname, data, "application/octet-stream")
        elif website_url:
            parsed = urlsplit(website_url if "://" in website_url else "https://" + website_url)
            if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
                flash("Please enter a valid HTTP or HTTPS website URL.", "danger")
                return redirect(url_for("apk_builder"))
            fields["url"] = (None, website_url if "://" in website_url else "https://" + website_url)
        else:
            flash("Provide either a Website URL (PHP/HTML) or upload an HTML / ZIP / PHP file.", "danger")
            return redirect(url_for("apk_builder"))

        if icon_file and icon_file.filename:
            iname = secure_filename(icon_file.filename)
            iext = os.path.splitext(iname)[1].lower()
            if iext in ALLOWED_ICON_EXTENSIONS:
                idata = icon_file.read()
                if idata:
                    fields["icon"] = (iname, idata, "application/octet-stream")

        try:
            resp = requests.post(APK_API_URL, files=fields, timeout=300, allow_redirects=True)
            if resp.status_code != 200:
                detail = ""
                try:
                    detail = resp.json().get("error") or resp.json().get("message") or ""
                except Exception:
                    detail = (resp.text or "")[:300]
                flash(f"APK Build Failed: {detail or f'HTTP {resp.status_code}'}", "danger")
                return redirect(url_for("apk_builder"))

            if not resp.content:
                flash("APK API returned an empty response.", "danger")
                return redirect(url_for("apk_builder"))

            if not user["is_admin"] and get_setting("free_mode", "0") != "1":
                with DB_LOCK:
                    with get_db() as conn:
                        conn.execute(
                            "UPDATE users SET apk_builds_left = MAX(0, apk_builds_left - 1) WHERE id = ?",
                            (user["id"],),
                        )
                        conn.commit()

            safe_apk = re.sub(r'[^A-Za-z0-9._-]+', '_', app_name).strip("_") or "ASTRO_STC_App"
            if not safe_apk.lower().endswith(".apk"):
                safe_apk += ".apk"

            return send_file(
                io.BytesIO(resp.content),
                as_attachment=True,
                download_name=safe_apk,
                mimetype="application/vnd.android.package-archive",
            )
        except Exception as e:
            flash(f"Build error: {e}", "danger")
            return redirect(url_for("apk_builder"))

    return render_template("apk_builder.html", user=user, active=active, reason=reason)


@app.route("/admin")
@admin_required
def admin_panel():
    with get_db() as conn:
        users = conn.execute("SELECT * FROM users ORDER BY id DESC").fetchall()
        plans = conn.execute("SELECT * FROM plans ORDER BY price_usdt ASC").fetchall()
        txs = conn.execute("SELECT * FROM transactions ORDER BY verified_at DESC LIMIT 50").fetchall()
        total_revenue = conn.execute("SELECT COALESCE(SUM(amount), 0) FROM transactions").fetchone()[0]
    return render_template(
        "admin.html",
        users=users,
        plans=plans,
        txs=txs,
        total_revenue=total_revenue,
        free_mode=get_setting("free_mode", "0") == "1",
    )


@app.route("/admin/toggle-free-mode", methods=["POST"])
@admin_required
def admin_toggle_free_mode():
    curr = get_setting("free_mode", "0")
    new_val = "0" if curr == "1" else "1"
    set_setting("free_mode", new_val)
    flash(f"Free Mode is now {'ON' if new_val == '1' else 'OFF'}.", "success")
    return redirect(url_for("admin_panel"))


@app.route("/admin/add-plan", methods=["POST"])
@admin_required
def admin_add_plan():
    name = request.form.get("name", "").strip()
    price = request.form.get("price_usdt", type=float)
    days = request.form.get("duration_days", type=int)
    apk_limit = request.form.get("apk_build_limit", type=int)
    bot_limit = request.form.get("bot_file_limit", type=int)
    desc = request.form.get("description", "").strip()
    if not name or price is None or not days:
        flash("Name, price, and duration are required.", "danger")
        return redirect(url_for("admin_panel"))
    with DB_LOCK:
        with get_db() as conn:
            conn.execute(
                """INSERT INTO plans (name, price_usdt, duration_days, apk_build_limit, bot_file_limit, description)
                   VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(name) DO UPDATE SET
                   price_usdt=excluded.price_usdt, duration_days=excluded.duration_days,
                   apk_build_limit=excluded.apk_build_limit, bot_file_limit=excluded.bot_file_limit,
                   description=excluded.description""",
                (name, price, days, apk_limit or 10, bot_limit or 2, desc),
            )
            conn.commit()
    flash(f"Plan '{name}' saved.", "success")
    return redirect(url_for("admin_panel"))


@app.route("/admin/delete-plan/<int:plan_id>", methods=["POST"])
@admin_required
def admin_delete_plan(plan_id):
    with DB_LOCK:
        with get_db() as conn:
            conn.execute("DELETE FROM plans WHERE id = ?", (plan_id,))
            conn.commit()
    flash("Plan deleted.", "info")
    return redirect(url_for("admin_panel"))


@app.route("/admin/add-sub", methods=["POST"])
@admin_required
def admin_add_sub():
    user_id = request.form.get("user_id", type=int)
    plan_name = request.form.get("plan_name", "VIP").strip()
    days = request.form.get("days", type=int) or 30
    apk_builds = request.form.get("apk_builds", type=int) or 50
    bot_limit = request.form.get("bot_limit", type=int) or 10
    if not user_id:
        flash("Valid User ID is required.", "danger")
        return redirect(url_for("admin_panel"))
    new_exp = activate_user_plan(user_id, plan_name, days, apk_builds, bot_limit)
    flash(f"Subscription updated for user #{user_id} until {new_exp.strftime('%Y-%m-%d')}.", "success")
    return redirect(url_for("admin_panel"))


@app.route("/admin/ban/<int:user_id>", methods=["POST"])
@admin_required
def admin_toggle_ban(user_id):
    with DB_LOCK:
        with get_db() as conn:
            u = conn.execute("SELECT is_banned, is_admin FROM users WHERE id = ?", (user_id,)).fetchone()
            if u and not u["is_admin"]:
                new_state = 0 if u["is_banned"] else 1
                conn.execute("UPDATE users SET is_banned = ? WHERE id = ?", (new_state, user_id))
                conn.commit()
                flash(f"User #{user_id} is now {'BANNED' if new_state else 'UNBANNED'}.", "info")
    return redirect(url_for("admin_panel"))


@app.errorhandler(500)
def internal_error(error):
    app.logger.exception("500 Internal Server Error: %s", error)
    return render_template("index.html", plans=[]), 500


@app.route("/favicon.ico")
def favicon():
    return ("", 204)


if __name__ == "__main__":
    port = int(os.getenv("PORT", 8080))
    app.run(host="0.0.0.0", port=port, debug=False)

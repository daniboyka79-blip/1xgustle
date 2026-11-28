import os
import random
import sqlite3
from datetime import datetime, timezone
from functools import wraps
from flask import Flask, render_template, request, jsonify, session
from werkzeug.security import generate_password_hash, check_password_hash

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "change-this-secret-key-in-production-98234")
WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "my-gateway-secret-token")
DB_PATH = os.environ.get("DB_PATH", "casino.db")


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_db()
    cur = conn.cursor()
    cur.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id TEXT UNIQUE NOT NULL,
            username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            full_name TEXT DEFAULT '',
            phone TEXT DEFAULT '',
            phone_verified INTEGER DEFAULT 0,
            email TEXT DEFAULT '',
            city TEXT DEFAULT 'Addis Ababa',
            withdraw_pin TEXT DEFAULT '1234',
            balance_etb REAL DEFAULT 0.0,
            bonus_etb REAL DEFAULT 0.0,
            balance_usdt REAL DEFAULT 0.0,
            is_admin INTEGER DEFAULT 0,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            tx_type TEXT NOT NULL,
            method TEXT NOT NULL,
            currency TEXT NOT NULL,
            amount REAL NOT NULL,
            bonus_amount REAL DEFAULT 0.0,
            reference_code TEXT DEFAULT '',
            status TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users (id)
        );
    """)
    conn.commit()
    conn.close()


init_db()


def generate_account_id(conn):
    while True:
        acc_id = "189" + "".join([str(random.randint(0, 9)) for _ in range(7)])
        exists = conn.execute("SELECT 1 FROM users WHERE account_id = ?", (acc_id,)).fetchone()
        if not exists:
            return acc_id


def login_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if "user_id" not in session:
            return jsonify({"ok": False, "error": "Please log in first"}), 401
        return f(*args, **kwargs)
    return wrapper


def serialize_user(row):
    return {
        "id": row["id"],
        "account_id": row["account_id"],
        "username": row["username"],
        "full_name": row["full_name"],
        "phone": row["phone"],
        "phone_verified": bool(row["phone_verified"]),
        "email": row["email"],
        "city": row["city"],
        "balance_etb": round(row["balance_etb"], 2),
        "bonus_etb": round(row["bonus_etb"], 2),
        "balance_usdt": round(row["balance_usdt"], 4),
        "is_admin": bool(row["is_admin"]),
        "created_at": row["created_at"],
    }


@app.route("/")
@app.route("/en/office/phoneedit")
@app.route("/office/phoneedit")
def index():
    initial_tab = "office" if "phoneedit" in request.path else "deposit"
    return render_template("index.html", initial_tab=initial_tab)


@app.route("/api/register", methods=["POST"])
def register():
    data = request.get_json(silent=True) or {}
    username = (data.get("username") or "").strip().lower()
    password = data.get("password") or ""
    phone = (data.get("phone") or "").strip()

    if len(username) < 3 or len(password) < 4:
        return jsonify({"ok": False, "error": "Username (min 3) and password (min 4) required"}), 400

    conn = get_db()
    existing = conn.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone()
    if existing:
        conn.close()
        return jsonify({"ok": False, "error": "Username already taken"}), 400

    # First user becomes Admin automatically
    user_count = conn.execute("SELECT COUNT(*) as c FROM users").fetchone()["c"]
    is_admin = 1 if user_count == 0 else 0
    acc_id = generate_account_id(conn)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

    cur = conn.execute(
        """INSERT INTO users (account_id, username, password_hash, phone, phone_verified, is_admin, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (acc_id, username, generate_password_hash(password), phone, 1 if phone else 0, is_admin, now)
    )
    conn.commit()
    user = conn.execute("SELECT * FROM users WHERE id = ?", (cur.lastrowid,)).fetchone()
    conn.close()

    session["user_id"] = user["id"]
    return jsonify({"ok": True, "user": serialize_user(user)})


@app.route("/api/login", methods=["POST"])
def login():
    data = request.get_json(silent=True) or {}
    username = (data.get("username") or "").strip().lower()
    password = data.get("password") or ""

    conn = get_db()
    user = conn.execute(
        "SELECT * FROM users WHERE username = ? OR account_id = ?",
        (username, username)
    ).fetchone()
    conn.close()

    if not user or not check_password_hash(user["password_hash"], password):
        return jsonify({"ok": False, "error": "Invalid username/ID or password"}), 401

    session["user_id"] = user["id"]
    return jsonify({"ok": True, "user": serialize_user(user)})


@app.route("/api/logout", methods=["POST"])
def logout():
    session.clear()
    return jsonify({"ok": True})


@app.route("/api/me", methods=["GET"])
def me():
    if "user_id" not in session:
        return jsonify({"ok": True, "authenticated": False})

    conn = get_db()
    user = conn.execute("SELECT * FROM users WHERE id = ?", (session["user_id"],)).fetchone()
    if not user:
        session.clear()
        conn.close()
        return jsonify({"ok": True, "authenticated": False})

    txs = conn.execute(
        "SELECT * FROM transactions WHERE user_id = ? ORDER BY id DESC LIMIT 30",
        (user["id"],)
    ).fetchall()

    admin_pending = []
    stats = {}
    if user["is_admin"]:
        pending_rows = conn.execute("""
            SELECT t.*, u.username, u.account_id, u.phone
            FROM transactions t
            JOIN users u ON t.user_id = u.id
            WHERE t.status = 'PENDING'
            ORDER BY t.id DESC
        """).fetchall()
        admin_pending = [dict(r) for r in pending_rows]
        stats["total_users"] = conn.execute("SELECT COUNT(*) as c FROM users").fetchone()["c"]
        stats["pending_count"] = len(admin_pending)

    conn.close()
    return jsonify({
        "ok": True,
        "authenticated": True,
        "user": serialize_user(user),
        "transactions": [dict(t) for t in txs],
        "admin_pending": admin_pending,
        "stats": stats
    })


@app.route("/api/office/phoneedit", methods=["POST"])
@login_required
def office_phoneedit():
    data = request.get_json(silent=True) or {}
    full_name = (data.get("full_name") or "").strip()
    phone = (data.get("phone") or "").strip()
    email = (data.get("email") or "").strip()
    city = (data.get("city") or "Addis Ababa").strip()
    withdraw_pin = (data.get("withdraw_pin") or "").strip()

    if phone and not (phone.startswith("+251") or phone.startswith("09") or phone.startswith("07")):
        return jsonify({"ok": False, "error": "Enter a valid Ethiopian phone (+2519..., 09..., or 07...)"}), 400

    if withdraw_pin and (len(withdraw_pin) != 4 or not withdraw_pin.isdigit()):
        return jsonify({"ok": False, "error": "Withdraw PIN must be 4 digits"}), 400

    conn = get_db()
    if withdraw_pin:
        conn.execute(
            """UPDATE users
               SET full_name = ?, phone = ?, phone_verified = ?, email = ?, city = ?, withdraw_pin = ?
               WHERE id = ?""",
            (full_name, phone, 1 if phone else 0, email, city, withdraw_pin, session["user_id"])
        )
    else:
        conn.execute(
            """UPDATE users
               SET full_name = ?, phone = ?, phone_verified = ?, email = ?, city = ?
               WHERE id = ?""",
            (full_name, phone, 1 if phone else 0, email, city, session["user_id"])
        )
    conn.commit()
    user = conn.execute("SELECT * FROM users WHERE id = ?", (session["user_id"],)).fetchone()
    conn.close()
    return jsonify({"ok": True, "user": serialize_user(user)})


@app.route("/api/deposit", methods=["POST"])
@login_required
def deposit():
    data = request.get_json(silent=True) or {}
    method = (data.get("method") or "").strip()
    currency = (data.get("currency") or "ETB").upper()
    ref_code = (data.get("reference_code") or "").strip()
    has_bonus = bool(data.get("has_bonus", False))

    try:
        amount = float(data.get("amount", 0))
    except (TypeError, ValueError):
        amount = 0

    if amount <= 0 or not method or not ref_code:
        return jsonify({"ok": False, "error": "Amount, payment method, and Transaction ID are required"}), 400

    bonus_amount = round(amount, 2) if has_bonus else 0.0
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

    conn = get_db()
    conn.execute(
        """INSERT INTO transactions (user_id, tx_type, method, currency, amount, bonus_amount, reference_code, status, created_at)
           VALUES (?, 'DEPOSIT', ?, ?, ?, ?, ?, 'PENDING', ?)""",
        (session["user_id"], method, currency, amount, bonus_amount, ref_code, now)
    )
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "message": "Deposit submitted! Waiting for verification."})


@app.route("/api/withdraw", methods=["POST"])
@login_required
def withdraw():
    data = request.get_json(silent=True) or {}
    method = (data.get("method") or "").strip()
    currency = (data.get("currency") or "ETB").upper()
    destination = (data.get("destination") or "").strip()
    pin = (data.get("withdraw_pin") or "").strip()

    try:
        amount = float(data.get("amount", 0))
    except (TypeError, ValueError):
        amount = 0

    if amount <= 0 or not method or not destination:
        return jsonify({"ok": False, "error": "Amount, method, and destination account/wallet are required"}), 400

    conn = get_db()
    user = conn.execute("SELECT * FROM users WHERE id = ?", (session["user_id"],)).fetchone()

    if user["withdraw_pin"] != pin:
        conn.close()
        return jsonify({"ok": False, "error": "Incorrect 4-digit Withdraw PIN (default is 1234, edit in Office)"}), 403

    bal_col = "balance_usdt" if currency == "USDT" else "balance_etb"
    if user[bal_col] < amount:
        conn.close()
        return jsonify({"ok": False, "error": f"Insufficient {currency} balance"}), 400

    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    conn.execute(f"UPDATE users SET {bal_col} = {bal_col} - ? WHERE id = ?", (amount, user["id"]))
    conn.execute(
        """INSERT INTO transactions (user_id, tx_type, method, currency, amount, bonus_amount, reference_code, status, created_at)
           VALUES (?, 'WITHDRAW', ?, ?, ?, 0, ?, 'PENDING', ?)""",
        (user["id"], method, currency, amount, destination, now)
    )
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "message": "Withdrawal request placed and balance reserved."})


@app.route("/api/admin/tx/<int:tx_id>", methods=["POST"])
@login_required
def admin_process_tx(tx_id):
    conn = get_db()
    admin_user = conn.execute("SELECT * FROM users WHERE id = ?", (session["user_id"],)).fetchone()
    if not admin_user or not admin_user["is_admin"]:
        conn.close()
        return jsonify({"ok": False, "error": "Admin access required"}), 403

    data = request.get_json(silent=True) or {}
    action = (data.get("action") or "").upper()  # APPROVED or REJECTED
    if action not in ("APPROVED", "REJECTED"):
        conn.close()
        return jsonify({"ok": False, "error": "Invalid action"}), 400

    tx = conn.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
    if not tx or tx["status"] != "PENDING":
        conn.close()
        return jsonify({"ok": False, "error": "Transaction not found or already processed"}), 404

    bal_col = "balance_usdt" if tx["currency"] == "USDT" else "balance_etb"

    if tx["tx_type"] == "DEPOSIT" and action == "APPROVED":
        conn.execute(
            f"UPDATE users SET {bal_col} = {bal_col} + ?, bonus_etb = bonus_etb + ? WHERE id = ?",
            (tx["amount"], tx["bonus_amount"], tx["user_id"])
        )
    elif tx["tx_type"] == "WITHDRAW" and action == "REJECTED":
        # Refund reserved balance
        conn.execute(
            f"UPDATE users SET {bal_col} = {bal_col} + ? WHERE id = ?",
            (tx["amount"], tx["user_id"])
        )

    conn.execute("UPDATE transactions SET status = ? WHERE id = ?", (action, tx_id))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@app.route("/api/webhook/payment", methods=["POST"])
def payment_webhook():
    """
    Ready-to-connect Webhook for Chapa, ArifPay, SantimPay, or NOWPayments.
    Send header: X-Webhook-Token: <WEBHOOK_SECRET>
    JSON body: {"reference_code": "...", "status": "SUCCESS"}
    """
    if request.headers.get("X-Webhook-Token") != WEBHOOK_SECRET:
        return jsonify({"ok": False, "error": "Unauthorized"}), 401

    data = request.get_json(silent=True) or {}
    ref = (data.get("reference_code") or "").strip()
    if data.get("status") != "SUCCESS" or not ref:
        return jsonify({"ok": False, "error": "Invalid payload"}), 400

    conn = get_db()
    tx = conn.execute(
        "SELECT * FROM transactions WHERE reference_code = ? AND tx_type = 'DEPOSIT' AND status = 'PENDING'",
        (ref,)
    ).fetchone()
    if not tx:
        conn.close()
        return jsonify({"ok": False, "error": "Pending transaction not found"}), 404

    bal_col = "balance_usdt" if tx["currency"] == "USDT" else "balance_etb"
    conn.execute(
        f"UPDATE users SET {bal_col} = {bal_col} + ?, bonus_etb = bonus_etb + ? WHERE id = ?",
        (tx["amount"], tx["bonus_amount"], tx["user_id"])
    )
    conn.execute("UPDATE transactions SET status = 'APPROVED' WHERE id = ?", (tx["id"],))
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "auto_credited": True})


@app.route("/api/play/slots", methods=["POST"])
@login_required
def play_slots():
    data = request.get_json(silent=True) or {}
    try:
        bet = float(data.get("bet", 10))
    except (TypeError, ValueError):
        bet = 10

    if bet < 5:
        return jsonify({"ok": False, "error": "Minimum bet is 5 ETB"}), 400

    conn = get_db()
    user = conn.execute("SELECT * FROM users WHERE id = ?", (session["user_id"],)).fetchone()
    if user["balance_etb"] < bet:
        conn.close()
        return jsonify({"ok": False, "error": "Insufficient ETB balance. Deposit first!"}), 400

    symbols = ["7️⃣", "💎", "🍒", "🔔", "🍋", "⭐"]
    weights = [1, 2, 4, 4, 5, 4]
    rng = random.SystemRandom()
    reels = rng.choices(symbols, weights=weights, k=3)

    multiplier = 0.0
    if reels[0] == reels[1] == reels[2]:
        payouts = {"7️⃣": 15.0, "💎": 10.0, "⭐": 6.0, "🔔": 5.0, "🍒": 4.0, "🍋": 3.0}
        multiplier = payouts[reels[0]]
    elif reels[0] == reels[1] or reels[1] == reels[2] or reels[0] == reels[2]:
        multiplier = 1.5

    win_amount = round(bet * multiplier, 2)
    net_change = round(win_amount - bet, 2)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

    conn.execute("UPDATE users SET balance_etb = balance_etb + ? WHERE id = ?", (net_change, user["id"]))
    conn.execute(
        """INSERT INTO transactions (user_id, tx_type, method, currency, amount, bonus_amount, reference_code, status, created_at)
           VALUES (?, ?, 'Golden 1X Slots', 'ETB', ?, 0, ?, 'COMPLETED', ?)""",
        (user["id"], "WIN" if win_amount > 0 else "BET", win_amount if win_amount > 0 else bet, "".join(reels), now)
    )
    conn.commit()
    updated = conn.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
    conn.close()

    return jsonify({
        "ok": True,
        "reels": reels,
        "win_amount": win_amount,
        "multiplier": multiplier,
        "user": serialize_user(updated)
    })


@app.route("/api/play/wheel", methods=["POST"])
@login_required
def play_wheel():
    data = request.get_json(silent=True) or {}
    try:
        bet = float(data.get("bet", 20))
    except (TypeError, ValueError):
        bet = 20

    if bet < 5:
        return jsonify({"ok": False, "error": "Minimum bet is 5 ETB"}), 400

    conn = get_db()
    user = conn.execute("SELECT * FROM users WHERE id = ?", (session["user_id"],)).fetchone()
    if user["balance_etb"] < bet:
        conn.close()
        return jsonify({"ok": False, "error": "Insufficient ETB balance"}), 400

    segments = [0.0, 1.5, 0.5, 2.0, 0.0, 3.0, 1.2, 5.0]
    weights = [3, 3, 4, 2, 3, 1, 3, 1]
    rng = random.SystemRandom()
    idx = rng.choices(range(len(segments)), weights=weights, k=1)[0]
    mult = segments[idx]
    win_amount = round(bet * mult, 2)
    net_change = round(win_amount - bet, 2)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

    conn.execute("UPDATE users SET balance_etb = balance_etb + ? WHERE id = ?", (net_change, user["id"]))
    conn.execute(
        """INSERT INTO transactions (user_id, tx_type, method, currency, amount, bonus_amount, reference_code, status, created_at)
           VALUES (?, ?, 'Wheel of Fortune', 'ETB', ?, 0, ?, 'COMPLETED', ?)""",
        (user["id"], "WIN" if win_amount > 0 else "BET", win_amount if win_amount > 0 else bet, f"{mult}x", now)
    )
    conn.commit()
    updated = conn.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
    conn.close()

    return jsonify({
        "ok": True,
        "segment_index": idx,
        "multiplier": mult,
        "win_amount": win_amount,
        "user": serialize_user(updated)
    })


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)

import os
from datetime import datetime
from flask import Flask, render_template, request, jsonify, redirect, url_for, session, send_from_directory
import psycopg2
from psycopg2.extras import RealDictCursor
import stripe
from dotenv import load_dotenv

load_dotenv()

app = Flask(__name__)
app.secret_key = os.getenv("SECRET_KEY", "rotacab-degistir-guvenli-anahtar")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
UPLOAD_FOLDER = os.path.join(BASE_DIR, "uploads", "receipts")
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

DATABASE_URL = os.getenv("DATABASE_URL")
ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "admin")
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "1234")

stripe.api_key = os.getenv("STRIPE_SECRET_KEY", "")
STRIPE_PUBLIC_KEY = os.getenv("STRIPE_PUBLIC_KEY", "")

from mobile_api import mobile_api, ensure_mobile_columns
app.register_blueprint(mobile_api)
try:
    with app.app_context():
        ensure_mobile_columns()
except Exception as e:
    print("Mobile columns init warning:", e)



def get_db_connection():
    conn = psycopg2.connect(DATABASE_URL, cursor_factory=RealDictCursor)
    return conn


def get_setting(key, default_value):
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT value FROM settings WHERE key = %s", (key,))
            row = cur.fetchone()
            return row["value"] if row else default_value
    except Exception:
        return default_value
    finally:
        conn.close()


def init_db():
    if not DATABASE_URL:
        print("UYARI: DATABASE_URL tanımlı değil, tablo kurulumu atlandı.")
        return

    conn = get_db_connection()
    with conn.cursor() as cur:
        cur.execute("""
            CREATE TABLE IF NOT EXISTS taxis (
                id SERIAL PRIMARY KEY,
                plate_number TEXT,
                owner_name TEXT
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS drivers (
                id SERIAL PRIMARY KEY,
                name TEXT,
                tckn TEXT UNIQUE,
                phone TEXT,
                pin_code TEXT,
                iban TEXT,
                stripe_id TEXT,
                assigned_taxi_id INTEGER
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS shifts (
                id SERIAL PRIMARY KEY,
                driver_id INTEGER,
                taxi_id INTEGER,
                start_time TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                end_time TIMESTAMP,
                total_revenue REAL DEFAULT 0,
                status TEXT DEFAULT 'ACTIVE'
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS transactions (
                id SERIAL PRIMARY KEY,
                shift_id INTEGER,
                driver_id INTEGER,
                taxi_id INTEGER,
                amount REAL,
                service_fee REAL,
                total_charged REAL,
                stripe_payment_id TEXT,
                payout_status TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS expenses (
                id SERIAL PRIMARY KEY,
                driver_id INTEGER,
                taxi_id INTEGER,
                amount REAL,
                image_path TEXT,
                type TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS odemeler (
                id SERIAL PRIMARY KEY,
                tutar TEXT,
                tarih TEXT
            )
        """)

        cur.execute("SELECT COUNT(*) AS cnt FROM taxis")
        if cur.fetchone()["cnt"] == 0:
            test_data = [("34 TBC 99", "Merkez Filo"), ("34 ROTA 01", "Rota Taksi"), ("34 IST 34", "İst. Ulaşım")]
            for p, o in test_data:
                cur.execute("INSERT INTO taxis (plate_number, owner_name) VALUES (%s, %s)", (p, o))

    conn.commit()
    conn.close()


with app.app_context():
    init_db()


@app.route("/")
def home():
    return render_template("home.html")


@app.route("/uploads/receipts/<filename>")
def uploaded_file(filename):
    return send_from_directory(UPLOAD_FOLDER, filename)


@app.route("/admin")
def admin_login():
    if "admin_logged_in" in session:
        return redirect(url_for("admin_dashboard"))
    return render_template("admin_login.html")


@app.route("/admin/auth", methods=["POST"])
def admin_auth():
    if request.form.get("username") == ADMIN_USERNAME and request.form.get("password") == ADMIN_PASSWORD:
        session["admin_logged_in"] = True
        return redirect(url_for("admin_dashboard"))
    return "Hatalı Şifre!", 401


@app.route("/admin/dashboard")
def admin_dashboard():
    if "admin_logged_in" not in session:
        return redirect("/admin")

    conn = get_db_connection()
    with conn.cursor() as cur:
        cur.execute("SELECT COALESCE(SUM(total_charged), 0) AS total FROM transactions")
        revenue = float(cur.fetchone()["total"])

        cur.execute("SELECT COALESCE(SUM(service_fee), 0) AS total FROM transactions")
        service_fee = float(cur.fetchone()["total"])

        cur.execute("SELECT COUNT(*) AS cnt FROM shifts WHERE status = 'ACTIVE'")
        active = cur.fetchone()["cnt"]

        cur.execute("""
            SELECT d.*, t.plate_number AS assigned_plate
            FROM drivers d
            LEFT JOIN taxis t ON d.assigned_taxi_id = t.id
            ORDER BY d.id DESC
        """)
        drivers = cur.fetchall()

        cur.execute("SELECT * FROM taxis ORDER BY id DESC")
        taxis = cur.fetchall()

        cur.execute("""
            SELECT t.*, d.name AS driver_name
            FROM transactions t
            JOIN drivers d ON t.driver_id = d.id
            ORDER BY t.id DESC
            LIMIT 20
        """)
        transactions = cur.fetchall()

        cur.execute("""
            SELECT e.*, d.name AS driver_name, t.plate_number
            FROM expenses e
            JOIN drivers d ON e.driver_id = d.id
            LEFT JOIN taxis t ON e.taxi_id = t.id
            ORDER BY e.created_at DESC
            LIMIT 50
        """)
        expenses_raw = cur.fetchall()

    conn.close()

    expenses = []
    for exp in expenses_raw:
        exp_dict = dict(exp)
        if exp_dict.get("image_path"):
            exp_dict["filename"] = os.path.basename(exp_dict["image_path"])
        expenses.append(exp_dict)

    commission_rate = get_setting("commission_rate", "13")
    bank_rate = float(get_setting("bank_rate", "2.9"))
    estimated_bank_cost = revenue * (bank_rate / 100)
    net_profit = service_fee - estimated_bank_cost

    return render_template(
        "admin_dashboard.html",
        revenue=revenue,
        profit=service_fee,
        active=active,
        drivers=drivers,
        taxis=taxis,
        transactions=transactions,
        expenses=expenses,
        commission_rate=commission_rate,
        bank_rate=bank_rate,
        net_profit=net_profit,
        bank_cost=estimated_bank_cost,
    )


@app.route("/admin/add_driver", methods=["POST"])
def add_driver():
    if "admin_logged_in" not in session:
        return redirect("/admin")
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO drivers (name, tckn, phone, pin_code, iban, stripe_id, assigned_taxi_id)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    request.form.get("name"),
                    request.form.get("tckn"),
                    request.form.get("phone"),
                    request.form.get("pin"),
                    request.form.get("iban"),
                    request.form.get("stripe_id"),
                    request.form.get("assigned_taxi_id") or None,
                ),
            )
        conn.commit()
    except Exception as e:
        print("Hata:", e)
    finally:
        conn.close()
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/delete_driver/<int:id>")
def delete_driver(id):
    if "admin_logged_in" not in session:
        return redirect("/admin")
    conn = get_db_connection()
    with conn.cursor() as cur:
        cur.execute("DELETE FROM drivers WHERE id = %s", (id,))
    conn.commit()
    conn.close()
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/add_vehicle", methods=["POST"])
def add_vehicle():
    if "admin_logged_in" not in session:
        return redirect("/admin")
    conn = get_db_connection()
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO taxis (plate_number, owner_name) VALUES (%s, %s)",
            (request.form.get("plate", "").upper(), request.form.get("owner")),
        )
    conn.commit()
    conn.close()
    return redirect("/admin/dashboard")


@app.route("/admin/delete_vehicle/<int:id>")
def delete_vehicle(id):
    if "admin_logged_in" not in session:
        return redirect("/admin")
    conn = get_db_connection()
    with conn.cursor() as cur:
        cur.execute("DELETE FROM taxis WHERE id = %s", (id,))
    conn.commit()
    conn.close()
    return redirect("/admin/dashboard")


@app.route("/admin/update_settings", methods=["POST"])
def update_settings():
    if "admin_logged_in" not in session:
        return redirect("/admin")
    conn = get_db_connection()
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO settings (key, value) VALUES ('commission_rate', %s)
            ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
            """,
            (request.form.get("commission_rate"),),
        )
        cur.execute(
            """
            INSERT INTO settings (key, value) VALUES ('bank_rate', %s)
            ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
            """,
            (request.form.get("bank_rate"),),
        )
    conn.commit()
    conn.close()
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/logout")
def admin_logout():
    session.pop("admin_logged_in", None)
    return redirect("/admin")


@app.route("/api/vehicle_details/<int:id>")
def vehicle_details(id):
    if "admin_logged_in" not in session:
        return jsonify([])
    conn = get_db_connection()
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT d.name, d.phone, COUNT(s.id) AS shift_count, COALESCE(SUM(s.total_revenue), 0) AS total_rev
            FROM shifts s
            JOIN drivers d ON s.driver_id = d.id
            WHERE s.taxi_id = %s
            GROUP BY d.id, d.name, d.phone
            """,
            (id,),
        )
        drivers = cur.fetchall()
    conn.close()
    return jsonify([dict(d) for d in drivers])


@app.route("/pos")
def pos_index():
    return render_template("index.html")


@app.route("/dashboard")
def dashboard():
    conn = get_db_connection()
    with conn.cursor() as cur:
        cur.execute("SELECT * FROM shifts WHERE status = 'ACTIVE' ORDER BY id DESC LIMIT 1")
        active_shift = cur.fetchone()
        if not active_shift:
            conn.close()
            return redirect(url_for("pos_index"))
        cur.execute("SELECT * FROM drivers WHERE id = %s", (active_shift["driver_id"],))
        driver = cur.fetchone()
        cur.execute("SELECT * FROM taxis WHERE id = %s", (active_shift["taxi_id"],))
        taxi = cur.fetchone()
    conn.close()
    return render_template("dashboard.html", driver=driver, taxi=taxi, shift=active_shift, stripe_key=STRIPE_PUBLIC_KEY)


@app.route("/api/login", methods=["POST"])
def api_login():
    tckn = request.form.get("tckn")
    pin = request.form.get("pin")
    conn = get_db_connection()
    with conn.cursor() as cur:
        cur.execute("SELECT * FROM drivers WHERE tckn = %s AND pin_code = %s", (tckn, pin))
        driver = cur.fetchone()
        if not driver:
            conn.close()
            return jsonify({"status": "error", "message": "Hatalı TCKN veya Şifre!"}), 401

        assigned_taxi_id = driver["assigned_taxi_id"]
        if not assigned_taxi_id:
            conn.close()
            return jsonify({"status": "error", "message": "Size atanmış bir araç yok!"}), 403

        cur.execute("SELECT * FROM taxis WHERE id = %s", (assigned_taxi_id,))
        taxi = cur.fetchone()

        cur.execute(
            "UPDATE shifts SET status = 'CLOSED', end_time = CURRENT_TIMESTAMP WHERE taxi_id = %s AND status = 'ACTIVE'",
            (assigned_taxi_id,),
        )
        cur.execute("INSERT INTO shifts (driver_id, taxi_id) VALUES (%s, %s)", (driver["id"], assigned_taxi_id))
    conn.commit()
    conn.close()

    return jsonify({
        "status": "success",
        "redirect": "/dashboard",
        "driver_id": driver["id"],
        "driver_name": driver["name"],
        "taxi_id": taxi["id"],
        "plate": taxi["plate_number"],
    })


@app.route("/api/pos_payment", methods=["POST"])
def api_pos_payment():
    try:
        driver_id = request.form.get("driver_id")
        amount = float(request.form.get("amount"))

        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM drivers WHERE id = %s", (driver_id,))
            driver = cur.fetchone()
            cur.execute(
                "SELECT * FROM shifts WHERE driver_id = %s AND status = 'ACTIVE' ORDER BY id DESC LIMIT 1",
                (driver_id,),
            )
            shift = cur.fetchone()

            shift_id = shift["id"] if shift else 0
            taxi_id = driver["assigned_taxi_id"] if driver else 0

            rate = float(get_setting("commission_rate", "13"))
            service_fee = amount * (rate / 100)
            total_charged = amount + service_fee

            stripe_payment_id = request.form.get("payment_ref", "SOFTPOS_OK")
            payout_status = "COMPLETED"

            cur.execute(
                """
                INSERT INTO transactions (shift_id, driver_id, taxi_id, amount, service_fee, total_charged, stripe_payment_id, payout_status)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (shift_id, driver_id, taxi_id, amount, service_fee, total_charged, stripe_payment_id, payout_status),
            )
            if shift:
                cur.execute("UPDATE shifts SET total_revenue = total_revenue + %s WHERE id = %s", (amount, shift_id))

        conn.commit()
        conn.close()
        return jsonify({"status": "success", "message": "Ödeme Alındı ve İşlendi"})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500


@app.route("/api/payment_history", methods=["GET"])
def api_payment_history():
    try:
        driver_id = request.args.get("driver_id")
        conn = get_db_connection()
        with conn.cursor() as cur:
            if driver_id:
                cur.execute("SELECT * FROM transactions WHERE driver_id = %s ORDER BY id DESC LIMIT 50", (driver_id,))
            else:
                cur.execute("SELECT * FROM transactions ORDER BY id DESC LIMIT 50")
            rows = cur.fetchall()
        conn.close()

        history_list = [
            {
                "id": row["id"],
                "amount": row["amount"],
                "status": row.get("payout_status") or "Tamamlandi",
                "created_at": str(row.get("created_at") or "Tarih Yok"),
            }
            for row in rows
        ]
        return jsonify({"transactions": history_list})
    except Exception as e:
        return jsonify({"error": str(e), "transactions": []})


@app.route("/api/odeme_al", methods=["POST"])
def odeme_al():
    tutar = request.form.get("tutar")
    if not tutar:
        return "Hata: Tutar yok.", 400
    try:
        conn = get_db_connection()
        tarih = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with conn.cursor() as cur:
            cur.execute("INSERT INTO odemeler (tutar, tarih) VALUES (%s, %s)", (tutar, tarih))
        conn.commit()
        conn.close()
        return f"✅ {tutar} TL başarıyla alındı."
    except Exception as e:
        return f"Hata: {str(e)}", 500


@app.route("/api/upload_expense", methods=["POST"])
def upload_expense():
    if "receipt" not in request.files:
        return jsonify({"status": "error", "message": "Dosya yok"})
    file = request.files["receipt"]
    amount = request.form.get("amount")
    expense_type = request.form.get("type")

    conn = get_db_connection()
    with conn.cursor() as cur:
        cur.execute("SELECT * FROM shifts WHERE status = 'ACTIVE' ORDER BY id DESC LIMIT 1")
        shift = cur.fetchone()
        if shift:
            filename = f"rec_{shift['driver_id']}_{int(datetime.now().timestamp())}.jpg"
            filepath = os.path.join(UPLOAD_FOLDER, filename)
            file.save(filepath)
            cur.execute(
                "INSERT INTO expenses (driver_id, taxi_id, amount, image_path, type) VALUES (%s, %s, %s, %s, %s)",
                (shift["driver_id"], shift["taxi_id"], amount, filepath, expense_type),
            )
    conn.commit()
    conn.close()
    return jsonify({"status": "success", "message": "Fiş Yüklendi"})


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", 5000)), debug=False)

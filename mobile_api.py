import os
import uuid
import psycopg2
from psycopg2.extras import RealDictCursor
from functools import wraps
from flask import Blueprint, request, jsonify, current_app
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired
from pricing import calculate_fare
from fraud import check_transaction_risk

mobile_api = Blueprint("mobile_api", __name__)

def get_pg_conn():
    return psycopg2.connect(os.environ["DATABASE_URL"], cursor_factory=RealDictCursor)

def ensure_mobile_columns():
    """App2App için gereken yeni sütunları mevcut transactions tablosuna güvenle ekler."""
    conn = get_pg_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                ALTER TABLE transactions
                ADD COLUMN IF NOT EXISTS conversation_id TEXT UNIQUE,
                ADD COLUMN IF NOT EXISTS iyzico_payment_id TEXT,
                ADD COLUMN IF NOT EXISTS auth_code TEXT,
                ADD COLUMN IF NOT EXISTS status TEXT DEFAULT 'PENDING';
            """)
        conn.commit()
    finally:
        conn.close()

def generate_token(driver_id: int) -> str:
    s = URLSafeTimedSerializer(current_app.secret_key)
    return s.dumps({"driver_id": driver_id}, salt="rotacab-mobile")

def token_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        auth_header = request.headers.get("Authorization", "")
        if not auth_header.startswith("Bearer "):
            return jsonify({"status": "error", "message": "Token eksik."}), 401
        token = auth_header.split(" ", 1)[1]
        s = URLSafeTimedSerializer(current_app.secret_key)
        try:
            payload = s.loads(token, salt="rotacab-mobile", max_age=86400 * 7)
            request.driver_id = payload["driver_id"]
        except (BadSignature, SignatureExpired):
            return jsonify({"status": "error", "message": "Geçersiz veya süresi dolmuş token."}), 401
        return f(*args, **kwargs)
    return decorated

@mobile_api.route("/api/health", methods=["GET"])
def health_check():
    return jsonify({"status": "awake", "service": "rotacab-softpos"}), 200

@mobile_api.route("/api/login", methods=["POST"])
def api_login():
    data = request.get_json(silent=True) or request.form
    tckn = data.get("tckn")
    pin = data.get("pin")

    conn = get_pg_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM drivers WHERE tckn = %s AND pin_code = %s",
                (tckn, pin),
            )
            driver = cur.fetchone()
            if not driver or not driver.get("assigned_taxi_id"):
                return jsonify({"status": "error", "message": "Hatalı giriş veya atanmış araç yok."}), 401

            cur.execute("SELECT * FROM taxis WHERE id = %s", (driver["assigned_taxi_id"],))
            taxi = cur.fetchone()

            cur.execute(
                "UPDATE shifts SET status = 'CLOSED', end_time = NOW() WHERE taxi_id = %s AND status = 'ACTIVE'",
                (taxi["id"],),
            )
            cur.execute(
                "INSERT INTO shifts (driver_id, taxi_id, status) VALUES (%s, %s, 'ACTIVE') RETURNING id",
                (driver["id"], taxi["id"]),
            )
            shift_id = cur.fetchone()["id"]
        conn.commit()
    finally:
        conn.close()

    return jsonify({
        "status": "success",
        "token": generate_token(driver["id"]),
        "driver_id": driver["id"],
        "driver_name": driver["name"],
        "taxi_id": taxi["id"],
        "plate": taxi["plate_number"],
        "shift_id": shift_id,
    })

@mobile_api.route("/api/pos/initiate", methods=["POST"])
@token_required
def pos_initiate():
    data = request.get_json(silent=True) or {}
    try:
        meter_amount = float(data["amount"])
    except (KeyError, ValueError):
        return jsonify({"status": "error", "message": "Geçerli bir tutar giriniz."}), 400

    driver_id = request.driver_id
    conn = get_pg_conn()
    try:
        with conn.cursor() as cur:
            allowed, reason = check_transaction_risk(cur, driver_id, meter_amount)
            if not allowed:
                return jsonify({"status": "blocked", "message": reason}), 403

            fare = calculate_fare(meter_amount)
            cur.execute(
                "SELECT id, taxi_id FROM shifts WHERE driver_id = %s AND status = 'ACTIVE' ORDER BY id DESC LIMIT 1",
                (driver_id,),
            )
            shift = cur.fetchone()

            conversation_id = f"RC-{uuid.uuid4().hex[:12].upper()}"
            cur.execute("""
                INSERT INTO transactions
                (conversation_id, shift_id, driver_id, taxi_id, amount, service_fee, total_charged, status, payout_status)
                VALUES (%s, %s, %s, %s, %s, %s, %s, 'PENDING', 'WAITING')
            """, (
                conversation_id,
                shift["id"] if shift else None,
                driver_id,
                shift["taxi_id"] if shift else None,
                fare["meter_amount"],
                fare["service_fee"],
                fare["total_charged"],
            ))
        conn.commit()
    finally:
        conn.close()

    return jsonify({
        "status": "ready",
        "conversation_id": conversation_id,
        "meter_amount": fare["meter_amount"],
        "service_fee": fare["service_fee"],
        "total_charged": fare["total_charged"],
        "currency": "TRY",
    })

@mobile_api.route("/api/pos/confirm", methods=["POST"])
@token_required
def pos_confirm():
    data = request.get_json(silent=True) or {}
    conversation_id = data.get("conversation_id")
    pos_status = data.get("status")
    iyzico_payment_id = data.get("payment_id")
    auth_code = data.get("auth_code")

    conn = get_pg_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM transactions WHERE conversation_id = %s AND driver_id = %s",
                (conversation_id, request.driver_id),
            )
            tx = cur.fetchone()
            if not tx:
                return jsonify({"status": "error", "message": "İşlem bulunamadı."}), 404

            if pos_status == "SUCCESS":
                cur.execute("""
                    UPDATE transactions
                    SET status = 'PAID', iyzico_payment_id = %s, auth_code = %s, payout_status = 'QUEUED_T0'
                    WHERE conversation_id = %s
                """, (iyzico_payment_id, auth_code, conversation_id))

                if tx["shift_id"]:
                    cur.execute(
                        "UPDATE shifts SET total_revenue = COALESCE(total_revenue, 0) + %s WHERE id = %s",
                        (tx["amount"], tx["shift_id"]),
                    )
            else:
                cur.execute(
                    "UPDATE transactions SET status = 'FAILED' WHERE conversation_id = %s",
                    (conversation_id,),
                )
        conn.commit()
    finally:
        conn.close()

    return jsonify({"status": "ok", "final_state": "PAID" if pos_status == "SUCCESS" else "FAILED"})

@mobile_api.route("/api/payment_history", methods=["GET"])
@token_required
def payment_history():
    conn = get_pg_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT id, conversation_id, amount, service_fee, total_charged, status, payout_status, created_at
                FROM transactions
                WHERE driver_id = %s
                ORDER BY id DESC LIMIT 50
            """, (request.driver_id,))
            rows = cur.fetchall()
    finally:
        conn.close()

    for r in rows:
        if r.get("created_at"):
            r["created_at"] = str(r["created_at"])

    return jsonify({"transactions": rows})

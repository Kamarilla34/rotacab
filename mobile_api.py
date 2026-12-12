import os
import uuid
import psycopg2
from psycopg2.extras import RealDictCursor
from functools import wraps
from flask import Blueprint, request, jsonify, current_app
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired
from pricing import calculate_fare
from fraud import check_transaction_risk
import iyzico_v3

mobile_api = Blueprint("mobile_api", __name__)

def get_pg_conn():
    return psycopg2.connect(os.environ["DATABASE_URL"], cursor_factory=RealDictCursor)

def ensure_mobile_columns():
    conn = get_pg_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                ALTER TABLE drivers
                ADD COLUMN IF NOT EXISTS iyzico_user_id TEXT;

                ALTER TABLE transactions
                ADD COLUMN IF NOT EXISTS conversation_id TEXT UNIQUE,
                ADD COLUMN IF NOT EXISTS iyzico_payment_id TEXT,
                ADD COLUMN IF NOT EXISTS payment_session_token TEXT,
                ADD COLUMN IF NOT EXISTS auth_code TEXT,
                ADD COLUMN IF NOT EXISTS masked_pan TEXT,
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

def _mark_paid_idempotent(cur, tx: dict, auth_code: str | None, masked_pan: str | None):
    """İşlemi yalnızca daha önce PAID değilse günceller ve vardiya cirosuna ekler."""
    if tx.get("status") == "PAID":
        return
    cur.execute("""
        UPDATE transactions
        SET status = 'PAID', auth_code = COALESCE(%s, auth_code),
            masked_pan = COALESCE(%s, masked_pan), payout_status = 'QUEUED_T0'
        WHERE id = %s
    """, (auth_code, masked_pan, tx["id"]))
    if tx.get("shift_id"):
        cur.execute(
            "UPDATE shifts SET total_revenue = COALESCE(total_revenue, 0) + %s WHERE id = %s",
            (tx["amount"], tx["shift_id"]),
        )

@mobile_api.route("/api/health", methods=["GET"])
def health_check():
    return jsonify({"status": "awake", "service": "rotacab-softpos-v3"}), 200

@mobile_api.route("/api/login", methods=["POST"])
def api_login():
    data = request.get_json(silent=True) or request.form
    tckn = data.get("tckn")
    pin = data.get("pin")

    conn = get_pg_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM drivers WHERE tckn = %s AND pin_code = %s", (tckn, pin))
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

            cur.execute("SELECT * FROM drivers WHERE id = %s", (driver_id,))
            driver = cur.fetchone()
            iyzico_user_id = (driver.get("iyzico_user_id") if driver else None) or os.getenv("IYZICO_DEFAULT_USER_ID", "user-1")

            fare = calculate_fare(meter_amount)
            order_id = f"RC-{uuid.uuid4().hex[:12].upper()}"

            # 1. iyzico V3 /payment/init çağrısı
            callback_with_order = f"{iyzico_v3.CALLBACK_URL}?orderId={order_id}"
            try:
                iyzi_res = iyzico_v3.init_payment(
                    user_id=iyzico_user_id,
                    order_id=order_id,
                    amount=fare["total_charged"],
                    callback_url=callback_with_order,
                )
            except Exception as e:
                return jsonify({"status": "error", "message": f"iyzico init hatası: {str(e)}"}), 502

            if iyzi_res.get("status") != "success" or not iyzi_res.get("deepLinkUrl"):
                return jsonify({"status": "error", "message": "iyzico deepLink üretilemedi.", "raw": iyzi_res}), 502

            cur.execute(
                "SELECT id, taxi_id FROM shifts WHERE driver_id = %s AND status = 'ACTIVE' ORDER BY id DESC LIMIT 1",
                (driver_id,),
            )
            shift = cur.fetchone()

            cur.execute("""
                INSERT INTO transactions
                (conversation_id, shift_id, driver_id, taxi_id, amount, service_fee, total_charged,
                 iyzico_payment_id, payment_session_token, status, payout_status)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'PENDING', 'WAITING')
            """, (
                order_id,
                shift["id"] if shift else None,
                driver_id,
                shift["taxi_id"] if shift else None,
                fare["meter_amount"],
                fare["service_fee"],
                fare["total_charged"],
                str(iyzi_res.get("paymentId", "")),
                iyzi_res.get("paymentSessionToken", ""),
            ))
        conn.commit()
    finally:
        conn.close()

    return jsonify({
        "status": "ready",
        "order_id": order_id,
        "payment_id": str(iyzi_res.get("paymentId", "")),
        "deep_link_url": iyzi_res["deepLinkUrl"],
        "meter_amount": fare["meter_amount"],
        "service_fee": fare["service_fee"],
        "total_charged": fare["total_charged"],
        "currency": "TRY",
    })

@mobile_api.route("/api/iyzico/callback", methods=["POST", "GET"])
def iyzico_callback():
    """iyzico'dan dönen şifreli veriyi /crypt/decrypt ile çözüp işlemi günceller."""
    order_id = request.args.get("orderId")
    payload = request.get_json(silent=True) or request.form.to_dict() or request.args.to_dict()
    encrypted_data = payload.get("data")

    if not encrypted_data:
        return jsonify({"status": "error", "message": "Şifreli data eksik."}), 400

    conn = get_pg_conn()
    try:
        with conn.cursor() as cur:
            if order_id:
                cur.execute("SELECT * FROM transactions WHERE conversation_id = %s", (order_id,))
            else:
                cur.execute("SELECT * FROM transactions WHERE status = 'PENDING' ORDER BY id DESC LIMIT 1")
            tx = cur.fetchone()
            if not tx or not tx.get("payment_session_token"):
                return jsonify({"status": "error", "message": "Eşleşen bekleyen işlem bulunamadı."}), 404

            decrypted = iyzico_v3.decrypt_callback(encrypted_data, tx["payment_session_token"])
            op = decrypted.get("inStoreCompleteOperation") or {}
            trn = op.get("transaction") or {}

            approved = (
                trn.get("statusCode") == "Approved"
                or trn.get("responseCodeValue") == "00"
                or (trn.get("receipt") or {}).get("approved") is True
            )

            if approved:
                _mark_paid_idempotent(cur, tx, trn.get("authorizationCode"), trn.get("maskedPan"))
                final_state = "PAID"
            else:
                cur.execute("UPDATE transactions SET status = 'FAILED' WHERE id = %s", (tx["id"],))
                final_state = "FAILED"
        conn.commit()
    finally:
        conn.close()

    return jsonify({"status": "ok", "final_state": final_state}), 200

@mobile_api.route("/api/pos/query", methods=["POST"])
@token_required
def pos_query():
    """Android uygulaması CepPOS'tan geri döndüğünde (onResume) güncel durumu teyit eder."""
    data = request.get_json(silent=True) or {}
    payment_id = data.get("payment_id")
    if not payment_id:
        return jsonify({"status": "error", "message": "payment_id gerekli."}), 400

    conn = get_pg_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM transactions WHERE iyzico_payment_id = %s AND driver_id = %s",
                (str(payment_id), request.driver_id),
            )
            tx = cur.fetchone()
            if not tx:
                return jsonify({"status": "error", "message": "İşlem bulunamadı."}), 404

            iyzi_res = iyzico_v3.query_payment(payment_id)
            detail = iyzi_res.get("transactionDetail") or {}
            approved = (
                detail.get("StatusCode") in ("Approved", "00")
                or detail.get("ResponseCodeValue") == "00"
            )

            if approved:
                _mark_paid_idempotent(cur, tx, detail.get("AuthorizationCode"), detail.get("MaskedPan"))
                final_state = "PAID"
            else:
                final_state = tx["status"]
        conn.commit()
    finally:
        conn.close()

    return jsonify({
        "status": "ok",
        "final_state": final_state,
        "result_text": detail.get("ResultText", ""),
        "amount": tx["total_charged"],
        "meter_amount": tx["amount"],
        "masked_pan": detail.get("MaskedPan"),
    })

@mobile_api.route("/api/pos/refund", methods=["POST"])
@token_required
def pos_refund():
    data = request.get_json(silent=True) or {}
    payment_id = data.get("payment_id")
    refund_price = data.get("refund_price")  # Boş bırakılırsa tam iade

    if not payment_id:
        return jsonify({"status": "error", "message": "payment_id gerekli."}), 400

    conn = get_pg_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT iyzico_user_id FROM drivers WHERE id = %s", (request.driver_id,))
            driver = cur.fetchone()
    finally:
        conn.close()

    iyzico_user_id = (driver.get("iyzico_user_id") if driver else None) or os.getenv("IYZICO_DEFAULT_USER_ID", "user-1")
    iyzi_res = iyzico_v3.refund_payment(iyzico_user_id, payment_id, refund_price)
    return jsonify({
        "status": iyzi_res.get("status", "failure"),
        "deep_link_url": iyzi_res.get("deepLinkUrl"),
        "payment_id": iyzi_res.get("paymentId"),
    })

@mobile_api.route("/api/iyzico/users", methods=["GET"])
def get_iyzico_users():
    """Sandbox/Prod CepPOS kullanıcılarını kontrol etmek için."""
    try:
        return jsonify(iyzico_v3.list_users())
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 502

@mobile_api.route("/api/payment_history", methods=["GET"])
@token_required
def payment_history():
    conn = get_pg_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT id, conversation_id, iyzico_payment_id, amount, service_fee, total_charged,
                       status, payout_status, masked_pan, created_at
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


@mobile_api.route("/api/iyzico/users/create", methods=["POST"])
def create_iyzico_user():
    data = request.get_json(silent=True) or {}
    uid = data.get("userId", "user-1")
    try:
        return jsonify(iyzico_v3.create_user(uid))
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 502

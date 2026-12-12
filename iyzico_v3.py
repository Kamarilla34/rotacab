import os
import requests

BASE_URL = os.getenv("IYZICO_CEPPOS_BASE_URL", "https://sandbox-api.iyzipay.com/v3/in-store").rstrip("/")
API_KEY = os.getenv("IYZICO_API_KEY", "")
SECRET_KEY = os.getenv("IYZICO_SECRET_KEY", "")
MERCHANT_ID = os.getenv("IYZICO_MERCHANT_ID", "")
CALLBACK_URL = os.getenv("IYZICO_CALLBACK_URL", "https://rotacab.com/api/iyzico/callback")

def _headers(include_callback: bool = False, callback_override: str | None = None) -> dict:
    h = {
        "x-api-key": API_KEY,
        "x-secret-key": SECRET_KEY,
        "x-merchant-id": MERCHANT_ID,
        "Content-Type": "application/json",
        "Accept": "*/*",
    }
    if include_callback:
        h["x-callback-url"] = callback_override or CALLBACK_URL
    return h

def list_users(page_number: int = 1, page_count: int = 100) -> dict:
    r = requests.get(
        f"{BASE_URL}/user/list",
        headers=_headers(),
        params={"pageNumber": page_number, "pageCount": page_count},
        timeout=20,
    )
    if not r.ok:
        raise RuntimeError(f"{r.status_code} - {r.text}")
    return r.json()

def create_user(user_id: str) -> dict:
    r = requests.post(
        f"{BASE_URL}/user",
        headers=_headers(),
        json={"userId": user_id},
        timeout=20,
    )
    if not r.ok:
        raise RuntimeError(f"{r.status_code} - {r.text}")
    return r.json()

def init_payment(user_id: str, order_id: str, amount: float, callback_url: str | None = None) -> dict:
    r = requests.post(
        f"{BASE_URL}/payment/init",
        headers=_headers(include_callback=True, callback_override=callback_url),
        json={
            "userId": user_id,
            "orderId": order_id,
            "amount": round(float(amount), 2),
        },
        timeout=25,
    )
    if not r.ok:
        raise RuntimeError(f"{r.status_code} - {r.text}")
    return r.json()

def decrypt_callback(encrypted_data: str, payment_session_token: str) -> dict:
    r = requests.post(
        f"{BASE_URL}/crypt/decrypt",
        headers=_headers(),
        json={
            "data": encrypted_data,
            "paymentSessionToken": payment_session_token,
        },
        timeout=20,
    )
    if not r.ok:
        raise RuntimeError(f"{r.status_code} - {r.text}")
    return r.json()

def query_payment(payment_id: str | int) -> dict:
    r = requests.post(
        f"{BASE_URL}/payment/query",
        headers=_headers(),
        params={"paymentId": payment_id},
        timeout=20,
    )
    if not r.ok:
        raise RuntimeError(f"{r.status_code} - {r.text}")
    return r.json()

def refund_payment(user_id: str, payment_id: str | int, refund_price: float | None = None) -> dict:
    payload = {"userId": user_id, "paymentId": str(payment_id)}
    if refund_price is not None:
        payload["refundPrice"] = round(float(refund_price), 2)
    r = requests.post(
        f"{BASE_URL}/payment/refund",
        headers=_headers(include_callback=True),
        json=payload,
        timeout=25,
    )
    if not r.ok:
        raise RuntimeError(f"{r.status_code} - {r.text}")
    return r.json()

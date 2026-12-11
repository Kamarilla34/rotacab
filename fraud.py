from datetime import datetime, timedelta

MAX_SINGLE_TX = 5000.0
NIGHT_MAX_TX = 2000.0
MAX_TX_PER_10_MIN = 3

def check_transaction_risk(cur, driver_id: int, amount: float) -> tuple[bool, str]:
    if amount > MAX_SINGLE_TX:
        return False, "Tek seferlik işlem limiti aşıldı."

    hour = datetime.utcnow().hour + 3  # TR saati (UTC+3)
    if 1 <= (hour % 24) <= 5 and amount > NIGHT_MAX_TX:
        return False, "Gece güvenlik limiti aşıldı."

    ten_min_ago = datetime.utcnow() - timedelta(minutes=10)
    cur.execute(
        "SELECT COUNT(*) AS cnt FROM transactions WHERE driver_id = %s AND created_at >= %s",
        (driver_id, ten_min_ago),
    )
    row = cur.fetchone()
    recent_count = row["cnt"] if isinstance(row, dict) else row[0]

    if recent_count >= MAX_TX_PER_10_MIN:
        return False, "Kısa sürede çok fazla işlem denemesi (Velocity limit)."

    return True, "OK"

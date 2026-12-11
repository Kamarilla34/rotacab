def calculate_fare(meter_amount: float) -> dict:
    if meter_amount <= 0:
        raise ValueError("Tutar 0'dan büyük olmalıdır.")

    if meter_amount <= 300:
        service_fee = 15.0
    elif meter_amount <= 700:
        service_fee = 30.0
    else:
        service_fee = 50.0

    return {
        "meter_amount": round(meter_amount, 2),
        "service_fee": service_fee,
        "total_charged": round(meter_amount + service_fee, 2),
    }

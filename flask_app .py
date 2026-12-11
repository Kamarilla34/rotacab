from flask import request, jsonify
import sqlite3
from datetime import datetime

# --- 1. ASIL SİSTEMİ ÇAĞIR ---
# beyin.py içindeki 'app' nesnesini (patronu) buraya getiriyoruz.
from beyin import app

# Veritabanı Yolu
DB_FILE = "/home/kamarilla/mysite/taksipos.db"

# --- 2. ÖDEME ALMA FONKSİYONU ---
@app.route('/api/odeme_al', methods=['POST'])
def odeme_al_yeni():
    tutar = request.form.get('tutar')
    if tutar:
        try:
            conn = sqlite3.connect(DB_FILE)
            c = conn.cursor()
            # Tablo yoksa oluştur
            c.execute('''CREATE TABLE IF NOT EXISTS odemeler
                         (id INTEGER PRIMARY KEY AUTOINCREMENT,
                          tutar TEXT,
                          tarih TEXT)''')

            tarih = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            c.execute("INSERT INTO odemeler (tutar, tarih) VALUES (?, ?)", (tutar, tarih))
            conn.commit()
            conn.close()
            return f"✅ {tutar} TL başarıyla alındı."
        except Exception as e:
            return f"Hata: {str(e)}"
    return "Hata: Tutar yok."

# --- 3. GEÇMİŞ İŞLEMLER FONKSİYONU (Düzeltildi) ---
# Android uygulaması bu adrese istek atıyor: /api/payment_history
@app.route('/api/payment_history', methods=['GET'])
def api_payment_history():
    try:
        conn = sqlite3.connect(DB_FILE)
        conn.row_factory = sqlite3.Row # Sütun isimleriyle veriyi almak için
        c = conn.cursor()

        # Eğer tablo henüz yoksa hata vermesin diye kontrol
        c.execute('''CREATE TABLE IF NOT EXISTS odemeler
                     (id INTEGER PRIMARY KEY AUTOINCREMENT,
                      tutar TEXT,
                      tarih TEXT)''')

        # Son 50 işlemi çek (En yeniden eskiye)
        # NOT: Senin ödeme fonksiyonun 'odemeler' tablosunu kullanıyor, o yüzden oradan çekiyoruz.
        rows = c.execute("SELECT * FROM odemeler ORDER BY id DESC LIMIT 50").fetchall()
        conn.close()

        history_list = []
        for row in rows:
            history_list.append({
                "id": row['id'],
                "amount": row['tutar'], # Veritabanında sütun adı 'tutar'
                "status": "Basarili",   # Durum sütunu olmadığı için varsayılan
                "created_at": row['tarih'] # Veritabanında sütun adı 'tarih'
            })

        # Android'in beklediği JSON formatında döndür
        return jsonify({"transactions": history_list})

    except Exception as e:
        return jsonify({"error": str(e), "transactions": []})
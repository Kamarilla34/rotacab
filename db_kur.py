import sqlite3
import os

DB_NAME = "taksi_sistemi.db"

def init_database():
    # Eski varsa sil (Temiz başlangıç)
    if os.path.exists(DB_NAME):
        os.remove(DB_NAME)
        print("Eski veritabanı silindi.")

    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()

    print("Tablolar oluşturuluyor...")

    # 1. Taksiler
    c.execute('''CREATE TABLE Taxis (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        plate_number TEXT UNIQUE,
        owner_name TEXT,
        owner_iban TEXT,
        owner_tax_id TEXT
    )''')

   # 2. Şoförler (Stripe ID Eklendi)
    c.execute('''CREATE TABLE Drivers (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        pin_code TEXT UNIQUE,
        name TEXT,
        iban TEXT,
        stripe_id TEXT,  -- YENİ SÜTUN
        phone TEXT,
        is_active BOOLEAN DEFAULT 1
    )''')

    # 3. Vardiyalar
    c.execute('''CREATE TABLE Shifts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        driver_id INTEGER,
        taxi_id INTEGER,
        start_time TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        end_time TIMESTAMP,
        total_revenue DECIMAL(10, 2) DEFAULT 0,
        status TEXT DEFAULT 'ACTIVE'
    )''')

    # 4. İşlemler (Senin hatanın kaynağı burasıydı)
    c.execute('''CREATE TABLE Transactions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        shift_id INTEGER,
        driver_id INTEGER,
        taxi_id INTEGER,
        amount DECIMAL(10, 2),
        service_fee DECIMAL(10, 2),
        total_charged DECIMAL(10, 2),
        payout_status TEXT DEFAULT 'PENDING',
        stripe_payment_id TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )''')

    # 5. Giderler
    c.execute('''CREATE TABLE Expenses (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        driver_id INTEGER,
        taxi_id INTEGER,
        amount DECIMAL(10, 2),
        image_path TEXT,
        type TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )''')

    # 6. Admin/Ayarlar
    c.execute("CREATE TABLE Settings (key TEXT PRIMARY KEY, value TEXT)")

    # --- TEST VERİLERİ (Hemen giriş yapabilmen için) ---
    print("Test verileri ekleniyor...")

    # Taksi Ekle
    c.execute("INSERT INTO Taxis (plate_number, owner_name) VALUES ('34 TBC 99', 'Hacı Amca')")

    # Şoför Ekle (PIN: 1234)
    c.execute("INSERT INTO Drivers (pin_code, name, iban) VALUES ('1234', 'Test Şoförü Ali', 'TR123456...')")

    conn.commit()
    conn.close()
    print("✅ BAŞARILI! 'taksi_sistemi.db' dosyası oluşturuldu.")

if __name__ == '__main__':
    init_database()
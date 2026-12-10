#!/usr/bin/env python3
"""Seed data SIKASIR-ERP — dijalankan otomatis saat database kosong,
atau manual: python3 seed.py [path-db]
Data realistis Bahasa Indonesia: toko kelontong — 5 kategori, 15 produk,
5 pelanggan member, 5 transaksi contoh (8–10 Des 2026) + 1 retur contoh.
"""
import os
import sqlite3
import sys

BASE = os.path.dirname(os.path.abspath(__file__))


def seed(db_path=None):
    db_path = db_path or os.environ.get("SIKASIR_DB", os.path.join(BASE, "sikasir.db"))
    # Import di sini untuk menghindari sirkular saat app.py mengimpor seed.
    from app import hash_password, audit, proses_transaksi, proses_retur

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    with open(os.path.join(BASE, "schema.sql"), encoding="utf-8") as f:
        conn.executescript(f.read())

    if conn.execute("SELECT COUNT(id) AS c FROM users").fetchone()["c"] > 0:
        conn.close()
        return False

    def buat_user(username, password, nama, peran):
        h, s = hash_password(password)
        cur = conn.execute(
            "INSERT INTO users (username, password_hash, salt, nama, peran) VALUES (?,?,?,?,?)",
            (username, h, s, nama, peran))
        return cur.lastrowid

    kat = {}
    for nama in ["Sembako", "Minuman", "Makanan Ringan", "Perawatan", "Rumah Tangga"]:
        kat[nama] = conn.execute(
            "INSERT INTO kategori (nama) VALUES (?)", (nama,)).lastrowid

    # (sku, barcode, nama, kategori, harga_beli, harga_jual, stok, stok_minimum)
    produk_data = [
        ("BR001", "8991001000011", "Beras Premium 5 kg", "Sembako", 58000, 68000, 40, 10),
        ("BR002", "8991001000012", "Minyak Goreng 2 L", "Sembako", 38000, 45000, 35, 8),
        ("BR003", "8991001000013", "Gula Pasir 1 kg", "Sembako", 16000, 18500, 50, 10),
        ("BR004", "8991001000014", "Kopi Bubuk 165 g", "Minuman", 14000, 17000, 28, 6),
        ("BR005", "8991001000015", "Teh Celup isi 25", "Minuman", 9000, 11500, 45, 10),
        ("BR006", "8991001000016", "Mie Instan Goreng", "Sembako", 2800, 3500, 120, 30),
        ("BR007", "8991001000017", "Susu UHT Cokelat 1 L", "Minuman", 17000, 20000, 24, 6),
        ("BR008", "8991001000018", "Air Mineral 600 ml", "Minuman", 3000, 4000, 96, 24),
        ("BR009", "8991001000019", "Sabun Mandi Batang", "Perawatan", 4500, 6000, 60, 12),
        ("BR010", "8991001000020", "Shampo Sachet isi 12", "Perawatan", 11000, 14000, 33, 8),
        ("BR011", "8991001000021", "Pasta Gigi 150 g", "Perawatan", 18000, 22000, 26, 6),
        ("BR012", "8991001000022", "Deterjen Bubuk 800 g", "Rumah Tangga", 19000, 23500, 30, 6),
        ("BR013", "8991001000023", "Roti Tawar", "Makanan Ringan", 13000, 16000, 18, 5),
        ("BR014", "8991001000024", "Telur Ayam 1 kg", "Sembako", 24000, 28000, 22, 5),
        ("BR015", "8991001000025", "Biskuit Cokelat 200 g", "Makanan Ringan", 9000, 11500, 5, 10),
    ]
    prod_id = {}
    for sku, barcode, nama, k, beli, jual, stok, smin in produk_data:
        prod_id[sku] = conn.execute(
            "INSERT INTO produk (sku, barcode, nama, kategori_id, harga_beli, "
            "harga_jual, stok, stok_minimum) VALUES (?,?,?,?,?,?,?,?)",
            (sku, barcode, nama, kat[k], beli, jual, stok, smin)).lastrowid
    conn.commit()

    # (nama, telepon, poin awal)
    pelanggan_data = [
        ("Budi Santoso", "0812-1000-0001", 12),
        ("Sari Wulandari", "0812-1000-0002", 8),
        ("Agus Prasetyo", "0812-1000-0003", 0),
        ("Dewi Lestari", "0812-1000-0004", 25),
        ("Rina Marlina", "0812-1000-0005", 3),
    ]
    pel_id = {}
    for nama, telp, poin in pelanggan_data:
        pel_id[nama] = conn.execute(
            "INSERT INTO pelanggan (nama, telepon, poin) VALUES (?,?,?)",
            (nama, telp, poin)).lastrowid

    admin_id = buat_user("admin", "admin123", "Admin Toko", "admin")
    buat_user("manajer", "manajer123", "Manajer Toko", "manajer")
    kasir_id = buat_user("kasir", "kasir123", "Kasir Toko", "kasir")
    conn.commit()

    def item(sku, jumlah, diskon=0):
        return {"produk_id": prod_id[sku], "jumlah": jumlah, "diskon_persen": diskon}

    # Transaksi contoh. Harga & PPN dihitung fungsi yang sama dengan API.
    # A — hari ini, member Budi, tunai.
    proses_transaksi(conn, kasir_id,
                     [item("BR001", 1), item("BR002", 2), item("BR006", 5)],
                     "tunai", 250000, 0, pel_id["Budi Santoso"], "2026-12-10")
    # B — hari ini, tanpa member, QRIS.
    proses_transaksi(conn, kasir_id,
                     [item("BR006", 10), item("BR008", 12)],
                     "qris", 0, 0, None, "2026-12-10")
    # C — 9 Des, member Sari, diskon transaksi 10%, kartu.
    proses_transaksi(conn, kasir_id,
                     [item("BR004", 2), item("BR005", 3), item("BR003", 1)],
                     "kartu", 0, 10, pel_id["Sari Wulandari"], "2026-12-09")
    # D — 8 Des, tunai.
    proses_transaksi(conn, kasir_id,
                     [item("BR007", 2), item("BR013", 1), item("BR014", 1)],
                     "tunai", 100000, 0, None, "2026-12-08")
    # E — 9 Des, akan diretur sebagian (1 sabun kemasan rusak).
    trx_e = proses_transaksi(conn, kasir_id,
                             [item("BR009", 3), item("BR010", 1), item("BR011", 1)],
                             "tunai", 100000, 0, None, "2026-12-09")
    row = conn.execute(
        "SELECT id FROM transaksi_item WHERE transaksi_id=? AND nama_produk LIKE 'Sabun%'",
        (trx_e["id"],)).fetchone()
    proses_retur(conn, kasir_id, trx_e["id"],
                 [{"transaksi_item_id": row["id"], "jumlah": 1}],
                 "Sabun kemasan rusak")

    audit(conn, admin_id, "seed", "sistem", None, "Seed data awal SIKASIR-ERP")
    conn.commit()
    conn.close()
    return True


if __name__ == "__main__":
    path = sys.argv[1] if len(sys.argv) > 1 else None
    print("Seed selesai." if seed(path) else "Database sudah berisi data, seed dilewati.")

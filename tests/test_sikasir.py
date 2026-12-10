"""Test SIKASIR-ERP — unittest stdlib, menjalankan server sungguhan di port acak
dengan database SQLite sementara."""
import datetime
import http.cookiejar
import json
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
import urllib.request
import urllib.error
import uuid

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

TMP = tempfile.mkdtemp(prefix="sikasir-test-")
os.environ["SIKASIR_DB"] = os.path.join(TMP, "test.db")

import app as sikasir  # noqa: E402


def buat_klien():
    cj = http.cookiejar.CookieJar()
    return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))


class Klien:
    def __init__(self):
        self.opener = buat_klien()

    def panggil(self, metode, path, data=None):
        url = f"http://127.0.0.1:{PORT}{path}"
        body = json.dumps(data).encode() if data is not None else None
        req = urllib.request.Request(url, data=body, method=metode,
                                     headers={"Content-Type": "application/json"})
        try:
            with self.opener.open(req) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()

    def json(self, metode, path, data=None):
        status, teks = self.panggil(metode, path, data)
        return status, json.loads(teks) if teks.strip().startswith("{") else teks


PORT = None
SERVER = None


def setUpModule():
    global PORT, SERVER
    sikasir.init_db()
    SERVER = sikasir.ThreadingHTTPServer(("127.0.0.1", 0), sikasir.Handler)
    PORT = SERVER.server_address[1]
    threading.Thread(target=SERVER.serve_forever, daemon=True).start()


def tearDownModule():
    if SERVER:
        SERVER.shutdown()


def login(username, password):
    k = Klien()
    status, hasil = k.json("POST", "/api/login", {"username": username, "password": password})
    return k, status, hasil


def db():
    conn = sqlite3.connect(os.environ["SIKASIR_DB"])
    conn.row_factory = sqlite3.Row
    return conn


def sku_unik(prefix="TST"):
    return prefix + uuid.uuid4().hex[:8].upper()


def buat_produk(k, harga_jual=10000, harga_beli=8000, stok=50, kategori_id=1):
    """Buat produk uji via API manajer; kembalikan dict produk (dengan id)."""
    sku = sku_unik()
    status, hasil = k.json("POST", "/api/produk", {
        "sku": sku, "barcode": "899" + uuid.uuid4().hex[:10],
        "nama": "Produk Uji " + sku, "kategori_id": kategori_id,
        "harga_beli": harga_beli, "harga_jual": harga_jual,
        "stok": stok, "stok_minimum": 2})
    assert status == 201, hasil
    return {"id": hasil["id"], "sku": sku, "harga_jual": harga_jual, "stok": stok}


def stok_produk(produk_id):
    conn = db()
    row = conn.execute("SELECT stok FROM produk WHERE id=?", (produk_id,)).fetchone()
    conn.close()
    return row["stok"]


def buat_transaksi_api(k, items, metode="tunai", dibayar=0, diskon=0, pelanggan_id=None):
    body = {"items": items, "metode": metode, "dibayar": dibayar,
            "diskon_transaksi_persen": diskon}
    if pelanggan_id:
        body["pelanggan_id"] = pelanggan_id
    return k.json("POST", "/api/transaksi", body)


class TestLogin(unittest.TestCase):
    def test_login_admin_benar(self):
        _, status, hasil = login("admin", "admin123")
        self.assertEqual(status, 200)
        self.assertEqual(hasil["user"]["peran"], "admin")

    def test_login_manajer_benar(self):
        _, status, hasil = login("manajer", "manajer123")
        self.assertEqual(status, 200)
        self.assertEqual(hasil["user"]["peran"], "manajer")

    def test_login_kasir_benar(self):
        _, status, hasil = login("kasir", "kasir123")
        self.assertEqual(status, 200)
        self.assertEqual(hasil["user"]["peran"], "kasir")

    def test_login_salah_ditolak(self):
        _, status, hasil = login("admin", "password-salah")
        self.assertEqual(status, 401)
        self.assertIn("salah", hasil["error"])

    def test_tanpa_login_ditolak(self):
        k = Klien()
        status, _ = k.json("GET", "/api/produk")
        self.assertEqual(status, 401)


class TestProduk(unittest.TestCase):
    def setUp(self):
        self.manajer, _, _ = login("manajer", "manajer123")
        self.kasir, _, _ = login("kasir", "kasir123")

    def test_manajer_buat_produk(self):
        p = buat_produk(self.manajer)
        self.assertGreater(p["id"], 0)

    def test_kasir_tidak_boleh_tambah_produk(self):
        status, hasil = self.kasir.json("POST", "/api/produk", {
            "sku": sku_unik(), "barcode": "899" + uuid.uuid4().hex[:10],
            "nama": "Produk Kasir", "kategori_id": 1, "harga_beli": 1000,
            "harga_jual": 2000, "stok": 5, "stok_minimum": 1})
        self.assertEqual(status, 403)

    def test_kasir_tidak_boleh_hapus_produk(self):
        p = buat_produk(self.manajer)
        status, hasil = self.kasir.json("DELETE", f"/api/produk/{p['id']}")
        self.assertEqual(status, 403)

    def test_harga_jual_di_bawah_beli_ditolak(self):
        status, hasil = self.manajer.json("POST", "/api/produk", {
            "sku": sku_unik(), "barcode": "899" + uuid.uuid4().hex[:10],
            "nama": "Produk Rugi", "kategori_id": 1, "harga_beli": 10000,
            "harga_jual": 9000, "stok": 5, "stok_minimum": 1})
        self.assertEqual(status, 400)
        self.assertIn("harga beli", hasil["error"])

    def test_sku_duplikat_ditolak(self):
        p = buat_produk(self.manajer)
        status, hasil = self.manajer.json("POST", "/api/produk", {
            "sku": p["sku"], "barcode": "899" + uuid.uuid4().hex[:10],
            "nama": "Duplikat SKU", "kategori_id": 1, "harga_beli": 1000,
            "harga_jual": 2000, "stok": 5, "stok_minimum": 1})
        self.assertEqual(status, 409)

    def test_paginasi_produk(self):
        status, hasil = self.manajer.json("GET", "/api/produk?limit=5&offset=0")
        self.assertEqual(status, 200)
        self.assertEqual(len(hasil["data"]), 5)
        self.assertGreaterEqual(hasil["total"], 15)
        status2, hasil2 = self.manajer.json("GET", "/api/produk?limit=5&offset=5")
        self.assertNotEqual(hasil["data"][0]["id"], hasil2["data"][0]["id"])

    def test_stok_menipis_terdaftar(self):
        status, hasil = self.manajer.json("GET", "/api/produk?stok_menipis=1&limit=50")
        self.assertEqual(status, 200)
        self.assertTrue(any(r["sku"] == "BR015" for r in hasil["data"]))


class TestPelanggan(unittest.TestCase):
    def setUp(self):
        self.kasir, _, _ = login("kasir", "kasir123")

    def test_buat_pelanggan(self):
        telp = "08" + uuid.uuid4().hex[:10]
        status, hasil = self.kasir.json("POST", "/api/pelanggan",
                                        {"nama": "Pelanggan Uji", "telepon": telp})
        self.assertEqual(status, 201)
        self.assertGreater(hasil["id"], 0)

    def test_telepon_duplikat_ditolak(self):
        status, hasil = self.kasir.json("POST", "/api/pelanggan",
                                        {"nama": "Duplikat", "telepon": "0812-1000-0001"})
        self.assertEqual(status, 409)


class TestTransaksi(unittest.TestCase):
    def setUp(self):
        self.kasir, _, _ = login("kasir", "kasir123")
        self.manajer, _, _ = login("manajer", "manajer123")

    def test_hitung_total_diskon_dan_ppn(self):
        # Harga 10.000 x 2, diskon item 10%, diskon transaksi 10%, tanpa member.
        # Subtotal 20.000 - diskon item 2.000 = 18.000; diskon transaksi 1.800
        # -> 16.200; PPN 11% = 1.782; total 17.982.
        p = buat_produk(self.manajer, harga_jual=10000)
        status, hasil = buat_transaksi_api(
            self.kasir, [{"produk_id": p["id"], "jumlah": 2, "diskon_persen": 10}],
            "tunai", 20000, diskon=10)
        self.assertEqual(status, 201, hasil)
        self.assertEqual(hasil["subtotal"], 20000)
        self.assertEqual(hasil["diskon_item"], 2000)
        self.assertEqual(hasil["diskon_transaksi"], 1800)
        self.assertEqual(hasil["diskon_member"], 0)
        self.assertEqual(hasil["ppn"], 1782)
        self.assertEqual(hasil["total"], 17982)

    def test_stok_berkurang_setelah_transaksi(self):
        p = buat_produk(self.manajer, stok=10)
        status, _ = buat_transaksi_api(
            self.kasir, [{"produk_id": p["id"], "jumlah": 3}], "qris", 0)
        self.assertEqual(status, 201)
        self.assertEqual(stok_produk(p["id"]), 7)

    def test_stok_tidak_cukup_ditolak_dan_tidak_berubah(self):
        p = buat_produk(self.manajer, stok=2)
        status, hasil = buat_transaksi_api(
            self.kasir, [{"produk_id": p["id"], "jumlah": 5}], "qris", 0)
        self.assertEqual(status, 400)
        self.assertIn("Stok", hasil["error"])
        self.assertEqual(stok_produk(p["id"]), 2)

    def test_bayar_tunai_kurang_ditolak(self):
        p = buat_produk(self.manajer, harga_jual=10000)
        # Total = 10.000 + PPN 1.100 = 11.100; bayar 10.000 kurang.
        status, hasil = buat_transaksi_api(
            self.kasir, [{"produk_id": p["id"], "jumlah": 1}], "tunai", 10000)
        self.assertEqual(status, 400)
        self.assertIn("kurang", hasil["error"])

    def test_kembalian_dihitung_benar(self):
        p = buat_produk(self.manajer, harga_jual=10000)
        status, hasil = buat_transaksi_api(
            self.kasir, [{"produk_id": p["id"], "jumlah": 2}], "tunai", 50000)
        self.assertEqual(status, 201)
        self.assertEqual(hasil["total"], 22200)
        self.assertEqual(hasil["kembalian"], 27800)

    def test_diskon_transaksi_lebih_30_ditolak(self):
        p = buat_produk(self.manajer)
        status, hasil = buat_transaksi_api(
            self.kasir, [{"produk_id": p["id"], "jumlah": 1}], "qris", 0, diskon=31)
        self.assertEqual(status, 400)
        self.assertIn("30", hasil["error"])

    def test_diskon_item_lebih_30_ditolak(self):
        p = buat_produk(self.manajer)
        status, hasil = buat_transaksi_api(
            self.kasir, [{"produk_id": p["id"], "jumlah": 1, "diskon_persen": 50}],
            "qris", 0)
        self.assertEqual(status, 400)

    def test_diskon_member_5_persen(self):
        p = buat_produk(self.manajer, harga_jual=10000)
        conn = db()
        pel = conn.execute("SELECT id FROM pelanggan WHERE telepon='0812-1000-0001'").fetchone()
        conn.close()
        status, hasil = buat_transaksi_api(
            self.kasir, [{"produk_id": p["id"], "jumlah": 1}], "qris", 0,
            pelanggan_id=pel["id"])
        self.assertEqual(status, 201)
        # Subtotal 10.000, diskon member 500, dasar 9.500, PPN 1.045, total 10.545.
        self.assertEqual(hasil["diskon_member"], 500)
        self.assertEqual(hasil["ppn"], 1045)
        self.assertEqual(hasil["total"], 10545)

    def test_nomor_struk_unik_dan_format(self):
        p = buat_produk(self.manajer)
        _, h1 = buat_transaksi_api(
            self.kasir, [{"produk_id": p["id"], "jumlah": 1}], "qris", 0)
        _, h2 = buat_transaksi_api(
            self.kasir, [{"produk_id": p["id"], "jumlah": 1}], "qris", 0)
        self.assertNotEqual(h1["nomor_struk"], h2["nomor_struk"])
        hari = datetime.date.today().strftime("%Y%m%d")
        self.assertTrue(h1["nomor_struk"].startswith(f"SIK-{hari}-"))
        self.assertTrue(h2["nomor_struk"].startswith(f"SIK-{hari}-"))

    def test_poin_member_bertambah(self):
        p = buat_produk(self.manajer, harga_jual=10000)
        conn = db()
        pel = conn.execute("SELECT id, poin FROM pelanggan WHERE telepon='0812-1000-0002'").fetchone()
        poin_awal = pel["poin"]
        conn.close()
        status, hasil = buat_transaksi_api(
            self.kasir, [{"produk_id": p["id"], "jumlah": 2}], "qris", 0,
            pelanggan_id=pel["id"])
        self.assertEqual(status, 201)
        conn = db()
        poin_akhir = conn.execute(
            "SELECT poin FROM pelanggan WHERE id=?", (pel["id"],)).fetchone()["poin"]
        conn.close()
        # Total 22.200 -> 2 poin (per Rp10.000), plus diskon member tidak mengubah
        # aturan poin: poin dihitung dari total setelah PPN.
        self.assertEqual(poin_akhir, poin_awal + 2)


class TestRetur(unittest.TestCase):
    def setUp(self):
        self.kasir, _, _ = login("kasir", "kasir123")
        self.manajer, _, _ = login("manajer", "manajer123")

    def _transaksi(self, jumlah=3, harga=10000):
        p = buat_produk(self.manajer, harga_jual=harga, stok=20)
        status, hasil = buat_transaksi_api(
            self.kasir, [{"produk_id": p["id"], "jumlah": jumlah}], "tunai", 100000)
        self.assertEqual(status, 201, hasil)
        s2, det = self.kasir.json("GET", f"/api/transaksi/{hasil['id']}")
        self.assertEqual(s2, 200)
        return hasil, det, p

    def test_retur_mengembalikan_stok_dan_refund(self):
        hasil, det, p = self._transaksi(jumlah=3)
        item_id = det["items"][0]["id"]
        status, r = self.kasir.json("POST", "/api/retur", {
            "transaksi_id": hasil["id"],
            "items": [{"transaksi_item_id": item_id, "jumlah": 2}],
            "alasan": "Barang cacat"})
        self.assertEqual(status, 201, r)
        # 2 x 10.000 = 20.000 + PPN 2.200 = 22.200.
        self.assertEqual(r["total_refund"], 22200)
        self.assertFalse(r["transaksi_dibatalkan"])
        self.assertEqual(stok_produk(p["id"]), 19)  # 20 - 3 + 2

    def test_retur_lebih_7_hari_ditolak(self):
        conn = db()
        kasir_id = conn.execute("SELECT id FROM users WHERE username='kasir'").fetchone()["id"]
        conn.close()
        p = buat_produk(self.manajer, harga_jual=10000, stok=20)
        lama = (datetime.date.today() - datetime.timedelta(days=8)).isoformat()
        conn = sikasir.connect()
        hasil = sikasir.proses_transaksi(
            conn, kasir_id, [{"produk_id": p["id"], "jumlah": 1}],
            "tunai", 20000, 0, None, lama)
        conn.close()
        s2, det = self.kasir.json("GET", f"/api/transaksi/{hasil['id']}")
        item_id = det["items"][0]["id"]
        status, r = self.kasir.json("POST", "/api/retur", {
            "transaksi_id": hasil["id"],
            "items": [{"transaksi_item_id": item_id, "jumlah": 1}],
            "alasan": "Terlambat"})
        self.assertEqual(status, 400)
        self.assertIn("7 hari", r["error"])

    def test_retur_penuh_membatalkan_transaksi(self):
        hasil, det, p = self._transaksi(jumlah=2)
        item_id = det["items"][0]["id"]
        status, r = self.kasir.json("POST", "/api/retur", {
            "transaksi_id": hasil["id"],
            "items": [{"transaksi_item_id": item_id, "jumlah": 2}],
            "alasan": "Pelanggan berubah pikiran"})
        self.assertEqual(status, 201, r)
        self.assertTrue(r["transaksi_dibatalkan"])
        s2, det2 = self.kasir.json("GET", f"/api/transaksi/{hasil['id']}")
        self.assertEqual(det2["status"], "dibatalkan")
        self.assertEqual(stok_produk(p["id"]), 20)

    def test_retur_melebihi_sisa_ditolak(self):
        hasil, det, p = self._transaksi(jumlah=3)
        item_id = det["items"][0]["id"]
        s1, _ = self.kasir.json("POST", "/api/retur", {
            "transaksi_id": hasil["id"],
            "items": [{"transaksi_item_id": item_id, "jumlah": 2}], "alasan": "Rusak"})
        self.assertEqual(s1, 201)
        status, r = self.kasir.json("POST", "/api/retur", {
            "transaksi_id": hasil["id"],
            "items": [{"transaksi_item_id": item_id, "jumlah": 2}], "alasan": "Lagi"})
        self.assertEqual(status, 400)
        self.assertIn("tersisa 1", r["error"])


class TestShift(unittest.TestCase):
    def setUp(self):
        self.kasir, _, _ = login("kasir", "kasir123")
        self.manajer, _, _ = login("manajer", "manajer123")
        # Bersihkan shift terbuka sisa pengujian lain (langsung di DB uji).
        conn = db()
        conn.execute("UPDATE transaksi SET shift_id=NULL WHERE shift_id IN "
                     "(SELECT id FROM shift WHERE status='buka')")
        conn.execute("UPDATE retur SET shift_id=NULL WHERE shift_id IN "
                     "(SELECT id FROM shift WHERE status='buka')")
        conn.execute("DELETE FROM shift WHERE status='buka'")
        conn.commit()
        conn.close()

    def _buka(self, kas_awal):
        status, hasil = self.kasir.json("POST", "/api/shift/buka", {"kas_awal": kas_awal})
        self.assertEqual(status, 201, hasil)
        return hasil

    def test_01_tutup_tanpa_shift_ditolak(self):
        status, hasil = self.kasir.json("POST", "/api/shift/tutup", {"kas_akhir": 0})
        self.assertEqual(status, 400)

    def test_02_buka_shift_ganda_ditolak(self):
        self._buka(50000)
        status, hasil = self.kasir.json("POST", "/api/shift/buka", {"kas_awal": 50000})
        self.assertEqual(status, 400)
        self.kasir.json("POST", "/api/shift/tutup", {"kas_akhir": 50000})

    def test_03_selisih_nol_saat_kas_pas(self):
        self._buka(50000)
        p = buat_produk(self.manajer, harga_jual=10000, stok=20)
        status, trx = buat_transaksi_api(
            self.kasir, [{"produk_id": p["id"], "jumlah": 2}], "tunai", 50000)
        self.assertEqual(status, 201)
        # Kas diharapkan = 50.000 + 22.200 = 72.200.
        status, hasil = self.kasir.json("POST", "/api/shift/tutup", {"kas_akhir": 72200})
        self.assertEqual(status, 200, hasil)
        self.assertEqual(hasil["tunai_tercatat"], 72200)
        self.assertEqual(hasil["selisih"], 0)
        self.assertEqual(hasil["selisih_besar"], 0)

    def test_04_selisih_besar_ditandai(self):
        self._buka(100000)
        p = buat_produk(self.manajer, harga_jual=10000, stok=20)
        status, trx = buat_transaksi_api(
            self.kasir, [{"produk_id": p["id"], "jumlah": 2}], "tunai", 50000)
        self.assertEqual(status, 201)
        # Kas diharapkan 122.200; kas akhir 142.200 -> selisih +20.000.
        status, hasil = self.kasir.json("POST", "/api/shift/tutup", {"kas_akhir": 142200})
        self.assertEqual(status, 200, hasil)
        self.assertEqual(hasil["selisih"], 20000)
        self.assertEqual(hasil["selisih_besar"], 1)


class TestDashboardEksporAudit(unittest.TestCase):
    def setUp(self):
        self.admin, _, _ = login("admin", "admin123")
        self.kasir, _, _ = login("kasir", "kasir123")

    def test_dashboard_kpi(self):
        status, d = self.admin.json("GET", "/api/dashboard")
        self.assertEqual(status, 200)
        # Seed: 2 transaksi hari ini, omzet 185.065 + 92.130 = 277.195.
        self.assertGreaterEqual(d["omzet_hari_ini"], 277195)
        self.assertGreaterEqual(d["jumlah_transaksi_hari_ini"], 2)
        self.assertGreater(d["rata_nilai_belanja"], 0)
        self.assertEqual(len(d["penjualan_7_hari"]), 7)
        self.assertTrue(any(r["sku"] == "BR015" for r in d["stok_menipis"]))
        self.assertTrue(len(d["produk_terlaris_7_hari"]) >= 1)

    def test_ekspor_csv_transaksi(self):
        status, teks = self.admin.panggil("GET", "/api/export/transaksi.csv")
        self.assertEqual(status, 200)
        self.assertIn("nomor_struk", teks)
        self.assertIn("SIK-", teks)

    def test_ekspor_csv_produk(self):
        status, teks = self.admin.panggil("GET", "/api/export/produk.csv")
        self.assertEqual(status, 200)
        self.assertIn("sku", teks)
        self.assertIn("BR001", teks)

    def test_audit_hanya_admin_manajer(self):
        status, _ = self.kasir.json("GET", "/api/audit")
        self.assertEqual(status, 403)
        status, d = self.admin.json("GET", "/api/audit?limit=5")
        self.assertEqual(status, 200)
        self.assertGreater(len(d["data"]), 0)

    def test_struk_html(self):
        status, d = self.admin.json("GET", "/api/transaksi?limit=1")
        trx_id = d["data"][0]["id"]
        status, teks = self.admin.panggil("GET", f"/struk/{trx_id}")
        self.assertEqual(status, 200)
        self.assertIn("TOKO KELONTONG BERKAH", teks)
        self.assertIn("SIK-", teks)

    def test_halaman_login_200(self):
        status, teks = self.admin.panggil("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("SIKASIR-ERP", teks)


if __name__ == "__main__":
    unittest.main(verbosity=2)

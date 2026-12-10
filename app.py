#!/usr/bin/env python3
"""SIKASIR-ERP — Penjualan & Kasir Terpadu (POS + ERP retail).
Python 3.12 standard library saja: http.server + sqlite3.
Jalankan: python3 app.py  (PORT env, default 8000; SIKASIR_DB env untuk path DB)

Aturan bisnis inti (ditegakkan server, bukan hanya di layar):
- Harga jual tidak boleh di bawah harga beli; stok tidak boleh negatif.
- Diskon per item dan diskon transaksi masing-masing maksimal 30%.
- Member (pelanggan terdaftar) mendapat diskon tambahan 5%.
- PPN 11% dihitung setelah seluruh diskon.
- Pembayaran tunai yang kurang dari total ditolak; kembalian dihitung server.
- Stok berkurang atomik bersama pencatatan transaksi (BEGIN IMMEDIATE).
- Retur hanya untuk transaksi lunas, maksimal 7 hari setelah transaksi;
  stok kembali, dana kembali tercatat; retur penuh membatalkan transaksi.
- Nomor struk unik format SIK-YYYYMMDD-XXXX.
- Tutup shift: selisih kas di luar toleransi Rp10.000 ditandai.
- Poin loyalitas: 1 poin per Rp10.000 belanja (dihitung dari total setelah PPN).
"""
import csv
import datetime
import hashlib
import hmac
import io
import json
import os
import secrets
import sqlite3
import threading
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("SIKASIR_DB", os.path.join(BASE, "sikasir.db"))
PBKDF2_ITER = 200_000
PPN_PERSEN = 11
DISKON_MAKS_PERSEN = 30
DISKON_MEMBER_PERSEN = 5
BATAS_RETUR_HARI = 7
TOLERANSI_SELISIH_SHIFT = 10_000
SESSIONS = {}  # token -> user dict
LOCK = threading.Lock()


def hash_password(password, salt=None):
    salt = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), PBKDF2_ITER)
    return dk.hex(), salt


def verify_password(password, stored_hash, salt):
    dk, _ = hash_password(password, salt)
    return hmac.compare_digest(dk, stored_hash)


def connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db():
    from seed import seed
    conn = connect()
    with open(os.path.join(BASE, "schema.sql"), encoding="utf-8") as f:
        conn.executescript(f.read())
    conn.commit()
    n = conn.execute("SELECT COUNT(id) AS c FROM users").fetchone()["c"]
    conn.close()
    if n == 0:
        seed(DB_PATH)


def audit(conn, user_id, aksi, entitas, entitas_id=None, detail=""):
    conn.execute(
        "INSERT INTO audit_log (user_id, aksi, entitas, entitas_id, detail) VALUES (?,?,?,?,?)",
        (user_id, aksi, entitas, entitas_id, detail),
    )


# ---------------------------------------------------------------- matematika uang
def pct(nominal, persen):
    """Persen dari nominal dalam rupiah integer, pembulatan setengah ke atas."""
    return (int(nominal) * int(persen) + 50) // 100


def hitung_total(item_list, diskon_transaksi_persen=0, member=False):
    """Hitung rincian transaksi dari daftar item.

    item_list: [{'harga': int, 'jumlah': int, 'diskon_persen': int}]
    Urutan perhitungan: diskon per item -> diskon transaksi -> diskon member 5%
    -> PPN 11% atas dasar setelah diskon. Semua nilai integer rupiah.
    Mengembalikan dict rincian; melempar ValueError bila input tidak valid.
    """
    if not item_list:
        raise ValueError("Transaksi harus berisi minimal satu item.")
    if not (0 <= int(diskon_transaksi_persen) <= DISKON_MAKS_PERSEN):
        raise ValueError(f"Diskon transaksi maksimal {DISKON_MAKS_PERSEN}%.")
    subtotal = 0
    total_diskon_item = 0
    rincian = []
    for it in item_list:
        harga = int(it["harga"])
        jumlah = int(it["jumlah"])
        diskon_p = int(it.get("diskon_persen", 0))
        if harga < 0:
            raise ValueError("Harga item tidak boleh negatif.")
        if jumlah < 1:
            raise ValueError("Jumlah item minimal 1.")
        if not (0 <= diskon_p <= DISKON_MAKS_PERSEN):
            raise ValueError(f"Diskon per item maksimal {DISKON_MAKS_PERSEN}%.")
        bruto = harga * jumlah
        potongan = pct(bruto, diskon_p)
        subtotal += bruto
        total_diskon_item += potongan
        rincian.append({"harga": harga, "jumlah": jumlah, "diskon_persen": diskon_p,
                        "bruto": bruto, "diskon": potongan, "subtotal": bruto - potongan})
    bersih_item = subtotal - total_diskon_item
    diskon_transaksi = pct(bersih_item, diskon_transaksi_persen)
    setelah_diskon = bersih_item - diskon_transaksi
    diskon_member = pct(setelah_diskon, DISKON_MEMBER_PERSEN) if member else 0
    dasar_ppn = setelah_diskon - diskon_member
    ppn = pct(dasar_ppn, PPN_PERSEN)
    total = dasar_ppn + ppn
    return {"subtotal": subtotal, "diskon_item": total_diskon_item,
            "diskon_transaksi": diskon_transaksi,
            "diskon_transaksi_persen": int(diskon_transaksi_persen),
            "diskon_member": diskon_member,
            "diskon_member_persen": DISKON_MEMBER_PERSEN if member else 0,
            "ppn": ppn, "total": total, "items": rincian}


def nomor_struk(conn, tanggal):
    """Nomor struk unik SIK-YYYYMMDD-XXXX; XXXX urutan transaksi hari itu."""
    prefix = "SIK-" + tanggal.replace("-", "")
    row = conn.execute(
        "SELECT COUNT(id) AS c FROM transaksi WHERE substr(dibuat_pada,1,10)=?",
        (tanggal,)).fetchone()
    seq = row["c"] + 1
    while True:
        nomor = f"{prefix}-{seq:04d}"
        ada = conn.execute(
            "SELECT id FROM transaksi WHERE nomor_struk=?", (nomor,)).fetchone()
        if not ada:
            return nomor
        seq += 1


def shift_terbuka(conn, kasir_id):
    return conn.execute(
        "SELECT id, kasir_id, kas_awal, status, dibuka_pada FROM shift "
        "WHERE kasir_id=? AND status='buka'", (kasir_id,)).fetchone()


# ---------------------------------------------------------------- proses transaksi
def proses_transaksi(conn, kasir_id, items, metode, dibayar,
                     diskon_transaksi_persen=0, pelanggan_id=None,
                     tanggal=None):
    """Buat transaksi penjualan lengkap secara atomik.

    items: [{'produk_id': int, 'jumlah': int, 'diskon_persen': int}]
    Mengembalikan dict transaksi yang dibuat. Melempar ValueError bila ada
    aturan bisnis yang dilanggar; tidak ada perubahan yang tersimpan.
    """
    tanggal = tanggal or datetime.date.today().isoformat()
    if metode not in ("tunai", "kartu", "qris"):
        raise ValueError("Metode pembayaran tidak dikenal.")
    if pelanggan_id is not None:
        pel = conn.execute("SELECT id FROM pelanggan WHERE id=?", (pelanggan_id,)).fetchone()
        if not pel:
            raise ValueError("Pelanggan tidak ditemukan.")
    conn.execute("BEGIN IMMEDIATE")
    try:
        # Ambil harga saat transaksi (snapshot) dan kunci stok cukup.
        siap = []
        for it in items:
            prod = conn.execute(
                "SELECT id, nama, harga_jual, stok FROM produk WHERE id=?",
                (it["produk_id"],)).fetchone()
            if not prod:
                raise ValueError(f"Produk id {it['produk_id']} tidak ditemukan.")
            jumlah = int(it["jumlah"])
            if jumlah < 1:
                raise ValueError("Jumlah item minimal 1.")
            if prod["stok"] < jumlah:
                raise ValueError(
                    f"Stok {prod['nama']} tidak mencukupi: tersedia {prod['stok']}, diminta {jumlah}.")
            siap.append({"produk_id": prod["id"], "nama": prod["nama"],
                         "harga": prod["harga_jual"], "jumlah": jumlah,
                         "diskon_persen": int(it.get("diskon_persen", 0))})
        hitung = hitung_total(siap, diskon_transaksi_persen, member=pelanggan_id is not None)
        total = hitung["total"]
        if metode == "tunai":
            dibayar = int(dibayar)
            if dibayar < total:
                raise ValueError(
                    f"Pembayaran tunai kurang: total Rp{total:,}, dibayar Rp{dibayar:,}.")
            kembalian = dibayar - total
        else:
            dibayar = total
            kembalian = 0
        sh = shift_terbuka(conn, kasir_id)
        shift_id = sh["id"] if sh else None
        nomor = nomor_struk(conn, tanggal)
        dibuat = tanggal + " " + datetime.datetime.now().strftime("%H:%M:%S")
        cur = conn.execute(
            "INSERT INTO transaksi (nomor_struk, kasir_id, pelanggan_id, shift_id, "
            "subtotal, diskon_item, diskon_transaksi, diskon_transaksi_persen, "
            "diskon_member, diskon_member_persen, ppn, total, metode, dibayar, "
            "kembalian, status, dibuat_pada) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'lunas',?)",
            (nomor, kasir_id, pelanggan_id, shift_id, hitung["subtotal"],
             hitung["diskon_item"], hitung["diskon_transaksi"],
             hitung["diskon_transaksi_persen"], hitung["diskon_member"],
             hitung["diskon_member_persen"], hitung["ppn"], total, metode,
             dibayar, kembalian, dibuat))
        trx_id = cur.lastrowid
        for s, r in zip(siap, hitung["items"]):
            conn.execute(
                "INSERT INTO transaksi_item (transaksi_id, produk_id, nama_produk, "
                "harga_snapshot, jumlah, diskon_persen, subtotal) VALUES (?,?,?,?,?,?,?)",
                (trx_id, s["produk_id"], s["nama"], s["harga"], s["jumlah"],
                 s["diskon_persen"], r["subtotal"]))
            conn.execute("UPDATE produk SET stok = stok - ? WHERE id=?",
                         (s["jumlah"], s["produk_id"]))
        poin = total // 10_000
        if pelanggan_id is not None and poin > 0:
            conn.execute("UPDATE pelanggan SET poin = poin + ? WHERE id=?",
                         (poin, pelanggan_id))
        audit(conn, kasir_id, "buat_transaksi", "transaksi", trx_id,
              f"{nomor} total Rp{total:,} ({metode})")
        conn.commit()
        return {"id": trx_id, "nomor_struk": nomor, "total": total,
                "dibayar": dibayar, "kembalian": kembalian, "ppn": hitung["ppn"],
                "subtotal": hitung["subtotal"], "diskon_item": hitung["diskon_item"],
                "diskon_transaksi": hitung["diskon_transaksi"],
                "diskon_member": hitung["diskon_member"],
                "poin_didapat": poin, "shift_id": shift_id}
    except Exception:
        conn.rollback()
        raise


def jumlah_sudah_diretur(conn, transaksi_item_id):
    row = conn.execute(
        "SELECT COALESCE(SUM(jumlah),0) AS c FROM retur_item WHERE transaksi_item_id=?",
        (transaksi_item_id,)).fetchone()
    return row["c"]


def proses_retur(conn, kasir_id, transaksi_id, items, alasan=""):
    """Proses retur item transaksi lunas (maks 7 hari).

    items: [{'transaksi_item_id': int, 'jumlah': int}]
    Nilai refund per item = harga snapshot x jumlah retur, dikurangi diskon
    item, lalu diskon transaksi dan diskon member secara proporsional,
    ditambah PPN 11%. Stok kembali, poin dikurangi, retur penuh membatalkan
    transaksi. Mengembalikan dict retur. ValueError bila aturan dilanggar.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        trx = conn.execute(
            "SELECT id, nomor_struk, status, dibuat_pada, diskon_transaksi_persen, "
            "diskon_member_persen, metode, pelanggan_id FROM transaksi WHERE id=?",
            (transaksi_id,)).fetchone()
        if not trx:
            raise ValueError("Transaksi tidak ditemukan.")
        if trx["status"] != "lunas":
            raise ValueError(f"Transaksi {trx['nomor_struk']} sudah {trx['status']}, tidak bisa diretur.")
        tgl_trx = datetime.date.fromisoformat(trx["dibuat_pada"][:10])
        umur = (datetime.date.today() - tgl_trx).days
        if umur > BATAS_RETUR_HARI:
            raise ValueError(
                f"Retur sudah melewati batas {BATAS_RETUR_HARI} hari (transaksi {umur} hari lalu).")
        if not items:
            raise ValueError("Retur harus berisi minimal satu item.")
        sh = shift_terbuka(conn, kasir_id)
        shift_id = sh["id"] if sh else None
        total_refund = 0
        baris = []
        for it in items:
            ti = conn.execute(
                "SELECT id, transaksi_id, produk_id, nama_produk, harga_snapshot, "
                "jumlah, diskon_persen FROM transaksi_item WHERE id=?",
                (it["transaksi_item_id"],)).fetchone()
            if not ti or ti["transaksi_id"] != transaksi_id:
                raise ValueError("Item retur bukan bagian dari transaksi ini.")
            jumlah = int(it["jumlah"])
            if jumlah < 1:
                raise ValueError("Jumlah retur minimal 1.")
            sisa = ti["jumlah"] - jumlah_sudah_diretur(conn, ti["id"])
            if jumlah > sisa:
                raise ValueError(
                    f"{ti['nama_produk']} hanya tersisa {sisa} yang bisa diretur.")
            bruto = ti["harga_snapshot"] * jumlah
            net = bruto - pct(bruto, ti["diskon_persen"])
            net = net - pct(net, trx["diskon_transaksi_persen"])
            net = net - pct(net, trx["diskon_member_persen"])
            refund = net + pct(net, PPN_PERSEN)
            total_refund += refund
            baris.append({"item": ti, "jumlah": jumlah, "refund": refund})
        cur = conn.execute(
            "INSERT INTO retur (transaksi_id, kasir_id, shift_id, alasan, total_refund) "
            "VALUES (?,?,?,?,?)",
            (transaksi_id, kasir_id, shift_id, alasan, total_refund))
        retur_id = cur.lastrowid
        for b in baris:
            conn.execute(
                "INSERT INTO retur_item (retur_id, transaksi_item_id, jumlah, nilai_refund) "
                "VALUES (?,?,?,?)",
                (retur_id, b["item"]["id"], b["jumlah"], b["refund"]))
            conn.execute("UPDATE produk SET stok = stok + ? WHERE id=?",
                         (b["jumlah"], b["item"]["produk_id"]))
        if trx["pelanggan_id"] is not None:
            kurang = total_refund // 10_000
            if kurang > 0:
                conn.execute(
                    "UPDATE pelanggan SET poin = MAX(0, poin - ?) WHERE id=?",
                    (kurang, trx["pelanggan_id"]))
        # Retur penuh (semua item sudah diretur seluruhnya) membatalkan transaksi.
        sisa_semua = conn.execute(
            "SELECT COUNT(id) AS c FROM transaksi_item ti WHERE ti.transaksi_id=? "
            "AND ti.jumlah > (SELECT COALESCE(SUM(jumlah),0) FROM retur_item ri "
            "WHERE ri.transaksi_item_id=ti.id)",
            (transaksi_id,)).fetchone()["c"]
        if sisa_semua == 0:
            conn.execute("UPDATE transaksi SET status='dibatalkan' WHERE id=?",
                         (transaksi_id,))
        audit(conn, kasir_id, "retur", "transaksi", transaksi_id,
              f"{trx['nomor_struk']} refund Rp{total_refund:,} ({alasan})")
        conn.commit()
        return {"id": retur_id, "transaksi_id": transaksi_id,
                "total_refund": total_refund,
                "transaksi_dibatalkan": sisa_semua == 0}
    except Exception:
        conn.rollback()
        raise


def tutup_shift(conn, kasir_id, kas_akhir):
    """Tutup shift kasir yang sedang terbuka.

    Kas tercatat yang diharapkan = kas awal + tunai dari transaksi shift ini
    - refund retur tunai shift ini. Selisih = kas akhir - kas diharapkan;
    |selisih| > Rp10.000 ditandai selisih_besar.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        sh = shift_terbuka(conn, kasir_id)
        if not sh:
            raise ValueError("Tidak ada shift yang sedang terbuka.")
        tunai = conn.execute(
            "SELECT COALESCE(SUM(total),0) AS c FROM transaksi "
            "WHERE shift_id=? AND metode='tunai'", (sh["id"],)).fetchone()["c"]
        refund_tunai = conn.execute(
            "SELECT COALESCE(SUM(r.total_refund),0) AS c FROM retur r "
            "JOIN transaksi t ON t.id=r.transaksi_id "
            "WHERE r.shift_id=? AND t.metode='tunai'", (sh["id"],)).fetchone()["c"]
        diharapkan = sh["kas_awal"] + tunai - refund_tunai
        selisih = int(kas_akhir) - diharapkan
        besar = 1 if abs(selisih) > TOLERANSI_SELISIH_SHIFT else 0
        conn.execute(
            "UPDATE shift SET kas_akhir=?, tunai_tercatat=?, selisih=?, "
            "selisih_besar=?, status='tutup', ditutup_pada=datetime('now','localtime') "
            "WHERE id=?",
            (int(kas_akhir), diharapkan, selisih, besar, sh["id"]))
        audit(conn, kasir_id, "tutup_shift", "shift", sh["id"],
              f"kas akhir Rp{int(kas_akhir):,}, diharapkan Rp{diharapkan:,}, selisih Rp{selisih:,}")
        conn.commit()
        return {"id": sh["id"], "kas_awal": sh["kas_awal"],
                "tunai_tercatat": diharapkan, "kas_akhir": int(kas_akhir),
                "selisih": selisih, "selisih_besar": besar}
    except Exception:
        conn.rollback()
        raise


# ---------------------------------------------------------------- seed import guard
try:
    init_db()
except Exception as e:  # DB akan di-init lagi saat server start
    print("init_db tertunda:", e)


HTML = r"""<!DOCTYPE html>
<html lang="id"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>SIKASIR-ERP — Penjualan &amp; Kasir Terpadu</title>
<style>
:root{--hijau:#14532d;--hijau2:#1b7a43;--abu:#f4f6f5;--teks:#1c2733;--muted:#68707d;--merah:#c0392b;--kuning:#8a6d00;--garis:#dde3e8}
*{box-sizing:border-box}body{margin:0;font-family:Segoe UI,system-ui,sans-serif;background:var(--abu);color:var(--teks)}
header{background:var(--hijau);color:#fff;padding:14px 22px;display:flex;justify-content:space-between;align-items:center}
header h1{font-size:19px;margin:0;letter-spacing:.5px}header small{opacity:.85}
button{background:var(--hijau2);color:#fff;border:0;padding:8px 14px;border-radius:6px;cursor:pointer;font-size:14px}
button.bahaya{background:var(--merah)}button.sekunder{background:#fff;color:var(--hijau);border:1px solid var(--garis)}
main{max-width:1180px;margin:0 auto;padding:20px}
.kartu-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:14px;margin-bottom:18px}
.kartu{background:#fff;border:1px solid var(--garis);border-radius:10px;padding:16px}
.kartu .angka{font-size:26px;font-weight:700;color:var(--hijau)} .kartu .label{color:var(--muted);font-size:13px}
.panel{background:#fff;border:1px solid var(--garis);border-radius:10px;padding:16px;margin-bottom:18px}
table{width:100%;border-collapse:collapse;font-size:14px}th,td{padding:8px;border-bottom:1px solid var(--garis);text-align:left}
th{background:#eef3f0}td.angka,th.angka{text-align:right;font-variant-numeric:tabular-nums}
input,select{padding:8px;border:1px solid var(--garis);border-radius:6px;font-size:14px}
.bar{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:12px;align-items:center}
.peringatan{color:var(--merah);font-weight:600}.ok{color:var(--hijau2)}.kuning{color:var(--kuning);font-weight:600}
#login{max-width:380px;margin:9vh auto;background:#fff;padding:28px;border-radius:12px;border:1px solid var(--garis)}
#login input{width:100%;margin-bottom:12px}#login button{width:100%}
.pesan{min-height:20px;color:var(--merah);font-size:14px}.sembunyi{display:none}
nav{display:flex;gap:8px;margin-bottom:16px;flex-wrap:wrap}nav button{background:#fff;color:var(--hijau);border:1px solid var(--garis)}nav button.aktif{background:var(--hijau);color:#fff}
.badge{display:inline-block;padding:2px 8px;border-radius:10px;font-size:12px;font-weight:600}
.b-lunas{background:#dcf2e3;color:#14532d}.b-dibatalkan{background:#f8d7d3;color:#8a1f14}
.b-buka{background:#dcf2e3;color:#14532d}.b-tutup{background:#e8e8e8;color:#444}
.kolom{display:grid;grid-template-columns:1fr 1fr;gap:14px}
@media(max-width:800px){.kolom{grid-template-columns:1fr}}
</style></head><body>
<div id="login">
  <h2 style="color:var(--hijau);margin-top:0">SIKASIR-ERP</h2>
  <p style="color:var(--muted)">Penjualan &amp; Kasir Terpadu — Toko Kelontong &amp; Retail</p>
  <div class="pesan" id="pesan-login"></div>
  <input id="u" placeholder="Username" autocomplete="username">
  <input id="p" type="password" placeholder="Password" autocomplete="current-password">
  <button onclick="login()">Masuk</button>
  <p style="font-size:13px;color:var(--muted)">Demo: admin/admin123 &middot; manajer/manajer123 &middot; kasir/kasir123</p>
</div>
<div id="app" class="sembunyi">
<header><div><h1>SIKASIR-ERP</h1><small>Penjualan &amp; Kasir Terpadu</small></div>
<div><span id="siapa"></span> <button class="sekunder" onclick="logout()">Keluar</button></div></header>
<main>
<nav id="nav">
 <button data-tab="dashboard" class="aktif" onclick="tab('dashboard')">Dashboard</button>
 <button data-tab="kasir" onclick="tab('kasir')">Kasir (POS)</button>
 <button data-tab="transaksi" onclick="tab('transaksi')">Transaksi</button>
 <button data-tab="produk" onclick="tab('produk')">Produk</button>
 <button data-tab="pelanggan" onclick="tab('pelanggan')">Pelanggan</button>
 <button data-tab="shift" onclick="tab('shift')">Shift Kasir</button>
 <button data-tab="audit" onclick="tab('audit')">Audit Log</button>
</nav>
<section id="tab-dashboard">
 <div class="kartu-grid">
  <div class="kartu"><div class="angka" id="d-omzet">-</div><div class="label">Omzet Hari Ini</div></div>
  <div class="kartu"><div class="angka" id="d-jumlah">-</div><div class="label">Transaksi Hari Ini</div></div>
  <div class="kartu"><div class="angka" id="d-rata">-</div><div class="label">Rata-rata Nilai Belanja</div></div>
  <div class="kartu"><div class="angka" id="d-terlaris">-</div><div class="label">Produk Terlaris 7 Hari</div></div>
 </div>
 <div class="kolom">
 <div class="panel"><h3>Penjualan 7 Hari Terakhir</h3><table><thead><tr><th>Tanggal</th><th class="angka">Transaksi</th><th class="angka">Omzet</th></tr></thead><tbody id="d-harian"></tbody></table></div>
 <div class="panel"><h3>Stok Menipis</h3><table><thead><tr><th>Produk</th><th class="angka">Stok</th><th class="angka">Minimum</th></tr></thead><tbody id="d-stok"></tbody></table></div>
 </div>
 <div class="panel"><h3>Produk Terlaris 7 Hari</h3><table><thead><tr><th>Produk</th><th class="angka">Terjual</th><th class="angka">Omzet</th></tr></thead><tbody id="d-laris"></tbody></table></div>
</section>
<section id="tab-kasir" class="sembunyi">
 <div class="kolom">
 <div class="panel"><h3>Tambah Item</h3>
  <div class="bar"><input id="k-cari" placeholder="Cari produk (nama / SKU / barcode)..." oninput="cariProduk()"></div>
  <table><thead><tr><th>Produk</th><th class="angka">Harga</th><th class="angka">Stok</th><th></th></tr></thead><tbody id="k-hasil"></tbody></table>
  <div class="bar" style="margin-top:12px">
   <select id="k-pelanggan"><option value="">Tanpa member (tanpa diskon 5%)</option></select>
   <input id="k-diskon" type="number" min="0" max="30" value="0" style="width:110px" title="Diskon transaksi % (maks 30)">
   <label style="font-size:13px">Diskon transaksi %</label>
  </div>
  <div class="bar">
   <select id="k-metode"><option value="tunai">Tunai</option><option value="kartu">Kartu</option><option value="qris">QRIS</option></select>
   <input id="k-bayar" type="number" min="0" placeholder="Uang dibayar (tunai)">
   <button onclick="buatTransaksi()">Bayar &amp; Simpan</button>
  </div>
  <div class="pesan" id="pesan-kasir"></div>
  <p style="font-size:13px;color:var(--muted)">Harga diambil dari master produk saat transaksi (snapshot). PPN 11% dihitung setelah diskon. Member mendapat diskon tambahan 5% dan 1 poin per Rp10.000 belanja.</p>
 </div>
 <div class="panel"><h3>Keranjang</h3>
  <table><thead><tr><th>Produk</th><th class="angka">Harga</th><th class="angka">Qty</th><th class="angka">Diskon %</th><th class="angka">Subtotal</th><th></th></tr></thead><tbody id="k-keranjang"></tbody></table>
  <div id="k-ringkasan" style="margin-top:12px;font-size:15px"></div>
  <div id="k-struk" style="margin-top:12px"></div>
 </div>
 </div>
 <div class="panel"><h3>Retur Transaksi</h3>
  <div class="bar"><input id="r-cari" placeholder="Nomor struk, contoh SIK-20261210-0001"><button onclick="cariStruk()">Cari</button></div>
  <div id="r-detail"></div>
  <div class="pesan" id="pesan-retur"></div>
 </div>
</section>
<section id="tab-transaksi" class="sembunyi">
 <div class="panel"><div class="bar">
   <input id="t-cari" placeholder="Cari nomor struk..." oninput="muatTransaksi()">
   <select id="t-status" onchange="muatTransaksi()"><option value="">Semua Status</option><option value="lunas">Lunas</option><option value="dibatalkan">Dibatalkan</option></select>
   <select id="t-metode" onchange="muatTransaksi()"><option value="">Semua Metode</option><option value="tunai">Tunai</option><option value="kartu">Kartu</option><option value="qris">QRIS</option></select>
   <input id="t-tanggal" type="date" onchange="muatTransaksi()">
   <button onclick="unduh('/api/export/transaksi.csv')">Ekspor CSV Transaksi</button>
   <span id="info-t" style="color:var(--muted);font-size:13px"></span>
 </div>
 <table><thead><tr><th>Nomor Struk</th><th>Waktu</th><th>Kasir</th><th>Pelanggan</th><th>Metode</th><th class="angka">Total</th><th>Status</th><th></th></tr></thead><tbody id="tabel-transaksi"></tbody></table>
 <div class="bar" style="margin-top:12px"><button class="sekunder" onclick="halamanT(-1)">Sebelumnya</button><button class="sekunder" onclick="halamanT(1)">Berikutnya</button></div>
 <div id="detail-transaksi"></div></div>
</section>
<section id="tab-produk" class="sembunyi">
 <div class="panel"><div class="bar">
   <input id="p-cari" placeholder="Cari nama / SKU / barcode..." oninput="muatProduk()">
   <select id="p-kat" onchange="muatProduk()"><option value="">Semua Kategori</option></select>
   <label style="font-size:13px"><input type="checkbox" id="p-menipis" onchange="muatProduk()"> Hanya stok menipis</label>
   <button onclick="unduh('/api/export/produk.csv')">Ekspor CSV Produk</button>
   <span id="info-p" style="color:var(--muted);font-size:13px"></span>
 </div>
 <table><thead><tr><th>SKU</th><th>Nama</th><th>Kategori</th><th class="angka">Harga Beli</th><th class="angka">Harga Jual</th><th class="angka">Stok</th><th class="angka">Min</th><th>Aksi</th></tr></thead><tbody id="tabel-produk"></tbody></table>
 <div class="bar" style="margin-top:12px"><button class="sekunder" onclick="halamanP(-1)">Sebelumnya</button><button class="sekunder" onclick="halamanP(1)">Berikutnya</button></div></div>
 <div class="panel" id="panel-tambah-produk"><h3>Tambah Produk</h3><div class="bar">
   <input id="np-sku" placeholder="SKU"><input id="np-barcode" placeholder="Barcode"><input id="np-nama" placeholder="Nama produk">
   <select id="np-kat"></select>
   <input id="np-beli" type="number" placeholder="Harga beli" min="0"><input id="np-jual" type="number" placeholder="Harga jual" min="0">
   <input id="np-stok" type="number" placeholder="Stok" min="0"><input id="np-min" type="number" placeholder="Stok minimum" min="0">
   <button onclick="tambahProduk()">Simpan</button></div><div class="pesan" id="pesan-produk"></div>
   <p style="font-size:13px;color:var(--muted)">Harga jual tidak boleh di bawah harga beli — ditolak server.</p></div>
</section>
<section id="tab-pelanggan" class="sembunyi">
 <div class="panel"><div class="bar">
   <input id="pl-cari" placeholder="Cari nama / telepon..." oninput="muatPelanggan()">
   <span id="info-pl" style="color:var(--muted);font-size:13px"></span>
 </div>
 <table><thead><tr><th>Nama</th><th>Telepon</th><th class="angka">Poin</th></tr></thead><tbody id="tabel-pelanggan"></tbody></table>
 <div class="bar" style="margin-top:12px"><button class="sekunder" onclick="halamanPl(-1)">Sebelumnya</button><button class="sekunder" onclick="halamanPl(1)">Berikutnya</button></div></div>
 <div class="panel"><h3>Tambah Pelanggan (Member)</h3><div class="bar">
   <input id="npl-nama" placeholder="Nama"><input id="npl-telp" placeholder="Telepon (unik)">
   <button onclick="tambahPelanggan()">Simpan</button></div><div class="pesan" id="pesan-pelanggan"></div>
   <p style="font-size:13px;color:var(--muted)">Member mendapat diskon 5% di setiap transaksi dan 1 poin per Rp10.000 belanja.</p></div>
</section>
<section id="tab-shift" class="sembunyi">
 <div class="panel"><h3>Shift Saya</h3><div id="shift-saya"></div>
  <div class="bar"><input id="s-kasawal" type="number" min="0" placeholder="Kas awal (Rp)"><button onclick="bukaShift()">Buka Shift</button>
  <input id="s-kasakhir" type="number" min="0" placeholder="Kas akhir (Rp)"><button onclick="tutupShift()">Tutup Shift</button></div>
  <div class="pesan" id="pesan-shift"></div>
  <p style="font-size:13px;color:var(--muted)">Selisih kas di luar toleransi Rp10.000 akan ditandai pada laporan shift.</p></div>
 <div class="panel"><h3>Riwayat Shift</h3><table><thead><tr><th>Kasir</th><th>Dibuka</th><th>Ditutup</th><th class="angka">Kas Awal</th><th class="angka">Kas Diharapkan</th><th class="angka">Kas Akhir</th><th class="angka">Selisih</th><th>Status</th></tr></thead><tbody id="tabel-shift"></tbody></table></div>
</section>
<section id="tab-audit" class="sembunyi">
 <div class="panel"><h3>Audit Log</h3><table><thead><tr><th>Waktu</th><th>Pengguna</th><th>Aksi</th><th>Entitas</th><th>Detail</th></tr></thead><tbody id="tabel-audit"></tbody></table></div>
</section>
</main></div>
<script>
let SAYA=null, OFFSET_P=0, OFFSET_T=0, OFFSET_PL=0; const LIMIT=10;
let KERANJANG=[]; // {produk_id,nama,harga,stok,diskon_persen,jumlah}
async function api(m,u,b){const r=await fetch(u,{method:m,headers:{'Content-Type':'application/json'},body:b?JSON.stringify(b):undefined});const d=await r.json().catch(()=>({}));if(!r.ok)throw new Error(d.error||('HTTP '+r.status));return d;}
const $=id=>document.getElementById(id);
const rp=n=>'Rp '+Number(n).toLocaleString('id-ID');
const badge=s=>`<span class="badge b-${s}">${s}</span>`;
async function login(){try{const d=await api('POST','/api/login',{username:$('u').value,password:$('p').value});SAYA=d.user;mulai();}catch(e){$('pesan-login').textContent=e.message;}}
async function logout(){await api('POST','/api/logout');location.reload();}
function tab(t){document.querySelectorAll('nav button').forEach(b=>b.classList.toggle('aktif',b.dataset.tab===t));['dashboard','kasir','transaksi','produk','pelanggan','shift','audit'].forEach(x=>$('tab-'+x).classList.toggle('sembunyi',x!==t));
 if(t==='dashboard')muatDashboard();if(t==='kasir'){cariProduk();muatPelangganSelect();}if(t==='transaksi')muatTransaksi();if(t==='produk')muatProduk();if(t==='pelanggan')muatPelanggan();if(t==='shift')muatShift();if(t==='audit')muatAudit();}
function unduh(u){location.href=u;}
async function mulai(){$('login').classList.add('sembunyi');$('app').classList.remove('sembunyi');
 const peran={admin:'Admin',manajer:'Manajer',kasir:'Kasir'}[SAYA.peran]||SAYA.peran;
 $('siapa').textContent=SAYA.nama+' ('+peran+')';
 if(SAYA.peran==='kasir'){document.querySelector('button[data-tab="audit"]').style.display='none';$('panel-tambah-produk').style.display='none';}
 await muatReferensi();muatDashboard();}
async function muatReferensi(){const k=await api('GET','/api/kategori');
 const opt=(el,items,txt)=>{el.innerHTML=items.map(i=>`<option value="${i.id}">${txt(i)}</option>`).join('');};
 opt($('p-kat'),[{id:'',nama:'Semua Kategori'},...k.data],i=>i.nama);
 opt($('np-kat'),k.data,i=>i.nama);
 await muatPelangganSelect();}
async function muatPelangganSelect(){const p=await api('GET','/api/pelanggan?limit=100');
 $('k-pelanggan').innerHTML='<option value="">Tanpa member (tanpa diskon 5%)</option>'+p.data.map(i=>`<option value="${i.id}">${i.nama} — ${i.telepon} (${i.poin} poin)</option>`).join('');}
async function muatDashboard(){const d=await api('GET','/api/dashboard');
 $('d-omzet').textContent=rp(d.omzet_hari_ini);$('d-jumlah').textContent=d.jumlah_transaksi_hari_ini;
 $('d-rata').textContent=rp(d.rata_nilai_belanja);
 $('d-terlaris').textContent=d.produk_terlaris_7_hari.length?d.produk_terlaris_7_hari[0].nama+' ('+d.produk_terlaris_7_hari[0].terjual+' terjual)':'-';
 $('d-harian').innerHTML=d.penjualan_7_hari.map(r=>`<tr><td>${r.tanggal}</td><td class="angka">${r.jumlah_transaksi}</td><td class="angka">${rp(r.omzet)}</td></tr>`).join('')||'<tr><td colspan="3">Belum ada penjualan 7 hari terakhir.</td></tr>';
 $('d-stok').innerHTML=d.stok_menipis.map(r=>`<tr><td>${r.nama}</td><td class="angka">${r.stok}</td><td class="angka">${r.stok_minimum}</td></tr>`).join('')||'<tr><td colspan="3" class="ok">Semua stok masih aman.</td></tr>';
 $('d-laris').innerHTML=d.produk_terlaris_7_hari.map(r=>`<tr><td>${r.nama}</td><td class="angka">${r.terjual}</td><td class="angka">${rp(r.omzet)}</td></tr>`).join('')||'<tr><td colspan="3">Belum ada penjualan 7 hari terakhir.</td></tr>';}
async function cariProduk(){const q=encodeURIComponent($('k-cari').value||'');
 const d=await api('GET','/api/produk?q='+q+'&limit=8');
 $('k-hasil').innerHTML=d.data.map(r=>`<tr><td>${r.nama}<br><small style="color:var(--muted)">${r.sku} · ${r.barcode}</small></td><td class="angka">${rp(r.harga_jual)}</td><td class="angka">${r.stok}</td><td><button onclick="tambahKeranjang(${r.id})" ${r.stok<=0?'disabled':''}>+ Keranjang</button></td></tr>`).join('')||'<tr><td colspan="4">Tidak ada produk yang cocok.</td></tr>';}
async function tambahKeranjang(id){const d=await api('GET','/api/produk?q=&limit=200');
 const p=d.data.find(x=>x.id===id);if(!p)return;
 const ada=KERANJANG.find(x=>x.produk_id===id);
 if(ada){if(ada.jumlah>=p.stok){alert('Stok tidak mencukupi.');return;}ada.jumlah++;}
 else KERANJANG.push({produk_id:p.id,nama:p.nama,harga:p.harga_jual,stok:p.stok,diskon_persen:0,jumlah:1});
 gambarKeranjang();}
function gambarKeranjang(){
 $('k-keranjang').innerHTML=KERANJANG.map((r,i)=>`<tr><td>${r.nama}</td><td class="angka">${rp(r.harga)}</td><td class="angka"><input type="number" min="1" max="${r.stok}" value="${r.jumlah}" style="width:70px" onchange="ubahQty(${i},this.value)"></td><td class="angka"><input type="number" min="0" max="30" value="${r.diskon_persen}" style="width:60px" onchange="ubahDiskon(${i},this.value)"> %</td><td class="angka">${rp(r.harga*r.jumlah*(1-r.diskon_persen/100))}</td><td><button class="bahaya" onclick="hapusKeranjang(${i})">Hapus</button></td></tr>`).join('')||'<tr><td colspan="6">Keranjang masih kosong.</td></tr>';
 let sub=0,di=0;KERANJANG.forEach(r=>{const b=r.harga*r.jumlah;sub+=b;di+=Math.round(b*r.diskon_persen/100);});
 const bersih=sub-di,dt=Math.round(bersih*(+$('k-diskon').value||0)/100),dm=$('k-pelanggan').value?Math.round((bersih-dt)*5/100):0;
 const dasar=bersih-dt-dm,ppn=Math.round(dasar*11/100);
 $('k-ringkasan').innerHTML=`Subtotal ${rp(sub)}<br>Diskon item ${rp(di)} · Diskon transaksi ${rp(dt)} · Diskon member ${rp(dm)}<br>PPN 11% ${rp(ppn)}<br><b>Total ${rp(dasar+ppn)}</b>`;}
function ubahQty(i,v){KERANJANG[i].jumlah=Math.max(1,Math.min(KERANJANG[i].stok,+v||1));gambarKeranjang();}
function ubahDiskon(i,v){KERANJANG[i].diskon_persen=Math.max(0,Math.min(30,+v||0));gambarKeranjang();}
function hapusKeranjang(i){KERANJANG.splice(i,1);gambarKeranjang();}
async function buatTransaksi(){if(!KERANJANG.length){$('pesan-kasir').textContent='Keranjang masih kosong.';return;}
 try{const b={items:KERANJANG.map(r=>({produk_id:r.produk_id,jumlah:r.jumlah,diskon_persen:r.diskon_persen})),
  metode:$('k-metode').value,dibayar:+$('k-bayar').value||0,diskon_transaksi_persen:+$('k-diskon').value||0};
  if($('k-pelanggan').value)b.pelanggan_id=+$('k-pelanggan').value;
  const d=await api('POST','/api/transaksi',b);
  $('pesan-kasir').className='pesan ok';$('pesan-kasir').textContent='Transaksi berhasil: '+d.nomor_struk+' — total '+rp(d.total)+(d.kembalian?' · kembalian '+rp(d.kembalian):'');
  $('k-struk').innerHTML=`<a href="/struk/${d.id}" target="_blank"><button>Cetak Struk ${d.nomor_struk}</button></a>`;
  KERANJANG=[];gambarKeranjang();cariProduk();}catch(e){$('pesan-kasir').className='pesan';$('pesan-kasir').textContent=e.message;}}
async function cariStruk(){const q=$('r-cari').value.trim();if(!q)return;
 try{const d=await api('GET','/api/transaksi?q='+encodeURIComponent(q)+'&limit=5');
  if(!d.data.length){$('r-detail').innerHTML='<p class="peringatan">Transaksi tidak ditemukan.</p>';return;}
  const t=d.data[0];const det=await api('GET','/api/transaksi/'+t.id);
  $('r-detail').innerHTML=`<p><b>${det.nomor_struk}</b> — ${det.dibuat_pada} · ${det.status} · total ${rp(det.total)}</p>
  <table><thead><tr><th>Item</th><th class="angka">Harga</th><th class="angka">Qty</th><th class="angka">Diretur</th><th class="angka">Sisa</th><th></th></tr></thead><tbody>
  ${det.items.map(it=>`<tr><td>${it.nama_produk}</td><td class="angka">${rp(it.harga_snapshot)}</td><td class="angka">${it.jumlah}</td><td class="angka">${it.sudah_diretur}</td><td class="angka">${it.jumlah-it.sudah_diretur}</td><td>${det.status==='lunas'&&it.jumlah-it.sudah_diretur>0?`<input type="number" min="1" max="${it.jumlah-it.sudah_diretur}" value="1" id="ret-${it.id}" style="width:60px"> <button onclick="ajukanRetur(${det.id},${it.id})">Retur</button>`:''}</td></tr>`).join('')}</tbody></table>
  <div class="bar" style="margin-top:8px"><input id="r-alasan" placeholder="Alasan retur"><button onclick="ajukanReturSemua(${det.id})">Retur Semua Item</button></div>`;}
 catch(e){$('pesan-retur').textContent=e.message;}}
async function ajukanRetur(trxId,itemId){const j=+($('ret-'+itemId).value||1);
 try{const d=await api('POST','/api/retur',{transaksi_id:trxId,items:[{transaksi_item_id:itemId,jumlah:j}],alasan:$('r-alasan')?$('r-alasan').value:''});
  $('pesan-retur').className='pesan ok';$('pesan-retur').textContent='Retur berhasil, refund '+rp(d.total_refund)+(d.transaksi_dibatalkan?' — transaksi dibatalkan.':'');cariStruk();}
 catch(e){$('pesan-retur').className='pesan';$('pesan-retur').textContent=e.message;}}
async function ajukanReturSemua(trxId){try{const det=await api('GET','/api/transaksi/'+trxId);
  const items=det.items.filter(i=>i.jumlah-i.sudah_diretur>0).map(i=>({transaksi_item_id:i.id,jumlah:i.jumlah-i.sudah_diretur}));
  const d=await api('POST','/api/retur',{transaksi_id:trxId,items,alasan:$('r-alasan')?$('r-alasan').value:''});
  $('pesan-retur').className='pesan ok';$('pesan-retur').textContent='Retur penuh berhasil, refund '+rp(d.total_refund)+' — transaksi dibatalkan.';cariStruk();}
 catch(e){$('pesan-retur').className='pesan';$('pesan-retur').textContent=e.message;}}
async function muatTransaksi(){const d=await api('GET',`/api/transaksi?q=${encodeURIComponent($('t-cari').value||'')}&status=${$('t-status').value}&metode=${$('t-metode').value}&tanggal=${$('t-tanggal').value}&limit=${LIMIT}&offset=${OFFSET_T}`);
 $('tabel-transaksi').innerHTML=d.data.map(r=>`<tr><td>${r.nomor_struk}</td><td>${r.dibuat_pada}</td><td>${r.kasir}</td><td>${r.pelanggan||'-'}</td><td>${r.metode}</td><td class="angka">${rp(r.total)}</td><td>${badge(r.status)}</td><td><a href="/struk/${r.id}" target="_blank">Struk</a></td></tr>`).join('')||'<tr><td colspan="8">Tidak ada transaksi yang cocok.</td></tr>';
 $('info-t').textContent=`Menampilkan ${d.data.length} dari ${d.total} transaksi (halaman ${Math.floor(OFFSET_T/LIMIT)+1})`;}
function halamanT(a){OFFSET_T=Math.max(0,OFFSET_T+a*LIMIT);muatTransaksi();}
async function muatProduk(){const d=await api('GET',`/api/produk?q=${encodeURIComponent($('p-cari').value||'')}&kategori_id=${$('p-kat').value}&stok_menipis=${$('p-menipis').checked?1:0}&limit=${LIMIT}&offset=${OFFSET_P}`);
 $('tabel-produk').innerHTML=d.data.map(r=>`<tr><td>${r.sku}</td><td>${r.nama}</td><td>${r.kategori}</td><td class="angka">${rp(r.harga_beli)}</td><td class="angka">${rp(r.harga_jual)}</td><td class="angka ${r.stok<=r.stok_minimum?'peringatan':''}">${r.stok}</td><td class="angka">${r.stok_minimum}</td><td>${SAYA.peran!=='kasir'?`<button class="bahaya" onclick="hapusProduk(${r.id},'${r.nama}')">Hapus</button>`:''}</td></tr>`).join('')||'<tr><td colspan="8">Tidak ada produk yang cocok.</td></tr>';
 $('info-p').textContent=`Menampilkan ${d.data.length} dari ${d.total} produk (halaman ${Math.floor(OFFSET_P/LIMIT)+1})`;}
function halamanP(a){OFFSET_P=Math.max(0,OFFSET_P+a*LIMIT);muatProduk();}
async function tambahProduk(){try{await api('POST','/api/produk',{sku:$('np-sku').value,barcode:$('np-barcode').value,nama:$('np-nama').value,kategori_id:+$('np-kat').value,harga_beli:+$('np-beli').value||0,harga_jual:+$('np-jual').value||0,stok:+$('np-stok').value||0,stok_minimum:+$('np-min').value||0});$('pesan-produk').textContent='';muatProduk();}catch(e){$('pesan-produk').textContent=e.message;}}
async function hapusProduk(id,nama){if(!confirm('Hapus produk '+nama+'?'))return;try{await api('DELETE','/api/produk/'+id);muatProduk();}catch(e){alert(e.message);}}
async function muatPelanggan(){const d=await api('GET',`/api/pelanggan?q=${encodeURIComponent($('pl-cari').value||'')}&limit=${LIMIT}&offset=${OFFSET_PL}`);
 $('tabel-pelanggan').innerHTML=d.data.map(r=>`<tr><td>${r.nama}</td><td>${r.telepon}</td><td class="angka">${r.poin}</td></tr>`).join('')||'<tr><td colspan="3">Tidak ada pelanggan yang cocok.</td></tr>';
 $('info-pl').textContent=`Menampilkan ${d.data.length} dari ${d.total} pelanggan (halaman ${Math.floor(OFFSET_PL/LIMIT)+1})`;}
function halamanPl(a){OFFSET_PL=Math.max(0,OFFSET_PL+a*LIMIT);muatPelanggan();}
async function tambahPelanggan(){try{await api('POST','/api/pelanggan',{nama:$('npl-nama').value,telepon:$('npl-telp').value});$('pesan-pelanggan').textContent='';muatPelanggan();muatPelangganSelect();}catch(e){$('pesan-pelanggan').textContent=e.message;}}
async function muatShift(){const d=await api('GET','/api/shift');
 $('shift-saya').innerHTML=d.terbuka?`<p>Shift terbuka sejak <b>${d.terbuka.dibuka_pada}</b> — kas awal ${rp(d.terbuka.kas_awal)}.</p>`:'<p class="kuning">Tidak ada shift yang sedang terbuka. Buka shift dulu sebelum mulai melayani kasir.</p>';
 $('tabel-shift').innerHTML=d.data.map(r=>`<tr><td>${r.kasir}</td><td>${r.dibuka_pada}</td><td>${r.ditutup_pada||'-'}</td><td class="angka">${rp(r.kas_awal)}</td><td class="angka">${r.tunai_tercatat===null?'-':rp(r.tunai_tercatat)}</td><td class="angka">${r.kas_akhir===null?'-':rp(r.kas_akhir)}</td><td class="angka ${r.selisih_besar?'peringatan':''}">${r.selisih===null?'-':rp(r.selisih)}</td><td>${badge(r.status)}${r.selisih_besar?' <span class="peringatan">selisih besar</span>':''}</td></tr>`).join('')||'<tr><td colspan="8">Belum ada shift.</td></tr>';}
async function bukaShift(){try{await api('POST','/api/shift/buka',{kas_awal:+$('s-kasawal').value||0});$('pesan-shift').textContent='';muatShift();}catch(e){$('pesan-shift').textContent=e.message;}}
async function tutupShift(){try{const d=await api('POST','/api/shift/tutup',{kas_akhir:+$('s-kasakhir').value||0});$('pesan-shift').className='pesan ok';$('pesan-shift').textContent='Shift ditutup. Selisih '+rp(d.selisih)+(d.selisih_besar?' — SELISIH MELEBIHI TOLERANSI Rp10.000.':'');muatShift();}catch(e){$('pesan-shift').className='pesan';$('pesan-shift').textContent=e.message;}}
async function muatAudit(){const d=await api('GET','/api/audit?limit=50');
 $('tabel-audit').innerHTML=d.data.map(r=>`<tr><td>${r.dibuat_pada}</td><td>${r.pengguna||'-'}</td><td>${r.aksi}</td><td>${r.entitas}</td><td>${r.detail||''}</td></tr>`).join('');}
(async()=>{try{const d=await api('GET','/api/me');SAYA=d.user;mulai();}catch(e){}})();
</script></body></html>
"""


def struk_html(trx, items):
    baris = "".join(
        f"<tr><td>{it['nama_produk']}</td><td class='angka'>{it['jumlah']} x {it['harga_snapshot']:,}</td>"
        f"<td class='angka'>{it['subtotal']:,}</td></tr>" for it in items)
    return f"""<!DOCTYPE html><html lang="id"><head><meta charset="utf-8"><title>Struk {trx['nomor_struk']}</title>
<style>body{{font-family:monospace,monospace;font-size:14px;max-width:360px;margin:20px auto;color:#111}}
h2,p{{text-align:center;margin:4px 0}}table{{width:100%;border-collapse:collapse}}td{{padding:3px 0;vertical-align:top}}
.angka{{text-align:right}}hr{{border:0;border-top:1px dashed #888}}button{{display:block;margin:16px auto;padding:8px 18px}}</style></head><body>
<h2>TOKO KELONTONG BERKAH</h2><p>Jl. Merdeka No. 12, Jakarta<br>Telp 021-555-0103</p><hr>
<p>Struk: {trx['nomor_struk']}<br>{trx['dibuat_pada']} · Kasir: {trx['kasir']}<br>Pelanggan: {trx['pelanggan'] or 'Umum'} · {trx['metode'].upper()}</p><hr>
<table>{baris}</table><hr>
<table>
<tr><td>Subtotal</td><td class="angka">Rp{trx['subtotal']:,}</td></tr>
<tr><td>Diskon item</td><td class="angka">-Rp{trx['diskon_item']:,}</td></tr>
<tr><td>Diskon transaksi ({trx['diskon_transaksi_persen']}%)</td><td class="angka">-Rp{trx['diskon_transaksi']:,}</td></tr>
<tr><td>Diskon member ({trx['diskon_member_persen']}%)</td><td class="angka">-Rp{trx['diskon_member']:,}</td></tr>
<tr><td>PPN 11%</td><td class="angka">Rp{trx['ppn']:,}</td></tr>
<tr><td><b>TOTAL</b></td><td class="angka"><b>Rp{trx['total']:,}</b></td></tr>
<tr><td>Dibayar ({trx['metode']})</td><td class="angka">Rp{trx['dibayar']:,}</td></tr>
<tr><td>Kembalian</td><td class="angka">Rp{trx['kembalian']:,}</td></tr>
</table><hr><p>Barang yang sudah dibeli tidak dapat ditukar<br>kecuali cacat — retur maks. 7 hari.<br>Terima kasih telah berbelanja.</p>
<button onclick="window.print()">Cetak Struk</button></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    # ---------- util ----------
    def kirim_json(self, obj, status=200, cookie=None):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(body)

    def kirim_teks(self, teks, status=200, ctype="text/html; charset=utf-8", nama_file=None):
        body = teks.encode() if isinstance(teks, str) else teks
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        if nama_file:
            self.send_header("Content-Disposition", f'attachment; filename="{nama_file}"')
        self.end_headers()
        self.wfile.write(body)

    def baca_json(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n == 0:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode())
        except Exception:
            return {}

    def user_saat_ini(self):
        ck = SimpleCookie(self.headers.get("Cookie") or "")
        if "sikasir_session" in ck:
            with LOCK:
                return SESSIONS.get(ck["sikasir_session"].value)
        return None

    def wajib_login(self):
        u = self.user_saat_ini()
        if not u:
            self.kirim_json({"error": "Belum login. Silakan masuk dulu."}, 401)
        return u

    def wajib_peran(self, *peran):
        u = self.wajib_login()
        if u and u["peran"] not in peran:
            self.kirim_json(
                {"error": "Akses ditolak: peran Anda tidak boleh melakukan ini."}, 403)
            return None
        return u

    @staticmethod
    def paginasi(q):
        try:
            limit = min(int(q.get("limit", 50)), 200)
        except ValueError:
            limit = 50
        try:
            offset = max(int(q.get("offset", 0)), 0)
        except ValueError:
            offset = 0
        return max(limit, 1), offset

    # ---------- routing ----------
    def do_GET(self):
        p = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(p.query).items()}
        path = p.path
        if path in ("/", "/index.html"):
            return self.kirim_teks(HTML)
        if path.startswith("/struk/"):
            u = self.wajib_login()
            if not u:
                return
            conn = connect()
            try:
                return self.api_struk(conn, path.split("/")[2])
            finally:
                conn.close()
        if path == "/api/me":
            u = self.wajib_login()
            if u:
                return self.kirim_json({"user": u})
            return
        if not path.startswith("/api/"):
            return self.kirim_json({"error": "Tidak ditemukan."}, 404)
        u = self.wajib_login()
        if not u:
            return
        conn = connect()
        try:
            if path == "/api/dashboard":
                return self.api_dashboard(conn)
            if path == "/api/kategori":
                rows = [dict(r) for r in conn.execute(
                    "SELECT id, nama FROM kategori ORDER BY nama ASC LIMIT 100")]
                return self.kirim_json({"data": rows})
            if path == "/api/produk":
                return self.api_produk_list(conn, q)
            if path == "/api/pelanggan":
                return self.api_pelanggan_list(conn, q)
            if path == "/api/transaksi":
                return self.api_transaksi_list(conn, q)
            if path.startswith("/api/transaksi/"):
                return self.api_transaksi_detail(conn, path.split("/")[3])
            if path == "/api/retur":
                return self.api_retur_list(conn, q)
            if path == "/api/shift":
                return self.api_shift_list(conn, u, q)
            if path == "/api/export/transaksi.csv":
                return self.api_export_transaksi(conn)
            if path == "/api/export/produk.csv":
                return self.api_export_produk(conn)
            if path == "/api/audit":
                if u["peran"] == "kasir":
                    return self.kirim_json({"error": "Akses ditolak: kasir tidak boleh melihat audit log."}, 403)
                return self.api_audit_list(conn, q)
            return self.kirim_json({"error": "Endpoint tidak ditemukan."}, 404)
        finally:
            conn.close()

    def do_POST(self):
        p = urlparse(self.path)
        path = p.path
        data = self.baca_json()
        if path == "/api/login":
            return self.api_login(data)
        if path == "/api/logout":
            ck = SimpleCookie(self.headers.get("Cookie") or "")
            if "sikasir_session" in ck:
                with LOCK:
                    SESSIONS.pop(ck["sikasir_session"].value, None)
            return self.kirim_json({"ok": True}, cookie="sikasir_session=; HttpOnly; Path=/; Max-Age=0")
        u = self.wajib_login()
        if not u:
            return
        conn = connect()
        try:
            if path == "/api/produk":
                if u["peran"] not in ("admin", "manajer"):
                    return self.kirim_json({"error": "Akses ditolak: hanya admin/manajer yang boleh menambah produk."}, 403)
                return self.api_produk_buat(conn, u, data)
            if path == "/api/pelanggan":
                return self.api_pelanggan_buat(conn, u, data)
            if path == "/api/transaksi":
                return self.api_transaksi_buat(conn, u, data)
            if path == "/api/retur":
                return self.api_retur_buat(conn, u, data)
            if path == "/api/shift/buka":
                return self.api_shift_buka(conn, u, data)
            if path == "/api/shift/tutup":
                return self.api_shift_tutup(conn, u, data)
            return self.kirim_json({"error": "Endpoint tidak ditemukan."}, 404)
        except ValueError as e:
            conn.rollback()
            return self.kirim_json({"error": str(e)}, 400)
        finally:
            conn.close()

    def do_PUT(self):
        p = urlparse(self.path)
        data = self.baca_json()
        u = self.wajib_login()
        if not u:
            return
        conn = connect()
        try:
            if p.path.startswith("/api/produk/"):
                if u["peran"] not in ("admin", "manajer"):
                    return self.kirim_json({"error": "Akses ditolak: hanya admin/manajer yang boleh mengubah produk."}, 403)
                return self.api_produk_ubah(conn, u, p.path.split("/")[3], data)
            if p.path.startswith("/api/pelanggan/"):
                return self.api_pelanggan_ubah(conn, u, p.path.split("/")[3], data)
            return self.kirim_json({"error": "Endpoint tidak ditemukan."}, 404)
        except ValueError as e:
            conn.rollback()
            return self.kirim_json({"error": str(e)}, 400)
        finally:
            conn.close()

    def do_DELETE(self):
        p = urlparse(self.path)
        u = self.wajib_login()
        if not u:
            return
        if p.path.startswith("/api/produk/"):
            if u["peran"] not in ("admin", "manajer"):
                return self.kirim_json({"error": "Akses ditolak: hanya admin/manajer yang boleh menghapus produk."}, 403)
            conn = connect()
            try:
                cur = conn.execute("DELETE FROM produk WHERE id=?", (p.path.split("/")[3],))
                if cur.rowcount == 0:
                    return self.kirim_json({"error": "Produk tidak ditemukan."}, 404)
                audit(conn, u["id"], "hapus", "produk", int(p.path.split("/")[3]))
                conn.commit()
                return self.kirim_json({"ok": True})
            except sqlite3.IntegrityError:
                conn.rollback()
                return self.kirim_json({"error": "Produk sudah dipakai transaksi, tidak bisa dihapus."}, 409)
            finally:
                conn.close()
        return self.kirim_json({"error": "Endpoint tidak ditemukan."}, 404)

    # ---------- API ----------
    def api_login(self, data):
        conn = connect()
        try:
            row = conn.execute(
                "SELECT id, username, password_hash, salt, nama, peran, aktif FROM users WHERE username=?",
                (data.get("username", ""),)).fetchone()
            if not row or not row["aktif"] or not verify_password(data.get("password", ""), row["password_hash"], row["salt"]):
                return self.kirim_json({"error": "Username atau password salah."}, 401)
            user = {"id": row["id"], "username": row["username"], "nama": row["nama"],
                    "peran": row["peran"]}
            token = secrets.token_urlsafe(32)
            with LOCK:
                SESSIONS[token] = user
            audit(conn, user["id"], "login", "users", user["id"])
            conn.commit()
            return self.kirim_json({"user": user}, cookie=f"sikasir_session={token}; HttpOnly; Path=/; SameSite=Lax")
        finally:
            conn.close()

    def api_dashboard(self, conn):
        hari_ini = datetime.date.today().isoformat()
        tujuh_hari_lalu = (datetime.date.today() - datetime.timedelta(days=6)).isoformat()
        omzet = conn.execute(
            "SELECT COALESCE(SUM(total),0) AS c FROM transaksi "
            "WHERE substr(dibuat_pada,1,10)=? AND status='lunas'", (hari_ini,)).fetchone()["c"]
        jumlah = conn.execute(
            "SELECT COUNT(id) AS c FROM transaksi "
            "WHERE substr(dibuat_pada,1,10)=? AND status='lunas'", (hari_ini,)).fetchone()["c"]
        rata = round(omzet / jumlah) if jumlah else 0
        terlaris = [dict(r) for r in conn.execute(
            "SELECT ti.nama_produk AS nama, SUM(ti.jumlah) AS terjual, "
            "SUM(ti.subtotal) AS omzet FROM transaksi_item ti "
            "JOIN transaksi t ON t.id=ti.transaksi_id "
            "WHERE substr(t.dibuat_pada,1,10)>=? AND t.status='lunas' "
            "GROUP BY ti.produk_id ORDER BY terjual DESC LIMIT 5", (tujuh_hari_lalu,))]
        menipis = [dict(r) for r in conn.execute(
            "SELECT id, sku, nama, stok, stok_minimum FROM produk "
            "WHERE aktif=1 AND stok <= stok_minimum ORDER BY stok ASC LIMIT 20")]
        per_hari = {r["tanggal"]: dict(r) for r in conn.execute(
            "SELECT substr(dibuat_pada,1,10) AS tanggal, COUNT(id) AS jumlah_transaksi, "
            "COALESCE(SUM(total),0) AS omzet FROM transaksi "
            "WHERE substr(dibuat_pada,1,10)>=? AND status='lunas' "
            "GROUP BY substr(dibuat_pada,1,10)", (tujuh_hari_lalu,))}
        harian = []
        for i in range(6, -1, -1):
            tgl = (datetime.date.today() - datetime.timedelta(days=i)).isoformat()
            harian.append({"tanggal": tgl,
                           "jumlah_transaksi": per_hari.get(tgl, {}).get("jumlah_transaksi", 0),
                           "omzet": per_hari.get(tgl, {}).get("omzet", 0)})
        return self.kirim_json({
            "omzet_hari_ini": omzet, "jumlah_transaksi_hari_ini": jumlah,
            "rata_nilai_belanja": rata, "produk_terlaris_7_hari": terlaris,
            "stok_menipis": menipis, "penjualan_7_hari": harian})

    def api_struk(self, conn, trx_id):
        trx = conn.execute(
            "SELECT t.id AS id, t.nomor_struk AS nomor_struk, u.nama AS kasir, "
            "p.nama AS pelanggan, t.metode AS metode, t.subtotal AS subtotal, "
            "t.diskon_item AS diskon_item, t.diskon_transaksi AS diskon_transaksi, "
            "t.diskon_transaksi_persen AS diskon_transaksi_persen, "
            "t.diskon_member AS diskon_member, t.diskon_member_persen AS diskon_member_persen, "
            "t.ppn AS ppn, t.total AS total, t.dibayar AS dibayar, t.kembalian AS kembalian, "
            "t.dibuat_pada AS dibuat_pada FROM transaksi t "
            "JOIN users u ON u.id=t.kasir_id LEFT JOIN pelanggan p ON p.id=t.pelanggan_id "
            "WHERE t.id=?", (trx_id,)).fetchone()
        if not trx:
            return self.kirim_json({"error": "Transaksi tidak ditemukan."}, 404)
        items = [dict(r) for r in conn.execute(
            "SELECT nama_produk, harga_snapshot, jumlah, subtotal FROM transaksi_item "
            "WHERE transaksi_id=? ORDER BY id ASC", (trx_id,))]
        return self.kirim_teks(struk_html(dict(trx), items))

    def api_produk_list(self, conn, q):
        limit, offset = self.paginasi(q)
        cari = "%" + q.get("q", "") + "%"
        kat = q.get("kategori_id") or None
        menipis = q.get("stok_menipis") == "1"
        where = "WHERE (p.nama LIKE ? OR p.sku LIKE ? OR p.barcode LIKE ?) "
        params = [cari, cari, cari]
        if kat:
            where += "AND p.kategori_id=? "
            params.append(int(kat))
        if menipis:
            where += "AND p.stok <= p.stok_minimum "
        total = conn.execute(
            f"SELECT COUNT(p.id) AS c FROM produk p {where}", params).fetchone()["c"]
        rows = [dict(r) for r in conn.execute(
            "SELECT p.id AS id, p.sku AS sku, p.barcode AS barcode, p.nama AS nama, "
            "k.nama AS kategori, p.harga_beli AS harga_beli, p.harga_jual AS harga_jual, "
            "p.stok AS stok, p.stok_minimum AS stok_minimum, p.aktif AS aktif "
            "FROM produk p JOIN kategori k ON k.id=p.kategori_id "
            f"{where} ORDER BY p.nama ASC LIMIT ? OFFSET ?",
            params + [limit, offset])]
        return self.kirim_json({"data": rows, "total": total, "limit": limit, "offset": offset})

    def api_produk_buat(self, conn, u, d):
        sku = str(d.get("sku", "")).strip()
        barcode = str(d.get("barcode", "")).strip()
        nama = str(d.get("nama", "")).strip()
        if not sku or not barcode or not nama or not d.get("kategori_id"):
            return self.kirim_json({"error": "SKU, barcode, nama, dan kategori wajib diisi."}, 400)
        try:
            beli, jual = int(d.get("harga_beli", 0)), int(d.get("harga_jual", 0))
            stok, smin = int(d.get("stok", 0)), int(d.get("stok_minimum", 0))
        except (TypeError, ValueError):
            return self.kirim_json({"error": "Harga dan stok harus berupa angka."}, 400)
        if beli < 0 or jual < 0 or stok < 0 or smin < 0:
            return self.kirim_json({"error": "Harga dan stok tidak boleh negatif."}, 400)
        if jual < beli:
            return self.kirim_json({"error": "Harga jual tidak boleh di bawah harga beli."}, 400)
        try:
            cur = conn.execute(
                "INSERT INTO produk (sku, barcode, nama, kategori_id, harga_beli, "
                "harga_jual, stok, stok_minimum) VALUES (?,?,?,?,?,?,?,?)",
                (sku, barcode, nama, d["kategori_id"], beli, jual, stok, smin))
            audit(conn, u["id"], "buat", "produk", cur.lastrowid, nama)
            conn.commit()
            return self.kirim_json({"id": cur.lastrowid}, 201)
        except sqlite3.IntegrityError as e:
            conn.rollback()
            return self.kirim_json({"error": f"Gagal menyimpan produk: {e}"}, 409)

    def api_produk_ubah(self, conn, u, pid, d):
        row = conn.execute(
            "SELECT id, sku, barcode, nama, kategori_id, harga_beli, harga_jual, "
            "stok, stok_minimum FROM produk WHERE id=?", (pid,)).fetchone()
        if not row:
            return self.kirim_json({"error": "Produk tidak ditemukan."}, 404)
        try:
            beli = int(d.get("harga_beli", row["harga_beli"]))
            jual = int(d.get("harga_jual", row["harga_jual"]))
            stok = int(d.get("stok", row["stok"]))
            smin = int(d.get("stok_minimum", row["stok_minimum"]))
        except (TypeError, ValueError):
            return self.kirim_json({"error": "Harga dan stok harus berupa angka."}, 400)
        if beli < 0 or jual < 0 or stok < 0 or smin < 0:
            return self.kirim_json({"error": "Harga dan stok tidak boleh negatif."}, 400)
        if jual < beli:
            return self.kirim_json({"error": "Harga jual tidak boleh di bawah harga beli."}, 400)
        try:
            conn.execute(
                "UPDATE produk SET sku=?, barcode=?, nama=?, kategori_id=?, harga_beli=?, "
                "harga_jual=?, stok=?, stok_minimum=? WHERE id=?",
                (d.get("sku", row["sku"]), d.get("barcode", row["barcode"]),
                 d.get("nama", row["nama"]), d.get("kategori_id", row["kategori_id"]),
                 beli, jual, stok, smin, pid))
            audit(conn, u["id"], "ubah", "produk", int(pid), d.get("nama", row["nama"]))
            conn.commit()
            return self.kirim_json({"ok": True})
        except sqlite3.IntegrityError as e:
            conn.rollback()
            return self.kirim_json({"error": f"Gagal mengubah produk: {e}"}, 409)

    def api_pelanggan_list(self, conn, q):
        limit, offset = self.paginasi(q)
        cari = "%" + q.get("q", "") + "%"
        total = conn.execute(
            "SELECT COUNT(id) AS c FROM pelanggan WHERE nama LIKE ? OR telepon LIKE ?",
            (cari, cari)).fetchone()["c"]
        rows = [dict(r) for r in conn.execute(
            "SELECT id, nama, telepon, poin FROM pelanggan "
            "WHERE nama LIKE ? OR telepon LIKE ? ORDER BY nama ASC LIMIT ? OFFSET ?",
            (cari, cari, limit, offset))]
        return self.kirim_json({"data": rows, "total": total, "limit": limit, "offset": offset})

    def api_pelanggan_buat(self, conn, u, d):
        nama = str(d.get("nama", "")).strip()
        telepon = str(d.get("telepon", "")).strip()
        if not nama or not telepon:
            return self.kirim_json({"error": "Nama dan telepon wajib diisi."}, 400)
        try:
            cur = conn.execute("INSERT INTO pelanggan (nama, telepon) VALUES (?,?)",
                               (nama, telepon))
            audit(conn, u["id"], "buat", "pelanggan", cur.lastrowid, nama)
            conn.commit()
            return self.kirim_json({"id": cur.lastrowid}, 201)
        except sqlite3.IntegrityError:
            conn.rollback()
            return self.kirim_json({"error": "Nomor telepon sudah terdaftar."}, 409)

    def api_pelanggan_ubah(self, conn, u, pid, d):
        row = conn.execute("SELECT id, nama, telepon FROM pelanggan WHERE id=?", (pid,)).fetchone()
        if not row:
            return self.kirim_json({"error": "Pelanggan tidak ditemukan."}, 404)
        try:
            conn.execute("UPDATE pelanggan SET nama=?, telepon=? WHERE id=?",
                         (d.get("nama", row["nama"]), d.get("telepon", row["telepon"]), pid))
            audit(conn, u["id"], "ubah", "pelanggan", int(pid))
            conn.commit()
            return self.kirim_json({"ok": True})
        except sqlite3.IntegrityError:
            conn.rollback()
            return self.kirim_json({"error": "Nomor telepon sudah terdaftar."}, 409)

    def api_transaksi_buat(self, conn, u, d):
        try:
            hasil = proses_transaksi(
                conn, u["id"], d.get("items", []), d.get("metode", "tunai"),
                d.get("dibayar", 0), d.get("diskon_transaksi_persen", 0),
                d.get("pelanggan_id"))
        except ValueError as e:
            return self.kirim_json({"error": str(e)}, 400)
        return self.kirim_json(hasil, 201)

    def api_transaksi_list(self, conn, q):
        limit, offset = self.paginasi(q)
        cari = "%" + q.get("q", "") + "%"
        status = q.get("status") or None
        metode = q.get("metode") or None
        tanggal = q.get("tanggal") or None
        where = "WHERE t.nomor_struk LIKE ? AND (? IS NULL OR t.status=?) AND (? IS NULL OR t.metode=?) AND (? IS NULL OR substr(t.dibuat_pada,1,10)=?)"
        params = [cari, status, status, metode, metode, tanggal, tanggal]
        total = conn.execute(
            f"SELECT COUNT(t.id) AS c FROM transaksi t {where}", params).fetchone()["c"]
        rows = [dict(r) for r in conn.execute(
            "SELECT t.id AS id, t.nomor_struk AS nomor_struk, t.dibuat_pada AS dibuat_pada, "
            "u.nama AS kasir, p.nama AS pelanggan, t.metode AS metode, t.total AS total, "
            "t.status AS status FROM transaksi t JOIN users u ON u.id=t.kasir_id "
            "LEFT JOIN pelanggan p ON p.id=t.pelanggan_id "
            f"{where} ORDER BY t.id DESC LIMIT ? OFFSET ?",
            params + [limit, offset])]
        return self.kirim_json({"data": rows, "total": total, "limit": limit, "offset": offset})

    def api_transaksi_detail(self, conn, trx_id):
        trx = conn.execute(
            "SELECT t.id AS id, t.nomor_struk AS nomor_struk, u.nama AS kasir, "
            "p.nama AS pelanggan, t.metode AS metode, t.subtotal AS subtotal, "
            "t.diskon_item AS diskon_item, t.diskon_transaksi AS diskon_transaksi, "
            "t.diskon_transaksi_persen AS diskon_transaksi_persen, "
            "t.diskon_member AS diskon_member, t.diskon_member_persen AS diskon_member_persen, "
            "t.ppn AS ppn, t.total AS total, t.dibayar AS dibayar, t.kembalian AS kembalian, "
            "t.status AS status, t.dibuat_pada AS dibuat_pada FROM transaksi t "
            "JOIN users u ON u.id=t.kasir_id LEFT JOIN pelanggan p ON p.id=t.pelanggan_id "
            "WHERE t.id=?", (trx_id,)).fetchone()
        if not trx:
            return self.kirim_json({"error": "Transaksi tidak ditemukan."}, 404)
        items = [dict(r) for r in conn.execute(
            "SELECT ti.id AS id, ti.produk_id AS produk_id, ti.nama_produk AS nama_produk, "
            "ti.harga_snapshot AS harga_snapshot, ti.jumlah AS jumlah, "
            "ti.diskon_persen AS diskon_persen, ti.subtotal AS subtotal, "
            "COALESCE((SELECT SUM(jumlah) FROM retur_item ri WHERE ri.transaksi_item_id=ti.id),0) AS sudah_diretur "
            "FROM transaksi_item ti WHERE ti.transaksi_id=? ORDER BY ti.id ASC", (trx_id,))]
        hasil = dict(trx)
        hasil["items"] = items
        return self.kirim_json(hasil)

    def api_retur_buat(self, conn, u, d):
        try:
            hasil = proses_retur(conn, u["id"], d.get("transaksi_id"),
                                 d.get("items", []), d.get("alasan", ""))
        except ValueError as e:
            return self.kirim_json({"error": str(e)}, 400)
        return self.kirim_json(hasil, 201)

    def api_retur_list(self, conn, q):
        limit, offset = self.paginasi(q)
        rows = [dict(r) for r in conn.execute(
            "SELECT r.id AS id, t.nomor_struk AS nomor_struk, u.nama AS kasir, "
            "r.alasan AS alasan, r.total_refund AS total_refund, r.dibuat_pada AS dibuat_pada "
            "FROM retur r JOIN transaksi t ON t.id=r.transaksi_id "
            "JOIN users u ON u.id=r.kasir_id ORDER BY r.id DESC LIMIT ? OFFSET ?",
            (limit, offset))]
        total = conn.execute("SELECT COUNT(id) AS c FROM retur").fetchone()["c"]
        return self.kirim_json({"data": rows, "total": total, "limit": limit, "offset": offset})

    def api_shift_list(self, conn, u, q):
        limit, offset = self.paginasi(q)
        terbuka = None
        sh = shift_terbuka(conn, u["id"])
        if sh:
            terbuka = dict(sh)
        if u["peran"] in ("admin", "manajer"):
            rows = [dict(r) for r in conn.execute(
                "SELECT s.id AS id, u.nama AS kasir, s.kas_awal AS kas_awal, "
                "s.kas_akhir AS kas_akhir, s.tunai_tercatat AS tunai_tercatat, "
                "s.selisih AS selisih, s.selisih_besar AS selisih_besar, s.status AS status, "
                "s.dibuka_pada AS dibuka_pada, s.ditutup_pada AS ditutup_pada "
                "FROM shift s JOIN users u ON u.id=s.kasir_id "
                "ORDER BY s.id DESC LIMIT ? OFFSET ?", (limit, offset))]
        else:
            rows = [dict(r) for r in conn.execute(
                "SELECT s.id AS id, u.nama AS kasir, s.kas_awal AS kas_awal, "
                "s.kas_akhir AS kas_akhir, s.tunai_tercatat AS tunai_tercatat, "
                "s.selisih AS selisih, s.selisih_besar AS selisih_besar, s.status AS status, "
                "s.dibuka_pada AS dibuka_pada, s.ditutup_pada AS ditutup_pada "
                "FROM shift s JOIN users u ON u.id=s.kasir_id WHERE s.kasir_id=? "
                "ORDER BY s.id DESC LIMIT ? OFFSET ?", (u["id"], limit, offset))]
        return self.kirim_json({"data": rows, "terbuka": terbuka})

    def api_shift_buka(self, conn, u, d):
        try:
            kas_awal = int(d.get("kas_awal", 0))
        except (TypeError, ValueError):
            return self.kirim_json({"error": "Kas awal harus berupa angka."}, 400)
        if kas_awal < 0:
            return self.kirim_json({"error": "Kas awal tidak boleh negatif."}, 400)
        if shift_terbuka(conn, u["id"]):
            return self.kirim_json({"error": "Masih ada shift yang terbuka. Tutup dulu shift sebelumnya."}, 400)
        cur = conn.execute("INSERT INTO shift (kasir_id, kas_awal) VALUES (?,?)",
                           (u["id"], kas_awal))
        audit(conn, u["id"], "buka_shift", "shift", cur.lastrowid, f"kas awal Rp{kas_awal:,}")
        conn.commit()
        return self.kirim_json({"id": cur.lastrowid}, 201)

    def api_shift_tutup(self, conn, u, d):
        try:
            kas_akhir = int(d.get("kas_akhir", 0))
        except (TypeError, ValueError):
            return self.kirim_json({"error": "Kas akhir harus berupa angka."}, 400)
        if kas_akhir < 0:
            return self.kirim_json({"error": "Kas akhir tidak boleh negatif."}, 400)
        try:
            hasil = tutup_shift(conn, u["id"], kas_akhir)
        except ValueError as e:
            return self.kirim_json({"error": str(e)}, 400)
        return self.kirim_json(hasil)

    def api_audit_list(self, conn, q):
        limit, offset = self.paginasi(q)
        rows = [dict(r) for r in conn.execute(
            "SELECT a.id AS id, u.nama AS pengguna, a.aksi AS aksi, a.entitas AS entitas, "
            "a.entitas_id AS entitas_id, a.detail AS detail, a.dibuat_pada AS dibuat_pada "
            "FROM audit_log a LEFT JOIN users u ON u.id=a.user_id "
            "ORDER BY a.id DESC LIMIT ? OFFSET ?", (limit, offset))]
        return self.kirim_json({"data": rows})

    def _csv_response(self, header, rows, nama):
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(header)
        w.writerows(rows)
        return self.kirim_teks(buf.getvalue(), ctype="text/csv; charset=utf-8", nama_file=nama)

    def api_export_transaksi(self, conn):
        rows = conn.execute(
            "SELECT t.nomor_struk, t.dibuat_pada, u.nama, p.nama, t.metode, "
            "t.subtotal, t.diskon_item, t.diskon_transaksi, t.diskon_member, t.ppn, "
            "t.total, t.dibayar, t.kembalian, t.status FROM transaksi t "
            "JOIN users u ON u.id=t.kasir_id LEFT JOIN pelanggan p ON p.id=t.pelanggan_id "
            "ORDER BY t.id DESC LIMIT 1000").fetchall()
        return self._csv_response(
            ["nomor_struk", "dibuat_pada", "kasir", "pelanggan", "metode", "subtotal",
             "diskon_item", "diskon_transaksi", "diskon_member", "ppn", "total",
             "dibayar", "kembalian", "status"],
            [tuple(r) for r in rows], "transaksi.csv")

    def api_export_produk(self, conn):
        rows = conn.execute(
            "SELECT p.sku, p.barcode, p.nama, k.nama, p.harga_beli, p.harga_jual, "
            "p.stok, p.stok_minimum FROM produk p JOIN kategori k ON k.id=p.kategori_id "
            "ORDER BY p.nama ASC LIMIT 1000").fetchall()
        return self._csv_response(
            ["sku", "barcode", "nama", "kategori", "harga_beli", "harga_jual",
             "stok", "stok_minimum"],
            [tuple(r) for r in rows], "produk.csv")


def main():
    init_db()
    port = int(os.environ.get("PORT", "8000"))
    srv = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print(f"SIKASIR-ERP berjalan di http://localhost:{port}  (DB: {DB_PATH})")
    srv.serve_forever()


if __name__ == "__main__":
    main()

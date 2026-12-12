# SIKASIR-ERP — Penjualan & Kasir Terpadu

Aplikasi Hari ke-3 dari program **365 Aplikasi Enterprise**: satu aplikasi
sistem informasi berbeda setiap hari, dibangun lengkap dari analisis sampai
audit.

SIKASIR-ERP mengelola penjualan toko kelontong/retail **satu sumber**:
produk (SKU & barcode unik, stok, stok minimum), pelanggan member (diskon 5%
+ poin loyalitas), transaksi penjualan multi-item dengan harga snapshot,
diskon per item & diskon transaksi (maks 30%), PPN 11% setelah diskon,
pembayaran tunai/kartu/QRIS, nomor struk unik, retur maksimal 7 hari,
shift kasir dengan rekonsiliasi selisih kas, dashboard KPI, dan audit log.

## Screenshot

**Halaman login**

![Halaman login](docs/screenshots/login.png)

**Dashboard KPI penjualan dan stok menipis**

![Dashboard KPI penjualan dan stok menipis](docs/screenshots/dashboard.png)

**Kasir (POS) dengan keranjang belanja**

![Kasir (POS) dengan keranjang belanja](docs/screenshots/kasir-pos.png)

## Cara Menjalankan

Tanpa instal apa pun — cukup Python 3.12:

```bash
python3 app.py
```

Lalu buka http://localhost:8000

- Port bisa diganti: `PORT=9000 python3 app.py`
- Path database bisa diganti: `SIKASIR_DB=/data/sikasir.db python3 app.py`
- Database dibuat dan di-seed otomatis saat pertama kali jalan.
- Seed manual: `python3 seed.py`

### Docker

```bash
docker build -t sikasir-erp .
docker run -p 8000:8000 sikasir-erp
```

## Akun Demo

| Username | Password | Peran |
|---|---|---|
| `admin` | `admin123` | Admin — semua hak |
| `manajer` | `manajer123` | Manajer — CRUD produk/pelanggan, transaksi, retur, shift, ekspor, audit |
| `kasir` | `kasir123` | Kasir — penjualan, retur, shift sendiri; tidak boleh kelola produk atau lihat audit log |

## Fitur

- Login/logout, password ter-hash PBKDF2 (200.000 iterasi), session cookie HttpOnly, RBAC 3 peran
- Dashboard KPI: omzet hari ini, jumlah transaksi hari ini, rata-rata nilai belanja, produk terlaris 7 hari, stok menipis, penjualan 7 hari
- POS kasir: keranjang multi-item, cari produk (nama/SKU/barcode), member, diskon transaksi, tunai/kartu/QRIS, kembalian otomatis, cetak struk
- CRUD produk (SKU & barcode unik, harga jual tidak boleh di bawah harga beli) dan pelanggan (telepon unik, poin loyalitas)
- Retur: maksimal 7 hari setelah transaksi, stok kembali, refund proporsional tercatat, retur penuh membatalkan transaksi
- Shift kasir: buka (kas awal) dan tutup (kas akhir, selisih dihitung, selisih di luar Rp10.000 ditandai)
- Daftar transaksi & produk berpaginasi, pencarian dan filter
- Ekspor CSV transaksi & produk
- Audit log semua aksi penting
- Seed realistis Bahasa Indonesia: 5 kategori, 15 produk toko kelontong, 5 pelanggan, 5 transaksi contoh (8–10 Des 2026) + 1 retur contoh

## Aturan Bisnis

- Harga jual **tidak boleh di bawah harga beli** (ditolak server).
- Stok **tidak boleh negatif**; penjualan yang melebihi stok ditolak dan stok tidak berubah.
- Diskon per item dan diskon transaksi masing-masing **maksimal 30%**.
- Member mendapat **diskon tambahan 5%** dan **1 poin per Rp10.000** total belanja.
- **PPN 11%** dihitung setelah seluruh diskon.
- Pembayaran **tunai kurang dari total ditolak**; kembalian dihitung server.
- Retur hanya untuk transaksi **lunas** dan **maksimal 7 hari** setelah transaksi; item yang sudah diretur penuh tidak bisa diretur lagi.
- Satu kasir hanya boleh punya **satu shift terbuka**; selisih kas di luar **Rp10.000** ditandai.
- Nomor struk unik format **SIK-YYYYMMDD-XXXX**.

## Teknologi

Python 3.12 **standard library saja** (`http.server`, `sqlite3`, `hashlib`,
`hmac`, `secrets`, `csv`, `unittest`) + SQLite + frontend vanilla
HTML/CSS/JS yang diserve aplikasi yang sama. Tanpa `pip install`.

## Struktur

```
app.py          Server + API + halaman web (entrypoint)
schema.sql      DDL database ternormalisasi 3NF + index
seed.py         Data awal (akun demo, kategori, produk, pelanggan, transaksi, retur)
tests/          Test unittest (login, RBAC, produk, transaksi, retur, shift, dashboard, ekspor)
docs/           01 SRS · 02 Analisis Sistem · 03 Arsitektur Database ·
                04 Analisis Data · 05 UI/UX · 06 Audit
Dockerfile      python:3.12-slim
```

## Test

```bash
python3 -m unittest discover -s tests -v
```

Hasil terakhir: **38 test, semua lulus** (detail di `docs/06-AUDIT.md`).

## Tampilan (teks)

```
SIKASIR-ERP — Dashboard
[Kartu] Omzet Hari Ini Rp277.195 · Transaksi Hari Ini 2 · Rata-rata Belanja Rp138.598 · Terlaris: Mie Instan Goreng (15 terjual)
[Panel] Penjualan 7 Hari: 10 Des 2 transaksi Rp277.195 · 9 Des 2 transaksi · 8 Des 1 transaksi
[Panel] Stok Menipis: Biskuit Cokelat 200 g — stok 5 (minimum 10)
[Panel] Produk Terlaris 7 Hari: Mie Instan Goreng 15 · Air Mineral 600 ml 12 · Sabun Mandi Batang 3
```

## API JSON

`/api/login`, `/api/me`, `/api/dashboard`, `/api/kategori`, `/api/produk`,
`/api/pelanggan`, `/api/transaksi`, `/api/transaksi/{id}`, `/api/retur`,
`/api/shift`, `/api/shift/buka`, `/api/shift/tutup`, `/api/audit`,
`/api/export/transaksi.csv`, `/api/export/produk.csv`, `/struk/{id}`

## Lisensi

MIT — lihat `LICENSE`.

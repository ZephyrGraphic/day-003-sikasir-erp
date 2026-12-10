# 03 — Arsitektur Database: SIKASIR-ERP

**Aplikasi:** SIKASIR-ERP — Penjualan & Kasir Terpadu
**Hari ke-3 program 365 Aplikasi Enterprise · 10 Desember 2026**
**Prinsip (skill database-architecture):** pola query dirancang dulu; skema
3NF; index hanya pada kolom WHERE/JOIN/ORDER BY yang nyata; parameterized
query selalu; tidak ada `SELECT *`; list selalu LIMIT/OFFSET.

## 1. Pola query dulu (query nyata aplikasi → kebutuhan skema)

| # | Query nyata | Kolom yang dipakai |
|---|---|---|
| Q1 | Cari produk di POS (nama/SKU/barcode LIKE) + filter kategori + stok menipis | `produk.nama`, `sku`, `barcode`, `kategori_id`, `stok`, `stok_minimum` |
| Q2 | Daftar transaksi per tanggal/status/metode/kasir (terbaru dulu) | `transaksi.dibuat_pada`, `status`, `metode`, `kasir_id` |
| Q3 | Detail transaksi + item (struk & retur) | `transaksi_item.transaksi_id` |
| Q4 | Cek sudah diretur berapa per item | `retur_item.transaksi_item_id` |
| Q5 | Dashboard: omzet & jumlah transaksi hari ini; penjualan 7 hari | `transaksi.dibuat_pada`, `status` |
| Q6 | Produk terlaris 7 hari (GROUP BY produk) | `transaksi_item.produk_id`, `transaksi.dibuat_pada` |
| Q7 | Stok menipis (`stok <= stok_minimum`) | `produk.stok`, `stok_minimum` |
| Q8 | Shift terbuka per kasir | `shift.kasir_id`, `status` |
| Q9 | Tunai & refund per shift (rekonsiliasi) | `transaksi.shift_id`, `retur.shift_id` |
| Q10 | Audit log terbaru | `audit_log.dibuat_pada`, `user_id` |
| Q11 | Pelanggan per telepon (cek duplikat & pilih member) | `pelanggan.telepon` (UNIQUE) |
| Q12 | Nomor struk hari ini (urutan harian) | `transaksi.nomor_struk` (UNIQUE), `dibuat_pada` |

## 2. ERD tekstual

```
users 1───* transaksi (kasir_id)      users 1───* shift (kasir_id)
users 1───* retur (kasir_id)          users 1───* audit_log (user_id)
kategori 1───* produk (kategori_id)
produk 1───* transaksi_item (produk_id)
pelanggan 1───* transaksi (pelanggan_id, nullable)
shift 1───* transaksi (shift_id, nullable)
shift 1───* retur (shift_id, nullable)
transaksi 1───* transaksi_item (transaksi_id)
transaksi 1───* retur (transaksi_id)
retur 1───* retur_item (retur_id)
transaksi_item 1───* retur_item (transaksi_item_id)
```

## 3. Tabel (3NF)

- **users** — akun + peran (`admin`/`manajer`/`kasir`), password hash PBKDF2
  + salt. `username` UNIQUE.
- **kategori** — master kategori produk, `nama` UNIQUE.
- **produk** — `sku` UNIQUE, `barcode` UNIQUE, `kategori_id` FK,
  `harga_beli`, `harga_jual` (CHECK `harga_jual >= harga_beli`),
  `stok` (CHECK `>= 0`), `stok_minimum`.
- **pelanggan** — `telepon` UNIQUE, `poin` (CHECK `>= 0`).
- **shift** — `kasir_id` FK, `kas_awal`, `kas_akhir`, `tunai_tercatat`
  (kas yang diharapkan), `selisih`, `selisih_besar` (0/1), `status`
  (`buka`/`tutup`). Partial unique index: satu shift `buka` per kasir.
- **transaksi** — `nomor_struk` UNIQUE, `kasir_id`, `pelanggan_id`
  (nullable), `shift_id` (nullable), rincian uang yang sudah dihitung
  (`subtotal`, `diskon_item`, `diskon_transaksi` + persennya, `diskon_member`
  + persennya, `ppn`, `total`), `metode` (`tunai`/`kartu`/`qris`),
  `dibayar`, `kembalian`, `status` (`lunas`/`dibatalkan`).
- **transaksi_item** — snapshot penjualan: `nama_produk` dan
  `harga_snapshot` disalin dari produk saat transaksi, `jumlah`,
  `diskon_persen` (0–30), `subtotal` per item. Inilah yang membuat struk
  lama tidak berubah bila harga produk diubah kemudian.
- **retur** — `transaksi_id` FK, `kasir_id`, `shift_id`, `alasan`,
  `total_refund`.
- **retur_item** — `transaksi_item_id` FK, `jumlah`, `nilai_refund`.
- **audit_log** — `user_id`, `aksi`, `entitas`, `entitas_id`, `detail`.

Semua uang INTEGER rupiah. Tidak ada kolom turunan yang bisa dihitung dari
kolom lain kecuali yang sengaja disimpan sebagai jejak audit keuangan
(`subtotal`, `ppn`, `total` di `transaksi` dan `subtotal` di
`transaksi_item` — nilai historis yang tidak boleh berubah bila aturan
berubah).

## 4. Index (hanya dari pola query nyata di §1)

```sql
idx_produk_kategori    ON produk(kategori_id)            -- Q1
idx_produk_nama        ON produk(nama)                   -- Q1
idx_produk_stok        ON produk(stok, stok_minimum)     -- Q7
idx_transaksi_tanggal  ON transaksi(dibuat_pada, status) -- Q2, Q5
idx_transaksi_kasir    ON transaksi(kasir_id, dibuat_pada) -- Q2
idx_transaksi_shift    ON transaksi(shift_id)            -- Q9
idx_transaksi_item     ON transaksi_item(transaksi_id)   -- Q3, Q6
idx_retur_transaksi    ON retur(transaksi_id)            -- Q4
idx_retur_item         ON retur_item(transaksi_item_id)  -- Q4
idx_shift_kasir        ON shift(kasir_id, status)        -- Q8
idx_shift_satu_terbuka ON shift(kasir_id) WHERE status='buka' -- aturan 1 shift
idx_audit_user         ON audit_log(user_id, dibuat_pada) -- Q10
-- UNIQUE yang sekaligus jadi index: users.username, produk.sku, produk.barcode,
-- pelanggan.telepon, transaksi.nomor_struk, kategori.nama
```

Tidak ada index yang dibuat "untuk jaga-jaga": setiap index di atas
menjawab satu query yang benar-benar dijalankan aplikasi.

## 5. Aturan integritas yang ditegakkan database

- `PRAGMA foreign_keys = ON` di setiap koneksi.
- CHECK: `harga_jual >= harga_beli`, `stok >= 0`, `poin >= 0`,
  `diskon_transaksi_persen BETWEEN 0 AND 30`,
  `diskon_persen BETWEEN 0 AND 30`, `diskon_member_persen IN (0,5)`,
  `total > 0`, `metode IN ('tunai','kartu','qris')`,
  `status` transaksi/ shift sesuai enum.
- UNIQUE: `users.username`, `kategori.nama`, `produk.sku`,
  `produk.barcode`, `pelanggan.telepon`, `transaksi.nomor_struk`,
  dan partial unique index satu shift terbuka per kasir.
- Aturan yang **tidak** bisa ditegakkan CHECK dan ditegakkan di kode
  (dengan transaksi DB): stok cukup sebelum jual, bayar tunai cukup,
  retur ≤ 7 hari dan ≤ sisa yang belum diretur, selisih shift.

## 6. Keputusan yang sengaja diambil

1. **Snapshot harga, bukan JOIN ke produk saat baca struk.** Struk lama
   harus menampilkan harga saat dibeli, bukan harga hari ini.
2. **Persen diskon disimpan bersama nominalnya** (`diskon_transaksi_persen`,
   `diskon_member_persen`) agar refund retur bisa dihitung proporsional
   dengan rumus yang sama seperti saat penjualan.
3. **Shift tertaut lewat `shift_id`, bukan rentang waktu.** Rekonsiliasi
   kas menjadi tepat meskipun shift dibuka-tutup tidak berurutan dengan
   jam sistem.
4. **Tidak ada tabel stok-opname terpisah** (di luar lingkup hari ini);
   koreksi stok dilakukan lewat ubah produk oleh admin/manajer dan
   tercatat di audit log.

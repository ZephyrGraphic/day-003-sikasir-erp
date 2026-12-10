# 01 — Spesifikasi Kebutuhan Perangkat Lunak (SRS): SIKASIR-ERP

**Aplikasi:** SIKASIR-ERP — Penjualan & Kasir Terpadu
**Hari ke-3 program 365 Aplikasi Enterprise · 10 Desember 2026**
**Stack:** Python 3.12 stdlib + SQLite + frontend vanilla (satu aplikasi)

## 1. Latar belakang & riset domain

POS (Point of Sale) adalah jantung toko retail dan kelontong: setiap penjualan
harus tercatat sekali, stok berkurang seketika, dan uang yang diterima kasir
bisa dipertanggungjawabkan di akhir shift. Di toko kelontong Indonesia,
proses ini masih sering berjalan manual: nota ditulis tangan, stok dihitung
dari ingatan, dan selisih kas di akhir hari sulit ditelusuri. Akibatnya:
stok tercatat tidak sama dengan stok fisik, diskon diberikan tanpa batas,
retur tidak tercatat sehingga uang keluar tanpa jejak, dan pemilik tidak tahu
produk mana yang benar-benar laku.

SIKASIR-ERP menjawab masalah itu dalam satu aplikasi: kasir melayani penjualan
multi-item dengan harga yang dikunci saat transaksi (snapshot), diskon dan
PPN dihitung server, stok berkurang atomik bersama pencatatan transaksi,
struk bernomor unik bisa dicetak, retur tercatat dengan batas 7 hari, dan
shift kasir ditutup dengan perhitungan selisih kas yang transparan.

Acuan aturan yang dipakai: PPN 11% (UU HPP), diskon member sebagai kebijakan
toko, retur maksimal 7 hari sebagai kebijakan toko yang lazim, dan toleransi
selisih kas Rp10.000 per shift sebagai kebijakan toko.

## 2. Tujuan

1. Satu sumber data penjualan: setiap transaksi bernomor struk unik dan tidak
   bisa diubah setelah tercatat.
2. Stok selalu konsisten: stok berkurang saat jual, kembali saat retur, tidak
   pernah negatif.
3. Uang kasir bisa dipertanggungjawabkan: buka/tutup shift dengan selisih
   yang dihitung sistem, bukan dihitung tangan.
4. Pelanggan member mendapat manfaat nyata: diskon 5% dan poin loyalitas.
5. Pemilik bisa membaca kondisi toko dalam sekali lihat lewat dashboard KPI.

## 3. Aktor

| Aktor | Hak |
|---|---|
| **Admin** (`admin`) | Semua hak: CRUD produk/pelanggan, transaksi, retur, shift, ekspor CSV, audit log |
| **Manajer** (`manajer`) | CRUD produk/pelanggan, transaksi, retur, shift, ekspor CSV, audit log; sama seperti admin kecuali tidak ada pembedaan fungsional pada versi ini |
| **Kasir** (`kasir`) | Melayani penjualan, retur, buka/tutup shift sendiri, melihat produk/pelanggan/transaksi; **tidak boleh** menambah/mengubah/menghapus produk dan tidak boleh melihat audit log |

Pemisahan peran ditegakkan di server pada setiap endpoint, bukan hanya
disembunyikan di UI.

## 4. Kebutuhan fungsional

| ID | Kebutuhan |
|---|---|
| F-01 | Login/logout; password hash PBKDF2 200.000 iterasi; session cookie HttpOnly |
| F-02 | CRUD produk: SKU unik, barcode unik, nama, kategori, harga beli, harga jual, stok, stok minimum (admin/manajer) |
| F-03 | CRUD pelanggan/member: nama, telepon unik, poin loyalitas |
| F-04 | Transaksi penjualan multi-item; harga diambil dari produk saat transaksi (snapshot harga_jual) |
| F-05 | Diskon per item dan diskon transaksi, masing-masing maksimal 30%; diskon member 5% bila pelanggan dipilih |
| F-06 | PPN 11% dihitung setelah seluruh diskon; total, dibayar, dan kembalian dihitung server |
| F-07 | Pembayaran tunai (kembalian dihitung, bayar kurang ditolak), kartu, QRIS |
| F-08 | Nomor struk unik format SIK-YYYYMMDD-XXXX; halaman struk HTML siap cetak |
| F-09 | Stok berkurang atomik bersama transaksi; stok tidak boleh negatif |
| F-10 | Retur item transaksi lunas maksimal 7 hari; stok kembali; refund tercatat; retur penuh membatalkan transaksi |
| F-11 | Shift kasir: buka (kas awal), tutup (kas akhir, selisih dihitung, selisih di luar Rp10.000 ditandai) |
| F-12 | Dashboard KPI: omzet hari ini, jumlah transaksi hari ini, rata-rata nilai belanja, produk terlaris 7 hari, stok menipis, penjualan 7 hari |
| F-13 | Audit log semua aksi penting |
| F-14 | Ekspor CSV transaksi & produk; semua list berpaginasi (LIMIT + OFFSET) |
| F-15 | Poin loyalitas: 1 poin per Rp10.000 total belanja; retur mengurangi poin |

## 5. Kebutuhan non-fungsional

- **NF-01** Semua query memakai parameterized query; tidak ada `SELECT *`
  di kode aplikasi; tidak ada interpolasi string ke SQL.
- **NF-02** Validasi aturan bisnis di server; UI hanya membantu, bukan
  penegak aturan.
- **NF-03** Satu perintah menjalankan aplikasi; tanpa `pip install`.
- **NF-04** Semua uang integer rupiah (tanpa pecahan sen); pembulatan
  setengah ke atas dengan matematika integer.
- **NF-05** Daftar selalu berpaginasi; batas atas limit 200 baris per halaman.
- **NF-06** Bahasa antarmuka dan dokumen: Bahasa Indonesia.

## 6. Aturan bisnis (ringkas — detail perhitungan di 04-ANALISIS-DATA)

1. Harga jual tidak boleh di bawah harga beli (ditolak server, 400).
2. Stok tidak boleh negatif — dicek sebelum transaksi disimpan, di dalam
   satu transaksi database.
3. Diskon per item dan diskon transaksi masing-masing 0–30%.
4. Diskon member 5% hanya bila transaksi menautkan pelanggan.
5. PPN 11% atas dasar setelah diskon.
6. Tunai kurang dari total ditolak; kartu/QRIS dianggap dibayar pas (tanpa
   kembalian).
7. Retur hanya untuk transaksi lunas, maksimal 7 hari setelah tanggal
   transaksi, dan hanya untuk jumlah yang belum pernah diretur.
8. Satu kasir hanya boleh punya satu shift terbuka.
9. Selisih kas |selisih| > Rp10.000 saat tutup shift ditandai `selisih_besar`.
10. Poin: 1 poin per Rp10.000 total belanja; retur mengurangi poin
    sebesar refund // 10.000 (tidak sampai negatif).

## 7. Batasan

- Aplikasi single-instance, session disimpan di memori (restart server
  membuat semua sesi logout).
- Tanpa integrasi payment gateway nyata: kartu/QRIS dicatat sebagai metode,
  bukan diproses ke bank.
- Tanpa pencetakan ke printer thermal: struk berupa halaman HTML yang
  dicetak lewat browser.
- Tanpa HTTPS bawaan (http.server); TLS menjadi tanggung jawab deployment.

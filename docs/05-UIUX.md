# 05 — UI/UX: SIKASIR-ERP

**Aplikasi:** SIKASIR-ERP — Penjualan & Kasir Terpadu
**Hari ke-3 program 365 Aplikasi Enterprise · 10 Desember 2026**
**Mengikuti skill enterprise-ui:** antarmuka kerja yang tenang, konsisten,
padat, dan lengkap semua state-nya. Bukan landing page.

## 1. Pengguna & tugas utama

| Pengguna | Tugas (kata kerja) |
|---|---|
| Kasir | Layani penjualan secepat mungkin; cetak struk; proses retur; buka/tutup shift |
| Manajer | Kelola produk & harga; baca dashboard; ekspor laporan |
| Admin | Semua di atas + audit log |

Layar yang paling sering dipakai adalah **Kasir (POS)**: cari produk,
masukkan keranjang, bayar. Maka POS diletakkan sebagai tab kedua setelah
Dashboard, dengan pencarian produk di atas dan ringkasan total selalu
terlihat.

## 2. Palet & komponen (satu sistem, dipakai di semua tab)

- **Palet netral + satu aksen:** latar abu `#f4f6f5`, teks `#1c2733`,
  teks redup `#68707d`, garis `#dde3e8`, aksen hijau `#14532d` (header)
  dan `#1b7a43` (tombol utama). Merah `#c0392b` hanya untuk bahaya/error,
  kuning `#8a6d00` untuk peringatan (stok menipis, selisih shift).
- **Tanpa gradient, tanpa efek kaca, tanpa emoji, tanpa hero banner.**
- Komponen yang dipakai ulang: kartu KPI, panel putih berbingkai, tabel
  (header `#eef3f0`, angka rata kanan, tabular-nums), badge status
  (`lunas` hijau, `dibatalkan` merah, `buka` hijau, `tutup` abu),
  tombol utama/sekunder/bahaya, bilah filter di atas setiap tabel.
- Tipografi: system-ui/Segoe UI, ukuran dasar 14px; angka uang memakai
  format `Rp` + pemisah ribuan id-ID.

## 3. Hierarki informasi dashboard

Urutan dari atas: 4 kartu KPI (omzet hari ini, jumlah transaksi hari ini,
rata-rata nilai belanja, produk terlaris 7 hari) → penjualan 7 hari
berdampingan dengan stok menipis → produk terlaris 7 hari. Pemilik membaca
kondisi toko dalam sekali lihat tanpa scroll panjang.

## 4. Semua state (dirancang, bukan kebetulan)

| State | Perilaku |
|---|---|
| Kosong (belum ada data) | Tabel menampilkan "Belum ada ..."; kartu KPI menampilkan 0 / "-"; panel stok menampilkan "Semua stok masih aman." |
| Tanpa hasil (pencarian/filter) | "Tidak ada produk/transaksi yang cocok." + info halaman tetap tampil |
| Loading | (Tidak ada spinner khusus — fetch cepat di lokal; bila gagal, pesan error tampil di `.pesan` masing-masing panel) |
| Error | Pesan merah menjelaskan apa yang salah dan angkanya, contoh: "Pembayaran tunai kurang: total Rp11.100, dibayar Rp10.000." / "Stok Beras Premium tidak mencukupi: tersedia 2, diminta 5." |
| Tanpa izin | Tombol yang bukan hak peran disembunyikan (tab Audit dan panel tambah produk untuk kasir); bila dipaksa lewat API, server menjawab 403 dan UI menampilkan pesannya |
| Sukses | Pesan hijau + hasil konkret, contoh: "Transaksi berhasil: SIK-20261210-0003 — total Rp11.655 · kembalian Rp38.345" + tombol cetak struk |
| Sebagian | Retur sebagian menampilkan kolom "Diretur" dan "Sisa" per item; shift dengan selisih besar menampilkan label "selisih besar" merah |

## 5. Aturan interaksi

- **Aksi aman:** hapus produk memakai `confirm()` dan menyebut nama
  produk; retur penuh memakai tombol terpisah yang jelas.
- **Umpan balik angka:** ringkasan keranjang dihitung ulang setiap
  perubahan qty/diskon (subtotal, diskon item, diskon transaksi, diskon
  member, PPN, total) — tapi angka final yang berlaku adalah yang
  dihitung server dan dikembalikan setelah simpan.
- **Kata-kata polos:** label memakai istilah toko ("Kas awal", "Kembalian",
  "Stok minimum"), bukan istilah teknis.
- **Tidak ada data palsu:** semua angka di layar berasal dari API; tidak
  ada lorem ipsum; contoh di halaman login hanya akun demo yang memang
  ada di database.

## 6. Responsif

Layout satu kolom di bawah 800px (grid keranjang/POS menumpuk); tabel
tetap bisa dibaca dengan scroll horizontal alami. Target utama desktop
kasir (1280px ke atas), tetap bisa dipakai di tablet.

## 7. Yang sengaja tidak ada

Pencarian barcode lewat kamera/scanner (di luar lingkup; barcode bisa
diketik di kolom pencarian), mode gelap, dan cetak otomatis ke printer
thermal (struk dicetak lewat dialog print browser).

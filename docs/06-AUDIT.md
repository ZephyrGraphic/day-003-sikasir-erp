# 06 — Audit: SIKASIR-ERP

**Aplikasi:** SIKASIR-ERP — Penjualan & Kasir Terpadu
**Hari ke-3 program 365 Aplikasi Enterprise · 10 Desember 2026**
**Auditor:** Refa (berdasarkan pengujian otomatis + uji asap HTTP + review kode)

## 1. Hasil pengujian (angka apa adanya)

### 1.1 Unittest — `python3 -m unittest discover -s tests -v`
**38 test, 38 lulus, 0 gagal** (8,3 detik, 10 Des 2026).

Cakupan: login 3 peran + login salah + tanpa login (5); produk — manajer
buat, kasir tambah 403, kasir hapus 403, harga jual < beli ditolak, SKU
duplikat 409, paginasi, stok menipis (7); pelanggan — buat + telepon
duplikat (2); transaksi — hitung total/diskon/PPN eksak, stok berkurang,
stok kurang ditolak tanpa perubahan, bayar kurang ditolak, kembalian,
diskon transaksi >30% ditolak, diskon item >30% ditolak, diskon member 5%,
nomor struk unik + format, poin bertambah (10); retur — stok kembali +
refund eksak, retur >7 hari ditolak, retur penuh membatalkan, retur
melebihi sisa ditolak (4); shift — tutup tanpa shift ditolak, buka ganda
ditolak, selisih 0 saat kas pas, selisih besar ditandai (4); dashboard,
ekspor CSV transaksi & produk, audit RBAC, struk HTML, halaman login (6).

### 1.2 Uji asap HTTP (server sungguhan, port 8003, 10 Des 2026)
| # | Pemeriksaan | Hasil |
|---|---|---|
| 1 | Halaman login `/` | 200 |
| 2 | Login salah (`kasir` / `salah`) | 401 |
| 3 | Login benar (`kasir` / `kasir123`) | 200 + cookie sesi |
| 4 | Dashboard (dengan cookie) | 200 — omzet hari ini Rp277.195, 2 transaksi, rata-rata Rp138.598 (sesuai seed) |
| 5 | Stok Mie Instan (BR006) sebelum transaksi | 105 |
| 6 | Buat transaksi via API (3 × Rp3.500, tunai Rp50.000) | 201 — nomor SIK-20261210-0003, total Rp11.655, PPN Rp1.155, kembalian Rp38.345 |
| 7 | Stok BR006 sesudah transaksi | 102 (berkurang 3, benar) |
| 8 | Ekspor CSV transaksi | 200 |
| 9 | Ekspor CSV produk | 200 |
| 10 | Halaman struk `/struk/1` | 200 |

## 2. Keamanan

| Pemeriksaan | Hasil |
|---|---|
| Hash password | PBKDF2-HMAC-SHA256, 200.000 iterasi, salt acak 16 byte per pengguna. Lolos. |
| Session | Token acak 32 byte, cookie `HttpOnly`, `SameSite=Lax`, `Path=/`. Lolos. |
| RBAC | Kasir ditolak 403 untuk tambah/hapus produk dan audit log (diuji); admin/manajer untuk tulis produk (diuji); semua endpoint login-dulu (401 tanpa cookie, diuji). Lolos. |
| SQL injection | Semua query memakai parameter `?`; tidak ada interpolasi string ke SQL dari input pengguna. Satu-satunya f-string SQL adalah pada `api_produk_list` untuk menyisipkan klausa `WHERE` yang dibangun dari fragmen tetap (bukan dari input), dan pada `api_transaksi_list` dengan pola yang sama. Lolos. |
| SELECT * | Tidak ada di kode aplikasi; semua query menyebut kolom eksplisit. Lolos. |
| Validasi server | Stok, harga jual ≥ harga beli, diskon ≤ 30%, bayar tunai, retur 7 hari, satu shift terbuka — semuanya ditegakkan server dan diuji. Lolos. |
| Audit log | Login, buat/ubah/hapus produk & pelanggan, transaksi, retur, buka/tutup shift, seed — tercatat. Lolos. |

## 3. Kualitas

- **Kebenaran hitung:** total/diskon/PPN/kembalian/refund/selisih shift
  diuji dengan angka eksak (bukan "kira-kira benar").
- **Atomisitas:** penjualan dan retur memakai `BEGIN IMMEDIATE` +
  commit/rollback; kegagalan di tengah tidak menyisakan stok setengah
  berubah (diuji lewat penolakan stok kurang: stok tidak berubah).
- **Konsistensi data:** harga di-snapshot per item; struk lama tidak
  berubah bila harga produk diubah.
- **Keterbacaan:** satu file `app.py` (1.235 baris) mengikuti pola hari 2;
  fungsi bisnis (`hitung_total`, `proses_transaksi`, `proses_retur`,
  `tutup_shift`) terpisah dari handler HTTP sehingga bisa diuji langsung.

## 4. Sisa risiko (jujur)

1. **Tanpa CSRF token.** Session memakai cookie; endpoint POST/PUT/DELETE
   tidak memakai token anti-CSRF. `SameSite=Lax` mengurangi risiko dari
   situs lain, tapi tidak menghilangkannya. Bila aplikasi dihadapkan ke
   internet, tambahkan token CSRF.
2. **Tanpa rate limiting login.** Brute force password dimungkinkan
   secara teori (PBKDF2 200k memperlambat tiap percobaan, tapi tidak ada
   penguncian akun). Mitigasi sementara: aplikasi berjalan di jaringan
   lokal tepercaya.
3. **Session di memori.** Restart server membuat semua pengguna logout
   dan token lama hangus. Bisa diterima untuk satu mesin, tidak untuk
   multi-instance.
4. **Tanpa HTTPS bawaan.** Kredensial dan cookie berjalan di HTTP polos;
   wajib di belakang reverse proxy TLS bila diakses lewat jaringan.
5. **Akun demo dengan password yang sudah diketahui** (`admin/admin123`
   dst.) — wajib diganti sebelum dipakai produksi.
6. **Omzet dashboard adalah omzet kotor** (lihat 04-ANALISIS-DATA §4):
   retur sebagian belum mengurangi angka omzet; refund terlihat terpisah
   di daftar retur.
7. **Tidak ada backup otomatis database.** File SQLite harus dicadangkan
   operator secara berkala; kehilangan file berarti kehilangan seluruh
   riwayat.
8. **Pembulatan diskon dihitung per item lalu dijumlahkan** — total
   diskon bisa berbeda Rp1 dari perhitungan atas total gabungan pada
   kasus tertentu. Perilaku ini konsisten antara penjualan dan retur
   (rumus yang sama), jadi tidak menimbulkan selisih kas.

## 5. Vonis

**LULUS DENGAN CATATAN**

Semua 38 unittest lulus dan uji asap HTTP 10/10 berhasil; aturan bisnis
kritis ditegakkan server dan terverifikasi angkanya. Catatan yang wajib
ditindaklanjuti sebelum pemakaian produksi: ganti password akun demo,
jalankan di belakang TLS, tambahkan CSRF token dan rate limiting login,
dan jadwalkan backup berkala file database. Tidak ada temuan yang
menggagalkan fungsi inti aplikasi hari ini.

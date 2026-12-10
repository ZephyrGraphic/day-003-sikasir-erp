# 02 — Analisis Sistem: SIKASIR-ERP

**Aplikasi:** SIKASIR-ERP — Penjualan & Kasir Terpadu
**Hari ke-3 program 365 Aplikasi Enterprise · 10 Desember 2026**

## 1. Masalah bisnis

Toko kelontong "Berkah" (toko contoh) melayani 50–150 transaksi per hari
dengan 15–40 produk aktif. Proses saat ini: kasir menghitung total dengan
kalkulator, mencatat penjualan di buku, dan menghitung stok dari ingatan.
Masalah yang muncul:

| Masalah | Dampak |
|---|---|
| Total dihitung tangan | Salah hitung diskon/PPN, pelanggan dirugikan atau toko rugi |
| Stok tidak tercatat saat jual | Stok tercatat tidak sama dengan stok fisik; kehabisan tidak ketahuan sampai pelanggan kecewa |
| Diskon tanpa batas | Kasir memberi diskon seenaknya; margin hilang tanpa jejak |
| Retur tidak tercatat | Uang keluar tanpa bukti; stok kembali tanpa catatan |
| Kas akhir hari tidak direkonsiliasi | Selisih kas ketahuan terlambat atau tidak ketahuan sama sekali |
| Tidak ada data penjualan | Pemilik tidak tahu produk laris, jam ramai, atau omzet harian |

## 2. Proses saat ini vs. proses usulan

**Saat ini (manual):** pelanggan pilih barang → kasir hitung kalkulator →
terima uang → tulis nota → stok dikurangi dari ingatan → akhir hari hitung
uang di laci dan bandingkan dengan buku.

**Usulan (SIKASIR-ERP):** pelanggan pilih barang → kasir scan/pilih produk
di POS → sistem kunci harga, hitung diskon + PPN, dan cek stok → terima
pembayaran (tunai/kartu/QRIS) → struk tercetak bernomor unik → stok
berkurang otomatis → akhir shift kasir menutup shift dan sistem menghitung
selisih kas. Retur dicatat sebagai transaksi lawan (stok kembali, dana
kembali tercatat).

## 3. Aktor & use case

```
Admin/Manajer ── Kelola produk (CRUD, SKU/barcode unik)
              ── Kelola pelanggan (member, poin)
              ── Lihat dashboard & audit log, ekspor CSV
Kasir ───────── Buka shift (kas awal)
              ── Layani penjualan (POS multi-item, tunai/kartu/QRIS)
              ── Cetak struk
              ── Proses retur (maks 7 hari)
              ── Tutup shift (kas akhir, selisih)
              ── Daftarkan pelanggan baru
Sistem ──────── Hitung diskon/PPN/kembalian/poin, kunci stok, beri nomor struk,
                tandai selisih kas besar, tulis audit log
```

## 4. Surface-area scan

| Area | Temuan |
|---|---|
| Sumber data | Master produk & pelanggan (input admin/manajer/kasir), transaksi (input kasir), shift (input kasir). Satu database SQLite, satu penulis logis per transaksi (BEGIN IMMEDIATE). |
| Komponen bersama | `users` dipakai auth + penaut kasir di transaksi/shift/retur; `produk.stok` dipakai penjualan, retur, dan dashboard stok menipis — semua perubahan stok hanya lewat `proses_transaksi` / `proses_retur`. |
| Kesegaran data | Dashboard dihitung dari database saat diminta (tanpa cache); stok yang tampil di POS dibaca ulang setiap pencarian. |
| Privasi | Data pelanggan hanya nama + telepon + poin (tanpa alamat/KTP). Telepon unik dipakai sebagai kunci member, bukan untuk dihubungi tanpa izin. |
| Edge state | **Kosong:** belum ada produk/transaksi (dashboard menampilkan 0 dan pesan "belum ada"); **tanpa hasil:** pencarian tidak cocok (tabel menampilkan "Tidak ada ... yang cocok"); **error:** stok kurang / bayar kurang / diskon berlebih (pesan menjelaskan angka yang benar); **tanpa izin:** kasir membuka audit log atau menghapus produk (403 + pesan peran); **pertama kali:** database kosong → seed otomatis (15 produk, 5 pelanggan, 5 transaksi, 1 retur). |
| Integritas | Harga transaksi di-snapshot ke `transaksi_item` sehingga perubahan harga produk tidak mengubah struk lama. Nomor struk dijamin unik oleh UNIQUE + loop penghindar tabrakan. |

## 5. Alur proses utama

### 5.1 Penjualan (kasir)
1. Kasir membuka shift (kas awal) — opsional, tapi bila ada, transaksi
   tertaut ke shift itu untuk rekonsiliasi kas.
2. Kasir mencari produk, menambahkan ke keranjang (qty, diskon per item).
3. Kasir memilih member (opsional) dan diskon transaksi (maks 30%).
4. Kasir memilih metode: tunai (isi uang dibayar) / kartu / QRIS.
5. Server: validasi stok → hitung total → validasi bayar → simpan transaksi
   + item + kurangi stok + tambah poin, semua dalam satu transaksi DB.
6. Struk tampil dan bisa dicetak (nomor SIK-YYYYMMDD-XXXX).

### 5.2 Retur (kasir)
1. Cari transaksi lewat nomor struk.
2. Pilih item dan jumlah yang diretur (tidak boleh melebihi sisa yang belum
   diretur).
3. Server: cek status lunas dan umur ≤ 7 hari → hitung refund proporsional
   (termasuk bagian diskon dan PPN) → kembalikan stok → kurangi poin →
   bila semua item sudah diretur penuh, status transaksi jadi `dibatalkan`.

### 5.3 Tutup shift (kasir)
1. Kasir menghitung uang tunai fisik di laci, memasukkan kas akhir.
2. Sistem menghitung kas yang diharapkan = kas awal + tunai transaksi shift
   − refund retur tunai shift.
3. Selisih = kas akhir − kas diharapkan; |selisih| > Rp10.000 ditandai.

## 6. Risiko proses

- Kasir lupa menutup shift: shift tetap terbuka; transaksi berikutnya tetap
  tertaut ke shift itu sampai ditutup. Mitigasi: dashboard shift menampilkan
  status terbuka dengan jelas; satu shift terbuka per kasir ditegakkan DB.
- Harga produk berubah di tengah hari: transaksi lama aman karena snapshot;
  transaksi baru memakai harga terbaru. Ini perilaku yang benar.
- Listrik/internet mati: aplikasi berjalan lokal (satu mesin), tetap jalan
  tanpa internet; backup database menjadi tanggung jawab operator (lihat
  06-AUDIT.md).

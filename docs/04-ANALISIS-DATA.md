# 04 — Analisis Data: SIKASIR-ERP

**Aplikasi:** SIKASIR-ERP — Penjualan & Kasir Terpadu
**Hari ke-3 program 365 Aplikasi Enterprise · 10 Desember 2026**
**Catatan:** semua uang dalam rupiah integer; pembulatan persen memakai
`(nominal * persen + 50) // 100` (setengah ke atas, matematika integer).

## 1. Rumus inti transaksi

Untuk setiap item: `bruto = harga_snapshot × jumlah`;
`diskon_item = persen(bruto, diskon_persen_item)`;
`net_item = bruto − diskon_item`.

```
subtotal          = Σ bruto semua item
diskon_item       = Σ diskon_item semua item
bersih_item       = subtotal − diskon_item
diskon_transaksi  = persen(bersih_item, diskon_transaksi_persen)   [maks 30%]
setelah_diskon    = bersih_item − diskon_transaksi
diskon_member     = persen(setelah_diskon, 5) bila ada pelanggan, bila tidak 0
dasar_ppn         = setelah_diskon − diskon_member
ppn               = persen(dasar_ppn, 11)
total             = dasar_ppn + ppn
kembalian         = dibayar − total   (hanya metode tunai; kartu/QRIS dibayar = total)
poin_didapat      = total // 10.000
```

**Contoh terverifikasi (test):** harga Rp10.000 × 2, diskon item 10%,
diskon transaksi 10%, tanpa member → subtotal 20.000, diskon item 2.000,
diskon transaksi 1.800, dasar 16.200, PPN 1.782, **total 17.982**.

**Contoh member:** harga Rp10.000 × 1, member → diskon member 500, dasar
9.500, PPN 1.045, **total 10.545**.

## 2. Rumus retur (refund proporsional)

Per item yang diretur:
`refund_item = (harga_snapshot × jumlah_retur − diskon_item) − diskon_transaksi
− diskon_member + PPN 11%`, dengan diskon transaksi/member diterapkan
memakai persen yang tersimpan di transaksi asal. Poin dikurangi
`total_refund // 10.000` (tidak sampai negatif).

**Contoh terverifikasi (test):** retur 2 × Rp10.000 tanpa diskon →
refund Rp22.200 (20.000 + PPN 2.200).

## 3. Rumus shift

```
kas_diharapkan = kas_awal + Σ total transaksi tunai shift ini
                 − Σ refund retur tunai shift ini
selisih        = kas_akhir − kas_diharapkan
selisih_besar  = 1 bila |selisih| > 10.000
```

## 4. Definisi KPI dashboard

| KPI | Definisi | Rumus / query |
|---|---|---|
| Omzet hari ini | Total transaksi `lunas` hari ini (setelah PPN, setelah retur? tidak — retur mengurangi lewat status `dibatalkan` bila penuh; retur sebagian tidak mengurangi omzet, dana kembali tercatat terpisah di daftar retur) | `SUM(total) WHERE tanggal = hari ini AND status='lunas'` |
| Jumlah transaksi hari ini | Banyaknya transaksi `lunas` hari ini | `COUNT(id) WHERE tanggal = hari ini AND status='lunas'` |
| Rata-rata nilai belanja | Omzet hari ini dibagi jumlah transaksi hari ini; 0 bila belum ada transaksi | `omzet / jumlah` (pembulatan ke rupiah terdekat) |
| Produk terlaris 7 hari | 5 produk dengan jumlah terjual terbanyak dari transaksi `lunas` 7 hari terakhir (hari ini + 6 hari sebelumnya) | `GROUP BY produk_id ORDER BY SUM(jumlah) DESC LIMIT 5` |
| Stok menipis | Produk aktif dengan `stok <= stok_minimum` | `WHERE aktif=1 AND stok <= stok_minimum` |
| Penjualan 7 hari terakhir | Per hari: jumlah transaksi dan omzet `lunas`; hari tanpa penjualan ditampilkan 0 (bukan hilang) | agregasi per tanggal, dilengkapi 0 untuk tanggal kosong |

**Catatan kejujuran metrik:** "omzet" di dashboard adalah omzet kotor
transaksi lunas; retur sebagian belum mengurangi angka omzet (refund
terlihat di daftar retur). Bila toko butuh omzet bersih, kurangi total
refund retur pada periode yang sama — itu pengembangan yang dicatat di
06-AUDIT.md sebagai sisa pekerjaan, bukan disembunyikan.

## 5. Insight dari data contoh (seed, 8–10 Des 2026)

Data seed terverifikasi lewat uji asap HTTP 10 Des 2026:

- Omzet hari ini (10 Des): **Rp277.195** dari **2 transaksi**; rata-rata
  nilai belanja **Rp138.598**.
- Produk terlaris 7 hari: Mie Instan Goreng (15 terjual, omzet Rp52.500),
  Air Mineral 600 ml (12 terjual), Sabun Mandi Batang (3 terjual).
- Stok menipis: Biskuit Cokelat 200 g — stok 5, minimum 10 (satu-satunya).
- Transaksi contoh mencakup: tunai + member (diskon 5%), QRIS tanpa
  member, kartu + diskon transaksi 10% + member, tunai tanpa member,
  dan 1 retur sebagian (1 sabun kemasan rusak, 9 Des).

Insight yang bisa dibaca pemilik: mie instan dan air mineral adalah
penggerak volume (harga kecil, jumlah besar); rata-rata belanja
Rp138.598 menunjukkan keranjang belanja sembako, bukan pembelian satuan;
satu produk sudah di bawah minimum dan perlu dipesan ulang hari ini.

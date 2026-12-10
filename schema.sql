-- SIKASIR-ERP — Skema Database (3NF, SQLite)
-- Prinsip (skill database-architecture): pola query dirancang dulu, semua query
-- aplikasi memakai parameterized query, tidak ada SELECT *, list selalu LIMIT/OFFSET.
-- Uang disimpan sebagai INTEGER rupiah (tanpa pecahan sen) agar tidak ada galat
-- pembulatan desimal. PPN 11% dihitung setelah seluruh diskon.
-- Diskon member 5% hanya berlaku bila transaksi menautkan pelanggan.
-- Retur hanya untuk transaksi berstatus 'lunas' dan maksimal 7 hari setelah
-- tanggal transaksi; retur penuh mengubah status transaksi menjadi 'dibatalkan'.

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY,
    username      TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    salt          TEXT NOT NULL,
    nama          TEXT NOT NULL,
    peran         TEXT NOT NULL CHECK (peran IN ('admin','manajer','kasir')),
    aktif         INTEGER NOT NULL DEFAULT 1 CHECK (aktif IN (0,1)),
    dibuat_pada   TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS kategori (
    id          INTEGER PRIMARY KEY,
    nama        TEXT NOT NULL UNIQUE,
    dibuat_pada TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS produk (
    id            INTEGER PRIMARY KEY,
    sku           TEXT NOT NULL UNIQUE,
    barcode       TEXT NOT NULL UNIQUE,
    nama          TEXT NOT NULL,
    kategori_id   INTEGER NOT NULL REFERENCES kategori(id),
    harga_beli    INTEGER NOT NULL CHECK (harga_beli >= 0),
    harga_jual    INTEGER NOT NULL CHECK (harga_jual >= harga_beli),
    stok          INTEGER NOT NULL DEFAULT 0 CHECK (stok >= 0),
    stok_minimum  INTEGER NOT NULL DEFAULT 0 CHECK (stok_minimum >= 0),
    aktif         INTEGER NOT NULL DEFAULT 1 CHECK (aktif IN (0,1)),
    dibuat_pada   TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS pelanggan (
    id          INTEGER PRIMARY KEY,
    nama        TEXT NOT NULL,
    telepon     TEXT NOT NULL UNIQUE,
    poin        INTEGER NOT NULL DEFAULT 0 CHECK (poin >= 0),
    dibuat_pada TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS shift (
    id              INTEGER PRIMARY KEY,
    kasir_id        INTEGER NOT NULL REFERENCES users(id),
    kas_awal        INTEGER NOT NULL CHECK (kas_awal >= 0),
    kas_akhir       INTEGER CHECK (kas_akhir IS NULL OR kas_akhir >= 0),
    tunai_tercatat  INTEGER,
    selisih         INTEGER,
    selisih_besar   INTEGER NOT NULL DEFAULT 0 CHECK (selisih_besar IN (0,1)),
    status          TEXT NOT NULL DEFAULT 'buka' CHECK (status IN ('buka','tutup')),
    dibuka_pada     TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    ditutup_pada    TEXT
);

-- Satu shift terbuka per kasir (partial unique index; UNIQUE di atas tidak
-- membedakan status 'tutup' yang boleh berulang, jadi penegakan nyata ada di sini).
CREATE UNIQUE INDEX IF NOT EXISTS idx_shift_satu_terbuka
    ON shift(kasir_id) WHERE status = 'buka';

CREATE TABLE IF NOT EXISTS transaksi (
    id                      INTEGER PRIMARY KEY,
    nomor_struk             TEXT NOT NULL UNIQUE,
    kasir_id                INTEGER NOT NULL REFERENCES users(id),
    pelanggan_id            INTEGER REFERENCES pelanggan(id),
    shift_id                INTEGER REFERENCES shift(id),
    subtotal                INTEGER NOT NULL CHECK (subtotal >= 0),
    diskon_item             INTEGER NOT NULL DEFAULT 0 CHECK (diskon_item >= 0),
    diskon_transaksi        INTEGER NOT NULL DEFAULT 0 CHECK (diskon_transaksi >= 0),
    diskon_transaksi_persen INTEGER NOT NULL DEFAULT 0 CHECK (diskon_transaksi_persen BETWEEN 0 AND 30),
    diskon_member           INTEGER NOT NULL DEFAULT 0 CHECK (diskon_member >= 0),
    diskon_member_persen    INTEGER NOT NULL DEFAULT 0 CHECK (diskon_member_persen IN (0,5)),
    ppn                     INTEGER NOT NULL CHECK (ppn >= 0),
    total                   INTEGER NOT NULL CHECK (total > 0),
    metode                  TEXT NOT NULL CHECK (metode IN ('tunai','kartu','qris')),
    dibayar                 INTEGER NOT NULL CHECK (dibayar >= 0),
    kembalian               INTEGER NOT NULL DEFAULT 0 CHECK (kembalian >= 0),
    status                  TEXT NOT NULL DEFAULT 'lunas' CHECK (status IN ('lunas','dibatalkan')),
    dibuat_pada             TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS transaksi_item (
    id             INTEGER PRIMARY KEY,
    transaksi_id   INTEGER NOT NULL REFERENCES transaksi(id),
    produk_id      INTEGER NOT NULL REFERENCES produk(id),
    nama_produk    TEXT NOT NULL,
    harga_snapshot INTEGER NOT NULL CHECK (harga_snapshot >= 0),
    jumlah         INTEGER NOT NULL CHECK (jumlah >= 1),
    diskon_persen  INTEGER NOT NULL DEFAULT 0 CHECK (diskon_persen BETWEEN 0 AND 30),
    subtotal       INTEGER NOT NULL CHECK (subtotal >= 0)
);

CREATE TABLE IF NOT EXISTS retur (
    id            INTEGER PRIMARY KEY,
    transaksi_id  INTEGER NOT NULL REFERENCES transaksi(id),
    kasir_id      INTEGER NOT NULL REFERENCES users(id),
    shift_id      INTEGER REFERENCES shift(id),
    alasan        TEXT NOT NULL DEFAULT '',
    total_refund  INTEGER NOT NULL CHECK (total_refund >= 0),
    dibuat_pada   TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS retur_item (
    id               INTEGER PRIMARY KEY,
    retur_id         INTEGER NOT NULL REFERENCES retur(id),
    transaksi_item_id INTEGER NOT NULL REFERENCES transaksi_item(id),
    jumlah           INTEGER NOT NULL CHECK (jumlah >= 1),
    nilai_refund     INTEGER NOT NULL CHECK (nilai_refund >= 0)
);

CREATE TABLE IF NOT EXISTS audit_log (
    id          INTEGER PRIMARY KEY,
    user_id     INTEGER REFERENCES users(id),
    aksi        TEXT NOT NULL,
    entitas     TEXT NOT NULL,
    entitas_id  INTEGER,
    detail      TEXT NOT NULL DEFAULT '',
    dibuat_pada TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- Index mengikuti pola query nyata aplikasi:
-- cari produk per SKU/barcode/nama/kategori; stok menipis (stok <= stok_minimum);
-- daftar transaksi per tanggal + status + kasir (dashboard & laporan);
-- item per transaksi (struk & retur); retur per transaksi (cek sudah diretur);
-- shift terbuka per kasir; pelanggan per telepon; audit per pengguna.
CREATE INDEX IF NOT EXISTS idx_produk_kategori ON produk(kategori_id);
CREATE INDEX IF NOT EXISTS idx_produk_nama ON produk(nama);
CREATE INDEX IF NOT EXISTS idx_produk_stok ON produk(stok, stok_minimum);
CREATE INDEX IF NOT EXISTS idx_transaksi_tanggal ON transaksi(dibuat_pada, status);
CREATE INDEX IF NOT EXISTS idx_transaksi_kasir ON transaksi(kasir_id, dibuat_pada);
CREATE INDEX IF NOT EXISTS idx_transaksi_shift ON transaksi(shift_id);
CREATE INDEX IF NOT EXISTS idx_transaksi_item ON transaksi_item(transaksi_id);
CREATE INDEX IF NOT EXISTS idx_retur_transaksi ON retur(transaksi_id);
CREATE INDEX IF NOT EXISTS idx_retur_item ON retur_item(transaksi_item_id);
CREATE INDEX IF NOT EXISTS idx_shift_kasir ON shift(kasir_id, status);
CREATE INDEX IF NOT EXISTS idx_audit_user ON audit_log(user_id, dibuat_pada);

# AGENTS.md — Konteks Proyek Unduh

File konteks pendek untuk agen AI yang bekerja di repo ini (padanan CLAUDE.md).
Baca berkas ini sebelum mengubah apa pun.

## Ringkas

- **Unduh** v0.2.0 — pengunduh video berbahasa Indonesia untuk agen AI, lapisan di atas yt-dlp. Python ≥3.10, lisensi Apache-2.0.
- Dependensi inti hanya `yt-dlp` (dipanggil sebagai proses); extra `potong` memakai `faster-whisper`.

## Berkas kunci

- `unduh/inti.py` — logika inti: sanitasi nama, pembersihan subtitle, susunan perintah yt-dlp, klasifikasi kesalahan.
- `unduh/potong.py` — perintah `potong`: transkrip segmen → klip vertikal 1080×1920 blur-pad → subtitle bakar → loudnorm −14.
- `unduh/cli.py` — perintah: `info`, `ambil`, `teks`, `potong`.
- `tests/` — 84 tes unittest, semua **tanpa jaringan** (pengunduhan sungguhan tidak diuji di sini).

## Keputusan desain (jangan diubah tanpa persetujuan pemilik)

- **TIDAK ADA opsi cookie/login** — ditegakkan di kode + tes. Jangan pernah menambahkan jalur kredensial.
- Transkrip hasil `potong` tetap butuh koreksi manual; jangan klaim transkrip mesin sebagai akurat final.

## Perintah penting

```bash
python3 -m unittest discover -s tests -v   # 84 tes harus hijau
ruff check unduh tests && ruff format --check unduh tests
```

## Standar

- Ikuti skill `standar-kode`: PEP 8 + ruff, tes hijau sebelum–sesudah, tanpa perubahan perilaku saat merapikan.
- CI GitHub Actions menjalankan ruff + unittest pada setiap push/PR.

"""Inti logika Unduh.

Berisi fungsi-fungsi murni yang mudah diuji tanpa jaringan:
sanitasi nama berkas, penguraian & pembersihan subtitle,
pemilihan subtitle, penyusunan perintah yt-dlp, dan klasifikasi
kesalahan platform ke pesan Bahasa Indonesia.

Keputusan desain v0.1: TIDAK ADA opsi cookie/login sama sekali.
Bila platform menolak unduhan tamu, tool melaporkannya apa adanya.
"""

from __future__ import annotations

import html
import ipaddress
import re
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

# Versi yt-dlp yang terbukti dipakai saat Unduh v0.1.0 dibangun & diuji.
VERSI_YTDLP_TERUJI = "2026.11.23"

EKSEKUTABLE_YTDLP = "yt-dlp"


def cari_ytdlp() -> str:
    """Cari berkas eksekutable yt-dlp.

    Prioritas: di sebelah interpreter Python yang sedang berjalan
    (kasus virtualenv — PATH belum tentu memuat folder venv),
    lalu di PATH sistem, terakhir nama polos 'yt-dlp'.
    """
    for nama in ("yt-dlp", "yt-dlp.exe"):
        kandidat = Path(sys.executable).with_name(nama)
        if kandidat.exists():
            return str(kandidat)
    ditemukan = shutil.which(EKSEKUTABLE_YTDLP)
    return ditemukan or EKSEKUTABLE_YTDLP


class KesalahanUnduh(Exception):
    """Kesalahan yang pesannya siap ditampilkan ke pengguna."""

    def __init__(self, pesan: str, kode_keluar: int = 1, kategori: str = "umum"):
        super().__init__(pesan)
        self.pesan = pesan
        self.kode_keluar = kode_keluar
        self.kategori = kategori


# ---------------------------------------------------------------- URL

_POLA_URL = re.compile(r"^https?://[^\s]+$", re.IGNORECASE)


def validasi_url(url: str) -> bool:
    """True bila URL http/https publik yang aman diteruskan ke yt-dlp.

    Menolak (audit Ember U3): kredensial di URL, localhost, dan host
    berupa IP privat/loopback/link-local/reserved — jalur SSRF ke
    layanan internal untuk tool yang dijalankan agen atas URL luar.
    Batas jujur: nama host publik yang DNS-nya menunjuk IP privat
    (DNS rebinding) tidak tertangkap di sini; validasi ini tidak
    melakukan resolusi DNS.
    """
    if not url:
        return False
    url = url.strip()
    if not _POLA_URL.match(url):
        return False
    try:
        bagian = urlsplit(url)
        host = bagian.hostname
    except ValueError:
        return False
    if not host or bagian.username or bagian.password:
        return False
    host = host.rstrip(".").lower()
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        return ip.is_global
    return "." in host


def bersihkan_url(url: str) -> str:
    """URL tanpa kredensial, aman disimpan ke meta.json (audit U3)."""
    try:
        bagian = urlsplit(url)
    except ValueError:
        return url
    if not (bagian.username or bagian.password):
        return url
    host = bagian.hostname or ""
    if ":" in host:  # IPv6
        host = f"[{host}]"
    if bagian.port:
        host = f"{host}:{bagian.port}"
    return urlunsplit((bagian.scheme, host, bagian.path, bagian.query, bagian.fragment))


def angka_aman(nilai) -> float | None:
    """float dari nilai numerik JSON; None untuk tipe lain (audit U5/U12)."""
    if isinstance(nilai, bool) or nilai is None:
        return None
    if isinstance(nilai, (int, float)):
        return float(nilai)
    if isinstance(nilai, str):
        try:
            return float(nilai)
        except ValueError:
            return None
    return None


# ------------------------------------------------------- Nama berkas

_KARAKTER_ILEGAL = '<>:"/\\|?*'
_NAMA_CADANGAN_WINDOWS = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)


def sanitasi_nama(teks: str, maks: int = 80) -> str:
    """Ubah judul video menjadi nama folder/berkas yang aman.

    Karakter ilegal sistem berkas diganti '-', spasi berlebih
    dirapikan, panjang dibatasi. Huruf unicode (termasuk teks
    Bahasa Indonesia) dipertahankan.
    """
    if not teks:
        return "tanpa-judul"
    hasil = []
    for ch in str(teks):
        if ch in _KARAKTER_ILEGAL or ord(ch) < 32:
            hasil.append("-")
        else:
            hasil.append(ch)
    nama = "".join(hasil)
    nama = re.sub(r"\s+", " ", nama).strip(" .")
    nama = re.sub(r"-{2,}", "-", nama).strip(" .")
    if len(nama) > maks:
        nama = nama[:maks].rstrip(" .")
    if not nama:
        return "tanpa-judul"
    # Nama cadangan Windows (CON, PRN, AUX, NUL, COM1-9, LPT1-9)
    # gagal dibuat jadi folder di Windows, juga dengan ekstensi.
    if nama.split(".")[0].upper() in _NAMA_CADANGAN_WINDOWS:
        nama += "_"
    return nama


def pastikan_di_dalam(dasar: Path, nama: str) -> Path:
    """Gabung `nama` ke folder `dasar`, menolak yang mencoba keluar."""
    d = Path(dasar).resolve()
    t = (d / nama).resolve()
    if t != d and d not in t.parents:
        raise KesalahanUnduh(
            f"Nama folder '{nama}' mencoba menulis di luar folder keluaran.",
            kode_keluar=2,
            kategori="path",
        )
    return t


MAKS_BYTE_TEKS = 10 * 1024 * 1024  # 10 MB, jauh di atas subtitle wajar


def baca_teks_terbatas(path, maks_byte: int = MAKS_BYTE_TEKS) -> str:
    """Baca berkas teks dengan batas ukuran (audit U6).

    Subtitle/SRT dibaca utuh ke memori; berkas raksasa ditolak rapi
    sebelum dibaca, bukan sesudah memori habis.
    """
    berkas = Path(path)
    ukuran = berkas.stat().st_size
    if ukuran > maks_byte:
        raise KesalahanUnduh(
            f"Berkas teks {berkas.name} terlalu besar "
            f"({ukuran / 1_000_000:.1f} MB, batas {maks_byte / 1_000_000:.0f} MB).",
            kode_keluar=2,
            kategori="berkas",
        )
    return berkas.read_text(encoding="utf-8", errors="replace")


# ---------------------------------------------------------- Subtitle

_POLA_CAP = re.compile(r"(\d{1,2}):(\d{2})(?::(\d{2}))?[.,](\d{3})")
_POLA_TAG = re.compile(r"<[^>]*>")


def _cap_ke_ms(cap: tuple) -> int:
    a, b, c, ms = cap
    if c == "":
        jam, menit, detik = 0, int(a), int(b)
    else:
        jam, menit, detik = int(a), int(b), int(c)
    return ((jam * 60 + menit) * 60 + detik) * 1000 + int(ms)


def _ms_ke_cap_srt(ms: int) -> str:
    jam, sisa = divmod(ms, 3_600_000)
    menit, sisa = divmod(sisa, 60_000)
    detik, milidetik = divmod(sisa, 1000)
    return f"{jam:02d}:{menit:02d}:{detik:02d},{milidetik:03d}"


def _bersihkan_baris_sub(baris: str) -> str:
    teks = _POLA_TAG.sub("", baris)
    teks = html.unescape(teks)
    return teks.strip()


def urai_kue(konten: str) -> list[dict]:
    """Urai konten VTT/SRT menjadi daftar kue {mulai_ms, selesai_ms, baris}."""
    if not konten:
        return []
    blok_list = re.split(r"\r?\n[ \t]*\r?\n", konten.strip())
    kue = []
    for blok in blok_list:
        baris_blok = blok.splitlines()
        idx_panah = None
        for i, b in enumerate(baris_blok):
            if "-->" in b:
                idx_panah = i
                break
        if idx_panah is None:
            continue  # header WEBVTT, NOTE, STYLE, nomor kue SRT, dll.
        cap = _POLA_CAP.findall(baris_blok[idx_panah])
        if len(cap) < 2:
            continue
        teks_baris = []
        for b in baris_blok[idx_panah + 1 :]:
            t = _bersihkan_baris_sub(b)
            if t:
                teks_baris.append(t)
        if teks_baris:
            kue.append(
                {
                    "mulai_ms": _cap_ke_ms(cap[0]),
                    "selesai_ms": _cap_ke_ms(cap[1]),
                    "baris": teks_baris,
                }
            )
    return kue


def kue_ke_srt(kue: list[dict]) -> str:
    """Tulis daftar kue sebagai konten SRT baku."""
    blok = []
    for i, k in enumerate(kue, start=1):
        blok.append(
            f"{i}\n{_ms_ke_cap_srt(k['mulai_ms'])} --> "
            f"{_ms_ke_cap_srt(k['selesai_ms'])}\n" + "\n".join(k["baris"])
        )
    return "\n\n".join(blok) + ("\n" if blok else "")


def baris_transkrip(konten: str) -> list[str]:
    """Ratakan kue subtitle jadi baris teks, buang ganda berturut-turut.

    Subtitle otomatis YouTube mengulang baris terakhir kue sebelumnya
    sebagai baris pertama kue berikutnya; penghapusan ganda
    berturut-turut membersihkan ciri khas itu.
    """
    hasil: list[str] = []
    for k in urai_kue(konten):
        for b in k["baris"]:
            if hasil and hasil[-1] == b:
                continue
            hasil.append(b)
    return hasil


_POLA_KALIMAT = re.compile(r"[^.!?…]+(?:[.!?…]+|$)")


def bersihkan_transkrip(konten: str) -> str:
    """Ubah konten VTT/SRT menjadi teks bersih siap baca.

    Tanpa stempel waktu, tanpa baris ganda berturut-turut,
    digabung menjadi paragraf-paragraf berisi beberapa kalimat.
    """
    baris = baris_transkrip(konten)
    if not baris:
        return ""
    teks = re.sub(r"\s+", " ", " ".join(baris)).strip()
    kalimat = [k.strip() for k in _POLA_KALIMAT.findall(teks) if k.strip()]
    if len(kalimat) <= 1:
        # Tak ada tanda akhir kalimat yang cukup: kelompokkan per baris.
        paragraf = [" ".join(baris[i : i + 5]) for i in range(0, len(baris), 5)]
        return "\n\n".join(paragraf)
    paragraf = [" ".join(kalimat[i : i + 4]) for i in range(0, len(kalimat), 4)]
    return "\n\n".join(paragraf)


# --------------------------------------------------- Pemilihan subtitle


def _kandidat(info: dict, bahasa: str) -> list[tuple[str, str]]:
    """Daftar (kode, sumber) untuk satu awalan bahasa, mis. 'id' -> id, id-ID."""
    hasil: list[tuple[str, str]] = []
    if not isinstance(info, dict):
        return hasil
    for sumber, kunci in (("manual", "subtitles"), ("otomatis", "automatic_captions")):
        daftar = info.get(kunci)
        if not isinstance(daftar, dict):
            continue
        for kode in daftar:
            if kode == bahasa or kode.startswith(bahasa + "-"):
                hasil.append((kode, sumber))
    return hasil


def pilih_subtitle(info: dict, bahasa: str) -> dict | None:
    """Pilih subtitle terbaik untuk SATU bahasa.

    Urutan: manual mengalahkan otomatis; kode persis ('id')
    mengalahkan varian wilayah ('id-ID').
    """
    kandidat = _kandidat(info, bahasa)
    if not kandidat:
        return None

    def skor(item: tuple[str, str]) -> tuple[int, int]:
        kode, sumber = item
        return (0 if sumber == "manual" else 1, 0 if kode == bahasa else 1)

    kode, sumber = min(kandidat, key=skor)
    return {"kode": kode, "sumber": sumber, "bahasa": bahasa}


def pilih_subtitle_utama(info: dict) -> dict | None:
    """Rantai pilihan utama: manual id > otomatis id > manual en > otomatis en."""
    for bahasa in ("id", "en"):
        pilihan = pilih_subtitle(info, bahasa)
        if pilihan:
            return pilihan
    return None


# ---------------------------------------------------- Perintah yt-dlp


def bangun_perintah_info(url: str) -> list[str]:
    """Perintah mengambil metadata JSON tanpa mengunduh video."""
    return [
        cari_ytdlp(),
        "--dump-single-json",
        "--skip-download",
        "--no-playlist",
        "--",
        url,
    ]


MAKS_UKURAN_MB_BAWAAN = 2048


def bangun_perintah_ambil_video(
    url: str,
    maks: int,
    folder: Path,
    maks_ukuran_mb: int = MAKS_UKURAN_MB_BAWAAN,
) -> list[str]:
    """Perintah mengunduh video mp4 dengan tinggi maksimal `maks` piksel.

    Audit U1: ada batas ukuran berkas (--max-filesize, bawaan 2 GB;
    0 = tanpa batas atas permintaan eksplisit operator), rantai format
    TIDAK berakhir /best polos yang mengabaikan batas tinggi, dan
    --no-overwrites agar berkas lama tidak ditimpa diam-diam.
    """
    if not isinstance(maks, int) or isinstance(maks, bool) or maks < 1:
        raise KesalahanUnduh(
            f"--maks harus bilangan bulat positif (diterima: {maks!r}).",
            kode_keluar=2,
            kategori="argumen",
        )
    if (
        not isinstance(maks_ukuran_mb, int)
        or isinstance(maks_ukuran_mb, bool)
        or maks_ukuran_mb < 0
    ):
        raise KesalahanUnduh(
            "--maks-ukuran harus bilangan bulat >= 0 MB "
            f"(diterima: {maks_ukuran_mb!r}).",
            kode_keluar=2,
            kategori="argumen",
        )
    fmt = (
        f"bestvideo[height<={maks}][ext=mp4]+bestaudio[ext=m4a]/"
        f"bestvideo[height<={maks}]+bestaudio/"
        f"best[height<={maks}]"
    )
    args = [
        cari_ytdlp(),
        "-f",
        fmt,
        "--merge-output-format",
        "mp4",
        "--no-playlist",
        "--no-overwrites",
    ]
    if maks_ukuran_mb > 0:
        args += ["--max-filesize", f"{maks_ukuran_mb}M"]
    args += [
        "-o",
        str(Path(folder) / "video.%(ext)s"),
        "--",
        url,
    ]
    return args


def bangun_perintah_subtitle(
    url: str, pilihan: dict, folder: Path, nama_dasar: str = "submentah"
) -> list[str]:
    """Perintah mengunduh SATU subtitle terpilih (tanpa video).

    Hanya memakai --write-subs untuk subtitle manual ATAU
    --write-auto-subs untuk subtitle otomatis, sesuai hasil
    pemilihan. Sengaja tanpa opsi cookie/login apa pun.
    """
    args = [cari_ytdlp(), "--skip-download", "--no-playlist"]
    args.append(
        "--write-subs" if pilihan["sumber"] == "manual" else "--write-auto-subs"
    )
    args += [
        "--sub-langs",
        pilihan["kode"],
        "--sub-format",
        "vtt/srt/best",
        "-o",
        str(Path(folder) / f"{nama_dasar}.%(ext)s"),
        "--",
        url,
    ]
    return args


# ------------------------------------------------------------ Eksekusi


def jalankan_ytdlp(args: list[str], timeout: int = 1800) -> tuple[int, str, str]:
    """Jalankan yt-dlp, kembalikan (kode keluar, stdout, stderr)."""
    try:
        proc = subprocess.run(
            args, check=False, capture_output=True, text=True, timeout=timeout
        )
    except FileNotFoundError:
        raise KesalahanUnduh(
            "yt-dlp tidak ditemukan. Pasang dulu: pip install yt-dlp "
            f"(versi teruji: {VERSI_YTDLP_TERUJI}).",
            kode_keluar=2,
            kategori="alat-hilang",
        )
    except subprocess.TimeoutExpired:
        raise KesalahanUnduh(
            "yt-dlp terlalu lama berjalan dan dihentikan. "
            "Periksa jaringan lalu coba lagi.",
            kode_keluar=7,
            kategori="jaringan",
        )
    return proc.returncode, proc.stdout, proc.stderr


def klasifikasi_kesalahan(stderr: str) -> tuple[str, int, str]:
    """Petakan stderr yt-dlp ke (pesan Bahasa Indonesia, kode keluar, kategori)."""
    t = (stderr or "").lower()
    if "sign in to confirm" in t or "not a bot" in t:
        return (
            (
                "Platform menolak unduhan tamu dari jaringan ini dan meminta "
                "masuk akun (gerbang anti-bot). Unduh TIDAK memakai cookie/login "
                "sebagai jalan pintas — coba jalankan dari jaringan lain, "
                "misalnya PC/rumahmu sendiri."
            ),
            3,
            "gerbang-bot",
        )
    if "private video" in t or "this video is private" in t:
        return (
            "Video ini privat dan tidak bisa diunduh tanpa akses pemiliknya.",
            4,
            "privat",
        )
    if "video unavailable" in t or "no longer available" in t or "removed" in t:
        return (
            "Video tidak tersedia (mungkin sudah dihapus atau dibatasi wilayah).",
            5,
            "tidak-tersedia",
        )
    if "unsupported url" in t:
        return (
            (
                "Tautan ini tidak didukung yt-dlp. Pastikan tautannya menuju "
                "halaman video, bukan halaman lain."
            ),
            6,
            "tidak-didukung",
        )
    if "http error 403" in t or "403: forbidden" in t or "forbidden" in t:
        return (
            (
                "Platform menolak permintaan ini (403 Forbidden). Ini biasanya "
                "gerbang anti-bot atau pembatasan wilayah dari jaringan ini."
            ),
            3,
            "ditolak",
        )
    if "login required" in t or "please log in" in t or "sign in" in t:
        return (
            (
                "Platform meminta masuk akun untuk video ini. Unduh tidak "
                "menyediakan jalan pintas login/cookie di v0.1."
            ),
            3,
            "perlu-login",
        )
    if (
        "urlopen error" in t
        or "network is unreachable" in t
        or "failed to resolve" in t
        or "name resolution" in t
        or "connection refused" in t
        or "remote end closed" in t
        or "timed out" in t
    ):
        return (
            "Gagal terhubung ke platform. Periksa koneksi internet lalu coba lagi.",
            7,
            "jaringan",
        )
    baris_error = [b.strip() for b in (stderr or "").splitlines() if "ERROR" in b]
    rincian = baris_error[-1] if baris_error else "tidak ada rincian dari yt-dlp"
    return (
        f"Unduhan gagal: {rincian}",
        1,
        "umum",
    )


def format_durasi(detik) -> str:
    """Format detik menjadi MM:SS atau HH:MM:SS; '-' bila tak diketahui."""
    angka = angka_aman(detik)
    if angka is None:
        return "-"
    detik = int(angka)
    jam, sisa = divmod(detik, 3600)
    menit, detik2 = divmod(sisa, 60)
    if jam:
        return f"{jam:02d}:{menit:02d}:{detik2:02d}"
    return f"{menit:02d}:{detik2:02d}"

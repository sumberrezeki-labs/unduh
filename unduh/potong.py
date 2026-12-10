"""Perintah `unduh potong` — potong video lokal menjadi klip vertikal.

Alur:
  1. Transkrip HANYA rentang segmen (±30 detik bantalan) memakai
     faster-whisper lokal — dependensi OPSIONAL (extra `potong`).
  2. Bangun SRT segmen yang sudah digeser ke nol.
  3. ffmpeg: potong + reframe vertikal 1080×1920 blur-pad (video utuh
     di tengah, latar blur dari video sendiri) + subtitle bakar gaya
     standar + loudnorm -14 LUFS.
  4. Laporan ffprobe singkat ke terminal.

Model faster-whisper dimuat dari folder lokal bila tersedia
(`UNDUH_FOLDER_MODEL`, `~/.cache/unduh/model-<nama>`, atau
`./model-<nama>` di folder kerja) — jalur ini menghindari unduhan
Hugging Face yang kadang kena rate-limit untuk IP anonim. Berkas
model resmi: https://huggingface.co/Systran/faster-whisper-<nama>.
Unduh TIDAK memakai cermin pihak ketiga untuk model.
"""

from __future__ import annotations

import os
import re
import subprocess
import time
import wave
from pathlib import Path

from .inti import KesalahanUnduh, angka_aman

MODEL_BAWAAN = "small"
BANTALAN_DETIK = 30.0
# Audit U9: segmen dibatasi 10 menit; WAV segmen dimuat utuh ke
# memori untuk transkrip, rentang raksasa = disk + OOM.
MAKS_DURASI_SEGMEN_DETIK = 600.0
# Audit U4: semua subprocess ffmpeg/ffprobe berbatas waktu.
TIMEOUT_FFMPEG_DETIK = 1800
TIMEOUT_FFPROBE_DETIK = 60

# Gaya subtitle bakar standar kita: font tebal putih, outline hitam,
# bawah-tengah, margin cukup di atas tepi bawah bingkai vertikal.
GAYA_SUBTITLE = (
    "FontName=DejaVu Sans,FontSize=17,Bold=1,"
    "PrimaryColour=&HFFFFFF,OutlineColour=&H000000,"
    "BorderStyle=1,Outline=3,Shadow=0,Alignment=2,MarginV=46"
)

REPO_MODEL = "https://huggingface.co/Systran/faster-whisper-{nama}"


# ------------------------------------------------------------- Waktu

_POLA_DETIK_POLOS = re.compile(r"^\d+(?:\.\d+)?$")
_POLA_BAGIAN = re.compile(r"^\d+$")
_POLA_DETIK_AKHIR = re.compile(r"^\d+(?:\.\d+)?$")


def urai_waktu(teks) -> float:
    """Urai teks waktu menjadi detik (float).

    Format yang diterima: "SS", "SS.ff", "MM:SS", "HH:MM:SS",
    dengan pemisah pecahan '.' atau ',' (mis. "00:01:01,760").
    Melempar ValueError untuk format yang tidak dikenal.
    """
    if teks is None:
        raise ValueError("waktu kosong")
    t = str(teks).strip().replace(",", ".")
    if not t:
        raise ValueError("waktu kosong")
    if _POLA_DETIK_POLOS.match(t):
        return float(t)
    bagian = t.split(":")
    if len(bagian) not in (2, 3):
        raise ValueError(f"format waktu tidak dikenal: {teks!r}")
    if len(bagian) == 2:
        jam_s, menit_s, detik_s = "0", bagian[0], bagian[1]
    else:
        jam_s, menit_s, detik_s = bagian
    if not _POLA_BAGIAN.match(jam_s) or not _POLA_BAGIAN.match(menit_s):
        raise ValueError(f"format waktu tidak dikenal: {teks!r}")
    if not _POLA_DETIK_AKHIR.match(detik_s):
        raise ValueError(f"format waktu tidak dikenal: {teks!r}")
    return int(jam_s) * 3600 + int(menit_s) * 60 + float(detik_s)


def validasi_rentang(mulai: float, sampai: float) -> None:
    """Tolak rentang yang tidak masuk akal (sampai <= mulai)."""
    if mulai < 0:
        raise KesalahanUnduh(
            "Waktu --mulai tidak boleh negatif.",
            kode_keluar=2,
            kategori="rentang",
        )
    if sampai <= mulai:
        raise KesalahanUnduh(
            f"Rentang tidak valid: --sampai ({sampai:.2f} dtk) harus "
            f"lebih besar dari --mulai ({mulai:.2f} dtk).",
            kode_keluar=2,
            kategori="rentang",
        )
    if sampai - mulai > MAKS_DURASI_SEGMEN_DETIK:
        raise KesalahanUnduh(
            f"Segmen terlalu panjang ({sampai - mulai:.0f} detik, batas "
            f"{MAKS_DURASI_SEGMEN_DETIK:.0f} detik). Potong dalam "
            "beberapa segmen yang lebih pendek.",
            kode_keluar=2,
            kategori="rentang",
        )


# ---------------------------------------------------------- Subtitle


def geser_kue(kue: list[dict], mulai_ms: int, sampai_ms: int) -> list[dict]:
    """Saring kue absolut ke rentang [mulai_ms, sampai_ms] & geser ke nol.

    Kue yang tumpang tindih sebagian dijepit ke tepi rentang; kue di
    luar rentang dibuang.
    """
    hasil: list[dict] = []
    for k in kue:
        a, b = k["mulai_ms"], k["selesai_ms"]
        if b <= mulai_ms or a >= sampai_ms:
            continue
        hasil.append(
            {
                "mulai_ms": max(a, mulai_ms) - mulai_ms,
                "selesai_ms": min(b, sampai_ms) - mulai_ms,
                "baris": list(k["baris"]),
            }
        )
    return hasil


def pecah_baris(teks: str, maks_karakter: int = 32, maks_baris: int = 2) -> list[str]:
    """Pecah teks kue menjadi baris-baris pendek (bawaan maks 2 baris)."""
    kata = str(teks).split()
    if not kata:
        return []
    baris: list[str] = []
    kini = ""
    for k in kata:
        calon = f"{kini} {k}".strip()
        if len(calon) <= maks_karakter or not kini:
            kini = calon
        else:
            baris.append(kini)
            kini = k
    if kini:
        baris.append(kini)
    if len(baris) > maks_baris:
        baris = baris[: maks_baris - 1] + [" ".join(baris[maks_baris - 1 :])]
    return baris


def kue_rapi(kue: list[dict]) -> list[dict]:
    """Salin kue dengan teks tiap kue dipecah ulang menjadi baris pendek."""
    return [
        {
            "mulai_ms": k["mulai_ms"],
            "selesai_ms": k["selesai_ms"],
            "baris": pecah_baris(" ".join(k["baris"])),
        }
        for k in kue
    ]


# ------------------------------------------------------------ ffmpeg


def _larikan_path_filter(path) -> str:
    """Larikan path berkas untuk dipakai di dalam filtergraph ffmpeg."""
    hasil = str(path).replace("\\", "\\\\")
    for karakter in (":", "'", ",", ";", "[", "]"):
        hasil = hasil.replace(karakter, "\\" + karakter)
    return hasil


def bangun_filter_video(path_srt) -> str:
    """Filtergraph reframe vertikal blur-pad + subtitle bakar.

    Bila `path_srt` None, subtitle bakar dilewati (tidak ada ucapan
    yang terdeteksi pada segmen).
    """
    dasar = (
        "[0:v]split=2[latar][depan];"
        "[latar]scale=1080:1920:force_original_aspect_ratio=increase,"
        "crop=1080:1920,gblur=sigma=40[latarb];"
        "[depan]scale=1080:-2[depans];"
        "[latarb][depans]overlay=(W-w)/2:(H-h)/2"
    )
    if path_srt is None:
        return dasar + "[v]"
    return (
        dasar
        + f",subtitles='{_larikan_path_filter(path_srt)}'"
        + f":force_style='{GAYA_SUBTITLE}'[v]"
    )


def bangun_perintah_ffmpeg(
    berkas, mulai: float, sampai: float, path_srt, keluaran
) -> list[str]:
    """Perintah ffmpeg lengkap untuk memotong & mengolah satu segmen."""
    return [
        "ffmpeg",
        "-y",
        "-ss",
        f"{mulai:.3f}",
        "-to",
        f"{sampai:.3f}",
        "-i",
        str(berkas),
        "-filter_complex",
        bangun_filter_video(path_srt),
        "-map",
        "[v]",
        "-map",
        "0:a:0",
        "-af",
        "loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000",
        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-crf",
        "20",
        "-r",
        "30",
        "-c:a",
        "aac",
        "-b:a",
        "160k",
        str(keluaran),
    ]


def bangun_perintah_ffprobe(berkas) -> list[str]:
    """Perintah ffprobe untuk laporan singkat hasil potong."""
    return [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration,size",
        "-show_entries",
        "stream=codec_type,codec_name,width,height",
        "-of",
        "json",
        str(berkas),
    ]


def ringkasan_probe(data: dict) -> dict:
    """Ringkas keluaran JSON ffprobe menjadi resolusi/durasi/ukuran."""
    if not isinstance(data, dict):
        data = {}
    fmt = data.get("format")
    if not isinstance(fmt, dict):
        fmt = {}
    resolusi = "-"
    streams = data.get("streams")
    for s in streams if isinstance(streams, list) else []:
        if not isinstance(s, dict) or s.get("codec_type") != "video":
            continue
        lebar, tinggi = angka_aman(s.get("width")), angka_aman(s.get("height"))
        if lebar and tinggi:
            resolusi = f"{int(lebar)}x{int(tinggi)}"
            break
    durasi = angka_aman(fmt.get("duration"))
    ukuran = angka_aman(fmt.get("size"))
    return {
        "resolusi": resolusi,
        "durasi_detik": durasi,
        "ukuran_byte": int(ukuran) if ukuran is not None else None,
    }


# ---------------------------------------------------------- Transkrip


def jalankan_ffmpeg(perintah: list[str], timeout: int = TIMEOUT_FFMPEG_DETIK):
    """Jalankan ffmpeg/ffprobe berbatas waktu (audit U4).

    Timeout/alat hilang menjadi KesalahanUnduh rapi, bukan gantung
    tanpa batas atau traceback.
    """
    try:
        return subprocess.run(
            perintah, check=False, capture_output=True, text=True, timeout=timeout
        )
    except FileNotFoundError:
        raise KesalahanUnduh(
            f"{perintah[0]} tidak ditemukan. Pasang ffmpeg dulu.",
            kode_keluar=2,
            kategori="alat-hilang",
        )
    except subprocess.TimeoutExpired:
        raise KesalahanUnduh(
            f"{perintah[0]} terlalu lama berjalan dan dihentikan "
            f"(batas {timeout} detik).",
            kode_keluar=7,
            kategori="ffmpeg",
        )


def minta_whisper():
    """Impor faster-whisper; pesan sopan bila extra belum terpasang."""
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        raise KesalahanUnduh(
            "Perintah 'potong' butuh paket tambahan faster-whisper. "
            'Pasang dengan: pip install "unduh-video[potong]"',
            kode_keluar=2,
            kategori="alat-hilang",
        )
    return WhisperModel


_POLA_NAMA_MODEL = re.compile(r"^[a-z0-9][a-z0-9._-]*$")


def validasi_nama_model(nama: str) -> str:
    """Nama model hanya pola aman (audit U11).

    Menolak path/traversal/repo arbitrer: folder lokal hanya lewat
    UNDUH_FOLDER_MODEL atau folder model-<nama> yang sah, dan nama
    yang diteruskan ke WhisperModel tidak bisa berupa path.
    """
    if not isinstance(nama, str) or not _POLA_NAMA_MODEL.match(nama) or ".." in nama:
        raise KesalahanUnduh(
            f"Nama model '{nama}' tidak valid. Pakai nama model dikenal "
            "seperti tiny, base, small, medium, atau large-v3.",
            kode_keluar=2,
            kategori="model",
        )
    return nama


def cari_folder_model(nama: str) -> Path | None:
    """Cari folder model lokal untuk nama model tertentu.

    Urutan: $UNDUH_FOLDER_MODEL, ~/.cache/unduh/model-<nama>,
    ./model-<nama> di folder kerja. Folder dianggap sah bila berisi
    model.bin.
    """
    validasi_nama_model(nama)
    kandidat: list[Path] = []
    env = os.environ.get("UNDUH_FOLDER_MODEL")
    if env:
        kandidat.append(Path(env))
    kandidat.append(Path.home() / ".cache" / "unduh" / f"model-{nama}")
    kandidat.append(Path.cwd() / f"model-{nama}")
    for k in kandidat:
        if (k / "model.bin").exists():
            return k
    return None


def _muat_wav_numpy(path_wav: Path):
    """Muat WAV PCM 16-bit mono menjadi array float32 numpy.

    Audio dimasukkan sebagai array (bukan path) karena decode bawaan
    faster-whisper lewat PyAV pernah tidak cocok versinya di mesin
    kami; jalur WAV + numpy ini yang terbukti pada uji v1.
    """
    try:
        import numpy as np
    except ImportError:
        raise KesalahanUnduh(
            "numpy tidak ditemukan; ia seharusnya ikut terpasang "
            "bersama faster-whisper (extra 'potong').",
            kode_keluar=2,
            kategori="alat-hilang",
        )
    with wave.open(str(path_wav), "rb") as w:
        raw = w.readframes(w.getnframes())
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0


def transkrip_segmen(
    berkas, mulai: float, sampai: float, nama_model: str, folder_kerja: Path
) -> tuple[list[dict], float]:
    """Transkrip rentang [mulai, sampai] ± bantalan dengan faster-whisper.

    Mengembalikan (kue bertanda waktu ABSOLUT, detik proses transkrip).
    """
    validasi_nama_model(nama_model)
    WhisperModel = minta_whisper()

    awal_audio = max(0.0, mulai - BANTALAN_DETIK)
    akhir_audio = sampai + BANTALAN_DETIK
    wav = Path(folder_kerja) / "audio-segmen.wav"
    perintah_audio = [
        "ffmpeg",
        "-y",
        "-ss",
        f"{awal_audio:.3f}",
        "-to",
        f"{akhir_audio:.3f}",
        "-i",
        str(berkas),
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-c:a",
        "pcm_s16le",
        str(wav),
    ]
    proc = jalankan_ffmpeg(perintah_audio)
    if proc.returncode != 0 or not wav.exists():
        raise KesalahanUnduh(
            "Gagal mengekstrak audio segmen dengan ffmpeg. "
            "Pastikan berkas sumber bisa dibaca ffmpeg.",
            kode_keluar=1,
            kategori="ffmpeg",
        )

    folder = cari_folder_model(nama_model)
    sumber_model = str(folder) if folder else nama_model
    try:
        model = WhisperModel(sumber_model, device="cpu", compute_type="int8")
    except Exception:  # noqa: BLE001 — semua kegagalan muat model jadi satu pesan ramah
        raise KesalahanUnduh(
            f"Model '{nama_model}' gagal dimuat. Bila unduhan otomatis "
            "dari Hugging Face bermasalah (rate-limit), unduh berkas "
            "model secara manual dari domain resmi "
            f"{REPO_MODEL.format(nama=nama_model)} (config.json, "
            "model.bin, tokenizer.json, vocabulary.txt) lalu letakkan "
            f"di folder ~/.cache/unduh/model-{nama_model}/.",
            kode_keluar=2,
            kategori="model",
        )

    audio = _muat_wav_numpy(wav)
    t0 = time.time()
    segments, _info = model.transcribe(audio, language="id", vad_filter=True)
    kue: list[dict] = []
    for seg in segments:
        teks = seg.text.strip()
        if not teks:
            continue
        kue.append(
            {
                "mulai_ms": round((awal_audio + seg.start) * 1000),
                "selesai_ms": round((awal_audio + seg.end) * 1000),
                "baris": [teks],
            }
        )
    return kue, time.time() - t0

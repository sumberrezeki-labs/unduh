"""Tes regresi perbaikan audit Ember 10 Des 2026 (U1–U14).

Setiap tes ditulis dulu dan gagal di kode lama, membuktikan cacatnya,
baru kode diperbaiki sampai hijau. Semua tanpa jaringan.
"""

import argparse
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from unduh import cli, inti, potong
from unduh.inti import KesalahanUnduh

URL = "https://contoh.com/video"


class TesBatasUnduhan(unittest.TestCase):
    """U1: batas ukuran, tanpa fallback /best, anti-timpa unduhan."""

    def test_perintah_ambil_ada_batas_ukuran_dan_no_overwrites(self):
        args = inti.bangun_perintah_ambil_video(URL, 720, Path("/tmp/x"))
        self.assertIn("--max-filesize", args)
        self.assertIn("--no-overwrites", args)

    def test_format_tidak_berakhir_best_polos(self):
        args = inti.bangun_perintah_ambil_video(URL, 720, Path("/tmp/x"))
        fmt = args[args.index("-f") + 1]
        self.assertFalse(fmt.endswith("/best"), fmt)

    def test_maks_tidak_valid_ditolak(self):
        for maks in (0, -1):
            with self.assertRaises(KesalahanUnduh):
                inti.bangun_perintah_ambil_video(URL, maks, Path("/tmp/x"))


class TesFolderHasil(unittest.TestCase):
    """U2: folder judul sama tidak menimpa hasil lama."""

    def test_folder_kedua_berjudul_sama_tidak_menimpa(self):
        with tempfile.TemporaryDirectory() as tmp:
            pertama = cli._folder_hasil(tmp, "Judul Sama")
            (pertama / "meta.json").write_text("{}", encoding="utf-8")
            kedua = cli._folder_hasil(tmp, "Judul Sama")
            self.assertNotEqual(pertama, kedua)
            self.assertTrue((pertama / "meta.json").exists())

    def test_tulis_teks_menolak_symlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "target.txt"
            target.write_text("asli", encoding="utf-8")
            tautan = Path(tmp) / "meta.json"
            tautan.symlink_to(target)
            with self.assertRaises(KesalahanUnduh):
                cli._tulis_teks_aman(tautan, "jahat")
            self.assertEqual(target.read_text(encoding="utf-8"), "asli")


class TesUrlInternal(unittest.TestCase):
    """U3: tolak localhost/IP privat/link-local/kredensial."""

    def test_url_internal_ditolak(self):
        for url in (
            "http://169.254.169.254/latest/meta-data/",
            "http://localhost:8080/admin",
            "http://127.0.0.1/admin",
            "http://192.168.1.1/admin",
            "http://10.0.0.5/admin",
            "http://[::1]/admin",
            "https://pengguna:sandi@contoh.com/video",
        ):
            self.assertFalse(inti.validasi_url(url), url)

    def test_url_publik_tetap_diterima(self):
        self.assertTrue(inti.validasi_url("https://youtu.be/BXhDWwFWKT0"))
        self.assertTrue(inti.validasi_url("http://contoh.com/v.mp4"))

    def test_bersihkan_url_membuang_kredensial(self):
        bersih = inti.bersihkan_url("https://pengguna:sandi@contoh.com/v?x=1")
        self.assertNotIn("sandi", bersih)
        self.assertIn("contoh.com", bersih)


class TesTimeoutSubprocess(unittest.TestCase):
    """U4: ffmpeg/ffprobe punya timeout, kegagalan jadi KesalahanUnduh."""

    def test_transkrip_ffmpeg_timeout_jadi_kesalahan_rapi(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(potong, "minta_whisper", return_value=object),
            mock.patch.object(
                potong.subprocess,
                "run",
                side_effect=subprocess.TimeoutExpired("ffmpeg", 1),
            ),
            self.assertRaises(KesalahanUnduh),
        ):
            potong.transkrip_segmen(Path(tmp) / "v.mp4", 0.0, 10.0, "small", Path(tmp))

    def test_perintah_ffmpeg_dijalankan_dengan_timeout(self):
        hasil = subprocess.CompletedProcess([], 0, "", "")
        with mock.patch.object(potong.subprocess, "run", return_value=hasil) as jalan:
            potong.jalankan_ffmpeg(["ffmpeg", "-version"], timeout=5)
        self.assertEqual(jalan.call_args.kwargs.get("timeout"), 5)


class TesDataTakTerduga(unittest.TestCase):
    """U5+U12: JSON platform/ffprobe bertipe aneh tidak crash traceback."""

    def test_info_format_campuran_tipe(self):
        info = {
            "title": "X",
            "duration": "bukan-angka",
            "formats": [{"height": "720"}, {"height": 360}, {"height": None}],
            "subtitles": {},
            "automatic_captions": {},
        }
        with mock.patch.object(cli, "_ambil_info", return_value=info):
            self.assertEqual(cli.perintah_info(argparse.Namespace(url=URL)), 0)

    def test_ringksan_probe_tanpa_height(self):
        data = {
            "streams": [{"codec_type": "video", "width": 1080}],
            "format": {"duration": "abc", "size": "xyz"},
        }
        ringkas = potong.ringkasan_probe(data)
        self.assertEqual(ringkas["resolusi"], "-")
        self.assertIsNone(ringkas["durasi_detik"])
        self.assertIsNone(ringkas["ukuran_byte"])

    def test_format_durasi_tahan_tipe_aneh(self):
        self.assertEqual(inti.format_durasi("bukan-angka"), "-")


class TesBatasRentangDanUkuran(unittest.TestCase):
    """U9+U6: batas durasi segmen dan ukuran berkas subtitle."""

    def test_rentang_raksasa_ditolak(self):
        with self.assertRaises(KesalahanUnduh):
            potong.validasi_rentang(0.0, 10**9)

    def test_baca_teks_terbatas_menolak_berkas_raksasa(self):
        with tempfile.TemporaryDirectory() as tmp:
            berkas = Path(tmp) / "sub.srt"
            berkas.write_text("x" * 100, encoding="utf-8")
            with self.assertRaises(KesalahanUnduh):
                inti.baca_teks_terbatas(berkas, maks_byte=10)
            self.assertEqual(inti.baca_teks_terbatas(berkas, maks_byte=1000), "x" * 100)


class TesAntiTimpaPotong(unittest.TestCase):
    """U10+U14: keluaran potong tidak menimpa sumber/berkas lama."""

    def _args(self, berkas, keluaran):
        return argparse.Namespace(
            berkas=str(berkas),
            mulai="0",
            sampai="10",
            model="small",
            keluaran=str(keluaran) if keluaran else None,
            srt=None,
            timpa=False,
        )

    def test_keluaran_sama_dengan_sumber_ditolak(self):
        with tempfile.TemporaryDirectory() as tmp:
            sumber = Path(tmp) / "video.mp4"
            sumber.write_bytes(b"asli")
            with self.assertRaises(KesalahanUnduh):
                cli.perintah_potong(self._args(sumber, sumber))
            self.assertEqual(sumber.read_bytes(), b"asli")

    def test_keluaran_sudah_ada_ditolak_tanpa_timpa(self):
        with tempfile.TemporaryDirectory() as tmp:
            sumber = Path(tmp) / "video.mp4"
            sumber.write_bytes(b"asli")
            keluaran = Path(tmp) / "klip.mp4"
            keluaran.write_bytes(b"lama")
            with self.assertRaises(KesalahanUnduh):
                cli.perintah_potong(self._args(sumber, keluaran))
            self.assertEqual(keluaran.read_bytes(), b"lama")

    def test_srt_samping_sudah_ada_ditolak(self):
        with tempfile.TemporaryDirectory() as tmp:
            sumber = Path(tmp) / "video.mp4"
            sumber.write_bytes(b"asli")
            (Path(tmp) / "klip.srt").write_text("lama", encoding="utf-8")
            with self.assertRaises(KesalahanUnduh):
                cli.perintah_potong(self._args(sumber, Path(tmp) / "klip.mp4"))


class TesModel(unittest.TestCase):
    """U11: nama model hanya pola aman."""

    def test_nama_model_traversal_ditolak(self):
        for nama in ("a/../../model-jahat", "../jahat", "/tmp/model", "a/b"):
            with self.assertRaises(KesalahanUnduh, msg=nama):
                potong.cari_folder_model(nama)

    def test_nama_model_sah_tetap_boleh(self):
        self.assertIsNone(potong.cari_folder_model("model-yang-tidak-ada-xyz"))


class TesKecilKecil(unittest.TestCase):
    """U7+U8+U13: pemisah --, nama Windows, escape filtergraph."""

    def test_url_didahului_pemisah(self):
        for args in (
            inti.bangun_perintah_info(URL),
            inti.bangun_perintah_ambil_video(URL, 720, Path("/tmp/x")),
            inti.bangun_perintah_subtitle(
                URL, {"kode": "id", "sumber": "manual"}, Path("/tmp/x")
            ),
        ):
            self.assertEqual(args[-2:], ["--", URL], args)

    def test_nama_cadangan_windows_ditolak(self):
        for nama in ("CON", "PRN", "AUX", "NUL", "COM1", "LPT9", "con.txt"):
            hasil = inti.sanitasi_nama(nama)
            self.assertNotEqual(hasil.upper().split(".")[0], nama.split(".")[0])

    def test_escape_filtergraph_lengkap(self):
        hasil = potong._larikan_path_filter("a,b;c[d]e.srt")
        for mentah in (",", ";", "[", "]"):
            self.assertIn("\\" + mentah, hasil)


if __name__ == "__main__":
    unittest.main()

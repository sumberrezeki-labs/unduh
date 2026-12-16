#!/usr/bin/env python3
"""Ekstrak + validasi whitelist dependensi dari pyproject.toml.

Cakupan: project.dependencies, project.optional-dependencies,
dependency-groups (PEP 735), build-system.requires.
Tiap entri di-parse packaging.Requirement; direct reference (URL),
self-reference, dan entri bukan string ditolak. Keluaran
requirements-audit.txt berisi str(req) ternormalisasi, satu per baris.
Hanya parse TOML — tidak memasang/menjalankan kode repo.
"""
import os
import re
import sys
import tomllib

try:
    from packaging.requirements import InvalidRequirement, Requirement
    from packaging.utils import canonicalize_name
except ImportError:  # CI: pakai salinan vendored milik pip
    from pip._vendor.packaging.requirements import InvalidRequirement, Requirement
    from pip._vendor.packaging.utils import canonicalize_name


def gagal(pesan):
    print(f"::error::{pesan}")
    sys.exit(1)


def ambil_daftar(nilai, label):
    if nilai is None:
        return []
    if not isinstance(nilai, list) or not all(isinstance(x, str) for x in nilai):
        gagal(f"{label} harus list of str; ditemukan {type(nilai).__name__}.")
    return list(nilai)


def main():
    if not os.path.exists("pyproject.toml"):
        gagal("pyproject.toml tidak ditemukan; workflow pip-audit membutuhkannya.")
    with open("pyproject.toml", "rb") as f:
        data = tomllib.load(f)
    project = data.get("project", {})
    nama_sendiri = canonicalize_name(str(project.get("name", "")))

    mentah = []
    mentah += ambil_daftar(project.get("dependencies"), "project.dependencies")
    for nama, extra in project.get("optional-dependencies", {}).items():
        mentah += ambil_daftar(extra, f"optional-dependencies.{nama}")
    for nama, grup in data.get("dependency-groups", {}).items():
        # Entri PEP 735 bisa {include-group = "..."}; hanya string yang diaudit,
        # dict selain include-group ditolak agar tidak lolos diam-diam.
        if not isinstance(grup, list):
            gagal(f"dependency-groups.{nama} harus list.")
        for entri in grup:
            if isinstance(entri, dict) and set(entri) == {"include-group"}:
                continue
            if not isinstance(entri, str):
                gagal(f"dependency-groups.{nama}: entri tidak dikenal {entri!r}.")
            mentah.append(entri)
    mentah += ambil_daftar(
        data.get("build-system", {}).get("requires"), "build-system.requires"
    )

    hasil = []
    for dep in mentah:
        if not dep.strip() or "\n" in dep or "\r" in dep or "${" in dep:
            gagal(f"Dependensi ditolak: {dep!r} — kosong/newline/ekspansi variabel.")
        try:
            req = Requirement(dep)
        except InvalidRequirement:
            gagal(f"Dependensi ditolak: {dep!r} — bukan requirement PEP 508 valid.")
        if req.url:
            gagal(f"Dependensi ditolak: {dep!r} — direct reference/URL dilarang.")
        if nama_sendiri and canonicalize_name(req.name) == nama_sendiri:
            gagal(f"Dependensi ditolak: {dep!r} — self-reference dilarang.")
        hasil.append(str(req))

    hasil = sorted(set(hasil), key=str.lower)
    with open("requirements-audit.txt", "w") as f:
        f.write("\n".join(hasil) + ("\n" if hasil else ""))
    print(f"{len(hasil)} dependensi tervalidasi:", hasil)


if __name__ == "__main__":
    main()

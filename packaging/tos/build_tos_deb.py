#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build and validate TerraMaster TOS 7 single-package .deb archives for Luna Sync.

Produces standard Debian binary packages (`!<arch>` AR format with `debian-binary`,
`control.tar.gz`, and `data.tar.gz`) for both `x86_64` (`amd64`) and `aarch64` (`arm64`)
with deterministic root:root ownership, exact POSIX file modes, LF line endings,
bundled pure-Python runtime wheels (Flask/Werkzeug/Jinja2), and built-in validation
against TerraMaster's Developer Platform API & Chapter 16 Review Standards.
"""

import argparse
import configparser
import gzip
import hashlib
import io
import json
import os
import pathlib
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import time
import urllib.request
import xml.etree.ElementTree as ET
import zipfile

APPID = "lunasync"

PURE_PYTHON_WHEELS = [
    ("flask", "3.1.0"),
    ("werkzeug", "3.1.3"),
    ("jinja2", "3.1.6"),
    ("markupsafe", "3.0.2"),
    ("itsdangerous", "2.2.0"),
    ("click", "8.1.8"),
    ("blinker", "1.9.0"),
]

PYPI_JSON_ENDPOINTS = [
    "https://pypi.tuna.tsinghua.edu.cn/pypi/{pkg}/{ver}/json",
    "https://mirrors.aliyun.com/pypi/web/json/{pkg}",
    "https://pypi.org/pypi/{pkg}/{ver}/json",
]

REQUIRED_14_LANGS = [
    "zh-cn", "zh-hk", "en-us", "fr-fr", "de-de", "it-it", "es-es",
    "hu-hu", "ja-jp", "ko-kr", "pl-pl", "ru-ru", "tr-tr", "pt-pt",
]

FULL_26_LANGS = [
    "zh-cn", "zh-hk", "en-us", "ko-kr", "ja-jp", "de-de", "fr-fr",
    "it-it", "es-es", "hu-hu", "pl-pl", "tr-tr", "ru-ru", "pt-pt",
    "cs-cz", "da-dk", "nl-nl", "nb-no", "sv-se", "el-gr", "ro-ro",
    "th-th", "vi-vn", "id-id", "ar-sa", "he-il",
]

TEXT_EXTENSIONS = {
    ".py", ".sh", ".ini", ".lang", ".service", ".env", ".conf",
    ".html", ".css", ".js", ".json", ".md", ".txt", ".svg",
}


FFPROBE_NPM_PACKAGES = {
    "x86_64": "@ffprobe-installer/linux-x64",
    "aarch64": "@ffprobe-installer/linux-arm64",
}

NPM_REGISTRIES = [
    "https://registry.npmmirror.com",
    "https://registry.npmjs.org",
]


def fetch_static_ffmpeg(cache_dir: pathlib.Path, bin_out_dir: pathlib.Path, platform_name: str) -> None:
    """Bundle architecture-matched Linux static ffmpeg (via imageio-ffmpeg) & ffprobe (via ffprobe-installer)."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    if bin_out_dir.exists():
        shutil.rmtree(bin_out_dir)
    bin_out_dir.mkdir(parents=True, exist_ok=True)

    # 1. Fetch modern Linux ffmpeg binary via imageio-ffmpeg wheel (manylinux_2_28)
    tmp_ff = cache_dir / f"imageio-ff-{platform_name}"
    if not any(tmp_ff.rglob("ffmpeg-linux*")):
        if tmp_ff.exists():
            shutil.rmtree(tmp_ff)
        tmp_ff.mkdir(parents=True, exist_ok=True)
        uv_plat = {"x86_64": "x86_64-manylinux_2_28", "aarch64": "aarch64-manylinux_2_28"}[platform_name]
        pip_plat = {"x86_64": "manylinux_2_28_x86_64", "aarch64": "manylinux_2_28_aarch64"}[platform_name]
        index_url = os.environ.get("PIP_INDEX_URL", "https://pypi.tuna.tsinghua.edu.cn/simple")

        uv_bin = shutil.which("uv")
        if not uv_bin:
            for cand in (os.path.expanduser("~/.local/bin/uv"), os.path.expanduser(r"~\.local\bin\uv.exe")):
                if os.path.isfile(cand):
                    uv_bin = cand
                    break

        print(f"  [ffmpeg] Fetching Linux {platform_name} static ffmpeg binary ...")
        if uv_bin:
            subprocess.run(
                [
                    uv_bin, "pip", "install", "--target", str(tmp_ff),
                    "--python-version", "3.10", "--python-platform", uv_plat,
                    "--only-binary", ":all:", "--no-deps", "--index-url", index_url,
                    "imageio-ffmpeg>=0.5.1",
                ],
                check=True,
            )
        else:
            subprocess.run(
                [
                    sys.executable, "-m", "pip", "install", "--target", str(tmp_ff),
                    "--platform", pip_plat, "--implementation", "cp", "--python-version", "3.10",
                    "--only-binary=:all:", "--no-deps", "-i", index_url,
                    "imageio-ffmpeg>=0.5.1",
                ],
                check=True,
            )

    ff_candidates = list(tmp_ff.rglob("ffmpeg-linux*"))
    if not ff_candidates:
        raise RuntimeError(f"Failed to locate ffmpeg-linux* inside imageio-ffmpeg for {platform_name}")
    shutil.copyfile(ff_candidates[0], bin_out_dir / "ffmpeg")

    # 2. Fetch Linux static ffprobe binary via npmmirror / npmjs tarball
    npm_pkg = FFPROBE_NPM_PACKAGES[platform_name]
    cached_tgz = cache_dir / f"ffprobe-{platform_name}.tgz"
    if not cached_tgz.is_file() or cached_tgz.stat().st_size < 1_000_000:
        print(f"  [ffprobe] Fetching Linux {platform_name} static ffprobe binary ...")
        tgz_url = None
        for reg in NPM_REGISTRIES:
            try:
                meta_req = urllib.request.Request(
                    f"{reg}/{npm_pkg}/latest",
                    headers={"User-Agent": "lunasync-tos-builder/1.0"},
                )
                with urllib.request.urlopen(meta_req, timeout=15) as r:
                    tgz_url = json.loads(r.read().decode("utf-8"))["dist"]["tarball"]
                if tgz_url:
                    dl_req = urllib.request.Request(tgz_url, headers={"User-Agent": "lunasync-tos-builder/1.0"})
                    part = cached_tgz.with_suffix(".part")
                    with urllib.request.urlopen(dl_req, timeout=90) as resp, open(part, "wb") as out_f:
                        while True:
                            chunk = resp.read(262144)
                            if not chunk:
                                break
                            out_f.write(chunk)
                    part.replace(cached_tgz)
                    break
            except Exception:
                continue

    with tarfile.open(cached_tgz, mode="r:gz") as tf:
        for member in tf.getmembers():
            if member.isfile() and os.path.basename(member.name) in ("ffprobe", "LICENSE"):
                target_name = "FFPROBE-LICENSE.txt" if os.path.basename(member.name) == "LICENSE" else "ffprobe"
                raw = tf.extractfile(member).read()
                if target_name.endswith(".txt"):
                    raw = normalize_lf_no_bom(raw)
                (bin_out_dir / target_name).write_bytes(raw)

    for req_bin in ("ffmpeg", "ffprobe"):
        bp = bin_out_dir / req_bin
        if not bp.is_file() or bp.stat().st_size < 1_000_000:
            raise RuntimeError(f"Bundled static {req_bin} missing or invalid for {platform_name}")


def normalize_lf_no_bom(raw: bytes) -> bytes:
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    return raw.replace(b"\r\n", b"\n").replace(b"\r", b"\n")


def install_platform_wheels(pylib_dir: pathlib.Path, platform_name: str) -> None:
    """Install target-architecture Python 3.10 manylinux wheels (Flask + Pillow) into pylib_dir."""
    if pylib_dir.exists():
        shutil.rmtree(pylib_dir)
    pylib_dir.mkdir(parents=True, exist_ok=True)

    uv_plat = {
        "x86_64": "x86_64-manylinux2014",
        "aarch64": "aarch64-manylinux2014",
    }[platform_name]
    pip_plat = {
        "x86_64": "manylinux2014_x86_64",
        "aarch64": "manylinux2014_aarch64",
    }[platform_name]

    packages = ["flask>=3.0,<3.2", "pillow>=10.0,<12.0"]
    index_url = os.environ.get("PIP_INDEX_URL", "https://pypi.tuna.tsinghua.edu.cn/simple")

    uv_bin = shutil.which("uv")
    if not uv_bin:
        for cand in (
            os.path.expanduser("~/.local/bin/uv"),
            os.path.expanduser(r"~\.local\bin\uv.exe"),
        ):
            if os.path.isfile(cand):
                uv_bin = cand
                break

    if uv_bin:
        cmd = [
            uv_bin,
            "pip",
            "install",
            "--target",
            str(pylib_dir),
            "--python-version",
            "3.10",
            "--python-platform",
            uv_plat,
            "--only-binary",
            ":all:",
            "--index-url",
            index_url,
            *packages,
        ]
        subprocess.run(cmd, check=True)
    else:
        cmd = [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--target",
            str(pylib_dir),
            "--platform",
            pip_plat,
            "--implementation",
            "cp",
            "--python-version",
            "3.10",
            "--only-binary=:all:",
            "-i",
            index_url,
            *packages,
        ]
        subprocess.run(cmd, check=True)

    # Clean transient installer lock/bin/cache artifacts
    for extra in (pylib_dir / ".lock", pylib_dir / "bin"):
        if extra.is_dir():
            shutil.rmtree(extra)
        elif extra.is_file():
            extra.unlink()
    for pyc in list(pylib_dir.rglob("*.pyc")):
        pyc.unlink()
    for cache_d in list(pylib_dir.rglob("__pycache__")):
        if cache_d.is_dir():
            shutil.rmtree(cache_d)
    for text_f in pylib_dir.rglob("*"):
        if text_f.is_file() and text_f.suffix.lower() in TEXT_EXTENSIONS:
            text_f.write_bytes(normalize_lf_no_bom(text_f.read_bytes()))


def add_tar_dir(tf: tarfile.TarFile, arcname: str, mtime: int) -> None:
    ti = tarfile.TarInfo(name=arcname.rstrip("/") + "/")
    ti.type = tarfile.DIRTYPE
    ti.mode = 0o755
    ti.uid = 0
    ti.gid = 0
    ti.uname = "root"
    ti.gname = "root"
    ti.mtime = mtime
    tf.addfile(ti)


def add_tar_bytes(tf: tarfile.TarFile, arcname: str, data: bytes, mode: int, mtime: int) -> None:
    ti = tarfile.TarInfo(name=arcname)
    ti.type = tarfile.REGTYPE
    ti.size = len(data)
    ti.mode = mode
    ti.uid = 0
    ti.gid = 0
    ti.uname = "root"
    ti.gname = "root"
    ti.mtime = mtime
    tf.addfile(ti, io.BytesIO(data))


def build_tar_gz(entries: list[tuple[str, bytes | None, int]], mtime: int) -> bytes:
    """Create a deterministic gzip-compressed GNU/POSIX tar archive."""
    raw_tar = io.BytesIO()
    with tarfile.open(fileobj=raw_tar, mode="w", format=tarfile.GNU_FORMAT) as tf:
        seen_dirs: set[str] = set()
        for arcname, payload, mode in entries:
            if payload is None:
                dkey = arcname.rstrip("/")
                if dkey not in seen_dirs:
                    seen_dirs.add(dkey)
                    add_tar_dir(tf, dkey, mtime)
            else:
                parent_parts = arcname.split("/")[:-1]
                for i in range(1, len(parent_parts) + 1):
                    dkey = "/".join(parent_parts[:i])
                    if dkey and dkey not in seen_dirs:
                        seen_dirs.add(dkey)
                        add_tar_dir(tf, dkey, mtime)
                add_tar_bytes(tf, arcname, payload, mode, mtime)

    gz_buf = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=gz_buf, compresslevel=9, mtime=mtime) as gz:
        gz.write(raw_tar.getvalue())
    return gz_buf.getvalue()


def build_webui_bz2(webui_dir: pathlib.Path, mtime: int) -> bytes:
    """Create deterministic bzip2-compressed tar archive webui.bz2 required by TOSAppSelfTestingTool [F22]."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:bz2") as tf:
        add_tar_dir(tf, ".", mtime)
        for p in sorted(webui_dir.rglob("*")):
            if p.is_dir():
                continue
            rel = "./" + p.relative_to(webui_dir).as_posix()
            raw = normalize_lf_no_bom(p.read_bytes()) if p.suffix.lower() in TEXT_EXTENSIONS else p.read_bytes()
            add_tar_bytes(tf, rel, raw, 0o644, mtime)
    return buf.getvalue()


def pack_ar_archive(members: list[tuple[str, bytes, int]], mtime: int) -> bytes:
    """Assemble a standard Debian AR archive (`!<arch>\\n`)."""
    out = io.BytesIO()
    out.write(b"!<arch>\n")
    for name, data, mode in members:
        mode_oct = f"{mode:o}"
        header = (
            f"{name:<16}"
            f"{mtime:<12}"
            f"{0:<6}"
            f"{0:<6}"
            f"{mode_oct:<8}"
            f"{len(data):<10}"
            "`\n"
        ).encode("ascii")
        assert len(header) == 60, f"Invalid AR header size: {len(header)}"
        out.write(header)
        out.write(data)
        if len(data) % 2 == 1:
            out.write(b"\n")
    return out.getvalue()


def build_platform_deb(
    repo_root: pathlib.Path,
    tos_dir: pathlib.Path,
    pylib_dir: pathlib.Path,
    depbin_dir: pathlib.Path,
    out_dir: pathlib.Path,
    platform_name: str,
) -> pathlib.Path:
    dpkg_arch = {"x86_64": "amd64", "aarch64": "arm64"}[platform_name]
    mtime = int(time.time())

    # 1. Load & customize config.ini for target platform
    cfg_raw = json.loads((tos_dir / "config.ini").read_text(encoding="utf-8"))
    cfg_raw["platform"] = platform_name
    cfg_bytes = (json.dumps(cfg_raw, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    version = cfg_raw["version"]

    # 2. Assemble data.tar.gz entries (prefixed with ./ per dpkg-deb convention)
    data_entries: list[tuple[str, bytes | None, int]] = [
        (".", None, 0o755),
        ("./usr", None, 0o755),
        ("./usr/local", None, 0o755),
        (f"./usr/local/{APPID}", None, 0o755),
        (f"./usr/local/{APPID}/data", None, 0o750),
        (f"./usr/local/{APPID}/logs", None, 0o750),
    ]

    # Core TOS metadata & runtime scripts
    data_entries.append((f"./usr/local/{APPID}/config.ini", cfg_bytes, 0o644))

    lang_bytes = normalize_lf_no_bom((tos_dir / f"{APPID}.lang").read_bytes())
    data_entries.append((f"./usr/local/{APPID}/{APPID}.lang", lang_bytes, 0o644))

    env_bytes = normalize_lf_no_bom((tos_dir / f"{APPID}.env").read_bytes())
    data_entries.append((f"./usr/local/{APPID}/{APPID}.env", env_bytes, 0o644))

    svg_bytes = normalize_lf_no_bom((tos_dir / "images" / "icons" / f"{APPID}.svg").read_bytes())
    data_entries.append((f"./usr/local/{APPID}/images/icons/{APPID}.svg", svg_bytes, 0o644))

    bin_bytes = normalize_lf_no_bom((tos_dir / "bin" / APPID).read_bytes())
    data_entries.append((f"./usr/local/{APPID}/bin/{APPID}", bin_bytes, 0o755))

    svc_bytes = normalize_lf_no_bom((tos_dir / "init.d" / f"{APPID}.service").read_bytes())
    data_entries.append((f"./usr/local/{APPID}/init.d/{APPID}.service", svc_bytes, 0o644))

    webui_bz2_bytes = build_webui_bz2(tos_dir / "webui", mtime)
    data_entries.append((f"./usr/local/{APPID}/webui.bz2", webui_bz2_bytes, 0o644))

    # Legal & license notices inside package (§16.2 Compliance)
    for doc_name in ("LICENSE", "PRIVACY.md", "TERMS.md", "THIRD-PARTY-NOTICES.md"):
        doc_path = repo_root / doc_name
        if doc_path.is_file():
            data_entries.append(
                (f"./usr/local/{APPID}/{doc_name}", normalize_lf_no_bom(doc_path.read_bytes()), 0o644)
            )

    # Application Python source code (app/)
    app_src = repo_root / "app"
    for p in sorted(app_src.rglob("*")):
        if p.is_dir():
            continue
        if "__pycache__" in p.parts or p.suffix == ".pyc":
            continue
        rel = p.relative_to(app_src).as_posix()
        raw = p.read_bytes()
        if p.suffix.lower() in TEXT_EXTENSIONS:
            raw = normalize_lf_no_bom(raw)
        data_entries.append((f"./usr/local/{APPID}/app/{rel}", raw, 0o644))

    # Bundled open-source fonts (fonts/)
    fonts_src = repo_root / "fonts"
    if fonts_src.is_dir():
        for p in sorted(fonts_src.rglob("*")):
            if p.is_dir():
                continue
            rel = p.relative_to(fonts_src).as_posix()
            raw = p.read_bytes()
            if p.suffix.lower() in TEXT_EXTENSIONS or p.suffix.lower() == ".conf":
                raw = normalize_lf_no_bom(raw)
            data_entries.append((f"./usr/local/{APPID}/fonts/{rel}", raw, 0o644))

    # Bundled Python third-party libraries (depends/pylib/)
    for p in sorted(pylib_dir.rglob("*")):
        if p.is_dir():
            continue
        if "__pycache__" in p.parts or p.suffix == ".pyc":
            continue
        rel = p.relative_to(pylib_dir).as_posix()
        raw = p.read_bytes()
        if p.suffix.lower() in TEXT_EXTENSIONS:
            raw = normalize_lf_no_bom(raw)
        data_entries.append((f"./usr/local/{APPID}/depends/pylib/{rel}", raw, 0o644))

    # Bundled static ffmpeg & ffprobe binaries (depends/bin/)
    for p in sorted(depbin_dir.iterdir()):
        if not p.is_file():
            continue
        mode = 0o755 if p.name in ("ffmpeg", "ffprobe") else 0o644
        data_entries.append((f"./usr/local/{APPID}/depends/bin/{p.name}", p.read_bytes(), mode))

    installed_kb = max(1, sum(len(x[1]) for x in data_entries if x[1] is not None) // 1024)
    data_tar_gz = build_tar_gz(data_entries, mtime)

    # 3. Assemble control.tar.gz (control, md5sums, preinst, postinst, prerm, postrm)
    ctrl_text = normalize_lf_no_bom((tos_dir / "DEBIAN" / "control").read_bytes()).decode("utf-8")
    ctrl_lines = []
    inserted_size = False
    for line in ctrl_text.splitlines():
        if line.startswith("Architecture:"):
            ctrl_lines.append(f"Architecture: {dpkg_arch}")
        elif line.startswith("Version:"):
            ctrl_lines.append(f"Version: {version}")
            ctrl_lines.append(f"Installed-Size: {installed_kb}")
            inserted_size = True
        else:
            ctrl_lines.append(line)
    if not inserted_size:
        ctrl_lines.insert(2, f"Installed-Size: {installed_kb}")
    ctrl_bytes = ("\n".join(ctrl_lines).rstrip("\n") + "\n").encode("utf-8")

    md5_lines = []
    for arcname, payload, _mode in data_entries:
        if payload is not None:
            clean_path = arcname.lstrip("./")
            digest = hashlib.md5(payload).hexdigest()
            md5_lines.append(f"{digest}  {clean_path}")
    md5_bytes = ("\n".join(md5_lines) + "\n").encode("utf-8")

    control_entries: list[tuple[str, bytes | None, int]] = [
        (".", None, 0o755),
        ("./control", ctrl_bytes, 0o644),
        ("./md5sums", md5_bytes, 0o644),
    ]
    for script_name in ("preinst", "postinst", "prerm", "postrm"):
        sp = tos_dir / "DEBIAN" / script_name
        if sp.is_file():
            sbytes = normalize_lf_no_bom(sp.read_bytes())
            control_entries.append((f"./{script_name}", sbytes, 0o755))

    control_tar_gz = build_tar_gz(control_entries, mtime)

    # 4. Pack final .deb AR file (<app_id>_<platform>.deb per §4.2.4)
    deb_bytes = pack_ar_archive(
        [
            ("debian-binary", b"2.0\n", 0o100644),
            ("control.tar.gz", control_tar_gz, 0o100644),
            ("data.tar.gz", data_tar_gz, 0o100644),
        ],
        mtime,
    )

    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / f"{APPID}_{platform_name}.deb"
    out_file.write_bytes(deb_bytes)
    return out_file


def parse_ar_members(deb_bytes: bytes) -> dict[str, bytes]:
    if not deb_bytes.startswith(b"!<arch>\n"):
        raise ValueError("Invalid AR magic header (expected !<arch>\\n)")
    pos = 8
    members: dict[str, bytes] = {}
    while pos < len(deb_bytes):
        if pos + 60 > len(deb_bytes):
            raise ValueError("Truncated AR member header")
        hdr = deb_bytes[pos : pos + 60]
        if hdr[58:60] != b"`\n":
            raise ValueError("Invalid AR header end magic")
        name = hdr[0:16].decode("ascii").strip().rstrip("/")
        size = int(hdr[48:58].decode("ascii").strip())
        pos += 60
        members[name] = deb_bytes[pos : pos + size]
        pos += size + (size % 2)
    return members


def validate_tos_deb(deb_path: pathlib.Path, expected_platform: str) -> list[str]:
    """Run TerraMaster Agent-API 10 checks + Chapter 16 Manual Review checklist on a .deb package."""
    errors: list[str] = []
    raw = deb_path.read_bytes()

    if len(raw) > 2 * (1024**3):
        errors.append("[package_download_failed] Package exceeds 2 GiB ceiling")

    try:
        ar = parse_ar_members(raw)
    except Exception as exc:
        return [f"[invalid_package_format] {exc}"]

    if ar.get("debian-binary") != b"2.0\n":
        errors.append("[invalid_package_format] debian-binary must equal '2.0\\n'")
    if "control.tar.gz" not in ar or "data.tar.gz" not in ar:
        return errors + ["[package_unzip_failed] Missing control.tar.gz or data.tar.gz"]

    # Inspect control.tar.gz
    ctrl_files: dict[str, tuple[tarfile.TarInfo, bytes]] = {}
    with tarfile.open(fileobj=io.BytesIO(ar["control.tar.gz"]), mode="r:gz") as tf:
        for m in tf.getmembers():
            key = m.name.lstrip("./")
            payload = tf.extractfile(m).read() if m.isfile() else b""
            ctrl_files[key] = (m, payload)

    if "control" not in ctrl_files:
        errors.append("[DEBIAN/control] Missing control file in control.tar.gz")
    else:
        ctrl_txt = ctrl_files["control"][1].decode("utf-8")
        if "\r" in ctrl_txt:
            errors.append("[DEBIAN/control] Contains CR/CRLF line endings")
        expected_arch = {"x86_64": "amd64", "aarch64": "arm64"}[expected_platform]
        if f"Architecture: {expected_arch}" not in ctrl_txt:
            errors.append(f"[DEBIAN/control] Architecture mismatch (expected {expected_arch})")

    for sname in ("preinst", "postinst", "prerm", "postrm"):
        if sname in ctrl_files:
            ti, sdata = ctrl_files[sname]
            if (ti.mode & 0o777) != 0o755:
                errors.append(f"[DEBIAN/{sname}] Mode must be 0755, got {oct(ti.mode)}")
            if b"\r" in sdata:
                errors.append(f"[DEBIAN/{sname}] Contains CRLF line endings")
            if not sdata.startswith(b"#!/bin/bash\n"):
                errors.append(f"[DEBIAN/{sname}] Must start with #!/bin/bash")
            stxt = sdata.decode("utf-8")
            for forbidden in ("useradd", "adduser", "userdel", "apt install", "apt-get install", "pip install"):
                for line in stxt.splitlines():
                    stripped = line.strip()
                    if not stripped.startswith("#") and re.search(rf"\b{re.escape(forbidden)}\b", stripped):
                        errors.append(f"[DEBIAN/{sname}] Contains prohibited command '{forbidden}'")

    # Inspect data.tar.gz
    data_files: dict[str, tuple[tarfile.TarInfo, bytes]] = {}
    with tarfile.open(fileobj=io.BytesIO(ar["data.tar.gz"]), mode="r:gz") as tf:
        for m in tf.getmembers():
            key = m.name.lstrip("./")
            payload = tf.extractfile(m).read() if m.isfile() else b""
            data_files[key] = (m, payload)
            if m.uid != 0 or m.gid != 0:
                errors.append(f"[data.tar.gz] Non-root owner {m.uid}:{m.gid} on {key}")

    req_cfg = f"usr/local/{APPID}/config.ini"
    req_lang = f"usr/local/{APPID}/{APPID}.lang"
    req_svg = f"usr/local/{APPID}/images/icons/{APPID}.svg"
    req_svc = f"usr/local/{APPID}/init.d/{APPID}.service"
    req_bin = f"usr/local/{APPID}/bin/{APPID}"
    req_webui = f"usr/local/{APPID}/webui.bz2"

    for rpath in (req_cfg, req_lang, req_svg, req_svc, req_bin, req_webui):
        if rpath not in data_files:
            errors.append(f"[missing_required_files] Missing required entry: {rpath}")

    if errors:
        return errors

    # Check config.ini (§6.5.4 + §8.4)
    cfg_bytes = data_files[req_cfg][1]
    if len(cfg_bytes) > 1024 * 1024:
        errors.append("[package_unzip_failed] config.ini > 1 MiB")
    if cfg_bytes.startswith(b"\xef\xbb\xbf") or b"\r" in cfg_bytes:
        errors.append("[invalid_config_ini] config.ini has BOM or CRLF")
    try:
        cfg = json.loads(cfg_bytes.decode("utf-8"))
    except Exception as exc:
        return errors + [f"[invalid_config_ini] Invalid JSON: {exc}"]

    mandatory_cfg_fields = [
        "id", "icon", "publisher", "exec", "version",
        "low_version", "help", "category", "platform",
        "application_type", "user", "system_id", "package",
    ]
    for k in mandatory_cfg_fields:
        if k not in cfg or cfg[k] in (None, ""):
            errors.append(f"[invalid_config_ini] Required field '{k}' missing or empty")

    if cfg.get("id") != APPID:
        errors.append(f"[app_id_mismatch] id={cfg.get('id')} != {APPID}")
    if str(cfg.get("id", "")).startswith("tos"):
        errors.append("[invalid_config_ini] id must not start with reserved 'tos' prefix")
    if cfg.get("platform") != expected_platform:
        errors.append(f"[platform_mismatch] platform={cfg.get('platform')} != {expected_platform}")
    if cfg.get("application_type") != "deb":
        errors.append("[invalid_application_type] application_type must be 'deb'")
    if "type" in cfg and "open_path" in cfg:
        errors.append("[config.ini] 'type' and 'open_path' are mutually exclusive")
    if cfg.get("open_path") is not True or "${ip}" not in str(cfg.get("path", "")):
        errors.append("[config.ini] External open app must set open_path=true and use ${ip} in path")
    if cfg.get("user") == "root":
        errors.append("[One-Vote-Veto] user must not be root")

    # Check <appid>.lang (§6.5.4 + §8.5)
    lang_bytes = data_files[req_lang][1]
    if lang_bytes.startswith(b"\xef\xbb\xbf"):
        errors.append("[invalid_language_files] UTF-8 BOM detected in .lang file")
    if b"\r" in lang_bytes:
        errors.append("[invalid_language_files] CRLF detected in .lang file")
    cp = configparser.ConfigParser(interpolation=None)
    cp.read_string(lang_bytes.decode("utf-8"))
    for tag in REQUIRED_14_LANGS:
        if tag not in cp:
            errors.append(f"[invalid_language_files] Missing mandatory language section [{tag}]")
    for tag in FULL_26_LANGS:
        if tag not in cp:
            errors.append(f"[app.lang] Missing TOS 7.1 26-language baseline section [{tag}]")
        else:
            for field in ("name", "auth", "descript"):
                val = cp[tag].get(field, "").strip().strip('"').strip()
                if not val:
                    errors.append(f"[invalid_language_files] Empty '{field}' in [{tag}]")

    # Check SVG icon (§6.5.4 icon_validation_failed)
    svg_bytes = data_files[req_svg][1]
    if len(svg_bytes) > 50 * 1024:
        errors.append(f"[icon_validation_failed] SVG size {len(svg_bytes)} exceeds 50 KB")
    svg_text = svg_bytes.decode("utf-8")
    if "<!DOCTYPE" in svg_text.upper() or "<!ENTITY" in svg_text.upper():
        errors.append("[icon_validation_failed] DOCTYPE/ENTITY directives are forbidden in SVG")
    root = ET.fromstring(svg_text)
    tag_count = 0
    forbidden_tags = {"script", "foreignobject", "iframe", "object", "embed"}
    for elem in root.iter():
        tag_count += 1
        local_name = elem.tag.split("}")[-1].lower()
        if local_name in forbidden_tags:
            errors.append(f"[icon_validation_failed] Forbidden SVG tag <{local_name}>")
        for attr_k, attr_v in elem.attrib.items():
            clean_k = attr_k.split("}")[-1].lower()
            if clean_k.startswith("on"):
                errors.append(f"[icon_validation_failed] Forbidden event attribute {attr_k}")
            if clean_k == "href" and attr_v.strip().lower().startswith(
                ("javascript:", "vbscript:", "file:", "ftp:", "about:", "blob:")
            ):
                errors.append(f"[icon_validation_failed] Forbidden href scheme in {attr_v}")
    if tag_count > 50:
        errors.append(f"[icon_validation_failed] SVG has {tag_count} start tags (limit is 50)")

    # Check systemd unit (§8.12 + §12.7)
    svc_text = data_files[req_svc][1].decode("utf-8")
    if "\r" in svc_text:
        errors.append("[systemd] Service file contains CRLF")
    for req_directive in (
        f"User={APPID}",
        f"Group={APPID}",
        "NoNewPrivileges=true",
        "ProtectSystem=strict",
        "ProtectHome=true",
        "ReadWritePaths=",
        "WantedBy=multi-user.target",
    ):
        if req_directive not in svc_text:
            errors.append(f"[systemd] Missing required directive: {req_directive}")
    active_svc_lines = [l.strip() for l in svc_text.splitlines() if l.strip() and not l.strip().startswith("#")]
    if any(l.startswith("PrivateTmp=") and l.split("=", 1)[1].strip().lower() in ("true", "yes", "1") for l in active_svc_lines):
        errors.append("[systemd] PrivateTmp=true is strictly forbidden on TOS 7")
    for line in svc_text.splitlines():
        s = line.strip()
        if not s.startswith("#") and (s.startswith("Restart=") or s.startswith("RestartSec=")):
            errors.append("[systemd] Restart=/RestartSec= must not be configured (platform-managed)")

    # Check binary mode, bundled Flask dependency & ELF .so architecture conformance (§16.2)
    bin_ti, bin_data = data_files[req_bin]
    if (bin_ti.mode & 0o777) != 0o755:
        errors.append(f"[bin/{APPID}] Executable mode must be 0755")
    if b"\r" in bin_data:
        errors.append(f"[bin/{APPID}] Launcher script contains CRLF")
    if f"usr/local/{APPID}/depends/pylib/flask/__init__.py" not in data_files:
        errors.append("[depends] Bundled Flask runtime missing under depends/pylib/flask/")
    for media_bin in ("ffmpeg", "ffprobe"):
        mb_key = f"usr/local/{APPID}/depends/bin/{media_bin}"
        if mb_key not in data_files:
            errors.append(f"[depends] Bundled static {media_bin} missing under depends/bin/")
        elif (data_files[mb_key][0].mode & 0o777) != 0o755:
            errors.append(f"[depends] {mb_key} mode must be 0755")

    expected_elf_machine = {"x86_64": 62, "aarch64": 183}[expected_platform]
    for fpath, (_ti, fbytes) in data_files.items():
        if len(fbytes) >= 20 and fbytes[:4] == b"\x7fELF":
            e_machine = int.from_bytes(fbytes[18:20], byteorder="little")
            if e_machine != expected_elf_machine:
                errors.append(
                    f"[platform_mismatch] ELF binary {fpath} has e_machine={e_machine}, expected {expected_elf_machine} for {expected_platform}"
                )

    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description="Build & validate TerraMaster TOS 7 .deb packages for Luna Sync")
    parser.add_argument(
        "--platforms",
        nargs="+",
        default=["x86_64", "aarch64"],
        choices=["x86_64", "aarch64"],
        help="Target TOS platforms to build",
    )
    parser.add_argument("--out-dir", default="dist/tos", help="Output directory for .deb packages")
    args = parser.parse_args()

    tos_dir = pathlib.Path(__file__).resolve().parent
    repo_root = tos_dir.parent.parent
    out_dir = (repo_root / args.out_dir).resolve()

    built_files: list[tuple[str, pathlib.Path]] = []
    ffmpeg_cache = repo_root / "build" / "tos-ffmpeg-cache"
    print("=== [1/2] Building TerraMaster TOS 7 single-package .deb archives ===")
    for plat in args.platforms:
        pylib_dir = repo_root / "build" / f"tos-pylib-{plat}"
        depbin_dir = repo_root / "build" / f"tos-depbin-{plat}"
        print(f"  [deps] Installing Python 3.10 {plat} runtime wheels (Flask + Pillow) ...")
        install_platform_wheels(pylib_dir, plat)
        fetch_static_ffmpeg(ffmpeg_cache, depbin_dir, plat)
        deb_file = build_platform_deb(repo_root, tos_dir, pylib_dir, depbin_dir, out_dir, plat)
        built_files.append((plat, deb_file))
        size_mb = deb_file.stat().st_size / (1024 * 1024)
        print(f"  Built: {deb_file.name} ({size_mb:.2f} MiB)")

    print("=== [2/2] Validating packages against TOS 7 API & Chapter 16 Review Standards ===")
    sha_lines = []
    all_ok = True
    for plat, deb_file in built_files:
        errs = validate_tos_deb(deb_file, plat)
        digest = hashlib.sha256(deb_file.read_bytes()).hexdigest()
        sha_lines.append(f"{digest}  {deb_file.name}")
        if errs:
            all_ok = False
            print(f"  [FAIL] {deb_file.name}:")
            for e in errs:
                print(f"    - {e}")
        else:
            print(f"  [PASS] {deb_file.name} | SHA-256: {digest}")

    sha_file = out_dir / "SHA256SUMS"
    sha_file.write_bytes(("\n".join(sha_lines) + "\n").encode("utf-8"))
    print(f"\nChecksums written to: {sha_file}")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())

# Luna Sync — TerraMaster TOS 7 Native Deb Packaging Guide

This directory contains the native **TerraMaster TOS 7 Single-Package `.deb`** build configuration for **Luna Sync** (`lunasync`), supporting both **`x86_64` (`amd64`)** and **`aarch64` (`arm64`)** TNAS devices.

---

## 1. Architecture & TOS 7 Integration Highlights

- **Non-Root Least-Privilege Execution**: Runs under the platform-managed dedicated system user `lunasync` (`User=lunasync`, `Group=lunasync`) with fine-grained Linux capabilities (`AmbientCapabilities=CAP_NET_ADMIN CAP_NET_RAW`) so wireless interface scanning and `wpa_supplicant` hotspot connection work natively without `root` or Docker `--privileged`.
- **TNAS Shared Folder Integration**: Automatically provisions/links the **`LunaSync`** TNAS shared folder (`share_folders: ["LunaSync"]` / `ter_share_add`) so synced camera photos and videos appear directly in the TOS File Manager and SMB/NFS shares, and are preserved across upgrades and uninstallation.
- **Wired-Only / Host-Occupied Wi-Fi Smart Guidance**: At startup, `bin/lunasync` probes whether a dedicated wireless adapter is physically present and controllable without conflicting with TOS's system `wpa_supplicant`. On wired-only TNAS models, review VMs, or when TOS manages the adapter, the WebUI automatically switches to **`wifi_guidance=tos`** (hiding broken scan forms and displaying clear TerraMaster TOS Control Panel Wi-Fi / LAN connection guidance).
- **Self-Contained Runtime (`Flask` + `Pillow` + Static `ffmpeg` & `ffprobe`)**: Bundles Python 3.10 architecture-matched `Flask` & `Pillow` wheels under `/usr/local/lunasync/depends/pylib/` and standalone static Linux `ffmpeg` + `ffprobe` binaries under `/usr/local/lunasync/depends/bin/` (preferring host hardware-accelerated binaries when available, falling back seamlessly to bundled static binaries).

---

## 2. Building & Self-Testing Packages

### Build both `x86_64` and `aarch64` packages (Linux / macOS / Windows)

```bash
python3 packaging/tos/build_tos_deb.py
```

Outputs in `dist/tos/`:
- `lunasync_x86_64.deb`
- `lunasync_aarch64.deb`
- `SHA256SUMS`

### Validate with TerraMaster's official `TOSAppSelfTestingTool` (Ubuntu 22.04 / TOS 7)

```bash
wget https://github.com/terramaster-tos/tos-app-pkg-tools/releases/download/v1.0.3-beta/TOSAppSelfTestingTool_amd64
chmod +x TOSAppSelfTestingTool_amd64
./TOSAppSelfTestingTool_amd64 -c dist/tos/lunasync_x86_64.deb
./TOSAppSelfTestingTool_amd64 -c dist/tos/lunasync_aarch64.deb
```

---

## 3. Permission Declaration (TOS 7 §10.8)

| Permission | Justification |
|---|---|
| Network: Port `8765` (TCP) | External-open WebUI access (`http://${ip}:8765`) with built-in independent password authentication |
| Linux Capabilities: `CAP_NET_ADMIN`, `CAP_NET_RAW` | Required to manage optional wireless network adapter (`iw` scan & `wpa_supplicant` connection to camera Wi-Fi hotspot) without running as `root` |
| File System: `/usr/local/lunasync/data`, `/usr/local/lunasync/logs` | Application-owned runtime configuration, encrypted credentials, thumbnail caches, private temp directory, and service logs |
| User: `lunasync` (system user) | Dedicated non-root service execution account provisioned by TOS |
| Shared Folder: `LunaSync` (read-write) | Dedicated TNAS shared folder storing user camera photos and videos (`ter_share_add` / `share_folders`); retained across upgrades and uninstall |

---

## 4. Application-Declared Runtime File Manifest (TOS 7 §12.9.6)

 Luna Sync never writes directly to shared system `/tmp`, `/etc`, or static install paths. Every file created at runtime resides under `/usr/local/lunasync/data/`, `/usr/local/lunasync/logs/`, or the `LunaSync` shared media folder:

| Path (relative to `/usr/local/lunasync/data/` unless noted) | Purpose | Format | Created When | Growth Bound / Rotation | Lifecycle |
|---|---|---|---|---|---|
| `config.json` | Resolved runtime settings (`0600`) | JSON | On first service start if missing | < 16 KB | Persistent — survives restart and upgrade |
| `share_path.txt` | Resolved TNAS `LunaSync` shared folder path | Plain text | During `postinst` when shared folder is detected | < 1 KB | Persistent — survives restart and upgrade |
| `state/wifi.key` | Per-install 256-bit credential encryption key (`0600`) | Hex text | On first credential encryption | 64 B | Persistent — survives restart and upgrade |
| `state/camera_auth.json` | Encrypted camera handshake payload (`0600`) | JSON | On first start | < 4 KB | Persistent — survives restart and upgrade |
| `state/wifi.json`, `state/settings.json` | Saved Wi-Fi profile, UI password hash & user preferences | JSON | On user setup / settings save | < 64 KB | Persistent — survives restart and upgrade |
| `state/picks.json`, `state/tags.json`, `state/projects.json`, `state/shares.json`, `state/scores.json` | Media picks, tags, quick-edit project metadata, and share records | JSON | On user media organization | < 10 MB | Persistent — survives restart and upgrade |
| `state/thumbs/`, `state/encoded/`, `state/preview_sources/`, `state/liv/` | Generated media thumbnails and preview transcodes | JPEG / MP4 | On demand when browsing media | Bounded by user media library; clearable via WebUI `/api/cache/clear` | Regenerable cache — safe to clear |
| `run/wpa_supplicant/<iface>` | Private `wpa_supplicant` control socket (`0700`) | Unix socket | When wireless adapter is active | N/A | Recreated on service start |
| `tmp/wpa_supplicant-<iface>.conf`, `tmp/*.part` | Private temporary `wpa_supplicant` config and in-flight transfer buffers (`TMPDIR`) | Text / Binary | On Wi-Fi start or active job | Cleaned automatically on completion and swept at every service startup | Temporary — cleaned automatically |
| `/Volume<N>/LunaSync/` (or `downloads/` fallback) | Synced camera photos, videos, and 7-day `.trash/` recycle bin | JPEG / DNG / MP4 | On camera sync / download | Bounded by NAS storage volume; `.trash/` auto-purged after 7 days | User business data — **never deleted** on upgrade or uninstall |
| `systemd journal` (`lunasync.service`) | Standard output/error service logs | Journald | On service start | Managed by platform `journald` rotation | Platform-managed |

# OpenSonar (`v0.2.1`)

Open-source Linux clone of **SteelSeries GG Sonar**, built from static reverse engineering with [`morluto/rea`](https://github.com/morluto/rea). Brings Sonar's spatial audio mixer, 10-band parametric EQ, 7.1 surround, Smart Volume, ChatMix dial, 418+ presets, per-channel physical audio routing, and ClearCast-style mic DSP natively to Linux.

## Highlights
- **SteelSeries GG Sonar-Style Desktop UI (PyQt6 + Tkinter Fallback)**: Dark-charcoal GG navigation rail, top horizontal Sonar tab bar (`MIXER`, `GAME`, `CHAT`, `MEDIA`, `AUX`, `MIC`, `BACKUP`), custom vector icons, rotary tone dials (`Output Gain`, `Bass`, `Voice Clarity`, `Treble`), glowing gradient EQ curve, real-time 25 Hz audio-synced LED peak meters & slider animations (`libpulse` `PA_STREAM_PEAK_DETECT`), and `--ui tk` fallback.
- **Individual Per-Channel Physical Routing & Backup Device Switch**: Select independent hardware output/input devices per virtual channel (`Game`, `Chat`, `Media`, `Aux`, `Mic`), manage priority queues and excluded devices (e.g., HDMI monitors), create **`OpenSonar_Game`**, **`OpenSonar_Chat`**, **`OpenSonar_Media`**, **`OpenSonar_Aux`**, and **`OpenSonar_Mic`** via `pactl` or native PipeWire (`pw-cli` / `pw-link`), and export PipeWire `filter-chain` DSP configs.
- **Drag & Drop App Routing Board**: Drag active apps (`Discord`, `Spotify`, browsers, games) between `Default Output`, `Game`, `Chat`, `Media`, and `Aux` lanes with responsive async per-app volume & mute controls.
- **Classic & Streamer Modes + ChatMix**: 6-strip Classic mixer (`Master`, `Game`, `Chat`, `Media`, `Aux`, `Mic`), Dual-Bus Streamer mixer (`Personal Mix` + `Stream Mix`), and logarithmic ChatMix balance (`-1.0` to `+1.0`).
- **10-Band Parametric EQ, 7.1 Spatial Audio & Mic Studio**: All 10 RBJ Audio EQ Cookbook filter types on an interactive log-frequency canvas, 7.1 azimuth radar with Headphones/Speakers toggle, ClearCast spectral noise suppression, de-clicker, noise gate, compressor/stabilizer, AEC, and 6s A/B mic recorder.
- **Boot Autostart & Background Mode**: Automatically starts on boot/login via `open-sonar.service` (`systemd --user`) and `/etc/xdg/autostart/open-sonar.desktop`, keeps running in background when clicking window Close (`[X]`), and raises the existing window on relaunch via single-instance Unix socket IPC.

---

## Cara Install (Installation)

### 1. Clean Install Paket `.deb` (Debian / Ubuntu / Pop!_OS / Linux Mint / LordOS)

Jika sebelumnya pernah terpasang versi lama, hapus bersih terlebih dahulu lalu install paket terbaru `v0.2.1`:

```bash
# 1. (Opsional) Hapus bersih instalasi lama jika ada
sudo apt-get purge -y open-sonar

# 2. Install versi terbaru (otomatis memasang dependensi & mengaktifkan background service)
sudo apt-get update
sudo apt-get install -y ./dist/open-sonar_0.2.1_all.deb
```

Paket `open-sonar_0.2.1_all.deb` otomatis menarik dependensi (`python3`, `python3-pyqt6`, `python3-numpy`, `pulseaudio-utils | pipewire-bin`) serta mengaktifkan autostart dan langsung menjalankan `open-sonar.service` untuk sesi user aktif.

### 2. Cara Menjalankan via CLI / Desktop
- **Buka UI (atau tampilkan ulang jendela dari background)**:
  ```bash
  open-sonar
  ```
- **Jalankan tersembunyi di background**:
  ```bash
  open-sonar --background
  ```
- **Hentikan sepenuhnya proses background** *(atau klik tombol power di kiri-bawah sidebar)*:
  ```bash
  open-sonar --quit
  ```
- **Fallback UI Tkinter / Mode Headless DSP / Cek Versi & Mode Sandbox**:
  ```bash
  open-sonar --version
  open-sonar --ui tk
  open-sonar --headless
  open-sonar --no-bridge --no-ipc
  ```

### 3. Jalankan Langsung dari Source / Build Ulang `.deb`
```bash
python3 run_opensonar.py
python3 packaging/build_linux_deb.py
```

---

## Apa Saja yang Perlu Dicek Setelah Install (Checklist & Troubleshooting)

1. **Dependensi Audio Server (`PipeWire` & `pactl`)**
   Pastikan `pipewire`, `pipewire-pulse`, `wireplumber`, dan `pulseaudio-utils` berjalan:
   ```bash
   pactl info
   which pactl pw-cli pw-link pw-dump wpctl
   ```
   - Jika `pactl load-module module-null-sink` ditolak (`Failure: Access denied` karena konfigurasi `pulse.allow-module-loading = false`), pastikan `pw-cli` dan `pw-link` (`pipewire-bin`) terpasang karena OpenSonar otomatis memakai mode native PipeWire (`pw-cli create-node adapter ... object.linger=true` + `pw-link`).

2. **5 Virtual Device OpenSonar Terdeteksi**
   Cek virtual sink & virtual microphone sudah terbuat dan aktif:
   ```bash
   pactl list short sinks | grep OpenSonar
   pactl list short sources | grep OpenSonar
   ```
   Harus muncul: `OpenSonar_Game`, `OpenSonar_Chat`, `OpenSonar_Media`, `OpenSonar_Aux`, dan `OpenSonar_Mic` (indikator `Sinks 5/5` hijau di pojok kanan atas UI).

3. **Routing Per-Channel & Animasi Real-Time**
   - Buka tab **MIXER** atau **BACKUP** dan pastikan tiap channel (`Master`, `Game`, `Chat`, `Media`, `Aux`, `Mic`) sudah diarahkan ke perangkat fisik yang diinginkan.
   - Putar audio dari browser/game/pemutar musik lalu pastikan aplikasi muncul di papan **APP ROUTING** dan slider + bar LED VU bergerak mengikuti ritme audio (`libpulse.so.0` `PA_STREAM_PEAK_DETECT`), lalu diam kembali ketika audio dijeda/berhenti.

4. **Autostart Boot & Background Service**
   Pastikan service user aktif dan berjalan di background:
   ```bash
   systemctl --user is-enabled open-sonar.service
   systemctl --user status open-sonar.service
   ls -la "$XDG_RUNTIME_DIR"/open-sonar*.sock
   ```
   - Menutup jendela dengan `[X]` hanya menyembunyikan jendela (`Active: active (running)` tetap menyala) dan mengklik ikon **OpenSonar** lagi di App Drawer/Dock harus memunculkan kembali jendela yang sama.

5. **Ikon Aplikasi & Nama Proses di Dock/Wayland**
   - Cek nama proses bukan `python3` melainkan `open-sonar`:
     ```bash
     ps -eo comm,args | grep '[o]pen-sonar'
     ```
   - Cek file desktop dan ikon terpasang:
     ```bash
     ls -la /usr/share/applications/open-sonar.desktop /etc/xdg/autostart/open-sonar.desktop
     ls -la /usr/share/icons/hicolor/*/apps/open-sonar* /usr/share/pixmaps/open-sonar*
     ```
   - Jika Dock atau App Drawer sesi lama masih menampilkan ikon cache sebelum pembaruan, tutup dan buka ulang aplikasi atau muat ulang sesi desktop.

6. **Menjalankan Suite Unit Test**
   ```bash
   pytest -v
   python3 -m unittest discover -s tests -v
   ```

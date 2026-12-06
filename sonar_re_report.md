# Reverse Engineering SteelSeries GG (Sonar) via `morluto/rea`

## 1. Ringkasan Eksekutif & Cakupan Analisis
Analisis statis dilakukan terhadap instalasi SteelSeries GG di `C:/Program Files/SteelSeries/GG` (khususnya modul Sonar v`1.108.0.0` pada `C:/Program Files/SteelSeries/GG/apps/sonar`) dan database konfigurasi lokal (`C:/ProgramData/SteelSeries/GG/apps/sonar/db/database.db`) menggunakan **REA (`rea-agents@7.0.0`)** dari `morluto/rea` pada Node.js `v26.14.0`.

> [!NOTE]
> Komponen asli SteelSeries Sonar di Windows menggunakan **Windows Kernel Virtual Audio Driver** (`SteelSeries-Sonar-VAD.sys`), **Windows COM Audio Processing Object** (`Sonar.APO.dll`, `Sonar.APOAPI.dll`), serta model DNN berbasis ONNX/DirectML (`DnnProcessor.dll`, `onnxruntime.dll`, `DirectML.dll`). Driver kernel `.sys` dan COM APO Windows tersebut bersifat OS-spesifik dan tidak dapat dijalankan secara native di Linux. Oleh karena itu, arsitektur standalone lintas-platform (**OpenSonar**) dibangun secara *clean-room* berdasarkan spesifikasi penuh hasil reverse engineering REA agar berjalan native di **Windows (`.exe`)** maupun **Linux (`.deb`)** tanpa dependensi SteelSeries GG.

---

## 2. Temuan Arsitektur dari `morluto/rea`

### A. Inventaris Komponen (`rea inspect-desktop-application`)
- **Runtime Backend**: `.NET 8.0` (`SteelSeriesSonar.exe` / `SteelSeriesSonar.dll`, ASP.NET Core + Kestrel + WebSocket + Swagger/Swashbuckle).
- **Assembly Inti**:
  - `SteelSeriesSonar.dll`: Bootstrap service, mutex `Global\SteelSeriesSoundStage`, integrasi lokal HTTP/WebSocket, pembacaan `Sonar.json` (`expectedVersion: "1.108.0"`).
  - `SoundStage.Api.dll`: 23+ REST & WebSocket controller untuk kontrol mixer, EQ, routing, fallback, mode, preset, dan audio samples.
  - `SoundStage.Models.dll`: Definisi seluruh model data, enum saluran virtual, skema DSP v1–v6, event WebSocket, dan parameter filter.
  - `SoundStage.Services.dll`: Validasi range DSP, kurva ChatMix, manajemen session/fallback, dan sinkronisasi database.
  - `SoundStage.Interop.Services.dll`: Batas P/Invoke ke Windows COM/Audio (`combase.dll`, `ole32.dll`, `Powrprof.dll`, `Sonar.APOAPI.dll`).
  - `driver/apoDriverPackage/`: `Sonar.APO.dll`, `Sonar.APOAPI.dll`, `DnnProcessor.dll` (`CreateStreamProcessor`), `onnxruntime.dll`, `DirectML.dll`.
  - `driver/vad/`: `SteelSeries-Sonar-VAD.sys` + `.inf`/`.cat`.
- **Frontend**: Bundel Electron di `C:/Program Files/SteelSeries/GG/resources/app.asar` (2.429 node / 2.752 entry diinventarisasi via `rea inspect-artifact`).

### B. Saluran Virtual & Mode Mixer (`SoundStage.Models.dll`)
| Enum `VirtualAudioDevice` / `DeviceRole` | Nilai | Fungsi |
| --- | --- | --- |
| `Game` | `1` / `2` | Audio utama game + 7.1 Virtual Surround |
| `ChatRender` | `2` / `1` | Output suara chat/VoIP (Discord, Teams, dll.) |
| `ChatCapture` | `3` / `3` | Input mikrofon dengan DSP vokal & AI noise canceling |
| `Media` | `4` / `5` | Musik, browser, video |
| `Aux` | `5` / `6` | Saluran tambahan |
| `Stream` (`StreamRedirectionId`) | `Streaming=0`, `Monitoring=1`, `Mic=2` | Mode Streamer (bus Personal Monitoring vs Stream Output terpisah) |

- **Mode (`ModeId`)**: `Classic (0)` dan `Stream (1)`.
- **ChatMix (`ChatMixService`)**: Rentang balance `[-1.0, +1.0]` menggunakan kurva atenuasi logaritmik (`ToScaled` / `ToLinear`) antara channel `Game` dan `Chat`.

### C. Pipeline DSP Playback (`BaseGameApoConfig` — Game, ChatRender, Media, Aux)
Diekstrak via `rea inspect-managed-members` dan `rea inspect-sqlite-database` pada `configs`:
1. **`parametricEQ`**: `enabled` + **10 Biquad Filters** (`filter1`..`filter10`):
   - Parameter per filter: `enabled` (`bool`), `frequency` (`20.0`–`20000.0` Hz), `gain` (`-12.0`–`+12.0` dB), `qFactor` (`0.5`–`10.0`), `type` (`FilterType`):
     - `byPass (0)`, `lowPass (1)`, `highPass (2)`, `bandPassPeakQ (3)`, `bandPassPeak0dB (4)`, `notchFilter (5)`, `allPass (6)`, `peakingEQ (7)`, `lowShelving (8)`, `highShelving (9)`.
2. **`generalGain`**: Gain umum (`dB`).
3. **`bassBoostState` / `trebleBoostState` / `voiceClarityState`**: Masing-masing berupa `StateWithFloatValue` (`enabled`, `value`).
4. **`smartVolume`**: `enabled`, `volumeLevel`, `loudness` (`Extreme = -9`, `Balanced = -18`, `Soft = -27` dari CIL anchors `LoudnessTypeToLoudnessLevel`).
5. **`virtualSurroundState` + `virtualSurroundChannels` + `reverbGainDB` + `formFactor`**:
   - 8 kanal surround (`frontLeft` `+30°`, `frontRight` `-30°`, `center` `0°`, `subWoofer` `0°`, `sideLeft` `+90°`, `sideRight` `-90°`, `rearLeft` `+150°`, `rearRight` `-150°`) dengan `position` & `gain`.
   - `reverbGainDB`: kedalaman ruang (teramati `-8.5` s.d. `-6.0` dB pada preset bawaan).
   - `formFactor`: `headphones (0)` atau `speakers (1)`.

### D. Pipeline DSP Mikrofon (`BaseCaptureConfig` — ChatCapture)
1. **`noiseCancelingState`** (`enabled`, `value` mix factor `0.0`–`1.0`): Peredam bising neural/spektral (ClearCast).
2. **`noiseReductionState`** (`enabled`, `value`): Reduksi noise latar statis.
3. **`impactNoiseReductionState`** (`enabled`, `value`): Supresi transien ketukan keyboard/klik mouse.
4. **`noiseGateState`** (`enabled`, `value` dB, mis. `-60.0` dB) + **`automaticNoiseGateState`**.
5. **`volumeStabilizerState`** (`enabled`, `value`): Auto-gain/kompresor untuk kestabilan suara.
6. **`acousticEchoCancelingState`** (`bool`): Pembatalan gema akustik.
7. **`parametricEQ`**: 10-band EQ khusus mikrofon.

### E. Fitur Manajemen Sistem (`SoundStage.Api.dll` & `database.db`)
- **Database SQLite**: Tabel `configs`, `selected_config`, `key_value`, `application_metadata`, `goose_db_version`.
- **Fallback Devices**: Daftar prioritas perangkat output/input per role, pengecualian perangkat (`*_FALLBACK_EXCLUDED_DEVICES`), serta opsi *Fallback on Reboot* dan *Link All*.
- **Presets & Export/Import**: Simpan, duplikasi, favorit, ekspor/impor konfigurasi JSON per channel.
- **Audio Samples**: Klip uji untuk Game, Chat, Chat Noisy, Music, Movie, Virtual Surround, dan rekam-putar mikrofon.

---

## 3. Arsitektur Standalone Linux Native (**OpenSonar v2.0.0**)

| Lapisan | Implementasi Linux (`.deb`) |
| --- | --- |
| **Core Runtime & State** | Pure Native in-process Python 3.10+ + SQLite state (**0 Electron, 0 Browser, 0 HTTP/WebSocket server**, tanpa ketergantungan SteelSeries/Windows) |
| **Real-Time DSP Engine** | NumPy (+ SciPy / pure-NumPy DF2T fallback): 10 RBJ biquad filters, STFT spectral noise suppression, envelope follower compressor/gate, binaural ITD/ILD 7.1 spatializer + Schroeder reverb via PortAudio (`sounddevice`) |
| **OS Audio Routing & Virtual Devices** | Native `pactl` / PipeWire (`pw-cli`): membuat virtual sink (`OpenSonar_Game`, `OpenSonar_Chat`, `OpenSonar_Media`, `OpenSonar_Aux`) & virtual mic (`OpenSonar_Mic`), memindahkan stream aplikasi Drag & Drop (`move-sink-input`), serta ekspor `pipewire` filter-chain |
| **Desktop UI** | Pure Native Tkinter sidebar dark-mode UI (`opensonar/ui_tk`: navigasi sidebar, Quick Presets & Quick Tone, custom Canvas EQ 10-band, radar 7.1, fader vertikal, Drag & Drop App Routing Board, modal 418 preset, A/B mic studio) |
| **Distribusi** | Paket Debian standar `open-sonar_2.0.0_all.deb` (terverifikasi `rea inspect-deb-package`, dependensi `python3-tk`) |

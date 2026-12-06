# OpenSonar

Pure native Linux audio mixer, 10-band parametric EQ, 7.1 virtual surround spatializer, Smart Volume, ChatMix dial, and ClearCast-style microphone DSP engine (**0 Electron, 0 Browser/WebView, 0 local HTTP/WebSocket server**, and completely independent of SteelSeries GG).

Built from static DSP specifications analyzed with [`morluto/rea`](https://github.com/morluto/rea).

## Highlights
- **Clean Sidebar Desktop UI (Pure Native Tkinter)**: Minimalist sidebar navigation (`Mixer & Apps`, `Gaming`, `Chat`, `Media`, `Aux`, `Microphone`, `Settings`), quick preset chips, simple Tone + Smart Volume controls, and smooth page scrolling (`Ctrl+Scroll` tunes faders/Q-factor without hijacking page scroll).
- **Native Linux Virtual Audio Devices (`pactl` / PipeWire)**: One-click creation of **`OpenSonar_Game`**, **`OpenSonar_Chat`**, **`OpenSonar_Media`**, **`OpenSonar_Aux`**, and **`OpenSonar_Mic`**, plus PipeWire `filter-chain` config export.
- **Drag & Drop App Routing Board**: Drag running apps (`Discord`, `Spotify`, browsers, games) between `Default Output`, `Game`, `Chat`, `Media`, and `Aux` lanes (moves streams via `pactl move-sink-input`), with per-app volume & mute.
- **Classic & Streamer Modes + ChatMix**: 6-strip Classic mixer (`Master`, `Game`, `Chat`, `Media`, `Aux`, `Mic`), Dual-Bus Streamer mixer (`My Headphones Mix` + `Stream Output Mix`), and logarithmic ChatMix balance (`-1.0` to `+1.0`).
- **10-Band Parametric EQ**: All 10 RBJ Audio EQ Cookbook filter types (`peakingEQ`, `lowShelving`, `highShelving`, `lowPass`, `highPass`, `bandPassPeakQ`, `bandPassPeak0dB`, `notchFilter`, `allPass`, `byPass`) on an interactive log-frequency canvas.
- **7.1 Spatial Audio & Mic Studio**: Non-overlapping 7.1 azimuth radar (`FL/FR/C/LFE/SL/SR/RL/RR`), Headphones/Speakers toggle, Schroeder reverb, spectral mic noise cancellation, impact de-clicker, noise gate, stabilizer, AEC, and 6s A/B mic recorder.
- **418 Bundled Presets**: 413 factory game/chat/media/aux/mic profiles + 5 flat defaults, searchable modal browser, custom preset CRUD, and JSON import/export.

## Installation (Debian / Ubuntu / Pop!_OS / Linux Mint)

Download or build `dist/open-sonar_2.0.0_all.deb` and install:
```bash
sudo apt install ./dist/open-sonar_2.0.0_all.deb
open-sonar
```

Or run directly from source:
```bash
python3 run_opensonar.py
```

## Build `.deb` & Run Tests
```bash
python3 packaging/build_linux_deb.py
python3 -m unittest discover -s tests -v
```

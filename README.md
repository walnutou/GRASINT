# GRASINT

<p align="center">
  <a href="https://github.com/walnutou/GRASINT/releases/download/v1.0.4/GRASINT-promo-en.mp4">
    <img src="linux/docs/promo-preview-en.gif" alt="GRASINT — 28-second promo" width="800">
  </a>
</p>

<p align="center">▶ <a href="https://github.com/walnutou/GRASINT/releases/download/v1.0.4/GRASINT-promo-en.mp4">Watch the 28-second promo</a></p>

[Русская версия](README.ru.md) · **English**

**GRASINT** is a desktop app that helps determine **where a photo was taken**. It collects independent clues and cross-checks them: EXIF/GPS, GeoCLIP and other local models, OpenStreetMap, SunCalc and shadows, signs (OCR), weather, terrain, roads, and plants. The result is several candidate locations with arguments for and against.

![GRASINT main window](linux/docs/screenshots/auto.png)

The interface is available in English (default) and Russian: **Settings → Language**.

## Repository layout

```
linux/     Linux build: application sources, install.py, install.sh,
           installer.py, build_linux_installer.sh
windows/   Windows build: the same sources with Windows fixes,
           installer.py (Python) and install.exe (binary)
README.md  This file
README.ru.md  Русская версия
```

## Download and install

Ready-to-use builds are attached to the [latest release](https://github.com/walnutou/GRASINT/releases/latest).

### Windows 10/11 (x64)

**`GRASINT-Setup.exe`** (~19 MiB) — tiny bootstrapper. It does not carry the app: the needed parts (portable Python, PyTorch CPU, libraries, application, 3D map) are downloaded from the repository (parts/windows, master branch), each verified by SHA-256, and unpacked into a normal file tree (`runtime\`, `libs\`, `torch\`, `app\`, `assets\`, `models\`). No system Python required.

1. Run `GRASINT-Setup.exe` (SmartScreen: **More info -> Run anyway**, the file is not code-signed).
2. Choose the folder, tick **3D map** and **model weights (~7 GB)** if you want them now.
3. The installer downloads ~0.5 GB of parts (plus 7 GB for models if ticked), verifies every part, unpacks them, creates shortcuts and an uninstaller.

Model weights can also be downloaded later inside the app: **Settings -> Download for work**.

Requirements: Windows 10/11 x64, 8 GB RAM (16 GB recommended), ~2 GB disk for the app plus ~10 GB with models.

Uninstall: **Settings -> Apps -> Installed apps -> GRASINT -> Uninstall**.

### Linux

#### Arch Linux and other x86_64 distributions (prebuilt)

**`GRASINT-Setup`** (~17 MB) is the installer. The payload lives in the repository
(`parts/linux`, master branch) and is served from raw.githubusercontent.com: portable
Python, torch and the libraries (~480 MB), the app (~29 MB) and the optional 3D map
(~92 MB), in 64 MB parts, each checked with SHA-256. The release only carries the
small installers and the promo. **No system Python is required** — the app runs on
the bundled runtime.

```sh
sudo pacman -S --needed exiftool ffmpeg  # optional: metadata and video helpers
chmod +x GRASINT-Setup
./GRASINT-Setup                    # opens the install page in the browser
```

Silent install (no browser, logs to the terminal):

```sh
./GRASINT-Setup --silent --dir ~/GRASINT
```

The installer downloads the parts from `parts/linux`, unpacks portable Python, torch, the libraries and the app into `~/GRASINT` (`runtime/`, `libs/`, `app/`, `assets/`), adds the `grasint.desktop` menu entry, downloads the 3D map if you tick it, and optionally the model weights. After that, start GRASINT from the menu or with `~/GRASINT/launcher`.

`GRASINT.sh` is the same installer packaged as a self-extracting shell script (any distribution):

```sh
chmod +x GRASINT.sh
./GRASINT.sh
```

#### From sources

```sh
git clone https://github.com/walnutou/GRASINT.git
cd GRASINT/linux
python3 install.py
python3 run.py
```

Requires Python 3.10-3.14 with tkinter.

## What gets installed

- a copy of the application;
- a Python virtual environment (`.venv`) with PyTorch (CPU build) and the libraries;
- model weights on first launch (~7 GB, downloaded once);
- a menu shortcut / launcher.

Settings and API keys are stored separately in `~/.config/GRASINT/`
(Windows: `%APPDATA%\GRASINT`, macOS: `~/Library/Application Support/GRASINT`), so updates do not overwrite them.

## First run

- The main window is **Auto**: drop a photo, optionally set the country/city or time zone, and press **Find**.
- **What's in the photo** matches building height, material, roof type and nearby objects against OpenStreetMap.
- **Point**, **Sun & Shadow**, **Terrain**, **Weather** and **Road** refine the hypothesis; **Report** exports HTML/KML/CSV.
- Everything runs locally. Network requests are made only to the services you enable, with your own keys.

## API keys (optional)

| Service | Used for | Key |
| --- | --- | --- |
| Mapillary | street-level panoramas | free token |
| OpenWeather / Windy | weather | free key |
| OpenSky | aircraft tracks | account or CSV |
| PlantNet | plant identification | free key |
| AISStream | nearby vessels | free key |
| OCR.space | text recognition fallback | free key |

Keys are entered in **Settings → API keys** and stored locally only. Without keys the corresponding checks are skipped.

## Privacy

- Photos and EXIF are processed on your computer.
- If PlantNet is enabled, only the plant crop is sent — re-encoded without EXIF/GPS. OCR.space receives a re-encoded JPEG without metadata.
- No accounts, no hidden telemetry, no data sent to the developer.
- On startup the app checks GitHub Releases (~1.2 s after launch, then every 5 minutes). You can disable it: **Settings → Update → “Check for updates automatically”**.
- During analysis the app may contact OSM/Overpass, Nominatim, Open-Meteo, Mapillary and other services — only for enabled checks. For fully offline work, disable network checks and use pre-downloaded models.
- History, logs and cache stay in the app folder and can be cleared in Settings.

## Windows fixes in `windows/`

- the main window is shown with `customtkinter` 6.x (CTk 6 keeps it hidden if `withdraw()` is called before the first map);
- mouse wheel scrolls ~80 px per notch, scrollbar drag is coalesced to ~60 fps;
- `install.py` does not crash on a cp1251/cp866 console;
- `requirements.txt` pins `customtkinter==6.0.0` (the UI uses a private CTk method missing in 5.2.x);
- `core/updates.py` selects `*-windows.zip` on Windows and `*-linux.zip` on Linux;
- shortcuts use a real `.ico` icon.

## Updates and signing

Updates are published in GitHub Releases. The app checks the latest release, verifies SHA-256 and, for the official repository, an Ed25519 signature (`tools/sign_release.py`), then installs with a backup for rollback.

Official archives must be signed; otherwise the updater rejects them. The signing key is kept outside the repository (`~/.config/GRASINT/release_ed25519.pem`).

## Structure (inside `linux/` and `windows/`)

```
app.py            main window and navigation
run.py            launcher
install.py        dependency installer
installer.py      cross-platform / Windows installer
core/             analysis: EXIF, geolocation, maps, sun, OCR, reports
ui/               interface pages
models/           bundled model heads
tools/            helper scripts
assets/           icons and visual assets
docs/             screenshots and documentation
```

## License

AGPL-3.0 — see [linux/LICENSE](linux/LICENSE). Third-party libraries, models and services keep their own licenses — see `THIRD_PARTY_LICENSES.md`.

## Disclaimer

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND. GRASINT produces probabilistic hypotheses, not guaranteed results. Do not use it as the sole basis for legal, safety or financial decisions.

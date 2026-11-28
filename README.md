# GRASINT

[Русская версия](README.ru.md) · **English**

**GRASINT** is a desktop **photo geolocation** and **image OSINT** tool that
helps estimate **where and when a photo was taken**. It collects independent
clues from the image and cross-checks them:
EXIF, GPS, map data, the sun and shadows, signs, weather, terrain, roads and
plants. You get a set of hypotheses with the evidence for and against each one —
not a magic "find the place" button.

![GRASINT main window](docs/screenshots/auto.png)

> The interface is available in English (default) and Russian. Switch it in
> **Settings → Language**; restart the app to apply.

## Who it is for

- journalists, researchers and OSINT analysts verifying photo locations;
- travellers and photographers checking where a picture could have been taken;
- geolocation enthusiasts who want to see the reasoning, not just an answer;
- anyone who prefers local processing and their own API keys.

**It is not** a people-search tool, a face-recognition system, a surveillance
product, or a replacement for Google Lens. It does not track devices, read
messages, or upload your photos anywhere.

## Screenshots

| Main window | Photo signs | Settings |
|---|---|---|
| ![Auto](docs/screenshots/auto.png) | ![What's in the photo](docs/screenshots/photo-signs.png) | ![Language](docs/screenshots/settings-language.png) |

## What to download

For a normal installation you need **one file**:

- **`installer.py`** — from the [Releases](../../releases/latest) page.

Do not download the source zip manually unless you want a manual install.
The installer downloads the release archive itself and verifies its SHA-256.

## What gets installed

The installer creates, in the folder you choose:

- a copy of the application;
- a Python virtual environment (`.venv`) with PyTorch (CPU build) and libraries;
- model weights on first launch (~7 GB, downloaded once);
- a menu shortcut / launcher.

Settings and API keys are stored separately, in `~/.config/GRASINT/`
(Windows: `%APPDATA%\GRASINT`, macOS: `~/Library/Application Support/GRASINT`),
so updates do not overwrite them.

## Quick start

1. Install **Python 3.10–3.14** if it is not already installed.
2. Download `installer.py` and run it:

   ```bash
   python3 installer.py
   ```

   Windows: `py installer.py`, macOS: `python3 installer.py`.

3. In the wizard choose the install folder, then wait while dependencies and
   model weights are downloaded. API keys are optional — press Enter / leave
   the field empty to skip a key.
4. Launch GRASINT from the menu or with the launcher in the install folder.
5. Drop a photo onto the main window and press **Find**. Start with a photo
   that has visible buildings, signs or a horizon.

### Headless install

```bash
python3 installer.py --silent --repo walnutou/GRASINT --dir ~/GRASINT
```

### Manual install from source

```bash
git clone https://github.com/walnutou/GRASINT.git
cd GRASINT
python3 install.py
python3 run.py
```

`install.py` creates `.venv` and installs PyTorch (CPU) plus the other
libraries. Weights can then be downloaded from the app:
**Settings → Download for work**.

## Requirements

- Python 3.10–3.14;
- Linux (X11/Wayland), Windows 10/11 or macOS;
- 8 GB RAM (16 GB recommended), ~10 GB disk space with models;
- internet for installation and model downloads;
- a GPU is optional — the app works on CPU, just slower.

## First run

- The main window is **Auto**: drop a photo, optionally set the country/city or
  time zone, and press **Find**.
- **What's in the photo** helps when there is no GPS: building height, material,
  roof type and nearby objects are matched against OpenStreetMap.
- **Point**, **Sun & Shadow**, **Terrain**, **Weather** and **Road** refine the
  hypothesis; **Report** exports HTML/KML/CSV.
- Everything runs locally. Network requests are made only to the services you
  enable, with your own keys.

## API keys (optional)

Keys are entered in **Settings → API keys** and stored locally only:

| Service | Used for | Key |
|---|---|---|
| Mapillary | street-level panoramas | free token |
| OpenWeather / Windy | weather | free key |
| OpenSky | aircraft tracks | account or CSV |
| PlantNet | plant identification | free key |
| AISStream | nearby vessels | free key |
| OCR.space | text recognition fallback | free key |

Without keys the corresponding checks are skipped; the rest of the app works.

## Privacy

- Photos and EXIF are processed on your computer.
- If you enable PlantNet, only the plant crop is sent — re-encoded without
  EXIF/GPS. OCR.space receives a re-encoded JPEG without metadata.
- There are no accounts, no telemetry, no device identifiers, and no data sent
  to the developer.
- History, logs and cache stay in the app folder and can be cleared in Settings.
- Outgoing requests go only to the map/weather/search services you enable.
- API keys never leave your machine except to the service they belong to.

The full text is in the app: **Settings → Data and privacy → Privacy Policy**.

### Search by photo (manual only)

Automatic requests to Google Lens/Google Images, Yandex and DuckDuckGo are
**not implemented**: they violate those services' terms of use. Open Lens
yourself, save the result page (Ctrl+S) and load the `.html` into the app, or
paste image URLs line by line. Wikipedia lookups remain automatic (public API).

## Updates

Updates are published in **GitHub Releases**. Set `owner/repository` in
Settings; the app checks the latest release, downloads the archive, verifies
SHA-256 and an Ed25519 signature (official releases), then installs it with a
backup for rollback.

## Troubleshooting

- **The installer cannot download the release** — check the internet connection
  and that `walnutou/GRASINT` is reachable; use `--repo owner/name` for a fork.
- **Model download fails** — rerun the installer or use
  **Settings → Download for work**; models are cached and only missing ones are
  fetched.
- **Mapillary / PlantNet do not work** — those services may be blocked in your
  region; configure a proxy in Settings.
- **No GPU** — the app installs the CPU build of PyTorch; analysis is slower but
  works.
- **Windows/macOS** — the installer and launchers are provided, but those
  platforms are tested less than Linux. Please report issues.

## Structure

```
app.py            main window and navigation
run.py            launcher
install.py        dependency installer
installer.py      one-file cross-platform installer
core/             analysis: EXIF, geolocation, maps, sun, OCR, reports
ui/               interface pages
models/           bundled model heads
tools/            helper scripts
assets/           icons and visual assets
docs/             screenshots and documentation
```

## License

AGPL-3.0 — see [LICENSE](LICENSE). The project is open source: you may use,
modify and redistribute the code under the same terms.

Third-party libraries, models and services keep their own licenses — see
[THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md).

## Disclaimer

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.

GRASINT produces probabilistic hypotheses, not guaranteed results. Do not use
it as the sole basis for legal, safety or financial decisions. You are solely
responsible for complying with applicable laws, privacy rules and the terms of
the services you use, and for how you use the results. Do not use the app to
track, harass or identify people without their consent.

## Keywords

photo geolocation, image geolocation, image OSINT, geolocate a photo, find
where a photo was taken, EXIF, GeoCLIP, OpenStreetMap, SunCalc, PyTorch,
desktop app, Python, AGPL-3.0.

## Feedback

Bugs and suggestions — via the repository **Issues**.

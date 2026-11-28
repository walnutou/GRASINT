# GRASINT

[Русская версия](README.ru.md) · **English**

**GRASINT** is a desktop tool for checking where and when a photo was taken.
It collects evidence from the image and cross-checks it: EXIF, maps, sun and
shadows, signs, weather, terrain, roads and plants.

GRASINT does not promise to "find the place in one click". It shows where the
hypotheses agree and where they conflict, and leaves the decision to a human.

> The interface is available in English (default) and Russian. Switch it in
> **Settings → Language**; the app restarts to apply.

## What it does

- reads EXIF, GPS, time and camera model;
- suggests region and city hypotheses from the image (GeoCLIP and auxiliary models);
- checks the place against maps, panoramas and street-level imagery;
- checks the time using the sun, shadows and azimuth;
- recognizes text and looks up objects in OpenStreetMap;
- inspects weather, terrain, road surface and plants;
- runs a multi-photo investigation, builds a link graph and exports a report.

## What it does not do

- does not identify people by face;
- does not track the device or read messages;
- does not guarantee a result — percentages and matches are probabilistic;
- does not replace Google Lens.

## Requirements

- Python 3.10–3.14;
- Linux (X11/Wayland), Windows 10/11 or macOS;
- 8 GB RAM (16 GB recommended), ~10 GB of disk space with models;
- internet access to install dependencies and download models.

## Installation

The installer works on Linux, Windows and macOS (Python 3.10+ required).

Download **`installer.py`** from Releases and run:

```bash
python3 installer.py
```

It downloads the latest release, installs the app, the environment and model
weights (~7 GB), and asks for API keys — an empty field (Enter) skips a key.

Headless:

```bash
python3 installer.py --silent --repo walnutu/GRASINT --dir ~/GRASINT
```

If `installer.py` sits next to the sources (`app.py`), the local copy is installed.

Manually, from source:

```bash
git clone https://github.com/walnutu/GRASINT.git
cd GRASINT
python3 install.py
```

`install.py` creates `.venv` and installs PyTorch (CPU) and the other libraries.
Model weights are downloaded from the app itself: **Settings → Download for work**.

Run:

```bash
python3 run.py
```

Windows: `py run.py`, macOS: `python3 run.py`.

## API keys (optional)

Some features use external services. Keys are entered in
**Settings → API keys** and stored locally only:

| Service | Used for | Key |
|---|---|---|
| Mapillary | street-level panoramas | free token |
| OpenWeather / Windy | weather | free key |
| OpenSky | aircraft tracks | account or CSV |
| PlantNet | plants | free key |
| AISStream | vessels | free key |

Without keys the corresponding checks are simply skipped; everything else works.

## Data and privacy

History, logs and cache are stored in the app folder and can be cleared in
Settings. Photos are not uploaded anywhere: outgoing requests go only to the
map, weather and search services you enable — coordinates and recognized words.

## Updates

Updates are published in **GitHub Releases**. In Settings, set
`owner/repository`; the app checks the latest release, downloads the archive,
verifies SHA-256 and installs it with a backup for rollback.

## Structure

```
app.py            main window and navigation
run.py            launcher
install.py        dependency installer
core/             analysis: EXIF, geolocation, maps, sun, OCR, reports
ui/               interface pages
models/           model weights
tools/            helper scripts
assets/           icons and visual assets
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

GRASINT produces probabilistic hypotheses, not guaranteed results. You are
solely responsible for complying with applicable laws and with the terms of
the services you use, and for how you use the results.

## Feedback

Bugs and suggestions — via the repository **Issues**.

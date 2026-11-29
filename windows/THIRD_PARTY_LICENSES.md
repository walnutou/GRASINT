# Third-party components and licenses

GRASINT itself is distributed under AGPL-3.0 (see [LICENSE](LICENSE)). Below
are the components it uses and their terms. Licenses are stated as of November
2026; always check the project website for the current terms.

## Libraries

| Component | License |
|---|---|
| PyTorch, torchvision | BSD-3-Clause |
| transformers, huggingface_hub | Apache-2.0 |
| open_clip_torch | MIT |
| EasyOCR | Apache-2.0 |
| Pillow | MIT-CMU |
| NumPy | BSD-3-Clause |
| OpenCV (opencv-python-headless) | Apache-2.0 |
| Requests | Apache-2.0 |
| psutil | BSD-3-Clause |
| cryptography | Apache-2.0 / BSD |
| geonamescache | MIT |
| CustomTkinter | CC0-1.0 |
| tkintermapview | CC0-1.0 |
| tkinterdnd2 | MIT |
| SafeTensors | Apache-2.0 |

## Models

Weights are downloaded at install time from Hugging Face and are not part of
the repository, except where noted.

| Model | License | Notes |
|---|---|---|
| Ultralytics YOLO11 (RailSem19) | AGPL-3.0 | `models/rail_yolo.pt` is included in the repository; this is why the whole project is AGPL-3.0 |
| CLIP (OpenAI) | MIT | `openai/clip-vit-base-patch32`, `clip-vit-large-patch14` |
| MegaLoc | MIT | `gberton/MegaLoc` |
| Grounding DINO | Apache-2.0 | `IDEA-Research/grounding-dino-tiny` |
| SAM 2 | Apache-2.0 | `facebook/sam2.1-hiera-tiny` |
| OWL-ViT | Apache-2.0 | `google/owlvit-base-patch32` |
| Weather Image Classification | Apache-2.0 | `prithivMLmods/Weather-Image-Classification` |
| SegFormer | NVIDIA Source Code License (non-commercial) | `nvidia/segformer-*-finetuned-*`; research and evaluation only, not for sale |
| GeoRSCLIP | "cc" (no license file provided) | `Zilun/GeoRSCLIP`; terms are ambiguous, use at your own risk |
| GeoCLIP | MIT | `geoclip` package |

## Services and data

The app contacts services only with the user's own keys. Keys are not included
in the repository.

- **Mapillary** — street-level imagery, API terms and Mapillary attribution.
- **PlantNet** — plant identification, non-commercial API.
- **Windy** — weather, free API key terms.
- **OCR.space** — text recognition, free tier terms.
- **OpenSky Network** — flight data, OpenSky terms.
- **AISStream** — AIS data, AISStream terms.
- **OpenStreetMap** — ODbL data, tiles under the [Tile Usage Policy](https://operations.osmfoundation.org/policies/tiles/).
- **Wikipedia / Wikimedia** — texts under CC BY-SA, images under their own licenses.
- **Esri / other maps** — under the terms of the respective service.

If you publish a modified version, re-check the licenses: some models and
services may change their terms.

## 3D map

- **Streets GL** — MIT, © 2020–2023 StrandedKitty; assets in `assets/streets-gl/`.

# Сторонние компоненты и лицензии

Сам GRASINT распространяется по AGPL-3.0 (см. [LICENSE](LICENSE)). Ниже —
компоненты, которые он использует, и их условия. Лицензии указаны по
состоянию на ноябрь 2026 года; актуальные условия всегда на сайте проекта.

## Библиотеки

| Компонент | Лицензия |
|---|---|
| PyTorch, torchvision | BSD-3-Clause |
| transformers, huggingface_hub | Apache-2.0 |
| open_clip_torch | MIT |
| EasyOCR | Apache-2.0 |
| Pillow | MIT-CMU |
| NumPy | BSD-3-Clause |
| OpenCV (opencv-python-headless) | Apache-2.0 |
| Requests | Apache-2.0 |
| Selenium | Apache-2.0 |
| psutil | BSD-3-Clause |
| cryptography | Apache-2.0 / BSD |
| geonamescache | MIT |
| CustomTkinter | CC0-1.0 |
| tkintermapview | CC0-1.0 |
| tkinterdnd2 | MIT |
| SafeTensors | Apache-2.0 |

## Модели

Веса скачиваются при установке с Hugging Face и в репозиторий не входят,
кроме отмеченных отдельно.

| Модель | Лицензия | Примечание |
|---|---|---|
| Ultralytics YOLO11 (RailSem19) | AGPL-3.0 | `models/rail_yolo.pt` входит в репозиторий; поэтому весь проект под AGPL-3.0 |
| CLIP (OpenAI) | MIT | `openai/clip-vit-base-patch32`, `clip-vit-large-patch14` |
| MegaLoc | MIT | `gberton/MegaLoc` |
| Grounding DINO | Apache-2.0 | `IDEA-Research/grounding-dino-tiny` |
| SAM 2 | Apache-2.0 | `facebook/sam2.1-hiera-tiny` |
| OWL-ViT | Apache-2.0 | `google/owlvit-base-patch32` |
| Weather Image Classification | Apache-2.0 | `prithivMLmods/Weather-Image-Classification` |
| SegFormer | NVIDIA Source Code License (non-commercial) | `nvidia/segformer-*-finetuned-*`; только исследование и оценка, не для продажи |
| GeoRSCLIP | «cc» (файл лицензии не приложен) | `Zilun/GeoRSCLIP`; условия неоднозначны, используйте на свой риск |
| GeoCLIP | MIT | пакет `geoclip` |

## Сервисы и данные

Приложение обращается к сервисам только с ключами пользователя. Ключи в
репозиторий не входят.

- **Mapillary** — снимки улиц, условия API и атрибуция Mapillary.
- **PlantNet** — определение растений, API некоммерческий.
- **Windy** — погода, условия бесплатного API-ключа.
- **OCR.space** — распознавание текста, условия бесплатного тарифа.
- **OpenSky Network** — данные о рейсах, условия OpenSky.
- **AISStream** — данные AIS, условия AISStream.
- **OpenStreetMap** — данные ODbL, тайлы по [Tile Usage Policy](https://operations.osmfoundation.org/policies/tiles/).
- **Wikipedia / Wikimedia** — тексты CC BY-SA, изображения по своим лицензиям.
- **Esri / другие карты** — по условиям соответствующего сервиса.

Если вы публикуете изменённую версию, проверьте лицензии заново: часть
моделей и сервисов может менять условия.

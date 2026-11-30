# Builds GRASINT.exe (single-file, no console) with PyInstaller.
# Run from this folder (windows/) with a Python that has all requirements + pyinstaller:
#   powershell -ExecutionPolicy Bypass -File build_grasint.ps1
$ErrorActionPreference = "Stop"
if (!(Test-Path "assets\streets-gl")) {
  Copy-Item -Recurse "..\linux\assets\streets-gl" "assets\streets-gl"
}
python -m PyInstaller --noconfirm --clean --onefile --windowed --name GRASINT `
  --icon "assets\grasint.ico" `
  --add-data "models;models" `
  --add-data "assets;assets" `
  --collect-all customtkinter `
  --collect-all tkinterdnd2 `
  --collect-all tkintermapview `
  --collect-data geonamescache `
  --collect-data tzdata `
  --collect-data easyocr `
  --collect-all torchvision `
  --collect-all transformers `
  --collect-all geoclip `
  --collect-all open_clip `
  --hidden-import geoclip `
  --hidden-import transformers `
  --hidden-import open_clip `
  --hidden-import torch `
  --hidden-import torchvision `
  --hidden-import cv2 `
  --hidden-import tools.map_browser `
  --hidden-import tools.chromium `
  --hidden-import tools.firefox_gpu `
  --hidden-import easyocr `
  app.py
Write-Host "Built: dist\GRASINT.exe"

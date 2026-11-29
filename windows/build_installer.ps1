# Builds windows/install.exe with PyInstaller.
# Run from this folder (windows/) with a Python that has pyinstaller installed:
#   powershell -ExecutionPolicy Bypass -File build_installer.ps1
$ErrorActionPreference = "Stop"
python -m PyInstaller --noconfirm --clean --onefile --console --name install `
  --icon "assets\grasint.ico" `
  --hidden-import cryptography `
  --hidden-import cryptography.hazmat.primitives.asymmetric.ed25519 `
  --hidden-import cryptography.exceptions `
  installer.py
Write-Host "Built: dist\install.exe"

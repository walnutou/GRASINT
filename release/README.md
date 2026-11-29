# Release binaries

| File | What it is |
| --- | --- |
| `install.exe` | Windows installer. Downloads the release archive, verifies SHA-256/Ed25519, installs PyTorch CPU + libraries, creates `.venv` and shortcuts, and downloads the model weights (~7 GB). `--no-models` skips the weights. |
| `GRASINT.exe` | The compiled application with all libraries inside (PyInstaller). Download it from the [latest release](https://github.com/walnutou/GRASINT/releases/latest) if it is not committed here: GitHub rejects files over 100 MB, and the compiled app is larger. |
| `installer-linux` | Linux binary installer, built on Linux with `linux/build_linux_installer.sh` (PyInstaller cannot cross-compile). |

The compiled `GRASINT.exe` keeps logs, history and cache next to the executable and reads bundled `models/` and `assets/` from the PyInstaller bundle.

Models are not embedded in either binary: the installer downloads them by default, or the app fetches them in **Settings → Download for work**.

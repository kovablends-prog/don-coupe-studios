# Don Coupé Studios

A light Linux streaming studio for TikTok and Twitch, with an Android remote
control app. The studio sends a vertical 9:16 or landscape 16:9 stream to
RTMP or RTMPS. The phone controls it over your local Wi-Fi.

Two parts live in this repository:

| Folder | What it is |
| --- | --- |
| `linux-studio/` | **Don Coupé Studios** — Python 3 + PyQt6 desktop app, packaged as `don-coupe-studios_1.0.0_amd64.deb` |
| `android-companion/` | **Don Coupé Remote** — Kotlin Android app, built as `don-coupe-remote-v1.0.0.apk` |
| `.github/workflows/build-releases.yml` | GitHub Actions: builds both files and attaches them to a GitHub Release |

## What the studio does

- **Stream output:** RTMP and RTMPS (TikTok, Twitch, any RTMP server), 9:16 (720×1280) or 16:9 (1280×720), 1500–4500 kbps.
- **Scenes:** Desktop, App Window (captures only that window's area) and Picture (PNG/JPG).
  Scene switches are hot: only the small capture helper restarts, the encoder and the RTMP connection stay up.
- **Encoder:** hardware H.264 through VAAPI when an Intel/AMD render node is present, with automatic fallback to `libx264` (ultrafast, zerolatency).
- **Audio mixer:** Desktop / System sound and Microphone through PulseAudio (`pactl`), with mute and volume control.
- **Low-RAM Mode:** stops the local preview and lowers the encoder thread count. History lists (chat, telemetry, logs, window list, picture list) are capped at 50 items.
- **Chat dock:** Twitch IRC (works read-only without a token) and TikTok through the Euler Stream WebSocket service (needs a free API key from eulerstream.com).
- **Phone remote server:** HTTP + WebSocket on port `8080`, UDP discovery on port `8089`, pair token in the QR code.
- **Telemetry:** live state, uptime, FPS, bitrate, encoder, PC RAM in MB.

## What the Android app does

- Pairs by **QR scan** (built-in scanner) or **Find PC on Wi-Fi** (UDP discovery).
- Connects with WebSocket and reconnects by itself every 2 seconds.
- Scene buttons: Desktop, App Window (live list of open PC windows), Picture (picker from the PC picture list).
- **Go Live / Stop Stream** with a confirmation dialog.
- **Mic mute** and **Desktop audio mute** switches, synced in both directions with the PC window.
- Telemetry panel (state, uptime, bitrate, FPS, PC RAM) and the chat feed (last 50 messages).

## Upload the project to GitHub

1. Create a new empty repository on GitHub, for example `don-coupe-studios`.
2. In this folder run:

   ```bash
   git add .
   git commit -m "Don Coupé Studios 1.0.0 with Android remote"
   git branch -M main
   git remote add origin https://github.com/<your-account>/don-coupe-studios.git
   git push -u origin main
   ```

3. Open the repository on GitHub → **Actions**. The workflow **Build Releases** runs on every push and can be started by hand with **Run workflow**.
4. When the run is green, open **Releases** → **v1.0.0**. It has the two files:
   - `don-coupe-studios_1.0.0_amd64.deb`
   - `don-coupe-remote-v1.0.0.apk`

The release is published on pushes to `main` and on manual runs.

## Download and install the Linux studio

Download `don-coupe-studios_1.0.0_amd64.deb` from the Release page, then:

```bash
sudo apt install ./don-coupe-studios_1.0.0_amd64.deb
```

`apt` installs the dependencies: `python3-pyqt6`, `python3-aiohttp`, `ffmpeg`, `wmctrl`, `x11-utils`, `x11-xserver-utils`, `pulseaudio-utils`, `v4l2loopback-dkms`.

Start it from the application menu (**Don Coupé Studios**) or with:

```bash
don-coupe-studios
```

On first start, enter your RTMP server URL and stream key, for example:
- Twitch: `rtmp://live.twitch.tv/app` and your stream key.
- TikTok: `rtmp://push.tiktok.com/live` (or the URL TikTok Live Studio shows) and your stream key.

To remove it: `sudo apt remove don-coupe-studios`.

## Install Don Coupé Remote on the phone

1. Copy `don-coupe-remote-v1.0.0.apk` to the phone (USB cable, e-mail, or a file link).
2. Open the file on the phone. Allow "install unknown apps" for the file manager when Android asks.
3. Open **Don Coupé Remote**.

The app is signed with the keystore from GitHub secrets. If you do not add
secrets, the workflow makes a fallback key, which is fine for your own phone.

## Pair the phone with the PC

1. Connect the PC and the phone to the **same Wi-Fi**.
2. Start **Don Coupé Studios** on the PC.
3. The studio window shows the PC address, the pair token and a **QR code** in the Remote box.
4. Open **Don Coupé Remote** and tap **Scan QR code**. Point the camera at the QR code.
   Or tap **Find PC on Wi-Fi**: the app sends a UDP search to port 8089 and connects to the first PC that answers.
   Or type the PC address, port `8080` and pair token by hand.
5. The deck opens with the scene buttons, Go Live, mute switches, telemetry and chat.

If the phone cannot find the PC, allow ports `8080/tcp` and `8089/udp` in the PC firewall
(the installer tries this for `ufw`), and check that the router does not block device-to-device traffic.

## GitHub secrets for APK signing

Add these in GitHub → repository → **Settings** → **Secrets and variables** → **Actions**:

| Secret | Value |
| --- | --- |
| `ANDROID_KEYSTORE_BASE64` | Base64 of your `.jks` keystore: `base64 -w0 my-release.jks` |
| `ANDROID_KEYSTORE_PASSWORD` | Keystore password |
| `ANDROID_KEY_ALIAS` | Key alias in the keystore |
| `ANDROID_KEY_PASSWORD` | Key password |

Make a keystore once with:

```bash
keytool -genkeypair -keystore my-release.jks -alias doncoupe \
  -keyalg RSA -keysize 2048 -validity 10000
```

Never commit the keystore. If the secrets are missing, the workflow generates a temporary
keystore so the build still makes an installable APK. The phone then needs to uninstall
the old app before installing one signed with a new key.

## Source files and generated images

The repository stores source code only. The GitHub workflow does these steps on the runner:

- It downloads the Anton font from Google Fonts and renders the app icons and the two picture screens with `linux-studio/assets/make_icon.py` and `make_brb.py`.
- It installs the `segno` QR library into `linux-studio/don_coupe/_segno/` so the `.deb` carries its own QR generator.

For a local build, run the same commands once before `build_deb.sh` / `gradle assembleRelease`:

```bash
curl -fsSL -o linux-studio/assets/Anton-Regular.ttf https://github.com/google/fonts/raw/main/ofl/anton/Anton-Regular.ttf
python3 linux-studio/assets/make_icon.py linux-studio/assets/png
python3 linux-studio/assets/make_brb.py linux-studio/assets
```

## Build locally (optional)

Linux `.deb` on Ubuntu / Debian:

```bash
sudo apt install python3-pyqt6 python3-aiohttp ffmpeg dpkg-dev
bash linux-studio/packaging/build_deb.sh
# result: dist/don-coupe-studios_1.0.0_amd64.deb
```

Android APK with JDK 17, Android SDK platform 34, build-tools 34.0.0 and Gradle 8.7:

```bash
cd android-companion
gradle assembleRelease
# result: app/build/outputs/apk/release/app-release.apk
```

## Tests

- `linux-studio/tests/test_engine.py` — streaming pipeline test. Needs an X display, an open window and an RTMP server (for example nginx-rtmp).
- `linux-studio/tests/test_remote.py` — remote server test (HTTP, WebSocket commands, wrong token, UDP discovery) and chat tests with a fake Twitch server. Needs no display.

## Notes and limits

- The preview is a small 5 FPS helper process. Turn on **Disable Preview / Low-RAM Mode** to stop it.
- Changing the aspect ratio (9:16 ↔ 16:9) or the bitrate reconnects the RTMP output for a moment. Scene switches do not.
- If there is no `v4l2loopback` module, the studio uses a local UDP bridge automatically.
- TikTok chat needs a free Euler Stream API key. Twitch chat works read-only without a token.
- The app and studio talk over your local network only. The studio never sends the stream key to the phone.

## Not tested here

The following parts need real hardware or real services and were not tested on the build machine:

- Real RTMP delivery to TikTok and Twitch live ingest servers.
- VAAPI encoding on real Intel/AMD hardware (the code falls back to `libx264` automatically).
- The Android app on a real phone (camera scan, install, Wi-Fi discovery on a real router).
- PulseAudio mixing on a real desktop session.

# jetson-cam

A camera server for a Jetson Orin Nano with a Raspberry Pi Camera Module 2 (CSI). Gives you a browser page with a live preview, a "Take Photo" button, and a "Start/Stop Recording" toggle — reachable from anywhere via an ngrok public URL, no port-forwarding needed.

Built for a headless Jetson: no display, no desktop environment, everything driven over SSH.

## How it works

- The camera is captured through NVIDIA's Argus ISP pipeline (`nvarguscamerasrc`), not a plain V4L2/OpenCV read — the sensor's raw output is Bayer, so it has to go through Argus to get a usable image.
- A single GStreamer pipeline stays open for the life of the server. It feeds a live MJPEG stream and photo snapshots continuously, and attaches a second branch (software H.264 encode to mp4) only while a recording is active.
- Flask serves the web UI and a small JSON API on port 5000; `ngrok` tunnels that port to a public HTTPS URL.

See `CLAUDE.md` for the deeper architecture notes if you're modifying `camera.py`.

## Requirements

- Jetson Orin Nano running JetPack 6 (L4T R36.x), with a CSI camera (tested with the IMX219 / Pi Camera Module 2) connected and detected at `/dev/video0`.
- `nvargus-daemon` enabled and running:
  ```
  sudo systemctl enable --now nvargus-daemon
  ```
- Python 3 with the system GStreamer bindings and OpenCV already present (these ship with JetPack) — the venv is created with `--system-site-packages` to inherit them, so don't `pip install` `gi` or `opencv-python` yourself.
- `python3-venv`:
  ```
  sudo apt install -y python3.10-venv
  ```
- An [ngrok](https://ngrok.com) account and authtoken (free tier is fine).

## Setup

Run these on the Jetson, from wherever you've placed this repo (e.g. `~/jetson-cam-server`):

```bash
# Python environment
python3 -m venv --system-site-packages venv
venv/bin/pip install -r requirements.txt

# ngrok (static ARM64 binary, no apt/snap needed)
mkdir -p ~/bin
curl -sL -o /tmp/ngrok.tgz https://bin.equinox.io/c/bNyj1mQVY4c/ngrok-v3-stable-linux-arm64.tgz
tar -xzf /tmp/ngrok.tgz -C ~/bin
echo 'export PATH="$HOME/bin:$PATH"' >> ~/.bashrc && source ~/.bashrc
ngrok config add-authtoken <YOUR_AUTHTOKEN>

# jetcam command (start/stop wrapper)
chmod +x jetcam start.sh
ln -sf "$(pwd)/jetcam" ~/bin/jetcam
```

## Usage

```
jetcam start     # launches the server + ngrok tunnel, prints the public URL
jetcam status     # shows whether it's running and the current URL
jetcam stop       # shuts down cleanly (finalizes any in-progress recording first)
jetcam restart
```

`jetcam start` runs detached, so it survives your SSH session closing. Open the printed `https://*.ngrok-free.app` URL in a browser to see the live feed and controls.

Note: on ngrok's free tier the public URL changes every time you restart — run `jetcam status` to look it up again if you forget it.

Photos and videos are saved on the Jetson under `captures/photos/` and `captures/videos/`, and are also browsable/downloadable from the gallery at the bottom of the page.

## Troubleshooting

- **`jetcam: command not found`** — your shell session predates the `~/bin` PATH change. Run `source ~/.bashrc` or open a new SSH session. `~/bin/jetcam start` (full path) always works regardless.
- **Camera pipeline fails to start / `Failed to create CameraProvider`** — `nvargus-daemon` isn't running: `sudo systemctl status nvargus-daemon`.
- **Image is upside down / mirrored** — adjust `FLIP_METHOD` in `camera.py` (0=none, 1=90° CCW, 2=180°, 3=90° CW, 4=horizontal flip, 6=vertical flip), then `jetcam restart`.
- **Something's broken after editing `app.py` or `camera.py`** — changes don't take effect until you `jetcam restart`; there's no auto-reload (intentionally — Flask's reloader would try to open a second camera session).
- Logs live in the deploy directory: `flask.log`, `ngrok.log`, `start.log`.

# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A Flask web app that runs on a headless Jetson Orin Nano and exposes a Raspberry Pi Camera Module 2 (CSI, IMX219 sensor) as a browser UI: live MJPEG preview, photo capture, and video recording. The app is tunneled to the public internet via `ngrok` so it can be reached from any device without port-forwarding.

This repo is developed locally on macOS and deployed to the Jetson over SSH/rsync — the code never runs on the machine it's edited on.

## Deployment target

- Jetson: `adnan@10.3.27.112` (hostname `adnan-desktop`), JetPack 6 / L4T R36.4.4, Ubuntu 22.04, aarch64.
- Deploy path on the Jetson: `~/jetson-cam-server/`.
- Deploy with rsync, excluding the runtime-only directories:
  ```
  rsync -avz --exclude venv --exclude captures --exclude '__pycache__' --exclude '.git' --exclude '.claude' \
    /Users/adnan/Desktop/projects/jetson-cam/ adnan@10.3.27.112:~/jetson-cam-server/
  ```
- After deploying changes to `app.py` or `camera.py`, the running server must be restarted (`jetcam restart` on the Jetson) to pick them up — there's no reloader (must not enable Flask's debug/reloader, see below).

## Running it (on the Jetson)

- `jetcam start` / `jetcam stop` / `jetcam status` / `jetcam restart` — the day-to-day interface. Symlinked into `~/bin/jetcam` (on `PATH` via `.bashrc`). Starts Flask + ngrok detached (survives SSH disconnect), polls ngrok's local API, and prints the public HTTPS URL. `stop` sends `SIGTERM` to the tracked PID (in `run.pid`), which `start.sh`'s trap turns into a clean shutdown of both processes.
- `./start.sh` directly — what `jetcam` wraps. Useful for foreground debugging (Ctrl+C to stop) since it prints Flask/ngrok logs' locations and the tunnel URL.
- `venv/bin/python app.py` directly — runs just the Flask server on port 5000 (LAN only, no ngrok). Useful for isolating whether a bug is in the app or in the tunnel.
- Logs: `flask.log`, `ngrok.log`, `start.log` in the deploy directory.

## One-time Jetson setup (already done on the current deployment target; needed again for a fresh Jetson)

- `nvargus-daemon` must be enabled and running (`sudo systemctl enable --now nvargus-daemon`) — the CSI camera won't produce frames without it. `nvarguscamerasrc` fails with `Failed to create CameraProvider` if it's down.
- venv must be created with `--system-site-packages`: `python3 -m venv --system-site-packages venv`. This is required so the venv inherits the system-installed `python3-gi` (GStreamer Python bindings, `gi.repository.Gst`) and OpenCV — these are apt packages, not pip-installable on Jetson. `pip install -r requirements.txt` inside that venv only adds Flask.
- `ngrok` is a static ARM64 binary in `~/bin/ngrok` (not apt/snap-installed), configured via `ngrok config add-authtoken <token>`.
- The Jetson's `sudo` requires a password; a scoped `NOPASSWD` sudoers rule (`/etc/sudoers.d/nvargus-cam`) exists for just the `nvargus-daemon` systemctl commands so automation doesn't need an interactive password prompt.

## Architecture

**One persistent GStreamer pipeline per server run**, owned by `CameraPipeline` in `camera.py`, built with `Gst.parse_launch` and managed via PyGObject (`gi.repository.Gst`/`GLib`). This is the core design constraint: Argus (the Jetson camera ISP stack) does not reliably support multiple concurrent `nvarguscamerasrc` sessions, so the app opens the camera exactly once and fans it out internally:

```
nvarguscamerasrc ! NVMM caps ! tee
  ├─ (always linked)   queue → nvvidconv(flip) → nvjpegenc → appsink   [branch A]
  └─ (linked on demand) queue → nvvidconv(flip) → x264enc → h264parse → mp4mux → filesink   [branch B]
```

- **Branch A** runs continuously. Its `appsink`'s `new-sample` callback stores the latest JPEG frame in a lock-guarded buffer (`_latest_jpeg`) with a `threading.Condition` for waiters. This single buffer backs both `GET /stream.mjpg` (MJPEG multipart stream, paced independently at 15fps in the Flask generator) and `POST /api/capture` (just writes the current buffer to disk) — there is no separate still-capture codepath.
- **Branch B** is built and torn down dynamically per recording, not left running idle. `start_recording()` creates the elements, `add()`s them to the live pipeline, requests a new pad from the `tee`, and links it in — this is the standard GStreamer "add a branch to a running pipeline" pattern. Recording uses software `x264enc`, not hardware encoding: `nvv4l2h264enc` (the hardware H.264 encoder element) is not present in this JetPack install (only the decoder half of `libgstnvvideo4linux2.so` is registered), so this was a deliberate fallback, not an oversight. If a future JetPack install has the hardware encoder available, swapping `x264enc` for `nvv4l2h264enc` in `start_recording()` would need caps adjustments (NVMM memory vs system memory) around it.
- **Stopping a recording is the fragile part of this codebase.** `stop_recording()` uses a blocking pad probe on the tee's request pad to safely unlink branch B while the pipeline is live, then sends an EOS event directly into branch B's `queue` sink pad (not to the whole pipeline) so only that branch drains and `mp4mux` finalizes the file's moov atom correctly. A second probe on the filesink's sink pad detects the EOS arriving and only then tears the branch elements down. **Element state changes (`set_state(NULL)`) must never happen inside a pad probe callback** — that runs on GStreamer's streaming thread, and changing an element's state from its own streaming thread deadlocks (this was hit and fixed once already; the fix is `GLib.idle_add()` to marshal the teardown onto the dedicated GLib main loop thread that `CameraPipeline` spins up in `start()`). If you touch this method, preserve that split.
- Flask's `SIGTERM` handler (`app.py`) exists specifically so `jetcam stop` — which sends `SIGTERM`, not `SIGINT` — finalizes an in-progress recording instead of leaving a corrupt mp4. Python's default `SIGTERM` handling terminates the process without running `finally` blocks, so this is explicit, not redundant with the `try/finally` in `if __name__ == "__main__"`.
- Flask **must** run with `debug=False` and no reloader. The reloader forks a second process, which would try to open a second Argus camera session and fail (or worse, contend with the first).

## Frontend

Vanilla HTML/CSS/JS (`templates/index.html`, `static/app.js`, `static/style.css`) — no build step, no framework. `app.js` polls `/api/status` every second (recording state + timer) and `/api/gallery` every 10s (photo/video listing), and drives the live view via a plain `<img src="/stream.mjpg">` relying on multipart MJPEG rather than JS-side polling/canvas tricks.

## Known non-obvious constraints

- Camera orientation is corrected in software (`FLIP_METHOD = 2` in `camera.py`, applied to `nvvidconv` in both branches) because the physical module is mounted upside down — this is not a bug, don't "fix" it back to 0.
- The `/dev/video0` raw output from this sensor is Bayer (`RG10`), not YUV — plain OpenCV `VideoCapture(0)` or `v4l2src` would get unusable raw sensor data. Frames must go through `nvarguscamerasrc`'s ISP pipeline (debayering happens inside Argus), which is why the pipeline starts there and not at `/dev/video0` directly.
- ngrok's free tier issues a new random URL every time the tunnel restarts — there's no fixed address. `jetcam start`/`status` reads it back out of `start.log` by grepping for the ngrok URL pattern; there's no ngrok API auth wired into the app itself.

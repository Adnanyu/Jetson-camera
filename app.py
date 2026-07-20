import os
import signal
import sys

from flask import Flask, Response, jsonify, render_template, send_from_directory

from camera import CameraPipeline, PHOTOS_DIR, VIDEOS_DIR

app = Flask(__name__)
cam = CameraPipeline()
cam.start()


def _handle_sigterm(signum, frame):
    # Default SIGTERM handling skips `finally` blocks, so a plain `kill`
    # would leave an in-progress recording unfinalized. Handle it explicitly.
    cam.stop()
    sys.exit(0)


signal.signal(signal.SIGTERM, _handle_sigterm)


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/stream.mjpg")
def stream():
    return Response(
        cam.mjpeg_generator(target_fps=15),
        mimetype="multipart/x-mixed-replace; boundary=frame",
    )


@app.route("/api/capture", methods=["POST"])
def capture():
    try:
        filename = cam.capture_photo()
    except RuntimeError as e:
        return jsonify(error=str(e)), 503
    return jsonify(filename=filename, url=f"/captures/photos/{filename}")


@app.route("/api/record/start", methods=["POST"])
def record_start():
    try:
        filename = cam.start_recording()
    except RuntimeError as e:
        return jsonify(error=str(e)), 409
    return jsonify(filename=filename)


@app.route("/api/record/stop", methods=["POST"])
def record_stop():
    try:
        filename = cam.stop_recording()
    except RuntimeError as e:
        return jsonify(error=str(e)), 409
    return jsonify(filename=filename, url=f"/captures/videos/{filename}")


@app.route("/api/status")
def status():
    s = cam.status()
    try:
        du = os.statvfs(VIDEOS_DIR)
        s["disk_free_gb"] = round(du.f_bavail * du.f_frsize / (1024**3), 1)
    except OSError:
        s["disk_free_gb"] = None
    return jsonify(s)


@app.route("/api/gallery")
def gallery():
    photos = sorted(
        (n for n in os.listdir(PHOTOS_DIR) if n.lower().endswith(".jpg")), reverse=True
    )
    videos = sorted(
        (n for n in os.listdir(VIDEOS_DIR) if n.lower().endswith(".mp4")), reverse=True
    )
    return jsonify(
        photos=[{"name": n, "url": f"/captures/photos/{n}"} for n in photos],
        videos=[{"name": n, "url": f"/captures/videos/{n}"} for n in videos],
    )


@app.route("/captures/photos/<path:filename>")
def serve_photo(filename):
    return send_from_directory(PHOTOS_DIR, filename)


@app.route("/captures/videos/<path:filename>")
def serve_video(filename):
    return send_from_directory(VIDEOS_DIR, filename)


if __name__ == "__main__":
    try:
        app.run(host="0.0.0.0", port=5000, threaded=True, debug=False)
    finally:
        cam.stop()

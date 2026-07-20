import gi

gi.require_version("Gst", "1.0")
from gi.repository import Gst, GLib

import os
import threading
import time

Gst.init(None)

WIDTH, HEIGHT, FPS = 1280, 720, 30
# nvvidconv flip-method: 0=none, 1=90CCW, 2=180, 3=90CW, 4=horiz-flip, 6=vert-flip
FLIP_METHOD = 2

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CAPTURES_DIR = os.path.join(BASE_DIR, "captures")
PHOTOS_DIR = os.path.join(CAPTURES_DIR, "photos")
VIDEOS_DIR = os.path.join(CAPTURES_DIR, "videos")


class CameraPipeline:
    """Owns a single persistent nvarguscamerasrc pipeline.

    A `tee` right after the camera splits into:
      - branch A (always running): JPEG frames pulled into an appsink,
        used for both the MJPEG live stream and photo snapshots.
      - branch B (linked/unlinked on demand): software H.264 encode to
        an mp4 file while recording. Dynamically attached to the tee so
        there is only ever one Argus camera session.
    """

    def __init__(self):
        os.makedirs(PHOTOS_DIR, exist_ok=True)
        os.makedirs(VIDEOS_DIR, exist_ok=True)

        self._frame_lock = threading.Lock()
        self._latest_jpeg = None
        self._frame_cond = threading.Condition()

        self._record_lock = threading.Lock()
        self._recording = False
        self._record_started_at = None
        self._record_filename = None
        self._record_elements = []
        self._record_tee_pad = None

        pipeline_str = (
            f"nvarguscamerasrc sensor-id=0 ! "
            f"video/x-raw(memory:NVMM),width={WIDTH},height={HEIGHT},framerate={FPS}/1 ! "
            f"tee name=t "
            f"t. ! queue name=preview_queue leaky=downstream max-size-buffers=2 ! "
            f"nvvidconv flip-method={FLIP_METHOD} ! video/x-raw,format=I420 ! nvjpegenc ! "
            f"appsink name=jpeg_sink emit-signals=true max-buffers=1 drop=true sync=false"
        )
        self.pipeline = Gst.parse_launch(pipeline_str)
        self.tee = self.pipeline.get_by_name("t")
        self.appsink = self.pipeline.get_by_name("jpeg_sink")
        self.appsink.connect("new-sample", self._on_new_sample)

        bus = self.pipeline.get_bus()
        bus.add_signal_watch()
        bus.connect("message::error", self._on_bus_error)

        self._glib_loop = GLib.MainLoop()
        self._glib_thread = threading.Thread(target=self._glib_loop.run, daemon=True)

    def start(self):
        self._glib_thread.start()
        ret = self.pipeline.set_state(Gst.State.PLAYING)
        if ret == Gst.StateChangeReturn.FAILURE:
            raise RuntimeError(
                "Failed to start camera pipeline. Is nvargus-daemon running? "
                "(sudo systemctl status nvargus-daemon)"
            )

    def stop(self):
        if self.is_recording():
            try:
                self.stop_recording()
            except RuntimeError:
                pass
        self.pipeline.set_state(Gst.State.NULL)
        self._glib_loop.quit()

    def _on_bus_error(self, _bus, msg):
        err, debug = msg.parse_error()
        print(f"[gst error] {err} ({debug})", flush=True)

    def _on_new_sample(self, sink):
        sample = sink.emit("pull-sample")
        if sample is None:
            return Gst.FlowReturn.ERROR
        buf = sample.get_buffer()
        ok, mapinfo = buf.map(Gst.MapFlags.READ)
        if ok:
            data = bytes(mapinfo.data)
            buf.unmap(mapinfo)
            with self._frame_cond:
                with self._frame_lock:
                    self._latest_jpeg = data
                self._frame_cond.notify_all()
        return Gst.FlowReturn.OK

    def get_latest_jpeg(self, timeout=2.0):
        with self._frame_cond:
            if self._latest_jpeg is None:
                self._frame_cond.wait(timeout=timeout)
        with self._frame_lock:
            return self._latest_jpeg

    def mjpeg_generator(self, target_fps=15):
        interval = 1.0 / target_fps
        boundary = b"--frame\r\n"
        while True:
            frame = self.get_latest_jpeg(timeout=2.0)
            if frame is None:
                time.sleep(0.1)
                continue
            yield (
                boundary + b"Content-Type: image/jpeg\r\n"
                b"Content-Length: " + str(len(frame)).encode() + b"\r\n\r\n" + frame + b"\r\n"
            )
            time.sleep(interval)

    def capture_photo(self):
        frame = self.get_latest_jpeg(timeout=2.0)
        if frame is None:
            raise RuntimeError("No frame available yet")
        filename = f"photo_{time.strftime('%Y%m%d_%H%M%S')}.jpg"
        with open(os.path.join(PHOTOS_DIR, filename), "wb") as f:
            f.write(frame)
        return filename

    def is_recording(self):
        with self._record_lock:
            return self._recording

    def start_recording(self):
        with self._record_lock:
            if self._recording:
                raise RuntimeError("Already recording")

            filename = f"video_{time.strftime('%Y%m%d_%H%M%S')}.mp4"
            path = os.path.join(VIDEOS_DIR, filename)

            queue = Gst.ElementFactory.make("queue", None)
            nvvidconv = Gst.ElementFactory.make("nvvidconv", None)
            nvvidconv.set_property("flip-method", FLIP_METHOD)
            capsfilter = Gst.ElementFactory.make("capsfilter", None)
            capsfilter.set_property("caps", Gst.Caps.from_string("video/x-raw,format=I420"))
            encoder = Gst.ElementFactory.make("x264enc", None)
            encoder.set_property("tune", "zerolatency")
            encoder.set_property("speed-preset", "ultrafast")
            encoder.set_property("bitrate", 4000)
            parser = Gst.ElementFactory.make("h264parse", None)
            mux = Gst.ElementFactory.make("mp4mux", None)
            filesink = Gst.ElementFactory.make("filesink", None)
            filesink.set_property("location", path)

            elements = [queue, nvvidconv, capsfilter, encoder, parser, mux, filesink]
            if any(el is None for el in elements):
                raise RuntimeError("Failed to create one or more GStreamer elements for recording")

            for el in elements:
                self.pipeline.add(el)
            queue.link(nvvidconv)
            nvvidconv.link(capsfilter)
            capsfilter.link(encoder)
            encoder.link(parser)
            parser.link(mux)
            mux.link(filesink)

            for el in elements:
                el.sync_state_with_parent()

            tee_pad = self.tee.get_request_pad("src_%u")
            tee_pad.link(queue.get_static_pad("sink"))

            self._record_elements = elements
            self._record_tee_pad = tee_pad
            self._recording = True
            self._record_started_at = time.time()
            self._record_filename = filename
            return filename

    def stop_recording(self, timeout=10.0):
        with self._record_lock:
            if not self._recording:
                raise RuntimeError("Not recording")
            tee_pad = self._record_tee_pad
            elements = self._record_elements
            filename = self._record_filename

        queue = elements[0]
        filesink = elements[-1]
        finished = threading.Event()

        def block_probe(pad, info):
            pad.remove_probe(info.id)

            queue_sink_pad = queue.get_static_pad("sink")
            tee_pad.unlink(queue_sink_pad)
            self.tee.release_request_pad(tee_pad)

            def eos_probe(_spad, pinfo):
                event = pinfo.get_event()
                if event and event.type == Gst.EventType.EOS:
                    def teardown():
                        # Element state changes must not happen on the
                        # streaming thread (deadlock risk), so this runs
                        # on the GLib main loop thread instead.
                        for el in elements:
                            el.set_state(Gst.State.NULL)
                        for el in elements:
                            self.pipeline.remove(el)
                        finished.set()
                        return False

                    GLib.idle_add(teardown)
                    return Gst.PadProbeReturn.DROP
                return Gst.PadProbeReturn.OK

            filesink.get_static_pad("sink").add_probe(
                Gst.PadProbeType.EVENT_DOWNSTREAM, eos_probe
            )
            queue_sink_pad.send_event(Gst.Event.new_eos())
            return Gst.PadProbeReturn.OK

        tee_pad.add_probe(Gst.PadProbeType.BLOCK_DOWNSTREAM, block_probe)

        if not finished.wait(timeout=timeout):
            print("[camera] warning: recording stop timed out, file may be incomplete", flush=True)

        with self._record_lock:
            self._recording = False
            self._record_elements = []
            self._record_tee_pad = None
            self._record_started_at = None

        return filename

    def status(self):
        with self._record_lock:
            recording = self._recording
            started = self._record_started_at
            filename = self._record_filename if recording else None
        elapsed = (time.time() - started) if (recording and started) else 0
        return {
            "recording": recording,
            "elapsed_seconds": round(elapsed, 1),
            "filename": filename,
        }

const btnCapture = document.getElementById("btn-capture");
const btnRecord = document.getElementById("btn-record");
const recIndicator = document.getElementById("rec-indicator");
const recTimer = document.getElementById("rec-timer");
const toast = document.getElementById("toast");
const galleryPhotos = document.getElementById("gallery-photos");
const galleryVideos = document.getElementById("gallery-videos");

let isRecording = false;
let busy = false;

function showToast(msg, isError) {
  toast.textContent = msg;
  toast.classList.remove("hidden");
  toast.style.color = isError ? "#ef4444" : "";
  clearTimeout(showToast._t);
  showToast._t = setTimeout(() => toast.classList.add("hidden"), 3500);
}

function formatTimer(seconds) {
  const m = Math.floor(seconds / 60).toString().padStart(2, "0");
  const s = Math.floor(seconds % 60).toString().padStart(2, "0");
  return `${m}:${s}`;
}

async function postJSON(url) {
  const res = await fetch(url, { method: "POST" });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
  return data;
}

async function refreshStatus() {
  try {
    const res = await fetch("/api/status");
    const data = await res.json();
    isRecording = data.recording;
    btnRecord.textContent = isRecording ? "Stop Recording" : "Start Recording";
    btnRecord.classList.toggle("recording", isRecording);
    recIndicator.classList.toggle("hidden", !isRecording);
    if (isRecording) recTimer.textContent = formatTimer(data.elapsed_seconds);
  } catch (e) {
    // server may be briefly unreachable during startup; ignore
  }
}

async function refreshGallery() {
  try {
    const res = await fetch("/api/gallery");
    const data = await res.json();

    galleryPhotos.innerHTML = data.photos.length
      ? data.photos
          .map(
            (p) =>
              `<a href="${p.url}" target="_blank" rel="noopener"><img src="${p.url}" loading="lazy" alt="${p.name}"></a>`
          )
          .join("")
      : `<span class="gallery-empty">No photos yet</span>`;

    galleryVideos.innerHTML = data.videos.length
      ? data.videos
          .map(
            (v) =>
              `<a href="${v.url}" target="_blank" rel="noopener"><video src="${v.url}#t=0.5" preload="metadata" muted></video></a>`
          )
          .join("")
      : `<span class="gallery-empty">No videos yet</span>`;
  } catch (e) {
    // ignore transient errors
  }
}

btnCapture.addEventListener("click", async () => {
  if (busy) return;
  busy = true;
  btnCapture.disabled = true;
  try {
    const data = await postJSON("/api/capture");
    showToast(`Saved ${data.filename}`);
    refreshGallery();
  } catch (e) {
    showToast(e.message, true);
  } finally {
    busy = false;
    btnCapture.disabled = false;
  }
});

btnRecord.addEventListener("click", async () => {
  if (busy) return;
  busy = true;
  btnRecord.disabled = true;
  try {
    if (isRecording) {
      const data = await postJSON("/api/record/stop");
      showToast(`Saved ${data.filename}`);
      refreshGallery();
    } else {
      await postJSON("/api/record/start");
      showToast("Recording started");
    }
    await refreshStatus();
  } catch (e) {
    showToast(e.message, true);
  } finally {
    busy = false;
    btnRecord.disabled = false;
  }
});

refreshStatus();
refreshGallery();
setInterval(refreshStatus, 1000);
setInterval(refreshGallery, 10000);

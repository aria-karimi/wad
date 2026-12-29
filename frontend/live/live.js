// ---------- Live lecture page ----------
// The graphs and the transcript are drawn by the same functions as the recorded page
// (results.js and features.js). This file only does what is new on the live page:
// choosing a microphone, Start / Stop Recording, the elapsed time and speaking rate,
// and asking for the newest results every 2 seconds while the lecture goes on.


const LIVE_REFRESH_MS = 2000;

let liveState = "idle";     // idle, starting, running, stopping, done, failed (from /api/live/status)
let elapsedSec = 0;         // elapsed time the server gave last time
let elapsedAt = 0;          // when we got it (Date.now()), so the clock can keep ticking in between
let polling = false;        // true while we ask for results every 2 seconds
let hasMicrophones = false; // false until the list of microphones has arrived


// ---------- Microphones ----------

function loadMicrophones() {
  fetch("/api/microphones")
    .then(response => response.json())
    .then(microphones => {
      const select = document.getElementById("microphoneSelect");
      select.innerHTML = "";

      if (microphones.length === 0) {
        select.appendChild(new Option("\u{1F3A4} No microphone found"));
        showMessage("No microphone was found. Connect one and reload the page.");
        return;
      }
      for (const mic of microphones) {
        const option = new Option("\u{1F3A4} " + mic.name, mic.id);
        option.selected = mic.default;          // the system's default microphone is chosen first
        select.appendChild(option);
      }
      hasMicrophones = true;
      if (canStart()) {                          // not while a lecture is already running
        select.disabled = false;
        document.getElementById("recordButton").disabled = false;
      }
    })
    .catch(() => showMessage("Could not get the list of microphones. Is the server running?"));
}


// ---------- Start / Stop Recording ----------

function recordClicked() {
  if (liveState === "running") {
    stopRecording();
  } else {
    startRecording();
  }
}

function startRecording() {
  const device = document.getElementById("microphoneSelect").value;
  setButton("Starting...", true);
  clearLecture();

  fetch("/api/live/start?device=" + encodeURIComponent(device), { method: "POST" })
    .then(response => {
      if (!response.ok) {
        return response.json().then(body => { throw new Error(body.detail); });
      }
      startPolling();
    })
    .catch(error => {
      showMessage(error.message || "Could not start the live lecture.");
      setButton("\u25CF Start Recording", false);
    });
}

function stopRecording() {
  setButton("Finishing...", true);
  fetch("/api/live/stop", { method: "POST" })
    .catch(() => showMessage("Could not stop the recording. Is the server running?"));
}


// ---------- Asking for the newest results ----------

function startPolling() {
  if (!polling) {
    polling = true;
    poll();
  }
}

function poll() {
  Promise.all([
    fetch("/api/live/status").then(response => response.json()),
    fetch("/api/live").then(response => response.json())
  ])
    .then(([status, data]) => {
      showState(status);
      if (data.lectureID !== null && data.windows.length > 0) {
        showLiveResults(data);
      }
      const finished = status.state === "done" || status.state === "failed";
      if (finished) {
        polling = false;          // nothing new will come
      } else {
        setTimeout(poll, LIVE_REFRESH_MS);
      }
    })
    .catch(() => {
      showMessage("Lost the connection to the server. Trying again...");
      setTimeout(poll, LIVE_REFRESH_MS);
    });
}

function showState(status) {
  liveState = status.state;
  elapsedSec = status.elapsedSec;
  elapsedAt = Date.now();
  const select = document.getElementById("microphoneSelect");

  if (status.state === "starting") {
    setButton("Starting...", true);
    showMessage("Loading the analysis models. Recording starts in a moment.");
  } else if (status.state === "running") {
    setButton("\u25A0 Stop Recording", false);
    if (document.getElementById("attentionChart").style.display === "none") {
      showMessage("Recording. The first results appear after the first audio window.");
    } else if (status.overflows > 0) {
      showMessage("Some microphone audio was lost because the analysis was busy. The analysis continues.");
    } else {
      hideMessage();
    }
  } else if (status.state === "stopping") {
    setButton("Finishing...", true);
    showMessage("Analyzing the last part of the lecture...");
  } else if (status.state === "done") {
    setButton("\u25CF Start Recording", false);
    showMessage("The live lecture has finished. You can start a new one.");
  } else if (status.state === "failed") {
    setButton("\u25CF Start Recording", false);
    showMessage("The live analysis stopped: " + status.error);
  }
  // the microphone can only be changed while nothing is recording
  select.disabled = !(canStart() && hasMicrophones);
  if (canStart() && !hasMicrophones) {
    document.getElementById("recordButton").disabled = true;
  }
  showElapsed();
}

function showLiveResults(data) {
  // the graphs and the transcript appear in place of the waiting texts
  document.getElementById("attentionChart").style.display = "";
  document.getElementById("attentionWaiting").style.display = "none";
  document.getElementById("featureChart").style.display = "";
  document.getElementById("featureWaiting").style.display = "none";
  if (data.transcript.length > 0) {
    document.getElementById("transcriptWaiting").style.display = "none";
  }

  drawAttention(data);     // results.js
  addNewTranscript(data);  // results.js
  updateFeatures(data);    // features.js
  showSpeakingRate(data);
}

// speaking rate of the newest window that has one (speakingPace is in words per minute)
function showSpeakingRate(data) {
  for (let i = data.features.length - 1; i >= 0; i--) {
    const pace = data.features[i].features.speakingPace;
    if (pace !== null && pace !== undefined) {
      document.getElementById("speakingRate").textContent = Math.round(pace);
      return;
    }
  }
}


// ---------- Elapsed time ----------

function showElapsed() {
  let seconds = elapsedSec;
  if (liveState === "running") {
    seconds += (Date.now() - elapsedAt) / 1000;    // keep ticking between two answers
  }
  document.getElementById("elapsedTime").textContent = formatTime(seconds);   // results.js
}

setInterval(showElapsed, 1000);


// ---------- Helpers ----------

// true when no lecture is recording, so a new one can start
function canStart() {
  return liveState === "idle" || liveState === "done" || liveState === "failed";
}

function setButton(text, disabled) {
  const button = document.getElementById("recordButton");
  button.textContent = text;
  button.disabled = disabled;
}

function showMessage(text) {
  const message = document.getElementById("liveMessage");
  message.textContent = text;
  message.style.display = "";
}

function hideMessage() {
  document.getElementById("liveMessage").style.display = "none";
}

// Empty the page before a new lecture, so the previous lecture's results disappear
function clearLecture() {
  if (attentionChart !== null) {           // results.js
    attentionChart.destroy();
    attentionChart = null;
  }
  if (featureChart !== null) {             // features.js
    featureChart.destroy();
    featureChart = null;
  }
  featureData = [];
  featureNames = [];
  currentFeature = null;
  document.getElementById("featureList").innerHTML = "";
  document.getElementById("featureTitle").textContent = "Features";

  for (const line of document.querySelectorAll("#transcript .line")) {
    line.remove();
  }
  shownSegments = 0;                       // results.js

  document.getElementById("attentionChart").style.display = "none";
  document.getElementById("attentionWaiting").style.display = "";
  document.getElementById("featureChart").style.display = "none";
  document.getElementById("featureWaiting").style.display = "";
  document.getElementById("transcriptWaiting").style.display = "";
  document.getElementById("speakingRate").textContent = "\u2013";
  elapsedSec = 0;
  showElapsed();
}


// ---------- When the page opens ----------

document.getElementById("recordButton").onclick = recordClicked;
loadMicrophones();

// if a live lecture is already running (for example, the page was reloaded), show it again
fetch("/api/live/status")
  .then(response => response.json())
  .then(status => {
    if (status.state === "starting" || status.state === "running" || status.state === "stopping") {
      startPolling();
    }
  });

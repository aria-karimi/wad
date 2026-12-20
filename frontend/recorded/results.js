// ---------- Getting the results ----------
// Recorded lecture: the results are already complete ("finished": true), so we ask once.
// Live lecture: results keep arriving, so we ask again every 2 seconds until "finished" is true.

const REFRESH_MS = 2000;

let attentionChart = null;  // Chart.js graph of the predicted attention
let shownSegments = 0;      // how many transcript lines are already on the page

function loadResults() {
  fetch("/api/live")
    .then(response => {
      if (!response.ok) {
        throw new Error("Failed to retrieve lecture results");
      }
      return response.json();
    })
    .then(data => {
      if (data.lectureID === null) {
        // nothing analyzed yet (for example, the page was opened before any upload)
        document.getElementById("filename").innerHTML =
          'No lecture has been analyzed yet. <a href="upload.html">Upload a lecture</a> first.';
        return;
      }
      showResults(data);
      if (!data.finished) {
        setTimeout(loadResults, REFRESH_MS);   // live lecture: ask again later
      }
    });
}

function showResults(data) {
  document.getElementById("filename").textContent = data.lectureID;
  setupAudio(data);
  drawAttention(data);
  addNewTranscript(data);
  updateFeatures(data);   // in features.js
}


// ---------- Helpers ----------

function windowLabel(index, windows) {
  const window = windows.find(w => w.windowIndex === index);
  return window ? `${window.startSec}s` : `Window ${index}`;
}

function formatTime(seconds) {
  const m = Math.floor(seconds / 60);
  const s = Math.floor(seconds % 60);

  return String(m).padStart(2, "0") + ":" +
         String(s).padStart(2, "0");
}


// ---------- Predicted Attention graph ----------

function drawAttention(data) {
  const labels = data.predictions.map(p => windowLabel(p.windowIndex, data.windows));
  const levels = data.predictions.map(p => p.attentionLevel);

  if (attentionChart === null) {
    attentionChart = new Chart(document.getElementById("attentionChart"), {
      type: "line",   //specifies the type of a chart  
      data: {
        labels: labels,  //x val
        datasets: [{ label: "Predicted attention", data: levels }]  //y val is data
      },
      options: {  //settings kind of  
        scales: { y: { min: 0, max: 1 } }
      }
    });
  } else {
    // live lecture: keep the same graph, just give it the new points
    attentionChart.data.labels = labels;
    attentionChart.data.datasets[0].data = levels;
    attentionChart.update("none");
  }
}


// ---------- Lecture Transcript ----------

function addNewTranscript(data) {
  const box = document.getElementById("transcript");

  // only the segments we have not shown yet
  const newSegments = data.transcript.slice(shownSegments);

  for (const seg of newSegments) {
    const line = document.createElement("p");
    line.className = "line";

    const time = document.createElement("span");
    time.className = "time";
    time.textContent = formatTime(seg.startSec);

    line.append(time, " ", seg.text);

    // clicking a line jumps the audio to that moment (recorded lectures)
    line.onclick = () => seekTo(seg.startSec);

    box.appendChild(line);
  }
  shownSegments = data.transcript.length;

  // live lecture: follow the newest line, like a chat
  if (!data.finished && newSegments.length > 0) {
    box.scrollTop = box.scrollHeight;
  }
}


// ---------- Audio player (recorded lectures) ----------

function setupAudio(data) {
  const player = document.getElementById("audioPlayer");
  const card = document.getElementById("audioCard");

  if (!data.hasAudio) {
    card.style.display = "none";    // live lecture: there is no file to play
    return;
  }
  card.style.display = "";
  if (!player.getAttribute("src")) {
    player.src = "/api/audio";      // load the file only once
  }
}

function seekTo(timeSec) {
  const player = document.getElementById("audioPlayer");
  if (!player.getAttribute("src")) {
    return;                         // no audio (live lecture)
  }
  player.currentTime = timeSec;
  player.play();
}


loadResults();
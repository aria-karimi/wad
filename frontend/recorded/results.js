// ---------- Getting the results ----------
// Recorded lecture: the results are already complete ("finished": true), so we ask once.
// Live lecture: results keep arriving, so we ask again every 2 seconds until "finished" is true.

const REFRESH_MS = 2000;

let attentionChart = null;  // Chart.js graph of the predicted attention
let shownSegments = 0;      // how many transcript lines are already on the page
let attentionStarts = [];   // start time (seconds) of every point on the attention graph
let topicLines = [];        // where the topic changes, as positions on the attention graph's x-axis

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
  return window ? formatTime(window.startSec) : `Window ${index}`;   // e.g. "12:30"
}

// where a window starts in the audio, in seconds
function windowStart(index, windows) {
  const window = windows.find(w => w.windowIndex === index);
  return window ? window.startSec : 0;
}

function formatTime(seconds) {
  const m = Math.floor(seconds / 60);
  const s = Math.floor(seconds % 60);

  return String(m).padStart(2, "0") + ":" +
         String(s).padStart(2, "0");
}


// Settings shared by both graphs (attention and features), so long lectures don't look cramped.
// onPointClick(i) runs when point number i is clicked.
function timeChartOptions(onPointClick) {
  return {
    onClick: (event, points) => {
      if (points.length > 0) {
        onPointClick(points[0].index);
      }
    },
    elements: { point: { radius: 0 } },                // no dots on the line
    interaction: { mode: "index", intersect: false },  // hovering anywhere above a time shows its value
    scales: {
      x: { ticks: { maxTicksLimit: 10, maxRotation: 0 } }   // at most 10 time labels, kept straight
    },
    plugins: {
      zoom: {                                          // from chartjs-plugin-zoom
        zoom: { wheel: { enabled: true }, pinch: { enabled: true }, mode: "x" },   // mouse wheel zooms in and out
        pan: { enabled: true, mode: "x" },             // drag to move left and right
        limits: { x: { min: "original", max: "original", minRange: 6 } }   // not past the lecture's start and end
      }
    }
  };
}


// ---------- Predicted Attention graph ----------

// Where a time (in seconds) falls on the graph's x-axis: point number i, plus how far it is
// towards the next point. For example 205s between the points at 200s and 210s gives i + 0.5.
function positionOf(timeSec) {
  let i = 0;
  while (i + 1 < attentionStarts.length && attentionStarts[i + 1] <= timeSec) {
    i++;
  }
  const next = attentionStarts[i + 1];
  if (next === undefined) {
    return i;
  }
  return i + (timeSec - attentionStarts[i]) / (next - attentionStarts[i]);
}

// Soft background colors for the topics (they repeat if there are more topics than colors)
const TOPIC_COLORS = ["rgba(106, 159, 163, 0.18)", "rgba(224, 122, 95, 0.15)",
                      "rgba(242, 204, 143, 0.30)", "rgba(129, 178, 154, 0.22)"];

// Where each topic begins and ends on the graph, in pixels (only the part that is visible)
function topicAreas(chart) {
  const area = chart.chartArea;
  const x = chart.scales.x;
  const starts = [0, ...topicLines];                           // where each topic begins
  const ends = [...topicLines, attentionStarts.length - 1];    // where each topic ends
  const areas = [];
  for (let t = 0; t < starts.length; t++) {
    const left = Math.max(x.getPixelForValue(starts[t]), area.left);    // stay inside the graph,
    const right = Math.min(x.getPixelForValue(ends[t]), area.right);    // also when zoomed in
    if (right > left) {
      areas.push({ topic: t, left: left, right: right });
    }
  }
  return areas;
}

// Our own small Chart.js plugin: colors the background of each topic and writes "Topic 1", "Topic 2"...
const topicPlugin = {
  id: "topics",
  beforeDatasetsDraw(chart) {          // before the line: the colors go behind it
    if (topicLines.length === 0) {
      return;                          // no topic changes found: nothing to color
    }
    const ctx = chart.ctx;
    const area = chart.chartArea;
    ctx.save();
    for (const a of topicAreas(chart)) {
      ctx.fillStyle = TOPIC_COLORS[a.topic % TOPIC_COLORS.length];
      ctx.fillRect(a.left, area.top, a.right - a.left, area.bottom - area.top);
    }
    ctx.restore();
  },
  afterDatasetsDraw(chart) {           // after the line: the names stay readable on top of it
    if (topicLines.length === 0) {
      return;
    }
    const ctx = chart.ctx;
    ctx.save();
    ctx.fillStyle = "#555555";
    ctx.font = "bold 12px Arial";
    for (const a of topicAreas(chart)) {
      if (a.right - a.left > 60) {     // only write the name if there is room for it
        ctx.fillText("Topic " + (a.topic + 1), a.left + 6, chart.chartArea.top + 14);
      }
    }
    ctx.restore();
  }
};


function drawAttention(data) {
  const labels = data.predictions.map(p => windowLabel(p.windowIndex, data.windows));
  const levels = data.predictions.map(p => p.attentionLevel);
  attentionStarts = data.predictions.map(p => windowStart(p.windowIndex, data.windows));
  topicLines = data.topicBoundaries.map(b => positionOf(b.timeSec));

  if (attentionChart === null) {
    // clicking a point jumps the audio to that moment, like the transcript lines
    const options = timeChartOptions(i => seekTo(attentionStarts[i]));
    options.scales.y = { min: 0, max: 1 };
    attentionChart = new Chart(document.getElementById("attentionChart"), {
      type: "line",   //specifies the type of a chart  
      data: {
        labels: labels,  //x val
        datasets: [{ label: "Predicted attention", data: levels }]  //y val is data
      },
      options: options,  //settings kind of
      plugins: [topicPlugin]   // colors the topics behind the line
    });
  } else {
    // live lecture: keep the same graph, just give it the new points
    attentionChart.data.labels = labels;
    attentionChart.data.datasets[0].data = levels;
    attentionChart.update("none");   // also redraws the topic colors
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
  if (player === null || !player.getAttribute("src")) {
    return;                         // no audio (live lecture)
  }
  player.currentTime = timeSec;
  player.play();
}


// the live page (live.js) asks for the results itself, only after Start Recording
if (!window.LIVE_PAGE) {
  loadResults();
}
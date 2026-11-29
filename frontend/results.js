const lectureResults = fetch("/api/live")
  .then(response => {
    if (!response.ok) {
      throw new Error("Failed to retrieve lecture results");
    }
    return response.json();
  });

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

lectureResults.then(data => {
  document.getElementById("filename").textContent = data.lectureID;

  new Chart(document.getElementById("attentionChart"), {
    type: "line",
    data: {
      labels: data.predictions.map(
        p => windowLabel(p.windowIndex, data.windows)
      ),
      datasets: [{
        label: "Predicted attention",
        data: data.predictions.map(p => p.attentionLevel)
      }]
    },
    options: {
      scales: { y: { min: 0, max: 1 } }
    }
  });

  const box = document.getElementById("transcript");

  for (const seg of data.transcript) {
    const line = document.createElement("p");
    line.className = "line";

    const time = document.createElement("span");
    time.className = "time";
    time.textContent = formatTime(seg.startSec);

    line.append(time, " ", seg.text);
    box.appendChild(line);
  }
});
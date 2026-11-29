fetch("attention.json")
  .then(response => response.json())
  .then(data => {
    const times = data.map(w => w.windowIndex * 10 + "s");   // ["0s", "10s", "20s", "30s"]
    const levels = data.map(w => w.attentionLevel);          // [null, 1, 0.5, 0]

    new Chart(document.getElementById("attentionChart"), {
      type: "line",
      data: {
        labels: times,
        datasets: [{ label: "Predicted attention", data: levels }]
      },
      options: {
        scales: { y: { min: 0, max: 1 } }
      }
    });
  });
// turns seconds into "mm:ss", e.g. 75 -> "01:15"
function formatTime(seconds) {
  const m = Math.floor(seconds / 60);
  const s = Math.floor(seconds % 60);
  return String(m).padStart(2, "0") + ":" + String(s).padStart(2, "0");
}

fetch("transcript.json")
  .then(response => response.json())
  .then(segments => {
    const box = document.getElementById("transcript");
    for (const seg of segments) {
      box.innerHTML += '<p class="line">'
                     + '<span class="time">' + formatTime(seg.startSec) + '</span> '
                     + seg.text
                     + '</p>';
    }
  });
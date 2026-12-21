// ---------- Delivery and Content: one graph that changes when you click a feature ----------
// The list of features is NOT written by hand. It is built from the feature names that
// arrive in the data, so features added or removed by the pipeline show up automatically.

let featureData = [];    // Feature windows received from the API
let featureChart = null; // Current Chart.js instance
let audioWindows = [];   // Audio window timestamps
let featureNames = [];   // every feature name found in the data
let currentFeature = null;   // the feature that is selected right now

// Turns a feature name into a title: "speakingPace" -> "Speaking Pace"
function featureTitle(name) {
  const spaced = name.replace(/([A-Z])/g, " $1");
  return spaced.charAt(0).toUpperCase() + spaced.slice(1);
}

// Every feature name that appears in any window, in the order they first appear
function findFeatureNames(windows) {
  const names = [];
  for (const w of windows) {
    for (const name in w.features) {
      if (!names.includes(name)) {
        names.push(name);
      }
    }
  }
  return names;
}

// 1. Called by results.js every time new results arrive.
function updateFeatures(data) {
  const isNew = data.features.length !== featureData.length;
  featureData = data.features;
  audioWindows = data.windows;

  // rebuild the clickable list only if the set of feature names changed
  const names = findFeatureNames(featureData);
  if (names.join() !== featureNames.join()) {
    featureNames = names;
    buildFeatureList();
  }

  if (featureNames.length === 0) {
    return;                          // nothing to draw yet
  }

  // redraw when new windows arrived, or when there is no graph yet
  let needsDraw = isNew || featureChart === null;

  // keep the selected feature; pick the first one if there is none (or it was removed)
  if (currentFeature === null || !featureNames.includes(currentFeature)) {
    currentFeature = featureNames[0];
    needsDraw = true;
  }

  if (needsDraw) {
    showFeature(currentFeature);
  } else {
    // the list was rebuilt, so put the highlight back on the selected feature
    document.getElementById("feature-" + currentFeature).classList.add("selected");
  }
}

// Makes one clickable line per feature name, inside <div id="featureList">
function buildFeatureList() {
  const list = document.getElementById("featureList");
  list.innerHTML = "";

  for (const name of featureNames) {
    const item = document.createElement("p");
    item.className = "feature";
    item.id = "feature-" + name;
    item.textContent = featureTitle(name);
    item.onclick = () => showFeature(name);
    list.appendChild(item);
  }
}

// 2. Runs when you click a feature in the list
function showFeature(name) {
  currentFeature = name;

  // the x-axis (times) and y-axis (this feature's value in every window)
  const times = featureData.map(w => windowLabel(w.windowIndex, audioWindows));
  const values = featureData.map(w => w.features[name] ?? null);

  // change the title above the graph
  document.getElementById("featureTitle").textContent = featureTitle(name);

  // move the teal highlight to the clicked feature
  const items = document.getElementsByClassName("feature");
  for (const item of items) {
    item.classList.remove("selected");
  }
  document.getElementById("feature-" + name).classList.add("selected");

  // remove the old graph (if there is one) and draw the new one
  if (featureChart !== null) {
    featureChart.destroy();
  }
  featureChart = new Chart(document.getElementById("featureChart"), {
    type: "line",
    data: {
      labels: times,
      datasets: [{ label: featureTitle(name), data: values }]
    },
    // same zoom and tidy time axis as the attention graph (results.js);
    // clicking a point jumps the audio to that moment
    options: timeChartOptions(i => seekTo(windowStart(featureData[i].windowIndex, audioWindows)))
  });
}

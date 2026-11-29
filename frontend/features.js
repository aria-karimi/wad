// ---------- Delivery and Content: one graph that changes when you click a feature ----------

// The nice names shown above the graph, for each feature name in the JSON
const featureTitles = {
  speakingPace: "Speaking Rate",
  pauseCount: "Pausing",
  pitchVariation: "Pitch Variation",
  loudnessVariation: "Loudness Variation",
  lexicalNovelty: "Lexical Novelty",
  averageSentenceLength: "Sentence Length",
  semanticShift: "Semantic Change",
  questionCount: "Questions"
};

let featureData = [];    // Feature windows received from the API
let featureChart = null; // Current Chart.js instance
let audioWindows = [];   // Audio window timestamps

// THIS SECTION IS COMMENTED OUT TO AVOID STATIC FETCHING OF FEATURES.JSON.
// // 1. Read the data once, when the page opens, then show the first feature
// fetch("features.json")
//   .then(response => response.json())
//   .then(data => {
//     featureData = data;
//     showFeature("speakingRate", document.getElementById("speakingRate"));
//   });

lectureResults.then(data => {
  featureData = data.features;
  audioWindows = data.windows;

  showFeature(
    "speakingPace",
    document.getElementById("speakingPace")
  );
});

// 2. Runs when you click a feature in the list (see the onclick in the HTML)
function showFeature(name, element) {

  // the x-axis (times) and y-axis (this feature's value in every window)
  const times = featureData.map(w => windowLabel(w.windowIndex, audioWindows));
  const values = featureData.map(w => w.features[name] ?? null);

  // change the title above the graph
  document.getElementById("featureTitle").innerHTML = featureTitles[name];

  // move the teal highlight to the clicked feature
  const items = document.getElementsByClassName("feature");
  for (const item of items) {
    item.classList.remove("selected");
  }
  element.classList.add("selected");

  // remove the old graph (if there is one) and draw the new one
  if (featureChart !== null) {
    featureChart.destroy();
  }
  featureChart = new Chart(document.getElementById("featureChart"), {
    type: "line",
    data: {
      labels: times,
      datasets: [{ label: featureTitles[name], data: values }]
    }
  });
}

// ---------- Delivery and Content: one graph that changes when you click a feature ----------

// The nice names shown above the graph, for each feature name in the JSON
const featureTitles = {
  speakingRate: "Speaking Rate",
  pausing: "Pausing",
  pitchVariation: "Pitch Variation",
  loudnessVariation: "Loudness Variation",
  lexicalNovelty: "Lexical Novelty",
  sentenceLength: "Sentence Length",
  semanticChange: "Semantic Change",
  questions: "Questions"
};

let featureData = [];     // will hold the list of windows from features.json
let featureChart = null;  // will hold the graph, so we can remove it before drawing a new one

// 1. Read the data once, when the page opens, then show the first feature
fetch("features.json")
  .then(response => response.json())
  .then(data => {
    featureData = data;
    showFeature("speakingRate", document.getElementById("speakingRate"));
  });

// 2. Runs when you click a feature in the list (see the onclick in the HTML)
function showFeature(name, element) {

  // the x-axis (times) and y-axis (this feature's value in every window)
  const times = featureData.map(w => w.windowIndex * 10 + "s");
  const values = featureData.map(w => w.features[name]);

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

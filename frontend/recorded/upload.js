const AUDIO_TYPES = [".wav", ".mp3", ".flac", ".ogg"];
var selectedFile = null;        //user has not selected a file in beginning

const fileInput = document.getElementById("fileInput");
const dropzone = document.getElementById("dropzone");

//using button to upload a file
function chooseFile() {
  fileInput.click();            // opens the normal "Open file" window
}

fileInput.onchange = () => {
  if (fileInput.files.length > 0) {
    selectLecture(fileInput.files[0]);
  }
};

//using drag and drop to upload a file

dropzone.ondragover = (event) => {
  event.preventDefault();       // without this the browser would open the file itself
  dropzone.classList.add("dragging");
};

dropzone.ondragleave = () => dropzone.classList.remove("dragging");

dropzone.ondrop = (event) => {
  event.preventDefault();
  dropzone.classList.remove("dragging");
  if (event.dataTransfer.files.length > 0) {
    selectLecture(event.dataTransfer.files[0]);
  }
};

function selectLecture(file) {
  const ending = file.name.slice(file.name.lastIndexOf(".")).toLowerCase();
  if (!AUDIO_TYPES.includes(ending)) {
    showMessage("Please choose an audio file (.wav, .mp3, .flac or .ogg).");
    return;
  }
  selectedFile = file;
  showMessage("");
  document.getElementById("fileName").textContent = file.name;
  document.getElementById("fileStatus").textContent = "Ready to analyze";
  document.getElementById("fileRow").style.display = "";
  document.getElementById("analyzeButton").disabled = false;
}

function removeFile() {
  selectedFile = null;
  fileInput.value = "";
  document.getElementById("fileRow").style.display = "none";
  document.getElementById("analyzeButton").disabled = true;
}


// ---------- Analyzing ----------

function startAnalysis() {
  if (selectedFile === null) {
    return;
  }
  setBusy(true);
  setStatus("Uploading...", 0);

  // 1. send the file to the server (the file is the body, its name goes in the address)
  fetch("/api/upload?filename=" + encodeURIComponent(selectedFile.name), {
    method: "POST",
    body: selectedFile
  })
    .then(response => response.json().then(data => ({ ok: response.ok, data: data })))
    .then(answer => {
      if (!answer.ok) {
        throw new Error(answer.data.detail || "The upload failed.");
      }
      // 2. ask the server to start the analysis; it answers right away
      setStatus("Analyzing... 0%", 0);
      return fetch("/api/analyze?filename=" + encodeURIComponent(selectedFile.name), { method: "POST" });
    })
    .then(response => response.json().then(data => ({ ok: response.ok, data: data })))
    .then(answer => {
      if (!answer.ok) {
        throw new Error(answer.data.detail || "The analysis failed.");
      }
      // 3. ask every second how far it is
      checkProgress();
    })
    .catch(error => {
      setBusy(false);
      setStatus("Ready to analyze", 0);
      showMessage(error.message);
    });
}


// asks the server how far the analysis is, updates the bar, and asks again a second later
function checkProgress() {
  fetch("/api/status")
    .then(response => response.json())
    .then(status => {
      if (status.state === "done") {
        window.location.href = "recorded.html";     // finished: show the results
      } else if (status.state === "failed") {
        setBusy(false);
        setStatus("Ready to analyze", 0);
        showMessage("The analysis failed: " + status.error);
      } else {
        setStatus("Analyzing... " + status.percent + "%", status.percent);
        setTimeout(checkProgress, 1000);
      }
    })
    .catch(() => setTimeout(checkProgress, 1000));  // server busy for a moment: try again
}


// ---------- Small helpers ----------

function setBusy(busy) {
  document.getElementById("analyzeButton").disabled = busy;
  document.getElementById("removeButton").style.display = busy ? "none" : "";
  document.getElementById("progressBar").style.display = busy ? "" : "none";
}

function setStatus(text, percent) {
  document.getElementById("fileStatus").textContent = text;
  document.getElementById("progressFill").style.width = percent + "%";
}

function showMessage(text) {
  document.getElementById("message").textContent = text;
}
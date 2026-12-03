# WAD data collection

Run these commands from the repository root with Python 3.11 or newer. The collection server runs independently of the lecture analysis pipeline.

```bash
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m dataCollection.run selfCaught
# Or, for a different session
python -m dataCollection.run prompted
```

Run one command per lecture session. Keep the process running through recorder finalization and report delivery. The default local address is `http://127.0.0.1:8000`. Use a fresh process for the next lecture.

## Run a session

1. **Administrator.** Open the administrator link printed in the terminal. Point your HTTPS tunnel at the local address and make sure it forwards WebSockets and HTTP requests, including audio uploads. Enter the tunnel’s HTTPS origin in **Public application URL** and select **Generate QR codes**. Show participants only the participant QR code. Give the protected recorder link or QR code to the recorder operator privately. The admin and recorder credentials are separate and change on every run.
2. **Recorder.** On the recording phone, open the protected link in a regular browser tab and select **Enable microphone**. Grant permission. Confirm the storage check, clock estimate and ready status. Leave this tab in the foreground, keep the phone powered and screen awake, and avoid phone calls or switching apps during capture.
3. **Participants.** Scan the participant QR code, read the information and consent, then wait. Use the same browser and site throughout the session. In self-caught mode, tap **I noticed I was distracted** each time you realize you weren’t paying attention. In prompted mode, leave the page visible. The screen briefly turns amber when a question appears, with a short vibration on supported phones if enabled. Answer each prompt about how focused you were just before it appeared. Unanswered prompts can be left blank.
4. **Administrator.** Verify readiness and participant connections, then select **Start session**. Wait for **recording** before beginning the lecture. Select **Stop session** at the end. If the recorder disconnects, leave its tab open. It continues capturing locally and will finalize when it receives the stop after reconnecting. Use **Emergency stop** on the phone if it cannot reconnect. If the original recorder page has been closed or reloaded, confirm the interruption on the reconnected phone only after checking that the original page has stopped.
5. **Recorder.** Keep the tab open until **Audio upload** reads **Complete**. The phone saves each chunk before uploading it. The server checks each upload block’s SHA-256 and byte offset before saving it. If the connection drops, upload resumes from the last byte saved by the server. Check that the laptop's audio plays. The phone still holds the full recording and timing JSON under **Local recordings**. Download them if the upload is incomplete, and keep the phone's copies until you verify the laptop's files.
6. **Administrator.** Check that the dashboard is finished and give disconnected participants time to reconnect and deliver queued reports. If a participant still sees a storage or delivery error, use **Save pending data** on their device and retain the JSON securely with the session for reconciliation. Then stop the server with Ctrl+C.

## Configuration

| Section | Settings |
| --- | --- |
| `server` | `host` and `port` select the Uvicorn listening address. `publicUrl` prefills the QR form and can be overridden there for a test or a different tunnel. |
| `connection` | `heartbeatIntervalSec` controls liveness checks. `reconnectIntervalSec` controls reconnect and storage retry delays. |
| `synchronization` | `samples` is the number of timestamp exchanges in a batch. `intervalSec` is the delay between batches. Clients also synchronize on initial connection and reconnection. |
| `recording` | `format` selects `"compressed"` (the default) or `"pcm"` (48 kHz mono, 32-bit float). `audioBitrate` sets the compressed bitrate target. `chunkIntervalSec` requests how often the browser delivers data. `expectedDurationMin` sizes the phone’s storage check. `uploadBlockBytes` limits each audio request. |
| `prompted` | `minimumIntervalSec` spaces prompts for each participant. `participantsPerPrompt` is the group size. `averagePromptIntervalMin` is the mean exponential wait between system-wide events when enough people are eligible. `responseTimeoutSec` is the response window from display and also the maximum delivery window from dispatch. `vibrateOnPrompt` enables a short vibration on supported browsers. |
| `selfCaught` | `minimumIntervalSec` sets the wait between distraction taps for each participant. The button is disabled during that wait. |

The dashboard’s **Collection settings** form changes the active mode’s settings for the current session. Apply changes before or during recording. An already issued prompt keeps its original response window, and a tap already made keeps its original cooldown. Offline participants use their last settings until they reconnect. The next session starts from `config.toml`.

The target rate needs a full prompt group and enough participants to cover its cooldown. With the defaults, three people per prompt × 120 seconds ÷ 30 seconds between events gives 12 people. This is advisory. You can start with fewer, reduce **Participants per prompt** on the dashboard, or let the scheduler wait for eligible participants. The per-person cooldown applies in all cases.

PCM mode checks capture with a short, temporary probe using the browser's AudioWorklet API. The browser resamples the microphone input to 48 kHz and mixes it to mono as needed. The phone saves PCM chunks in IndexedDB before uploading them. The server finalizes `audio.wav` when all chunks arrive, and the phone exports the same WAV file from its local chunks. PCM uses about 691 MB per hour and 1.54 Mbps before overhead. The default one-hour storage check requires about 1.38 GB free.

## Session files and timing

Each run creates a directory named by UTC date, time and a random suffix.

| File | Contents |
| --- | --- |
| `session.json` | Session ID, mode, collection settings and when they changed, audio start and end estimates and their uncertainty, microphone settings, reporting cutoff and recording outcome. Actual recording interruptions are included when detected. |
| `reports.csv` | One row per accepted report, with event ID, pseudonymous participant ID, value, estimated audio-relative time and timing uncertainty. |
| `audio.partial` or `audio.<ext>` | Audio received so far. The server uses the final filename once all recorded bytes arrive and recording has stopped. |

Times ending in `Ms` use milliseconds. The server uses a monotonic timeline. Participant and recorder browsers estimate their offsets from the median of up to three low-RTT samples. Each browser uses its last estimate while offline and synchronizes again on reconnect. `timingUncertaintyMs` combines the uncertainty estimates for the report clock and audio start. Network asymmetry, clock drift, and browser scheduling can add error.

In self-caught sessions, each accepted tap writes one `0.0` row. `audioRelativeMs` estimates when the participant noticed the distraction, relative to audio start. Unreported periods have unknown attention.

For prompted reports, `audioRelativeMs` refers to the first prompt display, observed at the browser’s rendering callback. Only answered prompts produce rows. Participant counts, connections, and prompt outcomes are available live. Use `reportingEndRelativeMs` from `session.json` to identify offline reports captured after the experiment ended. A null cutoff means the server could not establish one.

The recorder estimates audio start at the midpoint between requesting capture and receiving the start notification. In PCM mode, the notification is sent when the audio worklet receives its first block of samples. The start uncertainty includes half that interval plus the recorder’s clock uncertainty. Use decoded timestamps or sample positions to locate events in the audio. The phone’s timing JSON retains its start and end estimates for manual recovery.

## Pre-experiment rehearsal

- Use the exact recorder phone, browser, microphone setup, HTTPS origin and network planned for the experiment. Keep that origin accessible through export because IndexedDB storage belongs to the origin and browser profile.
- Test both modes with separate sessions. In prompted mode, have participants join and keep the page visible. Select **Preview visual cue** under **Prompts** before starting and confirm the amber highlight on their phones. The preview creates no prompts or reports. Verify consent, repeated distraction taps, prompt expiry, and that stopping closes participant reporting. Test reconnecting after an offline tap and check the CSV contains it exactly once.
- With capture running, briefly disconnect the recorder. Check that the local chunk count increases and the laptop audio upload resumes after reconnecting. Test administrator stop and emergency stop in separate rehearsal runs. Re-open the recorder page after finalization and verify the phone downloads.
- Use the planned browser for a full-length recording. Check screen sleep, power, storage, interruptions, audio playback and the decoded duration. Background tabs, phone calls, low power, browser storage eviction and OS suspension can interrupt capture. Wake lock and persistent-storage requests can fail. A reload or force-close ends live capture, and a partial container may need remuxing. Queued participant events survive a reload if site storage survives and the page can load again.
- Measure end-to-end alignment in rehearsal. Film the participant screen and a sharp audible marker such as a visible clap with a high-frame-rate reference camera. In the lecture recording locate the clap onset. Compare the screen-to-clap time in the reference video with the report or prompt’s `audioRelativeMs` minus the clap’s decoded audio time. Repeat near the start and end across representative phones and network conditions. Record the observed error and reference-camera resolution against the preliminary 100 ms target.

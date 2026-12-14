# WAD data collection

Run these commands from the repository root with Python 3.11 or newer. The collection server runs independently of the lecture analysis pipeline.

```bash
source .venv/bin/activate
python -m pip install -r dataCollection/requirements.txt
python -m dataCollection.auth set alice
python -m dataCollection.run
```

Replace `alice` with your username. Open [the administrator page](http://127.0.0.1:8000/admin) and log in. On later runs, just activate the environment and run `python -m dataCollection.run`. Keep one server process running between lectures. Different administrators can collect lectures simultaneously, with one active session per account.

## Administrator accounts

Run these commands from the repository root as the operating system user that runs WAD.

| Action | Command |
| --- | --- |
| Create an account or change its password | `python -m dataCollection.auth set alice` |
| Add a second administrator | `python -m dataCollection.auth set bob` |
| List administrators | `python -m dataCollection.auth list` |
| Revoke an account | `python -m dataCollection.auth remove bob` |

The command prompts twice for a password of at least 15 characters. Use a different username for each administrator who needs to run a simultaneous lecture. There is no default account. The private file `dataCollection/admins.json` stores usernames and Argon2id hashes. Password resets and removals invalidate that account's existing logins. No restart is needed. **Log out** ends the browser login and leaves any ongoing lecture running.

The server limits each username and client address to five failed or pending logins per minute. Logins expire after 12 hours by default. The cookie is HttpOnly, SameSite Strict and marked Secure for HTTPS. Plain HTTP is for loopback testing only.

## Before opening access

- Use a separate account for local tests. On the VPS, first set the paths below, then create real accounts there before opening public access. Store the private files and recordings outside the checkout on persistent storage, for example under `/var/lib/wad/`. Keep backups private. Never place them under `frontend/`.
- The public origin is `https://wad.ariakarimi.dev`. Open [the administrator page](https://wad.ariakarimi.dev/admin). If the domain changes, update `server.publicUrl`, restart between lectures and replace any printed participant QR codes.
- On the OVHcloud VPS, keep Uvicorn bound to loopback. Cloudflare Tunnel should forward HTTPS and WebSockets (`/ws`) to the same server. Keep Uvicorn's proxy trust limited to the local tunnel connector. The join limiter uses the client address resolved by Uvicorn. Check that distinct external networks reach it as distinct addresses. See [Cloudflare request headers](https://developers.cloudflare.com/fundamentals/reference/http-headers/) and [Uvicorn proxy settings](https://www.uvicorn.org/settings/#http). Allow the configured upload block size and avoid caching the HTML and scripts across releases.
- Use one server process and one worker. Logins, active sessions, reconnect tokens and rate limits live in memory. Avoid restarting the server during a lecture or while uploads are pending. Rehearse on the actual phones before collecting data.

## Manage simultaneous lectures

- **Sessions** opens after login and refreshes every five seconds while visible. All administrators can see each active lecture’s owner, lecturer ID (once started), mode, state, connected participant count and report count. Only your own row has **Manage**.
- **Dashboard** opens when you create or manage a session. Only its owner can access live details, see its join code, generate private invitations, change settings, preview prompts, start, stop or cancel it. A waiting or stopping session still counts toward the one-session limit. Once it finishes, you can create the next one while the previous upload continues.
- **Recordings** lets all administrators download finished lectures. Only the owner can cancel uploads, restore audio or delete the lecture.

Ownership follows the username. Closing the dashboard, logging out or losing a connection leaves the lecture running. Log in with the same account on any device and select **Manage** to return. Other accounts cannot take over. Keep the owner's account available until the lecture ends. The recorder can still use **Emergency stop**.

Each lecture needs a separate recorder. Recorder and observer invitations are private to the lecture. Each contains the session ID and an access token after `#`. Keep these links off the shared screen.

To create a waiting session at server startup, use `python -m dataCollection.run prompted --owner alice` or substitute `selfCaught`. With only one registered admin, the owner is optional. The usual `python -m dataCollection.run` starts with no sessions.

## Participant access

Use [wad.ariakarimi.dev](https://wad.ariakarimi.dev) for every lecture. The [permanent QR code](https://wad.ariakarimi.dev/participant.svg) opens that same page. Select the QR image in the dashboard to download it. Print it once and reuse it across administrators and collection modes. The page asks for a six-digit code even when only one lecture is open. It never lists sessions.

Select **Show QR code** on the dashboard or open `/qr` on the public site to project the participant QR code. It uses `server.publicUrl` and shows no session details.

The server generates a random code when a session is created. Codes are unique among open lectures. Share all six digits, including any leading zeros. A code works while the session is waiting, starting or recording. Cancellation, stop and emergency stop close admission. The server limits failed entries to 10 per client IP and 300 overall in a rolling minute. Successful joins and reconnects do not count as failures. People on the same Wi-Fi may share a limit.

The code is sent in the initial WebSocket message. After admission the tab keeps a separate session credential in session storage. Refreshing or reconnecting in that tab uses the credential, including for queued reports after stop. The participant URL stays unchanged. Keep using the same browser profile and site so the random participant ID in local storage persists across lectures. Admission alone does not register a participant. Each new lecture requires consent.

After the lecture, select **Join another session** to return to the code form. The button waits for outstanding submissions to finish retrying. Keep the tab open during delivery. If the session is unavailable or a report was rejected, use **Save pending data** for recovery. Switching sessions leaves unsent reports tagged with their original session and participant.

## Run a session

1. **Administrator.** On **Sessions**, choose **Self-caught** or **Prompted** under **New session** and select **Create session**. The dashboard automatically displays the permanent participant QR and the lecture's join code. Show these to the class. Under **Private invitations**, confirm the public URL and select **Generate recorder QR code**. Give it privately to the recorder operator.
2. **Recorder.** On the recording phone, open the protected link in a regular browser tab and select **Enable microphone**. Grant permission. Confirm the storage check, clock estimate and ready status. Leave this tab in the foreground, keep the phone powered and screen awake, and avoid phone calls or switching apps during capture.
3. **Participants.** Open the shared page or scan the permanent QR, enter the six-digit code and select **Join Session**. Read the study information and consent if you wish to participate, then wait. In self-caught mode, tap **I noticed I was distracted** each time you realize you weren’t paying attention. In prompted mode, leave the page visible. The screen briefly turns amber when a question appears, with a short vibration on supported phones if enabled. Answer each prompt about how focused you were just before it appeared. Unanswered prompts can be left blank.
4. **Administrator.** Enter the **Lecturer ID**. Expand **Optional lecture information** to enter a course ID, lecture topic, lecture type, estimated attendance or session notes. Any or all of these can be left blank. Verify readiness and participant connections, then select **Start session**. Use the same ID whenever the same lecturer teaches. Wait for **recording** before beginning the lecture. Select **Stop session** at the end. If the recorder disconnects, leave its tab open. It continues capturing locally and will finalize when it receives the stop after reconnecting. Use **Emergency stop** on the phone if it cannot reconnect. If the original recorder page has been closed or reloaded, confirm the interruption on the reconnected phone only after checking that the original page has stopped.
5. **Recorder.** Keep the tab open until **Audio upload** reads **Complete**. The phone saves each chunk before uploading it. The server checks each upload block’s SHA-256 and byte offset before saving it. If the connection drops, upload resumes from the last byte saved by the server. Check that the server's audio plays. The phone still holds the full recording and timing JSON under **Local recordings**. Download them if the upload is incomplete, and keep the phone's copies until you verify the server's files.
6. **Administrator.** Once the dashboard shows **finished**, open **Sessions**, choose a mode under **New session** and select **Create session** for the next lecture. Share the new six-digit code and generate fresh private invitations for the recorder and any observers. Existing pages can still send queued reports and audio for the previous lecture. Keep the recorder’s previous page open until its upload completes before reloading it for the next lecture. If a participant still sees a storage or delivery error, use **Save pending data** on their device and retain the JSON securely with the session for reconciliation. Stop the server with Ctrl+C only after every lecture and its uploads have finished.

### Recorder upload controls

Audio capture and upload run independently. The recorder saves audio in this browser before transferring it. Keep the tab open during capture. Refreshing the page stops the microphone.

- **Pause upload** keeps the partial file on the server while the phone continues to record. **Resume upload** checks the server offset and sends the remaining audio. You can finish the lecture while paused and resume in the same recorder tab within the upload period.
- **Retry upload** immediately retries a stalled transfer. Temporary network failures also retry automatically.
- **Cancel upload** permanently ends the phone transfer after confirmation. The phone keeps recording locally. If offline, keep the page open until cancellation reaches the server. Once confirmed, the server discards the partial audio.

If the upload fails or you cancel it, open **Local recordings** on the recorder device after capture stops. Select the session and use both **Download audio** and **Download timing JSON**. Keep the files and browser storage until the restored audio plays correctly and you have verified your backup.

### Cancellation and recovery

- **Cancel session** is available only while waiting. Confirm to disconnect everyone, release the prepared microphone on connected phones and return to **Sessions**. Other lectures continue independently. Waiting sessions create no recording files. A registered observer remains in the separate registry.
- **Start session** creates the lecture folder after validating the lecturer and recorder. The dashboard shows free server storage and warns below twice the expected recording size. After starting, use **Stop session** to preserve collected data.
- After finishing, keep existing tabs open until uploads and queued reports are confirmed. By default the server keeps the session available for these retries for 24 hours. New audio bytes extend that period. Expiry ends any unfinished phone upload, including a paused one, and discards its partial file. Completed files and lecture logs remain on disk.
- After a server restart, waiting rooms disappear. On startup, the server marks recordings left in `starting`, `recording` or `stopping` as finished with `recordingOutcome` set to `interrupted`. The server marks unfinished uploads as failed, removes partial files and keeps the logs and finalized audio. Previous session credentials, numeric codes and private invitations expire on restart. The permanent participant URL and QR remain the same. Use **Emergency stop** if the phone is still recording, then export the phone audio and timing JSON under **Local recordings** and any participant **Save pending data** files.

## Download, recover and delete recordings

Open **Recordings** in the admin panel, including when no lecture is active. Choose **Refresh** after a phone finishes uploading or late reports arrive. The list reads the configured recording directory and includes earlier lectures. Times are UTC. Participant counts use registered participants where available. Older lectures show the number of distinct people who submitted reports.

- **Full ZIP** includes the finalized audio, `session.json` and the available reports, prompts and connections CSV files. The ZIP preserves the original session directory and filenames, including audio exported from the phone.
- **Data only** omits audio. This is available after the session finishes, even while an upload is pending.

The server streams each ZIP on demand. It leaves the recording directory intact and excludes the admin and observer registries. Wait for the upload and queued reports before taking your final copy. Extract the ZIP into your local recordings directory and check for an existing folder with the same session ID before replacing files.

To recover a finished lecture, sign in as its owner.

1. If the phone is unavailable and the transfer is still pending, uploading or paused, choose **Cancel upload** and confirm. This discards the server's partial file and prevents the phone from resuming. Leave a working transfer alone.
2. For a failed upload, choose **Upload audio**, select the original audio exported from the matching phone session and confirm the filename and session ID. Keep the timing JSON separately. Leave the admin tab open until the upload completes.
3. The server checks each block, the audio header and the recorded byte count when available. It saves the complete file as `audio.<ext>` in the session directory. Download the **Full ZIP** and verify playback and duration. Uploading audio preserves the reports and any interruption recorded in the session metadata.

A failed manual transfer can be restarted by selecting the file again. If the browser disappears mid-transfer, use **Refresh** and **Cancel upload** or wait for the server to discard the inactive transfer (five minutes by default).

Only the recording owner can choose **Delete** and confirm permanent removal of the lecture's server folder. The button appears after the session finishes and no upload or log write is pending. If someone is downloading the lecture, wait for the download to finish before deleting it. Deleting a recording ends late report delivery for that session. It leaves downloaded copies and the recorder phone's backup untouched.

## Observers

Use **Observers** in the admin panel for people who need the same ID across lectures and devices. Skip this section if there are no observers.

1. Set **Public application URL** under **Private invitations**. Expand **Observers** and choose **Register new** once per person. Enter a unique name and select **Register**.
2. Select the registered observer, choose **Generate QR code** and privately show that code to that person. Anyone with the link can join as that observer during this lecture. The status changes to **Connected** after consent. Repeat for each observer.
3. For the next lecture select the same name and generate a new code. The old link expires when reporting stops. Keep the original tab open until any queued answers have been delivered.

The server keeps names and permanent UUIDs in the private, gitignored `dataCollection/observers.json`. Keep this file separate from exported recordings and back it up privately when moving servers. Each session's `observerIds` in `session.json` lists only observers who consented. Match these IDs to `participantId` in the CSV files. Observers follow the same schedule and reporting process as everyone else. Their personal link leaves the regular participant ID in their browser untouched.

## Configuration

| Section | Settings |
| --- | --- |
| `server` | `host` and `port` select the Uvicorn listening address. `publicUrl` sets the trusted HTTPS origin, the permanent participant QR destination and the default URL for private invitations. |
| `storage` | `recordingsPath`, `observersPath` and `adminsPath` are absolute or relative to `dataCollection/`. `retentionHours` controls how long finished sessions stay in memory. |
| `admin` | `loginHours` sets the lifetime of an administrator login. |
| `connection` | `heartbeatIntervalSec` controls liveness checks. `reconnectIntervalSec` controls reconnect and storage retry delays. |
| `synchronization` | `samples` is the number of timestamp exchanges in a batch. `intervalSec` is the delay between batches. Clients also synchronize on initial connection and reconnection. |
| `recording` | `format` selects `"compressed"` or `"pcm"` (the default, 48 kHz mono, 32-bit float). `audioBitrate` sets the compressed bitrate target. `chunkIntervalSec` requests how often the browser delivers data. `expectedDurationMin` sizes the phone’s storage check. `uploadBlockBytes` limits each audio request. |
| `prompted` | `minimumIntervalSec` spaces prompts for each participant. `participantsPerPrompt` is the group size. `averagePromptIntervalMin` is the mean exponential wait between system-wide events when enough people are eligible. `responseTimeoutSec` is the response window from display and also the maximum delivery window from dispatch. `vibrateOnPrompt` enables a short vibration on supported browsers. |
| `selfCaught` | `minimumIntervalSec` sets the wait between distraction taps for each participant. The button is disabled during that wait. |

The dashboard’s **Collection settings** form changes the active mode’s settings for the current session. Apply changes before or during recording. An already issued prompt keeps its original response window, and a tap already made keeps its original cooldown. Offline participants use their last settings until they reconnect. The next session starts from `config.toml`.

The target rate needs a full prompt group and enough participants to cover its cooldown. For example, three people per prompt × 120 seconds ÷ 30 seconds between events gives 12 people. This is advisory. You can start with fewer, reduce **Participants per prompt** on the dashboard, or let the scheduler wait for eligible participants. The per-person cooldown applies in all cases.

PCM mode checks capture with a short, temporary probe using the browser's AudioWorklet API. The browser resamples the microphone input to 48 kHz and mixes it to mono as needed. The phone saves PCM chunks in IndexedDB before uploading them. The server finalizes `audio.wav` when all chunks arrive, and the phone exports the same WAV file from its local chunks. PCM uses about 691 MB per hour and 1.54 Mbps before overhead. The default one-hour storage check requires about 1.38 GB free.

## Session files and timing

Each started lecture creates a directory named by UTC date, time and a random suffix.

| File | Contents |
| --- | --- |
| `session.json` | Session ID, administrator username in `owner`, `lecturerID`, mode, optional `lectureInfo`, settings history, recording details and timing, `participantStats` and, in prompted mode, `promptStats`. |
| `reports.csv` | One row per accepted report, with event ID, pseudonymous participant ID, value, estimated audio-relative time and timing uncertainty. Prompted sessions also include `promptGroupId` and `responseLatencyMs`. |
| `prompts.csv` | Prompted mode only. One row per participant selected for a prompt, including unanswered prompts. |
| `connections.csv` | One row per participant connection or disconnection from consent until reporting stops. |
| `audio.<ext>` | Finalized audio. The temporary file `audio.partial` is excluded from downloads and discarded when an upload fails. |

In `session.json`, `uploadStatus` is `pending`, `uploading`, `paused`, `complete` or `failed`. The `uploadSource` is `recorder` or `manual`. When available, `recordedBytes` counts the saved audio chunks before the PCM WAV header is added.

Times ending in `Ms` use milliseconds. The server uses a monotonic timeline. Participant and recorder browsers estimate their offsets from the median of up to three low-RTT samples. Each browser uses its last estimate while offline and synchronizes again on reconnect. `timingUncertaintyMs` combines the uncertainty estimates for the report clock and audio start. Network asymmetry, clock drift, and browser scheduling can add error.

In self-caught sessions, each accepted distraction tap writes `value=1`. `audioRelativeMs` estimates the time of the tap relative to audio start. Unreported periods have unknown attention.

For prompted reports, `audioRelativeMs` refers to the first prompt display, observed at the browser’s rendering callback. Only answered prompts produce report rows. `responseLatencyMs` measures the time from display to the participant’s selection, excluding upload delays. Use `reportingEndRelativeMs` from `session.json` to identify offline reports captured after the experiment ended. A null cutoff means the server could not establish one.

All participants selected in the same dispatch share a `promptGroupId`. Within a session, join `prompts.csv` to `reports.csv` on **both** `promptGroupId` and `participantId`. The two timestamps in `prompts.csv`, `issuedRelativeMs` and `displayedRelativeMs`, are relative to audio start. The display time stays blank if the server never receives a display event.

The outcome stays blank while a prompt is pending. Its final value is `answered` for an accepted answer, `expired` for a displayed prompt whose response time elapsed, `undelivered` when the delivery deadline passed without a confirmed display, or `interrupted` when reporting stopped before the applicable deadline. Late synchronized events can revise the row and totals, so keep the server running until pending submissions arrive. In `promptStats`, `groups` counts dispatches, `issued` counts individual prompts and `displayed` counts confirmed displays. Each prompt contributes to exactly one final outcome.

In `connections.csv`, `event` is `connected` or `disconnected`. The first connection uses the time the server receives consent. Reconnecting creates another row with the same `participantId`. The server fills in `audioRelativeMs` once recording begins, so earlier events have negative times. A participant still connected at stop has no artificial disconnection row. In `participantStats`, `registered` and `reporting` count distinct participants who consented and who submitted at least one accepted report, respectively. `peakConnected` is the highest simultaneous count of connected, consented participants.

The recorder estimates audio start at the midpoint between requesting capture and receiving the start notification. In PCM mode, the notification is sent when the audio worklet receives its first block of samples. The start uncertainty includes half that interval plus the recorder’s clock uncertainty. Use decoded timestamps or sample positions to locate events in the audio. The phone’s timing JSON retains its start and end estimates for manual recovery.

## Pre-experiment rehearsal

- For simultaneous lectures, sign in with different accounts in separate browsers or profiles. Create a session in each. Verify that each account only has **Manage** on its own row. Use separate recorder phones. On two participant devices, scan the same permanent QR and enter different lecture codes. Check the consent screens and connected counts. Refresh a tab and confirm that it rejoins without entering the code again. Stop one lecture while the other is running. Confirm its old code fails in a fresh tab, then check the owner, reports and audio in each ZIP.
- Use the exact recorder phone, browser, microphone setup, HTTPS origin and network planned for the experiment. Keep that origin accessible through export because IndexedDB storage belongs to the origin and browser profile.
- Test both modes with separate sessions. In prompted mode, have participants join and keep the page visible. Select **Preview visual cue** under **Prompts** before starting and confirm the amber highlight on their phones. The preview creates no prompts or reports. Verify consent, repeated distraction taps, prompt expiry, and that stopping closes participant reporting. Test reconnecting after an offline tap and check the CSV contains it exactly once.
- With capture running, briefly disconnect the recorder. Check that the local chunk count increases and the server audio upload resumes after reconnecting. Test administrator stop and emergency stop in separate rehearsal runs. Re-open the recorder page after finalization and verify the phone downloads.
- In a test lecture, pause the upload and verify that locally saved bytes keep increasing. Resume, then cancel and verify that the phone keeps recording. Stop, download both local files and restore the audio from **Recordings**. Compare the ZIP audio with the phone export.
- Use the planned browser for a full-length recording. Check screen sleep, power, storage, interruptions, audio playback and the decoded duration. Background tabs, phone calls, low power, browser storage eviction and OS suspension can interrupt capture. Wake lock and persistent-storage requests can fail. A reload or force-close ends live capture, and a partial container may need remuxing. Queued participant events survive a reload if site storage survives and the page can load again.
- Measure end-to-end alignment in rehearsal. Film the participant screen and a sharp audible marker such as a visible clap with a high-frame-rate reference camera. In the lecture recording locate the clap onset. Compare the screen-to-clap time in the reference video with the report or prompt’s `audioRelativeMs` minus the clap’s decoded audio time. Repeat near the start and end across representative phones and network conditions. Record the observed error and reference-camera resolution against the preliminary 100 ms target.

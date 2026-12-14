# WAD data collection

[Admin panel](https://wad.ariakarimi.dev/admin) · [Participant page](https://wad.ariakarimi.dev) · [Show participant QR](https://wad.ariakarimi.dev/qr)

## Run a lecture

1. In **Sessions**, choose **Prompted** for periodic attention ratings or **Self-caught** for voluntary distraction reports. Select **Create session**.
2. Enter the lecturer ID and check the settings.
3. Generate the recorder QR under **Private invitations**. Scan it on the recording phone and tap **Enable microphone**. Keep the phone plugged in with the page visible.
4. Show the participant QR and six-digit code. Participants enter the code and consent once per lecture. Reopening the same browser resumes participation.
5. For observers, select or register their names under **Observers** and share each QR privately.
6. In prompted mode, use **Preview prompt** for practice without saving answers. Select **Start session** when ready.
7. Select **Stop session** at the end. Keep the recorder page open until the upload shows **Complete**.

## Download or recover data

Open **Recordings → Refresh** and choose **Full ZIP** for audio and logs or **Data only** for the CSV and JSON files.

- **Upload failed?** Download the audio and timing JSON from **Local recordings** on the phone. The owner can restore the audio via **Recordings → Upload audio**. Keep the backup until you verify the server copy.
- **Session stuck in `stopping`?** Reconnect the phone. If that's impossible, the owner can select **Finalize interrupted session**. This keeps reports and discards partial server audio. The phone may still be recording. Use **Emergency stop** if needed.

## Run locally

For local testing, edit these values in [config.toml](config.toml). Relative paths start in `dataCollection/`. Keep the public URL and `/var/lib/wad/` paths on the VPS.

```toml
[server]
publicUrl = ""

[storage]
recordingsPath = "recordings"
adminsPath = "admins.json"
observersPath = "observers.json"
```

Use Python 3.11+ and an active virtual environment. Run these commands from the repository root, replacing `alice` with your username.

```bash
python -m pip install -r dataCollection/requirements.txt
python -m dataCollection.auth set alice
python -m dataCollection.run
```

Open [the local admin panel](http://127.0.0.1:8000/admin). On later runs, only the last command is needed. Use the deployed site for tests across phones.

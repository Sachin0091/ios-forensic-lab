# iOS Forensic Lab

**A local, open-source GUI workbench for iPhone/iPad forensics and spyware checks.**
Plug in an iOS device, click *Start acquisition*, and the tool does the rest. It makes an encrypted
full backup, collects crash logs, decrypts the backup, scans it for known spyware, and parses every
artifact into a browsable GUI with a daily timeline, app usage, calls, messages, Health/movement,
permissions, files and a printable report.

Everything runs **on your own computer**. No cloud, no accounts, no telemetry.

> ⚖️ **Legal / ethical use.** Only examine devices that **you own** or that you are **explicitly authorised**
> to examine (written consent, an engagement letter, or legal authority). iOS enforces this technically:
> the phone must be **unlocked** and you must tap **Trust** and enter its **passcode**.

---

## Features

| Area | What you get |
|---|---|
| **Acquisition** | Live device detection, pair/trust, automatic backup encryption, full logical backup (`idevicebackup2`), crash & diagnostic logs (`idevicecrashreport -k`, left on the phone), live progress & log |
| **Spyware scan** | [Mobile Verification Toolkit](https://github.com/mvt-project/mvt) against the latest public indicators (Pegasus, Predator, stalkerware…), plus heuristics: jailbreak artefacts, non-App-Store apps, configuration profiles / MDM |
| **Device & setup** | Model, iOS, serial, first-use date, whether it was restored from a backup, setup assistant history, iOS update chronicle |
| **Installed apps** | Every app with *first data on this phone* (install / first launch), last activity, how it arrived (restored vs installed later), source, size |
| **Daily timeline** | One row per day: calls, talk time, SMS, app messages in/out, measured app opens & minutes, web visits, steps, km, crashes, most-active apps. Click a day for the hour-by-hour view |
| **All events** | 30k+ timestamped events merged into one filterable, searchable timeline |
| **App usage** | Exact sessions for apps that log them (e.g. Facebook, Instagram), apps by active days, mobile data per app |
| **Calls & messages** | Call log with top numbers, SMS/iMessage conversation viewer, messaging activity per app (WhatsApp, Snapchat, Viber…), and where each app stores its messages |
| **Movement & health** | Steps, km walked/run, cycling, floors, monthly totals, data types and sources, all workouts |
| **Map: routes & photos** | GPS routes of Health workouts **and every geotagged photo/video** on one interactive map (pan/zoom, hover for time/speed/altitude or a thumbnail, click a photo to open it), OpenStreetMap/CARTO or fully offline basemap, GPX + CSV export |
| **Photos & videos** | The Photos library as a gallery: capture time, GPS, source app (camera, WhatsApp, screenshots…), **Recently Deleted**, hidden, favourites, view/share counts, iCloud-only originals; photos taken nearby; download originals |
| **People & contacts** | Address book plus a **communication graph**: everyone you called, texted or messaged in apps, matched to contacts (or flagged as not in contacts), with a per-person page of every call and message |
| **Wi-Fi, Bluetooth, accounts** | Known and *forgotten* Wi-Fi networks with added / joined / last-connected times, paired and nearby Bluetooth devices, signed-in accounts |
| **Keychain** | Decrypts `keychain-backup.plist` with the backup password: saved website/app passwords, Wi-Fi keys, tokens and certificates. Secret values are stored only if you tick the box |
| **Notes & calendar** | Apple Notes text (decoded from the gzip/protobuf note store, incl. deleted folder), calendar events, voicemail records |
| **Deleted data** | SQLite carving of free pages, free blocks, unallocated space and WAL frames in system and app databases, with a measure of how much free space iOS zero-filled |
| **Global search & bookmarks** | One search box across messages, calls, contacts, notes, calendar, photos, files, web, Wi-Fi, accounts, keychain, carved data and the timeline. Star any item, tag it and add a note; tagged items go into the reports |
| **Evidence & custody** | SHA-256 of every acquired file, one-click **integrity verification**, a tamper-evident (hash-chained) chain-of-custody log with your own entries, and an audit log of every action in the GUI |
| **All artifacts** | 195 built-in extractors covering calls, messages, browsers, photos, Health, networks, settings, Apple Watch, iCloud and apps. Each record links to its source file and SHA-256, and each table filters by text and date and exports to CSV |
| **Any app** | A database explorer for every SQLite file, a viewer for settings, JSON, images and binary files, and extractors that recognise messages, places and account details in apps without their own support |
| **Screen time (sysdiagnose)** | Per-app on-screen and background minutes per day and hour from the iOS power log, rebuilt foreground sessions, screen on/off, battery, notifications per app, and app install/**uninstall** history from `mobile_installation.log` |
| **Reboot spyware check** | `shutdown.log` from the sysdiagnose: processes that delayed each reboot, flagged when they run from unusual folders (the method Kaspersky published as *iShutdown*), plus running processes from `ps.txt` |
| **Permissions & location** | App × permission matrix (camera, microphone, contacts, photos, motion…), Location Services clients |
| **Web history** | Safari history, open tabs and top sites |
| **File browser** | All files in the backup by app/type (databases, caches, thumbnails, media, logs), with download |
| **Crash & system logs** | Reports grouped by process, viewable in the GUI |
| **Report & export** | Single-file HTML report, **PDF case report** (with evidence hashes, custody and tagged items), CSV export of every table |

## Mac app

Build a self-contained app and disk image (Python, the USB tools and MVT are all inside; Apple silicon):

```bash
./scripts/build_mac_app.sh
```

Open `dist/iOS Forensic Lab.dmg` and drag the app to Applications. The image is signed ad hoc, not notarized by Apple, so a
Mac that *downloads* it blocks the first launch: allow it in System Settings, Privacy & Security, *Open Anyway*. To avoid that,
build with your own Developer ID (`SIGN_ID="Developer ID Application: …"`) and notarize the image.

The app is a small native window (`macos/main.swift`) around the same local interface. Quitting it stops the engine.

## Speed

Steps that don't depend on each other run at the same time, and Health data, by far the largest part, is read by extra processes.
Measured on an M2 with a 7 GB backup of 18,752 files: hashing 10 s, reading 168 artifacts with 2 million records 11 s, whole
analysis 18 s. The backup itself depends on the phone and cable. *Copy only what changed* starts from a clone of the previous
backup of the same phone, and records that in the chain of custody.

## What it can read

| Source | Versions |
|---|---|
| iPhone or iPad over USB | Any version `idevicebackup2` can back up |
| Backup folder with `Manifest.db`, encrypted or not | iOS 10 and later |
| Backup folder with `Manifest.mbdb`, encrypted or not | iOS 4 to 9 |
| Full file system image: `.zip`, `.tar`, `.tar.gz` or folder | Any version |
| sysdiagnose archive, crash logs | Added to a case |

Every source is turned into the same hashed working copy (`iflab/sources.py`), and the extractors read only that. They leave a column
empty when an iOS version doesn't have it, and use older table layouts where Apple changed them.

## Hashes

1. **Original**: SHA-256 of every acquired file, or of the image, before anything reads it (`evidence/hashes.csv`).
2. **Working copy**: SHA-256 and MD5 of every file the analysis reads (`evidence/working-copy.csv`). iOS stores its own SHA-1 for some files;
   those are compared too, which shows that copying and decryption went well.
3. **Results**: databases, reports, scan output and device logs (`evidence/results.csv`).

*Verify* checks all three. *Export everything* writes a ZIP with a CSV per artifact and a `SHA256SUMS.txt`.

## 3D views

The interface uses [Three.js](https://threejs.org): an X-ray phone that lights up the part whose data is being read or parsed,
an evidence map, and a day-by-hour activity landscape. The X-ray is an illustration: a backup is always read from flash storage,
and during analysis the lit part shows where that kind of data came from. The source is `iflab/web/scenes/main.js`; run
`./scripts/build_scenes.sh` after changing it. Everything shown in 3D is also on the page as text.

## How it works

```mermaid
flowchart LR
  A[iPhone via USB] -->|libimobiledevice| B[Encrypted full backup]
  A -->|idevicecrashreport -k| L[Crash logs]
  B -->|mvt-ios decrypt-backup| C[Decrypted backup]
  C -->|mvt-ios check-backup| D[IOC scan + parsed JSON]
  C --> E[iFLab analysis]
  D --> E
  L --> E
  E --> F[(case.db SQLite)]
  F --> G[Flask GUI 127.0.0.1:8765]
  F --> H[HTML report + CSV]
```

| Step | Tool |
|---|---|
| Device detection, pairing, info | `idevice_id`, `idevicepair`, `ideviceinfo` (libimobiledevice) |
| Backup (+ turn on encryption) | `idevicebackup2` |
| Crash / diagnostic logs | `idevicecrashreport -k -e` |
| Sysdiagnose download (optional) | `pymobiledevice3 crash sysdiagnose` |
| Decryption | `mvt-ios decrypt-backup` |
| Spyware indicators + artifact parsing | `mvt-ios download-iocs`, `mvt-ios check-backup` |
| Timeline, apps, Health, sessions, findings, GUI | this project (Python, SQLite, Flask) |

## Requirements

- macOS 12+ or Linux (Ubuntu/Debian/Fedora/Arch). Windows: use WSL2 with usbipd, or the *Import backup* mode on an iTunes backup.
- Python **3.10+**
- libimobiledevice (+ `usbmuxd` on Linux)
- A data-capable USB cable
- Free disk space of about **2×** the used storage on the phone

## Install

```bash
git clone https://github.com/Sachin0091/ios-forensic-lab.git
cd ios-forensic-lab
./install.sh
```

`install.sh` installs libimobiledevice (Homebrew on macOS, apt/dnf/pacman on Linux) and creates a
virtualenv `.venv` with Flask, mvt and pymobiledevice3.


Manual install:

```bash
# macOS
brew install libimobiledevice ideviceinstaller
# Debian / Ubuntu
sudo apt install libimobiledevice-utils ideviceinstaller usbmuxd

python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

## Run

```bash
./run.sh            # or: .venv/bin/python -m iflab
```

The browser opens at **http://127.0.0.1:8765**. Options: `--port 9000`, `--no-browser`, `--data /path/to/cases`.

## Usage

1. **Connect** the iPhone with a USB cable, **unlock** it, and tap **Trust** (or click *Pair* on the **Devices** page).
2. Click **Start acquisition**, name the case, and enter a **backup password**.
   - If backup encryption is **already on**, enter the existing password.
   - If it is **off**, the password you choose turns it on (iOS asks for the passcode on the phone).
   - The password lives in memory only. It is never saved or logged.
3. Keep the phone **unlocked** during the backup (5–60 min). The job page shows live progress.
4. When the job finishes, click **Open results** and use the left sidebar:
   *Case* (overview, security, evidence & custody, bookmarks, report) → *Device & apps* → *Timeline* → *People & content* (calls, messages, people graph, photos, notes) → *Location & health* (map of routes and photos) → *Deep dive* (deleted data, files, logs, iLEAPP). The search box at the top searches everything.

### Sysdiagnose (screen time + reboot spyware check)

A backup has no Screen Time. A **sysdiagnose** has the power log, which records how long each app
was on screen. iOS does not let a computer start one, so you press the buttons:

1. Tick **Also collect a sysdiagnose** when starting an acquisition, or open **Manage case → Collect from connected phone**.
2. When the job says it is waiting, press **Volume Up + Volume Down + Side button** together for about 1 second on the
   unlocked phone (a short vibration confirms it).
3. Wait 5–10 minutes. The archive downloads, gets analysed, and **Screen time (sysdiagnose)** appears in the sidebar.

Already have a `sysdiagnose_….tar.gz`? Use **Manage case → Import archive**. The power log only keeps
about the last 1–2 weeks, so take a sysdiagnose as soon as possible.

**Already have a backup?** Use **Import backup** and point it at the folder that contains
`Manifest.db` (Finder/iTunes/idevicebackup2, encrypted or not).

### Managing cases, storage and deletion

**Manage & storage** (in each case's sidebar) lets you edit the case name, examiner and notes, re-run the
analysis, collect a sysdiagnose, and free disk space part by part:

- **Original evidence** (the acquired backup) - deleting it requires typing the case ID, because hash
  verification and re-analysis are impossible afterwards.
- **Derived data** (decrypted copy, iLEAPP output, sysdiagnose, keychain results, logs, reports, analysis
  database) - can be regenerated; deleting needs you to type `DELETE`.
- **Delete case** (Manage page or the Cases list) removes the whole case folder and requires the case ID.

Deleting is refused while a job runs for that case. Every partial deletion is written to the case's chain of
custody; whole-case deletions are recorded in a separate, hash-chained **Deletion log** (`<data>/_deletions.jsonl`,
sidebar → Deletion log), since the case's own logs are deleted with it. Backups imported from folders outside
the case are never touched.

### Where data is stored

```
~/iFLab-cases/<case-id>/
├── case.json         metadata (no passwords)
├── device_info.json  live device snapshot
├── backup/<UDID>/    encrypted backup
├── decrypted/        decrypted copy   ← sensitive! delete when done (Manage case)
├── device-logs/      crash & diagnostic reports
├── sysdiagnose/      sysdiagnose_….tar.gz + the few files extracted from it
├── mvt/              mvt results (JSON) + scan log
├── evidence/         hashes.csv, evidence.json, custody.jsonl, audit.jsonl, verify.json
├── keychain.db       decrypted keychain (only if you ran it)  ← sensitive
├── bookmarks.db      your bookmarks, tags and notes (kept across re-analysis)
├── ileapp/           iLEAPP output (if run)
├── case.db           parsed artifacts (SQLite)
├── report.html       standalone report
└── report.pdf        PDF case report
```

Case data is stored **outside** the repository, so it can never be committed by accident.

## Limitations (what a backup cannot contain)

- **Screen Time / KnowledgeC / Biome** app-usage databases are not in backups. Without a sysdiagnose, exact open/close times exist only for apps that log their own sessions, and other activity per day is derived from files written, messages/calls and network use. With a sysdiagnose you get per-app screen time for the days the power log still covers (about 1–2 weeks).
- **Reset count:** iOS keeps no counter. The tool estimates **first use** and whether the phone was **restored**.
- **Messages:** SMS/iMessage are readable. WhatsApp chats are readable only if the plain database is present; iCloud-style `.enc` copies need the WhatsApp 64-digit key. Messenger, Instagram, Snapchat, Signal, Telegram and Discord keep messages server-side or exclude them from backups, so use each service's data export.
- **Raw sensors:** gyroscope/accelerometer samples are never stored. Health keeps derived steps, distance and floors.
- **Deleted data:** the carving finds what SQLite left behind, but iOS uses secure-delete for most of its databases, so in a backup almost all free space is zero-filled (the Deleted data page shows the ratio). Recently Deleted photos and notes are listed. A full-file-system extraction needs a jailbreak or commercial tools and is out of scope.
- **Keychain:** items marked *ThisDeviceOnly* are encrypted with the phone's hardware key and can't be decrypted from any backup.
- **Photos:** with *Optimize iPhone Storage*, many originals live only in iCloud. Their thumbnails and metadata are still shown.
- A clean mvt scan means *no known indicators matched*. It does not prove that no spyware is present.

## Security of the tool itself

- The web server binds to **127.0.0.1 only**. Requests with any other `Host` header are rejected (DNS-rebinding protection).
- Every state-changing request needs a **CSRF token**. Strict **Content-Security-Policy** with no inline scripts and no external resources.
- Passwords are passed to child processes through **environment variables** (`BACKUP_PASSWORD_NEW`, `MVT_IOS_BACKUP_PASSWORD`), not command-line arguments, and are masked in logs.
- File download and log viewer endpoints validate IDs and block path traversal.
- Destructive actions (delete decrypted copy / case / keychain results) need a typed confirmation.
- Custody and audit logs are append-only JSON lines; each line contains the SHA-256 of the previous one, so editing or deleting an earlier entry is detected.

## Development

```bash
.venv/bin/pip install pytest pyflakes
.venv/bin/python -m pytest -q
```

Project layout:

```
iflab/
├── __main__.py        CLI entry point (python -m iflab)
├── config.py          paths, host, port
├── tools.py           locate external tools
├── device.py          libimobiledevice wrappers
├── jobs.py            background jobs, progress, live logs
├── pipeline.py        acquire / import / analyze workflows
├── cases.py           case folders
├── report.py          standalone HTML report + PDF report
├── pdf.py             dependency-free PDF writer
├── custody.py         evidence hashing, verification, custody + audit logs
├── keychain.py        keychain-backup.plist decryption (keybag via pyiosbackup)
├── bookmarks.py       bookmarks / tags / notes
├── ileapp.py          iLEAPP runner + TSV index
├── analysis/          parsers → case.db
│   ├── files.py       Manifest.db index
│   ├── artifacts.py   apps, calls, SMS, interactions, data usage, permissions, web, alerts
│   ├── setup.py       first use, restore, profiles, app arrival
│   ├── health.py      movement & Health
│   ├── sysdiag.py     sysdiagnose: power log screen time, shutdown.log, install log
│   ├── photos.py      Photos.sqlite: gallery, GPS, Recently Deleted
│   ├── personal.py    contacts, people graph, Wi-Fi, Bluetooth, accounts, notes, calendar, voicemail
│   ├── recover.py     SQLite carving of deleted records
│   ├── usage.py       sessions, crash logs, message stores
│   ├── timeline.py    events, daily, per-app per-day
│   └── findings.py    security findings
└── web/               Flask app, templates, static (CSS + dependency-free charts)
```

Ideas for contributions: more per-app parsers (Telegram/Signal metadata, Google Maps history),
unified-log (logarchive) parsing, a timeline heat map, face/scene search over the Photos library.

## Credits

- [libimobiledevice](https://libimobiledevice.org): USB protocol stack for iOS (LGPL-2.1)
- [Mobile Verification Toolkit](https://github.com/mvt-project/mvt) by Amnesty International Security Lab, and [mvt-indicators](https://github.com/mvt-project/mvt-indicators)
- [pymobiledevice3](https://github.com/doronz88/pymobiledevice3) for sysdiagnose download (GPL-3.0)
- [pyiosbackup](https://github.com/matan1008/pyiosbackup) (installed with mvt) for the backup keybag used in keychain decryption
- [iLEAPP](https://github.com/abrignoni/iLEAPP) by Alexis Brignoni (optional, MIT)
- [Flask](https://flask.palletsprojects.com/) and Jinja2

## License

MIT. See [LICENSE](LICENSE). Third-party tools keep their own licenses. mvt is distributed under its own
license (MVT License 1.1), which restricts some uses; read it before redistributing.

# Ebanatrium OSINT Intelligence Platform

**Eba[Na]trium** - Advanced Open Source Intelligence (OSINT) platform for deep intelligence gathering.

## 🤝 Contributing

Hey guys, I really wanna make this OSINT powerful and max it out, so if anyone has recommendations about what to add/change, or if you want to contribute, please feel free to open an issue, pull request, or message me on Discord: **@shuka0158**

## Features

- 🔍 **7 Active OSINT Modules** with real data extraction
- 🧬 **GitHub Intelligence** - Real profile data, repositories, followers
- 🔐 **Breach Detection** - Check HaveIBeenPwned database
- 🌐 **Username Finder** - Verify accounts across 100+ platforms
- 📧 **Email & Domain** - theHarvester integration
- 🕷️ **Web Crawler** - Photon web scraping


## Image, document & Lab tools

**Image Meta** (nav tab): upload one or many images, PDFs or Office files.
- Full ExifTool dump (EXIF/GPS/XMP/IPTC/ICC/MakerNotes/C2PA), embedded thumbnails, hashes + perceptual hashes, appended-data and signature checks, Error Level Analysis
- OCR (English/Russian/Georgian), sun-angle check against the capture time, near-duplicate matching against previously analysed images
- Several files at once give a comparison table (shared serials, same place, look-alike pictures) and an experimental PRNU camera-fingerprint match
- Reverse image search (Google Lens upload; Yandex/Bing/TinEye via clipboard paste), **Strip metadata** (clean copies, pixels untouched), **Save to case** (location, device, people, emails, dates become entities)
- Duplicate matching keeps hashes and a 96 px thumbnail per analysed image on the server; erase it under *History*

**Lab** (nav tab): Documents (PDF/Office: authors, tracked changes, macros, leaked paths, recoverable earlier PDF revisions), Link analyzer, Domain & infra, Username / email pivot (with control probes and profile screenshots), Case timeline, Sun & shadow geolocation.

**Search** (nav tab): one box across entities, scans, cases, notes, timeline events and remembered images. Cases export to **HTML or PDF** (scan view, *PDF* button).

Extra system packages: `tesseract-ocr` (+ `tesseract-ocr-eng/rus/kat`) for OCR, `chromium` for profile screenshots and PDF export, `poppler-utils` for PDF text.

## AI analysis

The **AI Analysis** tab of a scan (and *Analyze whole case* for scans in a case) sends the gathered findings to Claude and returns an assessment: attribution with confidence, reliability warnings (username-only matches, look-alike names), connections and next searches. It runs the local `claude` command (Claude Code login, no API key), so install Claude Code and log in once. Nothing is sent until you click and confirm. The model gets no tools, no MCP servers and none of your personal Claude settings, and the findings are treated as untrusted text. Reports are saved per scan/case. Override the binary with `EBANATRIUM_CLAUDE_BIN`.

## Screenshots

![Ebanatrium Interface 1](screenshots/screenshot1.png)

![Ebanatrium Interface 2](screenshots/screenshot2.png)

## Architecture

```
Eba[Na]trium (port 5052)
├── GitHub Real Data Module
├── Breach Database Module
├── Username Finder (Sherlock)
├── theHarvester Bridge
├── Photon Web Crawler
├── VIN Decoder
└── Vehicle Intelligence
```

## Installation

```bash
cd /media/mount/Ebanatrium
systemctl --user start ebanatrium.service
```

## Access

- **Web UI**: http://localhost:5052
- **Login**: kefteme

## Technology

- Flask (Python)
- SQLite Database
- Real API Integration (GitHub, HaveIBeenPwned)
- Dark theme UI

## OSINT Capabilities

### Working Modules (Real Data)
✅ GitHub profiles with repos and followers
✅ Breach database searches
✅ Username verification on 100+ platforms
✅ Email and domain discovery
✅ Web crawling
✅ VIN vehicle intelligence
✅ Activity timeline analysis

### Limitations
- ❌ Personal address data (requires paid services)
- ❌ Phone numbers (restricted access)
- ❌ Government databases (requires authorization)

## Responsible Use

This tool is for **authorized security research, ethical pentesting, and educational purposes only**.

- ✅ Use on targets you have permission to test
- ✅ Respect privacy and data protection laws (GDPR, etc.)
- ❌ Do not use for stalking, harassment, or unauthorized access

## License

MIT License

---

**Eba[Na]trium** - Intelligence Through Open Sources

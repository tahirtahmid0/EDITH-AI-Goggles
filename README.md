# EDITH — AI-Powered Smart Glasses

<p align="center">
  <strong>A wearable, camera-aware AI assistant built with ESP32 hardware, Python, computer vision, and conversational AI.</strong>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/status-science%20fair%20-%202nd%20place-brightgreen" alt="Project status: science fair second place">
  <img src="https://img.shields.io/badge/python-3.10%E2%80%933.12-blue" alt="Python 3.10 to 3.12">
  <img src="https://img.shields.io/badge/platform-macOS%20%7C%20Windows%20%7C%20Linux-lightgrey" alt="macOS, Windows and Linux">
  <img src="https://img.shields.io/badge/vision-YOLO11%20%2B%20Gemini-green" alt="YOLO11 and Gemini">
  <img src="https://img.shields.io/badge/conversation-Gemini%20Live-4285F4" alt="Gemini Live">
</p>

EDITH is an experimental smart-glasses project designed to let a wearer ask questions about the world around them, interact with an AI assistant, and build a record of selected visual events and memories.

The system combines an **ESP32-CAM**, an **ESP32 DevKit with an I²S microphone**, and a **Python application that runs on macOS, Windows or Linux**. The computer handles AI inference, speech processing, conversation routing, and persistent memory. Gemini Live provides cloud-based conversational and visual understanding, while YOLO provides fast, local object detection.

> **Project status:** Working student-built prototype; demonstrated at a science fair and awarded **2nd place**. EDITH remains an experimental system, not a certified assistive, safety, medical, or navigation device.

---

## Contents

- [Quick start (no hardware)](#quick-start-no-hardware)
- [Highlights](#highlights)
- [How the AI systems work together](#how-the-ai-systems-work-together)
- [System architecture](#system-architecture)
- [Hardware](#hardware)
- [Software stack](#software-stack)
- [Repository structure](#repository-structure)
- [Getting started](#getting-started)
- [Configuration](#configuration)
- [Running EDITH](#running-edith)
- [Example commands](#example-commands)
- [Visual tracking and event memory](#visual-tracking-and-event-memory)
- [Memory and privacy](#memory-and-privacy)
- [Performance notes](#performance-notes)
- [Testing](#testing)
- [Known limitations and verification status](#known-limitations-and-verification-status)
- [Safety](#safety)
- [Roadmap](#roadmap)
- [Contributing](#contributing)
- [License](#license)
- [Acknowledgements](#acknowledgements)

---

## Quick start (no hardware)

You do **not** need the ESP32 hardware to try EDITH. With Python 3.10–3.12 and a free [Gemini API key](https://aistudio.google.com/apikey), you can talk to it by typing:

```bash
git clone https://github.com/tahirtahmid0/EDITH-AI-Goggles.git
cd EDITH-AI-Goggles
python3 -m venv .venv && source .venv/bin/activate     # Windows: py -3.12 -m venv .venv ; .venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt -r requirements-gemini.txt
cp .env.example .env                                   # Windows: copy .env.example .env
```

Edit `.env`: set `GEMINI_API_KEY`, and set `EDITH_IMAGE_PATH` to any photo on your computer (EDITH treats it as the camera view). Then:

```bash
python brain/main.py
```

Try `What can you see?` or `Describe my surroundings.` at the prompt. Linux users: first run `sudo apt install libportaudio2 espeak-ng`. Full instructions, the hardware build and troubleshooting are below.

---

## Highlights

- **Gemini Live conversational AI** — a persistent Live API session for natural-language questions, camera-grounded answers, and native audio responses.
- **Continuous visual context** — EDITH sends camera frames to Gemini Live at approximately one frame per second.
- **YOLO11 object detection** — identifies supported object classes and estimates their positions in the image.
- **Local fallback** — if Gemini is unavailable, EDITH falls back to listing objects with YOLO.
- **Voice interaction pipeline** — ESP32 microphone audio is transported to the computer, segmented with Silero VAD, and transcribed with Gemini (with a local Whisper fallback).
- **Two output paths** — local speech output (macOS, Windows or Linux) during desktop development, and a UDP/I²S path prepared for the ESP32 speaker.
- **Persistent SQLite memory** — stores conversations, visual-memory records, and explicit user-approved memories.
- **Visual event tracking** — YOLO tracking and ByteTrack produce timestamped object appearance, movement, and disappearance events.
- **Desktop mode (no hardware needed)** — on any operating system, test the conversational pipeline with a local image without requiring the ESP32-CAM, microphone, or speaker hardware.

## How the AI systems work together

EDITH does not send every request to every model. Its command router selects a system based on the kind of request.

| User request | Main handler | What happens |
|---|---|---|
| “What can you see?” / “Detect objects” | YOLO11 | Detects objects and reports their approximate image positions. |
| “What colour is the hammer?” | Gemini Live | Answers a current-scene visual question using the streamed camera context. |
| “Describe my surroundings.” | Gemini Live | Produces a concise description grounded in recent camera frames. |
| Visual question when Gemini is unavailable | YOLO11 | Captures an image and lists detected objects with positions. |
| “What did you see earlier?” | SQLite visual memory | Retrieves previously saved visual descriptions. |
| “Remember that my laptop is silver.” | Explicit memory handler | Requests confirmation, then saves the memory locally. |
| “Did anything move?” | Visual event memory | Searches the local tracking-event log. |
| General conversation | Gemini Live | Handles conversational requests that do not match a local command. |

### The role of each model

**YOLO11 — detection and localisation**

YOLO is the deterministic object-detection component. It returns detected classes and bounding boxes. EDITH uses those boxes to estimate whether an object is on the left, centre, or right, and in the upper, middle, or lower part of the image. Detection is not the same as understanding: YOLO does not provide the same open-ended reasoning as a vision-language model.

The main detection pipeline currently loads `models/yolo/yolo11n.pt`. The separate visual-tracking program uses `models/yolo/yolo11s.pt`.

**Gemini Live — primary conversational brain**

When enabled and connected, Gemini Live handles general conversation and current-scene visual questions. EDITH maintains a persistent session and sends camera frames as visual context. Text questions and recorded audio inputs are sent through the same ordered session-input path. Gemini can return text and native audio.

**Local fallback**

Moondream was removed to cut memory use and fragile dependencies. If Gemini is unavailable, EDITH answers visual questions by listing objects found by YOLO, and says plainly that it is only listing objects.

**Important:** this is the routing implemented in the current code. The project was developed on a memory-limited laptop, so only YOLO runs locally.

### Current command-routing flow

```mermaid
flowchart TD
    A["User command"] --> B{"Memory or tracking-history request?"}
    B -->|Yes| C["Local SQLite / JSONL memory"]
    B -->|No| D{"Explicit object-detection request?"}
    D -->|Yes| E["YOLO11 detection"]
    D -->|No| F{"Current visual question?"}
    F -->|Yes| G["Gemini Live"]
    G -->|No usable response| H["YOLO object-list fallback"]
    F -->|No| I["Gemini Live conversation"]
    I -->|Unavailable| J["Fallback response"]
```

---

## System architecture

The prototype separates sensor transport from the AI application. The ESP32 boards handle camera, microphone, and speaker I/O. The computer runs Python, model inference, speech processing, and memory.

```mermaid
flowchart TD
    CAM["AI-Thinker ESP32-CAM"] -->|"Wi-Fi / HTTP MJPEG stream or capture"| MAC["Computer · EDITH Python application"]
    MIC["INMP441 I²S microphone"] --> DEV["ESP32 DevKit V1"]
    DEV -->|"UDP · port 5005 · PCM"| MAC

    MAC --> ROUTER["Command router"]
    ROUTER --> YOLO["YOLO11 · object detection"]
    ROUTER --> GEM["Gemini Live · conversation and vision"]
    ROUTER --> MEM["SQLite memory"]
    TRACK["YOLO + ByteTrack tracker"] --> EVENTS["JSONL visual event log"]
    ROUTER <--> MEM
    ROUTER <--> EVENTS

    MAC -->|"OS speech / audio"| LOCAL["Local audio output"]
    MAC -->|"UDP · port 5006 · PCM"| DEV
    DEV -->|"I²S"| AMP["MAX98357A amplifier"]
    AMP --> SPK["Speaker"]
```

### Data paths

| Function | Data path |
|---|---|
| Gemini camera context | ESP32-CAM MJPEG stream → Python camera reader → Gemini Live |
| Local image capture | ESP32-CAM `/capture` endpoint → Python vision pipeline |
| Microphone input | INMP441 → ESP32 DevKit → UDP `5005` → Silero VAD → Whisper |
| Gemini audio request | Recognised utterance's original 16 kHz PCM audio → Gemini Live |
| Local visual analysis | Captured image → YOLO11 |
| Speaker output | Computer → UDP `5006` → ESP32 DevKit → I²S → amplifier → speaker |
| Memory | Python application → SQLite database, image files, and JSONL event log |

The live Gemini camera reader and the local image-capture path are separate readers of the configured image source. For a real camera, the project uses the camera stream for Gemini Live and the configured capture endpoint for local analysis.

---

## Hardware

### Main components

| Component | Role | Current development status |
|---|---|---|
| AI-Thinker ESP32-CAM | Camera capture and Wi-Fi image streaming | Camera firmware and stream tested |
| ESP32 DevKit V1 | Microphone transport and speaker-audio receiver | Firmware communication paths tested |
| INMP441 | I²S digital microphone | Working voice input for EDITH |
| MAX98357A | I²S audio amplifier | Integrated into the working audio-output system |
| 4 Ω, 3 W speaker | Audio output | Spoken responses demonstrated through the speaker |
| Battery and power circuitry | Portable power | Power/boost assembly prepared |

The battery is intended to be carried separately rather than mounted directly on the glasses. The final wearable assembly and its power arrangement must be checked before use.

### Prototype reference images

These images document parts of the electronics prototype and circuit design. They are not photographs of the completed glasses.

<p align="center">
  <img src="https://i.postimg.cc/zVFfzt54/20261122-221048.jpg" alt="EDITH ESP32 DevKit and breadboard prototype" width="720">
  <br>
  <em>ESP32 DevKit and breadboard prototype.</em>
</p>

<p align="center">
  <img src="https://i.postimg.cc/yJgBZv47/image.png" alt="EDITH electronics circuit reference diagram" width="720">
  <br>
  <em>Electronics circuit reference diagram.</em>
</p>

### Completed glasses and science-fair display

The science-fair display board records the project's purpose, materials, procedure, accessibility goals, hypothesis, results, and conclusion. Photographs of the wearable glasses were shared during documentation and can be added to the repository in a later image update.

<p align="center">
  <img src="docs/images/edith-science-fair-board.jpg" alt="EDITH AI Glasses science-fair project display board" width="720">
  <br>
  <em>EDITH AI Glasses science-fair display board.</em>
</p>

The close-up electronics photographs and detailed battery/power-management arrangement will be added in a later documentation update.

### ESP32 DevKit pin configuration

**INMP441 microphone — I²S input**

| Signal | ESP32 GPIO |
|---|---:|
| BCLK / SCK | 26 |
| WS / LRCL | 25 |
| DATA / SD | 33 |

**Speaker — I²S output**

| Signal | ESP32 GPIO |
|---|---:|
| BCLK | 27 |
| WS / LRCLK | 14 |
| DATA OUT | 22 |

The microphone and speaker use separate I²S controllers in the current firmware design.

### Audio transport configuration

| Setting | Value |
|---|---|
| Microphone sample rate | 16,000 Hz |
| Microphone format | 16-bit PCM, mono |
| Microphone UDP destination | Port `5005` |
| Speaker sample rate | 16,000 Hz |
| Speaker format | 16-bit PCM |
| Speaker UDP listener | Port `5006` |
| ESP32 speaker IP in current Python configuration | `10.0.100.41` |

The speaker IP defaults to `10.0.100.41` and can be changed without editing code by setting `EDITH_ESP32_SPEAKER_IP` (and optionally `EDITH_ESP32_SPEAKER_PORT`) in `.env`.

### ESP32-CAM configuration

- Board: AI-Thinker ESP32-CAM.
- Camera image size in the local vision pipeline: 640 × 480.
- Image format: JPEG.
- Network: Wi-Fi.
- Local capture endpoint: `GET /capture`.
- Gemini Live stream: MJPEG endpoint, normally `/stream` on port `81`.
- Camera orientation is configured in the camera firmware.

The Python application uses `CAMERA_URL` for local image capture. Gemini Live can use `CAMERA_STREAM_URL`, or derive the stream endpoint from `CAMERA_URL` when no explicit stream URL is set.

---

## Software stack

| Technology | Purpose |
|---|---|
| Python 3.10–3.12 | Main application runtime |
| PyTorch | Local model runtime |
| Ultralytics YOLO | Object detection and tracking |
| YOLO11n | Main object-detection model |
| YOLO11s | Separate visual-tracking model |
| Gemini Live API | Persistent conversational and visual AI |
| MLX Whisper / faster-whisper | Local speech-to-text fallback (MLX on Apple Silicon, faster-whisper elsewhere) |
| Silero VAD | Voice activity detection |
| SQLite | Structured local memory |
| Pillow | Image loading and conversion |
| Requests | Camera HTTP and MJPEG access |
| python-dotenv | Local environment configuration |
| Google GenAI SDK | Gemini Live API client |

### Supported platforms

EDITH runs on **macOS, Windows 10/11 and Linux**. It was developed on an Apple MacBook Pro (M1, 8 GB), but nothing in the project requires a Mac.

| Feature | macOS | Windows | Linux |
|---|---|---|---|
| Typed desktop mode + Gemini | ✅ | ✅ | ✅ |
| Local speech output | `say` (built in) | PowerShell / System.Speech (built in) | `espeak-ng` (install) |
| Gemini audio playback | `afplay` (built in) | `winsound` (built in) | `paplay` / `aplay` / `ffplay` |
| Local Whisper fallback | MLX Whisper (Apple Silicon) | faster-whisper | faster-whisper |
| YOLO acceleration | MPS (Apple Silicon) | CUDA (NVIDIA) or CPU | CUDA (NVIDIA) or CPU |
| FFmpeg | only for the ESP32 speaker path | same | same |

The PyTorch device is chosen automatically (CUDA, then MPS, then CPU). Set `EDITH_DEVICE=cpu` in `.env` to force one.

---

## Repository structure

The following is a guide to the main project files; optional firmware, model, test, and configuration files may vary by branch.

```text
EDITH-AI-Goggles/
├── brain/
│   ├── __init__.py
│   ├── main.py                  # Central application entry point
│   ├── audio.py                 # Audio pipeline and command routing
│   ├── brain.py                 # Camera capture and YOLO detection
│   ├── gemini_live.py           # Persistent Gemini Live session
│   ├── memory.py                # SQLite memory system
│   ├── visual_event_memory.py   # Visual tracking event queries
│   ├── visual_tracking.py       # YOLO + ByteTrack tracking runner
│   └── identity_manager.py      # Short-term visual identity matching
├── configs/
│   └── trackers/                # ByteTrack configuration
├── firmware/                    # ESP32 sketches (copy secrets.h.example to secrets.h before flashing)
├── models/
│   └── yolo/                    # Local YOLO model weights
├── memory/                      # Local database, images and event log
├── temp/                        # Temporary images and audio
├── tests/
│   ├── test_identity_manager.py
│   └── test_visual_event_memory.py
├── LICENSE                      # AGPL-3.0
├── requirements.txt
├── requirements-gemini.txt
├── .env.example                 # Configuration template
├── .env                         # Local configuration; never commit
└── README.md
```

### Important local-only data

The following files and directories may contain secrets, personal data, or large generated assets and should remain untracked:

- `.env` and files containing API keys or Wi-Fi credentials.
- Virtual environments such as `.venv/`.
- SQLite databases and personal conversation history.
- Saved images, camera captures, and audio recordings.
- Generated logs and temporary files.
- Downloaded model weights, unless the project explicitly intends to distribute them.

A `.gitignore` rule does not remove a secret that has already been committed. If a credential is exposed, revoke or rotate it.

---

## Getting started

### 1. Clone the repository

```bash
git clone git@github.com:tahirtahmid0/EDITH-AI-Goggles.git
cd EDITH-AI-Goggles
```

### 2. Install system prerequisites

| | macOS | Windows | Linux (Debian/Ubuntu) |
|---|---|---|---|
| Python 3.10–3.12 | `brew install python@3.12` | [python.org](https://www.python.org/downloads/) (tick "Add to PATH") | `sudo apt install python3 python3-venv python3-pip` |
| Audio libraries | none | none | `sudo apt install libportaudio2 espeak-ng alsa-utils` |
| FFmpeg *(only for `EDITH_TTS_OUTPUT=esp32`)* | `brew install ffmpeg` | `winget install ffmpeg` | `sudo apt install ffmpeg` |

You also need a free Gemini API key from [Google AI Studio](https://aistudio.google.com/apikey).

### 3. Create and activate the Python environment

**macOS / Linux**

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
```

**Windows (PowerShell)**

```powershell
py -3.12 -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
```

If PowerShell blocks activation, run `Set-ExecutionPolicy -Scope Process RemoteSigned` first.

### 4. Install the Python dependencies

```bash
python -m pip install -r requirements.txt
python -m pip install -r requirements-gemini.txt
```

Gemini Live has its own requirements file. `requirements.txt` picks MLX Whisper on Apple Silicon and faster-whisper everywhere else. For an NVIDIA GPU, install the CUDA build of PyTorch first using the selector at [pytorch.org](https://pytorch.org/get-started/locally/).

### 5. Configure environment variables

Copy the template (`cp .env.example .env` on macOS/Linux, `copy .env.example .env` on Windows) and edit it. Add the settings needed for your chosen mode; examples are provided below.

### 6. Add model weights

The main YOLO detector expects:

```text
models/yolo/yolo11n.pt
```

The separate tracking runner expects:

```text
models/yolo/yolo11s.pt
```



### 7. Check the camera connection

For the ESP32-CAM setup, confirm that your computer can reach the camera's configured capture endpoint and MJPEG stream on the local network.

---

## Configuration

EDITH reads configuration from the repository-root `.env` file. Keep that file private and out of Git.

### Desktop mode (no hardware)

This mode is intended for development when the ESP32-CAM, microphone, and speaker are unavailable. It accepts typed commands in the terminal and can use a local image as its camera source.

```env
EDITH_DESKTOP_MODE=true
EDITH_TTS_OUTPUT=local

EDITH_GEMINI_LIVE_ENABLED=true
GEMINI_API_KEY=your_gemini_api_key
GEMINI_LIVE_MODEL=gemini-3.8-live

EDITH_IMAGE_PATH=/absolute/path/to/test.jpg
```

- `EDITH_DESKTOP_MODE=true` selects the terminal text-command loop.
- `EDITH_TTS_OUTPUT=local` speaks through this computer's speakers (macOS `say`, Windows System.Speech, or Linux `espeak-ng`). If no engine is found, EDITH prints a hint and continues silently.
- `EDITH_GEMINI_LIVE_ENABLED=true` enables the Gemini Live integration.
- `GEMINI_API_KEY` is your private Google AI API key.
- `GEMINI_LIVE_MODEL` selects the Live API model configured for the project.
- `EDITH_IMAGE_PATH` points to a local test image. The local image is repeatedly supplied as the camera source.

### ESP32 hardware mode

For the wearable/camera/microphone path with audio played through your computer's speakers, use settings similar to:

```env
EDITH_DESKTOP_MODE=false
EDITH_TTS_OUTPUT=local

EDITH_GEMINI_LIVE_ENABLED=true
GEMINI_API_KEY=your_gemini_api_key
GEMINI_LIVE_MODEL=gemini-3.8-live

CAMERA_URL=http://CAMERA_IP/capture
# Optional explicit MJPEG stream URL:
# CAMERA_STREAM_URL=http://CAMERA_IP:81/stream
```

Replace `CAMERA_IP` with the ESP32-CAM's actual local IP address. Leave `EDITH_IMAGE_PATH` unset when using the physical camera. The ESP32 microphone and camera still communicate with the computer over the network. The MAX98357A speaker output is not used when `EDITH_TTS_OUTPUT=local`.

If Gemini is disabled or cannot connect, local command handlers remain available. Gemini-specific questions cannot use the cloud model until the connection is restored.

### Open-vocabulary object search (optional)

The standard YOLO11 model only knows 80 everyday object classes. With **YOLO-World**, EDITH can look for any object you name — "find my water bottle", "where is my fire extinguisher" — without retraining.

```env
EDITH_OPEN_VOCAB=true
```

- Run it once with internet access: the first search downloads `yolov8s-worldv2.pt` into `models/yolo/` and a text encoder (the Ultralytics library may install the CLIP package it needs).
- If the object is found, EDITH reports its position (left/centre/right, top/middle/bottom). If it is not found or the model can't run, the request falls back to Gemini Live.
- It uses more memory than YOLO11n and loads only for the duration of a search. Open-vocabulary detection is less certain than closed-set detection and can miss or confuse objects, so treat the answer as a hint.
- Ultralytics models are licensed under AGPL-3.0, which matters if you ever distribute the project.

### Output modes

The `EDITH_TTS_OUTPUT` setting supports:

| Value | Behaviour |
|---|---|
| `local` | Plays Gemini's native generated audio through this computer's speakers; local text-to-speech is used when no Gemini audio is available |
| `esp32` | Sends audio to the ESP32 speaker path |
| `console`, `silent`, `none`, `off` | Suppresses speech playback |

---

## Running EDITH

Activate the virtual environment first:

```bash
# macOS / Linux
source .venv/bin/activate

# Windows PowerShell
.venv\\Scripts\\Activate.ps1
```

### Desktop text mode

Set `EDITH_DESKTOP_MODE=true` in `.env`, then run:

```bash
python brain/main.py
```

Type a command at the `[YOU]` prompt. Type `exit`, `quit`, or `stop` to close the session.

### Hardware listening mode

By default, say **"Hey EDITH"** before a command (for example, "Hey EDITH, read this"). After a wake, follow-up commands are accepted for 20 seconds without repeating it. Speech without the wake phrase is ignored. Set `EDITH_WAKE_WORD=false` to process all speech, and `EDITH_WAKE_WINDOW_SECONDS` to change the follow-up window.

Set `EDITH_DESKTOP_MODE=false`, configure the ESP32 network and audio settings, and run:

```bash
python brain/main.py
```

The application loads Silero VAD, opens UDP port `5005`, and waits for microphone packets from the ESP32 DevKit. Allow Python through your firewall for incoming UDP on port `5005` when prompted (Windows Defender Firewall, macOS firewall, or `sudo ufw allow 5005/udp` on Linux).

Before flashing either sketch, copy `secrets.h.example` to `secrets.h` in the same firmware folder and fill in your Wi-Fi details (`secrets.h` is git-ignored, so credentials are never committed). The microphone sketch also needs `COMPUTER_IP`, your computer's local IP address (`ipconfig getifaddr en0` on macOS, `ipconfig` on Windows, `hostname -I` on Linux).

### Standalone visual tracking

The tracking engine is a separate program from the main conversational application. Run it from the repository root:

```bash
python -m brain.visual_tracking
```

It reads the configured camera MJPEG stream, runs YOLO tracking, and appends events to the local JSONL event log. Tracking is configured conservatively (3 frames per second); it is not automatically started by the main text-command mode.

---

## Example commands

Try these in desktop mode with `EDITH_IMAGE_PATH` pointing to a suitable image:

| Command | Expected handler |
|---|---|
| `Hello EDITH` | Local greeting |
| `What can you see?` | YOLO object detection |
| `Identify objects` | YOLO object detection |
| `What colour is the object closest to the camera?` | Gemini Live, then YOLO object list if offline |
| `Describe the scene` | Gemini Live, then YOLO object list if offline |
| `What is beside the laptop?` | Gemini Live, then YOLO object list if offline |
| `What did you see earlier?` | Local visual memory |
| `Did anything move?` | Visual event memory |
| `Remember that my laptop is silver` | Explicit memory confirmation flow |
| `Find my keys` / `Where is my water bottle?` | YOLO-World open-vocabulary search (if enabled), then Gemini Live if not found |
| `Read this` / `What does the label say?` | Gemini Live, instructed to read visible text exactly |

The exact result depends on image quality, camera angle, model capabilities, network conditions, and the availability of the relevant AI service.

---

## Visual tracking and event memory

The standalone tracker uses Ultralytics YOLO tracking with ByteTrack to follow detected objects between frames. It records events such as:

- Object appeared.
- Object moved beyond the configured movement threshold.
- Object disappeared after a configured absence interval.

Each event includes a timestamp, tracking session ID, temporary track ID, object class, and relevant geometry. A visual identity manager attempts cautious short-term reconciliation when tracker IDs change. These IDs are **visual tracking labels**, not biometric identities or verified recognition of a person.

The default event log is:

```text
memory/visual_tracking_events.jsonl
```

The event-memory module can load recent events and search by event type, class, visual identity, or tracking session. Session IDs help prevent temporary IDs from different tracker runs being confused.

The event log is separate from the SQLite conversation and visual-memory database.

---

## Memory and privacy

EDITH uses local SQLite storage for structured memories and conversation history. Its memory system includes:

- **Conversation records** — user and assistant messages with timestamps.
- **Visual memories** — captured image paths, capture times, scene descriptions, and detection metadata.
- **Explicit memories** — information the user asks EDITH to remember, saved after confirmation.
- **Visual tracking events** — a separate JSONL file containing timestamped object events.

Memory is stored locally in the project's `memory/` directory by default. The directory may contain private images, conversation content, and other personal information. Do not publish it or upload it to a public repository.

Gemini Live is a cloud service. Camera frames and requests sent to Gemini are transmitted to Google's service for processing. Do not use the system to capture other people or private spaces without appropriate permission. Review the relevant provider privacy terms before using the service with sensitive data.

---

## Performance notes

The primary development computer has an Apple M1 chip and 8 GB of unified memory, so the defaults are conservative and should run on modest hardware. Local machine-learning workloads share memory with the operating system and other applications.

To reduce memory pressure:

- Gemini Live is used as the primary cloud conversational model when enabled.
- The tracking engine runs independently and should not be started alongside other heavy local inference workloads on a memory-constrained machine unless performance has been checked.
- Desktop mode avoids loading the Silero VAD model and does not require the physical microphone or speaker.

A model being available in the code does not mean it is resident in memory. Actual resource use depends on which command is being processed.

---

## Testing

Run the unit tests from the repository root with the virtual environment activated:

```bash
python -m unittest discover -s tests -v
```

The test suite covers the visual identity manager and visual event-memory utilities. It does not replace an end-to-end test of the camera, Gemini API, microphone, speaker, or complete wearable assembly.

For an end-to-end hardware check, test each path separately:

1. ESP32-CAM Wi-Fi connection and image capture.
2. MJPEG stream stability and frame delivery.
3. Gemini Live session startup and camera-grounded question answering.
4. YOLO detection using a captured frame.
5. Local YOLO fallback when Gemini is unavailable.
6. Microphone audio transport and speech transcription.
7. Speaker UDP reception and physical audio playback.
8. SQLite memory saving and retrieval.
9. Visual tracking event creation and retrieval.

---

## Known limitations and verification status

This project is actively developed. The following distinctions are important:

| Area | Current status |
|---|---|
| Desktop typed command mode | Tested on macOS; Windows/Linux support is new and needs community testing |
| Gemini Live persistent connection | Tested during desktop development |
| Gemini Live camera-frame transmission | Tested during desktop development |
| Gemini visual question response | Tested with a local image; answer quality still being improved |
| Ordered Gemini session input | Implemented in the integration branch; continue end-to-end testing |
| YOLO object detection | Integrated; model and image dependent |
| Local YOLO fallback when Gemini is unavailable | Integrated |
| SQLite memory | Integrated and exercised |
| Visual tracking and event logging | Implemented as a separate runner |
| ESP32-CAM capture and streaming | Firmware path tested during prototype development |
| ESP32 microphone UDP path | Working microphone input and speech interaction demonstrated |
| ESP32 speaker UDP/I²S path | Working audio-output path; spoken responses demonstrated |
| Completed wearable assembly | Assembled and demonstrated at the science fair |

A successful connection or a log stating that frames were sent does not, by itself, prove that a model understood the image. Visual answers must be checked against the actual camera image.

---

## Troubleshooting

**Gemini Live does not connect**

- Confirm that `GEMINI_API_KEY` is set in the local `.env`.
- Confirm that `EDITH_GEMINI_LIVE_ENABLED=true`.
- Check internet access and the configured model name.
- Install the optional dependency file in the active environment.

**Gemini says it cannot see the image**

- Check the log line identifying the selected image source.
- Confirm that `EDITH_IMAGE_PATH` points to a valid image in desktop mode.
- In hardware mode, check the MJPEG stream URL and confirm frames are being read.
- Remember that frame-sent logs do not guarantee successful visual interpretation.

**YOLO uses too much memory**

- Close other memory-intensive applications.
- Avoid running the standalone tracker at the same time as other local inference tasks.
- Do not repeatedly load local models when Gemini can handle the request.

**The camera is unreachable**

- Confirm that your computer and the ESP32-CAM are on the same network.
- Check the camera's current IP address.
- Test the configured `/capture` endpoint and MJPEG stream endpoint separately.
- Verify that the firmware's ports match the Python configuration.

**The ESP32 microphone is not detected**

- Confirm the microphone wiring and I²S pin assignments.
- Confirm that the DevKit sends 16 kHz, 16-bit mono PCM packets to UDP port `5005`.
- Check your firewall allows incoming UDP on port `5005`, and that `COMPUTER_IP` in the microphone firmware is your computer's current IP.

**No speech output on my computer**

- Linux: `sudo apt install espeak-ng alsa-utils`.
- Windows: make sure PowerShell is available and a default audio output is selected.
- Use `EDITH_TTS_OUTPUT=silent` to disable audio and read responses in the terminal.

**Microphone or `sounddevice` errors**

- Linux: `sudo apt install libportaudio2`.
- Grant your terminal/IDE microphone permission (macOS: System Settings → Privacy & Security; Windows: Settings → Privacy → Microphone).

**`ffmpeg` not found**

- FFmpeg is only used for the ESP32 speaker path. Install it (see step 2) or set `FFMPEG_PATH` in `.env`.

**The ESP32 speaker is silent**

- Confirm that the ESP32 DevKit is listening on UDP port `5006`.
- Check `EDITH_ESP32_SPEAKER_IP` in `.env` matches the DevKit's current IP address.
- Verify I²S wiring, amplifier power, speaker wiring, and the correct MAX98357A module.
- UDP reception and I²S writes do not prove that the physical amplifier/speaker path works.

---

## Safety

- EDITH is an educational prototype, not a certified safety, medical, accessibility, or navigation device.
- Never rely on its object detection or AI descriptions for hazardous tasks.
- Do not wear or operate the prototype during laboratory work.
- Secure the battery and power circuitry; insulate exposed conductors.
- Avoid short circuits, loose wiring, overheating, and unprotected electronics against skin.
- Obtain permission before recording or storing images and audio of other people.
- Keep API keys, Wi-Fi passwords, private images, and personal memories out of public repositories.
- Cloud AI responses can be inaccurate. Verify important information independently.

---

## Roadmap

The following are development goals, not claims that the features are already complete.

- [x] ESP32-CAM image capture and Wi-Fi streaming prototype.
- [x] ESP32 microphone audio transport prototype.
- [x] Python speech pipeline with Silero VAD and Whisper.
- [x] YOLO-based object detection.
- [x] Moondream local visual question answering (since removed in favour of Gemini + YOLO).
- [x] SQLite conversation and visual memory.
- [x] Gemini Live persistent-session integration.
- [x] Standalone YOLO/ByteTrack visual event tracking.
- [x] Open-vocabulary object search with YOLO-World (optional, `EDITH_OPEN_VOCAB`).
- [ ] Improve intent-aware coordination between YOLO and Gemini.
- [ ] Verify robust visual question answering across varied scenes.
- [x] Complete the speaker/amplifier path and demonstrate spoken responses.
- [x] Assemble and demonstrate the wearable prototype.
- [x] Present EDITH at the science fair and achieve 2nd place.
- [ ] Publish close-up electronics documentation and the verified battery/power-management arrangement.

---

## Science-fair recognition

EDITH was presented as a science-fair project and received **2nd place**. The demonstration brought together the wearable camera assembly, voice interaction, AI-based visual understanding, and the supporting software and hardware systems. The display-board photograph is included above; detailed component and power photographs will be added when available.

---

## Contributing

Issues and pull requests are welcome, especially reports from **Windows and Linux** users. When reporting a problem, include your operating system, Python version and the console output. Please never post API keys or Wi-Fi passwords.

## License

EDITH is released under the **GNU Affero General Public License v3.0** (see [LICENSE](LICENSE)). This was chosen because the project depends on Ultralytics YOLO, which is itself AGPL-3.0: if you modify EDITH and run it as a network service or distribute it, you must make your modified source available under the same terms.

## Acknowledgements

EDITH is a student engineering project built through experimentation across embedded systems, wireless communication, Python, machine learning, computer vision, speech processing, and AI integration.

It brings together open-source tools and model ecosystems including Ultralytics, PyTorch, MLX Whisper, Silero VAD, and the Google Gemini API.

<p align="center">
  <strong>EDITH — an experiment in making AI wearable.</strong>
</p>

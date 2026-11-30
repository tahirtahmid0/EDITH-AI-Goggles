import subprocess
import socket
import struct
import wave
import queue
import threading
import os
import time
import torch
import sys
import random
import traceback
import tempfile
import atexit
import shutil

import re
from visual_event_memory import load_events, search_events, get_recent_events
from datetime import datetime, date
from pathlib import Path
from collections import deque
from silero_vad import load_silero_vad
from dotenv import load_dotenv

# Load .env before any module-level os.getenv() calls below.
load_dotenv(Path(__file__).resolve().parent.parent / ".env")

# ==========================================
# EDITH - AUDIO OUTPUT (MACBOOK DEFAULT; ESP32 OPTIONAL)
# ==========================================

TTS_ESP32_IP = os.getenv("EDITH_ESP32_SPEAKER_IP", "10.0.100.41")
TTS_ESP32_PORT = int(os.getenv("EDITH_ESP32_SPEAKER_PORT", "5006"))

TTS_SAMPLE_RATE = 16000
TTS_CHANNELS = 1
TTS_SAMPLE_WIDTH = 2  # 16-bit PCM

TTS_PACKET_BYTES = 640  # 20 ms of audio

FFMPEG_PATH = os.getenv("FFMPEG_PATH") or shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"

# ==========================================
# EDITH - SILERO AUTOMATIC LISTENING
# MacBook microphone -> SILERO VAD -> transcription
# ==========================================


HOST = "0.0.0.0"
PORT = 5005

SAMPLE_RATE = 16000
CHANNELS = 1
SAMPLE_WIDTH = 2

# ESP32 sends 256 samples per UDP packet.
PACKET_SAMPLES = 256
PACKET_BYTES = PACKET_SAMPLES * SAMPLE_WIDTH

# Silero requires 512 samples at 16 kHz.
CHUNK_SAMPLES = 512
CHUNK_BYTES = CHUNK_SAMPLES * SAMPLE_WIDTH

# Balanced microphone tuning for a noisy science-fair environment.
# A gentle 100 Hz high-pass filter reduces handling/room rumble without
# trying to remove speech frequencies.
NOISE_FILTER_CUTOFF_HZ = 100.0
_HPF_ALPHA = 1.0 - (2.0 * 3.141592653589793 * NOISE_FILTER_CUTOFF_HZ / SAMPLE_RATE)
_HPF_PREVIOUS_INPUT = 0.0
_HPF_PREVIOUS_OUTPUT = 0.0

# TEMPORARY RECOVERY TUNING: diagnostic tests showed peak VAD around 0.185
# even during loud speech. Use a permissive threshold to restore detection;
# raise it again after the microphone signal is confirmed clean.
START_THRESHOLD = 0.45
STOP_THRESHOLD = 0.25

# 3 x 32 ms gives ~96 ms of sustained speech before opening an utterance.
START_CHUNKS = 3
STOP_CHUNKS = 25

# Every microphone command must begin with this exact wake phrase.
WAKE_PHRASE = "hey edith"

# Keep approximately 256 ms before speech detection.
PRE_ROLL_CHUNKS = 8

# Idle conversation settings
IDLE_TIMEOUT = 60  # Seconds before EDITH checks in

MODEL = "mlx-community/whisper-base-mlx"

BASE_DIR = Path(__file__).resolve().parent.parent
TEMP_DIR = BASE_DIR / "temp"

# Load the vision implementation under a private module name.
# The project contains both a "brain" package directory and a brain.py file;
# importing it as "brain" can make Python resolve the file as the package.
import importlib.util

VISION_MODULE_NAME = "_edith_vision_brain"
VISION_MODULE_PATH = Path(__file__).resolve().with_name("brain.py")
VISION_SPEC = importlib.util.spec_from_file_location(
    VISION_MODULE_NAME,
    VISION_MODULE_PATH,
)

if VISION_SPEC is None or VISION_SPEC.loader is None:
    raise ImportError(
        f"Could not load EDITH vision module: {VISION_MODULE_PATH}"
    )

vision = importlib.util.module_from_spec(VISION_SPEC)
sys.modules[VISION_MODULE_NAME] = vision
VISION_SPEC.loader.exec_module(vision)

capture_image = vision.capture_image
detect_objects = vision.detect_objects
display_results = vision.display_results
MoondreamSession = vision.MoondreamSession
understand_scene = vision.understand_scene

audio_queue = queue.Queue(maxsize=3)

# EDITH audio state
speaking = threading.Event()
# Blocks microphone/VAD capture from command submission through the end of processing.
command_processing = threading.Event()

# Stores a memory temporarily until the user confirms it.
pending_explicit_memory = None

# Track the last time the user was active
last_activity_time = time.monotonic()

os.environ["PATH"] = (
    "/opt/homebrew/bin:"
    + os.environ.get("PATH", "")
)

print("[EDITH] FFmpeg location: /opt/homebrew/bin/ffmpeg")

torch.set_num_threads(1)

# ==========================================
# EDITH - TEXT TO SPEECH
# ==========================================



def speak(text):

    if not text:
        return

    print(f"[EDITH] Speaking: {text}")

    speaking.set()

    try:

        output_mode = os.getenv("EDITH_TTS_OUTPUT", "local").strip().lower()

        if output_mode in ("console", "silent", "none", "off"):
            return

        if output_mode == "local":
            subprocess.run(
                ["/usr/bin/say", text],
                check=True,
                timeout=60
            )
            return

        # ======================================
        # GENERATE SPEECH USING MACOS TTS
        # ======================================

        TEMP_DIR.mkdir(parents=True, exist_ok=True)

        with tempfile.TemporaryDirectory(
            prefix="edith_tts_",
            dir=TEMP_DIR
        ) as temporary_directory:

            audio_path = Path(temporary_directory) / "speech.aiff"

            print("[EDITH TTS] Generating speech...")

            subprocess.run(
                [
                    "/usr/bin/say",
                    "-o",
                    str(audio_path),
                    text
                ],
                check=True,
                timeout=30
            )

            # ======================================
            # CONVERT SPEECH TO ESP32 PCM FORMAT
            # ======================================

            print("[EDITH TTS] Converting audio to PCM...")

            conversion = subprocess.run(
                [
                    FFMPEG_PATH,
                    "-v", "error",
                    "-i", str(audio_path),
                    "-f", "s16le",
                    "-acodec", "pcm_s16le",
                    "-ac", str(TTS_CHANNELS),
                    "-ar", str(TTS_SAMPLE_RATE),
                    "pipe:1"
                ],
                capture_output=True,
                check=True,
                timeout=30
            )

            pcm_audio = conversion.stdout

            if not pcm_audio:
                raise RuntimeError("FFmpeg produced empty audio.")

            # Ensure the PCM data contains complete 16-bit samples.
            pcm_audio = pcm_audio[:len(pcm_audio) - (len(pcm_audio) % 2)]

            print(
                f"[EDITH TTS] PCM generated: "
                f"{len(pcm_audio)} bytes"
            )

            # ======================================
            # TRANSMIT AUDIO TO ESP32
            # ======================================

            print("[EDITH TTS] Streaming audio to ESP32...")

            with socket.socket(
                socket.AF_INET,
                socket.SOCK_DGRAM
            ) as speaker_socket:

                packets_sent = 0

                for offset in range(
                    0,
                    len(pcm_audio),
                    TTS_PACKET_BYTES
                ):

                    packet = pcm_audio[
                        offset:offset + TTS_PACKET_BYTES
                    ]

                    if not packet:
                        continue

                    speaker_socket.sendto(
                        packet,
                        (TTS_ESP32_IP, TTS_ESP32_PORT)
                    )

                    packets_sent += 1

                    # Pace transmission to match 16 kHz playback.
                    packet_duration = (
                        len(packet)
                        / (
                            TTS_SAMPLE_RATE
                            * TTS_CHANNELS
                            * TTS_SAMPLE_WIDTH
                        )
                    )

                    time.sleep(packet_duration)

            print(
                f"[EDITH TTS] Transmission complete. "
                f"Packets sent: {packets_sent}"
            )

    except subprocess.TimeoutExpired:
        print("[EDITH ERROR] Speech synthesis or conversion timed out.")

    except subprocess.CalledProcessError as error:
        print("[EDITH ERROR] Audio generation failed:", error)

    except Exception as error:
        print("[EDITH ERROR] Speaker output failed:", error)
        traceback.print_exc()

    finally:

        print("[EDITH] Speech finished. Waiting for microphone cooldown...")

        time.sleep(1)

        speaking.clear()

        print("[EDITH] Cooldown complete. Resuming listening.")



def play_gemini_audio(audio_data):
    """Play Gemini's native 24 kHz PCM response locally or through the ESP32."""
    if not audio_data:
        return False

    output_mode = os.getenv("EDITH_TTS_OUTPUT", "local").strip().lower()
    if output_mode in ("console", "silent", "none", "off"):
        return False

    speaking.set()
    try:
        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="edith_gemini_audio_", dir=TEMP_DIR) as folder:
            wav_path = Path(folder) / "gemini_response.wav"
            with wave.open(str(wav_path), "wb") as wav:
                wav.setnchannels(1)
                wav.setsampwidth(2)
                wav.setframerate(24000)
                wav.writeframes(audio_data)

            if output_mode == "local":
                subprocess.run(
                    ["/usr/bin/afplay", str(wav_path)],
                    check=True,
                    timeout=90,
                )
                return True

            conversion = subprocess.run(
                [
                    FFMPEG_PATH, "-v", "error", "-i", str(wav_path),
                    "-f", "s16le", "-acodec", "pcm_s16le",
                    "-ac", "1", "-ar", str(TTS_SAMPLE_RATE), "pipe:1",
                ],
                capture_output=True,
                check=True,
                timeout=45,
            )
            pcm_audio = conversion.stdout
            pcm_audio = pcm_audio[:len(pcm_audio) - (len(pcm_audio) % 2)]
            if not pcm_audio:
                raise RuntimeError("Gemini audio conversion produced no PCM data.")

            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as speaker_socket:
                for offset in range(0, len(pcm_audio), TTS_PACKET_BYTES):
                    packet = pcm_audio[offset:offset + TTS_PACKET_BYTES]
                    if packet:
                        speaker_socket.sendto(packet, (TTS_ESP32_IP, TTS_ESP32_PORT))
                        time.sleep(
                            len(packet) / (TTS_SAMPLE_RATE * TTS_CHANNELS * TTS_SAMPLE_WIDTH)
                        )
        return True
    except Exception as error:
        print("[EDITH GEMINI AUDIO] Playback failed:", error)
        traceback.print_exc()
        return False
    finally:
        speaking.clear()


def respond(text, audio_data=None):
    """Save EDITH's response and play Gemini's native voice when available."""
    if not text:
        return

    try:
        vision.memory.save_conversation(
            role="assistant",
            content=text,
            visual_memory_id=getattr(vision, "CURRENT_MEMORY_ID", None)
        )
    except Exception as error:
        print("[EDITH MEMORY] Could not save assistant response:", error)

    if not audio_data or not play_gemini_audio(audio_data):
        speak(text)


# ==========================================
# MANAGED MOONDREAM SESSION
# ==========================================

_MOONDREAM_LOCK = threading.RLock()
_MOONDREAM_SESSION = None
_MOONDREAM_UNLOAD_TIMER = None

try:
    MOONDREAM_IDLE_SECONDS = max(
        15,
        int(os.getenv("EDITH_MOONDREAM_IDLE_SECONDS", "120"))
    )
except ValueError:
    MOONDREAM_IDLE_SECONDS = 120


def close_moondream_session():
    """Release Moondream safely when idle or before loading YOLO."""
    global _MOONDREAM_SESSION, _MOONDREAM_UNLOAD_TIMER

    with _MOONDREAM_LOCK:
        if _MOONDREAM_UNLOAD_TIMER is not None:
            _MOONDREAM_UNLOAD_TIMER.cancel()
            _MOONDREAM_UNLOAD_TIMER = None

        session = _MOONDREAM_SESSION
        _MOONDREAM_SESSION = None

        if session is not None:
            print("[EDITH] Releasing cached Moondream session...")
            session.close()


def _get_moondream_session():
    global _MOONDREAM_SESSION

    if _MOONDREAM_SESSION is None:
        print("[EDITH] Creating a lazy Moondream session...")
        _MOONDREAM_SESSION = MoondreamSession()

    return _MOONDREAM_SESSION


def _schedule_moondream_unload():
    global _MOONDREAM_UNLOAD_TIMER

    if _MOONDREAM_UNLOAD_TIMER is not None:
        _MOONDREAM_UNLOAD_TIMER.cancel()

    _MOONDREAM_UNLOAD_TIMER = threading.Timer(
        MOONDREAM_IDLE_SECONDS,
        close_moondream_session
    )
    _MOONDREAM_UNLOAD_TIMER.daemon = True
    _MOONDREAM_UNLOAD_TIMER.start()


def understand_scene_with_updates(image, question):
    """
    Ask Moondream using one managed session.

    The model stays available for follow-up questions, then unloads after
    an idle timeout or immediately before YOLO is run to protect Mac RAM.
    """
    completed = threading.Event()
    result_data = {}
    error_data = {}

    progress_messages = [
        "I'm still examining the image.",
        "I'm checking the visual details carefully.",
        "Almost there. I'm putting everything together.",
        "I'm taking a closer look at the scene."
    ]

    def moondream_worker():
        try:
            print("[EDITH] Starting Moondream analysis...")

            with _MOONDREAM_LOCK:
                session = _get_moondream_session()
                result_data["result"] = understand_scene(
                    image,
                    question=question,
                    session=session
                )
                _schedule_moondream_unload()

        except Exception as error:
            error_data["error"] = error
            error_data["traceback"] = traceback.format_exc()
            close_moondream_session()

        finally:
            completed.set()

    worker = threading.Thread(
        target=moondream_worker,
        name="EDITH-Moondream",
        daemon=True
    )
    worker.start()

    message_index = 0

    while not completed.wait(timeout=15):
        message = progress_messages[message_index % len(progress_messages)]
        message_index += 1
        print("[EDITH] Providing a progress update.")
        speak(message)

    worker.join()

    if "error" in error_data:
        print("[EDITH ERROR] Moondream analysis failed:")
        print(error_data["traceback"])
        raise RuntimeError(
            "Moondream could not complete the visual analysis."
        ) from error_data["error"]

    return result_data["result"]


def run_object_detection(image):
    """Run YOLO only after releasing Moondream to limit memory pressure."""
    with _MOONDREAM_LOCK:
        close_moondream_session()
        return vision.detect_objects(image)


atexit.register(close_moondream_session)


# ==========================================
# GEMINI LIVE ASSISTANT INTEGRATION
# ==========================================

_GEMINI_ASSISTANT = None
_GEMINI_START_ATTEMPTED = False


def start_gemini_live():
    """Start one persistent Gemini Live session when credentials are configured."""
    global _GEMINI_ASSISTANT, _GEMINI_START_ATTEMPTED

    if _GEMINI_START_ATTEMPTED:
        return _GEMINI_ASSISTANT is not None

    _GEMINI_START_ATTEMPTED = True
    enabled = os.getenv("EDITH_GEMINI_LIVE_ENABLED", "true").strip().lower()
    if enabled not in ("1", "true", "yes", "on"):
        print("[EDITH GEMINI] Disabled by EDITH_GEMINI_LIVE_ENABLED.")
        return False

    if not os.getenv("GEMINI_API_KEY", "").strip():
        print("[EDITH GEMINI] GEMINI_API_KEY not configured; local AI remains available.")
        return False

    try:
        try:
            from brain.gemini_live import GeminiLiveAssistant
        except ImportError:
            from gemini_live import GeminiLiveAssistant

        assistant = GeminiLiveAssistant()
        assistant.start()
        _GEMINI_ASSISTANT = assistant
        print("[EDITH GEMINI] Gemini Live is now EDITH's primary conversational brain.")
        return True
    except Exception as error:
        print("[EDITH GEMINI] Could not start Live mode; using local systems:", error)
        traceback.print_exc()
        _GEMINI_ASSISTANT = None
        return False


def close_gemini_live():
    global _GEMINI_ASSISTANT
    assistant = _GEMINI_ASSISTANT
    _GEMINI_ASSISTANT = None
    if assistant is not None:
        assistant.close()


_GEMINI_RESTART_LOCK = threading.Lock()


def _restart_gemini_live():
    """Reconnect Gemini in the background after a timed-out Live turn."""
    global _GEMINI_START_ATTEMPTED

    if not _GEMINI_RESTART_LOCK.acquire(blocking=False):
        return

    try:
        print("[EDITH GEMINI] Restarting the Live session after a timeout...")
        close_gemini_live()
        _GEMINI_START_ATTEMPTED = False
        start_gemini_live()
    except Exception as error:
        print("[EDITH GEMINI] Automatic reconnect failed:", error)
        traceback.print_exc()
    finally:
        _GEMINI_RESTART_LOCK.release()


def _schedule_gemini_restart():
    """Keep recovery off the speech-processing thread."""
    threading.Thread(
        target=_restart_gemini_live,
        name="EDITH-Gemini-Reconnect",
        daemon=True,
    ).start()


def answer_with_gemini(command, audio_data=None, precomputed_result=None):
    """Send a request to Gemini, or use a response already generated from this utterance."""
    if precomputed_result is None and _GEMINI_ASSISTANT is None:
        return False

    try:
        if precomputed_result is not None:
            result = precomputed_result
        else:
            print("[EDITH GEMINI] Sending request with the live camera context...")
            result = _GEMINI_ASSISTANT.ask(command, audio_data=audio_data)

        if not result:
            # A timed-out request stops the old session so a missing
            # turn_complete event cannot block every later question.
            if _GEMINI_ASSISTANT is not None and _GEMINI_ASSISTANT._stop.is_set():
                _schedule_gemini_restart()
            print("[EDITH GEMINI] No response returned; falling back to local AI.")
            return False

        answer = str(result.get("text") or "").strip()
        response_audio = result.get("audio")

        if answer:
            print("[EDITH / GEMINI] " + answer)
            respond(answer, audio_data=response_audio)
            return True

        # Audio can be valid even if output transcription is absent.
        if response_audio:
            print("[EDITH GEMINI] Audio returned without a transcript; playing native response.")
            if play_gemini_audio(response_audio):
                return True

        print("[EDITH GEMINI] No usable text or audio returned; falling back to local AI.")
        return False

    except Exception as error:
        # A failed send/receive can terminate the Live session just like a
        # timeout. Reconnect in the background if the session has stopped.
        if _GEMINI_ASSISTANT is not None and _GEMINI_ASSISTANT._stop.is_set():
            _schedule_gemini_restart()
        print("[EDITH GEMINI] Request failed; falling back to local AI:", error)
        traceback.print_exc()
        return False



# ==========================================
# VISUAL QUESTION ROUTING
# ==========================================

_SCENE_DESCRIPTION_PHRASES = (
    "describe the object in front of me",
    "describe what's in front of me",
    "describe what is in front of me",
    "describe what you can see",
    "describe my surroundings",
    "describe the scene",
    "describe this scene",
    "what's in front of me",
    "what is in front of me",
    "tell me what's in front of me",
    "tell me what is in front of me",
    "tell me what i'm looking at",
    "what am i looking at",
)

_VISUAL_QUESTION_MARKERS = (
    "what colour", "what color", "colour of", "color of",
    "wearing", "holding", "how many", "is there", "are there",
    "what is this", "what's this", "what is that", "what's that",
    "what does", "does the", "does it", "is the", "is it", "are the",
    "what is on", "what's on", "what is in", "what's in",
    "what is behind", "what's behind", "behind the",
    "next to", "beside", "near the", "where is the", "where is a",
    "where is my", "can you see", "identify", "describe",
    "what is the person", "what's the person",
    "what is the object", "what's the object",
)


def is_visual_question(command):
    """Return True for current-image questions, not historical memory queries."""
    normalised = command.lower().strip()

    if not normalised:
        return False

    return (
        any(phrase in normalised for phrase in _SCENE_DESCRIPTION_PHRASES)
        or any(marker in normalised for marker in _VISUAL_QUESTION_MARKERS)
    )


def build_visual_question_prompt(command):
    """Build a grounded Moondream prompt for either a scene or specific query."""
    normalised = command.lower().strip()

    if any(phrase in normalised for phrase in _SCENE_DESCRIPTION_PHRASES):
        return (
            "Describe the scene in one or two concise sentences. "
            "Identify only objects and details clearly visible in the image. "
            "Do not give advice or recommendations. Do not invent details. "
            "If something is unclear, say so."
        )

    return (
        f"The user's question is: {command}\n"
        "Answer that question directly using only details clearly visible "
        "in this image. Do not guess, infer hidden details, or invent objects. "
        "If the image does not provide enough evidence, say that you cannot "
        "tell from this image. Keep the answer concise and conversational."
    )


def answer_live_visual_question(command, audio_data=None, precomputed_result=None):
    """Prefer Gemini's live camera context; retain Moondream as local fallback."""
    if precomputed_result is not None or _GEMINI_ASSISTANT is not None:
        if answer_with_gemini(
            command,
            audio_data=audio_data,
            precomputed_result=precomputed_result,
        ):
            return

    speak("Give me a moment. I'm checking the image.")
    print("[EDITH] Answering a live visual question with Moondream:", command)

    try:
        image = capture_image()
        result = understand_scene_with_updates(
            image,
            question=build_visual_question_prompt(command)
        )
        answer = result.get("scene_description", "").strip()

        if not answer:
            answer = "I couldn't determine that from the image."

        print("[EDITH MOONDREAM] Answer:", answer)
        respond(answer)

    except Exception as error:
        print("[EDITH ERROR] Visual question failed:", error)
        respond(
            "I couldn't analyse the image. Please check the image source "
            "and try again."
        )



def get_object_position(detection):

    x1, y1, x2, y2 = detection["bbox"]

    # Calculate the centre of the bounding box.
    center_x = (x1 + x2) / 2
    center_y = (y1 + y2) / 2

    # Get camera dimensions from brain.py.
    width = vision.CAMERA_WIDTH
    height = vision.CAMERA_HEIGHT

    # Determine horizontal position.
    if center_x < width / 3:
        horizontal = "left"

    elif center_x > (width * 2 / 3):
        horizontal = "right"

    else:
        horizontal = "centre"

    # Determine vertical position.
    if center_y < height / 3:
        vertical = "top"

    elif center_y > (height * 2 / 3):
        vertical = "bottom"

    else:
        vertical = "middle"

    # Convert coordinates into natural language.
    if vertical == "middle" and horizontal == "centre":
        return "in the centre of my view"

    elif vertical == "middle":
        return f"on the {horizontal} side of my view"

    elif horizontal == "centre":
        return f"near the {vertical} centre of my view"

    else:
        return f"in the {vertical}-{horizontal} of my view"


def format_memory_date(timestamp, exact=False):
    """
    Convert a stored memory timestamp into natural language.
    """

    try:
        memory_datetime = datetime.fromisoformat(timestamp)
        memory_date = memory_datetime.date()
        today = datetime.now().astimezone().date()

        days_ago = (today - memory_date).days

        # User explicitly wants the exact date.
        if exact:
            suffix = (
                "th" if 10 <= memory_date.day % 100 <= 13
                else {1: "st", 2: "nd", 3: "rd"}.get(
                    memory_date.day % 10, "th"
                )
            )

            return (
                memory_date.strftime("%B ")
                + str(memory_date.day)
                + suffix
                + memory_date.strftime(", %Y")
            )

        if days_ago == 0:
            return "earlier today"

        elif days_ago == 1:
            return "yesterday"

        elif 1 < days_ago <= 6:
            return memory_date.strftime("on %A")

        elif days_ago < 0:
            return (
                "on "
                + memory_date.strftime("%B ")
                + str(memory_date.day)
            )

        else:
            return (
                "on "
                + memory_date.strftime("%B ")
                + str(memory_date.day)
                + memory_date.strftime(", %Y")
            )

    except Exception as error:
        print("[EDITH MEMORY] Date formatting error:", error)
        return "at an earlier time"



def get_visual_event_response(command):
    """
    Retrieve and format historical visual tracking events.

    Returns None when the command is not a tracking-history question.
    """

    command = command.lower().strip()

    event_keywords = [
        "move", "moved", "moving", "movement",
        "appear", "appeared", "appearance",
        "disappear", "disappeared", "disappearance",
        "vanish", "vanished",
        "what happened recently",
        "what happened to",
        "has anything changed",
        "did anything change",
        "tracking history",
        "visual history"
    ]

    if not any(keyword in command for keyword in event_keywords):
        return None

    # Identify the requested event type.
    if any(word in command for word in [
        "disappear", "disappeared", "disappearance",
        "vanish", "vanished"
    ]):
        event_type = "object_disappeared"

    elif any(word in command for word in [
        "appear", "appeared", "appearance"
    ]):
        event_type = "object_appeared"

    elif any(word in command for word in [
        "move", "moved", "moving", "movement"
    ]):
        event_type = "object_moved"

    else:
        event_type = None

    # Identify an object class mentioned by the user.
    all_events = load_events()

    known_classes = {
        event.get("class_name")
        for event in all_events
        if event.get("class_name")
    }

    selected_class = None

    for class_name in sorted(known_classes, key=len, reverse=True):

        readable_name = class_name.replace("_", " ")

        if re.search(
            r"\b" + re.escape(readable_name) + r"\b",
            command
        ):
            selected_class = class_name
            break

    # Retrieve matching records.
    if selected_class or event_type:

        events = search_events(
            class_name=selected_class,
            event_type=event_type,
            limit=20
        )

    else:
        events = get_recent_events(limit=20)

    if not events:

        if selected_class:
            return (
                f"I couldn't find any recent tracking events "
                f"for the {selected_class.replace('_', ' ')}."
            )

        return "I couldn't find any matching events in my visual tracking history."

    # Convert timestamps to local time.
    def parse_event_time(timestamp):

        try:
            return datetime.fromisoformat(timestamp).astimezone()
        except (TypeError, ValueError):
            return None

    # Sort oldest first for a natural chronological explanation.
    events = sorted(
        events,
        key=lambda event: parse_event_time(event.get("timestamp"))
        or datetime.min.astimezone()
    )

    # Remove exact duplicate records.
    unique_events = []
    seen_events = set()

    for event in events:

        event_key = (
            event.get("timestamp"),
            event.get("event"),
            event.get("class_name"),
            event.get("visual_identity_id"),
            event.get("displacement_px")
        )

        if event_key not in seen_events:
            seen_events.add(event_key)
            unique_events.append(event)

    # Select the three most recent events, then present them chronologically.
    local_timezone = datetime.now().astimezone().tzinfo

    unique_events.sort(
        key=lambda event: (
                parse_event_time(event.get("timestamp"))
                or datetime.min.replace(tzinfo=local_timezone)
        ),
        reverse=True
    )

    unique_events = list(reversed(unique_events[:3]))

    # Describe the selected events.
    descriptions = []

    for event in unique_events:

        object_name = event.get(
            "class_name", "object"
        ).replace("_", " ")

        event_name = event.get("event")

        event_datetime = parse_event_time(
            event.get("timestamp")
        )

        if event_datetime:
            timestamp = (
                event_datetime.strftime("%B ")
                + str(event_datetime.day)
                + " at "
                + event_datetime.strftime("%I:%M %p").lstrip("0")
            )
        else:
            timestamp = "an earlier time"

        if event_name == "object_moved":

            displacement = event.get("displacement_px")

            if isinstance(displacement, (int, float)):
                description = (
                    f"The {object_name} moved approximately "
                    f"{displacement:.0f} pixels"
                )
            else:
                description = f"The {object_name} was detected moving"

        elif event_name == "object_appeared":
            description = (
                f"A {object_name} appeared in my camera view"
            )

        elif event_name == "object_disappeared":
            description = (
                f"My tracker stopped detecting the {object_name}"
            )

        else:
            continue

        descriptions.append(
            f"{description} at {timestamp}"
        )

        if len(descriptions) >= 3:
            break

    if not descriptions:
        return (
            "I found tracking records, but couldn't interpret "
            "their event details."
        )

    if len(descriptions) == 1:
        return (
            "According to my visual tracking history, "
            + descriptions[0]
            + "."
        )

    response = (
        "According to my visual tracking history, "
        + "; then, ".join(descriptions)
        + "."
    )

    return response




def normalize_transcription(text):
    """Reject non-speech output and correct a known high-confidence mishearing."""
    original = str(text or "").strip()
    normalised = re.sub(r"[^a-z0-9]+", " ", original.lower()).strip()

    # Gemini may occasionally return an audio timestamp (for example,
    # "00:00") instead of transcribed words. Never route that as a command.
    if not normalised or not re.search(r"[a-z]", normalised):
        return ""

    # Whisper occasionally hears "Describe what you can see" as
    # "It's what you can see". In EDITH's command context, the intended
    # scene-description request is unambiguous.
    corrections = {
        "its what you can see": "describe what you can see",
        # Keep the required "Hey EDITH" wake phrase robust to the common
        # single-word ASR error "edit", but do not turn "edith" alone into
        # a valid wake phrase.
        "hey edit": "hey edith",
    }

    return corrections.get(normalised, original)


def extract_wake_command(transcript):
    """Return the command only when the utterance starts with 'Hey EDITH'."""
    match = re.match(
        r"^\s*hey\s+(?:edith|edit)\b[\s,.:;!?-]*(.*)$",
        str(transcript or "").strip(),
        flags=re.IGNORECASE,
    )
    if not match:
        return None

    command = match.group(1).strip()
    return command if command else ""


def process_command(text, audio_data=None, gemini_result=None):
    """
    Interpret recognised speech and execute the appropriate EDITH command.
    """

    global pending_explicit_memory

    corrected_text = normalize_transcription(text)
    if corrected_text != str(text or "").strip():
        print(f"[EDITH] Corrected transcription: {corrected_text}")

    command = corrected_text.lower().strip()

    if not command:
        return

    print(f"[EDITH] Processing command: {command}")

    # ==========================================
    # COMMAND: CONFIRM PENDING EXPLICIT MEMORY
    # ==========================================

    if pending_explicit_memory is not None:

        confirmation = command.strip(" .,!?")

        yes_phrases = [
            "yes",
            "yeah",
            "yep",
            "correct",
            "that's right",
            "thats right",
            "sure",
            "absolutely",
            "save it",
            "remember it"
        ]

        no_phrases = [
            "no",
            "nope",
            "nah",
            "cancel",
            "don't save it",
            "dont save it",
            "forget it"
        ]

        if any(
            confirmation == phrase
            or confirmation.startswith(phrase + " ")
            for phrase in yes_phrases
        ):

            memory_content = pending_explicit_memory

            # Clear the pending memory before saving.
            pending_explicit_memory = None

            memory_id = vision.memory.save_explicit_memory(
                memory_content
            )

            if memory_id:
                response = (
                    "Of course. I'll remember that "
                    + memory_content
                )
            else:
                response = (
                    "I couldn't save that memory. "
                    "Could you tell me again?"
                )

            print("[EDITH MEMORY] Response:", response)
            respond(response)

            return

        elif any(
            confirmation == phrase
            or confirmation.startswith(phrase + " ")
            for phrase in no_phrases
        ):

            pending_explicit_memory = None

            response = "No problem. I won't save that."

            print("[EDITH MEMORY] Response:", response)
            respond(response)

            return

        else:

            response = (
                "I haven't saved it yet. "
                "Please say yes to save it, or no to cancel."
            )

            respond(response)

            return

    # ==========================================
    # COMMAND: SAVE EXPLICIT MEMORY
    # ==========================================

    memory_command = command.strip()

    if memory_command.startswith("edith"):
        memory_command = memory_command[5:].lstrip(" ,.!?")

    remember_phrases = [
        "please remember that",
        "please remember this",
        "remember that",
        "remember this",
        "don't forget that",
        "dont forget that"
    ]

    for phrase in remember_phrases:

        if memory_command.startswith(phrase):

            memory_content = memory_command[len(phrase):].strip()
            memory_content = memory_content.strip(" .,!?")

            if memory_content:

                # Hold the memory temporarily.
                # Do not save it until the user confirms.
                pending_explicit_memory = memory_content

                response = (
                    "Just to confirm, should I remember that "
                    + memory_content
                    + "?"
                )

            else:
                response = "What would you like me to remember?"

            print("[EDITH MEMORY] Response:", response)
            respond(response)

            return

    # ==========================================
    # COMMAND: EXPLICIT MEMORY RETRIEVAL
    # ==========================================

    explicit_memory_phrases = [
        "where did i put",
        "where did i leave",
        "where did i keep",
        "where do i keep",
        "where do i put",
        "where are my",
        "where is my",
        "where can i find",
        "where have i put",
        "what did i tell you to remember",
        "what did i ask you to remember",
        "what do you remember about",
        "do you remember that i",
        "when did i tell you",
        "when did i ask you",
        "when exactly did i tell you"
    ]

    if any(phrase in command for phrase in explicit_memory_phrases):

        print("[EDITH MEMORY] Searching explicit memories...")

        memories = vision.memory.search_explicit_memories(
            command,
            limit=5
        )

        print("\n[EDITH MEMORY] Search results:")

        for item in memories:
            print(
                f"ID: {item['id']} | "
                f"Relevance: {item['relevance']} | "
                f"Date: {item['timestamp']} | "
                f"Memory: {item['content']}"
            )

        if memories:

            best_memory = memories[0]

            content = best_memory["content"]
            timestamp = best_memory["timestamp"]

            exact_date = any(phrase in command for phrase in [
                "when did i tell you",
                "when did i ask you",
                "when exactly did i tell you"
            ])

            date_text = format_memory_date(
                timestamp,
                exact=exact_date
            )

            if exact_date:
                response = f"You told me on {date_text}: {content}"
            else:
                response = f"You told me {date_text} that {content}"


        else:

            visual = vision.memory.search_visual_memories(command, limit=1)

            if visual and visual[0].get("scene_description"):

                when = format_memory_date(visual[0]["captured_at"])

                response = (

                    f"{when.capitalize()}, I saw: "

                    f"{visual[0]['scene_description']}"

                )

            else:

                if is_visual_question(command):
                    answer_live_visual_question(command, audio_data=audio_data, precomputed_result=gemini_result)
                    return

                response = "I couldn't find that in my memories."

        print("[EDITH MEMORY] Response:", response)

        respond(response)

        return

    # ==========================================
    # COMMAND: VISUAL MEMORY RETRIEVAL
    # ==========================================

    if any(phrase in command for phrase in [
        "do you remember",
        "did you see earlier",
        "what did you see earlier",
        "remember the",
        "what was there before",
        "what did you see before",
        "when did you see",
        "when was that",
        "what date",
        "which date",
        "when exactly",
        "exactly when"
    ]):

        print("[EDITH MEMORY] Searching visual memories...")

        # General questions should retrieve recent visual memories.
        general_recall_phrases = [
            "what did you see earlier",
            "what did you see before",
            "what was there before",
            "what have you seen",
            "do you remember what you saw",
            "describe what you saw earlier"
        ]

        if any(phrase in command for phrase in general_recall_phrases):

            print("[EDITH MEMORY] Retrieving recent visual memories...")

            recent_records = vision.memory.get_recent_memories(limit=5)

            memories = []

            for record in recent_records:

                memory_data = vision.memory.get_visual_memory(record[0])

                if memory_data:
                    memories.append(memory_data)

        else:

            # Specific questions should use keyword search.
            memories = vision.memory.search_visual_memories(
                command,
                limit=5
            )

        if memories:

            # Keep only memories that contain useful scene descriptions.
            valid_memories = []

            for memory in memories:

                description = memory.get("scene_description")

                if description and description.strip():
                    valid_memories.append(memory)

            # Remove exact duplicate descriptions.
            unique_descriptions = []
            seen_descriptions = set()

            for memory in valid_memories:

                description = memory["scene_description"].strip()
                normalised = description.lower().strip(" .!?")

                if normalised not in seen_descriptions:
                    seen_descriptions.add(normalised)
                    unique_descriptions.append(description)

            exact_date = any(phrase in command for phrase in [
                "when did you see",
                "when was that",
                "what date",
                "which date",
                "when exactly",
                "exactly when"
            ])

            if valid_memories:

                best_memory = valid_memories[0]

                date_text = format_memory_date(
                    best_memory["captured_at"],
                    exact=exact_date
                )

                if exact_date:

                    response = (
                        f"I saw that on {date_text}. "
                        f"{unique_descriptions[0]}"
                    )

                elif len(unique_descriptions) == 1:

                    response = (
                        f"{date_text.capitalize()}, "
                        f"{unique_descriptions[0]}"
                    )

                else:

                    # Mention the date once and combine the remembered scenes.
                    response = (
                        f"{date_text.capitalize()}, "
                        f"I noticed a few things. "
                        f"{unique_descriptions[0]}"
                    )

                    for description in unique_descriptions[1:]:

                        # Avoid repeating the date/introduction for every memory.
                        response += (
                            " I also noticed "
                            + description[0].lower()
                            + description[1:]
                        )

            else:

                response = (
                    "I remember capturing some images, "
                    "but I don't have enough details to describe them."
                )

        else:

            response = (
                "I couldn't find anything matching that "
                "in my visual memories."
            )

        print("[EDITH MEMORY] Response:", response)

        respond(response)

        return

    # ==========================================
    # COMMAND 1: GREETING
    # ==========================================

    # ==========================================
    # COMMAND: VISUAL TRACKING MEMORY
    # ==========================================

    event_response = get_visual_event_response(command)

    if event_response is not None:

        print("[EDITH VISUAL MEMORY] Response:", event_response)

        respond(event_response)

        return

    # Accept ordinary greetings with or without the EDITH wake name.
    # Previously, only "hi edith"/"hello edith"/"hey edith" matched,
    # so a plain "Hi." was incorrectly forwarded to Gemini.
    is_greeting = bool(
        re.fullmatch(
            r"(?:hi|hello|hey)(?:\s+edith)?[.!?,\s]*",
            command
        )
    ) or command in {"edith hi", "edith hello", "edith hey"}

    if is_greeting:

        if random.random() < 0.25:
            speak("One moment, please.")

        print("[EDITH] Hello! I'm listening.")
        speak("Hello! I'm listening.")

    # ==========================================
    # COMMAND 2: OBJECT DETECTION
    # ==========================================

    elif any(phrase in command for phrase in [
        "what can you see",
        "what do you see",
        "identify objects",
        "detect objects"
    ]) and not command.startswith("describe"):

        speak("Give me a moment. I'm identifying the objects.")

        print("[EDITH] Using Gemini vision for object recognition...")

        try:
            # Gemini Live already receives the continuous camera feed.
            # Ask it to analyse its newest frame instead of opening a second
            # camera connection or loading the local YOLO model.
            visual_prompt = (
                "Analyse the newest camera frame from my live feed. "
                "Identify the clearly visible objects in the scene. "
                "Give a concise spoken-style list, mentioning each object's "
                "approximate position in the image (left, centre, right, "
                "foreground or background) when clear. Mention important "
                "visual details only when they help distinguish an object. "
                "Do not guess or list objects that are not clearly visible. "
                "If no identifiable objects are visible, say so."
            )

            if answer_with_gemini(visual_prompt):
                print("[EDITH] Gemini visual object recognition completed.")
            else:
                # Keep the proven local detector as a safety fallback if
                # Gemini Live is unavailable or returns no usable response.
                print("[EDITH] Gemini unavailable; falling back to local YOLO.")
                image = capture_image()
                if not image:
                    raise RuntimeError("The camera returned an empty image.")
                detection_result = run_object_detection(image)
                display_results(detection_result)

                detections = detection_result.get("detections", [])
                if detections:
                    detected_objects = []
                    for detection in detections:
                        name = detection["class_name"].replace("_", " ")
                        position = get_object_position(detection)
                        description = f"{name} {position}"
                        if description not in detected_objects:
                            detected_objects.append(description)
                    respond("I can see " + ", ".join(detected_objects) + ".")
                else:
                    respond("I couldn't identify any objects.")

        except Exception as error:
            print("[EDITH ERROR] Object recognition failed:", error)
            traceback.print_exc()
            respond(
                "I couldn't identify the objects just now. "
                "Please check the camera connection and try again."
            )

    # ==========================================
    # COMMAND 3: SCENE DESCRIPTION
    # ==========================================

    # ==========================================

    # COMMAND 3: SCENE DESCRIPTION

    # ==========================================

    elif is_visual_question(command):

        answer_live_visual_question(
            command,
            audio_data=audio_data,
            precomputed_result=gemini_result,
        )

    else:
        if not answer_with_gemini(
            text,
            audio_data=audio_data,
            precomputed_result=gemini_result,
        ):
            print("[EDITH] Gemini is unavailable and no local command matched.")
            speak("I couldn't process that request right now.")



def run_text_mode():
    """Run EDITH from the Mac terminal without microphone or ESP32 hardware."""
    os.environ.setdefault("EDITH_TTS_OUTPUT", "local")
    start_gemini_live()

    print("\n========================================")
    print("       EDITH MAC DESKTOP MODE")
    print("========================================")
    print("Type a command as if you were speaking to EDITH.")
    print("Set EDITH_IMAGE_PATH in .env to use a local image.")
    print("Type 'exit' to finish.\n")

    try:
        while True:
            try:
                command = input("[YOU] ").strip()
            except EOFError:
                break

            if command.lower() in ("exit", "quit", "stop"):
                break

            if not command:
                continue

            try:
                process_command(command)
            except Exception as error:
                print("[EDITH DESKTOP] Command failed:", error)
                traceback.print_exc()

    except KeyboardInterrupt:
        print("\n[EDITH] Desktop session interrupted.")

    finally:
        close_gemini_live()
        close_moondream_session()
        print("[EDITH] Desktop session ended.")



# ==========================================
# WAV RECORDING
# ==========================================

def save_wav(audio_data):

    TEMP_DIR.mkdir(parents=True, exist_ok=True)

    wav_path = TEMP_DIR / "edith_current_utterance.wav"

    with wave.open(str(wav_path), "wb") as wav:

        wav.setnchannels(CHANNELS)
        wav.setsampwidth(SAMPLE_WIDTH)
        wav.setframerate(SAMPLE_RATE)

        wav.writeframes(audio_data)

    return wav_path


# ==========================================
# SPEECH RECOGNITION WORKER
# ==========================================


def transcribe_with_gemini(audio_data):
    """Transcribe one completed utterance with Gemini Flash-Lite.

    Gemini 3.5 Transcribe is currently exposed through a different API path
    from the v1 generateContent endpoint used by this API-key client. Use
    Flash-Lite's native audio understanding here to avoid a guaranteed 404;
    Whisper remains the final local fallback in transcription_worker().
    """
    try:
        from google import genai
        from google.genai import types
    except ImportError as error:
        raise RuntimeError("The google-genai package is required for Gemini transcription.") from error

    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is missing.")

    global _GEMINI_TRANSCRIPTION_CLIENT
    if _GEMINI_TRANSCRIPTION_CLIENT is None:
        _GEMINI_TRANSCRIPTION_CLIENT = genai.Client(api_key=api_key)

    wav_path = save_wav(audio_data)
    audio_part = types.Part.from_bytes(
        data=wav_path.read_bytes(),
        mime_type="audio/wav",
    )
    prompt_part = types.Part.from_text(
        text=(
            "Transcribe the spoken audio verbatim. Return only the words "
            "spoken by the user. Do not answer the speaker, interpret the "
            "request, or add commentary. Preserve command wording. "
            "The speaker may be giving short commands to an AI assistant "
            "named EDITH. Pay close attention to the exact first word."
        )
    )

    response = _GEMINI_TRANSCRIPTION_CLIENT.models.generate_content(
        model="gemini-3.5-flash-lite",
        contents=[audio_part, prompt_part],
        config=types.GenerateContentConfig(temperature=0),
    )
    transcript = str(getattr(response, "text", "") or "").strip()
    if not transcript:
        raise RuntimeError("Gemini Flash-Lite returned an empty transcript.")
    return transcript


_GEMINI_TRANSCRIPTION_CLIENT = None


def transcription_worker():
    global last_activity_time

    print("[EDITH] Speech recognition worker started.")

    # Whisper remains available as a fallback if Gemini transcription fails.
    try:
        import mlx_whisper
        whisper_available = True
        print("[EDITH] Whisper fallback engine ready.")
    except Exception as error:
        mlx_whisper = None
        whisper_available = False
        print("[EDITH] Whisper fallback unavailable:", error)

    while True:
        try:
            audio_data = audio_queue.get(timeout=1)
        except queue.Empty:
            if time.monotonic() - last_activity_time >= IDLE_TIMEOUT:
                speak("I'm here if you need anything.")
                last_activity_time = time.monotonic()
            continue

        if audio_data is None:
            audio_queue.task_done()
            break

        try:
            text = ""

            # Dedicated Gemini speech-to-text model; Live is reserved for
            # camera-aware conversation and receives recognised text only.
            try:
                print("\n[EDITH] Transcribing speech with Gemini Flash-Lite...")
                text = normalize_transcription(transcribe_with_gemini(audio_data))
            except Exception as error:
                print("[EDITH] Gemini transcription failed:", error)

            # Keep the existing local Whisper fallback for resilience.
            if not text and whisper_available:
                try:
                    wav_path = save_wav(audio_data)
                    print("[EDITH] Falling back to Whisper transcription...")
                    transcription_start = time.time()
                    result = mlx_whisper.transcribe(
                        str(wav_path),
                        path_or_hf_repo=MODEL,
                        language="en",
                        task="transcribe",
                        initial_prompt=(
                            "EDITH is the name of an AI assistant. "
                            "Common commands include describe what you can see, "
                            "what can you see, and identify objects."
                        ),
                    )
                    text = normalize_transcription(str(result.get("text") or "").strip())
                    if not text:
                        print("[EDITH] Whisper returned no usable words.")
                    print(
                        f"[EDITH] Whisper processing time: "
                        f"{time.time() - transcription_start:.2f} seconds"
                    )
                except Exception as error:
                    print("[EDITH] Whisper fallback failed:", error)
                    traceback.print_exc()

            print("\n================================")
            print("         EDITH HEARD")
            print("================================")
            if text:
                print(text)
            else:
                print("[EDITH] No speech recognised.")
            print("================================\n")

            if text:
                # TEMPORARY RECOVERY MODE: process every recognised utterance
                # directly; do not require the "Hey EDITH" wake phrase.
                command = text.strip()
                print(f"[EDITH] Accepted command (wake phrase disabled): {command}")
                try:
                    vision.memory.save_conversation(
                        role="user",
                        content=command,
                    )
                except Exception as error:
                    print("[EDITH MEMORY] Could not save user message:", error)

                process_command(command)
                last_activity_time = time.monotonic()

        except Exception as error:
            print("[EDITH] Transcription error:", error)
            traceback.print_exc()
        finally:
            audio_queue.task_done()
            # Resume listening only after transcription AND command handling finish.
            command_processing.clear()


# ==========================================
# SILERO VAD PROCESSING
# ==========================================

def balanced_filter_audio(audio_chunk):
    """Apply a gentle stateful high-pass filter to reduce low-frequency rumble."""
    global _HPF_PREVIOUS_INPUT, _HPF_PREVIOUS_OUTPUT

    if len(audio_chunk) != CHUNK_BYTES:
        return audio_chunk

    samples = struct.unpack("<" + "h" * CHUNK_SAMPLES, audio_chunk)
    filtered = []

    previous_input = _HPF_PREVIOUS_INPUT
    previous_output = _HPF_PREVIOUS_OUTPUT

    for sample in samples:
        current_input = float(sample)
        current_output = _HPF_ALPHA * (
            previous_output + current_input - previous_input
        )
        current_output = max(-32768.0, min(32767.0, current_output))
        filtered.append(int(round(current_output)))
        previous_input = current_input
        previous_output = current_output

    _HPF_PREVIOUS_INPUT = previous_input
    _HPF_PREVIOUS_OUTPUT = previous_output

    return struct.pack("<" + "h" * CHUNK_SAMPLES, *filtered)


def detect_speech(vad_model, audio_chunk):

    # Convert 16-bit PCM into normalized float audio.
    samples = struct.unpack(
        "<" + "h" * CHUNK_SAMPLES,
        audio_chunk
    )

    audio_tensor = torch.tensor(
        samples,
        dtype=torch.float32
    ) / 32768.0

    with torch.inference_mode():
        probability = vad_model(
            audio_tensor,
            SAMPLE_RATE
        ).item()

    return probability


# ==========================================
# MAIN LISTENING SYSTEM
# ==========================================

def main(vad_model):
    global last_activity_time

    print("========================================")
    print("       EDITH AUTOMATIC LISTENING")
    print("========================================")

    start_gemini_live()

    # Use the MacBook's built-in microphone directly. This bypasses the
    # ESP32/INMP441 UDP path while keeping the existing VAD/transcription flow.
    try:
        import sounddevice as sd
    except ImportError as error:
        raise RuntimeError(
            "Mac microphone input requires sounddevice. Install it with: "
            "python -m pip install sounddevice"
        ) from error

    try:
        input_stream = sd.RawInputStream(
            samplerate=SAMPLE_RATE,
            blocksize=CHUNK_SAMPLES,
            channels=1,
            dtype="int16",
        )
        input_stream.start()
    except Exception as error:
        raise RuntimeError(
            "Could not open the MacBook microphone. Check macOS microphone "
            "permission for Terminal/your IDE and the selected input device."
        ) from error

    print("[EDITH] MacBook microphone ready (16 kHz, mono, 16-bit PCM).")

    worker = threading.Thread(
        target=transcription_worker,
        daemon=True
    )

    worker.start()

    print("[EDITH] Silero VAD ready!")
    print("[EDITH] Balanced noise filter enabled (100 Hz high-pass).")
    print("[EDITH] Wake phrase disabled; recognised speech is processed directly.")
    print("[EDITH] Listening continuously through the MacBook microphone.")

    # ======================================
    # LISTENING STATE
    # ======================================

    voice_active = False

    speech_count = 0
    silence_count = 0

    pre_roll = deque(maxlen=PRE_ROLL_CHUNKS)

    current_utterance = []

    
    # Capture the first five seconds of raw Mac microphone PCM for diagnostics.
    debug_capture = bytearray()
    debug_capture_target_bytes = SAMPLE_RATE * SAMPLE_WIDTH * 5
    debug_capture_saved = False

    total_packets = 0
    last_packet_time = time.monotonic()
    last_diagnostic_time = time.monotonic()
    diagnostic_chunks = 0
    diagnostic_rms_sum = 0.0
    diagnostic_probability_max = 0.0
    diagnostic_raw_peak = 0
    diagnostic_clipped_samples = 0
    diagnostic_raw_sample_count = 0

    mic_paused = False

    try:

        while True:

            # Check whether the transcription worker is still running.
            if not worker.is_alive():
                print(
                    "[EDITH ERROR] Transcription worker stopped. "
                    "Stopping the listening system."
                )
                break

            # Actually stop the PortAudio input stream while EDITH is busy.
            # Merely discarding chunks still leaves the microphone capturing.
            if speaking.is_set() or command_processing.is_set():
                voice_active = False
                speech_count = 0
                silence_count = 0
                pre_roll.clear()
                current_utterance = []

                if not mic_paused:
                    try:
                        input_stream.stop()
                        mic_paused = True
                        print("[EDITH MIC] Microphone capture paused during processing.")
                    except Exception as error:
                        print("[EDITH MIC ERROR] Could not pause microphone:", error)

                time.sleep(0.05)
                continue

            # Restart capture only after the complete command and response finish.
            if mic_paused:
                try:
                    input_stream.start()
                    mic_paused = False
                    print("[EDITH MIC] Microphone capture resumed.")
                    pre_roll.clear()
                except Exception as error:
                    print("[EDITH MIC ERROR] Could not resume microphone:", error)
                    time.sleep(0.25)
                    continue

            try:
                audio_chunk, overflowed = input_stream.read(CHUNK_SAMPLES)
                if overflowed:
                    print("[EDITH MIC] Input overflow; one audio block may have been dropped.")
            except Exception as error:
                print("[EDITH MIC ERROR] Could not read Mac microphone:", error)
                time.sleep(0.1)
                continue

            if len(audio_chunk) != CHUNK_BYTES:
                continue

            total_packets += 2

            if not debug_capture_saved:
                remaining = debug_capture_target_bytes - len(debug_capture)
                debug_capture.extend(audio_chunk[:remaining])
                if len(debug_capture) >= debug_capture_target_bytes:
                    try:
                        TEMP_DIR.mkdir(parents=True, exist_ok=True)
                        debug_path = TEMP_DIR / "edith_mic_debug.wav"
                        with wave.open(str(debug_path), "wb") as debug_wav:
                            debug_wav.setnchannels(CHANNELS)
                            debug_wav.setsampwidth(SAMPLE_WIDTH)
                            debug_wav.setframerate(SAMPLE_RATE)
                            debug_wav.writeframes(bytes(debug_capture))
                        debug_capture_saved = True
                        print(
                            f"[EDITH MIC DIAGNOSTIC] Saved 5-second raw "
                            f"microphone recording: {debug_path}"
                        )
                    except Exception as error:
                        debug_capture_saved = True
                        print("[EDITH MIC DIAGNOSTIC] Could not save raw recording:", error)

            # Measure Mac microphone PCM before filtering.
            raw_samples = struct.unpack(
                "<" + "h" * CHUNK_SAMPLES,
                audio_chunk
            )
            diagnostic_raw_peak = max(
                diagnostic_raw_peak,
                max(abs(sample) for sample in raw_samples)
            )
            diagnostic_clipped_samples += sum(
                1 for sample in raw_samples if abs(sample) >= 32700
            )
            diagnostic_raw_sample_count += len(raw_samples)

            # Apply the same gentle filter to VAD input and the recorded
            # utterance so speech detection and transcription hear matching audio.
            audio_chunk = balanced_filter_audio(audio_chunk)

            # ==================================
            # NEURAL SPEECH DETECTION
            # ==================================

            probability = detect_speech(
                vad_model,
                audio_chunk
            )

            # Low-rate diagnostics distinguish a dead UDP stream, silent PCM,
            # and a VAD threshold problem without flooding the terminal.
            samples_for_rms = struct.unpack(
                "<" + "h" * CHUNK_SAMPLES,
                audio_chunk
            )
            chunk_rms = (
                sum(sample * sample for sample in samples_for_rms)
                / CHUNK_SAMPLES
            ) ** 0.5
            diagnostic_chunks += 1
            diagnostic_rms_sum += chunk_rms
            diagnostic_probability_max = max(
                diagnostic_probability_max,
                probability
            )

            now = time.monotonic()
            if now - last_diagnostic_time >= 2.0:
                average_rms = (
                    diagnostic_rms_sum / diagnostic_chunks
                    if diagnostic_chunks else 0.0
                )
                print(
                    "[EDITH MIC DIAGNOSTIC] "
                    f"Mac mic blocks={total_packets // 2} | "
                    f"RMS={average_rms:.0f} | "
                    f"raw peak={diagnostic_raw_peak} | "
                    f"clipped={diagnostic_clipped_samples}/"
                    f"{diagnostic_raw_sample_count} samples | "
                    f"peak VAD={diagnostic_probability_max:.3f} | "
                    f"threshold={START_THRESHOLD:.2f}"
                )
                last_diagnostic_time = now
                diagnostic_chunks = 0
                diagnostic_rms_sum = 0.0
                diagnostic_probability_max = 0.0
                diagnostic_raw_peak = 0
                diagnostic_clipped_samples = 0
                diagnostic_raw_sample_count = 0

            # ==================================
            # WAITING FOR SPEECH
            # ==================================

            if not voice_active:

                pre_roll.append(audio_chunk)

                if probability >= START_THRESHOLD:
                    speech_count += 1
                else:
                    speech_count = 0

                if speech_count >= START_CHUNKS:

                    voice_active = True
                    last_activity_time = time.monotonic()

                    current_utterance = list(pre_roll)
                    silence_count = 0

                    print(
                        f"\n[EDITH] Speech detected! "
                        f"Probability: {probability:.2f}"
                    )

            # ==================================
            # RECORDING SPEECH
            # ==================================

            else:

                current_utterance.append(audio_chunk)

                if probability < STOP_THRESHOLD:
                    silence_count += 1
                else:
                    silence_count = 0

                # Finish after sufficient silence.
                if silence_count >= STOP_CHUNKS:

                    voice_active = False

                    complete_audio = b"".join(current_utterance)

                    duration = (
                        len(complete_audio)
                        / (SAMPLE_RATE * SAMPLE_WIDTH)
                    )

                    print(
                        f"[EDITH] Recording complete: "
                        f"{duration:.2f} seconds"
                    )

                    # Lock listening immediately, before the worker starts. This
                    # prevents a second utterance being recorded during processing.
                    command_processing.set()
                    queued = False
                    try:
                        audio_queue.put_nowait(complete_audio)
                        queued = True

                    except queue.Full:
                        print(
                            "[EDITH WARNING] Audio queue full. "
                            "Discarding the oldest pending recording."
                        )

                        try:
                            audio_queue.get_nowait()
                            audio_queue.task_done()
                        except queue.Empty:
                            pass

                        try:
                            audio_queue.put_nowait(complete_audio)
                            queued = True
                        except queue.Full:
                            print("[EDITH WARNING] Could not queue the latest recording.")

                    if not queued:
                        command_processing.clear()

                    current_utterance = []

                    speech_count = 0
                    silence_count = 0

                    pre_roll.clear()

                    if queued:
                        print("[EDITH] Command queued. Microphone paused until processing finishes.")
                    else:
                        print("[EDITH] Listening for your next command...")

    except KeyboardInterrupt:
        print("\n[EDITH] Shutting down...")


    finally:

        input_stream.stop()
        input_stream.close()

        # Submit any unfinished recording.

        if current_utterance:

            remaining_audio = b"".join(current_utterance)

            if len(remaining_audio) >= CHUNK_BYTES:
                audio_queue.put(remaining_audio)

        audio_queue.put(None)

        worker.join()
        close_gemini_live()
        close_moondream_session()

        print("[EDITH] Audio system stopped.")


# ==========================================
# START EDITH
# ==========================================

if __name__ == "__main__":

    print("[EDITH] Loading Silero VAD...")

    vad_model = load_silero_vad()
    vad_model.eval()

    print("[EDITH] Silero VAD loaded successfully!")
    print("[EDITH] Device: CPU")

    main(vad_model)

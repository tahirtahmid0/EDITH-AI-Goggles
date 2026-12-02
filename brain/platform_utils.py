"""Cross-platform helpers for EDITH (macOS, Windows and Linux).

Everything operating-system specific lives here: choosing the PyTorch device,
finding FFmpeg, speaking text aloud and playing WAV files. Nothing in this
module raises when a tool is missing; it prints a hint and returns False so
EDITH keeps running (Gemini audio, typed mode and the ESP32 path still work).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

IS_MACOS = sys.platform == "darwin"
IS_WINDOWS = sys.platform.startswith("win")
IS_LINUX = sys.platform.startswith("linux")


# ------------------------------------------------------------------
# PyTorch device
# ------------------------------------------------------------------

def get_torch_device() -> str:
    """Return "cuda", "mps" or "cpu". Override with EDITH_DEVICE."""
    import torch

    forced = os.getenv("EDITH_DEVICE", "").strip().lower()
    if forced in ("cpu", "cuda", "mps"):
        return forced
    if torch.cuda.is_available():
        return "cuda"
    mps = getattr(torch.backends, "mps", None)
    if mps is not None and mps.is_available():
        return "mps"
    return "cpu"


def synchronize_torch_device(device: str) -> None:
    import torch

    if device == "cuda":
        torch.cuda.synchronize()
    elif device == "mps":
        torch.mps.synchronize()


def empty_torch_cache(device: str) -> None:
    import torch

    if device == "cuda":
        torch.cuda.empty_cache()
    elif device == "mps":
        torch.mps.empty_cache()


# ------------------------------------------------------------------
# FFmpeg
# ------------------------------------------------------------------

def find_ffmpeg() -> str:
    """Return the FFmpeg executable: FFMPEG_PATH, then PATH, then common spots."""
    configured = os.getenv("FFMPEG_PATH", "").strip()
    if configured:
        return configured
    found = shutil.which("ffmpeg")
    if found:
        return found
    for candidate in (
        "/opt/homebrew/bin/ffmpeg",   # macOS, Apple Silicon Homebrew
        "/usr/local/bin/ffmpeg",      # macOS Intel Homebrew / Linux
        "/usr/bin/ffmpeg",            # Linux packages
    ):
        if Path(candidate).is_file():
            return candidate
    return "ffmpeg"  # let the OS report "not found" with a clear error


# ------------------------------------------------------------------
# Text to speech
# ------------------------------------------------------------------

_MISSING_TTS_HINT = (
    "[EDITH] No local text-to-speech engine found. Install one "
    "(Linux: `sudo apt install espeak-ng`) or set EDITH_TTS_OUTPUT=silent."
)
_warned_missing_tts = False

_WINDOWS_SPEAK = (
    "Add-Type -AssemblyName System.Speech;"
    "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer;"
    "$s.Speak($env:EDITH_SPEECH_TEXT)"
)
_WINDOWS_SYNTH = (
    "Add-Type -AssemblyName System.Speech;"
    "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer;"
    "$s.SetOutputToWaveFile($env:EDITH_SPEECH_FILE);"
    "$s.Speak($env:EDITH_SPEECH_TEXT);"
    "$s.Dispose()"
)


def _powershell() -> str | None:
    return shutil.which("powershell") or shutil.which("pwsh")


def _linux_tts() -> list[str] | None:
    for name in ("espeak-ng", "espeak"):
        exe = shutil.which(name)
        if exe:
            return [exe]
    return None


def speak_locally(text: str, timeout: int = 60) -> bool:
    """Speak text through this computer's speakers. Returns True on success."""
    global _warned_missing_tts

    if IS_MACOS:
        subprocess.run(["/usr/bin/say", text], check=True, timeout=timeout)
        return True

    if IS_WINDOWS:
        shell = _powershell()
        if shell:
            subprocess.run(
                [shell, "-NoProfile", "-Command", _WINDOWS_SPEAK],
                check=True,
                timeout=timeout,
                env={**os.environ, "EDITH_SPEECH_TEXT": text},
            )
            return True
    else:
        engine = _linux_tts()
        if engine:
            subprocess.run([*engine, text], check=True, timeout=timeout)
            return True
        spd = shutil.which("spd-say")
        if spd:
            subprocess.run([spd, "-w", text], check=True, timeout=timeout)
            return True

    if not _warned_missing_tts:
        print(_MISSING_TTS_HINT)
        _warned_missing_tts = True
    return False


def synthesize_speech_to_file(text: str, directory: Path, timeout: int = 30) -> Path:
    """Render text to an audio file FFmpeg can read (for the ESP32 speaker path)."""
    directory = Path(directory)

    if IS_MACOS:
        path = directory / "speech.aiff"
        subprocess.run(["/usr/bin/say", "-o", str(path), text], check=True, timeout=timeout)
        return path

    path = directory / "speech.wav"

    if IS_WINDOWS:
        shell = _powershell()
        if not shell:
            raise RuntimeError("PowerShell is required for Windows text-to-speech.")
        subprocess.run(
            [shell, "-NoProfile", "-Command", _WINDOWS_SYNTH],
            check=True,
            timeout=timeout,
            env={
                **os.environ,
                "EDITH_SPEECH_TEXT": text,
                "EDITH_SPEECH_FILE": str(path),
            },
        )
        return path

    engine = _linux_tts()
    if not engine:
        raise RuntimeError(_MISSING_TTS_HINT)
    subprocess.run([*engine, "-w", str(path), text], check=True, timeout=timeout)
    return path


# ------------------------------------------------------------------
# WAV playback
# ------------------------------------------------------------------

def play_wav(path: Path, timeout: int = 90) -> bool:
    """Play a WAV file on this computer's speakers. Returns True on success."""
    path = str(path)

    if IS_MACOS:
        subprocess.run(["/usr/bin/afplay", path], check=True, timeout=timeout)
        return True

    if IS_WINDOWS:
        import winsound

        winsound.PlaySound(path, winsound.SND_FILENAME)
        return True

    for command in (
        ["paplay", path],
        ["aplay", "-q", path],
        ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", path],
        ["play", "-q", path],
    ):
        exe = shutil.which(command[0])
        if exe:
            subprocess.run([exe, *command[1:]], check=True, timeout=timeout)
            return True

    print(
        "[EDITH] No audio player found. Install one "
        "(Linux: `sudo apt install alsa-utils` or `pulseaudio-utils`)."
    )
    return False

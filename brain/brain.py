import os
import time
import gc
import requests
import torch
import sys
import traceback

from io import BytesIO
from pathlib import Path
from PIL import Image
from dotenv import load_dotenv
from ultralytics import YOLO


# ==========================================
# EDITH - VISION AI
# ESP32-CAM + YOLO11n
# ==========================================

BRAIN_DIR = Path(__file__).resolve().parent

if str(BRAIN_DIR) not in sys.path:
    sys.path.insert(0, str(BRAIN_DIR))

import memory

BASE_DIR = Path(__file__).resolve().parent.parent

MODELS_DIR = BASE_DIR / "models"
TEMP_DIR = BASE_DIR / "temp"

YOLO_MODEL_PATH = MODELS_DIR / "yolo" / "yolo11n.pt"
INPUT_PATH = TEMP_DIR / "edith_input.jpg"

# ==========================================
# EDITH VISUAL MEMORY STATE
# ==========================================

CURRENT_MEMORY_ID = None

CAMERA_WIDTH = 640
CAMERA_HEIGHT = 480

YOLO_CONFIDENCE = 0.30
YOLO_IMAGE_SIZE = 640

# Open-vocabulary detection (YOLO-World): find objects by name, without
# retraining. Off by default because the first use downloads model files.
OPEN_VOCAB_MODEL_NAME = "yolov8s-worldv2.pt"
OPEN_VOCAB_MODEL_PATH = MODELS_DIR / "yolo" / OPEN_VOCAB_MODEL_NAME
# Open-vocabulary scores are lower than closed-set YOLO scores.
OPEN_VOCAB_CONFIDENCE = 0.15

load_dotenv(BASE_DIR / ".env")

CAMERA_URL = os.getenv("CAMERA_URL")
LOCAL_IMAGE_PATH = os.getenv("EDITH_IMAGE_PATH")

# HTTP client for ESP32-CAM snapshot requests.
CAMERA_SESSION = requests.Session()

CAMERA_SESSION.headers.update({
    # ESP32-CAM's small HTTP server is more reliable when each snapshot
    # request closes cleanly instead of reusing an idle keep-alive socket.
    "Connection": "close",
    "Cache-Control": "no-cache",
})

TEMP_DIR.mkdir(parents=True, exist_ok=True)


# ==========================================
# DEVICE MANAGEMENT
# ==========================================

def get_device():

    if torch.backends.mps.is_available():
        return "mps"

    return "cpu"


def synchronize_device(device):

    if device == "mps":
        torch.mps.synchronize()


# ==========================================
# MEMORY MANAGEMENT
# ==========================================

def release_torch_memory(device):

    gc.collect()

    if device == "mps":
        torch.mps.empty_cache()


# ==========================================
# CAMERA CAPTURE
# ==========================================



def capture_local_image():
    """Load a local image for Mac-only development without an ESP32-CAM."""
    global CURRENT_MEMORY_ID

    if not LOCAL_IMAGE_PATH:
        raise ValueError("EDITH_IMAGE_PATH is not configured in .env")

    image_path = Path(LOCAL_IMAGE_PATH).expanduser()

    if not image_path.is_file():
        raise FileNotFoundError(
            f"Local test image does not exist: {image_path}"
        )

    with Image.open(image_path) as source:
        image = source.convert("RGB")

    try:
        width, height = image.size
        buffer = BytesIO()
        image.save(buffer, format="JPEG", quality=92)
        image_bytes = buffer.getvalue()
    finally:
        image.close()

    INPUT_PATH.write_bytes(image_bytes)

    try:
        CURRENT_MEMORY_ID = memory.save_visual_memory(
            image_bytes,
            source="local_test"
        )
    except Exception as error:
        CURRENT_MEMORY_ID = None
        print("[EDITH MEMORY] Could not archive local test image:", error)

    print(f"[EDITH] Using local test image: {image_path}")
    print(f"[EDITH] Image dimensions: {width} x {height}")
    print(f"[EDITH] Image size: {len(image_bytes)} bytes")

    if CURRENT_MEMORY_ID is not None:
        print(f"[EDITH MEMORY] Memory ID: {CURRENT_MEMORY_ID}")

    return image_bytes


def capture_image():

    global CURRENT_MEMORY_ID

    CURRENT_MEMORY_ID = None

    if LOCAL_IMAGE_PATH:
        return capture_local_image()

    print("\n[EDITH] Connecting to camera...")

    if not CAMERA_URL:
        raise ValueError("CAMERA_URL is missing from .env")

    image_bytes = None

    # Allow the ESP32-CAM multiple attempts to respond.
    MAX_ATTEMPTS = 3

    for attempt in range(1, MAX_ATTEMPTS + 1):

        try:

            print(
                f"[EDITH] Camera connection attempt "
                f"{attempt}/{MAX_ATTEMPTS}..."
            )

            start_time = time.perf_counter()

            with CAMERA_SESSION.get(
                    CAMERA_URL,
                    timeout=(5, 12),
                    stream=False
            ) as response:

                response.raise_for_status()

                image_bytes = response.content

            elapsed = time.perf_counter() - start_time

            transfer_speed = (
                len(image_bytes) / elapsed / 1024
                if elapsed > 0 else 0
            )

            print(f"[EDITH] Transfer time: {elapsed:.3f} seconds.")
            print(f"[EDITH] Transfer speed: {transfer_speed:.2f} KB/s.")

            # Validate the received JPEG.
            if not image_bytes.startswith(b"\xff\xd8"):
                raise ValueError("Camera did not return a valid JPEG.")

            with Image.open(BytesIO(image_bytes)) as image:
                image.verify()

            print(
                f"[EDITH] Camera responded in "
                f"{elapsed:.2f} seconds."
            )

            break


        except (

                requests.exceptions.RequestException,

                ValueError,

                OSError

        ) as error:

            print(f"[EDITH] Camera attempt {attempt} failed: {error}")

            if attempt == MAX_ATTEMPTS:
                raise

            print("[EDITH] Retrying in 2 seconds...")
            time.sleep(2)

    if image_bytes is None:
        raise RuntimeError("Could not capture an image from the camera.")

    # Read image dimensions.
    with Image.open(BytesIO(image_bytes)) as image:
        width, height = image.size

    # Save temporary image for the vision pipeline.
    INPUT_PATH.write_bytes(image_bytes)

    # Save permanent copy to EDITH's memory.
    # Save a permanent copy to EDITH's memory.
    # A memory failure must not stop the vision pipeline.

    try:

        CURRENT_MEMORY_ID = memory.save_visual_memory(
            image_bytes,
            source="camera"
        )

    except Exception as error:

        CURRENT_MEMORY_ID = None

        print(
            "[EDITH MEMORY] Could not save visual memory:",
            error
        )

    if CURRENT_MEMORY_ID is not None:
        print(f"[EDITH MEMORY] Memory ID: {CURRENT_MEMORY_ID}")
    else:
        print("[EDITH MEMORY] Image was not archived.")

    print("[EDITH] Camera connected!")
    print(f"[EDITH] Image dimensions: {width} x {height}")
    print(f"[EDITH] Image size: {len(image_bytes)} bytes")
    print(f"[EDITH] Saved: {INPUT_PATH}")

    return image_bytes


# ==========================================
# YOLO OBJECT DETECTION
# ==========================================

def load_open_vocab_model(class_names):
    """Load YOLO-World and set the object names it should look for."""
    from ultralytics import YOLOWorld

    if not OPEN_VOCAB_MODEL_PATH.exists():
        # Downloads the weights into models/yolo/ on first use.
        from ultralytics.utils.downloads import attempt_download_asset

        OPEN_VOCAB_MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
        attempt_download_asset(OPEN_VOCAB_MODEL_PATH)

    model = YOLOWorld(str(OPEN_VOCAB_MODEL_PATH))
    model.set_classes(list(class_names))
    return model


def detect_objects(image, custom_classes=None):
    """Detect objects with YOLO11n, or named objects with YOLO-World.

    When custom_classes is a list of object names, the open-vocabulary model
    searches only for those names.
    """

    print("\n[EDITH] YOLO object detection stage")

    open_vocab = bool(custom_classes)

    if not open_vocab and not YOLO_MODEL_PATH.exists():
        raise FileNotFoundError(
            f"YOLO model not found: {YOLO_MODEL_PATH}"
        )

    device = get_device()

    print("[EDITH] Selected device:", device)
    print(
        "[EDITH] Loading YOLO-World for:" if open_vocab
        else "[EDITH] Loading YOLO11n...",
        ", ".join(custom_classes) if open_vocab else "",
    )

    model = None
    results = None
    pil_image = None

    try:

        if open_vocab:
            model = load_open_vocab_model(custom_classes)
        else:
            model = YOLO(str(YOLO_MODEL_PATH))

        # Fix THOP / Python standard-library import collision.
        import thop

        thop_directory = str(Path(thop.__file__).resolve().parent)

        sys.path[:] = [
            path for path in sys.path
            if os.path.realpath(path or os.getcwd()) != thop_directory
        ]

        print("[EDITH] Python import paths checked.")

        with Image.open(BytesIO(image)) as source:
            pil_image = source.convert("RGB")

        print("[EDITH] Running object detection...")

        synchronize_device(device)

        start_time = time.perf_counter()

        results = model.predict(
            source=pil_image,
            device=device,
            imgsz=YOLO_IMAGE_SIZE,
            conf=OPEN_VOCAB_CONFIDENCE if open_vocab else YOLO_CONFIDENCE,
            verbose=False
        )

        synchronize_device(device)

        processing_time = time.perf_counter() - start_time

        detections = []

        for result in results:

            boxes = result.boxes

            if boxes is None or len(boxes) == 0:
                continue

            # Transfer detection tensors to CPU together.
            coordinates = boxes.xyxy.cpu().tolist()
            confidences = boxes.conf.cpu().tolist()
            class_ids = boxes.cls.cpu().tolist()

            for bbox, confidence, class_id in zip(
                coordinates,
                confidences,
                class_ids
            ):

                x1, y1, x2, y2 = map(int, bbox)

                class_id = int(class_id)

                detections.append({
                    "class_name": model.names[class_id],
                    "confidence": round(float(confidence), 3),
                    "bbox": [x1, y1, x2, y2]
                })



        # Save YOLO detections to visual memory.
        # Database errors must not interrupt object detection.

        if CURRENT_MEMORY_ID is not None and not open_vocab:

            try:

                updated = memory.update_visual_memory(
                    CURRENT_MEMORY_ID,
                    detections=detections
                )

                if updated:
                    print("[EDITH MEMORY] YOLO detections saved.")
                else:
                    print("[EDITH MEMORY] Could not update YOLO detections.")

            except Exception as error:

                print(
                    "[EDITH MEMORY] Failed to save YOLO detections:",
                    error
                )



        print(
            f"[EDITH] Detected {len(detections)} objects "
            f"in {processing_time:.3f} seconds."
        )

        return {
            "detection_count": len(detections),
            "detections": detections,
            "processing_time": round(processing_time, 3),
            "device": device
        }

    finally:

        # Release GPU-backed results before clearing memory.
        results = None
        pil_image = None
        model = None
        result = None
        boxes = None

        release_torch_memory(device)

        print("[EDITH] YOLO memory released.")


# ==========================================
# DISPLAY RESULTS
# ==========================================

def display_results(detection_result):

    print("\n================================")
    print("       EDITH VISION RESULTS")
    print("================================")

    print(
        "\nObjects detected:",
        detection_result["detection_count"]
    )

    print(
        "Detection device:",
        detection_result["device"]
    )

    print(
        "Detection time:",
        detection_result["processing_time"],
        "seconds"
    )

    for item in detection_result["detections"]:

        print("\nObject:", item["class_name"])
        print("Confidence:", item["confidence"])
        print("Bounding box:", item["bbox"])

    print("\n================================")


# ==========================================
# MAIN VISION PIPELINE
# ==========================================

def main():

    print("\n================================")
    print("        EDITH VISION AI")
    print("================================")

    try:

        # 1. Capture camera image
        original_image = capture_image()

        # 2. Run YOLO object detection
        detection_result = detect_objects(original_image)

        # 3. Display detection results
        display_results(detection_result)

        print("\n[EDITH] Vision pipeline completed!")

    except requests.exceptions.Timeout:
        print("[ERROR] Camera request timed out.")

    except requests.exceptions.ConnectionError as error:
        print("[ERROR] Camera connection problem:", error)

    except requests.exceptions.HTTPError as error:
        print("[ERROR] Camera HTTP error:", error)

    except Exception as error:
        print("\n[ERROR] Vision pipeline failed:")
        traceback.print_exc()


if __name__ == "__main__":
    main()

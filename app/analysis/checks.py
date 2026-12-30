"""Image analysis checks for the Intelligent Media Processing Pipeline.

All checks are heuristic and do NOT conclusively prove image tampering,
authenticity, or vehicle registration validity. They return structured
results with measurements and confidence scores where meaningful.
"""

import logging
import re
from datetime import datetime, timezone

import cv2
import numpy as np
from PIL import Image
import imagehash
import pytesseract

logger = logging.getLogger(__name__)

# --- Indian vehicle registration number patterns ---

# Current format: AA DD AA DDDD (e.g., MH12DE1234)
# State code (2 letters), District (1-2 digits), Series (1-2 letters), Number (1-4 digits)
INDIAN_PLATE_PATTERN = re.compile(
    r"^[A-Z]{2}[0-9]{1,2}[A-Z]{1,2}[0-9]{1,4}$"
)

# Older formats with longer series (e.g., DL1CAW1234 - 3 letter series)
INDIAN_PLATE_PATTERN_LENIENT = re.compile(
    r"^[A-Z]{2}[0-9]{1,2}[A-Z]{1,3}[0-9]{1,4}$"
)


# =====================================================================
# 1. Blur Detection
# =====================================================================

def check_blur(image: Image.Image) -> dict:
    """
    Detect blur using Laplacian variance.

    A low variance of the Laplacian indicates a blurry image.
    Cannot distinguish between motion blur and defocus blur.

    Returns:
        dict with keys: check_name, outcome, score, is_blurry, confidence, details
    """
    try:
        # Convert to grayscale
        gray = cv2.cvtColor(np.array(image), cv2.COLOR_RGB2GRAY)

        # Compute Laplacian variance
        laplacian_var = cv2.Laplacian(gray, cv2.CV_64F).var()

        # Threshold: images with variance < 100 are typically blurry
        # This is heuristic and varies by image resolution
        is_blurry = laplacian_var < 100.0

        # Confidence based on how far from threshold
        if laplacian_var < 50:
            confidence = 0.9  # Very likely blurry
        elif laplacian_var < 100:
            confidence = 0.7  # Likely blurry
        elif laplacian_var < 200:
            confidence = 0.5  # Uncertain
        else:
            confidence = 0.8  # Likely sharp

        outcome = "blurry" if is_blurry else "sharp"

        return {
            "check_name": "blur",
            "outcome": outcome,
            "score": round(float(laplacian_var), 2),
            "is_blurry": is_blurry,
            "confidence": confidence,
            "details": {
                "method": "Laplacian variance",
                "threshold": 100.0,
                "limitation": "Cannot distinguish motion blur from defocus blur",
            },
        }
    except Exception as exc:
        logger.error("Blur check failed: %s", exc)
        return {
            "check_name": "blur",
            "outcome": "error",
            "score": None,
            "is_blurry": None,
            "confidence": 0.0,
            "details": {"error": str(exc)},
        }


# =====================================================================
# 2. Brightness / Low-Light Detection
# =====================================================================

def check_brightness(image: Image.Image) -> dict:
    """
    Detect low-light conditions using mean pixel intensity.

    Grayscale mean intensity below a threshold indicates low light.
    Legitimate night photos may be flagged.

    Returns:
        dict with keys: check_name, outcome, score, is_low_light, confidence, details
    """
    try:
        gray = cv2.cvtColor(np.array(image), cv2.COLOR_RGB2GRAY)
        mean_brightness = float(gray.mean())

        # Threshold: mean intensity < 60 (out of 255) indicates low light
        is_low_light = mean_brightness < 60.0
        is_overexposed = mean_brightness > 240.0

        if is_low_light:
            outcome = "low_light"
        elif is_overexposed:
            outcome = "overexposed"
        else:
            outcome = "normal"

        # Confidence based on distance from normal range (60-240)
        if mean_brightness < 30:
            confidence = 0.9  # Very dark
        elif mean_brightness < 60:
            confidence = 0.7  # Dark
        elif mean_brightness > 240:
            confidence = 0.8  # Very bright
        else:
            confidence = 0.85  # Normal

        return {
            "check_name": "brightness",
            "outcome": outcome,
            "score": round(mean_brightness, 2),
            "is_low_light": is_low_light,
            "confidence": confidence,
            "details": {
                "method": "Mean grayscale intensity",
                "scale": "0-255",
                "low_light_threshold": 60.0,
                "overexposed_threshold": 240.0,
                "limitation": "Legitimate night photos may be flagged as low light",
            },
        }
    except Exception as exc:
        logger.error("Brightness check failed: %s", exc)
        return {
            "check_name": "brightness",
            "outcome": "error",
            "score": None,
            "is_low_light": None,
            "confidence": 0.0,
            "details": {"error": str(exc)},
        }


# =====================================================================
# 3. Dimensions and Format Validation
# =====================================================================

def check_dimensions(image: Image.Image) -> dict:
    """
    Validate image dimensions and format.

    Checks minimum/maximum dimensions and verifies format.

    Returns:
        dict with keys: check_name, outcome, score, is_valid, confidence, details
    """
    try:
        width, height = image.size
        fmt = image.format or "unknown"

        min_dim = 300
        max_dim = 5000

        issues = []
        if width < min_dim or height < min_dim:
            issues.append(f"Below minimum dimension {min_dim}px")
        if width > max_dim or height > max_dim:
            issues.append(f"Exceeds maximum dimension {max_dim}px")

        supported_formats = {"JPEG", "PNG", "WEBP"}
        if fmt.upper() not in supported_formats:
            issues.append(f"Unsupported format: {fmt}")

        is_valid = len(issues) == 0
        outcome = "valid" if is_valid else "invalid"

        # Confidence is high for dimension checks (direct measurement)
        confidence = 0.95 if is_valid else 0.9

        return {
            "check_name": "dimensions",
            "outcome": outcome,
            "score": None,
            "is_valid": is_valid,
            "confidence": confidence,
            "details": {
                "width": width,
                "height": height,
                "format": fmt,
                "min_dimension": min_dim,
                "max_dimension": max_dim,
                "issues": issues,
            },
        }
    except Exception as exc:
        logger.error("Dimensions check failed: %s", exc)
        return {
            "check_name": "dimensions",
            "outcome": "error",
            "score": None,
            "is_valid": None,
            "confidence": 0.0,
            "details": {"error": str(exc)},
        }


# =====================================================================
# 4. OCR Number Plate Extraction
# =====================================================================

def check_ocr(image: Image.Image) -> dict:
    """
    Extract text from image using Tesseract OCR.

    Focuses on vehicle number plate text extraction.
    OCR accuracy depends on image quality, plate angle, resolution.

    Returns:
        dict with keys: check_name, outcome, score, confidence, details
    """
    try:
        # Convert PIL to OpenCV format for preprocessing
        cv_image = cv2.cvtColor(np.array(image), cv2.COLOR_RGB2BGR)

        # Preprocess: convert to grayscale
        gray = cv2.cvtColor(cv_image, cv2.COLOR_BGR2GRAY)

        # Upscale image 2x to improve OCR on small plate regions
        upscaled = cv2.resize(gray, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC)

        # Contrast enhancement
        enhanced = cv2.equalizeHist(upscaled)

        # Try multiple PSM modes and select the best result
        whitelist = r"-c tessedit_char_whitelist=ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
        results = []

        for psm in [6, 7, 11]:
            custom_config = f"--oem 3 --psm {psm} {whitelist}"
            text = pytesseract.image_to_string(enhanced, config=custom_config).strip()
            data = pytesseract.image_to_data(enhanced, config=custom_config, output_type=pytesseract.Output.DICT)
            confidences = [int(c) for c in data["conf"] if int(c) > 0]
            avg_confidence = sum(confidences) / len(confidences) / 100.0 if confidences else 0.0

            results.append({
                "psm": psm,
                "text": text,
                "confidence": avg_confidence,
                "text_length": len(text),
            })

        # Select best result: prioritize non-empty text, then highest confidence
        best = None
        for r in results:
            if r["text"]:
                if best is None or r["confidence"] > best["confidence"]:
                    best = r

        if best is None:
            # No text found with any PSM mode; use PSM 7 result as baseline
            best = results[1]  # PSM 7 result

        text = best["text"].strip()
        confidence = best["confidence"]

        outcome = "text_found" if text else "no_text"

        return {
            "check_name": "ocr",
            "outcome": outcome,
            "score": None,
            "is_blurry": None,
            "confidence": round(confidence, 2),
            "details": {
                "extracted_text": text if text else None,
                "text_length": len(text),
                "avg_confidence": round(confidence, 2),
                "method": "Tesseract OCR (psm 6/7/11, alphanumeric whitelist, upscaled 2x)",
                "limitation": "OCR accuracy depends on image quality, plate angle, resolution, and lighting",
            },
        }
    except Exception as exc:
        logger.error("OCR check failed: %s", exc)
        return {
            "check_name": "ocr",
            "outcome": "error",
            "score": None,
            "confidence": 0.0,
            "details": {"error": str(exc)},
        }


# =====================================================================
# 5. Indian Vehicle Registration Number Validation
# =====================================================================

def check_indian_plate(ocr_text: str, ocr_confidence: float = 0.0) -> dict:
    """
    Validate Indian vehicle registration number format.

    Supported formats:
        - Current: AA DD AA DDDD (e.g., MH12DE1234)
          State(2) + District(1-2) + Series(1-2) + Number(1-4)
        - Older formats handled leniently

    This ONLY validates format, NOT registration authenticity.
    A valid format does NOT mean the vehicle is registered.

    Args:
        ocr_text: Text extracted from OCR
        ocr_confidence: OCR confidence score (0-1)

    Returns:
        dict with keys: check_name, outcome, score, is_valid, confidence, details
    """
    if not ocr_text:
        return {
            "check_name": "plate_validation",
            "outcome": "no_text",
            "score": None,
            "is_valid": None,
            "confidence": 0.0,
            "details": {
                "pattern": "AA DD AA DDDD",
                "extracted_text": None,
                "limitation": "Format validation only - does not prove registration authenticity",
            },
        }

    # Clean the text: remove spaces, uppercase
    cleaned = ocr_text.replace(" ", "").replace("-", "").upper()

    # Try strict pattern first
    strict_match = bool(INDIAN_PLATE_PATTERN.match(cleaned))
    lenient_match = bool(INDIAN_PLATE_PATTERN_LENIENT.match(cleaned))

    if strict_match:
        outcome = "valid_format"
        is_valid = True
        confidence = min(0.9, 0.5 + ocr_confidence * 0.4)
    elif lenient_match:
        outcome = "valid_format_lenient"
        is_valid = True
        confidence = min(0.7, 0.4 + ocr_confidence * 0.3)
    else:
        outcome = "invalid_format"
        is_valid = False
        confidence = 0.8

    return {
        "check_name": "plate_validation",
        "outcome": outcome,
        "score": None,
        "is_valid": is_valid,
        "confidence": confidence,
        "details": {
            "extracted_text": ocr_text,
            "cleaned_text": cleaned,
            "pattern": "AA DD AA DDDD",
            "strict_match": strict_match,
            "ocr_confidence": round(ocr_confidence, 2),
            "limitation": (
                "Format validation only. A valid format does NOT prove "
                "vehicle registration authenticity or ownership."
            ),
        },
    }


# =====================================================================
# 6. Exact Duplicate Detection (SHA-256)
# =====================================================================

def check_duplicate_exact(sha256_hash: str, existing_hashes: list[str]) -> dict:
    """
    Check for exact duplicate using SHA-256 hash comparison.

    Args:
        sha256_hash: SHA-256 hash of the uploaded image
        existing_hashes: List of SHA-256 hashes from existing jobs

    Returns:
        dict with keys: check_name, outcome, score, is_duplicate, confidence, details
    """
    is_duplicate = sha256_hash in existing_hashes
    outcome = "exact_duplicate" if is_duplicate else "unique"
    confidence = 1.0 if is_duplicate else 1.0  # SHA-256 is deterministic

    return {
        "check_name": "duplicate_exact",
        "outcome": outcome,
        "score": None,
        "is_duplicate": is_duplicate,
        "confidence": confidence,
        "details": {
            "method": "SHA-256 hash comparison",
            "hash": sha256_hash,
            "compared_against": len(existing_hashes),
            "limitation": "Only detects byte-identical duplicates",
        },
    }


# =====================================================================
# 7. Visually Similar Duplicate Detection (Perceptual Hashing)
# =====================================================================

def check_duplicate_similar(
    image: Image.Image, existing_hashes: list[imagehash.ImageHash]
) -> dict:
    """
    Check for visually similar images using perceptual hashing.

    Computes average hash of the image and compares against existing
    perceptual hashes using Hamming distance.

    Args:
        image: PIL Image
        existing_hashes: List of imagehash.ImageHash objects from existing jobs

    Returns:
        dict with keys: check_name, outcome, score, is_similar, confidence, details
    """
    try:
        # Compute average hash
        current_hash = imagehash.average_hash(image)

        if not existing_hashes:
            return {
                "check_name": "duplicate_similar",
                "outcome": "no_comparison",
                "score": None,
                "is_similar": False,
                "confidence": 0.0,
                "details": {
                    "method": "Perceptual hashing (average_hash)",
                    "compared_against": 0,
                    "limitation": "No existing images to compare against",
                },
            }

        # Find minimum Hamming distance
        distances = [current_hash - existing for existing in existing_hashes]
        min_distance = min(distances)

        # Threshold: Hamming distance < 10 indicates visual similarity
        # (out of 64 bits for average_hash)
        is_similar = min_distance < 10
        similarity_score = 1.0 - (min_distance / 64.0)
        outcome = "visually_similar" if is_similar else "visually_unique"

        # Confidence based on distance
        if min_distance < 5:
            confidence = 0.9  # Very likely similar
        elif min_distance < 10:
            confidence = 0.7  # Likely similar
        else:
            confidence = 0.8  # Likely unique

        return {
            "check_name": "duplicate_similar",
            "outcome": outcome,
            "score": round(similarity_score, 3),
            "is_similar": is_similar,
            "confidence": confidence,
            "details": {
                "method": "Perceptual hashing (average_hash, 64-bit)",
                "min_hamming_distance": int(min_distance),
                "similarity_score": round(similarity_score, 3),
                "compared_against": len(existing_hashes),
                "threshold": 10,
                "limitation": (
                    "Resized or heavily re-compressed images may not be detected. "
                    "Visual similarity does not imply the same vehicle or scene."
                ),
            },
        }
    except Exception as exc:
        logger.error("Similar duplicate check failed: %s", exc)
        return {
            "check_name": "duplicate_similar",
            "outcome": "error",
            "score": None,
            "is_similar": None,
            "confidence": 0.0,
            "details": {"error": str(exc)},
        }


# =====================================================================
# Composite: Run all checks
# =====================================================================

def run_all_checks(
    image: Image.Image,
    image_bytes: bytes,
    sha256_hash: str,
    existing_exact_hashes: list[str],
    existing_similar_hashes: list[imagehash.ImageHash],
) -> dict:
    """
    Run all analysis checks on an image.

    Returns a dict with results from each check.
    """
    results = {}

    # Check 1: Blur
    results["blur"] = check_blur(image)

    # Check 2: Brightness
    results["brightness"] = check_brightness(image)

    # Check 3: Dimensions
    results["dimensions"] = check_dimensions(image)

    # Check 4: OCR
    ocr_result = check_ocr(image)
    results["ocr"] = ocr_result

    # Check 5: Indian plate validation (uses OCR result)
    ocr_text = ocr_result.get("details", {}).get("extracted_text")
    ocr_conf = ocr_result.get("confidence", 0.0)
    results["plate_validation"] = check_indian_plate(ocr_text or "", ocr_conf)

    # Check 6: Exact duplicate (SHA-256)
    results["duplicate_exact"] = check_duplicate_exact(
        sha256_hash, existing_exact_hashes
    )

    # Check 7: Similar duplicate (perceptual hash)
    results["duplicate_similar"] = check_duplicate_similar(
        image, existing_similar_hashes
    )

    return results

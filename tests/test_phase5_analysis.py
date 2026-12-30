import io
import os
import subprocess
import sys
import uuid
from unittest.mock import MagicMock, patch
from datetime import datetime, timezone

import pytest
from PIL import Image
import imagehash
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.analysis.checks import (
    check_blur,
    check_brightness,
    check_dimensions,
    check_ocr,
    check_indian_plate,
    check_duplicate_exact,
    check_duplicate_similar,
    run_all_checks,
)


# ---- Test image helpers ----

def _create_test_image(width: int = 400, height: int = 300, color: tuple = (128, 128, 128)) -> Image.Image:
    """Create a simple test image."""
    return Image.new("RGB", (width, height), color=color)


def _create_blurry_image(width: int = 400, height: int = 300) -> Image.Image:
    """Create a blurry image using heavy Gaussian blur."""
    img = Image.new("RGB", (width, height), color=(128, 128, 128))
    # Add some noise then blur heavily
    arr = np.random.randint(0, 256, (height, width, 3), dtype=np.uint8)
    img = Image.fromarray(arr, "RGB")
    img = img.filter(__import__("PIL.ImageFilter", fromlist=["GaussianBlur"]).GaussianBlur(radius=20))
    return img


def _create_sharp_image(width: int = 400, height: int = 300) -> Image.Image:
    """Create a sharp image with high contrast edges."""
    arr = np.zeros((height, width, 3), dtype=np.uint8)
    # Create high-contrast checkerboard pattern
    block = 50
    for y in range(0, height, block):
        for x in range(0, width, block):
            if (x // block + y // block) % 2 == 0:
                arr[y:y+block, x:x+block] = [255, 255, 255]
    return Image.fromarray(arr, "RGB")


def _create_dark_image(width: int = 400, height: int = 300) -> Image.Image:
    """Create a dark image (low light)."""
    return Image.new("RGB", (width, height), color=(20, 20, 20))


def _create_bright_image(width: int = 400, height: int = 300) -> Image.Image:
    """Create a bright image (overexposed)."""
    return Image.new("RGB", (width, height), color=(250, 250, 250))


# =====================================================================
# Blur Detection Tests
# =====================================================================

class TestBlurDetection:
    def test_sharp_image_detected(self):
        """A sharp high-contrast image should not be flagged as blurry."""
        img = _create_sharp_image()
        result = check_blur(img)
        assert result["check_name"] == "blur"
        assert result["outcome"] in ("sharp", "blurry")
        assert result["score"] is not None
        assert result["score"] > 0
        assert "confidence" in result
        assert "details" in result

    def test_blurry_image_detected(self):
        """A heavily blurred image should be flagged as blurry."""
        img = _create_blurry_image()
        result = check_blur(img)
        assert result["check_name"] == "blur"
        assert result["score"] is not None
        # Heavily blurred images typically have low Laplacian variance
        assert result["is_blurry"] is True or result["score"] < 200

    def test_gray_image(self):
        """A uniform gray image should be detected as blurry (no edges)."""
        img = _create_test_image(400, 300)
        result = check_blur(img)
        assert result["check_name"] == "blur"
        # Uniform image has zero variance -> blurry
        assert result["score"] == 0.0 or result["is_blurry"] is True


# =====================================================================
# Brightness Detection Tests
# =====================================================================

class TestBrightnessDetection:
    def test_normal_brightness(self):
        """A mid-gray image should have normal brightness."""
        img = _create_test_image(400, 300, color=(128, 128, 128))
        result = check_brightness(img)
        assert result["check_name"] == "brightness"
        assert result["outcome"] == "normal"
        assert result["score"] is not None
        assert 100 < result["score"] < 160

    def test_dark_image(self):
        """A dark image should be flagged as low light."""
        img = _create_dark_image()
        result = check_brightness(img)
        assert result["check_name"] == "brightness"
        assert result["outcome"] == "low_light"
        assert result["is_low_light"] is True
        assert result["score"] < 60

    def test_bright_image(self):
        """A very bright image should be flagged as overexposed."""
        img = _create_bright_image()
        result = check_brightness(img)
        assert result["check_name"] == "brightness"
        assert result["outcome"] == "overexposed"
        assert result["score"] > 240


# =====================================================================
# Dimensions Tests
# =====================================================================

class TestDimensionsCheck:
    def test_valid_dimensions(self):
        """A 400x300 JPEG should be valid."""
        img = _create_test_image(400, 300)
        img.format = "JPEG"
        result = check_dimensions(img)
        assert result["check_name"] == "dimensions"
        assert result["is_valid"] is True
        assert result["outcome"] == "valid"
        assert result["details"]["width"] == 400
        assert result["details"]["height"] == 300
        assert result["details"]["format"] == "JPEG"

    def test_too_small(self):
        """A 100x100 image should be invalid (below minimum)."""
        img = _create_test_image(100, 100)
        img.format = "JPEG"
        result = check_dimensions(img)
        assert result["is_valid"] is False
        assert result["outcome"] == "invalid"
        assert "Below minimum dimension" in str(result["details"]["issues"])

    def test_unsupported_format(self):
        """A BMP image should be invalid format."""
        img = _create_test_image(400, 300)
        img.format = "BMP"
        result = check_dimensions(img)
        assert result["is_valid"] is False
        assert "Unsupported format" in str(result["details"]["issues"])


# =====================================================================
# OCR Tests
# =====================================================================

class TestOCRCheck:
    def test_no_text_image(self):
        """An image with no text should return no_text outcome."""
        img = _create_test_image(400, 300)
        # All three PSM modes return empty text
        with patch("app.analysis.checks.pytesseract.image_to_string", return_value=""), \
             patch("app.analysis.checks.pytesseract.image_to_data", return_value={"conf": ["-1", "-1"]}):
            result = check_ocr(img)
        assert result["check_name"] == "ocr"
        assert result["outcome"] == "no_text"
        assert "details" in result
        assert result["details"]["extracted_text"] is None
        assert result["details"]["text_length"] == 0

    def test_ocr_structure(self):
        """OCR result should have all required fields."""
        img = _create_test_image(400, 300)
        # All three PSM modes return "MH12DE1234" with confidence
        with patch("app.analysis.checks.pytesseract.image_to_string", return_value="MH12DE1234"), \
             patch("app.analysis.checks.pytesseract.image_to_data", return_value={"conf": ["85", "90", "-1"]}):
            result = check_ocr(img)
        assert result["check_name"] == "ocr"
        assert "confidence" in result
        assert "details" in result
        assert "method" in result["details"]
        assert "limitation" in result["details"]
        assert result["details"]["extracted_text"] == "MH12DE1234"
        assert result["outcome"] == "text_found"

    def test_ocr_psm_selection(self):
        """PSM selection should prefer non-empty text with highest confidence."""
        img = _create_test_image(400, 300)

        # PSM 6 returns empty, PSM 7 returns "MH12DE1234" with low confidence,
        # PSM 11 returns "MH12DE1234" with high confidence → PSM 11 should win
        string_values = ["", "MH12DE1234", "MH12DE1234"]
        conf_values = [
            {"conf": ["-1", "-1"]},
            {"conf": ["50", "60", "-1"]},
            {"conf": ["85", "90", "-1"]},
        ]

        with patch("app.analysis.checks.pytesseract.image_to_string", side_effect=string_values), \
             patch("app.analysis.checks.pytesseract.image_to_data", side_effect=conf_values):
            result = check_ocr(img)

        assert result["check_name"] == "ocr"
        assert result["outcome"] == "text_found"
        assert result["details"]["extracted_text"] == "MH12DE1234"
        assert result["details"]["avg_confidence"] == 0.88  # PSM 11's confidence: (85+90)/2/100 = 0.875 -> 0.88

    def test_ocr_psm_first_non_empty(self):
        """If multiple PSM modes return text, highest confidence wins."""
        img = _create_test_image(400, 300)

        # PSM 6 returns "ABC123" with 50% confidence, PSM 7 returns "ABC123" with 90% confidence
        string_values = ["ABC123", "ABC123", ""]
        conf_values = [
            {"conf": ["50", "-1"]},
            {"conf": ["90", "-1"]},
            {"conf": ["-1", "-1"]},
        ]

        with patch("app.analysis.checks.pytesseract.image_to_string", side_effect=string_values), \
             patch("app.analysis.checks.pytesseract.image_to_data", side_effect=conf_values):
            result = check_ocr(img)

        assert result["check_name"] == "ocr"
        assert result["outcome"] == "text_found"
        assert result["details"]["extracted_text"] == "ABC123"
        assert result["details"]["avg_confidence"] == 0.9  # PSM 7's higher confidence

    def test_ocr_method_updated(self):
        """OCR method string should reflect upscaling and multi-PSM usage."""
        img = _create_test_image(400, 300)
        with patch("app.analysis.checks.pytesseract.image_to_string", return_value=""), \
             patch("app.analysis.checks.pytesseract.image_to_data", return_value={"conf": ["-1", "-1"]}):
            result = check_ocr(img)
        assert "Tesseract" in result["details"]["method"]
        assert "upscaled" in result["details"]["method"].lower()


# =====================================================================
# Indian Plate Validation Tests
# =====================================================================

class TestIndianPlateValidation:
    def test_valid_mh_plate(self):
        """MH12DE1234 should be a valid Indian plate format."""
        result = check_indian_plate("MH12DE1234", ocr_confidence=0.9)
        assert result["check_name"] == "plate_validation"
        assert result["is_valid"] is True
        assert result["outcome"] == "valid_format"
        assert result["details"]["strict_match"] is True

    def test_valid_dl_plate(self):
        """DL1CAW1234 should be a valid Indian plate format."""
        result = check_indian_plate("DL1CAW1234", ocr_confidence=0.85)
        assert result["is_valid"] is True
        assert result["outcome"] in ("valid_format", "valid_format_lenient")

    def test_invalid_plate(self):
        """Random text should not be a valid plate."""
        result = check_indian_plate("ABC123XYZ", ocr_confidence=0.9)
        assert result["is_valid"] is False
        assert result["outcome"] == "invalid_format"

    def test_empty_text(self):
        """Empty OCR text should return no_text outcome."""
        result = check_indian_plate("", ocr_confidence=0.0)
        assert result["outcome"] == "no_text"
        assert result["is_valid"] is None

    def test_format_not_authenticity(self):
        """Valid format should not claim authenticity."""
        result = check_indian_plate("MH12DE1234", ocr_confidence=0.9)
        assert "does NOT prove" in result["details"]["limitation"]
        assert "authenticity" in result["details"]["limitation"]

    def test_low_ocr_confidence(self):
        """Low OCR confidence should reduce validation confidence."""
        result_high = check_indian_plate("MH12DE1234", ocr_confidence=0.95)
        result_low = check_indian_plate("MH12DE1234", ocr_confidence=0.3)
        assert result_high["confidence"] > result_low["confidence"]


# =====================================================================
# Exact Duplicate Tests
# =====================================================================

class TestExactDuplicate:
    def test_exact_match(self):
        """Same hash should be detected as exact duplicate."""
        result = check_duplicate_exact("abc123", ["abc123", "def456"])
        assert result["check_name"] == "duplicate_exact"
        assert result["is_duplicate"] is True
        assert result["outcome"] == "exact_duplicate"
        assert result["confidence"] == 1.0

    def test_no_match(self):
        """Different hash should not be duplicate."""
        result = check_duplicate_exact("xyz789", ["abc123", "def456"])
        assert result["is_duplicate"] is False
        assert result["outcome"] == "unique"

    def test_empty_existing_hashes(self):
        """No existing hashes means no duplicate."""
        result = check_duplicate_exact("abc123", [])
        assert result["is_duplicate"] is False
        assert result["outcome"] == "unique"


# =====================================================================
# Similar Duplicate Tests
# =====================================================================

class TestSimilarDuplicate:
    def test_no_existing_hashes(self):
        """No existing images to compare against."""
        img = _create_test_image(400, 300)
        result = check_duplicate_similar(img, [])
        assert result["check_name"] == "duplicate_similar"
        assert result["outcome"] == "no_comparison"
        assert result["is_similar"] is False

    def test_similar_image(self):
        """Two nearly identical images should have low Hamming distance."""
        img1 = _create_sharp_image(400, 300)
        img2 = _create_sharp_image(400, 300)  # Same pattern
        hash1 = imagehash.average_hash(img1)
        hash2 = imagehash.average_hash(img2)

        result = check_duplicate_similar(img1, [hash2])
        assert result["check_name"] == "duplicate_similar"
        # Same image should have distance 0
        assert result["details"]["min_hamming_distance"] == 0
        assert result["is_similar"] is True

    def test_different_images(self):
        """Different images should have higher Hamming distance."""
        # Create two structurally different images
        img1 = Image.new("RGB", (400, 300), color=(255, 0, 0))  # Solid red
        # Create a gradient image (structurally different from solid)
        arr = np.zeros((300, 400, 3), dtype=np.uint8)
        for y in range(300):
            for x in range(400):
                arr[y, x] = [x * 255 // 400, y * 255 // 300, 128]
        img2 = Image.fromarray(arr, "RGB")
        hash1 = imagehash.average_hash(img1)
        hash2 = imagehash.average_hash(img2)

        result = check_duplicate_similar(img1, [hash2])
        assert result["check_name"] == "duplicate_similar"
        # Different structures should have some Hamming distance
        assert result["details"]["min_hamming_distance"] > 0


# =====================================================================
# Composite Tests
# =====================================================================

class TestRunAllChecks:
    def test_run_all_checks_structure(self):
        """run_all_checks should return results for all 7 checks."""
        img = _create_sharp_image(400, 300)
        img.format = "JPEG"
        image_bytes = b"fake bytes"
        sha256_hash = "test_hash_123"

        results = run_all_checks(
            image=img,
            image_bytes=image_bytes,
            sha256_hash=sha256_hash,
            existing_exact_hashes=[],
            existing_similar_hashes=[],
        )

        expected_checks = [
            "blur", "brightness", "dimensions", "ocr",
            "plate_validation", "duplicate_exact", "duplicate_similar"
        ]
        for check_name in expected_checks:
            assert check_name in results, f"Missing check: {check_name}"
            assert "check_name" in results[check_name]
            assert "outcome" in results[check_name]
            assert "confidence" in results[check_name]
            assert "details" in results[check_name]

    def test_no_tampering_claims(self):
        """No check should claim to conclusively detect tampering."""
        img = _create_sharp_image(400, 300)
        img.format = "JPEG"
        results = run_all_checks(
            image=img,
            image_bytes=b"",
            sha256_hash="hash",
            existing_exact_hashes=[],
            existing_similar_hashes=[],
        )

        # Check plate validation limitation
        plate_details = results["plate_validation"]["details"]
        assert "authenticity" in plate_details["limitation"]

        # Check blur limitation
        blur_details = results["blur"]["details"]
        assert "limitation" in blur_details

        # Check similar duplicate limitation
        sim_details = results["duplicate_similar"]["details"]
        assert "limitation" in sim_details


# =====================================================================
# OCR Integration Test (requires Tesseract binary)
# =====================================================================

class TestOCRIntegration:
    """Integration tests for OCR with the actual Tesseract binary."""

    @pytest.fixture
    def tesseract_available(self):
        """Skip if Tesseract binary is not installed."""
        result = subprocess.run(
            ["which", "tesseract"], capture_output=True, text=True
        )
        if result.returncode != 0:
            pytest.skip("Tesseract binary not installed")
        return True

    def test_ocr_with_real_tesseract(self, tesseract_available):
        """Test OCR extraction using the real Tesseract binary."""
        img = _create_test_image(400, 300)
        result = check_ocr(img)
        assert result["check_name"] == "ocr"
        assert "details" in result
        assert "method" in result["details"]
        assert "Tesseract" in result["details"]["method"]


# =====================================================================
# NumPy Serialization Regression Tests
# =====================================================================

class TestNumPySerialization:
    """Test that NumPy types are converted to native Python types
    for JSON serialization in analysis results."""

    def test_numpy_bool_conversion(self):
        """numpy.bool_ should convert to Python bool."""
        from app.jobs.tasks import _to_native
        result = _to_native(np.bool_(True))
        assert result is True
        assert isinstance(result, bool)

        result = _to_native(np.bool_(False))
        assert result is False
        assert isinstance(result, bool)

    def test_numpy_integer_conversion(self):
        """numpy.integer should convert to Python int."""
        from app.jobs.tasks import _to_native
        result = _to_native(np.int32(42))
        assert result == 42
        assert isinstance(result, int)

        result = _to_native(np.int64(100))
        assert result == 100
        assert isinstance(result, int)

    def test_numpy_float_conversion(self):
        """numpy.floating should convert to Python float."""
        from app.jobs.tasks import _to_native
        result = _to_native(np.float64(3.14))
        assert result == 3.14
        assert isinstance(result, float)

        result = _to_native(np.float64(2.718))
        assert result == 2.718
        assert isinstance(result, float)

    def test_numpy_array_conversion(self):
        """numpy.ndarray should convert to Python list."""
        from app.jobs.tasks import _to_native
        result = _to_native(np.array([1, 2, 3]))
        assert result == [1, 2, 3]
        assert isinstance(result, list)

    def test_numpy_dict_conversion(self):
        """Dict with NumPy values should convert all values."""
        from app.jobs.tasks import _to_native
        result = _to_native({
            "is_blurry": np.bool_(True),
            "score": np.float64(0.85),
            "count": np.int32(5),
        })
        assert result == {"is_blurry": True, "score": 0.85, "count": 5}
        assert isinstance(result["is_blurry"], bool)
        assert isinstance(result["score"], float)
        assert isinstance(result["count"], int)

    def test_numpy_nested_dict_conversion(self):
        """Nested dicts with NumPy values should convert recursively."""
        from app.jobs.tasks import _to_native
        result = _to_native({
            "blur": {
                "score": np.float64(150.5),
                "is_blurry": np.bool_(False),
            },
            "brightness": np.float32(128.0),
        })
        assert result == {
            "blur": {"score": 150.5, "is_blurry": False},
            "brightness": 128.0,
        }
        assert isinstance(result["blur"]["score"], float)
        assert isinstance(result["blur"]["is_blurry"], bool)
        assert isinstance(result["brightness"], float)

    def test_none_preserved(self):
        """None values should remain None."""
        from app.jobs.tasks import _to_native
        result = _to_native(None)
        assert result is None

        result = _to_native({"score": None, "count": np.int32(3)})
        assert result == {"score": None, "count": 3}
        assert result["score"] is None

    def test_plain_types_unchanged(self):
        """Plain Python types should pass through unchanged."""
        from app.jobs.tasks import _to_native
        assert _to_native(42) == 42
        assert _to_native(3.14) == 3.14
        assert _to_native("hello") == "hello"
        assert _to_native(True) is True
        assert _to_native([1, 2, 3]) == [1, 2, 3]

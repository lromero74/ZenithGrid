"""
Brand Service - Load and serve custom branding configuration.

Reads brand.json from branding/custom/ (falls back to branding/template/).
Caches the result at startup for fast access.
"""

import json
import logging
from pathlib import Path
from typing import Optional

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from app.config import settings
from app.static_cache import resolve_safe_static_path
from app.utils.resource_paths import get_repo_root

logger = logging.getLogger(__name__)

# Resolve paths relative to project root (backend/../branding/)
_PROJECT_ROOT = get_repo_root()
_CUSTOM_DIR = _PROJECT_ROOT / "branding" / "custom"
_TEMPLATE_DIR = _PROJECT_ROOT / "branding" / "template"

# Default brand values (fallback if no brand.json found at all)
_DEFAULTS = {
    "name": "Zenith Grid",
    "shortName": "Zenith Grid",
    "tagline": "Multi-Strategy Trading Platform",
    "loginTitle": "Zenith Grid",
    "loginTagline": "Multi-Strategy Trading Platform",
    "company": "",
    "companyLine": "",
    "copyright": "Zenith Grid",
    "defaultTheme": "classic",
    "colors": {
        "primary": "#3b82f6",
        "primaryHover": "#2563eb",
    },
    "images": {
        "loginBackground": "",
    },
}

# Cached brand config (loaded once at first access)
_brand_config: Optional[dict] = None
_s3 = None
_BRAND_IMAGE_MIME_TYPES = {
    ".gif": "image/gif",
    ".ico": "image/x-icon",
    ".jpeg": "image/jpeg",
    ".jpg": "image/jpeg",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".webp": "image/webp",
}


def _s3_client():
    """Return the lazy S3 client, preferring the explicitly configured IAM user."""
    global _s3
    if _s3 is None:
        client_options = {"region_name": settings.zenith_branding_s3_region}
        if settings.aws_access_key_id and settings.aws_secret_access_key:
            client_options["aws_access_key_id"] = settings.aws_access_key_id
            client_options["aws_secret_access_key"] = settings.aws_secret_access_key
        _s3 = boto3.client("s3", **client_options)
    return _s3


def _load_brand_from_s3() -> Optional[dict]:
    """Read the private brand config object when S3 storage is configured."""
    bucket = settings.zenith_branding_s3_bucket.strip()
    if not bucket:
        return None
    prefix = settings.zenith_branding_s3_prefix.strip("/")
    key = f"{prefix}/brand.json" if prefix else "brand.json"
    try:
        body = _s3_client().get_object(Bucket=bucket, Key=key)["Body"].read()
        config = json.loads(body)
        if not isinstance(config, dict):
            raise ValueError("brand config must be a JSON object")
        return config
    except (BotoCoreError, OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        logger.warning("Failed to read private brand config from S3: %s", type(exc).__name__)
        return None


def _load_brand_json(path: Path) -> Optional[dict]:
    """Try to load and parse a brand.json file."""
    try:
        if path.is_file():
            with open(path, "r") as f:
                return json.load(f)
    except (json.JSONDecodeError, OSError) as e:
        logger.warning("Failed to read %s: %s", path, e)
    return None


def get_brand() -> dict:
    """Get the active brand configuration (cached after first call)."""
    global _brand_config
    if _brand_config is not None:
        return _brand_config

    # Prefer the private shared bucket, then retain local sources for dev and
    # offline recovery, then use built-in defaults.
    config = _load_brand_from_s3()
    source = "S3" if config is not None else None
    if config is None:
        config = _load_brand_json(_CUSTOM_DIR / "brand.json")
        source = "custom" if config is not None else None
    if config is None:
        config = _load_brand_json(_TEMPLATE_DIR / "brand.json")
        source = "template" if config is not None else None
    if config is None:
        logger.warning("No brand.json found, using built-in defaults")
        config = dict(_DEFAULTS)
        source = "defaults"

    # Merge with defaults so missing keys don't break anything
    merged = dict(_DEFAULTS)
    for key, value in config.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = {**merged[key], **value}
        else:
            merged[key] = value

    _brand_config = merged
    logger.info(
        "Brand loaded: %s (%s)",
        merged.get("shortName", "unknown"),
        source,
    )
    return _brand_config


def get_brand_images_dir() -> Path:
    """Get the path to the active brand's images directory."""
    custom_images = _CUSTOM_DIR / "images"
    if custom_images.is_dir() and any(custom_images.iterdir()):
        return custom_images
    return _TEMPLATE_DIR / "images"


def get_brand_image_bytes(filename: str) -> Optional[tuple[bytes, str]]:
    """Read one brand image from the private bucket or local dev fallback."""
    image_type = _BRAND_IMAGE_MIME_TYPES.get(Path(filename).suffix.lower())
    if image_type is None:
        return None
    bucket = settings.zenith_branding_s3_bucket.strip()
    if bucket:
        prefix = settings.zenith_branding_s3_prefix.strip("/")
        key = f"{prefix}/images/{filename}" if prefix else f"images/{filename}"
        try:
            result = _s3_client().get_object(Bucket=bucket, Key=key)
            return result["Body"].read(), image_type
        except ClientError as exc:
            code = str(exc.response.get("Error", {}).get("Code", ""))
            if code in {"NoSuchKey", "404", "NotFound"}:
                return None
            raise RuntimeError("Could not read brand image from private S3 storage") from exc
        except BotoCoreError as exc:
            raise RuntimeError("Could not read brand image from private S3 storage") from exc
    image_path = resolve_safe_static_path(get_brand_images_dir(), filename)
    if image_path is None or not image_path.is_file():
        return None
    return image_path.read_bytes(), image_type


def reload_brand() -> dict:
    """Force reload brand config (e.g., after editing brand.json)."""
    global _brand_config
    _brand_config = None
    return get_brand()

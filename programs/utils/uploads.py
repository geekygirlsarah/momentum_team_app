from pathlib import Path

from django.core.exceptions import ValidationError

_EXTENSION_TYPES = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
}
_SIGNATURES = {
    "application/pdf": (b"%PDF-",),
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/jpeg": (b"\xff\xd8\xff",),
}


def validate_upload(f, *, allowed_types: tuple[str, ...], max_bytes: int) -> None:
    if f.size > max_bytes:
        raise ValidationError("The uploaded file is larger than the allowed size.")

    extension = Path(f.name).suffix.lower()
    detected_type = _EXTENSION_TYPES.get(extension)
    if detected_type not in allowed_types:
        raise ValidationError("This file type is not allowed.")

    try:
        header = f.read(16)
    finally:
        f.seek(0)
    signatures = _SIGNATURES.get(detected_type, ())
    if not any(header.startswith(signature) for signature in signatures):
        raise ValidationError("The file contents do not match an allowed file type.")

"""Read the laptop's constrained NPZ voiceprint format without NumPy."""

from __future__ import annotations

import ast
import base64
import io
import json
import math
import re
import struct
import zipfile

_LIMIT = 1024 * 1024


def _array(data: bytes) -> tuple[dict, bytes]:
    if data[:6] != b"\x93NUMPY" or len(data) < 10:
        raise ValueError("Missing NumPy array header.")
    if data[6:8] == b"\x01\x00":
        start, size = 10, struct.unpack_from("<H", data, 8)[0]
    elif data[6:8] == b"\x02\x00" and len(data) >= 12:
        start, size = 12, struct.unpack_from("<I", data, 8)[0]
    else:
        raise ValueError("Unsupported NumPy array header.")
    if not 1 <= size <= 1024 or start + size > len(data):
        raise ValueError("Invalid NumPy array header size.")
    metadata = ast.literal_eval(data[start:start + size].decode("ascii").strip())
    if not isinstance(metadata, dict) or metadata.get("fortran_order") is not False:
        raise ValueError("Unsupported NumPy array layout.")
    return metadata, data[start + size:]


def decode_voiceprint(encoded: str) -> str:
    if not 1 <= len(encoded) <= (_LIMIT + 2) // 3 * 4:
        raise ValueError("Voiceprint file is too large.")
    blob = base64.b64decode(encoded, validate=True)
    if len(blob) > _LIMIT:
        raise ValueError("Voiceprint file is too large.")
    if blob.lstrip().startswith(b"{"):
        return json.dumps(json.loads(blob), allow_nan=False)
    try:
        with zipfile.ZipFile(io.BytesIO(blob)) as archive:
            files = archive.infolist()
            expected = {"version.npy", "model_sha256.npy", "embeddings.npy"}
            if len(files) != 3 or {entry.filename for entry in files} != expected or sum(x.file_size for x in files) > _LIMIT:
                raise ValueError("Unexpected voiceprint archive entries.")
            version, value = _array(archive.read("version.npy"))
            if version.get("shape") != () or version.get("descr") != "<i8" or value != struct.pack("<q", 1):
                raise ValueError("Unknown voiceprint version.")
            digest, value = _array(archive.read("model_sha256.npy"))
            if digest.get("shape") != () or digest.get("descr") != "<U64" or len(value) != 256:
                raise ValueError("Invalid model fingerprint.")
            fingerprint = value.decode("utf-32-le")
            if not re.fullmatch(r"[0-9a-f]{64}", fingerprint):
                raise ValueError("Invalid model fingerprint.")
            metadata, data = _array(archive.read("embeddings.npy"))
    except (zipfile.BadZipFile, SyntaxError, struct.error) as exc:
        raise ValueError("Invalid voiceprint archive.") from exc
    shape = metadata.get("shape")
    if (metadata.get("descr") != "<f4" or not isinstance(shape, tuple) or len(shape) != 2
            or any(type(value) is not int for value in shape)):
        raise ValueError("Unsupported voiceprint embedding.")
    rows, width = shape
    if not 1 <= rows <= 16 or not 1 <= width <= 4096 or len(data) != rows * width * 4:
        raise ValueError("Invalid voiceprint dimensions.")
    embeddings = [list(struct.unpack_from(f"<{width}f", data, index * width * 4)) for index in range(rows)]
    if any(not math.isfinite(value) for row in embeddings for value in row):
        raise ValueError("Invalid voiceprint embedding.")
    return json.dumps({"version": 1, "model_sha256": fingerprint, "embeddings": embeddings}, allow_nan=False)

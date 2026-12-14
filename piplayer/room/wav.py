"""WAV files in and out (the stdlib `wave` module): integer PCM, 16, 24 or 32 bits."""

from __future__ import annotations

import io
import wave

import numpy as np


class WavError(ValueError):
    pass


def read(data: bytes) -> tuple[int, np.ndarray]:
    """(rate, samples): every channel as float in -1..1, shape (frames, channels)."""
    try:
        with wave.open(io.BytesIO(data), "rb") as w:
            rate, ch, width, n = w.getframerate(), w.getnchannels(), w.getsampwidth(), w.getnframes()
            raw = w.readframes(n)
    except (wave.Error, EOFError) as exc:
        raise WavError(f"not a WAV file this can read ({exc}); send 16- or 24-bit PCM") from exc
    if width == 2:
        x = np.frombuffer(raw, "<i2").astype(np.float64) / 32768.0
    elif width == 3:
        b = np.frombuffer(raw, np.uint8).reshape(-1, 3).astype(np.int32)
        v = b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)
        x = np.where(v >= 1 << 23, v - (1 << 24), v).astype(np.float64) / (1 << 23)
    elif width == 4:
        x = np.frombuffer(raw, "<i4").astype(np.float64) / 2147483648.0
    else:
        raise WavError(f"{width * 8}-bit WAV is not supported; send 16- or 24-bit PCM")
    return rate, x[: len(x) // ch * ch].reshape(-1, ch)


def read_mono(data: bytes, rate: int) -> np.ndarray:
    """A mono recording at `rate`, or WavError saying what is wrong with it."""
    r, x = read(data)
    if r != rate:
        raise WavError(f"the recording is at {r} Hz; record at {rate} Hz")
    if x.shape[1] != 1:
        raise WavError(f"the recording has {x.shape[1]} channels; record in mono")
    return x[:, 0]


def write(x: np.ndarray, rate: int, bits: int = 24) -> bytes:
    """Mono samples (-1..1) as a WAV file."""
    x = np.clip(np.asarray(x, float), -1.0, 1.0 - 1e-9)
    if bits == 16:
        raw = np.clip(np.round(x * 32768.0), -32768, 32767).astype("<i2").tobytes()
    elif bits == 24:
        v = np.round(x * (1 << 23)).astype(np.int32)
        v = np.clip(v, -(1 << 23), (1 << 23) - 1) & 0xFFFFFF
        raw = np.column_stack([v & 0xFF, (v >> 8) & 0xFF, (v >> 16) & 0xFF]).astype(np.uint8).tobytes()
    else:
        raise ValueError("16 or 24 bits")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(bits // 8)
        w.setframerate(rate)
        w.writeframes(raw)
    return buf.getvalue()

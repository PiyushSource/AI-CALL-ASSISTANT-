"""Pure-Python audio conversion utilities for telephony <-> Gemini Live API.

Avoids Python 3.13+'s removed stdlib `audioop` module and requires no native
C build dependencies on Windows.

- Twilio Media Streams: G.711 mu-law (audio/x-mulaw), 8000 Hz, mono.
- Exotel Voicebot Stream: 16-bit signed linear PCM (s16le), 8000/16000/24000 Hz, mono.
- Gemini Live API input: 16-bit signed linear PCM (s16le), 16000 Hz, mono.
- Gemini Live API output: 16-bit signed linear PCM (s16le), 24000 Hz, mono.
"""

from array import array
import sys

# Precompute G.711 mu-law -> 16-bit linear PCM decoding table (ITU-T G.711)
_MULAW_BIAS = 0x84
_MULAW_CLIP = 32635


def _build_mulaw_decode_table() -> list[int]:
    table = [0] * 256
    for i in range(256):
        val = ~i & 0xFF
        sign = val & 0x80
        exponent = (val >> 4) & 0x07
        mantissa = val & 0x0F
        sample = ((mantissa << 3) + _MULAW_BIAS) << exponent
        sample -= _MULAW_BIAS
        table[i] = -sample if sign else sample
    return table


_MULAW_DECODE_TABLE: list[int] = _build_mulaw_decode_table()

# Precompute exponent lookup table for fast linear -> mu-law encoding
_EXP_LUT = [
    0, 0, 1, 1, 2, 2, 2, 2, 3, 3, 3, 3, 3, 3, 3, 3,
    4, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4,
    5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5,
    5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5,
    6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6,
    6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6,
    6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6,
    6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6,
    7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7,
    7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7,
    7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7,
    7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7,
    7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7,
    7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7,
    7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7,
    7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7,
]


def _to_le_array(pcm_bytes: bytes) -> array:
    samples = array("h")
    usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
    samples.frombytes(pcm_bytes[:usable])
    if sys.byteorder == "big":
        samples.byteswap()
    return samples


def _from_le_array(samples: array) -> bytes:
    if sys.byteorder == "big":
        out = array("h", samples)
        out.byteswap()
        return out.tobytes()
    return samples.tobytes()


def ulaw_to_pcm16(ulaw_bytes: bytes) -> bytes:
    """Decode G.711 mu-law bytes into little-endian 16-bit signed PCM bytes."""
    if not ulaw_bytes:
        return b""
    table = _MULAW_DECODE_TABLE
    samples = array("h", (table[b] for b in ulaw_bytes))
    return _from_le_array(samples)


def pcm16_to_ulaw(pcm_bytes: bytes) -> bytes:
    """Encode little-endian 16-bit signed PCM bytes into G.711 mu-law bytes."""
    if not pcm_bytes:
        return b""
    samples = _to_le_array(pcm_bytes)
    out = bytearray(len(samples))
    exp_lut = _EXP_LUT
    bias = _MULAW_BIAS
    clip = _MULAW_CLIP

    for idx, sample in enumerate(samples):
        sign = 0x80 if sample < 0 else 0
        if sample < 0:
            sample = -sample
        if sample > clip:
            sample = clip
        sample += bias
        exponent = exp_lut[(sample >> 7) & 0xFF]
        mantissa = (sample >> (exponent + 3)) & 0x0F
        out[idx] = ~(sign | (exponent << 4) | mantissa) & 0xFF
    return bytes(out)


def resample_pcm16(pcm_bytes: bytes, src_rate: int, dst_rate: int) -> bytes:
    """Resample mono little-endian 16-bit PCM using linear interpolation.

    For exact integer downsampling ratios (e.g., 24000 -> 8000), uses a small
    box-average filter to reduce aliasing on telephony voice audio.
    """
    if not pcm_bytes or src_rate == dst_rate:
        return pcm_bytes

    src = _to_le_array(pcm_bytes)
    n_in = len(src)
    if n_in == 0:
        return b""

    # Fast anti-aliased integer downsampling (e.g., 24k -> 8k, 24k -> 16k handled below)
    if src_rate > dst_rate and src_rate % dst_rate == 0:
        factor = src_rate // dst_rate
        n_out = n_in // factor
        dst = array("h", [0] * n_out)
        for i in range(n_out):
            start = i * factor
            total = 0
            for j in range(factor):
                total += src[start + j]
            dst[i] = max(-32768, min(32767, total // factor))
        return _from_le_array(dst)

    # Fast integer upsampling with linear interpolation (e.g., 8k -> 16k)
    n_out = max(1, int(round(n_in * dst_rate / src_rate)))
    dst = array("h", [0] * n_out)
    step = src_rate / dst_rate
    max_idx = n_in - 1

    for i in range(n_out):
        pos = i * step
        idx = int(pos)
        if idx >= max_idx:
            dst[i] = src[max_idx]
        else:
            frac = pos - idx
            s0 = src[idx]
            s1 = src[idx + 1]
            val = int(s0 + (s1 - s0) * frac)
            dst[i] = max(-32768, min(32767, val))

    return _from_le_array(dst)


def twilio_ulaw_to_gemini_pcm16(ulaw_8k: bytes) -> bytes:
    """Convert Twilio 8kHz mu-law audio to Gemini Live 16kHz PCM16."""
    return resample_pcm16(ulaw_to_pcm16(ulaw_8k), 8000, 16000)


def gemini_pcm24_to_twilio_ulaw(pcm_24k: bytes) -> bytes:
    """Convert Gemini Live 24kHz PCM16 audio to Twilio 8kHz mu-law."""
    return pcm16_to_ulaw(resample_pcm16(pcm_24k, 24000, 8000))


def exotel_pcm_to_gemini_pcm16(pcm_bytes: bytes, input_rate: int = 16000) -> bytes:
    """Convert Exotel mono PCM16 audio (8k/16k/24k) to Gemini Live 16kHz PCM16."""
    return resample_pcm16(pcm_bytes, input_rate, 16000)


def gemini_pcm24_to_exotel_pcm(pcm_24k: bytes, output_rate: int = 16000) -> bytes:
    """Convert Gemini Live 24kHz PCM16 audio to Exotel mono PCM16."""
    return resample_pcm16(pcm_24k, 24000, output_rate)

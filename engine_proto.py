"""
Minimal proto2 binary encoder for the Defold engine service
(/post/<socket>/<message>). Python port of Fulviuus/defold-mcp
(https://github.com/Fulviuus/defold-mcp) src/util/protobuf.ts.

Only string and int32 fields are needed.
"""

from __future__ import annotations


def _write_varint(buf: bytearray, value: int) -> None:
    if not isinstance(value, int) or not (0 <= value <= 0xFFFFFFFF):
        raise ValueError(f"varint out of supported range: {value}")
    v = value
    while True:
        if (v & ~0x7F) == 0:
            buf.append(v)
            return
        buf.append((v & 0x7F) | 0x80)
        v >>= 7


def _tag(field_number: int, wire_type: int) -> int:
    return (field_number << 3) | wire_type


def encode_string_field(buf: bytearray, field_number: int, value: str) -> None:
    data = value.encode("utf-8")
    _write_varint(buf, _tag(field_number, 2))
    _write_varint(buf, len(data))
    buf.extend(data)


def encode_int32_field(buf: bytearray, field_number: int, value: int) -> None:
    _write_varint(buf, _tag(field_number, 0))
    _write_varint(buf, value)


def encode_reboot(args: list[str]) -> bytes:
    """dmSystemDDF.Reboot { optional string arg1..arg6 = 1..6; }"""
    if len(args) > 6:
        raise ValueError("reboot supports at most 6 arguments (arg1..arg6)")
    buf = bytearray()
    for i, a in enumerate(args):
        encode_string_field(buf, i + 1, a)
    return bytes(buf)


def encode_set_update_frequency(frequency: int) -> bytes:
    """dmSystemDDF.SetUpdateFrequency { required int32 frequency = 1; }"""
    buf = bytearray()
    encode_int32_field(buf, 1, frequency)
    return bytes(buf)


def encode_set_vsync(swap_interval: int) -> bytes:
    """dmSystemDDF.SetVsync { required int32 swap_interval = 1; }"""
    buf = bytearray()
    encode_int32_field(buf, 1, swap_interval)
    return bytes(buf)


def encode_start_record(file_name: str, frame_period: int, fps: int) -> bytes:
    """dmSystemDDF.StartRecord { string file_name = 1; int32 frame_period = 2; int32 fps = 3; }"""
    buf = bytearray()
    encode_string_field(buf, 1, file_name)
    encode_int32_field(buf, 2, frame_period)
    encode_int32_field(buf, 3, fps)
    return bytes(buf)


def encode_exit(code: int) -> bytes:
    """dmSystemDDF.Exit { required int32 code = 1; }"""
    buf = bytearray()
    encode_int32_field(buf, 1, code)
    return bytes(buf)


def encode_empty() -> bytes:
    """Empty message (toggle_profile, stop_record, resume_rendering, ...)."""
    return b""
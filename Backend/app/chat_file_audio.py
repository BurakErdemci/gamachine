"""Validate audio headers without decoding or copying the media payload."""

from mmap import mmap

AudioBytes = bytes | mmap
_MAX_HEADER_ELEMENTS = 256


def _mp3(data: AudioBytes) -> bool:
    offset = 0
    if data[:3] == b"ID3":
        if len(data) < 10 or data[3] not in (2, 3, 4) or any(b >= 128 for b in data[6:10]):
            return False
        offset = 10 + sum(b << (7 * (3 - i)) for i, b in enumerate(data[6:10]))
        if data[3] == 4 and data[5] & 0x10:
            offset += 10  # ID3v2.4 footer
    header = data[offset:offset + 4]
    if len(header) != 4 or header[0] != 0xff or header[1] & 0xe6 != 0xe2:
        return False
    version = (header[1] >> 3) & 3
    bitrate_index, rate_index = header[2] >> 4, (header[2] >> 2) & 3
    if version == 1 or bitrate_index in (0, 15) or rate_index == 3 or header[3] & 3 == 2:
        return False
    # MPEG Layer III frame length varies with version, bitrate and sample rate.
    rates = (44100, 48000, 32000)
    if version == 3:
        bitrates = (32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320)
        frame_factor, rate = 144000, rates[rate_index]
    else:
        bitrates = (8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160)
        frame_factor, rate = 72000, rates[rate_index] // (2 if version == 2 else 4)
    length = frame_factor * bitrates[bitrate_index - 1] // rate + ((header[2] >> 1) & 1)
    return offset + length <= len(data)


def _wave(data: AudioBytes) -> bool:
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        return False
    end = 8 + int.from_bytes(data[4:8], "little")
    if end > len(data):
        return False
    offset, block_align = 12, 0
    for _ in range(_MAX_HEADER_ELEMENTS):
        if offset + 8 > end:
            return False
        kind = data[offset:offset + 4]
        size = int.from_bytes(data[offset + 4:offset + 8], "little")
        start = offset + 8
        if start + size > end:
            return False
        if kind == b"fmt " and size >= 16:
            audio_format = int.from_bytes(data[start:start + 2], "little")
            channels = int.from_bytes(data[start + 2:start + 4], "little")
            sample_rate = int.from_bytes(data[start + 4:start + 8], "little")
            if not (audio_format and channels and sample_rate):
                return False
            block_align = int.from_bytes(data[start + 12:start + 14], "little")
        elif kind == b"data":
            return 0 < block_align <= size
        offset = start + size + (size & 1)
    return False


def _ogg(data: AudioBytes) -> bool:
    if len(data) < 27 or data[:5] != b"OggS\x00" or data[5] & 7 != 2:
        return False
    start = 27 + data[26]
    lacing = data[27:start]
    if start + sum(lacing) > len(data):
        return False
    length = 0
    for segment in lacing:
        length += segment
        if segment < 255:
            break
    else:
        return False
    packet = data[start:start + length]
    if packet.startswith(b"OpusHead"):
        return (len(packet) >= 19 and 0 < packet[8] < 16 and packet[9] > 0
                and (packet[9] <= 2 if packet[18] == 0 else len(packet) >= 21 + packet[9]))
    if packet.startswith(b"\x01vorbis"):
        return (len(packet) >= 30 and packet[7:11] == b"\x00" * 4 and packet[11] > 0
                and any(packet[12:16]) and packet[29] & 1 == 1)
    return (len(packet) >= 51 and packet[:7] == b"\x7fFLAC\x01\x00"
            and _flac_streaminfo(packet[9:]))


def _flac_streaminfo(data: AudioBytes) -> bool:
    if len(data) < 42 or data[:4] != b"fLaC" or data[4] & 0x7f or data[5:8] != b"\x00\x00\x22":
        return False
    packed = int.from_bytes(data[18:26], "big")
    return (16 <= int.from_bytes(data[8:10], "big") <= int.from_bytes(data[10:12], "big")
            and packed >> 44 > 0 and ((packed >> 36) & 31) >= 3)


def _flac(data: AudioBytes) -> bool:
    if not _flac_streaminfo(data):
        return False
    offset = 4
    for _ in range(_MAX_HEADER_ELEMENTS):
        if offset + 4 > len(data):
            return False
        final = data[offset] & 0x80
        offset += 4 + int.from_bytes(data[offset + 1:offset + 4], "big")
        if final:
            frame = data[offset:offset + 6]
            return (len(frame) == 6 and frame[0] == 0xff and frame[1] & 0xfe == 0xf8
                    and frame[2] >> 4 != 0 and frame[2] & 15 != 15
                    and frame[3] >> 4 <= 10 and frame[3] & 1 == 0)
    return False


def _mp4_boxes(data: AudioBytes, offset: int, end: int):
    for _ in range(_MAX_HEADER_ELEMENTS):
        if offset + 8 > end:
            return
        size = int.from_bytes(data[offset:offset + 4], "big")
        kind = data[offset + 4:offset + 8]
        start = offset + 8
        if size == 1:
            if start + 8 > end:
                return
            size = int.from_bytes(data[start:start + 8], "big")
            start += 8
        elif size == 0:
            size = end - offset
        stop = offset + size
        if not start <= stop <= end:
            return
        yield kind, start, stop
        offset = stop


def _mp4(data: AudioBytes) -> bool:
    if data[4:8] != b"ftyp":
        return False
    boxes = list(_mp4_boxes(data, 0, len(data)))
    if not (any(kind == b"ftyp" and end - start >= 8 for kind, start, end in boxes)
            and any(kind == b"mdat" and end > start for kind, start, end in boxes)):
        return False
    for kind, start, end in boxes:
        if kind != b"moov":
            continue
        for track, track_start, track_end in _mp4_boxes(data, start, end):
            if track != b"trak":
                continue
            for media, media_start, media_end in _mp4_boxes(data, track_start, track_end):
                if media == b"mdia" and any(
                    tag == b"hdlr" and limit - pos >= 24 and data[pos + 8:pos + 12] == b"soun"
                    for tag, pos, limit in _mp4_boxes(data, media_start, media_end)
                ):
                    return True
    return False


def _ebml_elements(data: AudioBytes, offset: int, end: int):
    for _ in range(_MAX_HEADER_ELEMENTS):
        if offset >= end:
            return
        id_width = 9 - data[offset].bit_length()
        size_pos = offset + id_width
        if id_width > 4 or size_pos >= end:
            return
        kind = data[offset:size_pos]
        size_width = 9 - data[size_pos].bit_length()
        start = size_pos + size_width
        if size_width > 8 or start > end:
            return
        mask = (1 << (7 * size_width)) - 1
        size = int.from_bytes(data[size_pos:start], "big") & mask
        stop = end if size == mask else start + size  # Streaming masters can omit their size.
        if stop > end:
            return
        yield kind, start, stop
        offset = stop


def _webm(data: AudioBytes) -> bool:
    if data[:4] != b"\x1a\x45\xdf\xa3":
        return False
    elements = _ebml_elements(data, 0, len(data))
    header = next(elements, None)
    if header is None:
        return False
    _, start, end = header
    if not any(tag == b"\x42\x82" and stop - pos == 4 and data[pos:stop] == b"webm"
               for tag, pos, stop in _ebml_elements(data, start, end)):
        return False
    for tag, start, end in elements:
        if tag != b"\x18\x53\x80\x67":  # Segment
            continue
        children = list(_ebml_elements(data, start, end))
        if not any(kind == b"\x1f\x43\xb6\x75" and stop > pos for kind, pos, stop in children):
            return False
        for kind, pos, stop in children:
            if kind != b"\x16\x54\xae\x6b":  # Tracks
                continue
            for entry, first, last in _ebml_elements(data, pos, stop):
                if entry != b"\xae":  # TrackEntry
                    continue
                fields = {key: (a, b) for key, a, b in _ebml_elements(data, first, last)}
                type_start, type_end = fields.get(b"\x83", (0, 0))
                codec_start, codec_end = fields.get(b"\x86", (0, 0))
                if (type_end - type_start == 1 and data[type_start] == 2
                        and codec_end - codec_start <= 8
                        and data[codec_start:codec_end] in (b"A_OPUS", b"A_VORBIS")):
                    return True
    return False


_AUDIO_HEADERS = {
    "audio/mpeg": _mp3,
    "audio/wav": _wave,
    "audio/ogg": _ogg,
    "audio/flac": _flac,
    "audio/mp4": _mp4,
    "audio/webm": _webm,
}


def has_audio_header(data: AudioBytes, mime: str) -> bool:
    check = _AUDIO_HEADERS.get(mime)
    return check is not None and check(data)

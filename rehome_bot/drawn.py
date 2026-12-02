"""The pictures a renderer beside the game server draws of each waiting pet, read only (optional: PICTURES_DIR).

All the bot assumes of the renderer is here, so that it can change in one place. The renderer writes into
PICTURES_DIR:

- <id>/set.json, written last and moved into place by one rename, so that its presence means the folder is complete:
  {"version": 1, "still": {"file": "still.png", "width": W, "height": H, "bytes": N},
  "animations": [{"file": "anim-01.gif", "clip": 91, "frames": 44, "durationMs": 2200, "width": W, "height": H,
  "bytes": N}, ...]}, with at most nine animations;
- the files it names: still.png, a PNG, and anim-NN.gif, GIFs, already enlarged for a chat, each at most 4 MiB and
  1024 pixels a side;
- <id>.failed when it gave up on that pet;
- .heartbeat, touched on every pass. One older than STALE_SECONDS means that the renderer has stopped.

<id> is the pet's ID as its rehoming file names it, which pets.py has checked; no other text becomes part of a path.
The files are another program's output: only regular files that are not links are read, and every size, signature
and dimension is checked before a file is uploaded.
"""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import stat
import struct

SET, HEARTBEAT, FAILED = 'set.json', '.heartbeat', '.failed'
MAX_ANIMATIONS = 9
MAX_BYTES = 4 << 20
MAX_SIDE = 1024
MAX_SET_BYTES = 65536
STALE_SECONDS = 120
PET_ID = re.compile(r'[0-9a-f]{24}')
STILL, ANIMATION = re.compile(r'still\.png'), re.compile(r'anim-[0-9]{2}\.gif')
# A PNG's signature and the start of its first chunk, IHDR, which holds the width and the height.
PNG = b'\x89PNG\r\n\x1a\n\0\0\0\x0dIHDR'
GIF = (b'GIF87a', b'GIF89a')


class DrawnError(ValueError):
    """A set.json that is there but does not describe a set the bot can use."""


@dataclass(frozen=True)
class Drawn:
    """One picture of a set, as set.json describes it and its file's header confirms."""
    path: Path
    gif: bool
    width: int
    height: int
    size: int


def alive(directory: Path, now: float) -> bool:
    """Whether the renderer has made a pass lately."""
    try:
        status = os.lstat(directory / HEARTBEAT)
    except OSError:
        return False
    return stat.S_ISREG(status.st_mode) and now - status.st_mtime <= STALE_SECONDS


def failed(directory: Path, pet: str) -> bool:
    """Whether the renderer gave up on the pet."""
    return PET_ID.fullmatch(pet) is not None and os.path.lexists(directory / (pet + FAILED))


def _no_links(name, flags):
    return os.open(name, flags | getattr(os, 'O_NOFOLLOW', 0))


def _read(path: Path, limit: int, count: int) -> tuple[int, bytes] | None:
    """The size and the first count bytes of a regular file of at most limit bytes that is not a link."""
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            return None
        with open(path, 'rb', opener=_no_links) as stream:
            status = os.fstat(stream.fileno())
            if not stat.S_ISREG(status.st_mode) or status.st_size > limit:
                return None
            return status.st_size, stream.read(count)
    except OSError:
        return None


def _dimensions(head: bytes, gif: bool) -> tuple[int, int] | None:
    if gif:
        return struct.unpack_from('<HH', head, 6) if head[:6] in GIF and len(head) >= 10 else None
    return struct.unpack_from('>II', head, 16) if head[:16] == PNG and len(head) >= 24 else None


def _number(item: dict, key: str, low: int, high: int) -> int:
    value = item.get(key)
    if type(value) is not int or not low <= value <= high:
        raise DrawnError(f'"{key}" is missing or out of range')
    return value


def _picture(folder: Path, item, pattern: re.Pattern, gif: bool) -> Drawn:
    if not isinstance(item, dict) or not isinstance(item.get('file'), str) or not pattern.fullmatch(item['file']):
        raise DrawnError('a file name is missing or not one the renderer writes')
    if gif:
        _number(item, 'clip', 0, 0x7fffffff)
        _number(item, 'frames', 1, 100000)
        _number(item, 'durationMs', 1, 3600000)
    picture = Drawn(folder / item['file'], gif, _number(item, 'width', 1, MAX_SIDE),
                    _number(item, 'height', 1, MAX_SIDE), _number(item, 'bytes', 1, MAX_BYTES))
    found = _read(picture.path, MAX_BYTES, 24)
    if found is None or found[0] != picture.size or _dimensions(found[1], gif) != (picture.width, picture.height):
        raise DrawnError(f'{item["file"]} is missing, or is not the file set.json describes')
    return picture


def load_set(directory: Path, pet: str) -> list[Drawn] | None:
    """The pet's still, then its animations; None while there is no complete set. DrawnError when set.json or a file
    it names fails a check."""
    folder = directory / pet
    try:
        if PET_ID.fullmatch(pet) is None or not stat.S_ISDIR(os.lstat(folder).st_mode):
            raise DrawnError('the folder is a link or not a folder')
    except OSError:
        return None
    if not os.path.lexists(folder / SET):
        return None
    found = _read(folder / SET, MAX_SET_BYTES, MAX_SET_BYTES)
    if found is None:
        raise DrawnError(f'set.json is a link, or not a file of at most {MAX_SET_BYTES} bytes')
    try:
        described = json.loads(found[1])
    except (ValueError, RecursionError):
        raise DrawnError('set.json is not JSON') from None
    if not isinstance(described, dict) or type(described.get('version')) is not int or described['version'] != 1:
        raise DrawnError('set.json is not version 1')
    animations = described.get('animations')
    if not isinstance(animations, list) or len(animations) > MAX_ANIMATIONS:
        raise DrawnError(f'set.json must list at most {MAX_ANIMATIONS} animations')
    pictures = [_picture(folder, described.get('still'), STILL, False)]
    pictures += [_picture(folder, item, ANIMATION, True) for item in animations]
    if len({picture.path for picture in pictures}) != len(pictures):
        raise DrawnError('set.json names a file twice')
    return pictures


def read(picture: Drawn) -> bytes | None:
    """The picture's bytes, while its file is still the one set.json described; None otherwise."""
    found = _read(picture.path, MAX_BYTES, MAX_BYTES + 1)
    if (found is None or found[0] != picture.size or len(found[1]) != picture.size
            or _dimensions(found[1][:24], picture.gif) != (picture.width, picture.height)):
        return None
    return found[1]

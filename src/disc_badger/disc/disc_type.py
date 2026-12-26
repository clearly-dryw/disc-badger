# SPDX-License-Identifier: GPL-3.0-or-later
"""`DiscType`: what kind of video disc a disc is, read from its files."""

# A DVD-Video disc keeps its video and the files describing it in a directory
# named `VIDEO_TS`, for its video title sets; a Blu-ray, a UHD included, keeps
# them in one named `BDMV`, for Blu-ray Disc Movie, its format.
#
# A disc holding both is refused, as which to rip would be a guess: no real disc
# holding both is known, so what each would hold isn't either. Each has its own
# titles and its own copy protection, and ripping the wrong one would quietly
# give the wrong video. A refusal gets the disc reported, so what such discs
# hold can be learned.
#
# A Blu-ray's `BDMV/index.bdmv` lists its titles, and its first bytes say which
# version of the Blu-ray format the disc was made to, which tells a UHD apart.
# The Blu-ray standard isn't free to read, so this follows libbluray:
# `src/libbluray/bdnav/bdmv_parse.c` accepts only the four versions below, and
# `src/libbluray/player_settings.h` names what each version of the format added,
# in the player profiles it lists. The start of `index.bdmv`::
#
#     bytes 0-3  Type indicator: "INDX"
#     bytes 4-7  Version, as ASCII digits:
#                "0100": version 1.0, the first Blu-ray format
#                "0200": version 2.0, which added online features (BD-Live)
#                "0240": version 2.4, which added 3D
#                "0300": version 3.0, the UHD format
#
# A disc with any other version is refused, as what it holds isn't known.
# `BDMV/BACKUP/index.bdmv` is a copy of it, for when it can't be read.

import logging
from enum import Enum, auto, unique

from disc_badger.disc.disc_format_error import DiscFormatError
from disc_badger.disc.file_source import FileSource
from disc_badger.disc.sector_source import UnreadError

_LOGGER = logging.getLogger(__name__)

# The DVD-Video directory, and the files that make it one: the file describing
# the disc's titles, and its backup.
_DVD_VIDEO_DIRECTORY_PATH = "VIDEO_TS"
_DVD_VIDEO_IFO_PATHS = ("VIDEO_TS/VIDEO_TS.IFO", "VIDEO_TS/VIDEO_TS.BUP")

# The Blu-ray directory, the two copies of `index.bdmv`, and the directory of
# playlists.
_BLU_RAY_DIRECTORY_PATH = "BDMV"
_BLU_RAY_INDEX_PATHS = ("BDMV/index.bdmv", "BDMV/BACKUP/index.bdmv")
_BLU_RAY_PLAYLIST_DIRECTORY_PATH = "BDMV/PLAYLIST"

_BLU_RAY_INDEX_HEADER_SIZE_BYTES = 8
_BLU_RAY_INDEX_TYPE_INDICATOR = b"INDX"


class DiscUnsupportedError(Exception):
    """A disc Disc Badger doesn't support; the message says why.

    For example "the disc holds both a VIDEO_TS and a BDMV directory". Its data
    may be valid, but what it holds isn't known well enough to rip it, so it's
    refused rather than guessed at.
    """


@unique
class DiscType(Enum):
    """What kind of disc a disc is, from the video directories it holds.

    `BLU_RAY_OR_UHD` is a Blu-ray whose `index.bdmv` couldn't be used, so
    whether it's a UHD isn't known. `NOT_VIDEO` is a disc with no DVD-Video or
    Blu-ray directory, such as one of data files.
    """

    DVD_VIDEO = auto()
    BLU_RAY = auto()
    UHD = auto()
    BLU_RAY_OR_UHD = auto()
    NOT_VIDEO = auto()


# The type each version of `index.bdmv` gives.
_BLU_RAY_INDEX_VERSION_TYPES = {
    b"0100": DiscType.BLU_RAY,
    b"0200": DiscType.BLU_RAY,
    b"0240": DiscType.BLU_RAY,
    b"0300": DiscType.UHD,
}


def _holds_directory(
    file_source: FileSource,
    path: str,
) -> bool:
    """Return whether there's a directory at `path`.

    Args:
        file_source: The disc's files.
        path: The path to check.

    Raises:
        UnreadError: If a sector holding the directory or its contents wasn't
            read.
        DiscFormatError: If the structures holding them aren't valid.
    """
    # List the directory's contents, not only check it's there. If a sector
    # holding them can't be read, this raises once, here, rather than at each
    # check of a file in the directory; if it can, a file source may keep them
    # for those checks, as `FileSourceUdf` does.
    try:
        _ = file_source.list_directory(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    return True


def _holds_dvd_video(file_source: FileSource) -> bool:
    """Return whether the disc holds a DVD-Video directory.

    Args:
        file_source: The disc's files.

    Raises:
        UnreadError: If no DVD-Video directory was found, and a sector needed to
            check for one wasn't read.
        DiscFormatError: If no DVD-Video directory was found, and the structures
            needed to check for one aren't valid.
    """
    if not _holds_directory(
        file_source=file_source,
        path=_DVD_VIDEO_DIRECTORY_PATH,
    ):
        return False

    # The directory must hold the file describing the disc's titles, or its
    # backup, so an empty one isn't a DVD-Video directory. If the first isn't
    # found, or can't be checked, the backup is looked for.
    errors: list[UnreadError | DiscFormatError] = []
    for path in _DVD_VIDEO_IFO_PATHS:
        # If the file can't be checked, keep why, and try the next.
        try:
            found = file_source.is_file(path)
        except (UnreadError, DiscFormatError) as error:
            _LOGGER.warning("%s can't be checked (%s)", path, error)
            errors.append(error)
            continue

        # If the file isn't there, try the next. Log it only for debugging: a
        # missing file is ordinary when another stands in for it.
        if not found:
            _LOGGER.debug("no file %s", path)
            continue

        # The file is there, so the disc holds a DVD-Video directory.
        return True

    # Neither was found: if one couldn't be checked, it may be there, so raise.
    if errors:
        raise errors[0]
    return False


def _read_index_type(
    file_source: FileSource,
    path: str,
) -> DiscType:
    """Return the type a copy of `index.bdmv` gives the disc.

    Args:
        file_source: The disc's files.
        path: The copy's path, where there's a regular file.

    Returns:
        `BLU_RAY` or `UHD`.

    Raises:
        UnreadError: If a sector of the copy wasn't read.
        DiscFormatError: If the structures holding the copy aren't valid, or the
            copy holds more than `READ_MAX_SIZE_BYTES`, is shorter than its
            header, or doesn't start with "INDX".
        DiscUnsupportedError: If the copy has a version not known.
    """
    # Read the copy whole. It's typically a few hundred bytes, in one sector, so
    # reading it whole costs no more than reading its header alone.
    index_bytes = file_source.read_file(path)

    # Check the copy holds the whole header.
    if len(index_bytes) < _BLU_RAY_INDEX_HEADER_SIZE_BYTES:
        message = (
            f"{path!a} is {len(index_bytes)} bytes "
            f"(at least {_BLU_RAY_INDEX_HEADER_SIZE_BYTES} bytes required)"
        )
        raise DiscFormatError(message)

    # Check the copy is an index: every index starts with its type indicator.
    type_indicator = index_bytes[: len(_BLU_RAY_INDEX_TYPE_INDICATOR)]
    if type_indicator != _BLU_RAY_INDEX_TYPE_INDICATOR:
        message = (
            f"{path!a} starts with {type_indicator!a} "
            f"({_BLU_RAY_INDEX_TYPE_INDICATOR!a} required)"
        )
        raise DiscFormatError(message)

    # Give the type the version gives. If the version isn't one of those known,
    # refuse the disc: what it holds isn't known.
    version = index_bytes[
        len(_BLU_RAY_INDEX_TYPE_INDICATOR) : _BLU_RAY_INDEX_HEADER_SIZE_BYTES
    ]
    disc_type = _BLU_RAY_INDEX_VERSION_TYPES.get(version)
    if disc_type is None:
        known = ", ".join(
            f"{known!a}" for known in _BLU_RAY_INDEX_VERSION_TYPES
        )
        message = f"{path!a} has version {version!a} (known versions: {known})"
        raise DiscUnsupportedError(message)
    return disc_type


def _read_blu_ray_type(file_source: FileSource) -> DiscType | None:
    """Return the type the disc's Blu-ray directory gives it, if it holds one.

    The type comes from `index.bdmv`, whose backup copy is read only if the
    first can't be used. A `BDMV` directory holding neither copy is a Blu-ray
    directory only if it holds the directory of playlists, so an empty one
    isn't.

    Args:
        file_source: The disc's files.

    Returns:
        `BLU_RAY`, `UHD`, `BLU_RAY_OR_UHD`, or `None` for no Blu-ray directory.

    Raises:
        UnreadError: If no Blu-ray directory was found, and a sector needed to
            check for one wasn't read.
        DiscFormatError: If no Blu-ray directory was found, and the structures
            needed to check for one aren't valid.
        DiscUnsupportedError: If a copy of `index.bdmv` has a version not known.
    """
    if not _holds_directory(
        file_source=file_source,
        path=_BLU_RAY_DIRECTORY_PATH,
    ):
        return None

    # Read each copy that's there, in turn. It's looked for before it's read, so
    # one that's too large to read, or whose data can't be read, still shows the
    # disc holds a Blu-ray directory. If the first isn't found, or can't be
    # checked or used, the backup is looked for.
    errors: list[UnreadError | DiscFormatError] = []
    holds_blu_ray = False
    for path in _BLU_RAY_INDEX_PATHS:
        # If the copy can't be checked, keep why, and try the next.
        try:
            found = file_source.is_file(path)
        except (UnreadError, DiscFormatError) as error:
            _LOGGER.warning("%s can't be checked (%s)", path, error)
            errors.append(error)
            continue

        # If the copy isn't there, try the next. Log it only for debugging: a
        # missing copy is ordinary when the other stands in for it.
        if not found:
            _LOGGER.debug("no file %s", path)
            continue

        # The copy is there, so the disc holds a Blu-ray directory either way.
        holds_blu_ray = True

        # If the copy can't be used, try the next: only whether the disc is a
        # UHD is at stake. A copy with a version not known isn't caught: it was
        # read as recorded, so the disc is refused rather than the next copy
        # trusted.
        try:
            disc_type = _read_index_type(file_source=file_source, path=path)
        except (UnreadError, DiscFormatError) as error:
            _LOGGER.warning("%s can't be used (%s)", path, error)
            continue

        return disc_type

    # Neither copy could be used. If neither was found, the disc holds a Blu-ray
    # directory only if `BDMV` holds the directory of playlists. If that can't
    # be checked, keep why.
    if not holds_blu_ray:
        try:
            holds_blu_ray = file_source.is_directory(
                _BLU_RAY_PLAYLIST_DIRECTORY_PATH,
            )
        except (UnreadError, DiscFormatError) as error:
            _LOGGER.warning(
                "%s can't be checked (%s)",
                _BLU_RAY_PLAYLIST_DIRECTORY_PATH,
                error,
            )
            errors.append(error)

    # If no Blu-ray directory was found, but a copy or the directory of
    # playlists couldn't be checked, the disc may hold one, so raise.
    if not holds_blu_ray and errors:
        raise errors[0]
    if not holds_blu_ray:
        return None

    # It's a Blu-ray, but whether it's a UHD isn't known.
    _LOGGER.warning(
        "whether the disc is a UHD isn't known "
        "(neither copy of index.bdmv could be used)",
    )
    return DiscType.BLU_RAY_OR_UHD


def read_disc_type(file_source: FileSource) -> DiscType:
    """Return what kind of disc a disc is, from the video directories it holds.

    Args:
        file_source: The disc's files.

    Raises:
        UnreadError: If neither directory was found, and a sector needed to
            check for one wasn't read.
        DiscFormatError: If neither directory was found, and the structures
            needed to check for one aren't valid.
        DiscUnsupportedError: If the disc holds both a DVD-Video and a Blu-ray
            directory, or its `index.bdmv` has a version not known.
    """
    # Check for both directories, so a disc holding both is refused. If one
    # can't be checked, keep why, and go on: the other may still give the type.
    dvd_video_error: UnreadError | DiscFormatError | None = None
    holds_dvd_video = False
    try:
        holds_dvd_video = _holds_dvd_video(file_source)
    except (UnreadError, DiscFormatError) as error:
        dvd_video_error = error
    blu_ray_error: UnreadError | DiscFormatError | None = None
    blu_ray_type: DiscType | None = None
    try:
        blu_ray_type = _read_blu_ray_type(file_source)
    except (UnreadError, DiscFormatError) as error:
        blu_ray_error = error

    # If the disc holds both directories, refuse it.
    if holds_dvd_video and blu_ray_type is not None:
        message = "the disc holds both a VIDEO_TS and a BDMV directory"
        raise DiscUnsupportedError(message)

    # If neither directory was found, but one couldn't be checked, it may be
    # there, so raise.
    found_neither = not holds_dvd_video and blu_ray_type is None
    if found_neither and dvd_video_error is not None:
        raise dvd_video_error
    if found_neither and blu_ray_error is not None:
        raise blu_ray_error

    # If a directory couldn't be checked, the other was found, so log it rather
    # than raise: a disc holding both is too rare to refuse a scratched disc
    # over.
    if dvd_video_error is not None:
        _LOGGER.warning(
            "whether the disc holds a DVD-Video directory isn't known (%s)",
            dvd_video_error,
        )
    elif blu_ray_error is not None:
        _LOGGER.warning(
            "whether the disc holds a Blu-ray directory isn't known (%s)",
            blu_ray_error,
        )

    # Give the type of the directory found, if any.
    if holds_dvd_video:
        return DiscType.DVD_VIDEO
    if blu_ray_type is not None:
        return blu_ray_type
    return DiscType.NOT_VIDEO

"""Input validation for audio track submissions, genres, BPM, and music URLs."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Literal
from urllib.parse import urlsplit

SUPPORTED_AUDIO_EXTENSIONS: frozenset[str] = frozenset(
    {".mp3", ".wav", ".flac", ".ogg", ".m4a", ".aac"}
)

ALLOWED_MUSIC_PLATFORMS: frozenset[str] = frozenset(
    {
        "soundcloud.com",
        "youtu.be",
        "youtube.com",
        "open.spotify.com",
        "bandcamp.com",
        "audius.co",
    }
)

MIN_BPM = 40
MAX_BPM = 260
MIN_TITLE_LENGTH = 2
MAX_TITLE_LENGTH = 100
MAX_NOTES_LENGTH = 500
MIN_GENRE_LENGTH = 2
MAX_GENRE_LENGTH = 32

GENRE_ALIASES: dict[str, str] = {
    "hip hop": "hip-hop",
    "hiphop": "hip-hop",
    "hip-hop": "hip-hop",
    "boom bap": "boom-bap",
    "boombap": "boom-bap",
    "boom-bap": "boom-bap",
    "trap": "trap",
    "drill": "drill",
    "lo fi": "lo-fi",
    "lofi": "lo-fi",
    "lo-fi": "lo-fi",
    "r&b": "rnb",
    "rnb": "rnb",
    "r and b": "rnb",
    "r-and-b": "rnb",
    "house": "house",
    "tech house": "tech-house",
    "tech-house": "tech-house",
    "deep house": "deep-house",
    "deep-house": "deep-house",
    "techno": "techno",
    "dnb": "drum-and-bass",
    "drum & bass": "drum-and-bass",
    "drum and bass": "drum-and-bass",
    "drum-and-bass": "drum-and-bass",
    "dubstep": "dubstep",
    "ukg": "uk-garage",
    "uk garage": "uk-garage",
    "uk-garage": "uk-garage",
    "edm": "electronic",
    "electronic": "electronic",
    "synthwave": "synthwave",
    "synth wave": "synthwave",
    "synth-wave": "synthwave",
    "afrobeat": "afrobeats",
    "afrobeats": "afrobeats",
    "afro beats": "afrobeats",
    "afro-beats": "afrobeats",
    "phonk": "phonk",
    "pop": "pop",
    "ambient": "ambient",
    "jazz": "jazz",
    "rock": "rock",
    "reggaeton": "reggaeton",
    "experimental": "experimental",
    "jersey club": "jersey-club",
    "jersey-club": "jersey-club",
}

CANONICAL_GENRES: tuple[str, ...] = (
    "trap",
    "hip-hop",
    "boom-bap",
    "drill",
    "lo-fi",
    "rnb",
    "house",
    "tech-house",
    "deep-house",
    "techno",
    "drum-and-bass",
    "dubstep",
    "uk-garage",
    "electronic",
    "synthwave",
    "afrobeats",
    "phonk",
    "pop",
    "ambient",
    "jazz",
    "rock",
    "reggaeton",
    "jersey-club",
    "experimental",
)

_ALLOWED_SAFE_CONTENT_PREFIXES = ("audio/",)
_ALLOWED_NEUTRAL_CONTENT_TYPES = frozenset(
    {
        "application/octet-stream",
        "application/ogg",
        "video/ogg",
    }
)


class SubmissionValidationError(ValueError):
    """Raised when a beat submission fails validation rules."""


@dataclass(frozen=True, slots=True)
class ValidatedSubmission:
    """Normalized and validated submission payload ready for persistence."""

    title: str
    genre: str
    bpm: int | None
    source_type: Literal["attachment", "url"]
    source_url: str
    notes: str


def validate_title(raw_title: str) -> str:
    """Validate and normalize a track title."""
    cleaned = re.sub(r"\s+", " ", raw_title.strip())
    if len(cleaned) < MIN_TITLE_LENGTH:
        raise SubmissionValidationError(
            f"Track title must be at least {MIN_TITLE_LENGTH} characters long."
        )
    if len(cleaned) > MAX_TITLE_LENGTH:
        raise SubmissionValidationError(f"Track title cannot exceed {MAX_TITLE_LENGTH} characters.")
    return cleaned


def validate_notes(raw_notes: str | None) -> str:
    """Validate and trim optional mix/feedback notes."""
    if raw_notes is None:
        return ""
    cleaned = raw_notes.strip()
    if len(cleaned) > MAX_NOTES_LENGTH:
        raise SubmissionValidationError(f"Track notes cannot exceed {MAX_NOTES_LENGTH} characters.")
    return cleaned


def validate_bpm(bpm: int | None) -> int | None:
    """Validate optional tempo bounds (40-260 BPM)."""
    if bpm is None:
        return None
    if isinstance(bpm, bool) or not isinstance(bpm, int):
        raise SubmissionValidationError("BPM must be a whole number.")
    if bpm < MIN_BPM or bpm > MAX_BPM:
        raise SubmissionValidationError(f"BPM must be between {MIN_BPM} and {MAX_BPM} (got {bpm}).")
    return bpm


def normalize_genre(raw_genre: str) -> str:
    """Normalize a user-provided genre tag into a canonical lowercase slug."""
    collapsed = re.sub(r"[\s_]+", " ", raw_genre.strip().lower())
    if not collapsed:
        raise SubmissionValidationError("Genre tag cannot be empty.")

    if collapsed in GENRE_ALIASES:
        return GENRE_ALIASES[collapsed]

    # Replace remaining spaces/underscores with hyphens and drop unsafe punctuation.
    slug = re.sub(r"[^a-z0-9&-]+", "-", collapsed).strip("-")
    if slug in GENRE_ALIASES:
        return GENRE_ALIASES[slug]

    slug = slug.replace("&", "-and-")
    slug = re.sub(r"-{2,}", "-", slug).strip("-")
    if slug in GENRE_ALIASES:
        return GENRE_ALIASES[slug]

    if not re.search(r"[a-z0-9]", slug):
        raise SubmissionValidationError(
            "Genre tag must contain alphanumeric characters (e.g. 'trap', 'lo-fi', 'house')."
        )
    if len(slug) < MIN_GENRE_LENGTH or len(slug) > MAX_GENRE_LENGTH:
        raise SubmissionValidationError(
            f"Genre tag must be between {MIN_GENRE_LENGTH} and {MAX_GENRE_LENGTH} characters."
        )
    return slug


def validate_audio_attachment(
    filename: str,
    *,
    file_size: int | None = None,
    content_type: str | None = None,
) -> str:
    """Validate an uploaded audio attachment by extension, size, and MIME type."""
    clean_name = filename.strip()
    if not clean_name:
        raise SubmissionValidationError("Audio attachment filename cannot be empty.")

    ext = PurePosixPath(clean_name).suffix.lower()
    if ext not in SUPPORTED_AUDIO_EXTENSIONS:
        allowed = ", ".join(sorted(SUPPORTED_AUDIO_EXTENSIONS))
        raise SubmissionValidationError(
            f"Unsupported audio format {ext or '(none)'}. Allowed extensions: {allowed}."
        )

    if file_size is not None and file_size <= 0:
        raise SubmissionValidationError("Uploaded audio file appears to be empty.")

    if content_type is not None:
        normalized_mime = content_type.split(";", 1)[0].strip().lower()
        if (
            normalized_mime
            and not normalized_mime.startswith(_ALLOWED_SAFE_CONTENT_PREFIXES)
            and normalized_mime not in _ALLOWED_NEUTRAL_CONTENT_TYPES
        ):
            raise SubmissionValidationError(
                f"Attachment MIME type {normalized_mime!r} is not a supported audio stream."
            )

    return ext


def _host_matches_platform(hostname: str, allowed_domain: str) -> bool:
    return hostname == allowed_domain or hostname.endswith(f".{allowed_domain}")


def validate_track_url(raw_url: str) -> str:
    """Validate that a track link uses HTTP(S), a supported music host, and a track path."""
    cleaned = raw_url.strip()
    if not cleaned:
        raise SubmissionValidationError("Track URL cannot be empty.")
    if re.search(r"\s", cleaned):
        raise SubmissionValidationError("Track URL cannot contain whitespace.")

    parsed = urlsplit(cleaned)
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        raise SubmissionValidationError("Track URL must start with https:// or http://.")

    if not parsed.netloc or not parsed.hostname:
        raise SubmissionValidationError("Track URL must include a valid domain name.")

    if parsed.username is not None or parsed.password is not None:
        raise SubmissionValidationError("Track URL cannot contain embedded credentials.")

    hostname = parsed.hostname.lower().rstrip(".")
    if not any(_host_matches_platform(hostname, domain) for domain in ALLOWED_MUSIC_PLATFORMS):
        platforms = ", ".join(sorted(ALLOWED_MUSIC_PLATFORMS))
        raise SubmissionValidationError(
            f"Unsupported platform {hostname!r}. Allowed platforms: {platforms}."
        )

    if not parsed.path.strip("/") and not parsed.query:
        raise SubmissionValidationError(
            "Please link directly to a track or video, not just the platform homepage."
        )

    return cleaned


def validate_submission_source(
    *,
    attachment_url: str | None = None,
    attachment_filename: str | None = None,
    attachment_size: int | None = None,
    attachment_content_type: str | None = None,
    track_url: str | None = None,
) -> tuple[Literal["attachment", "url"], str]:
    """Validate that exactly one track source (audio attachment OR platform URL) is provided."""
    has_attachment = bool(attachment_url or attachment_filename)
    has_url = bool(track_url and track_url.strip())

    if has_attachment and has_url:
        raise SubmissionValidationError(
            "Provide either an audio file attachment OR a track URL, not both at once."
        )
    if not has_attachment and not has_url:
        raise SubmissionValidationError(
            "You must provide either an audio file attachment or a supported track URL."
        )

    if has_attachment:
        if not attachment_filename:
            raise SubmissionValidationError("Audio attachment filename is required.")
        validate_audio_attachment(
            attachment_filename,
            file_size=attachment_size,
            content_type=attachment_content_type,
        )
        if not attachment_url or not attachment_url.strip():
            raise SubmissionValidationError("Audio attachment URL is missing.")
        parsed_att = urlsplit(attachment_url.strip())
        if parsed_att.scheme.lower() not in {"http", "https"} or not parsed_att.hostname:
            raise SubmissionValidationError("Audio attachment URL is invalid.")
        return "attachment", attachment_url.strip()

    assert track_url is not None
    return "url", validate_track_url(track_url)


def validate_submission_input(
    *,
    title: str,
    genre: str,
    bpm: int | None = None,
    notes: str | None = None,
    attachment_url: str | None = None,
    attachment_filename: str | None = None,
    attachment_size: int | None = None,
    attachment_content_type: str | None = None,
    track_url: str | None = None,
) -> ValidatedSubmission:
    """Validate and normalize all fields of a track submission."""
    clean_title = validate_title(title)
    clean_genre = normalize_genre(genre)
    clean_bpm = validate_bpm(bpm)
    clean_notes = validate_notes(notes)
    source_type, source_url = validate_submission_source(
        attachment_url=attachment_url,
        attachment_filename=attachment_filename,
        attachment_size=attachment_size,
        attachment_content_type=attachment_content_type,
        track_url=track_url,
    )
    return ValidatedSubmission(
        title=clean_title,
        genre=clean_genre,
        bpm=clean_bpm,
        source_type=source_type,
        source_url=source_url,
        notes=clean_notes,
    )

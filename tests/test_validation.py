"""Tests for track submission validation and environment config parsing."""

from __future__ import annotations

from pathlib import Path

import pytest

from beat_feedback.config import BotConfig
from beat_feedback.services.validation import (
    SubmissionValidationError,
    normalize_genre,
    validate_audio_attachment,
    validate_bpm,
    validate_notes,
    validate_submission_input,
    validate_submission_source,
    validate_title,
    validate_track_url,
)


class TestAudioAttachmentValidation:
    @pytest.mark.parametrize(
        "filename",
        ["beat.mp3", "MASTER.WAV", "mix_v2.flac", "loop.ogg", "demo.m4a", "sketch.aac"],
    )
    def test_accepts_supported_extensions(self, filename: str) -> None:
        ext = validate_audio_attachment(filename, file_size=1024, content_type="audio/mpeg")
        assert ext == Path(filename).suffix.lower()

    @pytest.mark.parametrize("filename", ["payload.exe", "archive.zip", "notes.txt", "noext"])
    def test_rejects_unsupported_extensions(self, filename: str) -> None:
        with pytest.raises(SubmissionValidationError, match="Unsupported audio format"):
            validate_audio_attachment(filename, file_size=512)

    def test_rejects_empty_file_size(self) -> None:
        with pytest.raises(SubmissionValidationError, match="empty"):
            validate_audio_attachment("beat.mp3", file_size=0)

    def test_rejects_non_audio_content_type(self) -> None:
        with pytest.raises(SubmissionValidationError, match="MIME type"):
            validate_audio_attachment("fake.mp3", file_size=100, content_type="image/png")

    def test_accepts_generic_octet_stream_for_flac(self) -> None:
        ext = validate_audio_attachment(
            "beat.flac",
            file_size=2048,
            content_type="application/octet-stream",
        )
        assert ext == ".flac"


class TestTrackUrlValidation:
    @pytest.mark.parametrize(
        "url",
        [
            "https://soundcloud.com/producer/midnight-808",
            "https://on.soundcloud.com/abc123",
            "https://youtu.be/dQw4w9WgXcQ",
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            "https://music.youtube.com/watch?v=xyz",
            "https://open.spotify.com/track/4uLU6hMCjMI75M1A2tKUQC",
            "https://artist.bandcamp.com/track/neon-nights",
            "https://audius.co/producer/dark-drill",
        ],
    )
    def test_accepts_allowed_music_platforms(self, url: str) -> None:
        assert validate_track_url(url) == url

    @pytest.mark.parametrize(
        "url",
        [
            "ftp://soundcloud.com/user/track",
            "https://evil-soundcloud.com/user/track",
            "https://soundcloud.com.attacker.tld/user/track",
            "https://example.com/beat.mp3",
            "https://youtube.com/",
            "https://user:pass@soundcloud.com/artist/beat",
            "https://soundcloud.com/has space",
            "",
        ],
    )
    def test_rejects_invalid_or_disallowed_urls(self, url: str) -> None:
        with pytest.raises(SubmissionValidationError):
            validate_track_url(url)


class TestSubmissionSourceAndMetadata:
    def test_requires_exactly_one_source(self) -> None:
        with pytest.raises(SubmissionValidationError, match="must provide"):
            validate_submission_source()

        with pytest.raises(SubmissionValidationError, match="not both"):
            validate_submission_source(
                attachment_url="https://cdn.discordapp.com/attachments/1/2/beat.wav",
                attachment_filename="beat.wav",
                track_url="https://soundcloud.com/artist/beat",
            )

    @pytest.mark.parametrize("bpm", [None, 40, 128, 260])
    def test_valid_bpm_bounds(self, bpm: int | None) -> None:
        assert validate_bpm(bpm) == bpm

    @pytest.mark.parametrize("bpm", [0, 39, 261, -10, True])
    def test_invalid_bpm_bounds(self, bpm: int) -> None:
        with pytest.raises(SubmissionValidationError):
            validate_bpm(bpm)

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("Hip Hop", "hip-hop"),
            ("hiphop", "hip-hop"),
            ("  Lo Fi ", "lo-fi"),
            ("R&B", "rnb"),
            ("Drum & Bass", "drum-and-bass"),
            ("DNB", "drum-and-bass"),
            ("Boom_Bap", "boom-bap"),
            ("Afro Swing", "afro-swing"),
        ],
    )
    def test_genre_normalization(self, raw: str, expected: str) -> None:
        assert normalize_genre(raw) == expected

    @pytest.mark.parametrize("bad_genre", ["", "   ", "!!!", "a", "x" * 40])
    def test_invalid_genre_rejected(self, bad_genre: str) -> None:
        with pytest.raises(SubmissionValidationError):
            normalize_genre(bad_genre)

    def test_validate_title_and_notes(self) -> None:
        assert validate_title("  Midnight   Bounce  ") == "Midnight Bounce"
        assert validate_notes(None) == ""
        assert validate_notes("  Check low-end around 60Hz  ") == "Check low-end around 60Hz"

        with pytest.raises(SubmissionValidationError):
            validate_title("A")
        with pytest.raises(SubmissionValidationError):
            validate_notes("x" * 501)

    def test_composite_submission_validation(self) -> None:
        result = validate_submission_input(
            title="  Neon  Drive ",
            genre="Synth Wave",
            bpm=118,
            notes="Need feedback on snare punch",
            track_url="https://artist.bandcamp.com/track/neon-drive",
        )
        assert result.title == "Neon Drive"
        assert result.genre == "synthwave"
        assert result.bpm == 118
        assert result.source_type == "url"


class TestBotConfig:
    def test_loads_valid_config_from_env(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        monkeypatch.setenv("DISCORD_TOKEN", "secret-token")
        monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "custom.db"))
        monkeypatch.setenv("GUILD_ID", "123456789")
        monkeypatch.setenv("LOG_LEVEL", "debug")
        monkeypatch.setenv("WEEKLY_RECAP_CHECK_SECONDS", "60")

        cfg = BotConfig.from_env(load_dotenv_file=False)
        assert cfg.discord_token == "secret-token"
        assert cfg.database_path == tmp_path / "custom.db"
        assert cfg.guild_id == 123456789
        assert cfg.log_level == "DEBUG"
        assert cfg.weekly_recap_check_seconds == 60
        assert "secret-token" not in repr(cfg)

    def test_blank_guild_id_becomes_none(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("DISCORD_TOKEN", "secret-token")
        monkeypatch.setenv("GUILD_ID", "   ")
        cfg = BotConfig.from_env(load_dotenv_file=False)
        assert cfg.guild_id is None

    def test_missing_token_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("DISCORD_TOKEN", raising=False)
        with pytest.raises(ValueError, match="DISCORD_TOKEN"):
            BotConfig.from_env(load_dotenv_file=False)

    def test_invalid_guild_id_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("DISCORD_TOKEN", "secret-token")
        monkeypatch.setenv("GUILD_ID", "not-an-int")
        with pytest.raises(ValueError, match="GUILD_ID"):
            BotConfig.from_env(load_dotenv_file=False)

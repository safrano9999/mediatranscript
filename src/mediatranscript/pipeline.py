from __future__ import annotations

import json
import logging
import re
import shutil
import socket
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .config import Settings
from .db import JobStore, now
from .subtitles import Segment, parse_subtitle

LOGGER = logging.getLogger(__name__)
_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")


class JobCancelled(Exception):
    pass


def validate_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("url must be an absolute http or https URL")
    try:
        addresses = {item[4][0] for item in socket.getaddrinfo(parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)}
    except OSError as exc:
        raise ValueError("hostname could not be resolved") from exc
    import ipaddress
    for address in addresses:
        ip = ipaddress.ip_address(address)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
            raise ValueError("private, local and reserved destinations are not allowed")


def _subtitle_choice(info: dict[str, Any], language: str) -> tuple[str, str] | None:
    preferred = [] if language.lower() == "auto" else [language.lower(), language.lower().split("-")[0]]
    for collection_name in ("subtitles", "automatic_captions"):
        collection = info.get(collection_name) or {}
        keys = preferred + [key for key in collection if key not in preferred]
        for key in keys:
            tracks = collection.get(key) or []
            for track in tracks:
                if track.get("ext", "").lower() in {"vtt", "srt", "ttml"} and track.get("url"):
                    return key, track["url"]
    return None


class JobManager:
    def __init__(self, store: JobStore, settings: Settings):
        self.store = store
        self.settings = settings
        self.executor = ThreadPoolExecutor(max_workers=settings.workers, thread_name_prefix="mediatranscript")
        self._shutdown = threading.Event()

    def start(self, url: str, model: str | None, language: str | None, subtitles: bool | None, force_whisper: bool) -> dict[str, Any]:
        validate_url(url)
        selected_model = model or self.settings.model
        selected_language = language or self.settings.language
        if not _SAFE_NAME.fullmatch(selected_model):
            raise ValueError("model contains unsupported characters")
        if not _SAFE_NAME.fullmatch(selected_language) and selected_language.lower() != "auto":
            raise ValueError("language contains unsupported characters")
        use_subtitles = self.settings.use_subtitles_first if subtitles is None else bool(subtitles)
        job_id = self.store.create(url, selected_model, selected_language, use_subtitles, force_whisper)
        self.executor.submit(self._run, job_id)
        return {"job_id": job_id, "state": "queued", "link": f"/jobs/{job_id}"}

    def shutdown(self) -> None:
        self._shutdown.set()
        self.executor.shutdown(wait=False, cancel_futures=False)

    def _check_limits(self, job_id: str, deadline: float) -> None:
        if self._shutdown.is_set() or self.store.is_cancelled(job_id):
            raise JobCancelled()
        if time.monotonic() > deadline:
            raise TimeoutError(f"job exceeded the {self.settings.job_timeout_seconds}s timeout")

    def _run(self, job_id: str) -> None:
        job = self.store.get(job_id)
        if not job:
            return
        temporary: Path | None = None
        deadline = time.monotonic() + self.settings.job_timeout_seconds
        try:
            self.store.update(job_id, state="downloading", progress=0.08, started_at=job["started_at"] or now())
            self._check_limits(job_id, deadline)
            info, ydl = self._extract_info(job["url"], download=False)
            self.store.update(job_id, state="extracting", progress=0.18, title=info.get("title"), duration_seconds=info.get("duration"), metadata_json=json.dumps(self._metadata(info)))
            duration = info.get("duration")
            if duration and duration > self.settings.max_duration_seconds:
                raise ValueError(f"media exceeds the {self.settings.max_duration_seconds}s duration limit")
            self._check_limits(job_id, deadline)
            subtitle = None if job["force_whisper"] else _subtitle_choice(info, job["language_requested"])
            if job["use_subtitles_first"] and subtitle:
                language, subtitle_url = subtitle
                raw = ydl.urlopen(subtitle_url).read()
                segments = parse_subtitle(raw.decode("utf-8", errors="replace"))
                if segments:
                    result = self._save_result(job_id, "subtitles", language, segments, info)
                    self.store.update(job_id, **result)
                    return
            self._check_limits(job_id, deadline)
            temporary = self._download_audio(job_id, job["url"])
            self.store.update(job_id, state="transcribing", progress=0.34)
            self._check_limits(job_id, deadline)
            segments, language = self._transcribe(temporary, job["model"], job["language_requested"], deadline)
            result = self._save_result(job_id, "whisper", language, segments, info)
            self.store.update(job_id, **result)
        except JobCancelled:
            self.store.update(job_id, state="cancelled", progress=0, error="Job cancelled", finished_at=now())
        except Exception as exc:  # worker errors are reported through get_status
            LOGGER.warning("mediatranscript job %s failed: %s", job_id, exc)
            self.store.update(job_id, state="failed", progress=0, error=str(exc)[:1000], finished_at=now())
        finally:
            if temporary:
                shutil.rmtree(temporary.parent, ignore_errors=True)

    def _extract_info(self, url: str, download: bool) -> tuple[dict[str, Any], Any]:
        from yt_dlp import YoutubeDL
        options = {
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "skip_download": not download,
            "socket_timeout": 30,
            "max_filesize": self.settings.max_download_bytes,
            "cachedir": False,
        }
        ydl = YoutubeDL(options)
        return ydl.extract_info(url, download=download), ydl

    def _download_audio(self, job_id: str, url: str) -> Path:
        self.store.update(job_id, state="downloading", progress=0.24)
        from yt_dlp import YoutubeDL
        temporary_dir = Path(tempfile.mkdtemp(prefix=f"{job_id}-", dir=self.settings.data_dir))
        try:
            template = str(temporary_dir / "audio.%(ext)s")
            options = {
                "quiet": True,
                "no_warnings": True,
                "noplaylist": True,
                "format": "bestaudio/best",
                "outtmpl": template,
                "max_filesize": self.settings.max_download_bytes,
                "socket_timeout": 30,
                "cachedir": False,
                "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "wav", "preferredquality": "192"}],
            }
            with YoutubeDL(options) as ydl:
                ydl.download([url])
            files = sorted(temporary_dir.glob("audio.*"))
            if not files:
                raise RuntimeError("yt-dlp did not produce an audio file")
            return files[0]
        except Exception:
            shutil.rmtree(temporary_dir, ignore_errors=True)
            raise

    def _transcribe(self, audio: Path, model_name: str, language: str, deadline: float) -> tuple[list[Segment], str]:
        from faster_whisper import WhisperModel
        model = WhisperModel(model_name, device="cpu", compute_type=self.settings.compute_type, cpu_threads=self.settings.cpu_threads, num_workers=1, download_root=str(self.settings.model_dir))
        kwargs = {"vad_filter": True, "beam_size": 5}
        if language.lower() != "auto":
            kwargs["language"] = language
        segments, info = model.transcribe(str(audio), **kwargs)
        result = []
        for item in segments:
            if time.monotonic() > deadline:
                raise TimeoutError(f"job exceeded the {self.settings.job_timeout_seconds}s timeout")
            if item.text.strip():
                result.append(Segment(float(item.start), float(item.end), item.text.strip()))
        return result, getattr(info, "language", language)

    def _save_result(self, job_id: str, source: str, language: str, segments: list[Segment], info: dict[str, Any]) -> dict[str, Any]:
        output = self.settings.data_dir / f"{job_id}.json"
        payload = {"job_id": job_id, "source": source, "language": language, "segments": [{"start": s.start, "end": s.end, "text": s.text} for s in segments]}
        temporary = output.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        temporary.replace(output)
        return {
            "state": "done", "progress": 1, "source": source, "language_detected": language,
            "title": info.get("title"), "duration_seconds": info.get("duration"),
            "metadata_json": json.dumps(self._metadata(info)), "transcript_path": str(output),
            "finished_at": now(),
        }

    @staticmethod
    def _metadata(info: dict[str, Any]) -> dict[str, Any]:
        keys = ("id", "title", "uploader", "channel", "webpage_url", "duration", "upload_date", "extractor")
        return {key: info.get(key) for key in keys if info.get(key) is not None}

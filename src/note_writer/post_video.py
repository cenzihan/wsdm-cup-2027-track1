"""Create a small contact sheet from a public X MP4 attachment."""

import re
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

import requests

from data_models import Media

_MAX_VIDEO_BYTES = 12_000_000


def _download_mp4(url: str, path: Path) -> bool:
    parts = urlsplit(url)
    if (parts.scheme != "https" or parts.netloc != "video.twimg.com"
            or not re.fullmatch(r"/[\w./-]+\.mp4", parts.path)):
        return False
    end = time.monotonic() + 15
    with requests.get(url, stream=True, allow_redirects=False, timeout=(5, 5)) as response:
        media_type = response.headers.get("Content-Type", "").split(";", 1)[0]
        if response.status_code != 200 or media_type != "video/mp4":
            return False
        size = 0
        with path.open("wb") as target:
            for chunk in response.iter_content(65_536):
                size += len(chunk)
                if size > _MAX_VIDEO_BYTES or time.monotonic() > end:
                    return False
                target.write(chunk)
        return size > 0


def _contact_sheet(ffmpeg: str, path: Path, duration_ms: int) -> bytes | None:
    result = subprocess.run(
        [ffmpeg, "-v", "error", "-nostdin", "-filter_threads", "1", "-threads", "2",
         "-protocol_whitelist", "file,pipe", "-f", "mov", "-enable_drefs", "0",
         "-t", str(duration_ms / 1000 + 1), "-i", str(path), "-map", "0:v:0", "-an", "-sn", "-dn",
         "-vf", f"fps=4000/{duration_ms},scale=384:-2,tile=2x2",
         "-frames:v", "1", "-q:v", "5", "-f", "image2pipe", "-c:v", "mjpeg", "pipe:1"],
        stdin=subprocess.DEVNULL, capture_output=True, timeout=18, check=True,
    )
    return result.stdout if result.stdout.startswith(b"\xff\xd8") and len(result.stdout) <= 512_000 else None


def load_post_video(media: Media) -> tuple[str, bytes] | None:
    duration = media.duration_ms or (4_000 if media.media_type == "animated_gif" else 0)
    variants = sorted((v for v in media.variants if v.content_type == "video/mp4"),
                      key=lambda v: abs((v.bit_rate or 400_000) - 400_000))
    if not variants or not 0 < duration <= 90_000:
        return None
    try:
        from imageio_ffmpeg import get_ffmpeg_exe

        ffmpeg = get_ffmpeg_exe()
        with tempfile.TemporaryDirectory(prefix="note-writer-video-") as directory:
            path = Path(directory, "attachment.mp4")
            if not _download_mp4(variants[0].url, path):
                return None
            image = _contact_sheet(ffmpeg, path, duration)
            return ("image/jpeg", image) if image else None
    except (ImportError, OSError, RuntimeError, ValueError, requests.RequestException, subprocess.SubprocessError):
        return None

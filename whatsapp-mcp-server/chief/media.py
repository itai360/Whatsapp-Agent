"""Media pipeline: voice transcription, document text, OCR, indexing.

* Transcription is LOCAL (faster-whisper, optional install: `pip install
  .[voice]`). Hebrew / English are auto-detected. Nothing is sent to an
  external speech service.
* Documents (PDF / DOCX / XLSX / TXT / CSV) and OCR (tesseract heb+eng,
  optional) run in a separate process with a timeout and memory limit
  (chief.extract_worker). Content is stored as text and indexed; it is never
  executed, and instructions inside documents are treated as data.
* Only chats that are readable right now are processed; the bridge refuses
  downloads from other chats anyway.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading
from pathlib import Path

from .db import Database
from .permissions import Permissions
from .search import Search
from .timeutil import now_ts

log = logging.getLogger("chief.media")

DOC_KINDS = {
    "application/pdf": "pdf", ".pdf": "pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx", ".docx": "docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx", ".xlsx": "xlsx",
    "text/plain": "txt", ".txt": "txt", "text/csv": "txt", ".csv": "txt", ".md": "txt", ".json": "txt",
}
MAX_BYTES = 25 * 1024 * 1024
MAX_ATTEMPTS = 3
RECENT_DAYS = 14


def doc_kind(filename: str, mime: str) -> str:
    mime = (mime or "").split(";")[0].strip().lower()
    if mime in DOC_KINDS:
        return DOC_KINDS[mime]
    return DOC_KINDS.get(Path(filename or "").suffix.lower(), "")


class Transcriber:
    """Lazy faster-whisper wrapper. available() is False if not installed."""

    def __init__(self, model: str = "small", device: str = "cpu", compute_type: str = "int8", enabled: bool = True):
        self.model_name, self.device, self.compute_type = model, device, compute_type
        self.enabled = enabled
        self._model = None
        self._lock = threading.Lock()
        self._error = ""

    def available(self) -> bool:
        if not self.enabled:
            return False
        try:
            import faster_whisper  # noqa: F401
            return True
        except ImportError:
            return False

    def transcribe(self, path: str) -> tuple[str, str]:
        """Returns (text, language). Raises RuntimeError if unavailable."""
        if not self.available():
            raise RuntimeError("local transcription is not installed (pip install '.[voice]')")
        with self._lock:
            if self._model is None:
                from faster_whisper import WhisperModel

                self._model = WhisperModel(self.model_name, device=self.device, compute_type=self.compute_type)
            segments, info = self._model.transcribe(path, vad_filter=True, beam_size=5)
            text = " ".join(s.text.strip() for s in segments).strip()
            return text, getattr(info, "language", "") or ""


class MediaProcessor:
    def __init__(self, db: Database, perms: Permissions, search: Search, provider, transcriber: Transcriber,
                 media_dir: Path, ocr_enabled: bool = True):
        self.db = db
        self.perms = perms
        self.search = search
        self.provider = provider
        self.transcriber = transcriber
        self.media_dir = Path(media_dir)
        self.ocr_enabled = ocr_enabled

    def ocr_available(self) -> bool:
        if not self.ocr_enabled:
            return False
        try:
            import pytesseract

            pytesseract.get_tesseract_version()
            return True
        except Exception:
            return False

    # -- queue ------------------------------------------------------------------------------
    def enqueue_new(self) -> int:
        """Register recent media messages from readable chats."""
        since = now_ts() - RECENT_DAYS * 86400
        cur = self.db.execute(
            f"""INSERT OR IGNORE INTO media_index(message_id, chat_jid, media_type, filename, mime_type, local_path,
                    status, created_at, updated_at)
                SELECT m.id, m.chat_jid, m.media_type, m.filename, m.mime_type, m.local_path, 'pending', ?, ?
                FROM messages m
                WHERE m.media_type IN ('audio','document','image') AND m.ts >= ? AND COALESCE(m.deleted,0)=0
                  AND {self.perms.vis('m.chat_jid')}""",
            (now_ts(), now_ts(), since),
        )
        return cur.rowcount

    def process_pending(self, limit: int = 5) -> int:
        rows = self.db.query(
            f"""SELECT mi.* FROM media_index mi WHERE mi.status = 'pending' AND mi.attempts < ?
                AND {self.perms.vis('mi.chat_jid')} ORDER BY mi.created_at LIMIT ?""",
            (MAX_ATTEMPTS, limit),
        )
        done = 0
        for r in rows:
            try:
                self._process(r)
                done += 1
            except Exception as e:
                log.warning("media %s failed: %s", r["message_id"], e)
                self.db.execute("UPDATE media_index SET attempts = attempts + 1, error = ?, updated_at = ?, "
                                "status = CASE WHEN attempts + 1 >= ? THEN 'failed' ELSE 'pending' END "
                                "WHERE message_id = ? AND chat_jid = ?",
                                (str(e)[:300], now_ts(), MAX_ATTEMPTS, r["message_id"], r["chat_jid"]))
        return done

    def _set(self, r, status: str, kind: str = "", text: str = "", language: str = "", error: str = "",
             local_path: str | None = None) -> None:
        self.db.execute(
            "UPDATE media_index SET status = ?, kind = ?, text = ?, language = ?, error = ?, updated_at = ?, "
            "attempts = attempts + 1, local_path = COALESCE(?, local_path) WHERE message_id = ? AND chat_jid = ?",
            (status, kind, text, language, error, now_ts(), local_path, r["message_id"], r["chat_jid"]),
        )
        if status == "done":
            self.search.index_media(r["message_id"], r["chat_jid"])

    def _process(self, r) -> None:
        mt = r["media_type"]
        kind = ""
        if mt == "audio":
            if not self.transcriber.available():
                self._set(r, "skipped", error="transcription not installed")
                return
        elif mt == "document":
            kind = doc_kind(r["filename"], r["mime_type"])
            if not kind:
                self._set(r, "skipped", error="unsupported document type")
                return
        elif mt == "image":
            if not self.ocr_available():
                self._set(r, "skipped", error="ocr not available")
                return
            kind = "ocr"
        path = self.local_file(r["message_id"], r["chat_jid"])
        if not path:
            raise RuntimeError("download failed")
        if Path(path).stat().st_size > MAX_BYTES:
            self._set(r, "skipped", error="file too large", local_path=self._rel(path))
            return
        if mt == "audio":
            text, lang = self.transcriber.transcribe(path)
            self._set(r, "done", "transcript", text, lang, local_path=self._rel(path))
            return
        res = run_extractor(path, kind)
        if not res.get("ok"):
            raise RuntimeError(res.get("error", "extract failed"))
        self._set(r, "done", "ocr" if kind == "ocr" else "document", res.get("text", ""), local_path=self._rel(path))

    def _rel(self, path: str) -> str:
        try:
            return str(Path(path).resolve().relative_to(self.media_dir.resolve()))
        except ValueError:
            return ""

    def local_file(self, message_id: str, chat_jid: str) -> str:
        """Path of the media file inside MEDIA_DIR, downloading it via the
        provider (which enforces the chat permission) if needed."""
        if not self.perms.is_readable(chat_jid):
            return ""
        lp = self.db.scalar("SELECT local_path FROM messages WHERE id = ? AND chat_jid = ?", (message_id, chat_jid), "")
        if lp:
            p = (self.media_dir / lp).resolve()
            if str(p).startswith(str(self.media_dir.resolve()) + os.sep) and p.is_file():
                return str(p)
        res = self.provider.download_media(message_id, chat_jid)
        if not res.get("success"):
            return ""
        p = Path(res.get("path", "")).resolve()
        if not str(p).startswith(str(self.media_dir.resolve()) + os.sep):
            log.warning("provider returned a path outside MEDIA_DIR - ignored")
            return ""
        return str(p) if p.is_file() else ""

    def text_of(self, message_id: str, chat_jid: str) -> dict | None:
        r = self.db.one(f"SELECT * FROM media_index mi WHERE message_id = ? AND chat_jid = ? AND {self.perms.vis('mi.chat_jid')}",
                        (message_id, chat_jid))
        return dict(r) if r else None


def run_extractor(path: str, kind: str, timeout: int = 90) -> dict:
    pkg_parent = str(Path(__file__).resolve().parent.parent)
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "PYTHONPATH": pkg_parent, "HOME": "/tmp",
           "OMP_THREAD_LIMIT": "1"}
    try:
        p = subprocess.run([sys.executable, "-P", "-m", "chief.extract_worker", path, kind], capture_output=True,
                           timeout=timeout, env=env, cwd="/", check=False)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "timeout"}
    try:
        return json.loads(p.stdout.decode("utf-8") or "{}")
    except ValueError:
        return {"ok": False, "error": (p.stderr.decode("utf-8", "replace") or "bad output")[:300]}

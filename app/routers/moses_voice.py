"""Transcribe one explicitly recorded audio clip for the signed-in workspace."""
import os

import httpx
from fastapi import HTTPException, Request

MAX_AUDIO_BYTES = 24_000_000
FORMATS = {"audio/webm": "webm", "audio/mp4": "mp4", "audio/ogg": "ogg",
           "audio/wav": "wav", "audio/x-wav": "wav", "audio/mpeg": "mp3",
           "audio/x-m4a": "m4a", "video/mp4": "mp4", "video/webm": "webm"}


async def transcribe(request: Request):
    if not getattr(request.state, "auth_user", None):
        raise HTTPException(401, "Sign in to use dictation")
    platform = request.session.get("active_platform")
    role = request.state.auth_role
    if not (platform == "pds" and role in {"office_admin", "office", "lead", "tech"}
            or platform == "sdc" and role == "office_admin"):
        raise HTTPException(403, "Select your staff workspace to use dictation")
    mime = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if mime not in FORMATS:
        raise HTTPException(415, "Choose a WebM, MP4, Ogg, MP3 or WAV recording")
    key = os.getenv("OPENAI_API_KEY", "").strip()
    if not key:
        raise HTTPException(503, "The office transcription service is not configured")
    clip = bytearray()
    async for chunk in request.stream():
        if len(clip) + len(chunk) > MAX_AUDIO_BYTES:
            raise HTTPException(413, "Recording is too large. Use a shorter clip.")
        clip.extend(chunk)
    if not clip:
        raise HTTPException(400, "Recording is empty")
    try:
        async with httpx.AsyncClient(timeout=75) as client:
            model = os.getenv("MOSES_TRANSCRIPTION_MODEL") or "gpt-transcribe"
            async def submit(name):
                return await client.post(
                    "https://api.openai.com/v1/audio/transcriptions",
                    headers={"Authorization": "Bearer " + key}, data={"model": name},
                    files={"file": ("recording." + FORMATS[mime], bytes(clip), mime)})
            response = await submit(model)
            if (response.status_code == 404 and not os.getenv("MOSES_TRANSCRIPTION_MODEL")
                    and response.json().get("error", {}).get("code") == "model_not_found"):
                response = await submit("gpt-4o-mini-transcribe")
            response.raise_for_status()
            text = response.json().get("text")
    except (httpx.HTTPError, ValueError, AttributeError) as exc:
        raise HTTPException(502, "Transcription unavailable. Play the clip or retry.") from exc
    if not isinstance(text, str) or not text.strip():
        raise HTTPException(422, "No speech detected. Play the clip or record again.")
    return {"text": text.strip()}

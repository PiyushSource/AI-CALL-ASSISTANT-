"""Real-time telephony bridges for Twilio Media Streams & Exotel Voicebot."""

import asyncio
import base64
import json
import logging
from typing import Any, Awaitable, Callable
from urllib.parse import urlparse
from xml.sax.saxutils import escape, quoteattr

from fastapi import WebSocket, WebSocketDisconnect
from google.genai import types

from app.ai_service import (
    apply_saved_message,
    build_live_connect_config,
    get_gemini_live_client,
    summarize_call_fallback,
)
from app.audio import (
    exotel_pcm_to_gemini_pcm16,
    gemini_pcm24_to_exotel_pcm,
    gemini_pcm24_to_twilio_ulaw,
    twilio_ulaw_to_gemini_pcm16,
)
from app.config import get_settings
from app.database import Database

logger = logging.getLogger(__name__)


def _normalize_phone(number: str | None) -> str:
    if not number:
        return ""
    return "".join(ch for ch in number if ch.isdigit())


def resolve_public_ws_url(host: str, path: str, scheme_hint: str = "https") -> str:
    """Resolve the public wss:// URL from PUBLIC_BASE_URL, Render/Railway env, or request host."""
    settings = get_settings()
    base = settings.effective_public_base_url
    if base:
        parsed = urlparse(base)
        ws_scheme = "wss" if parsed.scheme == "https" else "ws"
        return f"{ws_scheme}://{parsed.netloc}{path}"
    ws_scheme = "wss" if scheme_hint == "https" else "ws"
    return f"{ws_scheme}://{host}{path}"


def build_twilio_voice_xml(
    *,
    ws_url: str,
    caller_number: str,
    called_number: str,
    call_sid: str,
    profile: dict[str, Any],
) -> str:
    """Generate TwiML response for an incoming Twilio call."""
    # Loop protection: never dial back to the caller if owner forwarding is enabled
    mode = profile.get("availability_mode", "unavailable")
    owner_phone = (profile.get("owner_phone_number") or "").strip()
    forward_when_available = bool(profile.get("forward_when_available", False))

    if (
        mode == "available"
        and forward_when_available
        and owner_phone
        and _normalize_phone(owner_phone) != _normalize_phone(caller_number)
        and _normalize_phone(owner_phone) != _normalize_phone(called_number)
    ):
        # Note: Only enable this if you are NOT forwarding your real phone to this virtual number!
        return f"""<?xml version="1.0" encoding="UTF-8"?>
<Response>
    <Dial timeout="20">{escape(owner_phone)}</Dial>
    <Connect>
        <Stream url={quoteattr(ws_url)}>
            <Parameter name="caller_number" value={quoteattr(caller_number)} />
            <Parameter name="called_number" value={quoteattr(called_number)} />
            <Parameter name="call_sid" value={quoteattr(call_sid)} />
        </Stream>
    </Connect>
</Response>"""

    return f"""<?xml version="1.0" encoding="UTF-8"?>
<Response>
    <Connect>
        <Stream url={quoteattr(ws_url)}>
            <Parameter name="caller_number" value={quoteattr(caller_number)} />
            <Parameter name="called_number" value={quoteattr(called_number)} />
            <Parameter name="call_sid" value={quoteattr(call_sid)} />
        </Stream>
    </Connect>
</Response>"""


class _TranscriptBuffer:
    """Accumulates streaming transcription fragments and flushes clean turns."""

    def __init__(self, db: Database, call_id: int) -> None:
        self.db = db
        self.call_id = call_id
        self.caller_parts: list[str] = []
        self.assistant_parts: list[str] = []

    def add_caller(self, text: str) -> None:
        if text:
            self.caller_parts.append(text)

    def add_assistant(self, text: str) -> None:
        if text:
            self.assistant_parts.append(text)

    def flush_caller(self) -> None:
        text = "".join(self.caller_parts).strip()
        self.caller_parts.clear()
        if text:
            self.db.add_transcript_turn(self.call_id, "caller", text)

    def flush_assistant(self) -> None:
        text = "".join(self.assistant_parts).strip()
        self.assistant_parts.clear()
        if text:
            self.db.add_transcript_turn(self.call_id, "assistant", text)

    def flush_all(self) -> None:
        self.flush_caller()
        self.flush_assistant()


async def _run_gemini_bridge(
    *,
    db: Database,
    call_id: int,
    profile: dict[str, Any],
    incoming_pcm16_queue: asyncio.Queue[bytes | None],
    send_audio_24k: Callable[[bytes], Awaitable[None]],
    send_clear: Callable[[], Awaitable[None]],
    close_call: Callable[[], Awaitable[None]],
) -> None:
    """Bidirectional audio bridge between a telephony WebSocket and Gemini Live API."""
    settings = get_settings()
    if not settings.gemini_api_key:
        logger.warning("GEMINI_API_KEY missing; closing live audio session for call %s", call_id)
        db.add_transcript_turn(
            call_id,
            "assistant",
            "Live call received, but GEMINI_API_KEY is not configured in .env yet.",
        )
        await close_call()
        return

    client = get_gemini_live_client()
    config = build_live_connect_config(profile)
    max_seconds = int(profile.get("max_call_seconds") or 180)
    transcript_buf = _TranscriptBuffer(db, call_id)
    end_requested = asyncio.Event()

    async with client.aio.live.connect(
        model=settings.gemini_live_model, config=config
    ) as session:
        # Prompt the assistant to speak its opening greeting immediately
        await session.send_client_content(
            turns=types.Content(
                role="user",
                parts=[
                    types.Part(
                        text="The phone call has just connected. Please greet the caller briefly now."
                    )
                ],
            ),
            turn_complete=True,
        )

        async def pump_caller_to_gemini() -> None:
            while not end_requested.is_set():
                chunk = await incoming_pcm16_queue.get()
                if chunk is None:
                    break
                await session.send_realtime_input(
                    audio=types.Blob(data=chunk, mime_type="audio/pcm;rate=16000")
                )

        async def pump_gemini_to_caller() -> None:
            async for response in session.receive():
                # 1. Tool / function calls
                if response.tool_call and response.tool_call.function_calls:
                    fn_responses: list[types.FunctionResponse] = []
                    should_end_after_reply = False
                    for fc in response.tool_call.function_calls:
                        args = dict(fc.args or {})
                        if fc.name == "save_message":
                            apply_saved_message(db, call_id, args)
                            fn_responses.append(
                                types.FunctionResponse(
                                    id=fc.id,
                                    name=fc.name,
                                    response={"status": "saved"},
                                )
                            )
                        elif fc.name == "end_call":
                            should_end_after_reply = True
                            fn_responses.append(
                                types.FunctionResponse(
                                    id=fc.id,
                                    name=fc.name,
                                    response={"status": "ending_call"},
                                )
                            )
                        else:
                            fn_responses.append(
                                types.FunctionResponse(
                                    id=fc.id,
                                    name=fc.name,
                                    response={"status": "unknown_tool"},
                                )
                            )
                    if fn_responses:
                        await session.send_tool_response(function_responses=fn_responses)
                    if should_end_after_reply:
                        # Give the goodbye audio a brief moment to finish streaming
                        await asyncio.sleep(2.5)
                        end_requested.set()
                        break

                # 2. Server content (audio, transcriptions, barge-in)
                sc = response.server_content
                if not sc:
                    continue

                if sc.input_transcription and sc.input_transcription.text:
                    # Caller spoke -> flush previous assistant chunk first if any
                    if transcript_buf.assistant_parts:
                        transcript_buf.flush_assistant()
                    transcript_buf.add_caller(sc.input_transcription.text)

                if sc.output_transcription and sc.output_transcription.text:
                    if transcript_buf.caller_parts:
                        transcript_buf.flush_caller()
                    transcript_buf.add_assistant(sc.output_transcription.text)

                if sc.interrupted:
                    transcript_buf.flush_assistant()
                    await send_clear()

                if sc.model_turn and sc.model_turn.parts:
                    for part in sc.model_turn.parts:
                        if part.inline_data and part.inline_data.data:
                            await send_audio_24k(part.inline_data.data)

                if sc.turn_complete:
                    transcript_buf.flush_all()

        async def enforce_timeout() -> None:
            await asyncio.sleep(max_seconds)
            end_requested.set()

        tasks = [
            asyncio.create_task(pump_caller_to_gemini()),
            asyncio.create_task(pump_gemini_to_caller()),
            asyncio.create_task(enforce_timeout()),
        ]
        try:
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            for t in done:
                exc = t.exception()
                if exc and not isinstance(exc, asyncio.CancelledError):
                    logger.exception("Gemini bridge task error: %s", exc)
        finally:
            transcript_buf.flush_all()
            if end_requested.is_set():
                await close_call()


async def handle_twilio_media_stream(websocket: WebSocket, db: Database) -> None:
    """Handle Twilio bidirectional Media Streams WebSocket (8kHz G.711 mu-law)."""
    await websocket.accept()
    stream_sid: str | None = None
    call_id: int | None = None
    incoming_queue: asyncio.Queue[bytes | None] = asyncio.Queue()
    bridge_task: asyncio.Task[None] | None = None
    ws_closed = False

    async def send_audio_24k(pcm_24k: bytes) -> None:
        nonlocal ws_closed
        if not stream_sid or ws_closed:
            return
        ulaw_8k = gemini_pcm24_to_twilio_ulaw(pcm_24k)
        payload = base64.b64encode(ulaw_8k).decode("ascii")
        try:
            await websocket.send_json(
                {
                    "event": "media",
                    "streamSid": stream_sid,
                    "media": {"payload": payload},
                }
            )
        except Exception:
            ws_closed = True

    async def send_clear() -> None:
        nonlocal ws_closed
        if not stream_sid or ws_closed:
            return
        try:
            await websocket.send_json({"event": "clear", "streamSid": stream_sid})
        except Exception:
            ws_closed = True

    async def close_call() -> None:
        nonlocal ws_closed
        if ws_closed:
            return
        ws_closed = True
        try:
            await websocket.close()
        except Exception:
            pass

    try:
        async for raw_text in websocket.iter_text():
            data = json.loads(raw_text)
            event = data.get("event")

            if event == "connected":
                continue

            if event == "start":
                start = data.get("start") or {}
                stream_sid = start.get("streamSid")
                call_sid = start.get("callSid") or ""
                custom = start.get("customParameters") or {}
                caller_number = custom.get("caller_number") or "Unknown"
                called_number = custom.get("called_number") or ""
                if not call_sid:
                    call_sid = custom.get("call_sid") or ""

                existing = db.find_call_by_sid(call_sid) if call_sid else None
                if existing:
                    call_id = existing["id"]
                    db.update_call(call_id, {"status": "in_progress"})
                else:
                    record = db.create_call(
                        provider="twilio",
                        caller_number=caller_number,
                        called_number=called_number,
                        external_call_sid=call_sid,
                        status="in_progress",
                    )
                    call_id = record["id"]

                profile = db.get_settings()
                bridge_task = asyncio.create_task(
                    _run_gemini_bridge(
                        db=db,
                        call_id=call_id,
                        profile=profile,
                        incoming_pcm16_queue=incoming_queue,
                        send_audio_24k=send_audio_24k,
                        send_clear=send_clear,
                        close_call=close_call,
                    )
                )

            elif event == "media":
                media = data.get("media") or {}
                # Only forward inbound caller audio
                track = media.get("track", "inbound")
                if track != "inbound":
                    continue
                b64 = media.get("payload")
                if b64:
                    ulaw_8k = base64.b64decode(b64)
                    pcm_16k = twilio_ulaw_to_gemini_pcm16(ulaw_8k)
                    await incoming_queue.put(pcm_16k)

            elif event == "stop":
                break

    except WebSocketDisconnect:
        logger.info("Twilio WebSocket disconnected for call_id=%s", call_id)
    except Exception:
        logger.exception("Error in Twilio Media Stream handler")
    finally:
        ws_closed = True
        await incoming_queue.put(None)
        if bridge_task:
            try:
                await asyncio.wait_for(bridge_task, timeout=5.0)
            except (asyncio.TimeoutError, Exception):
                bridge_task.cancel()
        if call_id is not None:
            db.finalize_call(call_id, status="completed")
            await summarize_call_fallback(db, call_id)


async def handle_exotel_voicebot_stream(websocket: WebSocket, db: Database) -> None:
    """Handle Exotel Voicebot / AgentStream WebSocket (mono PCM16 s16le)."""
    await websocket.accept()
    settings = get_settings()

    # Exotel supports ?sample-rate=8000 | 16000 | 24000
    rate_param = websocket.query_params.get("sample-rate") or str(
        settings.exotel_default_sample_rate
    )
    try:
        stream_rate = int(rate_param)
        if stream_rate not in {8000, 16000, 24000}:
            stream_rate = 16000
    except ValueError:
        stream_rate = 16000

    stream_sid: str | None = None
    call_id: int | None = None
    incoming_queue: asyncio.Queue[bytes | None] = asyncio.Queue()
    bridge_task: asyncio.Task[None] | None = None
    ws_closed = False

    # Exotel prefers ~100ms chunks on outbound audio (e.g., 3200 bytes @ 16kHz PCM16)
    outbound_chunk_bytes = int(stream_rate * 2 * 0.1)

    async def send_audio_24k(pcm_24k: bytes) -> None:
        nonlocal ws_closed
        if not stream_sid or ws_closed:
            return
        pcm_out = gemini_pcm24_to_exotel_pcm(pcm_24k, output_rate=stream_rate)
        for offset in range(0, len(pcm_out), outbound_chunk_bytes):
            chunk = pcm_out[offset : offset + outbound_chunk_bytes]
            if not chunk:
                continue
            payload = base64.b64encode(chunk).decode("ascii")
            try:
                await websocket.send_json(
                    {
                        "event": "media",
                        "stream_sid": stream_sid,
                        "media": {"payload": payload},
                    }
                )
            except Exception:
                ws_closed = True
                return

    async def send_clear() -> None:
        nonlocal ws_closed
        if not stream_sid or ws_closed:
            return
        try:
            await websocket.send_json({"event": "clear", "stream_sid": stream_sid})
        except Exception:
            ws_closed = True

    async def close_call() -> None:
        nonlocal ws_closed
        if ws_closed:
            return
        ws_closed = True
        try:
            await websocket.close()
        except Exception:
            pass

    try:
        async for raw_text in websocket.iter_text():
            data = json.loads(raw_text)
            event = data.get("event")

            if event == "connected":
                continue

            if event == "start":
                start = data.get("start") or {}
                stream_sid = start.get("stream_sid") or start.get("streamSid")
                call_sid = start.get("call_sid") or start.get("callSid") or ""
                caller_number = (
                    start.get("from")
                    or start.get("caller")
                    or (start.get("custom_parameters") or {}).get("from")
                    or "Unknown"
                )
                called_number = (
                    start.get("to")
                    or (start.get("custom_parameters") or {}).get("to")
                    or ""
                )
                # Respect sample rate reported by Exotel if present
                media_fmt = start.get("media_format") or {}
                if media_fmt.get("sample_rate"):
                    try:
                        reported = int(media_fmt["sample_rate"])
                        if reported in {8000, 16000, 24000}:
                            stream_rate = reported
                            outbound_chunk_bytes = int(stream_rate * 2 * 0.1)
                    except (TypeError, ValueError):
                        pass

                record = db.create_call(
                    provider="exotel",
                    caller_number=str(caller_number),
                    called_number=str(called_number),
                    external_call_sid=str(call_sid),
                    status="in_progress",
                )
                call_id = record["id"]

                profile = db.get_settings()
                bridge_task = asyncio.create_task(
                    _run_gemini_bridge(
                        db=db,
                        call_id=call_id,
                        profile=profile,
                        incoming_pcm16_queue=incoming_queue,
                        send_audio_24k=send_audio_24k,
                        send_clear=send_clear,
                        close_call=close_call,
                    )
                )

            elif event == "media":
                media = data.get("media") or {}
                b64 = media.get("payload")
                if b64:
                    pcm_bytes = base64.b64decode(b64)
                    pcm_16k = exotel_pcm_to_gemini_pcm16(pcm_bytes, input_rate=stream_rate)
                    await incoming_queue.put(pcm_16k)

            elif event == "clear":
                continue

            elif event == "stop":
                break

    except WebSocketDisconnect:
        logger.info("Exotel WebSocket disconnected for call_id=%s", call_id)
    except Exception:
        logger.exception("Error in Exotel Voicebot stream handler")
    finally:
        ws_closed = True
        await incoming_queue.put(None)
        if bridge_task:
            try:
                await asyncio.wait_for(bridge_task, timeout=5.0)
            except (asyncio.TimeoutError, Exception):
                bridge_task.cancel()
        if call_id is not None:
            db.finalize_call(call_id, status="completed")
            await summarize_call_fallback(db, call_id)

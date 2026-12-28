"""FastAPI entrypoint for the Personal AI Call Assistant."""

import base64
import hashlib
import hmac
import logging
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, WebSocket
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.ai_service import (
    generate_simulator_greeting,
    run_simulator_turn,
    summarize_call_fallback,
)
from app.config import BASE_DIR, get_settings
from app.database import get_db
from app.telephony import (
    build_twilio_voice_xml,
    handle_exotel_voicebot_stream,
    handle_twilio_media_stream,
    resolve_public_ws_url,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

STATIC_DIR = BASE_DIR / "static"

app = FastAPI(
    title="Personal AI Call Assistant",
    version="1.0.0",
    description="Multilingual AI phone assistant with Twilio/Exotel live streams and web dashboard.",
)

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


# --- Auth helper (optional DASHBOARD_API_KEY) ---


def require_dashboard_auth(x_api_key: str | None = Header(default=None)) -> None:
    expected = get_settings().dashboard_api_key.strip()
    if expected and x_api_key != expected:
        raise HTTPException(status_code=401, detail="Invalid or missing X-API-Key header")


def _verify_twilio_signature(url: str, form_data: dict[str, Any], signature: str, auth_token: str) -> bool:
    """Verify Twilio X-Twilio-Signature using stdlib HMAC-SHA1."""
    if not signature or not auth_token:
        return False
    payload = url + "".join(f"{k}{form_data[k]}" for k in sorted(form_data.keys()))
    digest = hmac.new(auth_token.encode("utf-8"), payload.encode("utf-8"), hashlib.sha1).digest()
    expected = base64.b64encode(digest).decode("utf-8")
    return hmac.compare_digest(expected, signature)


# --- Pydantic Models ---


class SettingsUpdate(BaseModel):
    owner_name: str | None = None
    assistant_name: str | None = None
    availability_mode: str | None = None
    away_reason: str | None = None
    return_time: str | None = None
    voice_name: str | None = None
    greeting_hint: str | None = None
    max_call_seconds: int | None = Field(default=None, ge=30, le=600)
    forward_when_available: bool | None = None
    owner_phone_number: str | None = None


class CallUpdate(BaseModel):
    is_read: bool | None = None
    notes: str | None = None
    urgency: str | None = None
    caller_name: str | None = None


class SimulatorStartRequest(BaseModel):
    caller_number: str = "+919800000000"


class SimulatorTurnRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)


# --- Dashboard UI ---


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(Path(STATIC_DIR) / "index.html")


@app.get("/manifest.json")
async def manifest() -> FileResponse:
    return FileResponse(Path(STATIC_DIR) / "manifest.json", media_type="application/manifest+json")


@app.get("/sw.js")
async def service_worker() -> FileResponse:
    return FileResponse(Path(STATIC_DIR) / "sw.js", media_type="application/javascript")


# --- Health & Setup Info ---


@app.get("/api/health")
async def health(request: Request) -> dict[str, Any]:
    settings = get_settings()
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or f"localhost:{settings.port}"
    scheme = request.headers.get("x-forwarded-proto") or request.url.scheme or "http"
    base = settings.effective_public_base_url or f"{scheme}://{host}"
    ws_twilio = resolve_public_ws_url(host, "/ws/twilio", scheme_hint=scheme)
    ws_exotel = resolve_public_ws_url(
        host, f"/ws/exotel?sample-rate={settings.exotel_default_sample_rate}", scheme_hint=scheme
    )
    return {
        "status": "ok",
        "gemini_configured": bool(settings.gemini_api_key),
        "gemini_live_model": settings.gemini_live_model,
        "gemini_text_model": settings.gemini_text_model,
        "twilio_configured": bool(settings.twilio_account_sid and settings.twilio_phone_number),
        "twilio_phone_number": settings.twilio_phone_number,
        "auth_enabled": bool(settings.dashboard_api_key),
        "webhooks": {
            "twilio_voice": f"{base}/webhooks/twilio/voice",
            "twilio_status": f"{base}/webhooks/twilio/status",
            "twilio_ws": ws_twilio,
            "exotel_voicebot_ws": ws_exotel,
            "exotel_info": f"{base}/webhooks/exotel/voicebot",
        },
    }


@app.get("/api/stats", dependencies=[Depends(require_dashboard_auth)])
async def stats() -> dict[str, Any]:
    return get_db().get_stats()


# --- Profile Settings ---


@app.get("/api/settings", dependencies=[Depends(require_dashboard_auth)])
async def read_settings() -> dict[str, Any]:
    return get_db().get_settings()


@app.put("/api/settings", dependencies=[Depends(require_dashboard_auth)])
async def save_settings(payload: SettingsUpdate) -> dict[str, Any]:
    return get_db().update_settings(payload.model_dump(exclude_none=True))


# --- Calls CRUD ---


@app.get("/api/calls", dependencies=[Depends(require_dashboard_auth)])
async def list_calls(
    search: str = Query(default=""),
    urgency: str = Query(default=""),
    unread_only: bool = Query(default=False),
    limit: int = Query(default=100, ge=1, le=500),
) -> dict[str, Any]:
    items = get_db().list_calls(
        search=search, urgency=urgency, unread_only=unread_only, limit=limit
    )
    return {"calls": items, "count": len(items)}


@app.get("/api/calls/{call_id}", dependencies=[Depends(require_dashboard_auth)])
async def get_call_detail(call_id: int) -> dict[str, Any]:
    call = get_db().get_call(call_id, include_transcript=True)
    if not call:
        raise HTTPException(status_code=404, detail="Call not found")
    return call


@app.patch("/api/calls/{call_id}", dependencies=[Depends(require_dashboard_auth)])
async def patch_call(call_id: int, payload: CallUpdate) -> dict[str, Any]:
    updated = get_db().update_call(call_id, payload.model_dump(exclude_none=True))
    if not updated:
        raise HTTPException(status_code=404, detail="Call not found")
    return updated


@app.delete("/api/calls/{call_id}", dependencies=[Depends(require_dashboard_auth)])
async def remove_call(call_id: int) -> dict[str, Any]:
    deleted = get_db().delete_call(call_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Call not found")
    return {"deleted": True, "id": call_id}


# --- Built-in Call Simulator (test without Twilio/Exotel!) ---


@app.post("/api/simulator/start", dependencies=[Depends(require_dashboard_auth)])
async def simulator_start(payload: SimulatorStartRequest) -> dict[str, Any]:
    db = get_db()
    profile = db.get_settings()
    call = db.create_call(
        provider="simulator",
        caller_number=payload.caller_number.strip() or "+919800000000",
        called_number=get_settings().twilio_phone_number or "AI Assistant",
        status="in_progress",
    )
    greeting = await generate_simulator_greeting(profile)
    db.add_transcript_turn(call["id"], "assistant", greeting)
    return {
        "call_id": call["id"],
        "greeting": greeting,
        "demo_mode": not bool(get_settings().gemini_api_key),
        "call": db.get_call(call["id"], include_transcript=True),
    }


@app.post("/api/simulator/{call_id}/turn", dependencies=[Depends(require_dashboard_auth)])
async def simulator_turn(call_id: int, payload: SimulatorTurnRequest) -> dict[str, Any]:
    try:
        return await run_simulator_turn(get_db(), call_id, payload.message.strip())
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Simulator turn failed")
        raise HTTPException(status_code=500, detail=f"AI error: {exc}") from exc


@app.post("/api/simulator/{call_id}/end", dependencies=[Depends(require_dashboard_auth)])
async def simulator_end(call_id: int) -> dict[str, Any]:
    db = get_db()
    call = db.finalize_call(call_id, status="completed")
    if not call:
        raise HTTPException(status_code=404, detail="Call not found")
    await summarize_call_fallback(db, call_id)
    return db.get_call(call_id, include_transcript=True) or call


# --- Twilio Webhooks & Media Stream ---


@app.post("/webhooks/twilio/voice")
async def twilio_voice_webhook(request: Request) -> Response:
    settings = get_settings()
    form = await request.form()
    form_dict = {k: str(v) for k, v in form.items()}

    if settings.validate_twilio_signature and settings.twilio_auth_token:
        sig = request.headers.get("x-twilio-signature", "")
        public_url = (
            f"{settings.effective_public_base_url}/webhooks/twilio/voice"
            if settings.effective_public_base_url
            else str(request.url)
        )
        if not _verify_twilio_signature(public_url, form_dict, sig, settings.twilio_auth_token):
            raise HTTPException(status_code=403, detail="Invalid Twilio signature")

    caller_number = form_dict.get("From", "Unknown")
    called_number = form_dict.get("To", "")
    call_sid = form_dict.get("CallSid", "")

    db = get_db()
    profile = db.get_settings()

    if call_sid and not db.find_call_by_sid(call_sid):
        db.create_call(
            provider="twilio",
            caller_number=caller_number,
            called_number=called_number,
            external_call_sid=call_sid,
            status="ringing",
        )

    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or f"localhost:{settings.port}"
    scheme = request.headers.get("x-forwarded-proto") or request.url.scheme or "https"
    ws_url = resolve_public_ws_url(host, "/ws/twilio", scheme_hint=scheme)

    xml = build_twilio_voice_xml(
        ws_url=ws_url,
        caller_number=caller_number,
        called_number=called_number,
        call_sid=call_sid,
        profile=profile,
    )
    return Response(content=xml, media_type="application/xml")


@app.post("/webhooks/twilio/status")
async def twilio_status_webhook(request: Request) -> JSONResponse:
    form = await request.form()
    call_sid = str(form.get("CallSid", ""))
    call_status = str(form.get("CallStatus", "completed")).lower()
    duration_raw = form.get("CallDuration")

    db = get_db()
    if call_sid:
        call = db.find_call_by_sid(call_sid)
        if call:
            updates: dict[str, Any] = {"status": call_status}
            if duration_raw is not None:
                try:
                    updates["duration_seconds"] = int(str(duration_raw))
                except ValueError:
                    pass
            db.update_call(call["id"], updates)
            if call_status in {"completed", "canceled", "failed", "busy", "no-answer"}:
                db.finalize_call(call["id"], status=call_status)
                await summarize_call_fallback(db, call["id"])

    return JSONResponse({"ok": True})


@app.websocket("/ws/twilio")
async def twilio_ws(websocket: WebSocket) -> None:
    await handle_twilio_media_stream(websocket, get_db())


# --- Exotel Voicebot / Stream Endpoints ---


@app.api_route("/webhooks/exotel/voicebot", methods=["GET", "POST"])
async def exotel_voicebot_info(request: Request) -> JSONResponse:
    """Helper endpoint returning the WSS URL to configure in Exotel's Voicebot Applet."""
    settings = get_settings()
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or f"localhost:{settings.port}"
    scheme = request.headers.get("x-forwarded-proto") or request.url.scheme or "https"
    ws_url = resolve_public_ws_url(
        host,
        f"/ws/exotel?sample-rate={settings.exotel_default_sample_rate}",
        scheme_hint=scheme,
    )
    return JSONResponse({"url": ws_url, "sample_rate": settings.exotel_default_sample_rate})


@app.websocket("/ws/exotel")
async def exotel_ws(websocket: WebSocket) -> None:
    await handle_exotel_voicebot_stream(websocket, get_db())

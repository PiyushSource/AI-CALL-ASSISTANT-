"""Gemini AI services: Live voice config, post-call summarization, and simulator."""

import asyncio
import json
import logging
import re
from typing import Any

from google import genai
from google.genai import types

from app.config import get_settings
from app.database import Database
from app.prompts import build_summary_prompt, build_voice_system_prompt

logger = logging.getLogger(__name__)


def _normalize_urgency(value: str | None) -> str:
    val = (value or "normal").strip().lower()
    if val in {"low", "normal", "high", "urgent"}:
        return val
    return "normal"


def _extract_json_object(raw: str) -> dict[str, Any]:
    text = (raw or "").strip()
    if not text:
        return {}
    # Strip optional markdown code fences
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if fence:
        text = fence.group(1)
    else:
        brace = re.search(r"\{.*\}", text, re.DOTALL)
        if brace:
            text = brace.group(0)
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        return {}


def get_gemini_live_client() -> genai.Client:
    settings = get_settings()
    if not settings.gemini_api_key:
        raise RuntimeError("GEMINI_API_KEY is not configured in .env")
    return genai.Client(
        api_key=settings.gemini_api_key,
        http_options={"api_version": "v1beta"},
    )


def get_gemini_text_client() -> genai.Client:
    settings = get_settings()
    if not settings.gemini_api_key:
        raise RuntimeError("GEMINI_API_KEY is not configured in .env")
    return genai.Client(api_key=settings.gemini_api_key)


def build_live_connect_config(profile: dict[str, Any]) -> types.LiveConnectConfig:
    """Build Gemini Live API config with native voice, multilingual prompt, and tools."""
    voice_name = profile.get("voice_name") or get_settings().gemini_voice_name or "Aoede"

    save_message_decl = types.FunctionDeclaration(
        name="save_message",
        description=(
            "Save the caller's message and structured call details for the owner. "
            "Call this once you know why the caller is calling and what message to pass on."
        ),
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "caller_name": types.Schema(
                    type=types.Type.STRING,
                    description="Caller's name if provided, else empty string.",
                ),
                "detected_language": types.Schema(
                    type=types.Type.STRING,
                    description="Language used by the caller, e.g. English, Hindi, Hinglish, Marathi, Spanish.",
                ),
                "reason": types.Schema(
                    type=types.Type.STRING,
                    description="Short 3-10 word reason for the call, written in English.",
                ),
                "message_summary": types.Schema(
                    type=types.Type.STRING,
                    description="Clear 1-3 sentence message summary for the owner, written in English.",
                ),
                "urgency": types.Schema(
                    type=types.Type.STRING,
                    description="One of: low, normal, high, urgent.",
                ),
                "callback_time": types.Schema(
                    type=types.Type.STRING,
                    description="Best time to call back if mentioned, else empty string.",
                ),
            },
            required=["reason", "message_summary", "urgency", "detected_language"],
        ),
    )

    end_call_decl = types.FunctionDeclaration(
        name="end_call",
        description=(
            "End the phone call politely AFTER you have thanked the caller and said goodbye."
        ),
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "reason": types.Schema(
                    type=types.Type.STRING,
                    description="Brief reason for ending the call, e.g. message_taken or spam.",
                ),
            },
        ),
    )

    return types.LiveConnectConfig(
        response_modalities=[types.Modality.AUDIO],
        speech_config=types.SpeechConfig(
            voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(
                    voice_name=voice_name
                )
            )
        ),
        system_instruction=types.Content(
            parts=[types.Part(text=build_voice_system_prompt(profile))]
        ),
        input_audio_transcription=types.AudioTranscriptionConfig(),
        output_audio_transcription=types.AudioTranscriptionConfig(),
        tools=[types.Tool(function_declarations=[save_message_decl, end_call_decl])],
    )


def apply_saved_message(db: Database, call_id: int, args: dict[str, Any]) -> dict[str, Any]:
    """Persist structured message details returned by the AI tool."""
    updates: dict[str, Any] = {
        "caller_name": args.get("caller_name") or "",
        "detected_language": args.get("detected_language") or "Auto-detect",
        "reason": args.get("reason") or "",
        "message_summary": args.get("message_summary") or "",
        "urgency": _normalize_urgency(args.get("urgency")),
        "callback_time": args.get("callback_time") or "",
    }
    db.update_call(call_id, updates)
    return updates


async def summarize_call_fallback(db: Database, call_id: int) -> None:
    """If a call ended before `save_message` ran, generate a summary from the transcript."""
    call = db.get_call(call_id, include_transcript=True)
    if not call:
        return

    # Skip if a structured summary was already captured
    if call.get("message_summary"):
        return

    transcript = call.get("transcript") or []
    caller_turns = [t for t in transcript if t["role"] == "caller"]
    if not caller_turns:
        db.update_call(
            call_id,
            {
                "reason": call.get("reason") or "Caller hung up",
                "message_summary": "The caller disconnected before leaving a message.",
                "urgency": "low",
            },
        )
        return

    transcript_text = "\n".join(
        f"{t['role'].capitalize()}: {t['text']}" for t in transcript
    )
    settings = get_settings()
    if not settings.gemini_api_key:
        joined = " ".join(t["text"] for t in caller_turns)[:280]
        db.update_call(
            call_id,
            {
                "reason": "Message captured (no AI key)",
                "message_summary": joined,
                "urgency": "normal",
            },
        )
        return

    profile = db.get_settings()
    prompt = build_summary_prompt(transcript_text, profile.get("owner_name") or "the owner")

    try:
        def _call_model() -> str:
            client = get_gemini_text_client()
            resp = client.models.generate_content(
                model=settings.gemini_text_model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    temperature=0.1,
                ),
            )
            return resp.text or ""

        raw = await asyncio.to_thread(_call_model)
        parsed = _extract_json_object(raw)
        if parsed:
            apply_saved_message(db, call_id, parsed)
    except Exception:
        logger.exception("Post-call fallback summarization failed for call_id=%s", call_id)
        joined = " ".join(t["text"] for t in caller_turns)[:280]
        db.update_call(
            call_id,
            {
                "reason": "Call message",
                "message_summary": joined,
            },
        )


def _detect_simple_language(text: str) -> str:
    """Lightweight script detector used only in offline demo simulator mode."""
    if re.search(r"[\u0900-\u097F]", text):
        return "Hindi"
    if re.search(r"[\u0B80-\u0BFF]", text):
        return "Tamil"
    if re.search(r"[\u0C00-\u0C7F]", text):
        return "Telugu"
    if re.search(r"[\u0980-\u09FF]", text):
        return "Bengali"
    if re.search(r"[\u0600-\u06FF]", text):
        return "Arabic"
    lowered = text.lower()
    hinglish_markers = {"namaste", "bhai", "nahi", "kya", "hai", "haan", "baat", "bata", "karna", "kab", "aap"}
    if any(word in lowered.split() for word in hinglish_markers):
        return "Hinglish"
    spanish_markers = {"hola", "gracias", "llamar", "por", "favor", "mensaje", "necesito"}
    if any(word in lowered.split() for word in spanish_markers):
        return "Spanish"
    return "English"


async def generate_simulator_greeting(profile: dict[str, Any]) -> str:
    """Generate the opening greeting for the web call simulator."""
    owner_name = profile.get("owner_name") or "the owner"
    assistant_name = profile.get("assistant_name") or "Aria"
    away_reason = profile.get("away_reason") or "can't take your call right now"
    return (
        f"Hello! You've reached {owner_name}'s assistant, {assistant_name}. "
        f"{owner_name} — {away_reason.rstrip('.')}. "
        f"How can I help you today?"
    )


async def run_simulator_turn(
    db: Database, call_id: int, caller_message: str
) -> dict[str, Any]:
    """Process one simulated caller turn, save transcript, and return AI reply."""
    db.add_transcript_turn(call_id, "caller", caller_message)
    call = db.get_call(call_id, include_transcript=True)
    if not call:
        raise ValueError(f"Call {call_id} not found")

    profile = db.get_settings()
    settings = get_settings()

    # Demo fallback when GEMINI_API_KEY is not configured yet
    if not settings.gemini_api_key:
        lang = _detect_simple_language(caller_message)
        turns = [t for t in call.get("transcript", []) if t["role"] == "caller"]
        owner_name = profile.get("owner_name") or "the owner"
        if len(turns) == 1:
            if lang in {"Hindi", "Hinglish"}:
                reply = (
                    f"Ji bilkul! Main {owner_name} tak aapka message pahuncha dungi. "
                    f"Kya aap apna naam aur call karne ki wajah bata sakte hain?"
                )
            elif lang == "Spanish":
                reply = (
                    f"Claro, con gusto le paso el mensaje a {owner_name}. "
                    f"¿Me puede decir su nombre y el motivo de su llamada?"
                )
            else:
                reply = (
                    f"Of course, I'd be happy to pass a message along to {owner_name}. "
                    f"May I have your name and what this is regarding?"
                )
            db.update_call(call_id, {"detected_language": lang})
            db.add_transcript_turn(call_id, "assistant", reply)
            return {
                "reply": reply,
                "detected_language": lang,
                "message_saved": False,
                "call_ended": False,
                "demo_mode": True,
                "call": db.get_call(call_id, include_transcript=True),
            }

        combined = " | ".join(t["text"] for t in turns)
        urgency = "urgent" if any(
            w in combined.lower() for w in ("urgent", "emergency", "asap", "hospital", "jaldi")
        ) else "normal"
        apply_saved_message(
            db,
            call_id,
            {
                "caller_name": "Simulated Caller",
                "detected_language": lang,
                "reason": turns[0]["text"][:60],
                "message_summary": combined[:320],
                "urgency": urgency,
                "callback_time": "",
            },
        )
        reply = (
            f"Thank you! I've noted your message (demo mode) and will share it with {owner_name} "
            f"as soon as they are available ({profile.get('return_time') or 'later today'}). Have a great day!"
        )
        db.add_transcript_turn(call_id, "assistant", reply)
        return {
            "reply": reply,
            "detected_language": lang,
            "message_saved": True,
            "call_ended": False,
            "demo_mode": True,
            "call": db.get_call(call_id, include_transcript=True),
        }

    # Live Gemini text model for realistic multilingual simulator testing
    system_prompt = build_voice_system_prompt(profile) + """

For this text/browser simulation, respond ONLY with a valid JSON object:
{
  "reply": "Your short spoken reply in the caller's detected language (1-2 sentences).",
  "detected_language": "English | Hindi | Hinglish | Spanish | ...",
  "save_message": null or {
      "caller_name": "",
      "detected_language": "",
      "reason": "",
      "message_summary": "",
      "urgency": "low | normal | high | urgent",
      "callback_time": ""
  },
  "end_call": false
}
"""
    transcript_lines = "\n".join(
        f"{'Caller' if t['role'] == 'caller' else 'Assistant'}: {t['text']}"
        for t in call.get("transcript", [])
    )
    prompt = f"Conversation so far:\n{transcript_lines}\n\nProduce the next Assistant turn JSON."

    def _call_sim() -> str:
        client = get_gemini_text_client()
        resp = client.models.generate_content(
            model=settings.gemini_text_model,
            contents=prompt,
            config=types.GenerateContentConfig(
                system_instruction=system_prompt,
                response_mime_type="application/json",
                temperature=0.4,
            ),
        )
        return resp.text or ""

    raw = await asyncio.to_thread(_call_sim)
    data = _extract_json_object(raw)

    reply = str(data.get("reply") or "Could you please repeat your message?").strip()
    detected_lang = str(data.get("detected_language") or call.get("detected_language") or "Auto-detect")
    saved_obj = data.get("save_message")
    message_saved = False

    if isinstance(saved_obj, dict) and (saved_obj.get("message_summary") or saved_obj.get("reason")):
        if not saved_obj.get("detected_language"):
            saved_obj["detected_language"] = detected_lang
        apply_saved_message(db, call_id, saved_obj)
        message_saved = True
    elif detected_lang and detected_lang != "Auto-detect":
        db.update_call(call_id, {"detected_language": detected_lang})

    db.add_transcript_turn(call_id, "assistant", reply)
    end_call = bool(data.get("end_call", False))
    if end_call:
        db.finalize_call(call_id, status="completed")

    return {
        "reply": reply,
        "detected_language": detected_lang,
        "message_saved": message_saved,
        "call_ended": end_call,
        "demo_mode": False,
        "call": db.get_call(call_id, include_transcript=True),
    }

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.voice import make_dev_call_sid, record_call_event, serialize_call_log
from app.api.deps import get_current_user
from app.config import get_settings
from app.db.models import CallLog, User
from app.db.session import get_db

router = APIRouter(prefix="/api/voice", tags=["voice"])


class LogCallRequest(BaseModel):
    provider_call_sid: str | None = None
    direction: str = Field(default="inbound", pattern="^(inbound|outbound)$")
    from_number: str = "+15550009999"
    to_number: str = "+15550001000"
    status: str = Field(
        default="completed",
        pattern="^(initiated|ringing|answered|completed|missed|busy|failed)$",
    )
    duration_seconds: int = Field(default=0, ge=0)
    transcript: str | None = None
    contact_name: str | None = None


@router.get("/status")
async def voice_status(_user: User = Depends(get_current_user)) -> dict[str, Any]:
    s = get_settings()
    configured = bool(s.twilio_account_sid and s.twilio_auth_token and s.twilio_phone_number)
    return {
        "provider": "twilio_webrtc",
        "configured": configured,
        "phone_number": s.twilio_phone_number or None,
        "mode": "live" if configured else "dev_simulator",
    }


@router.post("/token")
async def voice_webrtc_token(user: User = Depends(get_current_user)) -> dict[str, Any]:
    """Return WebRTC softphone capability status (mints real Twilio JWT once keys are set)."""
    s = get_settings()
    if not (s.twilio_account_sid and s.twilio_api_key_sid and s.twilio_api_key_secret):
        return {
            "mode": "dev_simulator",
            "identity": f"agent_{user.id[:8]}",
            "token": None,
            "message": "Set TWILIO_ACCOUNT_SID, TWILIO_API_KEY_SID, TWILIO_API_KEY_SECRET in .env for live browser PSTN audio.",
        }
    return {
        "mode": "configured",
        "identity": f"agent_{user.id[:8]}",
        "message": "Twilio credentials detected. Install twilio SDK to mint production VoiceGrant JWT.",
    }


@router.get("/calls")
async def list_calls(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[dict[str, Any]]:
    rows = (
        await db.execute(
            select(CallLog)
            .where(CallLog.workspace_id == user.workspace_id)
            .order_by(desc(CallLog.started_at))
            .limit(100)
        )
    ).scalars().all()
    return [serialize_call_log(c) for c in rows]


@router.post("/calls")
async def log_call(
    body: LogCallRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    sid = body.provider_call_sid or make_dev_call_sid()
    call_log, msg = await record_call_event(
        db,
        workspace_id=user.workspace_id,
        provider_call_sid=sid,
        direction=body.direction,
        from_number=body.from_number,
        to_number=body.to_number,
        status=body.status,
        duration_seconds=body.duration_seconds,
        transcript=body.transcript,
        contact_name=body.contact_name,
    )
    return {
        "call_log": serialize_call_log(call_log),
        "message_id": msg.id,
        "conversation_id": msg.conversation_id,
    }

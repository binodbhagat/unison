from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.config import get_settings
from app.db.models import User
from app.db.session import get_db
from app.schemas.canonical import LoginRequest, TokenResponse
from app.services.security import create_access_token, verify_password

router = APIRouter(prefix="/api/auth", tags=["auth"])


@router.post("/login", response_model=TokenResponse)
async def login(body: LoginRequest, db: AsyncSession = Depends(get_db)) -> TokenResponse:
    user = (
        await db.execute(select(User).where(User.email == body.email.lower().strip()))
    ).scalar_one_or_none()
    if user is None or not user.is_active or not verify_password(body.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password"
        )
    token = create_access_token(
        subject=user.id,
        workspace_id=user.workspace_id,
        role=user.role,
    )
    return TokenResponse(
        access_token=token,
        user={
            "id": user.id,
            "workspace_id": user.workspace_id,
            "email": user.email,
            "full_name": user.full_name,
            "role": user.role,
        },
    )


@router.post("/ws-ticket")
async def mint_ws_ticket(user: User = Depends(get_current_user)) -> dict[str, str]:
    """Mint a short-lived single-purpose WebSocket authentication ticket."""
    settings = get_settings()
    ticket = create_access_token(
        subject=user.id,
        workspace_id=user.workspace_id,
        role=user.role,
        ttl_seconds=settings.ws_ticket_ttl_seconds,
        token_type="ws_ticket",
    )
    return {"ticket": ticket, "expires_in": str(settings.ws_ticket_ttl_seconds)}


@router.get("/me")
async def me(user: User = Depends(get_current_user)) -> dict[str, str]:
    return {
        "id": user.id,
        "workspace_id": user.workspace_id,
        "email": user.email,
        "full_name": user.full_name,
        "role": user.role,
    }

"""The per-user interface language. The Telegram token check is a menu node since 2.05.0
(hmbi/api/menu.py `telegram-test`).

Split out of api/telegram.py (hmbi#8 phase 4), which had grown to hold
every route in the app. The instance credentials are HMC's since 2.0.0 (hmbi#109), edited in
HMC's Settings.
Display keys are HMC pod secrets since 2.04.0 (hmbi/auth.py `display_user`): this page mints none."""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from hmbi.database import db_dependency
from hmbi.auth import get_current_user
from hmbi.models import User

router = APIRouter(prefix="/api", tags=["settings"])


# Settings (i18n + bot language)
@router.get("/settings/language")
async def get_user_language(
    session: AsyncSession = Depends(db_dependency),
    user: User = Depends(get_current_user),
):
    """Get user's UI language."""
    lang = user.language if user.language in ("en", "ru", "de") else "en"
    return {"language": lang, "supported": ["en", "ru", "de"]}


@router.put("/settings/language")
async def set_user_language(
    request: dict,
    session: AsyncSession = Depends(db_dependency),
    user: User = Depends(get_current_user),
):
    """Set user's UI language."""
    lang = request.get("language", "en")
    if lang not in ("en", "ru", "de"):
        raise HTTPException(400, "Unsupported language")

    user.language = lang
    await session.commit()
    return {"language": lang}

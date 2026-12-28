"""Telegram bot routes: the webhook. The admin-only test reminder went in 2.05.0: under managed
only an app keeps no admin route outside its menu (contract 2.0), and the token check covers it.

The bot token has one writer, the Telegram token form in the app's menu under Plugins
(hmbi/api/menu.py), which checks it with Telegram and stores it sealed (hmbi/pluginvalues.py).

Split out of api/telegram.py (hmbi#8 phase 4), which had grown to hold
every route in the app."""

from fastapi import APIRouter, BackgroundTasks
from pydantic import BaseModel
from typing import Optional


router = APIRouter(prefix="/api", tags=["telegram"])


class TelegramWebhook(BaseModel):
    update_id: int
    message: Optional[dict] = None
    edited_message: Optional[dict] = None


@router.post("/telegram/webhook")
async def telegram_webhook(
    update: TelegramWebhook,
    background_tasks: BackgroundTasks,
):
    """Handle Telegram webhook (if using webhook mode)."""
    # For polling mode, this isn't used
    # But keep for future webhook support
    return {"ok": True}

import asyncio
import logging
import os
import shutil
import tempfile
import zipfile
from pathlib import Path

from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

from telethon import TelegramClient, functions, types
from telethon.errors import AuthKeyUnregisteredError, FloodWaitError, SessionPasswordNeededError

# ---------------- CONFIG ----------------
BOT_TOKEN = os.environ.get("BOT_TOKEN", "YOUR_BOT_TOKEN")
API_ID = int(os.environ.get("API_ID", "0"))
API_HASH = os.environ.get("API_HASH", "YOUR_API_HASH")

# Allowed targets (lowercase without @)
ALLOWED_CHANNEL = "eternalsportal"
ALLOWED_BOT = "patrickstarsrobot"

# Agar kisi session me @eternalsportal joined nahi hai to auto-join karna ho to True rakho
AUTO_JOIN_ALLOWED_CHANNEL = True
# ----------------------------------------

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)


def is_allowed_entity(entity) -> bool:
    username = (getattr(entity, "username", None) or "").lower().lstrip("@")
    if isinstance(entity, types.Channel):
        return username == ALLOWED_CHANNEL
    if isinstance(entity, types.User) and getattr(entity, "bot", False):
        return username == ALLOWED_BOT
    return False


async def ensure_allowed_bot_started(client: TelegramClient, bot_username: str) -> bool:
    """
    Resolves the allowed bot and sends /start so it is started in the session.
    """
    try:
        bot_entity = await client.get_entity(bot_username)
        await client.send_message(bot_entity, "/start")
        await asyncio.sleep(0.5)
        return True
    except FloodWaitError as fw:
        await asyncio.sleep(fw.seconds + 1)
        try:
            bot_entity = await client.get_entity(bot_username)
            await client.send_message(bot_entity, "/start")
            await asyncio.sleep(0.5)
            return True
        except Exception as e:
            logger.warning(f"Retry failed for @{bot_username}: {e}")
            return False
    except Exception as e:
        logger.warning(f"Could not start @{bot_username}: {e}")
        return False


async def ensure_allowed_channel_joined(client: TelegramClient, channel_username: str) -> bool:
    """
    Ensures the allowed channel is joined if AUTO_JOIN_ALLOWED_CHANNEL is enabled.
    """
    if not AUTO_JOIN_ALLOWED_CHANNEL:
        return False
    try:
        ch_entity = await client.get_entity(channel_username)
        await client(functions.channels.JoinChannelRequest(ch_entity))
        await asyncio.sleep(0.5)
        return True
    except FloodWaitError as fw:
        await asyncio.sleep(fw.seconds + 1)
        return False
    except Exception as e:
        logger.warning(f"Could not join @{channel_username}: {e}")
        return False


async def process_single_session(session_path: Path) -> dict:
    """
    Logs into a single Telethon .session file, ensures allowed bot/channel,
    cleans other channels/GCs, blocks other bots, and deletes DMs from own side.
    """
    summary = {
        "session": session_path.name,
        "status": "ok",
        "bot_started": False,
        "channel_ensured": False,
        "left_chats": 0,
        "blocked_bots": 0,
        "deleted_dms": 0,
        "error": None,
    }

    client = TelegramClient(str(session_path.with_suffix("")), API_ID, API_HASH)

    try:
        await client.connect()
        if not await client.is_user_authorized():
            summary["status"] = "unauthorized"
            summary["error"] = "Session not authorized / expired"
            return summary

        # 1. Start allowed bot & ensure allowed channel
        summary["bot_started"] = await ensure_allowed_bot_started(client, ALLOWED_BOT)
        summary["channel_ensured"] = await ensure_allowed_channel_joined(client, ALLOWED_CHANNEL)

        # 2. Fetch all dialogs and clean everything except allowed targets
        dialogs = await client.get_dialogs()

        for dialog in dialogs:
            entity = dialog.entity
            if entity is None:
                continue

            # Skip self / Saved Messages
            if isinstance(entity, types.User) and getattr(entity, "is_self", False):
                continue

            # Skip allowed channel or allowed bot
            if is_allowed_entity(entity):
                continue

            try:
                # Channels & Supergroups / MegaGroups
                if isinstance(entity, types.Channel):
                    await client(functions.channels.LeaveChannelRequest(entity))
                    summary["left_chats"] += 1

                # Normal/Legacy Group Chats
                elif isinstance(entity, types.Chat):
                    await client(
                        functions.messages.DeleteChatUserRequest(
                            chat_id=entity.id,
                            user_id="me",
                        )
                    )
                    summary["left_chats"] += 1

                # Users (Bots vs DMs/PMs)
                elif isinstance(entity, types.User):
                    if getattr(entity, "bot", False):
                        await client(functions.contacts.BlockRequest(id=entity))
                        await client(
                            functions.messages.DeleteHistoryRequest(
                                peer=entity,
                                max_id=0,
                                just_clear=False,
                                revoke=False,
                            )
                        )
                        summary["blocked_bots"] += 1
                    else:
                        await client(
                            functions.messages.DeleteHistoryRequest(
                                peer=entity,
                                max_id=0,
                                just_clear=False,
                                revoke=False,
                            )
                        )
                        summary["deleted_dms"] += 1

                await asyncio.sleep(0.4)

            except FloodWaitError as fw:
                await asyncio.sleep(fw.seconds + 1)
            except Exception as e:
                logger.warning(f"[{session_path.name}] Failed on dialog {dialog.name}: {e}")

    except (AuthKeyUnregisteredError, SessionPasswordNeededError) as e:
        summary["status"] = "failed"
        summary["error"] = str(e)
    except Exception as e:
        summary["status"] = "failed"
        summary["error"] = str(e)
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass

    return summary


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None

from telethon import TelegramClient
from telethon.sessions import StringSession
from shared.models.users import UserSession
from core.db import SessionLocal
import os
from core.settings import API_HASH,API_ID

# DB yordamchi funksiya
def get_or_create_session(phone_number: str):
    db = SessionLocal()
    user = db.query(UserSession).filter(UserSession.phone_number == phone_number).first()
    if not user:
        user = UserSession(phone_number=phone_number)
        db.add(user)
        db.commit()
        db.refresh(user)
    db.close()
    return user


def create_client(session_string: str | None):
    return TelegramClient(StringSession(session_string), API_ID, API_HASH)

from core.db import Base
from sqlalchemy import Column, Integer, String, Text

class UserSession(Base):
    __tablename__ = "user_tg_sessions"

    id = Column(Integer, primary_key=True, index=True)
    phone_number = Column(String(50), unique=True, index=True)
    session_string = Column(Text, nullable=True)  




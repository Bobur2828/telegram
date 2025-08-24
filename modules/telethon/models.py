from core.db import Base
from sqlalchemy import Column, Integer, String, Boolean, DateTime, Text
from sqlalchemy.sql import func



class Users(Base):
    __tablename__ = "user_sessions"
    
    id = Column(Integer, primary_key=True, index=True)
    phone_number = Column(String(20), unique=True, index=True, nullable=False)
    session_string = Column(Text, nullable=True)
    phone_code_hash = Column(String(255), nullable=True)  # Yangi maydon
    is_authenticated = Column(Boolean, default=False)  # Yangi maydon
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())
    
    def __repr__(self):
        return f"<UserSession(phone_number={self.phone_number}, authenticated={self.is_authenticated})>"

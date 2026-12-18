# app/core/schemas.py
from dataclasses import dataclass, field, asdict
from typing import List, Optional
from app.utils.text_utils import clean_redirect_links

@dataclass
class ChatAuthor:
    id: str
    name: str
    avatar_url: Optional[str] = None
    is_mod: bool = False
    is_sub: bool = False
    is_owner: bool = False
    badges: List[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)

@dataclass
class ChatMessage:
    id: str                  # Уникальный ID сообщения с платформы
    platform: str            # "twitch", "youtube", "kick", etc.
    author: ChatAuthor
    text: str
    timestamp: int           # UNIX-время в миллисекундах
    is_history: bool = False # Флаг старого исторического сообщения при старте
    is_event: bool = False
    event_type: Optional[str] = None

    def __post_init__(self):
        if self.text:
            self.text = clean_redirect_links(self.text)

    def to_dict(self) -> dict:
        result = {
            "id": self.id,
            "platform": self.platform,
            "author": self.author.to_dict(),
            "text": self.text,
            "timestamp": self.timestamp,
            "is_history": self.is_history
        }
        if self.is_event:
            result["is_event"] = True
            result["event_type"] = self.event_type
        return result

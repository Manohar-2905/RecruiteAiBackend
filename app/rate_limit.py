import hashlib
import hmac
import time

from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert

from app.config import settings
from app.database import engine
from app.errors import AppError
from app.models import RateBucket


def consume(identity: str, limit: int, seconds: int = 60):
    key = hmac.new(settings().secret_key.encode(), identity.encode(), hashlib.sha256).hexdigest()
    window = int(time.time()) // seconds
    statement = insert(RateBucket).values(key=key, window=window, count=1)
    statement = statement.on_conflict_do_update(
        index_elements=[RateBucket.key, RateBucket.window], set_={"count": RateBucket.count + 1}
    ).returning(RateBucket.count)
    # Independent commit: failed login/request transactions must not erase their counters.
    with engine().begin() as connection:
        count = connection.scalar(statement)
        connection.execute(delete(RateBucket).where(RateBucket.key == key, RateBucket.window < window - 2))
    if count > limit:
        raise AppError(429, "rate_limited", "Too many requests. Please try again shortly.")

"""从受信的项目容器终端签发一次性管理员登录码。"""
import secrets

from .database import connect
from .index import digest

COOKIE = "esg_session"


def issue():
    code = secrets.token_urlsafe(32)
    with connect() as db, db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(284503)")
        db.execute("DELETE FROM rag.admin_tokens WHERE kind='code' OR expires_at <= now()")
        db.execute("INSERT INTO rag.admin_tokens VALUES (%s,'code',now()+interval '10 minutes')",
                   (digest(code),))
    return code


def grant(db):
    """签发 8 小时管理员会话令牌；仅在调用方已开启的事务内执行。"""
    token = secrets.token_urlsafe(32)
    db.execute("INSERT INTO rag.admin_tokens VALUES (%s,'session',now()+interval '8 hours')",
               (digest(token),))
    return token


def exchange(db, code):
    with db.transaction():
        if not db.execute("""DELETE FROM rag.admin_tokens WHERE kind='code' AND digest=%s
                             AND expires_at>now() RETURNING 1""", (digest(code),)).fetchone():
            return None
        return grant(db)


def valid(db, token):
    return bool(token and len(token) == 43 and db.execute("""
        SELECT 1 FROM rag.admin_tokens WHERE kind='session' AND digest=%s AND expires_at>now()""",
        (digest(token),)).fetchone())


if __name__ == "__main__":
    print(issue())

"""Compose 运行时使用各自的凭据目录。仅迁移任务可初始化角色和扩展。"""
import hashlib
import os
from pathlib import Path

import psycopg
from psycopg import sql

from .corpus import ROOT


INDEX = os.getenv("ESG_INDEX", "baseline")
SCHEMAS = {"baseline": "rag", "mineru": "mineru", "family": "family", "annual": "annual"}


def connect(*, bootstrap=None, index=INDEX):
    role = bootstrap or os.environ.get("ESG_DB_ROLE", "app")
    path = Path("/keys", role) if bootstrap else Path("/run/db")
    user = "postgres" if role == "postgres" else f"esg_{role}"
    try:
        return psycopg.connect(host="db", dbname="esg", user=user,
                               password=(path / "password").read_text().strip(),
                               connect_timeout=5, autocommit=True, prepare_threshold=None,
                               options=f"-c search_path={SCHEMAS[index]},public -c statement_timeout=120000")
    except (OSError, psycopg.OperationalError):
        raise RuntimeError("无法连接 PostgreSQL，请检查项目容器与凭据挂载") from None


def migrate():
    # 仅引导阶段需要数据库所有者。版本化 SQL 均以无超级用户权限的迁移角色执行。
    with connect(bootstrap="postgres") as db, db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(284501)")
        db.execute("SET LOCAL log_min_error_statement = 'panic'")
        db.execute("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public")
        db.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
        db.execute("REVOKE ALL ON DATABASE esg FROM PUBLIC")
        for role in ("migrator", "app", "loader"):
            name = "esg_" + role
            if not db.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (name,)).fetchone():
                password = Path("/keys", role, "password").read_text().strip()
                db.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                    sql.Identifier(name), sql.Literal(password)))
            db.execute(sql.SQL("GRANT CONNECT ON DATABASE esg TO {}").format(sql.Identifier(name)))
        db.execute("CREATE SCHEMA IF NOT EXISTS rag AUTHORIZATION esg_migrator")
        db.execute("CREATE SCHEMA IF NOT EXISTS mineru AUTHORIZATION esg_migrator")
        db.execute("CREATE SCHEMA IF NOT EXISTS family AUTHORIZATION esg_migrator")

    with connect(bootstrap="migrator") as db, db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(284501)")
        db.execute("""CREATE TABLE IF NOT EXISTS migrations (
                   name text primary key, digest text not null, applied_at timestamptz default now())""")
        for path in sorted((ROOT / "migrations").glob("*.sql")):
            content = path.read_text(encoding="utf-8")
            digest = hashlib.sha256(content.encode()).hexdigest()
            old = db.execute("SELECT digest FROM migrations WHERE name=%s", (path.name,)).fetchone()
            if old:
                if old[0] != digest:
                    raise ValueError(f"历史迁移校验失败 {path.name}")
                continue
            db.execute(content)
            db.execute("INSERT INTO migrations (name,digest) VALUES (%s,%s)", (path.name, digest))
            print("已应用", path.name)
        print("数据库就绪，pgvector", db.execute("SELECT extversion FROM pg_extension WHERE extname='vector'").fetchone()[0])


if __name__ == "__main__":
    migrate()

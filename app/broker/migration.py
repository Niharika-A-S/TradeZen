"""Database migration helper to ensure all P&L and Replay Session columns exist."""
import logging
from sqlalchemy import text
from app.database import engine, Base
import app.models # Ensures all models are registered

logger = logging.getLogger(__name__)

def run_migrations():
    """Applies necessary schema additions for mode, session_date, and replay_sessions."""
    with engine.connect() as conn:
        conn.execute(text("ALTER TABLE paper_orders ADD COLUMN IF NOT EXISTS mode VARCHAR(10) DEFAULT 'REPLAY';"))
        conn.execute(text("ALTER TABLE paper_orders ADD COLUMN IF NOT EXISTS session_date DATE;"))
        conn.execute(text("ALTER TABLE paper_trades ADD COLUMN IF NOT EXISTS mode VARCHAR(10) DEFAULT 'REPLAY';"))
        conn.execute(text("ALTER TABLE paper_trades ADD COLUMN IF NOT EXISTS session_date DATE;"))

        # Additive columns for options support (defaults keep equity rows valid)
        for tbl in ("paper_orders", "paper_trades", "paper_positions"):
            conn.execute(text(f"ALTER TABLE {tbl} ALTER COLUMN symbol TYPE VARCHAR(80);"))
            conn.execute(text(f"ALTER TABLE {tbl} ADD COLUMN IF NOT EXISTS instrument_key VARCHAR(64);"))
            conn.execute(text(f"ALTER TABLE {tbl} ADD COLUMN IF NOT EXISTS instrument_type VARCHAR(10) NOT NULL DEFAULT 'EQ';"))
            conn.execute(text(f"ALTER TABLE {tbl} ADD COLUMN IF NOT EXISTS underlying VARCHAR(30);"))
            conn.execute(text(f"ALTER TABLE {tbl} ADD COLUMN IF NOT EXISTS strike DOUBLE PRECISION;"))
            conn.execute(text(f"ALTER TABLE {tbl} ADD COLUMN IF NOT EXISTS expiry DATE;"))
            conn.execute(text(f"ALTER TABLE {tbl} ADD COLUMN IF NOT EXISTS lot_size INTEGER NOT NULL DEFAULT 1;"))
            conn.execute(text(f"ALTER TABLE {tbl} ADD COLUMN IF NOT EXISTS display_name VARCHAR(80);"))
        conn.execute(text("ALTER TABLE paper_trades ADD COLUMN IF NOT EXISTS is_settlement BOOLEAN NOT NULL DEFAULT FALSE;"))

        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_paper_orders_ikey ON paper_orders(instrument_key);"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_paper_trades_ikey ON paper_trades(instrument_key);"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_paper_positions_ikey ON paper_positions(instrument_key);"))
        conn.execute(text(
            "CREATE UNIQUE INDEX IF NOT EXISTS ix_user_instrument_key_product "
            "ON paper_positions(user_id, instrument_key, product_type);"
        ))

        for tbl in ("paper_orders", "paper_trades", "paper_positions"):
            conn.execute(text(
                f"UPDATE {tbl} SET instrument_key = 'EQ|' || symbol, "
                f"underlying = COALESCE(underlying, symbol), "
                f"display_name = COALESCE(display_name, symbol) "
                f"WHERE instrument_key IS NULL;"
            ))
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS paper_replay_sessions (
                id SERIAL PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE UNIQUE,
                mode VARCHAR(10) NOT NULL DEFAULT 'REPLAY',
                replay_date DATE NOT NULL DEFAULT '2022-03-10',
                "current_time" TIMESTAMP WITH TIME ZONE,
                speed INTEGER NOT NULL DEFAULT 1,
                updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW()
            );
        """))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_paper_orders_session_date ON paper_orders(session_date);"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_paper_trades_session_date ON paper_trades(session_date);"))
        conn.execute(text("""
            UPDATE paper_orders 
            SET session_date = (created_at AT TIME ZONE 'Asia/Kolkata')::date,
                mode = CASE WHEN (created_at AT TIME ZONE 'Asia/Kolkata')::date = '2022-03-10' THEN 'REPLAY' ELSE 'LIVE' END
            WHERE session_date IS NULL;
        """))
        conn.execute(text("""
            UPDATE paper_trades 
            SET session_date = (executed_at AT TIME ZONE 'Asia/Kolkata')::date,
                mode = CASE WHEN (executed_at AT TIME ZONE 'Asia/Kolkata')::date = '2022-03-10' THEN 'REPLAY' ELSE 'LIVE' END
            WHERE session_date IS NULL;
        """))
        conn.commit()
    logger.info("Database schema migration completed successfully.")

if __name__ == "__main__":
    run_migrations()
    print("Migration executed successfully!")

import os, sqlite3, config
SCHEMA = """
CREATE TABLE IF NOT EXISTS feedback(
  id INTEGER PRIMARY KEY, source TEXT, ext_id TEXT, created_at TEXT, text TEXT,
  segment TEXT DEFAULT 'unknown', arr REAL DEFAULT 0, theme_key TEXT, account_key TEXT,
  UNIQUE(source, ext_id));
CREATE TABLE IF NOT EXISTS themes(theme_key TEXT PRIMARY KEY, title TEXT, root_cause TEXT);
CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY, kind TEXT, created_at TEXT, payload TEXT);
"""
def conn():
    os.makedirs(os.path.dirname(config.DB_PATH) or ".", exist_ok=True)
    c = sqlite3.connect(config.DB_PATH)
    c.row_factory = sqlite3.Row
    c.executescript(SCHEMA)
    cols = {r["name"] for r in c.execute("PRAGMA table_info(feedback)")}
    if "account_key" not in cols:
        c.execute("ALTER TABLE feedback ADD COLUMN account_key TEXT")
    c.commit()
    return c

import os, sqlite3, config
SCHEMA = """
CREATE TABLE IF NOT EXISTS feedback(
  id INTEGER PRIMARY KEY, source TEXT, ext_id TEXT, created_at TEXT, text TEXT,
  segment TEXT DEFAULT 'unknown', arr REAL DEFAULT 0, theme_key TEXT,
  UNIQUE(source, ext_id));
CREATE TABLE IF NOT EXISTS themes(theme_key TEXT PRIMARY KEY, title TEXT, root_cause TEXT);
CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY, kind TEXT, created_at TEXT, payload TEXT);
"""
def conn():
    os.makedirs(os.path.dirname(config.DB_PATH) or ".", exist_ok=True)
    c = sqlite3.connect(config.DB_PATH)
    c.row_factory = sqlite3.Row
    c.executescript(SCHEMA)
    return c

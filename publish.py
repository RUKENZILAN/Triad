"""ÇIKIŞ ADIMI — LLM YOK. Onaylı/incelenmiş PRD'yi Notion ve/veya Linear'a yazar.
Idempotent: aynı spec dosyası aynı hedefe ikinci kez gönderilmez (--force ile geçilir)."""
import os, re, requests, db

def _init(c):
    c.execute("CREATE TABLE IF NOT EXISTS published(spec_path TEXT, target TEXT, url TEXT, PRIMARY KEY(spec_path,target))")

def _chunks(s, n=1900):   # Notion rich_text sınırı 2000 karakter
    return [s[i:i + n] for i in range(0, len(s), n)] or [""]

def md_to_blocks(md):
    blocks, rt = [], lambda t: [{"type": "text", "text": {"content": x}} for x in _chunks(t)]
    for line in md.splitlines():
        s = line.strip().replace("**", "")
        if not s or s == "---": continue
        if s.startswith("# "):    blocks.append({"type": "heading_1", "heading_1": {"rich_text": rt(s[2:])}})
        elif s.startswith("## "): blocks.append({"type": "heading_2", "heading_2": {"rich_text": rt(s[3:])}})
        elif s.startswith("> "):  blocks.append({"type": "callout", "callout": {"rich_text": rt(s[2:])}})
        elif s.startswith("- "):  blocks.append({"type": "bulleted_list_item", "bulleted_list_item": {"rich_text": rt(s[2:])}})
        else:                     blocks.append({"type": "paragraph", "paragraph": {"rich_text": rt(s)}})
    return blocks

def to_notion(title, md):
    h = {"Authorization": f"Bearer {os.environ['NOTION_TOKEN']}", "Notion-Version": "2022-06-28", "Content-Type": "application/json"}
    db_id = os.getenv("NOTION_DATABASE_ID")
    parent = {"database_id": db_id} if db_id else {"page_id": os.environ["NOTION_PARENT_PAGE_ID"]}
    prop = os.getenv("NOTION_TITLE_PROP", "Name") if db_id else "title"
    blocks = md_to_blocks(md)
    r = requests.post("https://api.notion.com/v1/pages", headers=h, timeout=30, json={
        "parent": parent, "properties": {prop: {"title": [{"text": {"content": title}}]}}, "children": blocks[:100]})
    if not r.ok: raise RuntimeError(f"Notion {r.status_code}: {r.text[:300]}")
    page = r.json()
    for i in range(100, len(blocks), 100):     # API tek istekte en fazla 100 blok kabul eder
        a = requests.patch(f"https://api.notion.com/v1/blocks/{page['id']}/children", headers=h, timeout=30, json={"children": blocks[i:i + 100]})
        if not a.ok: raise RuntimeError(f"Notion append {a.status_code}: {a.text[:300]}")
    return page.get("url", page["id"])

def to_linear(title, md):
    inp = {"teamId": os.environ["LINEAR_TEAM_ID"], "title": title, "description": md}
    if os.getenv("LINEAR_PROJECT_ID"): inp["projectId"] = os.environ["LINEAR_PROJECT_ID"]
    q = "mutation($input: IssueCreateInput!){ issueCreate(input:$input){ success issue{ id url } } }"
    r = requests.post("https://api.linear.app/graphql", timeout=30,
                      headers={"Authorization": os.environ["LINEAR_API_KEY"], "Content-Type": "application/json"},
                      json={"query": q, "variables": {"input": inp}})
    d = r.json() if r.content else {}
    if not r.ok or d.get("errors") or not d["data"]["issueCreate"]["success"]:
        raise RuntimeError(f"Linear {r.status_code}: {str(d)[:300]}")
    return d["data"]["issueCreate"]["issue"]["url"]

TARGETS = {"notion": to_notion, "linear": to_linear}

def run(spec_path, md, passed, targets, force=False):
    c = db.conn(); _init(c)
    m = re.search(r"^# PRD: (.+)$", md, re.M)
    title = (m.group(1) if m else os.path.basename(spec_path))
    if not passed: title = "[İNCELEME GEREKLİ] " + title   # kapıyı geçemeyen PRD sessizce "hazır" görünmez
    for t in targets:
        if not force and c.execute("SELECT 1 FROM published WHERE spec_path=? AND target=?", (spec_path, t)).fetchone():
            print(f"[publish] {t}: zaten yayınlandı, atlandı (--force ile tekrarla)"); continue
        try:
            url = TARGETS[t](title, md)
            c.execute("INSERT OR REPLACE INTO published VALUES(?,?,?)", (spec_path, t, url)); c.commit()
            print(f"[publish] {t}: {url}")
        except KeyError as e:
            print(f"[publish] {t}: atlandı, eksik ortam değişkeni {e}")
        except Exception as e:
            print(f"[publish] {t}: HATA {e}")        # bir hedef diğerini durdurmaz; PRD dosyası zaten diskte

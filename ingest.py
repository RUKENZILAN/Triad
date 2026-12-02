"""KATMAN 0 — LLM YOK. Çek, temizle, PII maskele, dedupe, DB'ye yaz."""
import os, re, csv, json, glob, html, datetime as dt
import config, db

def clean(t: str) -> str:
    t = html.unescape(re.sub(r"<[^>]+>", " ", t or ""))
    t = re.sub(r"[\w.+-]+@[\w-]+\.[\w.]+", "[EMAIL]", t)
    t = re.sub(r"\+?\d[\d\s().-]{8,}\d", "[PHONE]", t)
    return re.sub(r"\s+", " ", t).strip()

def _accounts():
    p = "data/accounts.csv"   # domain,segment,arr
    if not os.path.exists(p): return {}
    return {r["domain"].lower(): r for r in csv.DictReader(open(p, encoding="utf-8"))}

def enrich(email: str | None):
    if not email or "@" not in email: return "unknown", 0.0, None
    domain = email.split("@")[1].lower()
    a = _accounts().get(domain)
    return (a["segment"], float(a["arr"]), domain) if a else ("unknown", 0.0, domain)

# ---- Konnektörler (her biri: list[dict] döner) ----
def zendesk(since_epoch: int):
    import requests
    base, auth = os.environ["ZENDESK_URL"], (os.environ["ZENDESK_EMAIL"] + "/token", os.environ["ZENDESK_TOKEN"])
    r = requests.get(f"{base}/api/v2/incremental/tickets.json",
                     params={"start_time": since_epoch, "include": "users"}, auth=auth, timeout=30)
    r.raise_for_status(); d = r.json()
    users = {u["id"]: u.get("email") for u in d.get("users", [])}
    for t in d["tickets"]:
        seg, arr, account = enrich(users.get(t.get("requester_id")))
        yield dict(source="zendesk", ext_id=str(t["id"]), created_at=t["created_at"],
                   text=f'{t.get("subject","")}. {t.get("description","")}', segment=seg, arr=arr, account_key=account)

def intercom(since_epoch: int):
    import requests
    h = {"Authorization": f"Bearer {os.environ['INTERCOM_TOKEN']}", "Accept": "application/json"}
    r = requests.get("https://api.intercom.io/conversations", headers=h, timeout=30); r.raise_for_status()
    for c in r.json().get("conversations", []):
        if c["created_at"] < since_epoch: continue
        src = c.get("source", {})
        seg, arr, account = enrich((src.get("author") or {}).get("email"))
        yield dict(source="intercom", ext_id=str(c["id"]),
                   created_at=dt.datetime.utcfromtimestamp(c["created_at"]).isoformat() + "Z",
                   text=f'{src.get("subject","")}. {src.get("body","")}', segment=seg, arr=arr, account_key=account)

def appstore(since_epoch: int):
    import requests
    app, cc = os.environ["APPSTORE_APP_ID"], os.getenv("APPSTORE_COUNTRY", "us")
    url = f"https://itunes.apple.com/{cc}/rss/customerreviews/id={app}/sortby=mostrecent/json"
    for e in requests.get(url, timeout=30).json().get("feed", {}).get("entry", [])[1:]:
        yield dict(source="appstore", ext_id=e["id"]["label"], created_at=e["updated"]["label"],
                   text=f'{e["title"]["label"]}. {e["content"]["label"]}', segment="consumer", arr=0.0, account_key=None)

def notes(_):
    """data/notes/*.md — başlık satırı: '# 2026-11-28 | email@firma.com'"""
    for f in glob.glob("data/notes/*.md"):
        raw = open(f, encoding="utf-8").read()
        head, _, body = raw.partition("\n")
        date, _, email = [x.strip() for x in head.lstrip("# ").partition("|")]
        seg, arr, account = enrich(email)
        yield dict(source="notes", ext_id=os.path.basename(f), created_at=date + "T00:00:00Z",
                   text=body, segment=seg, arr=arr, account_key=account)

def sample(_):
    for l in open("data/sample_feedback.jsonl", encoding="utf-8"):
        yield json.loads(l)

CONNECTORS = {"zendesk": zendesk, "intercom": intercom, "appstore": appstore, "notes": notes}

def run(sources=None, days=1):
    since = int((dt.datetime.utcnow() - dt.timedelta(days=days)).timestamp())
    c, added = db.conn(), 0
    for name in (sources or CONNECTORS):
        try:
            for r in CONNECTORS.get(name, sample)(since):
                txt = clean(r["text"])
                if len(txt) < 15: continue
                cur = c.execute("INSERT OR IGNORE INTO feedback(source,ext_id,created_at,text,segment,arr,account_key) VALUES(?,?,?,?,?,?,?)",
                                (r["source"], r["ext_id"], r["created_at"], txt, r["segment"], r["arr"], r.get("account_key")))
                added += cur.rowcount
        except KeyError as e:
            print(f"[ingest] {name}: atlandı, eksik ortam değişkeni {e}")
        except Exception as e:
            print(f"[ingest] {name}: HATA {e}")   # bir kaynak diğerlerini durdurmaz
    c.commit(); print(f"[ingest] {added} yeni kayıt")

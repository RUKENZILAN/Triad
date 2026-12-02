"""KATMAN 0 — LLM YOK. Çek, temizle, PII maskele, dedupe, DB'ye yaz."""
import os, re, csv, json, glob, html, math, datetime as dt
import config, db

ACCOUNT_FIELDS = ["account_id", "segment", "arr", "identifier_type", "source", "identifier"]
ACCOUNT_TYPES = {"canonical_id", "external_id", "email_domain"}

def clean(t: str) -> str:
    t = html.unescape(re.sub(r"<[^>]+>", " ", t or ""))
    t = re.sub(r"[\w.+-]+@[\w-]+\.[\w.]+", "[EMAIL]", t)
    t = re.sub(r"\+?\d[\d\s().-]{8,}\d", "[PHONE]", t)
    return re.sub(r"\s+", " ", t).strip()

def _accounts():
    path = "data/accounts.csv"
    empty = {"accounts": {}, "external_ids": {}, "email_domains": {}}
    if not os.path.exists(path):
        return empty

    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        fields = reader.fieldnames or []
        if set(fields) == {"domain", "segment", "arr"}:
            raise ValueError(
                f"{path} uses the legacy domain,segment,arr schema. Update its header and "
                "mappings to account_id,segment,arr,identifier_type,source,identifier; "
                "legacy data is never converted automatically."
            )
        if fields != ACCOUNT_FIELDS:
            raise ValueError(
                f"{path} must have exactly this header: {','.join(ACCOUNT_FIELDS)}."
            )

        accounts = {}
        external_ids, email_domains = {}, {}
        canonical_rows = set()
        for line, row in enumerate(reader, 2):
            if None in row:
                raise ValueError(f"{path}:{line} has more values than the header.")
            values = {key: (row.get(key) or "").strip() for key in ACCOUNT_FIELDS}
            if any(not value for value in values.values()):
                raise ValueError(f"{path}:{line} has a missing required field.")

            account_id = values["account_id"]
            segment = values["segment"]
            if segment not in config.SEGMENT_WEIGHTS:
                valid_segments = ", ".join(sorted(config.SEGMENT_WEIGHTS))
                raise ValueError(
                    f"{path}:{line} has invalid segment {segment!r}; use one of: {valid_segments}."
                )
            try:
                arr = float(values["arr"])
            except ValueError as e:
                raise ValueError(f"{path}:{line} ARR must be a non-negative number.") from e
            if not math.isfinite(arr) or arr < 0:
                raise ValueError(f"{path}:{line} ARR must be a non-negative finite number.")

            identifier_type = values["identifier_type"]
            source = values["source"].lower()
            identifier = values["identifier"]
            if identifier_type not in ACCOUNT_TYPES:
                raise ValueError(
                    f"{path}:{line} has invalid identifier_type {identifier_type!r}; "
                    f"use one of: {', '.join(sorted(ACCOUNT_TYPES))}."
                )

            account = (segment, arr)
            if account_id in accounts and accounts[account_id] != account:
                raise ValueError(
                    f"{path}:{line} has segment or ARR values that conflict with account {account_id!r}."
                )
            accounts[account_id] = account

            if identifier_type == "canonical_id":
                if source != "*" or identifier != account_id:
                    raise ValueError(
                        f"{path}:{line} canonical_id rows must use source '*' and identifier equal to account_id."
                    )
                if account_id in canonical_rows:
                    raise ValueError(f"{path}:{line} duplicates the canonical record for {account_id!r}.")
                canonical_rows.add(account_id)
                continue

            if identifier_type == "external_id":
                if source == "*":
                    raise ValueError(
                        f"{path}:{line} external_id rows require a specific source such as zendesk or intercom."
                    )
                mapping_key = (source, identifier)
                mapping = external_ids
            else:
                if source != "*":
                    raise ValueError(f"{path}:{line} email_domain rows must use source '*'.")
                domain = identifier.lower().rstrip(".")
                if "@" in domain or not domain:
                    raise ValueError(f"{path}:{line} email_domain identifier must be a domain, not an email address.")
                mapping_key = domain
                mapping = email_domains

            if mapping_key in mapping:
                old_account = mapping[mapping_key]
                if old_account == account_id:
                    raise ValueError(f"{path}:{line} duplicates an identifier mapping for account {account_id!r}.")
                raise ValueError(
                    f"{path}:{line} conflicts with an existing {identifier_type} mapping to account {old_account!r}."
                )
            mapping[mapping_key] = account_id

        missing_canonical = set(accounts) - canonical_rows
        if missing_canonical:
            missing = ", ".join(sorted(missing_canonical))
            raise ValueError(f"{path} requires exactly one canonical_id record for every account; missing: {missing}.")

    return {
        "accounts": {key: {"segment": value[0], "arr": value[1]} for key, value in accounts.items()},
        "external_ids": external_ids,
        "email_domains": email_domains,
    }

def enrich(email: str | None = None, source: str | None = None,
           external_id: str | None = None, account_id: str | None = None,
           registry: dict | None = None):
    if registry is None:
        registry = _accounts()
    canonical = str(account_id).strip() if account_id is not None else ""
    source_key = str(source).strip().lower() if source is not None else ""
    external_key = str(external_id).strip() if external_id is not None else ""
    resolved = canonical if canonical in registry["accounts"] else None
    if resolved is None and source_key and external_key:
        resolved = registry["external_ids"].get((source_key, external_key))
    if resolved is None and email and "@" in email:
        domain = email.rsplit("@", 1)[1].strip().lower().rstrip(".")
        resolved = registry["email_domains"].get(domain)
    if resolved is None:
        return "unknown", 0.0, None
    account = registry["accounts"][resolved]
    return account["segment"], account["arr"], resolved

# ---- Konnektörler (her biri: list[dict] döner) ----
def zendesk(since_epoch: int, registry: dict | None = None):
    import requests
    base, auth = os.environ["ZENDESK_URL"], (os.environ["ZENDESK_EMAIL"] + "/token", os.environ["ZENDESK_TOKEN"])
    r = requests.get(f"{base}/api/v2/incremental/tickets.json",
                     params={"start_time": since_epoch, "include": "users"}, auth=auth, timeout=30)
    r.raise_for_status(); d = r.json()
    users = {u["id"]: u for u in d.get("users", [])}
    for t in d["tickets"]:
        requester = users.get(t.get("requester_id")) or {}
        external_id = requester.get("organization_id")
        seg, arr, account = enrich(requester.get("email"), source="zendesk",
                                   external_id=external_id, registry=registry)
        yield dict(source="zendesk", ext_id=str(t["id"]), created_at=t["created_at"],
                   text=f'{t.get("subject","")}. {t.get("description","")}', segment=seg, arr=arr, account_key=account)

def intercom(since_epoch: int, registry: dict | None = None):
    import requests
    h = {"Authorization": f"Bearer {os.environ['INTERCOM_TOKEN']}", "Accept": "application/json"}
    r = requests.get("https://api.intercom.io/conversations", headers=h, timeout=30); r.raise_for_status()
    for c in r.json().get("conversations", []):
        if c["created_at"] < since_epoch: continue
        src = c.get("source", {})
        author = src.get("author") or {}
        company = c.get("company")
        company_id = c.get("company_id")
        if company_id is None and isinstance(company, dict):
            company_id = company.get("id")
        seg, arr, account = enrich(author.get("email"), source="intercom",
                                   external_id=company_id, registry=registry)
        yield dict(source="intercom", ext_id=str(c["id"]),
                   created_at=dt.datetime.utcfromtimestamp(c["created_at"]).isoformat() + "Z",
                   text=f'{src.get("subject","")}. {src.get("body","")}', segment=seg, arr=arr, account_key=account)

def appstore(since_epoch: int, registry: dict | None = None):
    import requests
    app, cc = os.environ["APPSTORE_APP_ID"], os.getenv("APPSTORE_COUNTRY", "us")
    url = f"https://itunes.apple.com/{cc}/rss/customerreviews/id={app}/sortby=mostrecent/json"
    for e in requests.get(url, timeout=30).json().get("feed", {}).get("entry", [])[1:]:
        yield dict(source="appstore", ext_id=e["id"]["label"], created_at=e["updated"]["label"],
                   text=f'{e["title"]["label"]}. {e["content"]["label"]}', segment="consumer", arr=0.0, account_key=None)

def notes(_, registry: dict | None = None):
    """data/notes/*.md — başlık satırı: '# 2026-11-28 | email@firma.com'"""
    for f in glob.glob("data/notes/*.md"):
        raw = open(f, encoding="utf-8").read()
        head, _, body = raw.partition("\n")
        date, _, email = [x.strip() for x in head.lstrip("# ").partition("|")]
        seg, arr, account = enrich(email, registry=registry)
        yield dict(source="notes", ext_id=os.path.basename(f), created_at=date + "T00:00:00Z",
                   text=body, segment=seg, arr=arr, account_key=account)

def sample(_, registry: dict | None = None):
    with open("data/sample_feedback.jsonl", encoding="utf-8") as f:
        for l in f:
            record = json.loads(l)
            seg, arr, account = enrich(
                record.get("email"),
                source=record.get("source"),
                external_id=record.get("external_id"),
                account_id=record.get("account_id"),
                registry=registry,
            )
            record.update(segment=seg, arr=arr, account_key=account)
            yield record

CONNECTORS = {"zendesk": zendesk, "intercom": intercom, "appstore": appstore, "notes": notes}

def run(sources=None, days=1):
    registry = _accounts()
    since = int((dt.datetime.utcnow() - dt.timedelta(days=days)).timestamp())
    c, added = db.conn(), 0
    for name in (sources or CONNECTORS):
        try:
            for r in CONNECTORS.get(name, sample)(since, registry=registry):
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

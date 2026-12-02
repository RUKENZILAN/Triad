[1mdiff --git a/README.md b/README.md[m
[1mindex 96f9df7..2958078 100644[m
[1m--- a/README.md[m
[1m+++ b/README.md[m
[36m@@ -8,7 +8,7 @@[m
     pip install -r requirements.txt[m
     export ANTHROPIC_API_KEY=...        # MODEL=claude-sonnet-5-5 (varsayılan)[m
     export ZENDESK_URL ZENDESK_EMAIL ZENDESK_TOKEN INTERCOM_TOKEN APPSTORE_APP_ID[m
[31m-    # opsiyonel: data/accounts.csv  (domain,segment,arr) → gelir etkisi için ŞART[m
[32m+[m[32m    # opsiyonel: data/accounts.csv  → account registry; schema below[m
     # opsiyonel: data/notes/*.md    (ilk satır: "# 2026-11-28 | kisi@firma.com")[m
 [m
 ## Çalıştırma[m
[36m@@ -55,10 +55,39 @@[m
 [m
 ## Ayar noktaları: config.py (segment ağırlıkları, pencere, batch, revizyon limiti)[m
 [m
[32m+[m[32m## Account registry[m
[32m+[m
[32m+[m[32m`data/accounts.csv` uses this exact header:[m
[32m+[m
[32m+[m[32m```csv[m
[32m+[m[32maccount_id,segment,arr,identifier_type,source,identifier[m
[32m+[m[32macme,enterprise,48000,canonical_id,*,acme[m
[32m+[m[32macme,enterprise,48000,external_id,zendesk,org-42[m
[32m+[m[32macme,enterprise,48000,email_domain,*,acme.example[m
[32m+[m[32m```[m
[32m+[m
[32m+[m[32mEach account needs exactly one `canonical_id` row; repeat its segment and ARR on[m
[32m+[m[32mevery alias row. `external_id` rows are source-qualified (`zendesk`,[m
[32m+[m[32m`intercom`, etc.), while approved `email_domain` rows use `*`. Supported[m
[32m+[m[32midentifier types are `canonical_id`, `external_id`, and `email_domain`.[m
[32m+[m[32mMappings must be unique and consistent, segments must be configured in[m
[32m+[m[32m`config.py`, and ARR must be a non-negative finite number. Unknown or[m
[32m+[m[32munapproved identities are stored with no account key; email domains are never[m
[32m+[m[32mused as implicit account IDs. Free-mail domains are only grouped if explicitly[m
[32m+[m[32mlisted.[m
[32m+[m
[32m+[m[32mResolution order is explicit canonical ID, source-qualified external ID, then[m
[32m+[m[32man approved email-domain alias. Zendesk and Intercom external IDs are never[m
[32m+[m[32mcombined across sources. The legacy `domain,segment,arr` CSV schema is rejected[m
[32m+[m[32mwith an actionable error and is never converted automatically. This change[m
[32m+[m[32mdoes not alter the database schema or historical rows: legacy domain-based[m
[32m+[m[32mkeys and new canonical IDs may temporarily be counted separately. Any future[m
[32m+[m[32mbackfill requires a separate migration procedure.[m
[32m+[m
 ## V2 changes[m
 - Prioritization separates feedback volume from account exposure. When `account_key` exists, ARR is counted once per account per theme, using the highest observed ARR for that account/theme.[m
 - When no stable account identifier exists, the scorer uses a maximum observed exposure proxy instead of summing repeated tickets. This avoids multiplying ARR by ticket count but may undercount multiple distinct unidentified customers.[m
[31m-- Account identity is currently derived from the customer's email domain. This is a practical MVP key, not a guaranteed unique customer identifier; shared domains and personal email addresses need a stronger CRM/account ID mapping.[m
[32m+[m[32m- New ingested rows use the canonical `account_id` from the account registry as their `account_key`; existing domain-based keys remain unchanged.[m
 - The reviewer now applies deterministic checks for required sections, Given/When/Then acceptance criteria, measurable/testable outcomes, and success metric baselines/targets. LLM findings remain supplementary.[m
 - Run tests with `python -m unittest discover -s tests -v`.[m
[31m-- Existing SQLite databases are migrated automatically with an `account_key` column. Historical rows are not backfilled automatically.[m
[32m+[m[32m- The V2 `account_key` column migration remains unchanged; V2.1 adds no schema migration and does not backfill or modify historical rows.[m
[1mdiff --git a/ingest.py b/ingest.py[m
[1mindex efc98c7..7c41240 100644[m
[1m--- a/ingest.py[m
[1m+++ b/ingest.py[m
[36m@@ -1,7 +1,10 @@[m
 """KATMAN 0 — LLM YOK. Çek, temizle, PII maskele, dedupe, DB'ye yaz."""[m
[31m-import os, re, csv, json, glob, html, datetime as dt[m
[32m+[m[32mimport os, re, csv, json, glob, html, math, datetime as dt[m
 import config, db[m
 [m
[32m+[m[32mACCOUNT_FIELDS = ["account_id", "segment", "arr", "identifier_type", "source", "identifier"][m
[32m+[m[32mACCOUNT_TYPES = {"canonical_id", "external_id", "email_domain"}[m
[32m+[m
 def clean(t: str) -> str:[m
     t = html.unescape(re.sub(r"<[^>]+>", " ", t or ""))[m
     t = re.sub(r"[\w.+-]+@[\w-]+\.[\w.]+", "[EMAIL]", t)[m
[36m@@ -9,15 +12,127 @@[m [mdef clean(t: str) -> str:[m
     return re.sub(r"\s+", " ", t).strip()[m
 [m
 def _accounts():[m
[31m-    p = "data/accounts.csv"   # domain,segment,arr[m
[31m-    if not os.path.exists(p): return {}[m
[31m-    return {r["domain"].lower(): r for r in csv.DictReader(open(p, encoding="utf-8"))}[m
[32m+[m[32m    path = "data/accounts.csv"[m
[32m+[m[32m    empty = {"accounts": {}, "external_ids": {}, "email_domains": {}}[m
[32m+[m[32m    if not os.path.exists(path):[m
[32m+[m[32m        return empty[m
[32m+[m
[32m+[m[32m    with open(path, newline="", encoding="utf-8-sig") as f:[m
[32m+[m[32m        reader = csv.DictReader(f)[m
[32m+[m[32m        fields = reader.fieldnames or [][m
[32m+[m[32m        if set(fields) == {"domain", "segment", "arr"}:[m
[32m+[m[32m            raise ValueError([m
[32m+[m[32m                f"{path} uses the legacy domain,segment,arr schema. Update its header and "[m
[32m+[m[32m                "mappings to account_id,segment,arr,identifier_type,source,identifier; "[m
[32m+[m[32m                "legacy data is never converted automatically."[m
[32m+[m[32m            )[m
[32m+[m[32m        if fields != ACCOUNT_FIELDS:[m
[32m+[m[32m            raise ValueError([m
[32m+[m[32m                f"{path} must have exactly this header: {','.join(ACCOUNT_FIELDS)}."[m
[32m+[m[32m            )[m
[32m+[m
[32m+[m[32m        accounts = {}[m
[32m+[m[32m        external_ids, email_domains = {}, {}[m
[32m+[m[32m        canonical_rows = set()[m
[32m+[m[32m        for line, row in enumerate(reader, 2):[m
[32m+[m[32m            if None in row:[m
[32m+[m[32m                raise ValueError(f"{path}:{line} has more values than the header.")[m
[32m+[m[32m            values = {key: (row.get(key) or "").strip() for key in ACCOUNT_FIELDS}[m
[32m+[m[32m            if any(not value for value in values.values()):[m
[32m+[m[32m                raise ValueError(f"{path}:{line} has a missing required field.")[m
[32m+[m
[32m+[m[32m            account_id = values["account_id"][m
[32m+[m[32m            segment = values["segment"][m
[32m+[m[32m            if segment not in config.SEGMENT_WEIGHTS:[m
[32m+[m[32m                valid_segments = ", ".join(sorted(config.SEGMENT_WEIGHTS))[m
[32m+[m[32m                raise ValueError([m
[32m+[m[32m                    f"{path}:{line} has invalid segment {segment!r}; use one of: {valid_segments}."[m
[32m+[m[32m                )[m
[32m+[m[32m            try:[m
[32m+[m[32m                arr = float(values["arr"])[m
[32m+[m[32m            except ValueError as e:[m
[32m+[m[32m                raise ValueError(f"{path}:{line} ARR must be a non-negative number.") from e[m
[32m+[m[32m            if not math.isfinite(arr) or arr < 0:[m
[32m+[m[32m                raise ValueError(f"{path}:{line} ARR must be a non-negative finite number.")[m
[32m+[m
[32m+[m[32m            identifier_type = values["identifier_type"][m
[32m+[m[32m            source = values["source"].lower()[m
[32m+[m[32m            identifier = values["identifier"][m
[32m+[m[32m            if identifier_type not in ACCOUNT_TYPES:[m
[32m+[m[32m                raise ValueError([m
[32m+[m[32m                    f"{path}:{line} has invalid identifier_type {identifier_type!r}; "[m
[32m+[m[32m                    f"use one of: {', '.join(sorted(ACCOUNT_TYPES))}."[m
[32m+[m[32m                )[m
[32m+[m
[32m+[m[32m            account = (segment, arr)[m
[32m+[m[32m            if account_id in accounts and accounts[account_id] != account:[m
[32m+[m[32m                raise ValueError([m
[32m+[m[32m                    f"{path}:{line} has segment or ARR values that conflict with account {account_id!r}."[m
[32m+[m[32m                )[m
[32m+[m[32m            accounts[account_id] = account[m
[32m+[m
[32m+[m[32m            if identifier_type == "canonical_id":[m
[32m+[m[32m                if source != "*" or identifier != account_id:[m
[32m+[m[32m                    raise ValueError([m
[32m+[m[32m                        f"{path}:{line} canonical_id rows must use source '*' and identifier equal to account_id."[m
[32m+[m[32m                    )[m
[32m+[m[32m                if account_id in canonical_rows:[m
[32m+[m[32m                    raise ValueError(f"{path}:{line} duplicates the canonical record for {account_id!r}.")[m
[32m+[m[32m                canonical_rows.add(account_id)[m
[32m+[m[32m                continue[m
[32m+[m
[32m+[m[32m            if identifier_type == "external_id":[m
[32m+[m[32m                if source == "*":[m
[32m+[m[32m                    raise ValueError([m
[32m+[m[32m                        f"{path}:{line} external_id rows require a specific source such as zendesk or intercom."[m
[32m+[m[32m                    )[m
[32m+[m[32m                mapping_key = (source, identifier)[m
[32m+[m[32m                mapping = external_ids[m
[32m+[m[32m            else:[m
[32m+[m[32m                if source != "*":[m
[32m+[m[32m                    raise ValueError(f"{path}:{line} email_domain rows must use source '*'.")[m
[32m+[m[32m                domain = identifier.lower().rstrip(".")[m
[32m+[m[32m                if "@" in domain or not domain:[m
[32m+[m[32m                    raise ValueError(f"{path}:{line} email_domain identifier must be a domain, not an email address.")[m
[32m+[m[32m                mapping_key = domain[m
[32m+[m[32m                mapping = email_domains[m
[32m+[m
[32m+[m[32m            if mapping_key in mapping:[m
[32m+[m[32m                old_account = mapping[mapping_key][m
[32m+[m[32m                if old_account == account_id:[m
[32m+[m[32m                    raise ValueError(f"{path}:{line} duplicates an identifier mapping for account {account_id!r}.")[m
[32m+[m[32m                raise ValueError([m
[32m+[m[32m                    f"{path}:{line} conflicts with an existing {identifier_type} mapping to account {old_account!r}."[m
[32m+[m[32m                )[m
[32m+[m[32m            mapping[mapping_key] = account_id[m
[32m+[m
[32m+[m[32m        missing_canonical = set(accounts) - canonical_rows[m
[32m+[m[32m        if missing_canonical:[m
[32m+[m[32m            missing = ", ".join(sorted(missing_canonical))[m
[32m+[m[32m            raise ValueError(f"{path} requires exactly one canonical_id record for every account; missing: {missing}.")[m
[32m+[m
[32m+[m[32m    return {[m
[32m+[m[32m        "accounts": {key: {"segment": value[0], "arr": value[1]} for key, value in accounts.items()},[m
[32m+[m[32m        "external_ids": external_ids,[m
[32m+[m[32m        "email_domains": email_domains,[m
[32m+[m[32m    }[m
 [m
[31m-def enrich(email: str | None):[m
[31m-    if not email or "@" not in email: return "unknown", 0.0, None[m
[31m-    domain = email.split("@")[1].lower()[m
[31m-    a = _accounts().get(domain)[m
[31m-    return (a["segment"], float(a["arr"]), domain) if a else ("unknown", 0.0, domain)[m
[32m+[m[32mdef enrich(email: str | None = None, source: str | None = None,[m
[32m+[m[32m           external_id: str | None = None, account_id: str | None = None):[m
[32m+[m[32m    registry = _accounts()[m
[32m+[m[32m    canonical = str(account_id).strip() if account_id is not None else ""[m
[32m+[m[32m    source_key = str(source).strip().lower() if source is not None else ""[m
[32m+[m[32m    external_key = str(external_id).strip() if external_id is not None else ""[m
[32m+[m[32m    resolved = canonical if canonical in registry["accounts"] else None[m
[32m+[m[32m    if resolved is None and source_key and external_key:[m
[32m+[m[32m        resolved = registry["external_ids"].get((source_key, external_key))[m
[32m+[m[32m    if resolved is None and email and "@" in email:[m
[32m+[m[32m        domain = email.rsplit("@", 1)[1].strip().lower().rstrip(".")[m
[32m+[m[32m        resolved = registry["email_domains"].get(domain)[m
[32m+[m[32m    if resolved is None:[m
[32m+[m[32m        return "unknown", 0.0, None[m
[32m+[m[32m    account = registry["accounts"][resolved][m
[32m+[m[32m    return account["segment"], account["arr"], resolved[m
 [m
 # ---- Konnektörler (her biri: list[dict] döner) ----[m
 def zendesk(since_epoch: int):[m
[36m@@ -26,9 +141,14 @@[m [mdef zendesk(since_epoch: int):[m
     r = requests.get(f"{base}/api/v2/incremental/tickets.json",[m
                      params={"start_time": since_epoch, "include": "users"}, auth=auth, timeout=30)[m
     r.raise_for_status(); d = r.json()[m
[31m-    users = {u["id"]: u.get("email") for u in d.get("users", [])}[m
[32m+[m[32m    users = {u["id"]: u for u in d.get("users", [])}[m
     for t in d["tickets"]:[m
[31m-        seg, arr, account = enrich(users.get(t.get("requester_id")))[m
[32m+[m[32m        requester = users.get(t.get("requester_id")) or {}[m
[32m+[m[32m        external_id = requester.get("organization_id")[m
[32m+[m[32m        if external_id is None:[m
[32m+[m[32m            external_id = requester.get("id", t.get("requester_id"))[m
[32m+[m[32m        seg, arr, account = enrich(requester.get("email"), source="zendesk",[m
[32m+[m[32m                                   external_id=external_id, account_id=requester.get("account_id"))[m
         yield dict(source="zendesk", ext_id=str(t["id"]), created_at=t["created_at"],[m
                    text=f'{t.get("subject","")}. {t.get("description","")}', segment=seg, arr=arr, account_key=account)[m
 [m
[36m@@ -39,7 +159,13 @@[m [mdef intercom(since_epoch: int):[m
     for c in r.json().get("conversations", []):[m
         if c["created_at"] < since_epoch: continue[m
         src = c.get("source", {})[m
[31m-        seg, arr, account = enrich((src.get("author") or {}).get("email"))[m
[32m+[m[32m        author = src.get("author") or {}[m
[32m+[m[32m        external_id = author.get("id")[m
[32m+[m[32m        if external_id is None:[m
[32m+[m[32m            external_id = author.get("user_id")[m
[32m+[m[32m        seg, arr, account = enrich(author.get("email"), source="intercom",[m
[32m+[m[32m                                   external_id=external_id,[m
[32m+[m[32m                                   account_id=author.get("account_id"))[m
         yield dict(source="intercom", ext_id=str(c["id"]),[m
                    created_at=dt.datetime.utcfromtimestamp(c["created_at"]).isoformat() + "Z",[m
                    text=f'{src.get("subject","")}. {src.get("body","")}', segment=seg, arr=arr, account_key=account)[m
[36m@@ -69,6 +195,7 @@[m [mdef sample(_):[m
 CONNECTORS = {"zendesk": zendesk, "intercom": intercom, "appstore": appstore, "notes": notes}[m
 [m
 def run(sources=None, days=1):[m
[32m+[m[32m    _accounts()[m
     since = int((dt.datetime.utcnow() - dt.timedelta(days=days)).timestamp())[m
     c, added = db.conn(), 0[m
     for name in (sources or CONNECTORS):[m

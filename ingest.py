"""KATMAN 0 — LLM YOK. Çek, temizle, PII maskele, dedupe, DB'ye yaz."""
import os, re, csv, json, glob, html, math, time, datetime as dt
from urllib.parse import urlsplit
import config, db

ACCOUNT_FIELDS = ["account_id", "segment", "arr", "identifier_type", "source", "identifier"]
ACCOUNT_TYPES = {"canonical_id", "external_id", "email_domain"}
HTTP_MAX_ATTEMPTS = 3
MAX_INGEST_PAGES = 100
RETRYABLE_HTTP_STATUSES = {408, 429, 500, 502, 503, 504}

def _request(method, url, **kwargs):
    import requests
    last_error = None
    for attempt in range(HTTP_MAX_ATTEMPTS):
        try:
            response = getattr(requests, method)(url, **kwargs)
        except (requests.ConnectionError, requests.Timeout) as e:
            last_error = e
            delay = 2 ** attempt
        else:
            if response.status_code not in RETRYABLE_HTTP_STATUSES:
                response.raise_for_status()
                return response
            last_error = RuntimeError(f"HTTP {response.status_code}")
            retry_after = (getattr(response, "headers", None) or {}).get("Retry-After")
            try:
                delay = min(max(float(retry_after), 0.0), 30.0) if retry_after else 2 ** attempt
            except (TypeError, ValueError):
                delay = 2 ** attempt
        if attempt + 1 < HTTP_MAX_ATTEMPTS:
            reason = str(last_error) if isinstance(last_error, RuntimeError) else type(last_error).__name__
            print(
                f"[ingest] {method.upper()} transient failure ({reason}); "
                f"retry {attempt + 2}/{HTTP_MAX_ATTEMPTS} in {delay:g}s."
            )
            time.sleep(delay)
    raise RuntimeError(
        f"{method.upper()} request failed after {HTTP_MAX_ATTEMPTS} attempts "
        f"({str(last_error) if isinstance(last_error, RuntimeError) else type(last_error).__name__})."
    ) from last_error

def clean(t: str) -> str:
    t = html.unescape(re.sub(r"<[^>]+>", " ", t or ""))
    t = re.sub(r"[\w.+-]+@[\w-]+\.[\w.]+", "[EMAIL]", t)
    t = re.sub(r"\+?\d[\d\s().-]{8,}\d", "[PHONE]", t)
    return re.sub(r"\s+", " ", t).strip()

def _http_origin(url):
    try:
        parts = urlsplit(url)
        if parts.scheme.lower() not in ("http", "https") or not parts.hostname or parts.username or parts.password:
            raise ValueError
        port = parts.port or (443 if parts.scheme.lower() == "https" else 80)
    except (AttributeError, TypeError, ValueError) as exc:
        raise ValueError("Zendesk URL must be an absolute HTTP(S) URL without embedded credentials.") from exc
    return parts.scheme.lower(), parts.hostname.lower(), port

def _json_object(response, source):
    try:
        payload = response.json()
    except ValueError as exc:
        raise ValueError(f"{source} API returned malformed JSON.") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"{source} API response must be a JSON object.")
    return payload

SOURCE_PATTERN = re.compile(r"[a-z0-9][a-z0-9._-]*\Z")

def _canonical_record_identity(source, external_id):
    if not isinstance(source, str) or not source.strip():
        raise ValueError("source must be a non-empty source-system name.")
    canonical_source = source.strip().lower()
    if not SOURCE_PATTERN.fullmatch(canonical_source):
        raise ValueError("source must contain only letters, digits, dots, underscores, or hyphens.")

    if isinstance(external_id, bool) or not isinstance(external_id, (str, int)):
        raise ValueError("ext_id must be a non-empty string or integer.")
    canonical_id = str(external_id).strip()
    if not canonical_id or any(ord(char) < 32 or ord(char) == 127 for char in canonical_id):
        raise ValueError("ext_id must be non-empty and contain no control characters.")
    return canonical_source, canonical_id

def _parse_utc_timestamp(value, source, external_id):
    context = f"{source} record {external_id!r}"
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{context} has a missing or invalid created_at timestamp; expected ISO-8601.")
    try:
        parsed = dt.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        parsed = parsed.astimezone(dt.timezone.utc)
        parsed.timestamp()
    except (OverflowError, OSError, ValueError) as exc:
        raise ValueError(f"{context} has a missing or invalid created_at timestamp; expected ISO-8601.") from exc
    return parsed

def _normalize_timestamp(value, source, external_id):
    return _parse_utc_timestamp(value, source, external_id).isoformat().replace("+00:00", "Z")

def _normalize_ingest_record(record, connector_name, record_number):
    if not isinstance(record, dict):
        raise ValueError(f"record {record_number} must be an object.")
    try:
        source, external_id = _canonical_record_identity(record.get("source"), record.get("ext_id"))
        created_at = _normalize_timestamp(record.get("created_at"), source, external_id)
        text = record.get("text")
        if not isinstance(text, str):
            raise ValueError(f"{source} record {external_id!r} has missing or invalid text.")
    except ValueError as exc:
        raise ValueError(f"{connector_name} record {record_number}: {exc}") from exc
    normalized = dict(record)
    normalized.update(source=source, ext_id=external_id, created_at=created_at, text=text)
    return normalized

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
    base, auth = os.environ["ZENDESK_URL"], (os.environ["ZENDESK_EMAIL"] + "/token", os.environ["ZENDESK_TOKEN"])
    trusted_origin = _http_origin(base)
    url, params = f"{base}/api/v2/incremental/tickets.json", {
        "start_time": since_epoch, "include": "users"
    }
    seen_urls = set()
    for page in range(MAX_INGEST_PAGES):
        if url in seen_urls:
            raise RuntimeError(f"Zendesk pagination repeated URL: {url}")
        seen_urls.add(url)
        r = _request("get", url, params=params, auth=auth, timeout=30)
        d = _json_object(r, "Zendesk")
        if not isinstance(d.get("tickets"), list) or not isinstance(d.get("users"), list):
            raise ValueError("Zendesk response must contain tickets and users lists.")
        if not isinstance(d.get("end_of_stream"), bool):
            raise ValueError("Zendesk response must contain a boolean end_of_stream field.")
        if any(not isinstance(user, dict) or "id" not in user for user in d["users"]):
            raise ValueError("Zendesk users must be objects containing an id.")
        if any(not isinstance(ticket, dict) for ticket in d["tickets"]):
            raise ValueError("Zendesk tickets must be objects.")
        users = {u["id"]: u for u in d["users"]}
        for t in d["tickets"]:
            requester = users.get(t.get("requester_id")) or {}
            external_id = requester.get("organization_id")
            seg, arr, account = enrich(requester.get("email"), source="zendesk",
                                       external_id=external_id, registry=registry)
            yield dict(source="zendesk", ext_id=str(t["id"]), created_at=t["created_at"],
                       text=f'{t.get("subject","")}. {t.get("description","")}', segment=seg, arr=arr, account_key=account)
        if d.get("end_of_stream") is True:
            break
        next_page = d.get("next_page")
        if not next_page:
            raise RuntimeError("Zendesk response is missing next_page before end_of_stream.")
        if _http_origin(next_page) != trusted_origin:
            raise RuntimeError("Zendesk next_page URL does not match the configured API origin.")
        url = next_page
        params = None
    else:
        raise RuntimeError(f"Zendesk pagination exceeded {MAX_INGEST_PAGES} pages.")

def intercom(since_epoch: int, registry: dict | None = None):
    h = {"Authorization": f"Bearer {os.environ['INTERCOM_TOKEN']}", "Accept": "application/json"}
    url = "https://api.intercom.io/conversations/search"
    payload = {
        "query": {
            "operator": "AND",
            "value": [{"field": "created_at", "operator": ">", "value": since_epoch - 1}],
        },
        "pagination": {"per_page": 150},
    }
    seen_cursors = set()
    for page in range(MAX_INGEST_PAGES):
        r = _request("post", url, headers=h, json=payload, timeout=30)
        d = _json_object(r, "Intercom")
        if not isinstance(d.get("conversations"), list):
            raise ValueError("Intercom response must contain a conversations list.")
        pages = d.get("pages")
        if not isinstance(pages, dict) or "next" not in pages:
            raise ValueError("Intercom response must contain pages.next pagination metadata.")
        if any(not isinstance(conversation, dict) for conversation in d["conversations"]):
            raise ValueError("Intercom conversations must be objects.")
        for c in d["conversations"]:
            conversation_id = c.get("id")
            created_epoch = c.get("created_at")
            if isinstance(created_epoch, bool) or not isinstance(created_epoch, int):
                raise ValueError(f"Intercom conversation {conversation_id!r} has an invalid created_at epoch.")
            try:
                created_at = dt.datetime.fromtimestamp(created_epoch, dt.timezone.utc)
            except (OverflowError, OSError, ValueError) as exc:
                raise ValueError(f"Intercom conversation {conversation_id!r} has an out-of-range created_at epoch.") from exc
            if created_epoch < since_epoch: continue
            src = c.get("source", {})
            author = src.get("author") or {}
            company = c.get("company")
            company_id = c.get("company_id")
            if company_id is None and isinstance(company, dict):
                company_id = company.get("id")
            seg, arr, account = enrich(author.get("email"), source="intercom",
                                       external_id=company_id, registry=registry)
            yield dict(source="intercom", ext_id=str(c["id"]),
                       created_at=created_at.isoformat().replace("+00:00", "Z"),
                       text=f'{src.get("subject","")}. {src.get("body","")}', segment=seg, arr=arr, account_key=account)

        next_page = pages["next"]
        if next_page is None:
            break
        if not isinstance(next_page, dict):
            raise ValueError("Intercom pages.next must be an object or null.")
        cursor = next_page.get("starting_after")
        if not isinstance(cursor, str) or not cursor.strip():
            raise ValueError("Intercom pages.next is missing starting_after.")
        if cursor in seen_cursors:
            raise RuntimeError(f"Intercom pagination repeated cursor: {cursor}")
        seen_cursors.add(cursor)
        payload["pagination"]["starting_after"] = cursor
    else:
        raise RuntimeError(f"Intercom pagination exceeded {MAX_INGEST_PAGES} pages.")

def appstore(since_epoch: int, registry: dict | None = None):
    app, cc = os.environ["APPSTORE_APP_ID"], os.getenv("APPSTORE_COUNTRY", "us")
    url = f"https://itunes.apple.com/{cc}/rss/customerreviews/id={app}/sortby=mostrecent/json"
    seen_pages = set()
    for page in range(1, MAX_INGEST_PAGES + 1):
        r = _request("get", url, params={"page": page}, timeout=30)
        payload = _json_object(r, "App Store")
        feed = payload.get("feed")
        if not isinstance(feed, dict) or not isinstance(feed.get("entry"), list):
            raise ValueError("App Store response must contain a feed.entry list.")
        entries = feed["entry"]
        if not entries:
            return
        page_ids = tuple(
            e.get("id", {}).get("label") for e in entries
            if isinstance(e, dict) and isinstance(e.get("id"), dict)
        )
        if page_ids in seen_pages:
            raise RuntimeError(f"App Store pagination repeated page {page}.")
        seen_pages.add(page_ids)
        for e in entries:
            if not isinstance(e, dict):
                raise ValueError(f"App Store page {page} contains a non-object entry.")
            if "updated" not in e and "content" not in e:
                continue
            review_identifier = e.get("id")
            review_id = review_identifier.get("label") if isinstance(review_identifier, dict) else None
            if not review_id:
                raise ValueError("App Store review is missing its ID.")
            try:
                timestamp = e["updated"]["label"]
                updated = _parse_utc_timestamp(timestamp, "App Store", review_id)
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError(
                    f"App Store review {review_id} has a missing or invalid updated timestamp."
                ) from exc
            if updated.timestamp() < since_epoch:
                continue
            try:
                title = e["title"]["label"]
                content = e["content"]["label"]
            except (KeyError, TypeError) as exc:
                raise ValueError(f"App Store review {review_id} has missing title or content.") from exc
            yield dict(source="appstore", ext_id=review_id,
                       created_at=updated.isoformat().replace("+00:00", "Z"),
                       text=f"{title}. {content}", segment="consumer", arr=0.0, account_key=None)
    raise RuntimeError(f"App Store pagination exceeded {MAX_INGEST_PAGES} pages.")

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
        for line_number, line in enumerate(f, 1):
            try:
                record = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"data/sample_feedback.jsonl:{line_number} contains malformed JSON.") from exc
            if not isinstance(record, dict):
                raise ValueError(f"data/sample_feedback.jsonl:{line_number} must contain a JSON object.")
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
    since = int((dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)).timestamp())
    c, added, failures, partial_sources, rejected_records = db.conn(), 0, [], [], 0
    try:
        for index, name in enumerate(sources or CONNECTORS):
            connector = sample if name == "sample" else CONNECTORS.get(name)
            if connector is None:
                message = f"bilinmeyen kaynak; geçerli kaynaklar: {', '.join((*CONNECTORS, 'sample'))}"
                print(f"[ingest] {name}: HATA {message}")
                failures.append(name)
                continue
            savepoint = f"ingest_source_{index}"
            c.execute(f"SAVEPOINT {savepoint}")
            source_added = 0
            try:
                for record_number, raw_record in enumerate(connector(since, registry=registry), 1):
                    try:
                        r = _normalize_ingest_record(raw_record, name, record_number)
                    except ValueError as e:
                        rejected_records += 1
                        if name not in partial_sources:
                            partial_sources.append(name)
                        print(f"[ingest] {name}: quarantined {e}")
                        continue
                    txt = clean(r["text"])
                    if len(txt) < 15: continue
                    cur = c.execute("INSERT OR IGNORE INTO feedback(source,ext_id,created_at,text,segment,arr,account_key) VALUES(?,?,?,?,?,?,?)",
                                    (r["source"], r["ext_id"], r["created_at"], txt, r["segment"], r["arr"], r.get("account_key")))
                    source_added += cur.rowcount
                c.execute(f"RELEASE {savepoint}")
                added += source_added
            except KeyError as e:
                c.execute(f"ROLLBACK TO {savepoint}")
                c.execute(f"RELEASE {savepoint}")
                print(f"[ingest] {name}: atlandı, eksik alan veya ortam değişkeni {e}")
                if name not in failures:
                    failures.append(name)
            except Exception as e:
                c.execute(f"ROLLBACK TO {savepoint}")
                c.execute(f"RELEASE {savepoint}")
                print(f"[ingest] {name}: HATA {type(e).__name__}: {e}")
                if name not in failures:
                    failures.append(name)
        c.commit()
    finally:
        c.close()
    incomplete_sources = list(dict.fromkeys(failures + partial_sources))
    if incomplete_sources:
        print(
            f"[ingest] {added} yeni kayıt; {rejected_records} kayıt karantinaya alındı; "
            f"{len(failures)} kaynak başarısız: {', '.join(failures) or 'yok'}; "
            f"eksik kaynaklar: {', '.join(incomplete_sources)}"
        )
    else:
        print(f"[ingest] {added} yeni kayıt")
    return {
        "added": added,
        "failed_sources": failures,
        "rejected_records": rejected_records,
        "incomplete_sources": incomplete_sources,
        "complete": not incomplete_sources,
    }

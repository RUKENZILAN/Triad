# Continuous Discovery & Spec Agent (MVP)

```
[Katman 0: ingest, LLM yok] → DB → [Ajan 1: Researcher] → rapor → 👤 İNSAN SEÇER → [Ajan 2: PM] ⇄ [Ajan 3: Reviewer] → PRD
```

## Kurulum
    pip install -r requirements.txt
    export ANTHROPIC_API_KEY=...        # MODEL=claude-sonnet-5-5 (varsayılan)
    export ZENDESK_URL ZENDESK_EMAIL ZENDESK_TOKEN INTERCOM_TOKEN APPSTORE_APP_ID
    # opsiyonel: data/accounts.csv  → account registry; schema below
    # opsiyonel: data/notes/*.md    (ilk satır: "# 2026-11-28 | kisi@firma.com")

## Çalıştırma
    python pipeline.py ingest --sources zendesk intercom appstore notes
    python pipeline.py report
    python pipeline.py spec --theme export_csv
    python pipeline.py spec --theme export_csv --publish notion linear
    python pipeline.py spec --theme export_csv --publish notion --force   # tekrar yayınla
    LLM_MODE=mock ...                   # API anahtarsız test

## Yayın (Notion / Linear)
    # Notion: integration'ı hedef sayfa/veritabanıyla PAYLAŞIN (Connections), yoksa 404 alırsınız
    export NOTION_TOKEN=...  NOTION_PARENT_PAGE_ID=...        # sayfa altına
    #   veya NOTION_DATABASE_ID=...  [NOTION_TITLE_PROP=Name]   # veritabanı satırı olarak
    export LINEAR_API_KEY=...  LINEAR_TEAM_ID=...  [LINEAR_PROJECT_ID=...]
- Kapıyı geçemeyen PRD'nin başlığına `[İNCELEME GEREKLİ]` eklenir.
- Aynı spec dosyası aynı hedefe iki kez gönderilmez (DB'de `published` tablosu).
- Bir hedef hata verirse diğeri devam eder; PRD dosyası her durumda `specs/` altında kalır.

## LLM sağlayıcısı (Anthropic veya Ollama)
    # Varsayılan: Anthropic
    export LLM_PROVIDER=anthropic ANTHROPIC_API_KEY=...

    # Yerel: Ollama (anthropic SDK kurmanız gerekmez)
    ollama pull qwen2.5:14b
    export LLM_PROVIDER=ollama OLLAMA_MODEL=qwen2.5:14b
    # opsiyonel: OLLAMA_URL (http://localhost:11434), OLLAMA_NUM_CTX (16384), BATCH_SIZE (ollama'da varsayılan 15)

    # Ajan başına model (karma kullanım). Reviewer'ı farklı modele vermek bağımsız ikinci göz sağlar:
    export LLM_PROVIDER_PM=anthropic LLM_PROVIDER_RESEARCHER=ollama LLM_PROVIDER_REVIEWER=ollama
    export MODEL_REVIEWER=llama3.1:8b           # roller: RESEARCHER | PM | REVIEWER
- Ollama'da `temperature=0`, sabit `seed` ve `format=json` kullanılır.
- `OLLAMA_NUM_CTX` kritik: Ollama'nın varsayılan 2048 bağlamı `context/*.md` dosyalarını sessizce keser.
- Yerel modeller şemayı daha sık bozar; JSON ayıklama, ID/theme_key doğrulaması ve yeniden deneme bunu tolere eder.
- Gizlilik kısıtınız varsa üç rolü de Ollama'ya verin: hiçbir veri makineden çıkmaz.

## Determinizm kuralları
- LLM akış kararı vermez; sıra sabit, orkestratör kodda.
- Sayılar (frekans, etki puanı) kodla hesaplanır; LLM sadece etiketler ve yorumlar.
- Reviewer geçti/kaldı kararı koddadır (blocker/major yoksa geçer). LLM'in "verdict"i dikkate alınmaz.
- Revizyon üst sınırı MAX_REVISIONS=3; dolarsa PRD "İNSAN İNCELEMESİ GEREKLİ" etiketiyle çıkar, sonsuz döngü yok.
- Halüsine ID/theme_key reddedilir; JSON parse hatasında yeniden deneme.
- Dış API istekleri sınırlı sayıda yeniden denenir; başarısız bir kaynağın kayıtları geri alınır ve diğer kaynaklar devam eder.

## Ayar noktaları: config.py (segment ağırlıkları, pencere, batch, revizyon limiti)

## Account registry

`data/accounts.csv` uses this exact header:

```csv
account_id,segment,arr,identifier_type,source,identifier
acme,enterprise,48000,canonical_id,*,acme
acme,enterprise,48000,external_id,zendesk,org-42
acme,enterprise,48000,email_domain,*,acme.example
```

Each account needs exactly one `canonical_id` row; repeat its segment and ARR on
every alias row. `external_id` rows are source-qualified (`zendesk`,
`intercom`, etc.), while approved `email_domain` rows use `*`. Supported
identifier types are `canonical_id`, `external_id`, and `email_domain`.
Mappings must be unique and consistent, segments must be configured in
`config.py`, and ARR must be a non-negative finite number. Unknown or
unapproved identities are stored with no account key; email domains are never
used as implicit account IDs. Free-mail domains are only grouped if explicitly
listed.

If `data/accounts.csv` is absent, ingestion continues but account resolution
returns `("unknown", 0.0, None)` for every record; supplied segment, ARR, and
account-key values are not trusted as a substitute registry.
Resolution order is explicit canonical ID, source-qualified external ID, then
an approved email-domain alias. Zendesk and Intercom external IDs are never
combined across sources. The legacy `domain,segment,arr` CSV schema is rejected
with an actionable error and is never converted automatically. This change
does not alter the database schema or historical rows: legacy domain-based
keys and new canonical IDs may temporarily be counted separately. Any future
backfill requires a separate migration procedure.

Ingested record identity is the normalized pair `(source, ext_id)`: source
names are trimmed and lowercased, and non-empty string or integer IDs are
stored as trimmed strings. Missing, blank, or malformed identifiers are
quarantined and reported; ingestion does not invent an ID from text, email, or
timestamps. Records with the same ID from different source systems remain
distinct. Sample JSONL records use this same validation and deduplication path.
Account identity fields in sample data are only hints: `account_id`, source
external IDs, and email addresses resolve only when they match the validated
registry; supplied `account_key`, segment, ARR, or `email_domain` values are
not trusted. Records with no approved account mapping keep `account_key=None`.
Ingestion timestamps must be valid ISO-8601 values (naive values are treated
as UTC); malformed timestamps are quarantined and reported rather than silently
discarded.

## V2 changes
- Prioritization separates feedback volume from account exposure. When `account_key` exists, ARR is counted once per account per theme, using the highest observed ARR for that account/theme.
- When no stable account identifier exists, the scorer uses a maximum observed exposure proxy instead of summing repeated tickets. This avoids multiplying ARR by ticket count but may undercount multiple distinct unidentified customers.
- New ingested rows use the canonical `account_id` from the account registry as their `account_key`; existing domain-based keys remain unchanged.
- The reviewer now applies deterministic checks for required sections, Given/When/Then acceptance criteria, measurable/testable outcomes, and success metric baselines/targets. LLM findings remain supplementary.
- Run tests with `python -m unittest discover -s tests -v`.
- GitHub Actions also checks Python syntax, imports, the full test suite, whitespace, and conflict markers.
- The V2 `account_key` column migration remains unchanged; V2.1 adds no schema migration and does not backfill or modify historical rows.

# Continuous Discovery & Spec Agent (MVP)

```
[Katman 0: ingest, LLM yok] → DB → [Ajan 1: Researcher] → rapor → 👤 İNSAN SEÇER → [Ajan 2: PM] ⇄ [Ajan 3: Reviewer] → PRD
```

## Kurulum
    pip install -r requirements.txt
    export ANTHROPIC_API_KEY=...        # MODEL=claude-sonnet-5-5 (varsayılan)
    export ZENDESK_URL ZENDESK_EMAIL ZENDESK_TOKEN INTERCOM_TOKEN APPSTORE_APP_ID
    # opsiyonel: data/accounts.csv  (domain,segment,arr) → gelir etkisi için ŞART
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
- Her kaynak izole: biri çökerse diğerleri devam eder.

## Ayar noktaları: config.py (segment ağırlıkları, pencere, batch, revizyon limiti)

## V2 changes
- Prioritization separates feedback volume from account exposure. When `account_key` exists, ARR is counted once per account per theme, using the highest observed ARR for that account/theme.
- When no stable account identifier exists, the scorer uses a maximum observed exposure proxy instead of summing repeated tickets. This avoids multiplying ARR by ticket count but may undercount multiple distinct unidentified customers.
- Account identity is currently derived from the customer's email domain. This is a practical MVP key, not a guaranteed unique customer identifier; shared domains and personal email addresses need a stronger CRM/account ID mapping.
- The reviewer now applies deterministic checks for required sections, Given/When/Then acceptance criteria, measurable/testable outcomes, and success metric baselines/targets. LLM findings remain supplementary.
- Run tests with `python -m unittest discover -s tests -v`.
- Existing SQLite databases are migrated automatically with an `account_key` column. Historical rows are not backfilled automatically.

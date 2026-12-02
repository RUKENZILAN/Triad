<a id="en"></a>

**English** · [Türkçe](#tr)

# Continuous Discovery & Spec Agent (MVP)


From customer voice to PRD: finds the most critical problems in your feedback, drafts a PRD for the one you pick, catches its flaws with a second agent, and leaves the decision to you.

It collects Zendesk, Intercom, App Store and interview-note feedback, scores problems by revenue impact, writes the PRD once you choose a problem, and has a reviewer agent audit it before you ever see it.

```
[Layer 0: ingest, no LLM] → DB → [Agent 1: Researcher] → weekly report
                                                              ↓
                                                  👤 YOU PICK A PROBLEM
                                                              ↓
                              [Agent 2: PM] ⇄ [Agent 3: Reviewer] (max 3 rounds) → PRD → Notion / Linear
```

## What it does

| Step | Who | What happens |
|---|---|---|
| Daily | Layer 0 (plain code, no LLM) | Pulls Zendesk tickets, Intercom conversations, App Store reviews and `data/notes/*.md`. Strips HTML, masks emails and phone numbers, dedupes, attaches segment and ARR from `data/accounts.csv`, writes to SQLite. |
| Weekly | Agent 1, Researcher | The LLM assigns each new item to a theme and states the root cause. **Code** computes the impact score. Outputs a "Top 3 problems" report with evidence quotes. |
| On demand | You | Run `spec --theme <key>`. Nothing starts a PRD on its own. |
| On demand | Agent 2, PM | Reads the evidence plus `context/*.md` (architecture, past decisions, design rules) and writes a structured PRD: problem, goals, user stories, Given/When/Then acceptance criteria, dependencies, risks, edge cases, metrics, open questions. |
| On demand | Agent 3, Reviewer | Hunts for missing edge cases, dependency conflicts with your context, vague wording and untestable criteria. Sends the PRD back to Agent 2 until it passes or hits the round limit. |

**Impact score** = Σ segment weight × (1 + min(ARR, 100k) / 10k), summed per theme over the last `WINDOW_DAYS` days.

## Quick start

```bash
pip install -r requirements.txt
export ANTHROPIC_API_KEY=...            # default model: claude-sonnet-5-5 (override with MODEL)

# Try it without any API key or real data:
LLM_MODE=mock python -c "import ingest; ingest.run(['sample'])"
LLM_MODE=mock python pipeline.py report
LLM_MODE=mock python pipeline.py spec --theme export_csv
```

Real sources:

```bash
export ZENDESK_URL=... ZENDESK_EMAIL=... ZENDESK_TOKEN=...
export INTERCOM_TOKEN=...
export APPSTORE_APP_ID=... [APPSTORE_COUNTRY=us]
# data/accounts.csv  → domain,segment,arr   (REQUIRED for revenue-based scoring)
# data/notes/*.md    → first line: "# 2026-11-28 | person@company.com"
# context/*.md       → your architecture, decisions, design rules (drives PRD quality)
```

## Commands

```bash
python pipeline.py ingest --sources zendesk intercom appstore notes
python pipeline.py report
python pipeline.py spec --theme export_csv
python pipeline.py spec --theme export_csv --publish notion linear
python pipeline.py spec --theme export_csv --publish notion --force    # re-publish
```

Scheduling: see `crontab.txt` (ingest daily 06:00, report Mondays 08:00). The `spec` step is deliberately manual. n8n works too: three Execute Command nodes with the same commands.

## Publishing (Notion / Linear)

```bash
# Notion: share the integration with the target page/database (Connections), or you get a 404
export NOTION_TOKEN=...  NOTION_PARENT_PAGE_ID=...          # as a child page
#   or NOTION_DATABASE_ID=...  [NOTION_TITLE_PROP=Name]      # as a database row
export LINEAR_API_KEY=...  LINEAR_TEAM_ID=...  [LINEAR_PROJECT_ID=...]
```

- A PRD that fails the gate gets `[İNCELEME GEREKLİ]` (needs review) prepended to its title.
- The same spec file is never sent twice to the same target (`published` table). Use `--force` to override.
- One target failing does not stop the other. The PRD file always remains in `specs/`.
- Linear takes the API key as-is in the `Authorization` header; an OAuth token needs the `Bearer ` prefix.

## LLM providers (Anthropic or Ollama)

```bash
# Default: Anthropic
export LLM_PROVIDER=anthropic ANTHROPIC_API_KEY=...

# Local: Ollama (the anthropic SDK is not needed)
ollama pull qwen2.5:14b
export LLM_PROVIDER=ollama OLLAMA_MODEL=qwen2.5:14b
# optional: OLLAMA_URL (http://localhost:11434), OLLAMA_NUM_CTX (16384), BATCH_SIZE (15 on Ollama)

# Per-agent providers. A different model as Reviewer gives an independent second opinion:
export LLM_PROVIDER_PM=anthropic LLM_PROVIDER_RESEARCHER=ollama LLM_PROVIDER_REVIEWER=ollama
export MODEL_REVIEWER=llama3.1:8b          # roles: RESEARCHER | PM | REVIEWER
```

- Ollama runs with `temperature=0`, a fixed `seed` and `format=json`.
- `OLLAMA_NUM_CTX` matters: Ollama's default 2048-token context silently truncates `context/*.md`.
- Local models break the schema more often. JSON extraction, ID / `theme_key` validation and retries absorb most of it.
- Privacy-critical? Give all three roles to Ollama and no data leaves the machine.
- Small local models make weaker reviewers. The gate cannot rescue a reviewer that misses findings, so keep PM and Reviewer on a strong model if you can.

## Determinism rules

- The LLM never decides control flow. The sequence is fixed in the orchestrator.
- Numbers (counts, impact scores) are computed by code. The LLM only labels and comments.
- The pass/fail gate is code: no `blocker` or `major` finding means pass. The LLM's own verdict is ignored.
- `MAX_REVISIONS=3`. When exhausted, the PRD is marked "human review required". No infinite loops.
- Hallucinated IDs and invalid `theme_key`s are rejected; JSON parse failures are retried.
- Every source is isolated: one connector failing does not stop the rest.

## Configuration

`config.py`: segment weights, time window, batch size, revision limit, context size, provider and model settings.

## Project layout

```
pipeline.py     orchestrator and CLI          ingest.py     Layer 0 connectors and cleaning
researcher.py   Agent 1                       pm_agent.py   Agent 2 and PRD renderer
reviewer.py     Agent 3 and gate              publish.py    Notion / Linear output
llm.py          provider-agnostic JSON calls  mocks.py      offline test responses
config.py       settings                      context/      your product context (edit this)
```

## Known limitations

- **Output language is Turkish.** System prompts and the report/PRD section headings are in Turkish. For English output, translate the prompts (`TAG_SYS`, `REPORT_SYS`, `SYS` in `pm_agent.py` and `reviewer.py`) and the headings in `render()` and `weekly_report()`.
- Zendesk and Intercom connectors follow the API docs but have not been verified against live accounts. Check field names on the first run.
- Clustering relies on LLM labelling, so the same problem can land under two theme names and split its score. Skim the report for duplicates.
- Raw customer voice enters the score, including noise. Tune `SEGMENT_WEIGHTS` to what you value.
- The output is a **draft**. A human PM must still review it before it goes to engineering.
- Tested end to end only with sample data, mock mode, a fake Ollama server and mocked Notion/Linear HTTP calls.

---

<a id="tr"></a>

[English](#en) · **Türkçe**

# Continuous Discovery & Spec Agent (MVP)


Müşteri sesinden PRD'ye: geri bildirimlerinizdeki en kritik sorunları bulur, seçtiğiniz sorun için taslağı yazar, hatalarını ikinci bir ajanla yakalar, kararı size bırakır.

Zendesk, Intercom, App Store ve görüşme notlarını toplar, gelir etkisine göre puanlar, siz bir sorun seçince PRD'yi yazar ve size sunmadan önce bir denetçi ajana inceletir.

```
[Katman 0: ingest, LLM yok] → DB → [Ajan 1: Researcher] → haftalık rapor
                                                              ↓
                                                  👤 SİZ BİR SORUN SEÇERSİNİZ
                                                              ↓
                              [Ajan 2: PM] ⇄ [Ajan 3: Reviewer] (en fazla 3 tur) → PRD → Notion / Linear
```

## Ne yapar

| Adım | Kim | Ne olur |
|---|---|---|
| Günlük | Katman 0 (düz kod, LLM yok) | Zendesk biletlerini, Intercom konuşmalarını, App Store yorumlarını ve `data/notes/*.md` dosyalarını çeker. HTML'i temizler, e-posta ve telefonu maskeler, mükerrerleri atar, `data/accounts.csv`'den segment ve ARR ekler, SQLite'a yazar. |
| Haftalık | Ajan 1, Researcher | LLM her yeni kaydı bir temaya atar ve kök nedeni yazar. Etki puanını **kod** hesaplar. Kanıt alıntılı "En Kritik 3 Sorun" raporu üretir. |
| İsteğe bağlı | Siz | `spec --theme <key>` komutunu çalıştırırsınız. Hiçbir şey kendi kendine PRD başlatmaz. |
| İsteğe bağlı | Ajan 2, PM | Kanıtları ve `context/*.md` dosyalarını (mimari, geçmiş kararlar, tasarım kuralları) okuyup yapılandırılmış PRD yazar: problem, hedefler, kullanıcı hikayeleri, Given/When/Then kabul kriterleri, bağımlılıklar, riskler, uç durumlar, metrikler, açık sorular. |
| İsteğe bağlı | Ajan 3, Reviewer | Eksik uç durumları, bağlamınızla çelişen bağımlılıkları, belirsiz ifadeleri ve test edilemeyen kriterleri arar. PRD geçene veya tur limiti dolana kadar Ajan 2'ye geri gönderir. |

**Etki puanı** = Σ segment ağırlığı × (1 + min(ARR, 100k) / 10k); her tema için son `WINDOW_DAYS` gün üzerinden toplanır.

## Hızlı başlangıç

```bash
pip install -r requirements.txt
export ANTHROPIC_API_KEY=...            # varsayılan model: claude-sonnet-5-5 (MODEL ile değiştirin)

# API anahtarı veya gerçek veri olmadan deneme:
LLM_MODE=mock python -c "import ingest; ingest.run(['sample'])"
LLM_MODE=mock python pipeline.py report
LLM_MODE=mock python pipeline.py spec --theme export_csv
```

Gerçek kaynaklar:

```bash
export ZENDESK_URL=... ZENDESK_EMAIL=... ZENDESK_TOKEN=...
export INTERCOM_TOKEN=...
export APPSTORE_APP_ID=... [APPSTORE_COUNTRY=us]
# data/accounts.csv  → domain,segment,arr   (gelir bazlı puanlama için ŞART)
# data/notes/*.md    → ilk satır: "# 2026-11-28 | kisi@firma.com"
# context/*.md       → mimariniz, kararlarınız, tasarım kurallarınız (PRD kalitesini belirler)
```

## Komutlar

```bash
python pipeline.py ingest --sources zendesk intercom appstore notes
python pipeline.py report
python pipeline.py spec --theme export_csv
python pipeline.py spec --theme export_csv --publish notion linear
python pipeline.py spec --theme export_csv --publish notion --force    # tekrar yayınla
```

Zamanlama: `crontab.txt` dosyasına bakın (ingest her gün 06:00, rapor Pazartesi 08:00). `spec` adımı bilerek elle tetiklenir. n8n de olur: aynı komutlarla üç Execute Command düğümü.

## Yayın (Notion / Linear)

```bash
# Notion: integration'ı hedef sayfa/veritabanıyla PAYLAŞIN (Connections), yoksa 404 alırsınız
export NOTION_TOKEN=...  NOTION_PARENT_PAGE_ID=...          # alt sayfa olarak
#   veya NOTION_DATABASE_ID=...  [NOTION_TITLE_PROP=Name]    # veritabanı satırı olarak
export LINEAR_API_KEY=...  LINEAR_TEAM_ID=...  [LINEAR_PROJECT_ID=...]
```

- Kapıyı geçemeyen PRD'nin başlığına `[İNCELEME GEREKLİ]` eklenir.
- Aynı spec dosyası aynı hedefe iki kez gönderilmez (`published` tablosu). Geçmek için `--force`.
- Bir hedef hata verirse diğeri devam eder. PRD dosyası her durumda `specs/` altında kalır.
- Linear API anahtarını `Authorization` başlığında olduğu gibi alır; OAuth token için `Bearer ` öneki gerekir.

## LLM sağlayıcısı (Anthropic veya Ollama)

```bash
# Varsayılan: Anthropic
export LLM_PROVIDER=anthropic ANTHROPIC_API_KEY=...

# Yerel: Ollama (anthropic SDK gerekmez)
ollama pull qwen2.5:14b
export LLM_PROVIDER=ollama OLLAMA_MODEL=qwen2.5:14b
# opsiyonel: OLLAMA_URL (http://localhost:11434), OLLAMA_NUM_CTX (16384), BATCH_SIZE (Ollama'da 15)

# Ajan başına sağlayıcı. Reviewer'ı farklı modele vermek bağımsız ikinci göz sağlar:
export LLM_PROVIDER_PM=anthropic LLM_PROVIDER_RESEARCHER=ollama LLM_PROVIDER_REVIEWER=ollama
export MODEL_REVIEWER=llama3.1:8b          # roller: RESEARCHER | PM | REVIEWER
```

- Ollama `temperature=0`, sabit `seed` ve `format=json` ile çalışır.
- `OLLAMA_NUM_CTX` kritik: Ollama'nın varsayılan 2048 token bağlamı `context/*.md` dosyalarını sessizce keser.
- Yerel modeller şemayı daha sık bozar. JSON ayıklama, ID / `theme_key` doğrulaması ve yeniden deneme çoğunu tolere eder.
- Gizlilik kritikse üç rolü de Ollama'ya verin; hiçbir veri makineden çıkmaz.
- Küçük yerel modeller zayıf reviewer olur. Kapı, bulgu kaçıran bir reviewer'ı kurtaramaz; mümkünse PM ve Reviewer'ı güçlü bir modelde tutun.

## Determinizm kuralları

- LLM akış kararı vermez. Sıra orkestratörde sabittir.
- Sayılar (frekans, etki puanı) kodla hesaplanır. LLM yalnızca etiketler ve yorumlar.
- Geçti/kaldı kararı koddadır: `blocker` veya `major` bulgu yoksa geçer. LLM'in kendi verdict'i dikkate alınmaz.
- `MAX_REVISIONS=3`. Dolarsa PRD "insan incelemesi gerekli" etiketiyle çıkar. Sonsuz döngü yok.
- Halüsine ID'ler ve geçersiz `theme_key`ler reddedilir; JSON parse hatalarında yeniden denenir.
- Her kaynak izoledir: bir konnektör çökerse diğerleri devam eder.

## Ayarlar

`config.py`: segment ağırlıkları, zaman penceresi, batch boyutu, revizyon limiti, bağlam boyutu, sağlayıcı ve model ayarları.

## Proje yapısı

```
pipeline.py     orkestratör ve CLI            ingest.py     Katman 0 konnektörleri ve temizlik
researcher.py   Ajan 1                        pm_agent.py   Ajan 2 ve PRD çıktısı
reviewer.py     Ajan 3 ve kapı                publish.py    Notion / Linear çıkışı
llm.py          sağlayıcıdan bağımsız JSON    mocks.py      çevrimdışı test yanıtları
config.py       ayarlar                       context/      ürün bağlamınız (bunu düzenleyin)
```

## Bilinen sınırlar

- Zendesk ve Intercom konnektörleri dokümantasyona göre yazıldı, canlı hesaplarda doğrulanmadı. İlk çalıştırmada alan adlarını kontrol edin.
- Kümeleme LLM etiketlemesine dayanır; aynı sorun iki farklı tema adı alıp puanını bölebilir. Rapora bakarken mükerrer temaları gözle kontrol edin.
- Ham müşteri sesi, gürültüsüyle birlikte puana girer. `SEGMENT_WEIGHTS` değerlerini önceliklerinize göre ayarlayın.
- Çıktı bir **taslaktır**. Mühendisliğe gitmeden önce bir PM tarafından gözden geçirilmelidir.
- Yalnızca örnek veri, mock mod, sahte Ollama sunucusu ve taklit edilmiş Notion/Linear HTTP çağrılarıyla uçtan uca test edildi.

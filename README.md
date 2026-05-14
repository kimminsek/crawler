# psc-literature-crawler

A beginner-friendly Python project for building a periodically updated literature database of **perovskite solar cell (PSC) original research papers from 2020 onward**.

The project is designed to be safe and conservative. It uses public metadata sources, keeps the workflow configuration-driven, and does **not** bypass paywalls, institutional logins, or publisher access controls.

## Quick setup before running anything

You only need to do this setup once on a computer.

1. Install Python 3.11 or newer from <https://www.python.org/downloads/>.
   - On Windows, check **Add Python to PATH** during installation.
2. Open a terminal:
   - Windows: **PowerShell**
   - macOS: **Terminal**
   - Linux: **Terminal**
3. Go to this project folder:

   ```bash
   cd path/to/psc-literature-crawler
   ```

4. Create a virtual environment:

   ```bash
   python -m venv .venv
   ```

5. Activate the virtual environment.

   Windows PowerShell:

   ```powershell
   .venv\Scripts\Activate.ps1
   ```

   macOS/Linux:

   ```bash
   source .venv/bin/activate
   ```

6. Install the project requirements:

   ```bash
   pip install -r requirements.txt
   ```

If you are using a managed Codex workspace, the project folder may already be open, but you should still install dependencies if they are not already available.

## Important safety rule

This crawler must **never** bypass a paywall or automate an institutional-login browser session.

Allowed full-text sources may include:

- PDFs that you personally place in `data/local_pdfs/`
- Crossref text-and-data-mining links, when available and permitted
- In `oa-test`, public Crossref `link` entries with PDF, XML, plain-text, or HTML content types
- In `oa-test`, public OpenAlex landing-page, PDF, location PDF, and `open_access.oa_url` links used only as full-text URL resolvers
- DOI redirects to public article pages, without browser automation or paywall bypass
- Publisher TDM APIs, only when you explicitly configure valid API keys or tokens
- Other full-text URLs that are explicitly permitted

Not allowed:

- Browser scraping behind a login
- Cookie reuse
- Selenium login automation
- Paywall bypass tools
- Downloading papers from sources you are not allowed to use

## 1. What the pipeline does

The crawler works like an assembly line. Each step prepares cleaner information for the next step.

The revised order is:

```text
metadata collection
→ DOI merge
→ original research filtering
→ PSC relevance screening
→ full-text retrieval
→ text dataset building
→ topic/method classification
→ Excel export
```

In plain language:

1. **Metadata collection**: searches public metadata sources such as Crossref and OpenAlex using the configured journals and keywords.
2. **DOI merge**: combines duplicate records that refer to the same paper, using the DOI as the main identifier.
3. **Original research filtering**: removes records that look like reviews, editorials, corrections, news, or other non-original-research items.
4. **PSC relevance screening**: checks whether each remaining paper appears directly related to perovskite solar cells.
5. **Full-text retrieval**: in `fulltext` mode only, tries permitted full-text sources. In safer modes, papers remain metadata-only.
6. **Text dataset building**: creates a saved dataset for classification. This dataset chooses the best available text for each paper, usually full text first, then abstract, then title.
7. **Topic/method classification**: applies the category rules in `config/classification_rules.yaml` to the saved text dataset.
8. **Excel export**: writes a multi-sheet workbook for review. If Excel libraries are unavailable, it writes a folder of CSV files instead.

The important idea is that classification is no longer mixed into the early metadata steps. The crawler first prepares the best available text, then classifies that prepared text.

## 2. Why classification happens after full-text retrieval

Topic and method labels are more reliable when the classifier has enough useful text.

A title alone may say only that a paper is about PSCs. An abstract may mention the main result. Full text may include the actual methods, measurements, stability tests, simulations, or interface treatments.

That is why the pipeline now does this:

1. Try to collect and clean the paper metadata.
2. Try to retrieve permitted full text when the selected mode allows it.
3. Build a text dataset with the best available text for each paper.
4. Run topic/method classification on that dataset.

This means:

- A paper with retrieved full text can be classified from fuller evidence.
- A metadata-only paper can still be classified from its abstract or title.
- The saved text dataset can be reused later without re-running Crossref, OpenAlex, or full-text retrieval.
- If you change the classification rules, you can use `reclassify-only` mode to refresh labels quickly.

The exported Excel workbook does **not** include the full `classification_text` body by default because it can be very long. Instead, the workbook includes a `Text_Dataset_Index` sheet that points to the saved dataset and records which text source was used.

## 3. How to run oa-test mode

Use `oa-test` first. It is the smallest and safest end-to-end run.

Run:

```bash
python src/main.py --mode oa-test
```

What this mode uses:

- `config/journals_seed_oa_test.csv`
- `config/keywords_oa_test.yaml`
- A small open-access-oriented journal and keyword set
- A default start date of `2024-01-01`, unless you provide another date

What to expect:

- The terminal prints progress messages.
- Public metadata APIs may be contacted.
- Public full-text candidates from Crossref, OpenAlex, DOI redirects, and supported open article pages are tried in safe order: PDF, XML/plain text, then HTML.
- Retrieved public OA-test text is saved under `data/full_text/` using a DOI-safe filename; records with extracted text below 500 characters are logged as `text_too_short`.
- `--test` caps live OA-test keywords to 2 and metadata records to 12 by default, disables polite API sleep, and uses shorter API/retrieval timeouts so smoke tests finish promptly; override with `PSC_CRAWLER_OA_TEST_KEYWORD_LIMIT`, `PSC_CRAWLER_OA_TEST_RECORD_LIMIT`, `PSC_CRAWLER_OA_TEST_API_SLEEP_SECONDS`, `PSC_CRAWLER_OA_TEST_API_TIMEOUT_SECONDS`, and `PSC_CRAWLER_OA_TEST_TIMEOUT_SECONDS` if needed.
- Checkpoint CSV files are written under a timestamped folder in `output/`.
- API errors, if any, are written to `logs/api_errors.csv`.
- Results are written as `results.xlsx` if Excel dependencies are installed, or as CSV fallback files if they are not.

Optional shorter run:

```bash
python src/main.py --mode oa-test --max-pages 1 --per-page 10
```

If Codex cloud blocks public API access, use the offline fixture mode to validate the pipeline structure without network calls:

```bash
python -m src.main --mode oa-test --test --offline-fixture --output output/oa_test_fixture.xlsx
```

Offline fixture mode reads metadata from `tests/fixtures/oa_test_metadata.csv` and text files from `tests/fixtures/oa_test_full_text/`. It does not call Crossref, OpenAlex, DOI, or article websites.

## 4. How to run metadata-only mode

Use `metadata-only` for cloud-safe scheduled or manual runs.

Run:

```bash
python src/main.py --mode metadata-only
```

This mode:

- Collects metadata.
- Merges records by DOI.
- Screens for original research and PSC relevance.
- Builds a metadata/abstract/title-based text dataset.
- Runs topic/method classification on the available text.
- Exports the Excel workbook or CSV fallback.
- Does **not** retrieve full text.

For a shorter test run, use:

```bash
python src/main.py --mode metadata-only --max-pages 1 --per-page 10
```

Use this mode when you want a safe run in a cloud environment or GitHub Actions.

## 5. How to run fulltext mode

Use `fulltext` only on a local PC or institutional server where you have configured permitted sources.

Before running it:

1. Copy `.env.example` to `.env` if you need environment settings.
2. Place any PDFs you are allowed to use into `data/local_pdfs/`.
3. Review `config/retrieval_config.yaml`.
4. Add only API keys, tokens, folders, or URLs that you are permitted to use.
5. Confirm that your setup does not bypass paywalls or institutional-login rules.

Run:

```bash
python src/main.py --mode fulltext
```

This mode follows the same pipeline as `metadata-only`, but it also attempts permitted full-text retrieval before building the text dataset and classifying papers.

If full text cannot be retrieved, records can still appear as metadata-only, manual-access-needed, or retrieval-error records depending on what happened.

## 6. How to run reclassify-only mode

Use `reclassify-only` when you already have a saved text dataset and only want to refresh topic/method labels.

This is useful after you edit `config/classification_rules.yaml`.

Run:

```bash
python -m src.main --mode reclassify-only \
  --dataset data/datasets/psc_text_dataset.csv \
  --classification-rules config/classification_rules.yaml \
  --output output/reclassified_results.xlsx
```

This mode:

- Does **not** call Crossref.
- Does **not** call OpenAlex.
- Does **not** retrieve full text.
- Does **not** modify saved full-text files.
- Reads the existing text dataset.
- Applies the selected classification rules.
- Exports a fresh workbook or CSV fallback.

If you see an error saying `--dataset is required`, add the `--dataset` option and point it to the saved dataset CSV.

## 7. How to add new topic/method categories in `config/classification_rules.yaml`

Topic and method labels are controlled by `config/classification_rules.yaml`. You usually do **not** need to edit Python code to add categories.

Open the file in a text editor. It has two main sections:

- `topic_categories`: what the paper is about
- `method_categories`: what methods, measurements, or simulations the paper uses

A category has:

- A category name
- A short description
- A list of keywords to search for in the prepared classification text

Example topic category:

```yaml
topic_categories:
  Interface/SAM:
    description: Interface engineering and self-assembled monolayer related papers
    keywords:
      - self-assembled monolayer
      - SAM
      - buried interface
```

Example method category:

```yaml
method_categories:
  EQE:
    description: External quantum efficiency or spectral response
    keywords:
      - EQE
      - external quantum efficiency
      - IPCE
```

Tips for non-programmers:

- Keep spaces at the beginning of lines exactly like the existing examples.
- Put each keyword on its own line after `- `.
- Use clear phrases that actually appear in paper titles, abstracts, or full text.
- After changing the file, run `reclassify-only` mode if you only want to update labels.
- If you changed keywords or journals for searching new papers, run `oa-test`, `metadata-only`, or `fulltext` instead.

## 8. How to read the Excel output sheets

The output is either:

- An Excel workbook, usually named `results.xlsx`, or
- A folder of CSV files if Excel dependencies are not installed

The workbook sheets are:

- `Master_All`: all exported records, without the long `classification_text` body.
- `Direct_PSC_All`: records screened as directly related to PSCs.
- `Text_Dataset_Index`: a lightweight index of the saved text dataset. It includes DOI, title, journal, retrieval status, full-text path, whether text was available, and which text source was used.
- `Topic_Method_Classified`: the main topic/method classification view. Use this sheet to review `topic_category`, `core_method`, keyword hits, and classification status.
- `FullText_Retrieved`: records where permitted full text was retrieved.
- `Metadata_Only`: records kept with metadata, abstract, or title only.
- `Manual_Access_Needed`: records that may require manual checking or access outside the crawler.
- `Manual_Check`: records that need a human relevance decision.
- `Excluded`: records filtered out as non-original-research or irrelevant.
- `Retrieval_Log`: what happened during full-text retrieval attempts.
- `Classification_Log`: classification status, messages, and errors for each record.
- `Keyword_Config`: keyword settings used for the run.
- `Keyword_Update_Log`: incremental/backfill decisions for keywords.
- `Field_Discovery_Journals`: journals found during OpenAlex field discovery.
- `Coverage_Check`: coverage information from metadata sources.
- `DOI_Issues`: missing, duplicate, or unusual DOI records.
- `Pipeline_Counts`: auditable count table for each pipeline step, including input, output, removed, and notes.

Recommended review order:

1. Start with `Topic_Method_Classified` to review labels.
2. Check `Direct_PSC_All` for the main PSC paper set.
3. Check `Manual_Check` for records needing human decisions.
4. Check `Classification_Log` if labels look missing or unexpected.
5. Check `Retrieval_Log` if full-text retrieval did not behave as expected.
6. Check `DOI_Issues` before doing final counts or statistics.
7. Check `Pipeline_Counts` to audit count consistency across merge, screening, retrieval, dataset, and classification steps.

## 9. Troubleshooting common errors

### `python` is not recognized

Python is not on your PATH.

Try this on Windows:

```bash
py src/main.py --mode oa-test
```

If that works, you can use `py` instead of `python`. If it does not work, reinstall Python and select **Add Python to PATH**.

### `ModuleNotFoundError`

The dependencies may not be installed in your current environment.

Run:

```bash
pip install -r requirements.txt
```

Also make sure your virtual environment is activated.

### No Excel file appears

If `pandas` or `openpyxl` is not installed, the project writes CSV fallback files instead of an Excel workbook.

Run:

```bash
pip install -r requirements.txt
```

Then run the crawler again.

### The run is slow

The crawler waits politely between public API requests. This is intentional.

For a shorter test, run:

```bash
python src/main.py --mode oa-test --max-pages 1 --per-page 10
```

### API errors appear

Check:

```text
logs/api_errors.csv
```

Public APIs can have temporary outages, rate limits, or incomplete records. Checkpoint files in `output/` can help you see how far the run got.

### Codex web network troubleshooting

Codex cloud may block agent internet access by default. If you see this error:

```text
Tunnel connection failed: 403 Forbidden
```

enable agent internet access in the Codex environment settings. The required allowlist domains are:

- `api.crossref.org`
- `api.openalex.org`
- `doi.org`
- `www.nature.com`
- `www.science.org`
- `advanced.onlinelibrary.wiley.com`

If internet access cannot be enabled, use offline fixture mode:

```bash
python -m src.main --mode oa-test --test --offline-fixture --output output/oa_test_fixture.xlsx
```

Offline fixture mode validates the pipeline structure, including merge, screening, fixture full-text loading, text dataset building, classification, and export. It does **not** test real Crossref, OpenAlex, DOI, publisher, or article-website access. Run real API and full-text tests locally if Codex cloud network access remains blocked.

### Fulltext mode does not download a paper

This can be normal. The crawler only uses permitted sources. It will not bypass paywalls or automate institutional login access.

Check:

- `Retrieval_Log`
- `Manual_Access_Needed`
- `Metadata_Only`
- `config/retrieval_config.yaml`
- PDFs you placed in `data/local_pdfs/`

### Labels are missing or wrong

Check:

- `Topic_Method_Classified`
- `Classification_Log`
- `Text_Dataset_Index`
- `config/classification_rules.yaml`

If you edited classification rules, run `reclassify-only` mode to refresh labels without re-running the whole crawler.

### `--dataset is required`

You ran `reclassify-only` without telling the program where the saved dataset is.

Use:

```bash
python -m src.main --mode reclassify-only \
  --dataset data/datasets/psc_text_dataset.csv \
  --classification-rules config/classification_rules.yaml \
  --output output/reclassified_results.xlsx
```

## How to add search keywords

Open `config/keywords.yaml` for normal `metadata-only` and `fulltext` runs.

For `oa-test`, edit `config/keywords_oa_test.yaml` only if you intentionally want to change the small test set.

Each keyword has:

- `keyword`: the search phrase
- `enabled`: whether to use it
- `first_seen_date`: when this keyword was added
- `last_run_date`: the most recent completed run for that keyword

Rules:

- Existing keywords should run incrementally from their `last_run_date`.
- Newly added keywords should backfill from `2020-01-01`.

Example:

```yaml
- keyword: perovskite solar cell
  enabled: true
  first_seen_date: 2026-05-13
  last_run_date:
```

Leave `last_run_date` blank for a new keyword.

## API checkpoints and error logs

Each run creates a timestamped folder under `output/`. During metadata crawling, the crawler saves checkpoint CSV files after each journal and after each OpenAlex keyword discovery step. This makes it easier to inspect partial progress if a public API fails.

All Crossref and OpenAlex request errors are appended to `logs/api_errors.csv`. This file is local runtime output and should not be committed.

The crawler waits politely between API requests. To slow it down further, set `PSC_CRAWLER_API_SLEEP_SECONDS` in your `.env` or shell environment.

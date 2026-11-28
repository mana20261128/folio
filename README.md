---
title: Folio
emoji: 📄
colorFrom: yellow
colorTo: gray
sdk: docker
app_port: 7860
pinned: false
---

# Folio

Folio is a small shared search engine for PDF files. Drop in typed or scanned documents, in English or Thai, and search the pages. Results show the file name, the page number, a highlighted snippet, and the PDF opened on that page.

Everyone who opens the app uses the same library. There are no accounts.

## Stack

- **API:** Python, FastAPI, Uvicorn
- **Index:** SQLite FTS5 with the trigram tokenizer, so search is ready as soon as a file finishes indexing
- **PDFs:** pypdf for the text layer, pypdfium2 to render scanned pages, Tesseract (`tha+eng`) for OCR
- **Covers:** Pillow draws a cover for a text-only first page. A page with pictures or color keeps a render of that page
- **UI:** one static page, no build step
- **Jobs:** a single background worker, so OCR does not block the page
- **Optional persistence:** Hugging Face dataset repo via `huggingface_hub`

## How search works

Each page is stored in an FTS5 table tokenized as overlapping 3-character sequences (`tokenize='trigram case_sensitive 0'`). That index is what makes a query instant, and it is why Thai works: Thai words are not separated by spaces, so a normal word index would miss a phrase in the middle of a sentence.

- A Thai (or mixed) term matches any substring. `เทพมหา` matches inside `กรุงเทพมหานคร`.
- An English term matches a whole word, so `house` does not match `lighthouse`. Case does not matter.
- Several words must all appear. A page that repeats the word ranks above a page that mentions it once.
- Queries shorter than 3 characters cannot use the trigram index. Those fall back to a direct scan, which is fine at the size of this library.

Pages with a real text layer are indexed from that layer. A page with almost no letters is rendered and passed to Tesseract with Thai and English together. The library shows which pages were scanned.

## Covers

Each library card shows the first page when that page has a picture, color, or drawn artwork. A plain text page — including a scan that is only black type on white — gets a generated cover instead: a soft gradient, a small motif picked from the subject, the title, and a few keywords. The same file always produces the same cover, and nothing is downloaded to make it. Pillow draws it with Inter and Noto Sans Thai, and Thai vowels are shaped with HarfBuzz.

The rendered first page stays on the card until the text has been read. On startup, Folio fills in covers for text-only files that are already in the library. Those images are stored with the other thumbnails and follow the same dataset sync, including removal when a file is deleted.

Opening a file does not rely on the phone's PDF viewer. Folio renders each page to a cached WebP and scrolls those images, jumping to the page that matched a search. The original file stays one tap away. Page images are cached on disk only and are not uploaded with the library.

## Accounts

Visitors can search and open documents. Members sign up, verify their email, then add files into a group and delete only their own. Admins also manage people, groups, the sign-in log, and view counts. The built-in group Other / อื่นๆ cannot be deleted; removing another group moves its files there. Users, groups, the log, and the counts live in `library.db`, so the same dataset sync keeps them.

| Variable | Purpose |
| --- | --- |
| `ADMIN_EMAILS` | Comma-separated addresses that become admins after they verify |
| `GAS_MAIL_URL` | Google Apps Script relay. A full URL such as `https://script.google.com/macros/s/XXX/exec?key=SECRET`. Tried first |
| `BREVO_API_KEY` | Brevo, used only when the relay URL is unset. Brevo's IP allowlist blocks Render, so leave this empty there |
| `RESEND_API_KEY` | Resend, used when the relay and Brevo are unset |
| `EMAIL_FROM` | From address for Brevo and Resend |
| `EMAIL_FROM_NAME` | From name, also sent to the relay as `name` |
| `PUBLIC_BASE_URL` | Links in email. Defaults to `https://folio-vtav.onrender.com` |
| `DEV_MODE` | Set to `1` to include verification links in API responses. Leave unset in production |

Folio posts JSON to `GAS_MAIL_URL` with `Content-Type: text/plain;charset=utf-8` and follows the Apps Script redirect. The relay succeeds only when the body is `ok`. Failures are logged with the key stripped from the URL. The same address cannot be mailed again for 60 seconds, and the relay stops after 100 messages in a UTC day (Gmail's rough daily limit) with a short message on screen.

If no provider is set, Folio still runs. The link is not returned by the API. An admin marks the account verified from the admin panel. Set `DEV_MODE=1` only on a private machine when you need the link in the signup response. Logs keep a shortened token and the user id, never the full secret.

Account, group, password, and role changes are pushed to the dataset within a few seconds. Page views and the sign-in log share a push about every 90 seconds. A waiting push is sent when the process receives SIGTERM.

## Limits

These protect a free host. Change them with environment variables if you need to.

| Limit | Default |
| --- | --- |
| File size | 50 MB |
| Pages per PDF | 100 |
| Files in the library | 200 |
| Total stored bytes | 500 MB |
| PDFs taken from one shared folder | 30 |

Password-protected PDFs are refused. Google Docs, Sheets, and Slides links are refused; share the PDF itself.

## Run locally

You need Python 3.11+ and Tesseract with English and Thai data.

```bash
# Debian / Ubuntu
sudo apt-get install tesseract-ocr tesseract-ocr-eng tesseract-ocr-tha fonts-noto-core

python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt

pytest
uvicorn app.main:create_app --factory --host 0.0.0.0 --port 7860
```

Open http://127.0.0.1:7860. The library is stored in `./data` (override with `DATA_DIR`).

`fonts-noto-core` is only needed to generate the test PDFs. Generated covers use the OFL fonts shipped in `app/fonts` (Inter and Noto Sans Thai).

### Docker

```bash
docker build -t folio .
docker run --rm -p 7860:7860 folio
```

The container listens on port 7860, which is what Hugging Face Spaces expects.

## Deploy to Hugging Face Spaces

This is free. The free CPU tier does not ask for a credit card. Do not pick a GPU or any paid hardware.

The Space will sleep when nobody is using it. Without the optional dataset sync below, the disk is wiped when it sleeps or rebuilds, and the library starts empty again.

### 1. Create the Space

1. Sign in at [huggingface.co](https://huggingface.co). New accounts are free.
2. Go to **New Space**.
3. Choose a name, for example `folio`.
4. Set **SDK** to **Docker**. Do not select Gradio or Streamlit.
5. Set **Hardware** to **CPU basic** (the free option).
6. Create the Space. You can leave it public or private. A private Space is still free; the people you want to share the library with need access to the Space.

### 2. Push this project

Hugging Face gives the Space a git remote. From the Space page, copy the clone command, then put this project on that repo. `Dockerfile` and this `README.md` must stay at the root of the Space. The README front matter (`sdk: docker`, `app_port: 7860`) is how Spaces knows how to run the container.

```bash
git clone https://huggingface.co/spaces/YOUR_NAME/folio
cd folio
# copy this project in, including Dockerfile, README.md, app/, and static/
git add .
git commit -m "Add Folio"
git push
```

Or, from this project, point `origin` at the Space and push.

The first build takes a few minutes. Tesseract and the Thai language data are installed inside the image. When the build is green, open the Space URL. The app is the only process, and it listens on port 7860.

### 3. Optional: keep the library across restarts

Free Spaces have an ephemeral disk. To keep the PDFs and the SQLite index:

1. Create a **dataset** repo, for example `YOUR_NAME/folio-library`. Private is a good idea, because the dataset will contain the PDFs. You can create it yourself under **New Dataset**, or let Folio create it on startup if the token below is allowed to create repos.
2. Create a write token: **Settings → Access Tokens → Create new token**, role **Write**. A fine-grained token also works if it can read and write that dataset.
3. In the Space, open **Settings → Secrets** and add:
   - Name: `HF_TOKEN`
   - Value: the token you just created
4. In **Settings → Variables** add:
   - Name: `DATASET_REPO`
   - Value: `YOUR_NAME/folio-library` (the dataset id, not a URL)
5. Restart the Space (the **Factory reboot** / restart control on the Space page, or push an empty commit). Changing a secret restarts it as well.

On startup Folio downloads that dataset into `/data`, then drops any PDF or thumbnail the index does not mention so a deleted file cannot reappear. After each upload or delete it waits a few seconds, vacuums SQLite so the database shrinks, and uploads the shelf. The same commit deletes dataset files under `pdfs/` and `thumbs/` that are no longer on disk. If the token or the repo is missing, this is skipped and the app still runs.

Do not put the token in the Dockerfile or the README. Spaces secrets are the only place it should live.

## Environment variables

| Variable | Required | Default | Purpose |
| --- | --- | --- | --- |
| `DATA_DIR` | no | `/data` in Docker, `./data` locally | Where the SQLite file and PDFs are stored |
| `HF_TOKEN` | no | empty | Write token for the persistence dataset. Also set `DATASET_REPO`. |
| `DATASET_REPO` | no | empty | Dataset id, such as `YOUR_NAME/folio-library` |
| `MAX_UPLOAD_BYTES` | no | `52428800` | Per-file cap |
| `MAX_TOTAL_BYTES` | no | `524288000` | Cap for the whole library |
| `MAX_PAGES` | no | `100` | Pages read from one PDF |
| `MAX_FILES` | no | `200` | Files kept in the library |
| `MAX_FOLDER_FILES` | no | `30` | PDFs imported from one shared folder |
| `MIN_TEXT_CHARS` | no | `20` | Pages with fewer letters than this are OCR'd |
| `OCR_SCALE` | no | `3` | Render scale for scanned pages. Higher is slower and more accurate. |
| `PORT` | no | `7860` | Documented for hosts that set it. The Docker command listens on 7860. |

`HF_TOKEN` and `DATASET_REPO` must both be set or persistence stays off.

## Adding files

- Drag and drop, or browse. Several PDFs at once is fine.
- Paste a public **anyone with the link** URL from Google Drive or OneDrive.
  - Drive file: `https://drive.google.com/file/d/FILE_ID/view?usp=sharing` becomes `https://drive.google.com/uc?export=download&id=FILE_ID`.
  - Drive folder: the public folder view is listed and PDFs inside it are downloaded.
  - OneDrive / 1drv.ms / SharePoint file: the sharing URL is encoded as Microsoft's `u!` token and downloaded from `https://api.onedrive.com/v1.0/shares/{token}/root/content`.
  - OneDrive folder links (`1drv.ms/f/…` or `/:f:/`) use the shares API children list.
- A `resourcekey` on a Drive URL is kept. Newer “anyone with the link” files need it.
- Other websites are refused, including redirects off the known Drive and OneDrive hosts.

Indexing status is per file: queued, downloading, reading text, OCR (with the page number), indexing, ready, or failed. OCR runs in the background. Search only returns files that are ready.

## Removing files

The header switches the interface between English and Thai. The choice is remembered in the browser. If you have not chosen yet, Folio follows the browser language when it is English or Thai, and uses English otherwise.

Open Library. Each file has a Delete button. Check the boxes to select several, then Delete N files asks once and removes the whole batch. Filter by name, then Delete all matching, to clear every file whose name contains that text. Search results have Delete file on each card, and Delete these files for every file in the current results.

A batch is one request. Files, page text, and the stored PDFs are removed together, and the optional dataset sync runs once for that batch. A file that is still being read is cancelled and is not put back when the worker finishes.

## Tests

```bash
pytest
```

The suite builds its own fixtures (it does not download sample PDFs):

- Text-layer PDFs, including Thai with no spaces between words
- A scanned English PDF and a scanned Thai PDF (images only, then OCR)
- Ranking, snippets, whole-word English matches, and HTML escaping in snippets
- Google Drive and OneDrive share links converted to direct-download URLs, including the Drive confirm token and a mocked download
- Rejected hosts, oversized uploads, files that are not PDFs, password-protected PDFs, and delete

OCR tests need the `eng` and `tha` Tesseract languages. Text-layer tests also need Noto Sans and Noto Sans Thai to draw the fixtures (`fonts-noto-core` on Ubuntu).

## Known limitations

- Without `HF_TOKEN` and `DATASET_REPO`, a free Space forgets the library when it sleeps or rebuilds.
- OCR is slow on the free CPU, and it misreads blurry scans, handwriting, stamps, and tight multi-column layouts. Thai tone marks are the usual failure. The snippet is the OCR text, not a perfect transcript.
- A page that already has a short text layer (20 characters or more) is not OCR'd, even if the rest of the page is a picture.
- English search is whole words. Thai search is substrings of any length; terms under 3 characters skip the trigram index and scan the stored pages.
- Trigram indexes are larger than word indexes. The file caps above keep that in check.
- Password-protected PDFs, Google Docs/Sheets/Slides, and non-PDF downloads are rejected.
- Drive folder listing uses the public embedded folder page, so the folder must be shared as anyone with the link. Very large folders are cut at 30 PDFs.
- OneDrive personal links (`1drv.ms`, `onedrive.live.com`) are the ones this was built for. SharePoint / OneDrive for Business uses the same sharing API and is best-effort; some tenant links still require a sign-in and will fail with a clear error.
- One library, no accounts. Anyone who can open the app can upload, search, and delete.
- The in-app PDF viewer uses the browser’s viewer and `#page=`. Chrome and Firefox jump to the page. Safari sometimes opens on page 1; the “Open PDF” link is the fallback.
- Sync to the dataset is debounced a few seconds and is not a multi-user lock. Two Spaces pointed at one dataset can overwrite each other.

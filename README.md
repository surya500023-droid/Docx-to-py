# SPYRO • CodeClean AI

**CodeClean AI** is a Telegram bot that extracts existing Python source code from AI-chat DOCX documents using Gemini. It does not generate new code and never executes extracted code.

## Features

- `/start`, `/help`, `/about`, `/cancel`
- DOCX validation and size limit (default 8 MB)
- Reads paragraphs and Word tables
- Gemini structured extraction; handles no-code and ambiguous multi-program documents
- Syntax validation with Python AST (does not prove code is safe or correct)
- Filename sanitization, including avoiding `.py.py`
- Per-user session state, session expiration, temporary-file cleanup
- Long polling; no webhook required
- Branded output: **SPYRO • CodeClean AI**

## Gemini model

The configured model is `gemini-3.1-flash-lite`. Google currently lists this model in official Gemini API documentation. Model availability and project-level access may change; change `GEMINI_MODEL` using the environment variable or config section if needed.

Official model/pricing documentation: https://ai.google.dev/gemini-api/docs/pricing

## Requirements

- Python 3.10+ (recommended Python 3.11/3.12)
- Telegram bot token from BotFather
- Gemini API key from Google AI Studio
- A host that permits a continuously running Python process and outbound HTTPS connections

## Install and run locally

```bash
python -m venv .venv
# Linux/macOS:
source .venv/bin/activate
# Windows:
# .venv\Scripts\activate
python -m pip install --upgrade pip
pip install -r requirements.txt
cp .env.example .env
```

Edit `.env` with your secrets. `.env` is ignored by Git. Load it with your shell or a dotenv loader. This project deliberately avoids an additional dotenv dependency; examples:

Linux/macOS:
```bash
export TELEGRAM_BOT_TOKEN="your-token"
export GEMINI_API_KEY="your-key"
python bot.py
```

Windows PowerShell:
```powershell
$env:TELEGRAM_BOT_TOKEN="your-token"
$env:GEMINI_API_KEY="your-key"
python bot.py
```

You can also edit the clearly marked placeholders at the top of `bot.py` for personal testing, but environment variables are preferred.

## Termux (Android)

```bash
pkg update && pkg upgrade
pkg install python git
mkdir -p ~/CodeClean_AI
cd ~/CodeClean_AI
# Put project files here (download ZIP and extract, or clone your repository)
python -m pip install --upgrade pip
pip install -r requirements.txt
export TELEGRAM_BOT_TOKEN="YOUR_BOT_TOKEN"
export GEMINI_API_KEY="YOUR_GEMINI_KEY"
python bot.py
```

To keep the process running while Termux is open, you can use `tmux` (`pkg install tmux`) or a Termux wake-lock (`pkg install termux-api`, then `termux-wake-lock`, if Termux:API is installed). Android battery optimization may stop background processes; this is not a guaranteed 24/7 host.

## GitHub

1. Create a new repository (e.g. `CodeClean-AI`) on GitHub.
2. In your project folder, check that `.env` is not staged. The included `.gitignore` excludes it.
3. Commit and push:

```bash
git init
git add .
git status  # verify no secrets or user documents are listed
git commit -m "Initial SPYRO CodeClean AI bot"
git branch -M main
git remote add origin https://github.com/YOUR_USERNAME/CodeClean-AI.git
git push -u origin main
```

Never commit bot tokens, Gemini API keys, uploaded DOCX files, or extracted scripts.

## Deploying to a persistent-worker host

The `Procfile` uses:
```text
worker: python bot.py
```

Deployment steps (provider wording may differ):
1. Connect/import the GitHub repository.
2. Choose a Python runtime (3.11 or 3.12 recommended).
3. Install command: `pip install -r requirements.txt`.
4. Start command: `python bot.py` (or the Procfile worker command).
5. Add environment variables `TELEGRAM_BOT_TOKEN`, `GEMINI_API_KEY`; optionally `GEMINI_MODEL`, `MAX_DOCX_BYTES`, `MAX_DOC_TEXT_CHARS`, `SESSION_TTL_SECONDS`, `GEMINI_TIMEOUT_SECONDS`.
6. Deploy and view logs. Logs do not print API keys or document content.

**Hosting note:** A free service is not guaranteed to remain free, offer persistent workers, or provide 24/7 uptime. Some free platforms sleep, terminate workers, restrict outbound networking, or require a paid worker tier. Confirm the host supports a persistent process and Telegram long polling before deploying. Do not use a platform that only serves short-lived web requests without a worker.

For Bot-Hosting.net or another provider, use its Python worker/bot service if supported, upload/connect the repository, set the environment variables in its dashboard, install requirements, and set the startup command to `python bot.py`. Provider menus/quotas can change; follow its current dashboard instructions. This project is portable to any compatible Python persistent worker.

## Troubleshooting

- **Missing token/key:** set `TELEGRAM_BOT_TOKEN` and `GEMINI_API_KEY`; restart the process.
- **Telegram token invalid:** regenerate/check token with BotFather; don't paste it into public logs.
- **Gemini 403/permission:** verify API key, Gemini API access, model availability, and project configuration.
- **Quota / 429:** wait for quota reset or review the Google AI Studio rate-limit page.
- **Model not found:** check current model list/documentation and set `GEMINI_MODEL` to a supported model.
- **Timeout:** try a smaller document; timeout defaults to 90 seconds.
- **DOCX corrupt / empty:** resave in Microsoft Word/LibreOffice and retry.
- **No code / ambiguous multiple programs:** the extractor intentionally refuses to invent code or guess between equally plausible scripts.
- **Syntax validation failed:** extraction is not sent as ready; review the source document manually.
- **Bot doesn't stay running:** host must support a persistent worker; check its sleep/idle policy, restart policy, and logs.

## Limits and security

- Default upload cap: 8 MB (configurable via `MAX_DOCX_BYTES`).
- Extracted text cap: 180,000 characters (configurable).
- Temporary files are private per processing session and cleaned after success, cancellation, or expiry.
- Python AST parsing only checks syntax. **It is not a security review.** Never execute untrusted extracted scripts without independent review.
- Document text is sent to the Gemini API for extraction. Do not upload sensitive documents unless you are comfortable sending their contents to Google's API under the applicable account/service terms.

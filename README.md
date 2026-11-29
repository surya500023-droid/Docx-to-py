# CodeClean AI Telegram Bot

A Python Telegram bot that accepts a DOCX conversation, extracts likely Python code blocks, asks for an output filename, and sends a `.py` file.

## Security
The bot token previously pasted into chat must be revoked using @BotFather. Create a fresh token and add it only as the `TELEGRAM_BOT_TOKEN` environment variable in your host. Never commit `.env` or paste the token into source code.

## Deploy on Render
1. Upload this project to a private GitHub repository.
2. In Render, create a **Background Worker** from that repository.
3. Build command: `pip install -r requirements.txt`
4. Start command: `python bot.py`
5. Add environment variable `TELEGRAM_BOT_TOKEN` with your newly generated token.
6. Deploy.

`render.yaml` is included as a blueprint. Choose a worker service, not a web service: this bot uses Telegram long polling and does not need a public web URL.

## Run locally
```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# Linux/macOS/Termux: source .venv/bin/activate
pip install -r requirements.txt
export TELEGRAM_BOT_TOKEN="YOUR_NEW_TOKEN"
python bot.py
```

## Flow
`/start` → upload `.docx` → bot extracts code → enter filename → receive `.py`.

## Important limitations
- Works best when code is in fenced Markdown blocks such as ```python.
- For unfenced content it uses syntax heuristics, which can miss code or include non-code text. Always review before running.
- It merges detected blocks in document order and labels boundaries.
- Temporary per-user state is held in process memory. Use Redis/database if deploying multiple workers or requiring durable sessions.
- No LLM is used; extraction is deterministic and does not guarantee perfect cleanup for every transcript.

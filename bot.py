import logging
import os
import re
from io import BytesIO
from pathlib import Path

from docx import Document
from telegram import Update
from telegram.ext import (
    Application, CommandHandler, MessageHandler, ContextTypes,
    ConversationHandler, filters,
)

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
WAITING_DOCX, WAITING_FILENAME = range(2)
MAX_FILE_BYTES = 20 * 1024 * 1024

logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    level=logging.INFO,
)
log = logging.getLogger("codeclean")

# Per-user temporary state. For a single-process personal bot this is sufficient.
# For multiple workers, use Redis/database-backed state instead.
USER_DATA = {}


def extract_docx_text(data: bytes) -> str:
    doc = Document(BytesIO(data))
    chunks = []
    for paragraph in doc.paragraphs:
        if paragraph.text:
            chunks.append(paragraph.text)
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                if cell.text:
                    chunks.append(cell.text)
    return "\n".join(chunks)


def looks_like_python(code: str) -> bool:
    lines = [line.strip() for line in code.splitlines() if line.strip()]
    if not lines:
        return False
    patterns = (
        r"^import\s+", r"^from\s+\S+\s+import\s+", r"^def\s+\w+\s*\(",
        r"^async\s+def\s+", r"^class\s+\w+", r"^if\s+__name__\s*==",
        r"^(if|elif|else|for|while|try|except|finally|with)\b.*:",
        r"^(return|pass|break|continue)\b", r"^print\s*\(",
        r"^@\w+", r"^[A-Za-z_]\w*\s*=",
    )
    score = 0
    for line in lines:
        if any(re.search(p, line) for p in patterns):
            score += 2
        if re.match(r"^[A-Za-z_]\w*(\.[A-Za-z_]\w*)*\([^)]*\)\s*$", line):
            score += 1
        if re.match(r"^(here is|here's|hope this|let me know|this code)", line, re.I):
            score -= 3
    return score >= 2


def extract_python_blocks(text: str) -> list[str]:
    # Prefer explicitly fenced Python blocks.
    fenced = re.findall(r"```([^\n`]*)\n([\s\S]*?)```", text)
    blocks = []
    for language, body in fenced:
        lang = language.strip().lower()
        body = body.strip()
        if body and (lang in {"python", "py", "python3"} or (not lang and looks_like_python(body))):
            blocks.append(body)

    # Fallback for DOCX exports where code fences are missing.
    if not blocks:
        lines = text.replace("\r", "").splitlines()
        current = []

        def flush():
            nonlocal current
            if current:
                candidate = "\n".join(current).strip()
                if looks_like_python(candidate):
                    blocks.append(candidate)
                current = []

        for line in lines:
            stripped = line.strip()
            codeish = (
                not stripped
                or re.match(r"^(import\s+|from\s+\S+\s+import\s+|def\s+|async\s+def\s+|class\s+|if\s+__name__|if\s+.+:|elif\s+.+:|else\s*:|for\s+.+:|while\s+.+:|try\s*:|except\b|with\s+.+:|return\b|print\s*\(|@|#)", stripped)
                or line.startswith(("    ", "\t"))
                or re.match(r"^[A-Za-z_]\w*\s*=", stripped)
            )
            if codeish:
                current.append(line)
            else:
                flush()
        flush()

    # Exact duplicate blocks are usually accidental repeated assistant output.
    unique = []
    seen = set()
    for block in blocks:
        block = block.strip()
        if block and block not in seen:
            unique.append(block)
            seen.add(block)
    return unique


def safe_filename(raw: str) -> str:
    name = Path(raw.strip()).name
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", name)
    name = name.strip("._")
    if not name:
        name = "cleaned_code"
    if not name.lower().endswith(".py"):
        name += ".py"
    return name[:100]


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    USER_DATA.pop(update.effective_user.id, None)
    await update.message.reply_text(
        "✨ *Welcome to CodeClean AI*\n\n"
        "I convert AI chat DOCX files into clean Python `.py` files.\n\n"
        "📤 Send me your `.docx` document to begin.\n"
        "I’ll extract code, remove surrounding chat messages, and prepare a downloadable file.",
        parse_mode="Markdown",
    )
    return WAITING_DOCX


async def receive_docx(update: Update, context: ContextTypes.DEFAULT_TYPE):
    doc = update.message.document
    if not doc:
        await update.message.reply_text("Please send a DOCX document as a file.")
        return WAITING_DOCX
    if not doc.file_name or not doc.file_name.lower().endswith(".docx"):
        await update.message.reply_text("❌ Only `.docx` files are supported. Please try again.", parse_mode="Markdown")
        return WAITING_DOCX
    if doc.file_size and doc.file_size > MAX_FILE_BYTES:
        await update.message.reply_text("❌ File is too large. Maximum allowed size is 20 MB.")
        return WAITING_DOCX

    progress = await update.message.reply_text("🚀 *STARTING...*\n\n▫️ Receiving your document", parse_mode="Markdown")
    try:
        tg_file = await context.bot.get_file(doc.file_id)
        buffer = BytesIO()
        await tg_file.download_to_memory(out=buffer)
        data = buffer.getvalue()

        await progress.edit_text("📥 *UPLOAD COMPLETE*\n\n✅ DOCX received\n⏳ Reading document...", parse_mode="Markdown")
        text = extract_docx_text(data)
        if not text.strip():
            await progress.edit_text("⚠️ I couldn't find readable text in this DOCX. Please try another file.")
            return WAITING_DOCX

        await progress.edit_text("⚙️ *PROCESSING*\n\n✅ Document loaded\n✅ Scanning code blocks\n⏳ Cleaning AI conversation...", parse_mode="Markdown")
        blocks = extract_python_blocks(text)
        if not blocks:
            await progress.edit_text(
                "⚠️ *No Python code detected*\n\nTry a DOCX where code is inside a ` ```python ` block, then send it again.",
                parse_mode="Markdown",
            )
            return WAITING_DOCX

        USER_DATA[update.effective_user.id] = {"blocks": blocks}
        await progress.edit_text(
            f"✨ *EXTRACTION COMPLETE*\n\n"
            f"✅ Found {len(blocks)} Python code block(s)\n"
            f"✅ Removed surrounding conversation text\n"
            f"✅ Ready for filename\n\n"
            f"📝 Now send the output filename, for example:\n`my_project.py`",
            parse_mode="Markdown",
        )
        return WAITING_FILENAME
    except Exception:
        log.exception("DOCX processing failed")
        await progress.edit_text("❌ Something went wrong while reading this DOCX. Please try a fresh DOCX file.")
        return WAITING_DOCX


async def receive_filename(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    state = USER_DATA.get(user_id)
    if not state:
        await update.message.reply_text("Please send your DOCX file first. Use /start to begin.")
        return WAITING_DOCX

    filename = safe_filename(update.message.text or "cleaned_code.py")
    blocks = state["blocks"]
    code = "\n\n# -------- extracted code block --------\n\n".join(blocks).rstrip() + "\n"

    progress = await update.message.reply_text(
        "🎨 *PREPARING YOUR OUTPUT*\n\n"
        "▰▰▰▰▱ 80%\n"
        "⏳ Building Python file...",
        parse_mode="Markdown",
    )
    output = BytesIO(code.encode("utf-8"))
    output.name = filename
    await progress.edit_text(
        "🎉 *100% COMPLETE*\n\n"
        "✅ Code cleaned\n"
        "✅ Filename applied\n"
        "✅ Python file generated\n\n"
        "📦 Sending your file...",
        parse_mode="Markdown",
    )
    await update.message.reply_document(
        document=output,
        filename=filename,
        caption=f"🐍 *{filename}*\n\nYour cleaned Python file is ready.",
        parse_mode="Markdown",
    )
    USER_DATA.pop(user_id, None)
    await update.message.reply_text("Done! Send another DOCX whenever you’re ready. 🔄")


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    USER_DATA.pop(update.effective_user.id, None)
    await update.message.reply_text("Cancelled. Send /start whenever you want to begin again.")
    return ConversationHandler.END


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "How to use:\n1. Send /start\n2. Upload a .docx file\n3. Send the output filename\n4. Receive your .py file\n\nCommands: /start, /help, /cancel"
    )


def main():
    if not TOKEN:
        raise RuntimeError("Set TELEGRAM_BOT_TOKEN in your hosting environment.")
    app = Application.builder().token(TOKEN).build()
    conversation = ConversationHandler(
        entry_points=[CommandHandler("start", start)],
        states={
            WAITING_DOCX: [MessageHandler(filters.Document.ALL, receive_docx)],
            WAITING_FILENAME: [MessageHandler(filters.TEXT & ~filters.COMMAND, receive_filename)],
        },
        fallbacks=[CommandHandler("cancel", cancel), CommandHandler("start", start)],
        allow_reentry=True,
    )
    app.add_handler(conversation)
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("cancel", cancel))
    log.info("CodeClean Telegram bot starting...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()

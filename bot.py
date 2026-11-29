"""
CodeClean AI — SPYRO edition
DOCX conversation -> Python code extractor (never executes extracted code).
"""
from __future__ import annotations

import asyncio
import ast
import json
import logging
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any

from docx import Document
from docx.oxml.table import CT_Tbl
from docx.oxml.text.paragraph import CT_P
from docx.table import Table
from docx.text.paragraph import Paragraph
from docx.opc.exceptions import PackageNotFoundError
from google import genai
from google.genai import types
from telegram import Update
from telegram.constants import ChatAction
from telegram.ext import (
    Application, CommandHandler, MessageHandler, ContextTypes, ConversationHandler,
    filters,
)

# ===================== EASY CONFIGURATION =====================
TELEGRAM_BOT_TOKEN = "8775345502:AAENY5OAlqgqFMk7MBOfkjJRfAEvqoUIGGM"
GEMINI_API_KEY = "AQ.Ab8RN6Ly6W-JUw6PNcsj1lxknBruOUDZrlU23YeIqhMM4AigTQ"
GEMINI_MODEL = "gemini-3.1-flash-lite"  # Officially listed by Google as available.
# Environment variables override the placeholders above.
# ===========================================================

BOT_BRAND = "SPYRO • CodeClean AI"
MAX_DOCX_BYTES = int(os.getenv("MAX_DOCX_BYTES", str(8 * 1024 * 1024)))
MAX_DOC_TEXT_CHARS = int(os.getenv("MAX_DOC_TEXT_CHARS", "180000"))
SESSION_TTL_SECONDS = int(os.getenv("SESSION_TTL_SECONDS", "900"))
GEMINI_TIMEOUT_SECONDS = int(os.getenv("GEMINI_TIMEOUT_SECONDS", "90"))
WAITING_FILENAME = 1

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("codeclean_ai")

# Per-user state, guarded by a lock. Each state owns a private TemporaryDirectory.
sessions: dict[int, dict[str, Any]] = {}
sessions_lock = asyncio.Lock()


def get_config() -> tuple[str, str, str]:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip() or TELEGRAM_BOT_TOKEN.strip()
    key = os.getenv("GEMINI_API_KEY", "").strip() or GEMINI_API_KEY.strip()
    model = os.getenv("GEMINI_MODEL", "").strip() or GEMINI_MODEL.strip()
    if token == "PASTE_YOUR_TELEGRAM_BOT_TOKEN_HERE" or not token:
        raise RuntimeError("Set TELEGRAM_BOT_TOKEN in environment or bot.py config.")
    if key == "PASTE_YOUR_GEMINI_API_KEY_HERE" or not key:
        raise RuntimeError("Set GEMINI_API_KEY in environment or bot.py config.")
    return token, key, model


def sanitize_filename(user_text: str) -> str:
    """Return a safe basename with exactly one .py suffix."""
    name = Path(user_text.strip()).name
    name = re.sub(r"\.py$", "", name, flags=re.IGNORECASE)
    name = re.sub(r"[^\w.-]+", "_", name, flags=re.UNICODE).strip(" ._-")
    name = name[:80].strip(" ._-")
    if not name:
        name = "extracted_code"
    if name in {".", ".."}:
        name = "extracted_code"
    return name + ".py"


def docx_to_text(path: Path) -> str:
    """Read document paragraphs and table cells, preserving their textual order by sections."""
    doc = Document(str(path))
    chunks: list[str] = []
    table_index = 0
    # Traverse the body in source order so tables and paragraphs aren't reordered.
    for child in doc.element.body.iterchildren():
        if isinstance(child, CT_P):
            paragraph = Paragraph(child, doc)
            text = paragraph.text.strip()
            if text:
                chunks.append(text)
        elif isinstance(child, CT_Tbl):
            table_index += 1
            table = Table(child, doc)
            chunks.append(f"\n[TABLE {table_index}]")
            for row in table.rows:
                cells = [cell.text.strip().replace("\n", " / ") for cell in row.cells]
                if any(cells):
                    chunks.append(" | ".join(cells))
    return "\n\n".join(chunks).strip()


EXTRACTION_PROMPT = """You are CodeClean AI, a conservative Python SOURCE CODE EXTRACTOR, not a code generator.
Extract source code that already exists in the supplied document text.

Rules:
- Identify actual Python source code. Ignore explanations, greetings, headings, instructions, installation notes and unrelated discussion.
- Remove Markdown code fences and surrounding prose.
- Preserve imports, functions, classes, comments, indentation, strings, logic, and the source's order.
- Keep related code sections together in order.
- Do not invent missing functions, variables, code, or imports. Do not repair, optimize, or rewrite code.
- Do not convert pseudocode into Python.
- If there are multiple unrelated Python programs, prefer the complete program that is clearly the final intended solution.
- If multiple unrelated programs are equally plausible, return status "ambiguous" and ask for clarification in the message.
- If there is no meaningful Python source, return status "no_code".
- Output only a JSON object matching this schema:
  {"status":"ok"|"no_code"|"ambiguous","code":"extracted Python source or empty","message":"short clarification if ambiguous/no code"}
- The JSON code string must contain only source code, without markdown fences or explanations.
Document text follows:
"""


def gemini_extract_sync(api_key: str, model: str, document_text: str) -> dict[str, str]:
    client = genai.Client(api_key=api_key)
    prompt = EXTRACTION_PROMPT + document_text
    response = client.models.generate_content(
        model=model,
        contents=prompt,
        config=types.GenerateContentConfig(
            temperature=0,
            response_mime_type="application/json",
            response_schema={
                "type": "OBJECT",
                "properties": {
                    "status": {"type": "STRING", "enum": ["ok", "no_code", "ambiguous"]},
                    "code": {"type": "STRING"},
                    "message": {"type": "STRING"},
                },
                "required": ["status", "code", "message"],
            },
        ),
    )
    raw = (response.text or "").strip()
    if not raw:
        raise RuntimeError("Gemini returned an empty response.")
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError("Gemini returned an unreadable extraction response.") from exc
    return {
        "status": str(parsed.get("status", "no_code")),
        "code": str(parsed.get("code", "")),
        "message": str(parsed.get("message", "")),
    }


def remove_fences(code: str) -> str:
    code = code.strip()
    # Remove one outer markdown fence only; do not alter source contents otherwise.
    match = re.fullmatch(r"```(?:python|py)?\s*\n(.*?)\n```", code, flags=re.IGNORECASE | re.DOTALL)
    if match:
        return match.group(1).strip()
    return code


def validate_python(code: str) -> None:
    if not code.strip():
        raise ValueError("Gemini returned no code.")
    ast.parse(code, filename="extracted.py")


async def cleanup_session(user_id: int) -> None:
    async with sessions_lock:
        old = sessions.pop(user_id, None)
    if old:
        task = old.get("expiry_task")
        if task and task is not asyncio.current_task():
            task.cancel()
        td = old.get("tempdir")
        if td:
            td.cleanup()


async def expire_session(user_id: int, timestamp: float) -> None:
    try:
        await asyncio.sleep(SESSION_TTL_SECONDS)
        async with sessions_lock:
            current = sessions.get(user_id)
            if current and current.get("created") == timestamp:
                sessions.pop(user_id, None)
                tempdir = current.get("tempdir")
            else:
                tempdir = None
        if tempdir:
            tempdir.cleanup()
    except asyncio.CancelledError:
        return


async def put_session(user_id: int, data: dict[str, Any]) -> None:
    await cleanup_session(user_id)
    created = time.time()
    data["created"] = created
    data["expiry_task"] = asyncio.create_task(expire_session(user_id, created))
    async with sessions_lock:
        sessions[user_id] = data


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await cleanup_session(update.effective_user.id)
    await update.message.reply_text(
        f"👋 Welcome to *{BOT_BRAND}*\\n\\n"
        "I extract usable Python code from AI-chat DOCX documents and send it as a `.py` file.\\n\\n"
        "📎 Upload a `.docx` conversation document to begin.\\n"
        "I do not run extracted code. Syntax checks are not security checks.\\n\\n"
        "Use /help for details or /cancel to stop.",
        parse_mode="Markdown",
    )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        f"🧹 *{BOT_BRAND} — Help*\\n\\n"
        "1. Send a DOCX containing AI responses/conversations.\\n"
        "2. I read paragraphs and tables, then Gemini extracts source Python.\\n"
        "3. I check syntax (without executing the code).\\n"
        "4. Enter a filename and receive the `.py` document.\\n\\n"
        "Accepted: DOCX only. Maximum file size: "
        f"{MAX_DOCX_BYTES // (1024 * 1024)} MB.\\n"
        "Use /cancel to cancel, /about for details.",
        parse_mode="Markdown",
    )


async def about(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        "✨ *SPYRO presents CodeClean AI*\\n"
        "A DOCX-to-Python source extraction utility powered by Gemini. "
        "It extracts existing code; it is not a code generator or code execution service.",
        parse_mode="Markdown",
    )


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await cleanup_session(update.effective_user.id)
    await update.message.reply_text("🛑 Operation cancelled. Send another DOCX whenever you're ready.")
    return ConversationHandler.END


async def handle_docx(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    user_id = update.effective_user.id
    doc = update.message.document
    if not doc:
        return ConversationHandler.END
    filename = doc.file_name or ""
    mime = doc.mime_type or ""
    if not filename.lower().endswith(".docx") or (
        mime and mime not in {"application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                              "application/octet-stream"}
    ):
        await update.message.reply_text("❌ Please upload a Microsoft Word `.docx` document.", parse_mode="Markdown")
        return ConversationHandler.END
    if doc.file_size and doc.file_size > MAX_DOCX_BYTES:
        await update.message.reply_text(f"❌ File too large. Limit: {MAX_DOCX_BYTES // (1024 * 1024)} MB.")
        return ConversationHandler.END

    await cleanup_session(user_id)
    status_msg = await update.message.reply_text("📥 Receiving your document…")
    tempdir = tempfile.TemporaryDirectory(prefix=f"spyro_codeclean_{user_id}_")
    root = Path(tempdir.name)
    doc_path = root / "source.docx"
    try:
        await status_msg.edit_text("📥 Downloading document…")
        telegram_file = await doc.get_file()
        await telegram_file.download_to_drive(custom_path=str(doc_path))
        if doc_path.stat().st_size > MAX_DOCX_BYTES:
            raise ValueError("File exceeded the configured size limit after download.")

        await status_msg.edit_text("📄 Reading DOCX paragraphs and tables…")
        try:
            document_text = docx_to_text(doc_path)
        except (PackageNotFoundError, Exception) as exc:
            # PackageNotFoundError and malformed/invalid DOCX are handled as user errors.
            raise ValueError("This DOCX appears corrupted or cannot be opened.") from exc
        if not document_text:
            raise ValueError("The DOCX is empty or contains no readable text.")
        if len(document_text) > MAX_DOC_TEXT_CHARS:
            raise ValueError(
                f"Document text is too large ({len(document_text):,} characters). "
                f"Limit is {MAX_DOC_TEXT_CHARS:,} characters."
            )

        await status_msg.edit_text("🔍 Identifying Python source…")
        await status_msg.edit_text("🤖 Gemini is analyzing the document…")
        api_key = os.getenv("GEMINI_API_KEY", "").strip() or GEMINI_API_KEY.strip()
        model = os.getenv("GEMINI_MODEL", "").strip() or GEMINI_MODEL.strip()
        if not api_key or api_key == "PASTE_YOUR_GEMINI_API_KEY_HERE":
            raise RuntimeError("Gemini API key is not configured.")
        try:
            result = await asyncio.wait_for(
                asyncio.to_thread(gemini_extract_sync, api_key, model, document_text),
                timeout=GEMINI_TIMEOUT_SECONDS,
            )
        except asyncio.TimeoutError as exc:
            raise RuntimeError("Gemini request timed out. Please try again later.") from exc

        if result["status"] == "ambiguous":
            msg = result["message"] or "I found multiple unrelated programs and cannot confidently choose one."
            await status_msg.edit_text("⚠️ " + msg + "\nPlease upload a document containing the intended final solution, or clarify the target code.")
            tempdir.cleanup()
            return ConversationHandler.END
        if result["status"] != "ok":
            await status_msg.edit_text("❌ No usable Python code was found in this DOCX.")
            tempdir.cleanup()
            return ConversationHandler.END

        code = remove_fences(result["code"])
        try:
            validate_python(code)
        except SyntaxError as exc:
            await status_msg.edit_text(
                "⚠️ Gemini extracted code, but Python syntax validation failed. "
                f"Line {exc.lineno or '?'}: {exc.msg}. I will not report it as ready. "
                "Please try a clearer DOCX or manually review the code."
            )
            tempdir.cleanup()
            return ConversationHandler.END

        code_path = root / "extracted.py"
        code_path.write_text(code.rstrip() + "\n", encoding="utf-8")
        await put_session(user_id, {"tempdir": tempdir, "code_path": code_path, "status_message_id": status_msg.message_id})
        await status_msg.edit_text(
            "✅ *Code extracted and syntax-checked.*\\n\\n"
            "What filename would you like for your Python file?\\n"
            "Example: `my_script` or `my_script.py`\\n\\n"
            "⚠️ Syntax validation does not guarantee safety or correctness. I never execute extracted code.",
            parse_mode="Markdown",
        )
        return WAITING_FILENAME

    except ValueError as exc:
        await status_msg.edit_text(f"❌ {exc}")
    except Exception as exc:
        # Avoid leaking exception details (which may contain request or secret material).
        logger.exception("Document processing failed for user %s", user_id)
        message = "Gemini/API error. Please retry later."
        lowered = str(exc).lower()
        if "quota" in lowered or "429" in lowered or "rate" in lowered:
            message = "Gemini quota or rate limit reached. Please wait and try again."
        elif "403" in lowered or "permission" in lowered or "api key" in lowered:
            message = "Gemini API access/configuration error. Check your API key and model access."
        elif "timeout" in lowered:
            message = "The request timed out. Please retry with a smaller document."
        await status_msg.edit_text(f"❌ {message}")
    finally:
        if user_id not in sessions:
            tempdir.cleanup()
    return ConversationHandler.END


async def handle_filename(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    user_id = update.effective_user.id
    async with sessions_lock:
        session = sessions.get(user_id)
    if not session:
        await update.message.reply_text("⌛ Your session expired. Please upload the DOCX again.")
        return ConversationHandler.END
    filename = sanitize_filename(update.message.text or "")
    code_path: Path = session["code_path"]
    if not code_path.exists():
        await cleanup_session(user_id)
        await update.message.reply_text("❌ Temporary extracted code is no longer available. Upload the DOCX again.")
        return ConversationHandler.END
    try:
        await update.message.chat.send_action(ChatAction.UPLOAD_DOCUMENT)
        with code_path.open("rb") as stream:
            await update.message.reply_document(
                document=stream,
                filename=filename,
                caption=f"🐍 Extracted Python code • {BOT_BRAND}",
            )
        await update.message.reply_text(f"🎉 Done! Your file `{filename}` is ready.\\n\\n✨ Made with SPYRO.", parse_mode="Markdown")
    except Exception:
        logger.exception("Failed sending generated file to user %s", user_id)
        await update.message.reply_text("❌ I couldn't send the file. Please try again or upload your DOCX again.")
    finally:
        await cleanup_session(user_id)
    return ConversationHandler.END


async def fallback_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text("📎 Please upload a DOCX document, or use /help for instructions.")


async def post_init(application: Application) -> None:
    # Keep privacy mode as default; no need to read group chat messages.
    logger.info("%s starting; configured Gemini model: %s", BOT_BRAND, os.getenv("GEMINI_MODEL", GEMINI_MODEL))


def main() -> None:
    token, _, _ = get_config()
    application = Application.builder().token(token).post_init(post_init).build()
    conversation = ConversationHandler(
        entry_points=[MessageHandler(filters.Document.ALL, handle_docx)],
        states={WAITING_FILENAME: [MessageHandler(filters.TEXT & ~filters.COMMAND, handle_filename)]},
        fallbacks=[CommandHandler("cancel", cancel)],
        allow_reentry=True,
        per_user=True,
        per_chat=True,
    )
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("help", help_command))
    application.add_handler(CommandHandler("about", about))
    application.add_handler(CommandHandler("cancel", cancel))
    application.add_handler(conversation)
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, fallback_text))
    logger.info("Starting %s with long polling", BOT_BRAND)
    application.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=False)


if __name__ == "__main__":
    main()


import os
import re
import sys
import asyncio
import logging
import tempfile
import shutil
import zipfile

from collections import defaultdict
from telegram import Update
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

# =====================================
# CONFIGURATION
# =====================================

BOT_TOKEN = os.getenv("BOT_TOKEN")

MAX_APK_SIZE = 20 * 1024 * 1024
MAX_BATCH_APKS = 25
BATCH_WAIT_SECONDS = 5

# =====================================
# LOGGING
# =====================================

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s"
)

logger = logging.getLogger(__name__)

# =====================================
# USER QUEUE
# =====================================

user_queues = defaultdict(list)
user_tasks = {}
user_locks = defaultdict(asyncio.Lock)

# =====================================
# FIREBASE DATABASE URL
# =====================================

FIREBASE_PATTERN = re.compile(
    rb"https?://[a-zA-Z0-9-]+"
    rb"(?:\.[a-zA-Z0-9-]+)*"
    rb"\.(?:firebaseio\.com|firebasedatabase\.app)"
    rb"/?",
    re.IGNORECASE
)


# =====================================
# EXTRACT URLS
# =====================================

def extract_urls(data):

    results = set()

    for encoding in ("utf-8", "utf-16le"):

        try:
            text = data.decode(
                encoding,
                errors="ignore"
            ).encode("utf-8")

        except Exception:
            continue

        for match in FIREBASE_PATTERN.findall(text):

            url = match.decode(
                "utf-8",
                errors="ignore"
            ).rstrip("/")

            results.add(url)

    return results


# =====================================
# SCAN APK
# =====================================

def scan_apk(apk_path):

    urls = set()

    if not zipfile.is_zipfile(apk_path):
        raise ValueError("Invalid APK file")

    with zipfile.ZipFile(apk_path, "r") as apk:

        allowed_files = {
            "AndroidManifest.xml",
            "resources.arsc"
        }

        for info in apk.infolist():

            if info.filename not in allowed_files:
                continue

            if info.file_size > 15 * 1024 * 1024:
                continue

            with apk.open(info) as source:

                data = source.read(
                    15 * 1024 * 1024 + 1
                )

            if len(data) > 15 * 1024 * 1024:
                continue

            urls.update(extract_urls(data))

    return urls


# =====================================
# START
# =====================================

async def start(update, context):

    await update.message.reply_text(
        "🔥 FIREBASE URL EXTRACTOR\n\n"
        "Send multiple authorized APK files.\n\n"
        "Features:\n"
        "• Automatic APK scanning\n"
        "• Firebase Database URLs only\n"
        "• Duplicate removal\n"
        "• Combined TXT report\n\n"
        "Upload APKs and wait 5 seconds "
        "after your last upload.\n\n"
        "Commands:\n"
        "/start - Start bot\n"
        "/status - Pending APK count\n"
        "/cancel - Cancel current batch"
    )


# =====================================
# STATUS
# =====================================

async def status(update, context):

    user_id = update.effective_user.id

    async with user_locks[user_id]:
        count = len(user_queues[user_id])

    await update.message.reply_text(
        f"📦 Pending APKs: {count}"
    )


# =====================================
# CANCEL
# =====================================

async def cancel(update, context):

    user_id = update.effective_user.id

    async with user_locks[user_id]:

        task = user_tasks.get(user_id)

        if task and not task.done():
            task.cancel()

        batch = user_queues.pop(user_id, [])
        user_tasks.pop(user_id, None)

    for item in batch:
        shutil.rmtree(
            item["directory"],
            ignore_errors=True
        )

    await update.message.reply_text(
        "🗑 Batch cancelled and temporary files cleared."
    )


# =====================================
# PROCESS BATCH
# =====================================

async def process_batch(user_id, context):

    batch = []

    try:

        await asyncio.sleep(BATCH_WAIT_SECONDS)

        async with user_locks[user_id]:

            batch = user_queues.pop(user_id, [])

            if not batch:
                return

            user_tasks.pop(user_id, None)

        chat_id = batch[0]["chat_id"]

        await context.bot.send_message(
            chat_id=chat_id,
            text=(
                "🔍 Scanning APK batch...\n"
                f"Total APKs: {len(batch)}"
            )
        )

        all_urls = set()
        successful = 0
        failed = 0

        for item in batch:

            try:

                urls = await asyncio.to_thread(
                    scan_apk,
                    item["path"]
                )

                all_urls.update(urls)
                successful += 1

            except Exception:

                failed += 1

                logger.exception(
                    "Failed APK: %s",
                    item["name"]
                )

        output_dir = tempfile.mkdtemp(
            prefix="firebase_result_"
        )

        output_path = os.path.join(
            output_dir,
            "firebase_urls.txt"
        )

        try:

            with open(
                output_path,
                "w",
                encoding="utf-8"
            ) as file:

                file.write(
                    "FIREBASE DATABASE URL REPORT\n"
                )

                file.write("=" * 40 + "\n\n")

                file.write(
                    f"Total APKs: {len(batch)}\n"
                )

                file.write(
                    f"Successful: {successful}\n"
                )

                file.write(
                    f"Failed: {failed}\n"
                )

                file.write(
                    f"Unique URLs: {len(all_urls)}\n\n"
                )

                file.write(
                    "FIREBASE DATABASE URLS\n"
                )

                file.write("=" * 40 + "\n\n")

                for index, url in enumerate(
                    sorted(all_urls),
                    1
                ):

                    file.write(
                        f"{index}. {url}\n"
                    )

                if not all_urls:
                    file.write(
                        "No Firebase Database URLs found.\n"
                    )

            with open(output_path, "rb") as result:

                await context.bot.send_document(
                    chat_id=chat_id,
                    document=result,
                    filename="firebase_urls.txt",
                    caption=(
                        "✅ BATCH SCAN COMPLETED\n\n"
                        f"Total APKs: {len(batch)}\n"
                        f"Successful: {successful}\n"
                        f"Failed: {failed}\n"
                        f"Unique URLs: {len(all_urls)}"
                    )
                )

        finally:

            shutil.rmtree(
                output_dir,
                ignore_errors=True
            )

    except asyncio.CancelledError:

        logger.info(
            "Batch cancelled for user %s",
            user_id
        )

        raise

    except Exception:

        logger.exception("Batch processing error")

        await context.bot.send_message(
            chat_id=user_id,
            text="❌ Batch processing failed."
        )

    finally:

        for item in batch:

            shutil.rmtree(
                item["directory"],
                ignore_errors=True
            )


# =====================================
# RECEIVE APK AUTOMATICALLY
# =====================================

async def receive_apk(update, context):

    user_id = update.effective_user.id
    chat_id = update.effective_chat.id
    document = update.message.document

    if not document:
        return

    filename = document.file_name or ""

    if not filename.lower().endswith(".apk"):

        await update.message.reply_text(
            "❌ Only APK files are accepted."
        )

        return

    if (
        document.file_size is None
        or document.file_size > MAX_APK_SIZE
    ):

        await update.message.reply_text(
            "❌ APK must be under 20 MB."
        )

        return

    temp_dir = tempfile.mkdtemp(
        prefix="firebase_apk_"
    )

    apk_path = os.path.join(
        temp_dir,
        "uploaded.apk"
    )

    try:

        telegram_file = await context.bot.get_file(
            document.file_id
        )

        await telegram_file.download_to_drive(
            custom_path=apk_path
        )

        if not zipfile.is_zipfile(apk_path):
            raise ValueError("Invalid APK archive")

        async with user_locks[user_id]:

            if len(user_queues[user_id]) >= MAX_BATCH_APKS:

                raise ValueError(
                    "Maximum 25 APKs per batch"
                )

            user_queues[user_id].append({
                "path": apk_path,
                "directory": temp_dir,
                "name": filename,
                "chat_id": chat_id
            })

            count = len(user_queues[user_id])

            old_task = user_tasks.get(user_id)

            if old_task and not old_task.done():
                old_task.cancel()

            user_tasks[user_id] = (
                context.application.create_task(
                    process_batch(user_id, context)
                )
            )

        await update.message.reply_text(
            f"✅ APK received: {filename}\n\n"
            f"📦 Total APKs: {count}\n"
            f"⏳ Automatic batch scanning starts "
            f"{BATCH_WAIT_SECONDS} seconds after "
            f"the last upload."
        )

    except Exception as error:

        shutil.rmtree(
            temp_dir,
            ignore_errors=True
        )

        logger.exception("APK upload failed")

        await update.message.reply_text(
            f"❌ Upload failed: {error}"
        )


# =====================================
# MAIN APPLICATION
# =====================================

def main():

    if not BOT_TOKEN:
        raise RuntimeError(
            "BOT_TOKEN environment variable is missing"
        )

    app = (
        Application.builder()
        .token(BOT_TOKEN)
        .build()
    )

    app.add_handler(
        CommandHandler("start", start)
    )

    app.add_handler(
        CommandHandler("status", status)
    )

    app.add_handler(
        CommandHandler("cancel", cancel)
    )

    app.add_handler(
        MessageHandler(
            filters.Document.ALL,
            receive_apk
        )
    )

    logger.info(
        "Firebase URL Extractor starting..."
    )

    # Explicit event loop for Python 3.12
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    try:

        app.run_polling(
            drop_pending_updates=True,
            close_loop=False
        )

    finally:

        pending = asyncio.all_tasks(loop)

        for task in pending:
            task.cancel()

        if pending:
            loop.run_until_complete(
                asyncio.gather(
                    *pending,
                    return_exceptions=True
                )
            )

        loop.close()


if __name__ == "__main__":
    main()

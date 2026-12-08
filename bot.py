import html
import logging
import os
from typing import Any

from dotenv import load_dotenv
from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import Application, CommandHandler, ContextTypes

from db import Database
from scraper import JOB_TYPE_MAP, LinkedInScraper

load_dotenv()

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
DEFAULT_LOCATION = os.getenv("DEFAULT_LOCATION", "Indonesia")
CACHE_TTL_MINUTES = int(os.getenv("CACHE_TTL_MINUTES", "45"))
ALERT_INTERVAL_MINUTES = int(os.getenv("ALERT_INTERVAL_MINUTES", "60"))
DB_PATH = os.getenv("DB_PATH", "jobs_bot.db")

db = Database(DB_PATH)
scraper = LinkedInScraper()


def parse_query_args(args: list[str]) -> tuple[str, str, str]:
    raw = " ".join(args).strip()
    parts = [p.strip() for p in raw.split("|")]
    query = parts[0] if parts else ""
    location = DEFAULT_LOCATION
    job_type = ""

    if len(parts) == 2:
        if parts[1].lower() in JOB_TYPE_MAP:
            job_type = parts[1].lower()
        elif parts[1]:
            location = parts[1]
    elif len(parts) >= 3:
        if parts[1]:
            location = parts[1]
        if parts[2].lower() in JOB_TYPE_MAP:
            job_type = parts[2].lower()

    return query, location, job_type


def format_jobs(jobs: list[dict[str, Any]], header: str) -> str:
    if not jobs:
        return f"{header}\n\nNo jobs found."
    lines = [f"<b>{html.escape(header)}</b>\n"]
    for i, job in enumerate(jobs[:10], start=1):
        title = html.escape(job["title"])
        company = html.escape(job["company"])
        location = html.escape(job["location"])
        posted = f" ({html.escape(job['posted'])})" if job.get("posted") else ""
        link = html.escape(job["link"])
        lines.append(f"{i}. <a href=\"{link}\">{title}</a>\n   {company} — {location}{posted}")
    return "\n\n".join(lines)


async def get_jobs_cached(query: str, location: str, job_type: str = "") -> tuple[list[dict[str, Any]], bool]:
    """Returns (jobs, from_cache)."""
    cache_key = f"linkedin:{query.lower()}:{location.lower()}:{job_type.lower()}"
    cached = db.get_cached_jobs(cache_key, CACHE_TTL_MINUTES)
    if cached is not None:
        return cached, True

    jobs = await scraper.search(query, location, limit=10, job_type=job_type)
    db.set_cached_jobs(cache_key, jobs)
    return jobs, False


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text = (
        "<b>LinkedIn Job Bot</b>\n\n"
        "Search jobs on-demand or subscribe to automatic alerts:\n"
        "• /search &lt;query&gt; — Instant search\n"
        "• /search &lt;query&gt; | &lt;location&gt; | &lt;type&gt; — Filter by location &amp; type (fulltime, parttime, contract, intern)\n"
        "• /subscribe &lt;query&gt; — Get notified of new jobs\n"
        "• /list — View your active subscriptions\n"
        "• /unsubscribe &lt;id&gt; — Remove a subscription\n"
        "• /help — Show this message"
    )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


async def search_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query, location, job_type = parse_query_args(context.args)
    if not query:
        await update.message.reply_text("Usage: /search <query> (e.g. /search business analyst | Jakarta | fulltime)")
        return

    type_label = f" [{job_type}]" if job_type else ""
    msg = await update.message.reply_text(f"Searching LinkedIn for '{query}' in {location}{type_label}...")
    try:
        jobs, from_cache = await get_jobs_cached(query, location, job_type)
        tag = " (cached)" if from_cache else ""
        text = format_jobs(jobs, f"Results for '{query}' in {location}{type_label}{tag}")
        await msg.edit_text(text, parse_mode=ParseMode.HTML, disable_web_page_preview=True)
    except Exception as exc:
        logger.exception("Search failed")
        await msg.edit_text(f"Search failed: {exc}")


async def subscribe_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query, location, job_type = parse_query_args(context.args)
    if not query:
        await update.message.reply_text("Usage: /subscribe <query> (e.g. /subscribe business analyst | parttime)")
        return

    user_id = update.effective_user.id
    created, sub_id = db.add_subscription(user_id, query, location, job_type)
    type_label = f" [{job_type}]" if job_type else ""
    if not created:
        await update.message.reply_text(
            f"You're already subscribed to '{query}' in {location}{type_label} (ID: {sub_id})."
        )
        return

    await update.message.reply_text(
        f"Subscribed! (ID: {sub_id}) — '{query}' in {location}{type_label}.\n"
        f"I'll check every {ALERT_INTERVAL_MINUTES} minutes and send you new matches."
    )


async def list_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    subs = db.list_subscriptions(update.effective_user.id)
    if not subs:
        await update.message.reply_text("You have no active subscriptions. Use /subscribe <query> to add one.")
        return

    lines = ["<b>Your Subscriptions:</b>"]
    for sub in subs:
        jt = f" [{html.escape(sub['job_type'])}]" if sub["job_type"] else ""
        lines.append(f"• <code>{sub['id']}</code>: {html.escape(sub['query'])} ({html.escape(sub['location'])}){jt}")
    lines.append("\nUse /unsubscribe &lt;id&gt; to remove one.")
    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)


async def unsubscribe_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text("Usage: /unsubscribe <id> (see /list for IDs)")
        return

    sub_id = int(context.args[0])
    removed = db.remove_subscription(update.effective_user.id, sub_id)
    if removed:
        await update.message.reply_text(f"Removed subscription {sub_id}.")
    else:
        await update.message.reply_text(f"Subscription {sub_id} not found.")


async def check_subscriptions_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    subs = db.get_all_subscriptions()
    if not subs:
        return

    logger.info("Checking %d subscriptions...", len(subs))
    for sub in subs:
        try:
            job_type = sub["job_type"]
            jobs, _ = await get_jobs_cached(sub["query"], sub["location"], job_type)
            new_jobs = db.filter_and_mark_seen(sub["id"], jobs)
            if new_jobs:
                type_label = f" [{job_type}]" if job_type else ""
                text = format_jobs(
                    new_jobs,
                    f"New jobs for '{sub['query']}' in {sub['location']}{type_label}",
                )
                await context.bot.send_message(
                    chat_id=sub["user_id"],
                    text=text,
                    parse_mode=ParseMode.HTML,
                    disable_web_page_preview=True,
                )
        except Exception as exc:
            logger.warning("Failed checking sub %s: %s", sub["id"], exc)


def main() -> None:
    if not BOT_TOKEN:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is not set in .env")

    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("help", start_cmd))
    app.add_handler(CommandHandler("search", search_cmd))
    app.add_handler(CommandHandler("subscribe", subscribe_cmd))
    app.add_handler(CommandHandler("list", list_cmd))
    app.add_handler(CommandHandler("unsubscribe", unsubscribe_cmd))

    app.job_queue.run_repeating(
        check_subscriptions_job,
        interval=ALERT_INTERVAL_MINUTES * 60,
        first=30,
    )

    logger.info("Bot started.")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()


import html
import logging
import os
from typing import Any

from dotenv import load_dotenv
from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import Application, CommandHandler, ContextTypes

from db import Database
from scraper import JOB_TYPE_MAP, TIME_RANGE_MAP, WORK_TYPE_MAP, LinkedInScraper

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


def parse_query_args(args: list[str]) -> tuple[str, str, str, str, str]:
    raw = " ".join(args).strip()
    parts = [p.strip() for p in raw.split("|") if p.strip()]
    if not parts:
        return "", DEFAULT_LOCATION, "", "", ""

    query = parts[0]
    location = DEFAULT_LOCATION
    job_type = ""
    work_type = ""
    time_range = ""

    for token in parts[1:]:
        low = token.lower()
        if low in JOB_TYPE_MAP:
            job_type = low
        elif low in WORK_TYPE_MAP:
            work_type = low
        elif low in TIME_RANGE_MAP:
            time_range = low
        else:
            location = token

    return query, location, job_type, work_type, time_range


def format_filter_tags(job_type: str, work_type: str, time_range: str) -> str:
    tags = [t for t in (job_type, work_type, time_range) if t]
    return f" [{', '.join(tags)}]" if tags else ""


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


async def get_jobs_cached(
    query: str,
    location: str,
    job_type: str = "",
    work_type: str = "",
    time_range: str = "",
) -> tuple[list[dict[str, Any]], bool, str]:
    """Returns (jobs, from_cache, source)."""
    cache_key = f"linkedin:{query.lower()}:{location.lower()}:{job_type.lower()}:{work_type.lower()}:{time_range.lower()}"
    cached = db.get_cached_jobs(cache_key, CACHE_TTL_MINUTES)
    if cached is not None:
        return cached, True, "LinkedIn"

    try:
        jobs = await scraper.search(
            query, location, limit=10, job_type=job_type, work_type=work_type, time_range=time_range
        )
        db.set_cached_jobs(cache_key, jobs)
        return jobs, False, "LinkedIn"
    except Exception as exc:
        logger.warning("LinkedIn failed (%s), falling back to Glints", exc)
        try:
            jobs = await scraper.search_glints(query, limit=10)
            return jobs, False, "Glints (fallback)"
        except Exception as glints_exc:
            raise RuntimeError(f"LinkedIn: {exc} | Glints: {glints_exc}") from glints_exc


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text = (
        "<b>LinkedIn Job Bot</b>\n\n"
        "Search jobs on-demand or subscribe to automatic alerts:\n"
        "• /search &lt;query&gt; — Instant search\n"
        "• /search &lt;query&gt; | &lt;location&gt; | &lt;filters&gt; — Filters: fulltime, parttime, contract, intern, remote, hybrid, onsite, 24h, 7d\n"
        "• /subscribe &lt;query&gt; — Get notified of new jobs\n"
        "• /list — View your active subscriptions\n"
        "• /unsubscribe &lt;id&gt; — Remove a subscription\n"
        "• /stats — Bot usage stats\n"
        "• /help — Show this message"
    )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


async def search_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query, location, job_type, work_type, time_range = parse_query_args(context.args)
    if not query:
        await update.message.reply_text("Usage: /search <query> (e.g. /search business analyst | remote | 24h)")
        return

    tags = format_filter_tags(job_type, work_type, time_range)
    msg = await update.message.reply_text(f"Searching for '{query}' in {location}{tags}...")
    try:
        jobs, from_cache, source = await get_jobs_cached(query, location, job_type, work_type, time_range)
        cache_tag = " (cached)" if from_cache else ""
        text = format_jobs(jobs, f"{source}: '{query}' in {location}{tags}{cache_tag}")
        await msg.edit_text(text, parse_mode=ParseMode.HTML, disable_web_page_preview=True)
    except Exception as exc:
        logger.exception("Search failed")
        await msg.edit_text(f"Search failed: {exc}")


async def subscribe_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query, location, job_type, work_type, time_range = parse_query_args(context.args)
    if not query:
        await update.message.reply_text("Usage: /subscribe <query> (e.g. /subscribe business analyst | remote | fulltime)")
        return

    user_id = update.effective_user.id
    created, sub_id = db.add_subscription(user_id, query, location, job_type, work_type, time_range)
    tags = format_filter_tags(job_type, work_type, time_range)
    if not created:
        await update.message.reply_text(
            f"You're already subscribed to '{query}' in {location}{tags} (ID: {sub_id})."
        )
        return

    await update.message.reply_text(
        f"Subscribed! (ID: {sub_id}) — '{query}' in {location}{tags}.\n"
        f"I'll check every {ALERT_INTERVAL_MINUTES} minutes and send you new matches."
    )


async def list_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    subs = db.list_subscriptions(update.effective_user.id)
    if not subs:
        await update.message.reply_text("You have no active subscriptions. Use /subscribe <query> to add one.")
        return

    lines = ["<b>Your Subscriptions:</b>"]
    for sub in subs:
        tags = format_filter_tags(sub["job_type"], sub["work_type"], sub["time_range"])
        lines.append(f"• <code>{sub['id']}</code>: {html.escape(sub['query'])} ({html.escape(sub['location'])}){html.escape(tags)}")
    lines.append("\nUse /unsubscribe &lt;id&gt; to remove one.")
    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)


async def stats_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    stats = db.get_stats()
    text = (
        "<b>Bot Stats</b>\n"
        f"• Subscribed users: {stats['users']}\n"
        f"• Active subscriptions: {stats['subscriptions']}\n"
        f"• Cached searches: {stats['cache_entries']}\n"
        f"• Seen jobs tracked: {stats['seen_jobs']}"
    )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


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
            work_type = sub["work_type"]
            time_range = sub["time_range"]
            jobs, _, _ = await get_jobs_cached(sub["query"], sub["location"], job_type, work_type, time_range)
            new_jobs = db.filter_and_mark_seen(sub["id"], jobs)
            if new_jobs:
                tags = format_filter_tags(job_type, work_type, time_range)
                text = format_jobs(
                    new_jobs,
                    f"New jobs for '{sub['query']}' in {sub['location']}{tags}",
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
    app.add_handler(CommandHandler("stats", stats_cmd))

    app.job_queue.run_repeating(
        check_subscriptions_job,
        interval=ALERT_INTERVAL_MINUTES * 60,
        first=30,
    )

    logger.info("Bot started.")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()


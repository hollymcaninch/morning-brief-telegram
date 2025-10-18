import logging
logging.basicConfig(level=logging.INFO)

import os, io, json, random, datetime as dt

from zoneinfo import ZoneInfo
from dotenv import load_dotenv
import feedparser
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

# Optional: OpenAI to summarize/format
USE_OPENAI = True
try:
    from openai import OpenAI
except Exception:
    USE_OPENAI = False

load_dotenv()
BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
TZ = os.getenv("TZ", "America/Los_Angeles")
SEND_AT = os.getenv("SEND_AT", "07:00")
CHAT_ID_ENV = os.getenv("CHAT_ID")

def today_now():
    return dt.datetime.now(ZoneInfo(TZ))

def load_prompt(path="system_prompt.txt"):
    with open(path, "r", encoding="utf-8") as f:
        return f.read().strip()

def load_feeds(path="feeds.json"):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)

SYSTEM_PROMPT = load_prompt()
FEEDS = load_feeds()

client = None
if USE_OPENAI and OPENAI_API_KEY:
    client = OpenAI(api_key=OPENAI_API_KEY)

def fetch_headlines(limit_per_topic=4):
    """Pull a few fresh items per topic from the RSS feeds."""
    out = []
    for topic, urls in FEEDS.items():
        pool = []
        for u in urls:
            try:
                d = feedparser.parse(u)
                for e in d.entries[:5]:
                    title = getattr(e, "title", "") or ""
                    link = getattr(e, "link", "") or ""
                    source = (getattr(d, "feed", None) or {}).get("title", "Source")
                    if title and link:
                        pool.append({"topic": topic, "title": title, "link": link, "source": source})
            except Exception:
                pass
        random.shuffle(pool)
        out.extend(pool[:limit_per_topic])
    return out

def render_plain(headlines):
    """Fallback formatter if not using OpenAI."""
    date_str = today_now().strftime("%A, %B %d, %Y")
    bullets = []
    for h in headlines[:6]:
        bullets.append(f"• {h['title']} ({h['source']})")
    bullets.append("• Action: Pick one task you can finish in 25 minutes before 9am.")
    return f"Morning Brief — {date_str}\n" + "\n".join(bullets)

def format_with_openai(headlines):
    date_str = today_now().strftime("%A, %B %d, %Y")
    items_json = json.dumps(headlines[:10], ensure_ascii=False)
    user_prompt = f"""
Compose today's Morning Brief using the system style.
Date: {date_str}
Here are headlines (JSON): {items_json}
- Select 4–6 diverse items (Top news, Tech/AI, Local).
- Include outlet names in parentheses.
- End with one actionable next step for today.
- Max 220 words total.
"""
    resp = client.chat.completions.create(
        model="gpt-4.1-mini",
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt}
        ],
        temperature=0.4,
    )
    return resp.choices[0].message.content.strip()

async def build_brief():
    headlines = fetch_headlines()
    if client:
        try:
            return format_with_openai(headlines)
        except Exception:
            pass
    return render_plain(headlines)

# --- Telegram handlers ---
async def ensure_chat_id(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Capture the chat id if .env CHAT_ID was empty."""
    if not os.getenv("CHAT_ID"):
        cid = update.effective_chat.id
        await update.message.reply_text(f"✅ Registered chat: {cid}\nI’ll use this chat for daily briefs.")
        # Optionally write to a local file so restarts remember it
        with open(".chat_id", "w") as f:
            f.write(str(cid))

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await ensure_chat_id(update, context)
    await update.message.reply_text("Hi! Use /now for an immediate brief, /status to see timing, /time HH:MM to change.")

async def cmd_now(update: Update, context: ContextTypes.DEFAULT_TYPE):
    brief = await build_brief()
    await update.message.reply_text(brief, parse_mode=ParseMode.MARKDOWN, disable_web_page_preview=True)

async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    cid = CHAT_ID_ENV or (open(".chat_id").read().strip() if os.path.exists(".chat_id") else "not set")
    await update.message.reply_text(f"Time: {SEND_AT} {TZ}\nChat ID: {cid}")

async def cmd_time(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global SEND_AT
    try:
        hh, mm = map(int, context.args[0].split(":"))
        SEND_AT = f"{hh:02d}:{mm:02d}"
        await update.message.reply_text(f"Updated. Will send daily at {SEND_AT} {TZ}. Restart to persist.")
    except Exception:
        await update.message.reply_text("Usage: /time HH:MM")

# --- Runs once per day via JobQueue ---
async def send_brief_task(context: ContextTypes.DEFAULT_TYPE):
    brief = await build_brief()
    # use saved CHAT_ID if present; otherwise read the .chat_id captured on /start
    chat_id = int(os.getenv("CHAT_ID") or (open(".chat_id").read().strip()))
    await context.bot.send_message(
        chat_id=chat_id,
        text=brief,
        parse_mode=ParseMode.MARKDOWN,
        disable_web_page_preview=True
    )
# Schedule the daily job after the event loop is ready
async def on_startup(app: Application):
    from datetime import time as dtime
    h, m = map(int, SEND_AT.split(":"))
    app.job_queue.run_daily(
        send_brief_task,
        time=dtime(hour=h, minute=m, tzinfo=ZoneInfo(TZ)),
        name="daily_morning_brief",
    )

def main():
    application = (
        Application.builder()
        .token(BOT_TOKEN)
        .post_init(on_startup)   # <-- schedule on startup
        .build()
    )

    # handlers
    application.add_handler(CommandHandler("start", cmd_start))
    application.add_handler(CommandHandler("now", cmd_now))
    application.add_handler(CommandHandler("status", cmd_status))
    application.add_handler(CommandHandler("time", cmd_time))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, ensure_chat_id))

    # Start polling (receives /start, /now, etc.)
    application.run_polling(close_loop=False)

if __name__ == "__main__":
    main()


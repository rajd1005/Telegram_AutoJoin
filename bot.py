import os
import logging
import datetime
from zoneinfo import ZoneInfo
from functools import wraps
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    ChatMemberHandler,
    ChatJoinRequestHandler,
    MessageHandler,
    filters
)
from config import BOT_TOKEN, BOT_PASSWORD
from database import Database

# Configure logging
logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)
logger = logging.getLogger(__name__)

# Default message structures
DEFAULT_SETTINGS = {
    "daily_enabled": True,
    "welcome_message": {"text": "Welcome {name}! 👋", "buttons": [], "image_path": ""},
    "farewell_message": {"text": "Goodbye {name}! 😢", "buttons": [], "image_path": ""},
    "daily_message": {"text": "We miss you {name}! ❤️", "buttons": [], "image_path": ""}
}

class TelegramBot:
    def __init__(self, bot_id="main"):
        self.bot_id = bot_id
        self.db = Database()
        self.settings = DEFAULT_SETTINGS
        self.authorized_users = set()

    async def post_init(self, application: Application):
        """Initializes database and schedules all background jobs."""
        await self.db.connect()
        db_settings = await self.db.get_settings(self.bot_id)
        if db_settings:
            self.settings = db_settings
        
        # 1. Schedule the 72-hour cleanup task (runs every hour)
        application.job_queue.run_repeating(self.scheduled_cleanup, interval=3600, first=10)
        
        # 2. Schedule the Daily Report at 11:30 PM IST (23:30)
        report_time = datetime.time(hour=23, minute=30, tzinfo=ZoneInfo("Asia/Kolkata"))
        application.job_queue.run_daily(self.send_automatic_report, time=report_time)
        
        logger.info("Bot initialized: Cleanup scheduled hourly. Daily Report scheduled for 11:30 PM IST.")

    async def scheduled_cleanup(self, context: ContextTypes.DEFAULT_TYPE):
        """Deletes users who left more than 72 hours ago."""
        try:
            res = await self.db.cleanup_expired_users()
            if "0" not in str(res):
                logger.info(f"72h Cleanup: {res} expired users removed.")
        except Exception as e:
            logger.error(f"Cleanup Error: {e}")

    async def send_automatic_report(self, context: ContextTypes.DEFAULT_TYPE):
        """Sends the Daily Report to all logged-in admins daily at 11:30 PM IST."""
        if not self.authorized_users:
            return

        s = await self.db.get_report_stats()
        date_str = datetime.datetime.now().strftime("%Y-%m-%d")
        
        report = (
            f"📊 <b>Daily Report for {date_str}:</b>\n\n"
            f"Total Joins: {s['total_joins']}\n"
            f"Total Leaves: {s['total_leaves']}\n\n"
            f"Today's Joins: {s['today_joins']}\n"
            f"Today's Leaves: {s['today_leaves']}\n\n"
            f"Welcome Messages Sent: {s['w_sent']}\n"
            f"Farewell Messages Sent: {s['f_sent']}\n\n"
            f"Daily Messages Sent: {s['d_sent']}"
        )

        for admin_id in self.authorized_users:
            try:
                await context.bot.send_message(chat_id=admin_id, text=report, parse_mode='HTML')
            except Exception as e:
                logger.error(f"Auto-Report failed for {admin_id}: {e}")

    # --- Security & Admin ---
    def require_login(func):
        @wraps(func)
        async def wrapper(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
            if not update.effective_user or update.effective_user.id not in self.authorized_users:
                await update.message.reply_text("🔒 Please login using /login <password>")
                return
            return await func(self, update, context)
        return wrapper

    async def login(self, update, context):
        if context.args and context.args[0] == BOT_PASSWORD:
            self.authorized_users.add(update.effective_user.id)
            await update.message.reply_text("✅ Logged in! You will receive the daily 11:30 PM IST report.")
        else:
            await update.message.reply_text("❌ Incorrect password.")

    @require_login
    async def daily_on(self, update, context):
        self.settings["daily_enabled"] = True
        await self.db.update_settings(self.bot_id, self.settings)
        await update.message.reply_text("<b>✅ Daily Message feature is now ON.</b>", parse_mode='HTML')

    @require_login
    async def daily_off(self, update, context):
        self.settings["daily_enabled"] = False
        await self.db.update_settings(self.bot_id, self.settings)
        await update.message.reply_text("<b>❌ Daily Message feature is now OFF.</b>", parse_mode='HTML')

    @require_login
    async def stats(self, update, context):
        """Manual trigger for the Daily Report format."""
        s = await self.db.get_report_stats()
        date_str = datetime.datetime.now().strftime("%Y-%m-%d")
        report = (
            f"📊 <b>Daily Report for {date_str}:</b>\n\n"
            f"Total Joins: {s['total_joins']}\n"
            f"Total Leaves: {s['total_leaves']}\n\n"
            f"Today's Joins: {s['today_joins']}\n"
            f"Today's Leaves: {s['today_leaves']}\n\n"
            f"Welcome Messages Sent: {s['w_sent']}\n"
            f"Farewell Messages Sent: {s['f_sent']}\n\n"
            f"Daily Messages Sent: {s['d_sent']}"
        )
        await update.message.reply_text(report, parse_mode='HTML')

    @require_login
    async def showing_massage(self, update, context):
        """Previews all custom messages stored in the database."""
        for m_type in ["welcome", "farewell", "daily"]:
            await update.message.reply_text(f"<b>--- {m_type.upper()} PREVIEW ---</b>", parse_mode='HTML')
            # Passing current user as 'user' to format {name} correctly in the preview
            await self.send_custom_msg(m_type, update.effective_user, context, preview=True)

    # --- Setup Flow ---
    @require_login
    async def setup_init(self, update, context):
        m_type = update.message.text.split('@')[0].replace('/set', '')
        await update.message.reply_text(f"📝 Step 1: Send the {m_type} Text (use {{name}}).")
        context.user_data['setup_state'] = f"{m_type}_text"

    @require_login
    async def handle_setup_steps(self, update, context):
        state = context.user_data.get('setup_state')
        if not state: return
        msg_type = state.split('_')[0]
        
        if state.endswith('_text'):
            context.user_data['temp_text'] = update.message.text
            context.user_data['setup_state'] = f"{msg_type}_media"
            await update.message.reply_text("✅ Text saved! Step 2: Send an Image or /skip.")
        
        elif state.endswith('_media'):
            path = ""
            if update.message.photo:
                photo = update.message.photo[-1]
                file = await context.bot.get_file(photo.file_id)
                path = f"{msg_type}_image.jpg"
                await file.download_to_drive(path)
                await update.message.reply_text("✅ Image saved!")
            elif update.message.text and update.message.text.lower() == '/skip':
                await update.message.reply_text("⏩ Image skipped.")
            
            context.user_data['temp_path'] = path
            context.user_data['setup_state'] = f"{msg_type}_buttons"
            await update.message.reply_text("✅ Step 3: Send buttons (Format: Text - URL | Text - URL) or /skip.")

        elif state.endswith('_buttons'):
            btns = []
            text_input = update.message.text
            if text_input and text_input.lower() != '/skip':
                try:
                    for pair in text_input.split('|'):
                        if '-' in pair:
                            t, u = pair.split('-', 1)
                            btns.append({"text": t.strip(), "url": u.strip()})
                    await update.message.reply_text("✅ Buttons saved!")
                except Exception as e:
                    await update.message.reply_text(f"❌ Error parsing buttons: {e}. Try again.")
                    return
            elif text_input and text_input.lower() == '/skip':
                await update.message.reply_text("⏩ Buttons skipped.")

            # Save to PostgreSQL
            self.settings[f'{msg_type}_message'] = {
                "text": context.user_data['temp_text'],
                "image_path": context.user_data.get('temp_path', ""),
                "buttons": btns
            }
            await self.db.update_settings(self.bot_id, self.settings)
            await update.message.reply_text(f"🎊 {msg_type.capitalize()} Message successfully saved in Database!")
            context.user_data.clear()

    # --- Handlers ---
    async def join_handler(self, update, context):
        user = update.chat_join_request.from_user
        chat_id = update.chat_join_request.chat.id
        try:
            await context.bot.approve_chat_join_request(chat_id, user.id)
            await self.db.add_user(user.id, chat_id)
            await self.send_custom_msg("welcome", user, context)
        except Exception as e:
            logger.error(f"Join Error: {e}")

    async def member_handler(self, update, context):
        """Marks user as left for the 72-hour cleanup logic."""
        result = update.chat_member if update.chat_member else update.my_chat_member
        if not result: return
        
        if result.new_chat_member.status in ["left", "kicked"]:
            user = result.new_chat_member.user
            chat_id = result.chat.id
            
            # Mark user as left with timestamp
            await self.db.mark_user_left(user.id, chat_id)
            logger.info(f"User {user.id} left. Data scheduled for 72h deletion.")
            
            # Send Farewell message
            await self.send_custom_msg("farewell", user, context)

    # --- Helper to Send Bold Messages ---
    async def send_custom_msg(self, m_type, user, context, preview=False):
        """Sends configured message in BOLD and logs if not a preview."""
        data = self.settings.get(f'{m_type}_message')
        if not data or not data.get('text'):
            return

        # Disable daily messages if toggled off (unless it's a preview)
        if m_type == "daily" and not self.settings.get("daily_enabled", True) and not preview:
            return

        # Track message in DB logs for stats (only if not a preview)
        if not preview:
            await self.db.log_message(m_type)

        # Formatting as BOLD
        bold_text = f"<b>{data['text'].format(name=user.first_name or 'User')}</b>"
        kb = InlineKeyboardMarkup([[InlineKeyboardButton(b['text'], url=b['url']) for b in data['buttons']]]) if data['buttons'] else None
        
        try:
            if data.get('image_path') and os.path.exists(data.get('image_path')):
                await context.bot.send_photo(user.id, photo=open(data['image_path'], 'rb'), caption=bold_text, reply_markup=kb, parse_mode='HTML')
            else:
                await context.bot.send_message(user.id, text=bold_text, reply_markup=kb, parse_mode='HTML')
        except Exception as e:
            logger.error(f"Failed to send {m_type} to {user.id}: {e}")

def main():
    bot = TelegramBot()
    app = Application.builder().token(BOT_TOKEN).post_init(bot.post_init).build()

    # Commands
    app.add_handler(CommandHandler("login", bot.login))
    app.add_handler(CommandHandler("dailyon", bot.daily_on))
    app.add_handler(CommandHandler("dailyoff", bot.daily_off))
    app.add_handler(CommandHandler("stats", bot.stats))
    app.add_handler(CommandHandler("showingmassage", bot.showing_massage))
    app.add_handler(CommandHandler(["setwelcome", "setfarewell", "setdaily"], bot.setup_init))
    
    # Handlers
    app.add_handler(ChatJoinRequestHandler(bot.join_handler))
    app.add_handler(ChatMemberHandler(bot.member_handler, ChatMemberHandler.CHAT_MEMBER))
    
    # Setup Flow
    app.add_handler(MessageHandler((filters.TEXT | filters.PHOTO) & ~filters.COMMAND, bot.handle_setup_steps))

    logger.info("Bot starting with Update.ALL_TYPES...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == '__main__':
    main()

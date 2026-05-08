import asyncpg
import json
from config import DATABASE_URL

class Database:
    def __init__(self):
        """Initialize the database object with no connection pool."""
        self.pool = None

    async def connect(self):
        """Connects to PostgreSQL and ensures all tables for tracking and reporting exist."""
        if not self.pool:
            self.pool = await asyncpg.create_pool(DATABASE_URL)
            async with self.pool.acquire() as conn:
                # Members tracking table with leave timestamps
                await conn.execute('''
                    CREATE TABLE IF NOT EXISTS group_users (
                        user_id BIGINT,
                        chat_id BIGINT,
                        joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        left_at TIMESTAMP,
                        PRIMARY KEY (user_id, chat_id)
                    )
                ''')
                # Auto-migration: Ensure left_at exists if table was created previously
                await conn.execute('ALTER TABLE group_users ADD COLUMN IF NOT EXISTS left_at TIMESTAMP;')
                
                # Bot settings table (Welcome/Farewell/Daily/Toggles)
                await conn.execute('''
                    CREATE TABLE IF NOT EXISTS bot_settings (
                        bot_id TEXT PRIMARY KEY,
                        settings JSONB
                    )
                ''')

                # Message logging table for Daily Reports
                await conn.execute('''
                    CREATE TABLE IF NOT EXISTS message_logs (
                        id SERIAL PRIMARY KEY,
                        msg_type TEXT,
                        sent_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    )
                ''')

    async def log_message(self, msg_type):
        """Logs message events for the Daily Report stats."""
        async with self.pool.acquire() as conn:
            await conn.execute('INSERT INTO message_logs (msg_type) VALUES ($1)', msg_type)

    async def get_report_stats(self):
        """Calculates stats for the automatic and manual reports."""
        async with self.pool.acquire() as conn:
            total_joins = await conn.fetchval('SELECT COUNT(*) FROM group_users')
            total_leaves = await conn.fetchval('SELECT COUNT(*) FROM group_users WHERE left_at IS NOT NULL')
            
            # Counts for the current day
            today_joins = await conn.fetchval("SELECT COUNT(*) FROM group_users WHERE joined_at >= CURRENT_DATE")
            today_leaves = await conn.fetchval("SELECT COUNT(*) FROM group_users WHERE left_at >= CURRENT_DATE")
            
            # Message logs for today
            w_sent = await conn.fetchval("SELECT COUNT(*) FROM message_logs WHERE msg_type='welcome' AND sent_at >= CURRENT_DATE")
            f_sent = await conn.fetchval("SELECT COUNT(*) FROM message_logs WHERE msg_type='farewell' AND sent_at >= CURRENT_DATE")
            d_sent = await conn.fetchval("SELECT COUNT(*) FROM message_logs WHERE msg_type='daily' AND sent_at >= CURRENT_DATE")
            
            return {
                "total_joins": total_joins, 
                "total_leaves": total_leaves,
                "today_joins": today_joins, 
                "today_leaves": today_leaves,
                "w_sent": w_sent, 
                "f_sent": f_sent, 
                "d_sent": d_sent
            }

    async def cleanup_expired_users(self):
        """Deletes users who left more than 72 hours ago."""
        async with self.pool.acquire() as conn:
            return await conn.execute('''
                DELETE FROM group_users 
                WHERE left_at IS NOT NULL 
                AND left_at < (CURRENT_TIMESTAMP - INTERVAL '72 hours')
            ''')

    async def add_user(self, user_id, chat_id):
        """Adds a user and resets leave status if they rejoin."""
        async with self.pool.acquire() as conn:
            await conn.execute('''
                INSERT INTO group_users (user_id, chat_id, left_at, joined_at) 
                VALUES ($1, $2, NULL, CURRENT_TIMESTAMP) 
                ON CONFLICT (user_id, chat_id) 
                DO UPDATE SET left_at = NULL, joined_at = CURRENT_TIMESTAMP
            ''', user_id, chat_id)

    async def mark_user_left(self, user_id, chat_id):
        """Records the leave time to start the 72-hour deletion countdown."""
        async with self.pool.acquire() as conn:
            await conn.execute('''
                UPDATE group_users 
                SET left_at = CURRENT_TIMESTAMP 
                WHERE user_id = $1 AND chat_id = $2
            ''', user_id, chat_id)

    async def get_settings(self, bot_id):
        """Retrieves bot settings from the database."""
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow('SELECT settings FROM bot_settings WHERE bot_id = $1', bot_id)
            return json.loads(row['settings']) if row else None

    async def update_settings(self, bot_id, settings_dict):
        """Saves or updates bot settings in the database."""
        async with self.pool.acquire() as conn:
            await conn.execute('''
                INSERT INTO bot_settings (bot_id, settings) 
                VALUES ($1, $2) 
                ON CONFLICT (bot_id) DO UPDATE SET settings = $2
            ''', bot_id, json.dumps(settings_dict))

    async def close(self):
        """Closes the connection pool."""
        if self.pool:
            await self.pool.close()

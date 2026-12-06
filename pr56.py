import discord
from discord import app_commands
from discord.ext import commands
import sqlite3
import random
import datetime
import asyncio
import time
import aiohttp

# ==========================================
# Akemi — объединённая версия
# + модерация (! и /), соц-команды, тюрьма,
#   авто-мут за спам и 3 варна
# Установите: pip install -U discord.py aiohttp
# ==========================================

intents = discord.Intents.default()
intents.message_content = True
intents.members = True
intents.voice_states = True
intents.reactions = True
intents.invites = True

TICKET_TYPES = {
    "megaboing":  {"label": "На Mega BoinG", "emoji": "🚀", "color": discord.Color.blurple()},
    "complaints": {"label": "Жалобы",        "emoji": "⚠️", "color": discord.Color.orange()},
    "removal":    {"label": "На снятие",     "emoji": "🚪", "color": discord.Color.red()},
    "other":      {"label": "Другое",        "emoji": "❓", "color": discord.Color.light_grey()},
}

MAX_OPEN_TICKETS_PER_USER = 3
AFK_CHANNEL_NAME = "💤・AFK"

staff_actions = {"kick": 0, "ban": 0, "timeout": 0, "warn": 0, "mute": 0, "jail": 0}
spam_tracker = {}

# ==========================================
# БАЗА ДАННЫХ
# ==========================================

class Database:
    def __init__(self, db_name="bot_database.db"):
        self.conn = sqlite3.connect(db_name)
        self.cursor = self.conn.cursor()
        self.create_tables()

    def create_tables(self):
        self.cursor.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER,
                guild_id INTEGER,
                xp INTEGER DEFAULT 0,
                lvl INTEGER DEFAULT 1,
                coins INTEGER DEFAULT 100,
                rep INTEGER DEFAULT 0,
                warns INTEGER DEFAULT 0,
                last_voice INTEGER DEFAULT 0,
                PRIMARY KEY (user_id, guild_id)
            )
        """)
        try:
            self.cursor.execute("ALTER TABLE users ADD COLUMN last_voice INTEGER DEFAULT 0")
        except sqlite3.OperationalError:
            pass

        self.cursor.execute("""
            CREATE TABLE IF NOT EXISTS shop (
                role_id INTEGER,
                guild_id INTEGER,
                price INTEGER,
                PRIMARY KEY (role_id, guild_id)
            )
        """)
        self.cursor.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                guild_id INTEGER PRIMARY KEY,
                log_channel_id INTEGER
            )
        """)
        self.cursor.execute("""
            CREATE TABLE IF NOT EXISTS tickets (
                channel_id INTEGER PRIMARY KEY,
                guild_id INTEGER,
                user_id INTEGER,
                ticket_type TEXT,
                created_at INTEGER,
                closed INTEGER DEFAULT 0
            )
        """)
        self.conn.commit()

    def get_user(self, user_id: int, guild_id: int):
        self.cursor.execute(
            "SELECT xp, lvl, coins, rep, warns, last_voice FROM users WHERE user_id = ? AND guild_id = ?",
            (user_id, guild_id)
        )
        row = self.cursor.fetchone()
        if not row:
            self.cursor.execute(
                "INSERT INTO users (user_id, guild_id) VALUES (?, ?)",
                (user_id, guild_id)
            )
            self.conn.commit()
            return {"xp": 0, "lvl": 1, "coins": 100, "rep": 0, "warns": 0, "last_voice": 0}
        return {
            "xp": row[0], "lvl": row[1], "coins": row[2],
            "rep": row[3], "warns": row[4], "last_voice": row[5] or 0
        }

    def update_user(self, user_id: int, guild_id: int, **kwargs):
        self.get_user(user_id, guild_id)
        for key, value in kwargs.items():
            self.cursor.execute(
                f"UPDATE users SET {key} = ? WHERE user_id = ? AND guild_id = ?",
                (value, user_id, guild_id)
            )
        self.conn.commit()

    def set_log_channel(self, guild_id: int, channel_id: int):
        self.cursor.execute(
            "INSERT OR REPLACE INTO settings (guild_id, log_channel_id) VALUES (?, ?)",
            (guild_id, channel_id)
        )
        self.conn.commit()

    def get_log_channel(self, guild_id: int):
        self.cursor.execute("SELECT log_channel_id FROM settings WHERE guild_id = ?", (guild_id,))
        row = self.cursor.fetchone()
        return row[0] if row else None

    def add_ticket(self, channel_id: int, guild_id: int, user_id: int, ticket_type: str):
        self.cursor.execute(
            "INSERT OR REPLACE INTO tickets (channel_id, guild_id, user_id, ticket_type, created_at, closed) "
            "VALUES (?, ?, ?, ?, ?, 0)",
            (channel_id, guild_id, user_id, ticket_type, int(time.time()))
        )
        self.conn.commit()

    def close_ticket(self, channel_id: int):
        self.cursor.execute("UPDATE tickets SET closed = 1 WHERE channel_id = ?", (channel_id,))
        self.conn.commit()

    def get_ticket(self, channel_id: int):
        self.cursor.execute(
            "SELECT guild_id, user_id, ticket_type, created_at, closed FROM tickets WHERE channel_id = ?",
            (channel_id,)
        )
        row = self.cursor.fetchone()
        if not row:
            return None
        return {"guild_id": row[0], "user_id": row[1], "ticket_type": row[2],
                "created_at": row[3], "closed": row[4]}

    def count_open_tickets(self, guild_id: int, user_id: int) -> int:
        self.cursor.execute(
            "SELECT COUNT(*) FROM tickets WHERE guild_id = ? AND user_id = ? AND closed = 0",
            (guild_id, user_id)
        )
        return self.cursor.fetchone()[0]

    def get_user_tickets(self, guild_id: int, user_id: int):
        self.cursor.execute(
            "SELECT channel_id, ticket_type, created_at, closed FROM tickets "
            "WHERE guild_id = ? AND user_id = ? ORDER BY created_at DESC",
            (guild_id, user_id)
        )
        return self.cursor.fetchall()

db = Database()

# ==========================================
# БОТ
# ==========================================

class AkemiMultiBot(commands.Bot):
    def __init__(self):
        super().__init__(command_prefix="!", intents=intents, help_command=None)
        self.temp_channels = {}

    async def setup_hook(self):
        self.tree.interaction_check = self.global_slash_check
        self.add_view(TicketPanelView())
        self.add_view(TicketControlView())
        await self.tree.sync()
        print("Слэш-команды успешно синхронизированы.")

    async def global_slash_check(self, interaction: discord.Interaction) -> bool:
        return not interaction.user.bot

bot = AkemiMultiBot()

@bot.check
async def global_prefix_check(ctx: commands.Context) -> bool:
    return not ctx.author.bot

# ==========================================
# ЛОГИ И ВРЕМЯ
# ==========================================

async def send_log(guild: discord.Guild, title: str, description: str,
                   color: discord.Color = discord.Color.blurple(),
                   user: discord.abc.User = None):
    if not guild:
        return
    log_channel_id = db.get_log_channel(guild.id)
    if not log_channel_id:
        return
    channel = guild.get_channel(log_channel_id)
    if not channel:
        return
    embed = discord.Embed(title=title, description=description[:4000], color=color,
                          timestamp=datetime.datetime.now(datetime.timezone.utc))
    if user:
        embed.set_author(name=f"{user} ({user.id})", icon_url=user.display_avatar.url)
    try:
        await channel.send(embed=embed)
    except Exception:
        pass

async def get_audit_actor(guild: discord.Guild, action: discord.AuditLogAction, target_id: int = None):
    try:
        async for entry in guild.audit_logs(limit=5, action=action):
            if target_id is None or (entry.target and entry.target.id == target_id):
                if (datetime.datetime.now(datetime.timezone.utc) - entry.created_at).total_seconds() < 15:
                    return entry.user
    except Exception:
        pass
    return None

def format_time_ago(timestamp: int) -> str:
    if not timestamp:
        return "никогда не заходил"
    diff = int(time.time()) - timestamp
    if diff < 60:
        return "только что"
    minutes = diff // 60
    if minutes < 60:
        return f"{minutes} мин. назад"
    hours = minutes // 60
    if hours < 24:
        return f"{hours} ч. {minutes % 60} мин. назад"
    days = hours // 24
    return f"{days} дн. {hours % 24} ч. назад"

# ==========================================
# AFK-КАНАЛ
# ==========================================

async def setup_afk_channel(guild: discord.Guild):
    existing = discord.utils.get(guild.voice_channels, name=AFK_CHANNEL_NAME)
    overwrites = {
        guild.default_role: discord.PermissionOverwrite(
            view_channel=True, connect=True, speak=False, stream=False,
        ),
        guild.me: discord.PermissionOverwrite(
            view_channel=True, connect=True, speak=True, manage_channels=True,
        ),
    }

    if existing:
        try:
            await existing.edit(overwrites=overwrites)
            return existing, False
        except Exception as e:
            print(f"[AFK] Не удалось обновить права: {e}")
            return existing, False

    try:
        channel = await guild.create_voice_channel(
            name=AFK_CHANNEL_NAME, overwrites=overwrites,
            reason="Автоматическое создание AFK-канала"
        )
        return channel, True
    except Exception as e:
        print(f"[AFK] Не удалось создать канал: {e}")
        return None, False

# ==========================================
# ПРИВАТНЫЕ ВОЙС-КОМНАТЫ
# ==========================================

class RenameModal(discord.ui.Modal, title="Переименовать комнату"):
    new_name = discord.ui.TextInput(label="Новое название канала", placeholder="Например: Играем в CS2", max_length=50)

    def __init__(self, channel: discord.VoiceChannel):
        super().__init__()
        self.channel = channel

    async def on_submit(self, interaction: discord.Interaction):
        await self.channel.edit(name=self.new_name.value)
        await interaction.response.send_message(f"✅ Название изменено на **{self.new_name.value}**", ephemeral=True)

class LimitModal(discord.ui.Modal, title="Лимит участников"):
    limit_input = discord.ui.TextInput(label="Количество мест (0 — без лимита)", placeholder="От 0 до 99", max_length=2)

    def __init__(self, channel: discord.VoiceChannel):
        super().__init__()
        self.channel = channel

    async def on_submit(self, interaction: discord.Interaction):
        try:
            limit = int(self.limit_input.value)
            if 0 <= limit <= 99:
                await self.channel.edit(user_limit=limit)
                text = "без лимита" if limit == 0 else f"{limit} чел."
                await interaction.response.send_message(f"✅ Лимит: **{text}**", ephemeral=True)
            else:
                await interaction.response.send_message("❌ Число от 0 до 99.", ephemeral=True)
        except ValueError:
            await interaction.response.send_message("❌ Нужно целое число.", ephemeral=True)

class VoiceControlView(discord.ui.View):
    def __init__(self, owner_id: int, channel: discord.VoiceChannel):
        super().__init__(timeout=None)
        self.owner_id = owner_id
        self.channel = channel

    async def check_owner(self, interaction: discord.Interaction) -> bool:
        if interaction.user.bot:
            return False
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("❌ Только создатель комнаты.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Закрыть", emoji="🔒", style=discord.ButtonStyle.danger)
    async def lock_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self.check_owner(interaction): return
        await self.channel.set_permissions(interaction.guild.default_role, connect=False)
        await interaction.response.send_message("🔒 Комната закрыта.", ephemeral=True)

    @discord.ui.button(label="Открыть", emoji="🔓", style=discord.ButtonStyle.success)
    async def unlock_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self.check_owner(interaction): return
        await self.channel.set_permissions(interaction.guild.default_role, connect=True)
        await interaction.response.send_message("🔓 Комната открыта.", ephemeral=True)

    @discord.ui.button(label="Название", emoji="✏️", style=discord.ButtonStyle.secondary)
    async def rename_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self.check_owner(interaction): return
        await interaction.response.send_modal(RenameModal(self.channel))

    @discord.ui.button(label="Лимит мест", emoji="👥", style=discord.ButtonStyle.secondary)
    async def limit_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self.check_owner(interaction): return
        await interaction.response.send_modal(LimitModal(self.channel))

    @discord.ui.button(label="Скрыть / Показать", emoji="👁️", style=discord.ButtonStyle.primary)
    async def hide_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self.check_owner(interaction): return
        perms = self.channel.overwrites_for(interaction.guild.default_role)
        new_view = False if perms.view_channel is not False else True
        await self.channel.set_permissions(interaction.guild.default_role, view_channel=new_view)
        status = "видимой" if new_view else "скрытой"
        await interaction.response.send_message(f"👁️ Комната теперь **{status}**.", ephemeral=True)

# ==========================================
# СИСТЕМА ЗАЯВОК
# ==========================================

class AddMemberModal(discord.ui.Modal, title="Добавить участника в заявку"):
    user_id = discord.ui.TextInput(label="ID или @упоминание", max_length=100)

    def __init__(self, channel: discord.TextChannel):
        super().__init__()
        self.channel = channel

    async def on_submit(self, interaction: discord.Interaction):
        raw = self.user_id.value.strip().strip("<@!>")
        try:
            uid = int(raw)
        except ValueError:
            return await interaction.response.send_message("❌ Некорректный ID.", ephemeral=True)
        target = interaction.guild.get_member(uid)
        if not target:
            return await interaction.response.send_message("❌ Участник не найден.", ephemeral=True)
        await self.channel.set_permissions(target, read_messages=True, send_messages=True, view_channel=True)
        await interaction.response.send_message(f"✅ {target.mention} добавлен.", ephemeral=True)

class TicketControlView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Закрыть заявку", emoji="🔒", style=discord.ButtonStyle.danger, custom_id="ticket:close:v2")
    async def close_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        ticket = db.get_ticket(interaction.channel.id)
        if not ticket:
            return await interaction.response.send_message("❌ Это не заявка.", ephemeral=True)
        is_owner = interaction.user.id == ticket["user_id"]
        is_staff = interaction.user.guild_permissions.manage_channels or interaction.user.guild_permissions.administrator
        if not (is_owner or is_staff):
            return await interaction.response.send_message("❌ Нет прав на закрытие.", ephemeral=True)

        await interaction.response.send_message("🔒 Закрываю заявку...")
        db.close_ticket(interaction.channel.id)

        transcript_lines = []
        async for msg in interaction.channel.history(limit=500, oldest_first=True):
            ts = msg.created_at.strftime("%Y-%m-%d %H:%M:%S")
            content = msg.content or ""
            if msg.attachments:
                content += " " + " ".join(f"[{a.filename}]({a.url})" for a in msg.attachments)
            transcript_lines.append(f"[{ts}] {msg.author}: {content}")
        transcript_text = "\n".join(transcript_lines)[:3500] or "*(пусто)*"

        await send_log(
            interaction.guild, "🔒 Заявка закрыта",
            f"**Тип:** {ticket['ticket_type']}\n**Автор:** <@{ticket['user_id']}>\n"
            f"**Закрыл:** {interaction.user.mention}\n\n**Транскрипт:**\n```\n{transcript_text}\n```",
            discord.Color.red(), interaction.user
        )

        await asyncio.sleep(2)
        try:
            await interaction.channel.delete(reason=f"Заявка закрыта {interaction.user}")
        except Exception:
            pass

    @discord.ui.button(label="Добавить участника", emoji="➕", style=discord.ButtonStyle.secondary, custom_id="ticket:add:v2")
    async def add_member_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not (interaction.user.guild_permissions.manage_channels or interaction.user.guild_permissions.administrator):
            return await interaction.response.send_message("❌ Только администраторы.", ephemeral=True)
        await interaction.response.send_modal(AddMemberModal(interaction.channel))

class TicketTypeSelect(discord.ui.Select):
    def __init__(self):
        options = [
            discord.SelectOption(label=info["label"], value=key, emoji=info["emoji"],
                                 description=f"Создать заявку: {info['label']}")
            for key, info in TICKET_TYPES.items()
        ]
        super().__init__(placeholder="Выберите тип заявки...", min_values=1, max_values=1,
                         options=options, custom_id="ticket:select:v2")

    async def callback(self, interaction: discord.Interaction):
        await create_ticket(interaction, self.values[0])

class TicketPanelView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(TicketTypeSelect())

    @discord.ui.button(label="Мои заявки", emoji="📄", style=discord.ButtonStyle.secondary, custom_id="ticket:my:v2")
    async def my_tickets_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        rows = db.get_user_tickets(interaction.guild.id, interaction.user.id)
        if not rows:
            return await interaction.response.send_message("📭 У вас нет заявок.", ephemeral=True)
        embed = discord.Embed(title="📄 Ваши заявки", color=discord.Color.blurple())
        for channel_id, ttype, created_at, closed in rows[:15]:
            status = "🔒 закрыта" if closed else "🟢 открыта"
            ts = discord.utils.format_dt(datetime.datetime.fromtimestamp(created_at, tz=datetime.timezone.utc), style="R")
            label = TICKET_TYPES.get(ttype, {}).get("label", ttype)
            emoji = TICKET_TYPES.get(ttype, {}).get("emoji", "❓")
            embed.add_field(name=f"{emoji} {label}",
                            value=f"Канал: <#{channel_id}>\nСтатус: {status}\nСоздана: {ts}",
                            inline=False)
        await interaction.response.send_message(embed=embed, ephemeral=True)

async def create_ticket(interaction: discord.Interaction, ticket_type: str):
    guild = interaction.guild
    info = TICKET_TYPES.get(ticket_type)
    if not info:
        return await interaction.response.send_message("❌ Неизвестный тип.", ephemeral=True)

    open_count = db.count_open_tickets(guild.id, interaction.user.id)
    if open_count >= MAX_OPEN_TICKETS_PER_USER:
        return await interaction.response.send_message(
            f"❌ У вас уже {open_count} открытых заявок. Закройте одну.", ephemeral=True)

    await interaction.response.defer(ephemeral=True)

    category = discord.utils.get(guild.categories, name="📩・Заявки")
    if category is None:
        try:
            category = await guild.create_category("📩・Заявки", reason="Категория для заявок")
        except Exception:
            category = None

    overwrites = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        interaction.user: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True),
        guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_channels=True, read_message_history=True),
    }
    for role in guild.roles:
        if role.permissions.manage_channels and not role.is_default():
            overwrites[role] = discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True)

    try:
        channel = await guild.create_text_channel(
            name=f"{ticket_type}-{interaction.user.name}"[:90],
            category=category, overwrites=overwrites,
            topic=f"Заявка {interaction.user} ({interaction.user.id}) | {info['label']}"
        )
    except Exception as error:
        return await interaction.followup.send(f"❌ Не удалось создать канал: {error}", ephemeral=True)

    db.add_ticket(channel.id, guild.id, interaction.user.id, ticket_type)

    embed = discord.Embed(
        title=f"{info['emoji']} Заявка: {info['label']}",
        description=(f"Здравствуйте, {interaction.user.mention}!\n\n"
                     f"Опишите вашу проблему/вопрос в этом канале.\n\n"
                     f"**Тип:** {info['label']}\n"
                     f"**Автор:** {interaction.user.mention} (`{interaction.user.id}`)\n"
                     f"**Создана:** {discord.utils.format_dt(datetime.datetime.now(datetime.timezone.utc), style='R')}"),
        color=info["color"]
    )
    embed.set_footer(text="Закройте заявку кнопкой ниже.")

    ping_text = ""
    admin_role = discord.utils.get(guild.roles, name="Администратор")
    if admin_role:
        ping_text = admin_role.mention

    await channel.send(content=ping_text or None, embed=embed, view=TicketControlView())
    await interaction.followup.send(f"✅ Заявка создана: {channel.mention}", ephemeral=True)

    await send_log(guild, "📩 Создана новая заявка",
                   f"**Тип:** {info['label']}\n**Автор:** {interaction.user.mention}\n**Канал:** {channel.mention}",
                   info["color"], interaction.user)

# ==========================================
# АНТИ-СПАМ "СНЕЖНЫЙ КОМ"
# ==========================================

async def check_spam(message: discord.Message):
    if message.author.bot or not message.guild:
        return
    now = time.time()
    uid = message.author.id
    spam_tracker.setdefault(uid, [])
    spam_tracker[uid] = [t for t in spam_tracker[uid] if now - t < 5]
    spam_tracker[uid].append(now)

    if len(spam_tracker[uid]) >= 6:
        spam_tracker[uid] = []
        try:
            await message.author.timeout(datetime.timedelta(minutes=5), reason="Авто-мут: спам")
            embed = discord.Embed(
                title="☃️ Снежный ком накрыл спамера!",
                description=f"{message.author.mention} засыпан снегом за спам. ❄️\n"
                            f"Автоматический мут на **5 минут**.",
                color=discord.Color.blue())
            await message.channel.send(embed=embed)
            await send_log(message.guild, "☃️ Авто-мут за спам",
                           f"**Нарушитель:** {message.author.mention}\n"
                           f"**Канал:** {message.channel.mention}",
                           discord.Color.blue(), message.author)
        except discord.Forbidden:
            pass

# ==========================================
# СОБЫТИЯ
# ==========================================

@bot.event
async def on_ready():
    now = int(time.time())
    for guild in bot.guilds:
        channel, created = await setup_afk_channel(guild)
        if channel:
            status = "создан" if created else "обновлён"
            print(f"[AFK] На сервере '{guild.name}' канал {status}: {channel.name}")

        for vc in guild.voice_channels:
            for member in vc.members:
                if not member.bot:
                    db.update_user(member.id, guild.id, last_voice=now)
    print(f"Бот {bot.user} успешно запущен!")

@bot.event
async def on_member_join(member: discord.Member):
    channel = member.guild.system_channel
    if channel:
        embed = discord.Embed(
            title="👋 Добро пожаловать!",
            description=f"Привет, {member.mention}! Добро пожаловать на **{member.guild.name}**.",
            color=discord.Color.from_rgb(114, 137, 218)
        )
        embed.set_thumbnail(url=member.display_avatar.url)
        await channel.send(embed=embed)
    created = discord.utils.format_dt(member.created_at, style="R")
    await send_log(member.guild, "📥 Участник зашел на сервер",
                   f"**Пользователь:** {member.mention} (`{member.id}`)\n**Аккаунт создан:** {created}",
                   discord.Color.green(), member)

@bot.event
async def on_member_remove(member: discord.Member):
    actor = await get_audit_actor(member.guild, discord.AuditLogAction.kick, member.id)
    if actor:
        await send_log(member.guild, "👢 Участник кикнут",
                       f"**Пользователь:** {member.mention} (`{member.id}`)\n**Кикнул:** {actor.mention}",
                       discord.Color.orange(), member)
    else:
        await send_log(member.guild, "📤 Участник покинул сервер",
                       f"**Пользователь:** {member.mention} (`{member.id}`)",
                       discord.Color.red(), member)

@bot.event
async def on_member_ban(guild: discord.Guild, user: discord.User):
    actor = await get_audit_actor(guild, discord.AuditLogAction.ban, user.id)
    by_text = f"\n**Забанил:** {actor.mention}" if actor else ""
    await send_log(guild, "🔨 Участник забанен",
                   f"**Пользователь:** {user.mention} (`{user.id}`){by_text}",
                   discord.Color.dark_red(), user)

@bot.event
async def on_member_unban(guild: discord.Guild, user: discord.User):
    actor = await get_audit_actor(guild, discord.AuditLogAction.unban, user.id)
    by_text = f"\n**Разбанил:** {actor.mention}" if actor else ""
    await send_log(guild, "🕊️ Участник разбанен",
                   f"**Пользователь:** {user.mention} (`{user.id}`){by_text}",
                   discord.Color.green(), user)

@bot.event
async def on_member_update(before: discord.Member, after: discord.Member):
    if before.nick != after.nick:
        await send_log(after.guild, "🏷️ Изменен никнейм",
                       f"**Пользователь:** {after.mention}\n**Было:** `{before.nick or before.name}`\n**Стало:** `{after.nick or after.name}`",
                       discord.Color.gold(), after)
    if before.roles != after.roles:
        added = [r.mention for r in after.roles if r not in before.roles]
        removed = [r.mention for r in before.roles if r not in after.roles]
        actor = await get_audit_actor(after.guild, discord.AuditLogAction.member_role_update, after.id)
        parts = [f"**Пользователь:** {after.mention}"]
        if added: parts.append(f"**Выданы роли:** {', '.join(added)}")
        if removed: parts.append(f"**Сняты роли:** {', '.join(removed)}")
        if actor: parts.append(f"**Модератор:** {actor.mention}")
        await send_log(after.guild, "🎭 Обновлены роли", "\n".join(parts), discord.Color.blue(), after)

    if before.timed_out_until != after.timed_out_until:
        if after.timed_out_until:
            until = discord.utils.format_dt(after.timed_out_until, style="R")
            await send_log(after.guild, "🔇 Выдан тайм-аут",
                           f"**Пользователь:** {after.mention}\n**Истекает:** {until}",
                           discord.Color.orange(), after)
        else:
            await send_log(after.guild, "🔊 Снят тайм-аут",
                           f"**Пользователь:** {after.mention}", discord.Color.green(), after)

@bot.event
async def on_message(message: discord.Message):
    if message.author.bot or not message.guild:
        return

    await check_spam(message)

    log_ch_id = db.get_log_channel(message.guild.id)
    if log_ch_id and message.channel.id != log_ch_id:
        parts = [f"**Автор:** {message.author.mention}",
                 f"**Канал:** {message.channel.mention} ([Перейти]({message.jump_url}))"]
        if message.reference and message.reference.resolved and isinstance(message.reference.resolved, discord.Message):
            ref_msg = message.reference.resolved
            parts.append(f"**Ответ на:** {ref_msg.author.mention}: *{(ref_msg.content or '[Файл]')[:100]}*")
        if message.content: parts.append(f"**Текст:** {message.content}")
        if message.attachments:
            files_list = "\n".join([f"• [{a.filename}]({a.url})" for a in message.attachments])
            parts.append(f"**Вложения:**\n{files_list}")
        if message.stickers:
            parts.append(f"**Стикеры:** {', '.join(s.name for s in message.stickers)}")
        await send_log(message.guild, "💬 Новое сообщение", "\n".join(parts),
                       discord.Color.light_grey(), message.author)

    data = db.get_user(message.author.id, message.guild.id)
    new_xp = data["xp"] + random.randint(5, 15)
    new_coins = data["coins"] + random.randint(1, 3)
    next_lvl = data["lvl"] * 100
    if new_xp >= next_lvl:
        new_lvl = data["lvl"] + 1
        new_coins += 50
        db.update_user(message.author.id, message.guild.id, xp=0, lvl=new_lvl, coins=new_coins)
        await message.channel.send(
            f"🎉 {message.author.mention} достиг **{new_lvl} уровня** и получил **50 монет**!",
            delete_after=10)
    else:
        db.update_user(message.author.id, message.guild.id, xp=new_xp, coins=new_coins)

    await bot.process_commands(message)

@bot.event
async def on_message_delete(message: discord.Message):
    if not message.guild or message.author.bot:
        return
    log_ch_id = db.get_log_channel(message.guild.id)
    if log_ch_id and message.channel.id == log_ch_id:
        return
    content = message.content or "*[Без текста]*"
    attachments = "\n".join([f"• [{a.filename}]({a.url})" for a in message.attachments])
    desc = f"**Автор:** {message.author.mention}\n**Канал:** {message.channel.mention}\n**Содержимое:**\n{content}"
    if attachments: desc += f"\n**Вложения:**\n{attachments}"
    await send_log(message.guild, "🗑️ Сообщение удалено", desc, discord.Color.red(), message.author)

@bot.event
async def on_bulk_message_delete(messages: list[discord.Message]):
    if not messages or not messages[0].guild:
        return
    await send_log(messages[0].guild, "🧹 Массовая очистка",
                   f"**Канал:** {messages[0].channel.mention}\n**Удалено:** {len(messages)} шт.",
                   discord.Color.dark_orange())

@bot.event
async def on_message_edit(before: discord.Message, after: discord.Message):
    if not before.guild or before.author.bot or before.content == after.content:
        return
    log_ch_id = db.get_log_channel(before.guild.id)
    if log_ch_id and before.channel.id == log_ch_id:
        return
    desc = (f"**Автор:** {before.author.mention}\n**Канал:** {before.channel.mention} ([Перейти]({after.jump_url}))\n"
            f"**Было:** {before.content or '*[Пусто]*'}\n**Стало:** {after.content or '*[Пусто]*'}")
    await send_log(before.guild, "✏️ Сообщение изменено", desc, discord.Color.gold(), before.author)

@bot.event
async def on_reaction_add(reaction: discord.Reaction, user: discord.User):
    if not reaction.message.guild or user.bot: return
    await send_log(reaction.message.guild, "➕ Добавлена реакция",
                   f"**Пользователь:** {user.mention}\n**Эмодзи:** {reaction.emoji}\n**Сообщение:** [Перейти]({reaction.message.jump_url})",
                   discord.Color.teal(), user)

@bot.event
async def on_reaction_remove(reaction: discord.Reaction, user: discord.User):
    if not reaction.message.guild or user.bot: return
    await send_log(reaction.message.guild, "➖ Удалена реакция",
                   f"**Пользователь:** {user.mention}\n**Эмодзи:** {reaction.emoji}\n**Сообщение:** [Перейти]({reaction.message.jump_url})",
                   discord.Color.dark_teal(), user)

@bot.event
async def on_voice_state_update(member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
    if not member.guild:
        return

    if not member.bot and (before.channel or after.channel):
        db.update_user(member.id, member.guild.id, last_voice=int(time.time()))

    is_afk = (after.channel and after.channel.name == AFK_CHANNEL_NAME) or \
             (before.channel and before.channel.name == AFK_CHANNEL_NAME)

    if not member.bot and not is_afk:
        if before.channel is None and after.channel is not None:
            await send_log(member.guild, "🔊 Вход в войс",
                           f"**Участник:** {member.mention}\n**Канал:** {after.channel.mention}",
                           discord.Color.green(), member)
        elif before.channel is not None and after.channel is None:
            await send_log(member.guild, "🔇 Выход из войса",
                           f"**Участник:** {member.mention}\n**Канал:** {before.channel.mention}",
                           discord.Color.red(), member)
        elif before.channel != after.channel:
            await send_log(member.guild, "🔀 Переход между каналами",
                           f"**Участник:** {member.mention}\n**Из:** {before.channel.mention} → **В:** {after.channel.mention}",
                           discord.Color.blurple(), member)
        else:
            changes = []
            if before.self_mute != after.self_mute:
                changes.append("выключил микрофон 🎙️❌" if after.self_mute else "включил микрофон 🎙️✅")
            if before.self_deaf != after.self_deaf:
                changes.append("выключил звук 🎧❌" if after.self_deaf else "включил звук 🎧✅")
            if before.mute != after.mute:
                changes.append("серверный мут ⛔" if after.mute else "мут снят ✅")
            if before.deaf != after.deaf:
                changes.append("серверно оглушен 🔇" if after.deaf else "оглушение снято 🔊")
            if before.self_stream != after.self_stream:
                changes.append("запустил стрим 🖥️" if after.self_stream else "остановил стрим 🛑")
            if before.self_video != after.self_video:
                changes.append("включил камеру 📹" if after.self_video else "выключил камеру 📷")
            if changes and after.channel:
                await send_log(member.guild, "🎛️ Действие в войсе",
                               f"**Участник:** {member.mention} в {after.channel.mention}\n**Действие:** {', '.join(changes)}",
                               discord.Color.light_grey(), member)

    if after.channel and after.channel.name == "➕ Создать комнату" and not member.bot:
        category = after.channel.category
        temp_channel = await member.guild.create_voice_channel(
            name=f"Комната {member.display_name}", category=category)
        await temp_channel.set_permissions(member, manage_channels=True, move_members=True,
                                           connect=True, view_channel=True)
        await member.move_to(temp_channel)
        bot.temp_channels[temp_channel.id] = member.id
        embed = discord.Embed(title="🎛️ Управление приватной комнатой",
                              description=f"Владелец: {member.mention}",
                              color=discord.Color.blurple())
        await temp_channel.send(embed=embed, view=VoiceControlView(member.id, temp_channel))

    if before.channel and before.channel.id in bot.temp_channels:
        if len(before.channel.members) == 0:
            del bot.temp_channels[before.channel.id]
            try:
                await before.channel.delete()
            except Exception:
                pass

@bot.event
async def on_guild_channel_create(channel: discord.abc.GuildChannel):
    actor = await get_audit_actor(channel.guild, discord.AuditLogAction.channel_create, channel.id)
    by_text = f"\n**Создал:** {actor.mention}" if actor else ""
    await send_log(channel.guild, "📁 Создан канал",
                   f"**Канал:** {channel.mention} (`{channel.name}`){by_text}", discord.Color.green())

@bot.event
async def on_guild_channel_delete(channel: discord.abc.GuildChannel):
    actor = await get_audit_actor(channel.guild, discord.AuditLogAction.channel_delete, channel.id)
    by_text = f"\n**Удалил:** {actor.mention}" if actor else ""
    await send_log(channel.guild, "🗑️ Удален канал",
                   f"**Название:** `{channel.name}`{by_text}", discord.Color.red())

@bot.event
async def on_guild_channel_update(before: discord.abc.GuildChannel, after: discord.abc.GuildChannel):
    if before.name != after.name:
        await send_log(after.guild, "✏️ Переименован канал",
                       f"**Канал:** {after.mention}\n**Было:** `{before.name}`\n**Стало:** `{after.name}`",
                       discord.Color.gold())

@bot.event
async def on_guild_role_create(role: discord.Role):
    actor = await get_audit_actor(role.guild, discord.AuditLogAction.role_create, role.id)
    by_text = f"\n**Создал:** {actor.mention}" if actor else ""
    await send_log(role.guild, "🆕 Создана роль",
                   f"**Роль:** {role.mention} (`{role.name}`){by_text}", discord.Color.green())

@bot.event
async def on_guild_role_delete(role: discord.Role):
    actor = await get_audit_actor(role.guild, discord.AuditLogAction.role_delete, role.id)
    by_text = f"\n**Удалил:** {actor.mention}" if actor else ""
    await send_log(role.guild, "❌ Удалена роль",
                   f"**Название:** `{role.name}`{by_text}", discord.Color.red())

@bot.event
async def on_guild_role_update(before: discord.Role, after: discord.Role):
    if before.name != after.name or before.permissions != after.permissions:
        await send_log(after.guild, "⚙️ Изменена роль",
                       f"**Роль:** {after.mention} (`{before.name}` → `{after.name}`)",
                       discord.Color.gold())

@bot.event
async def on_guild_update(before: discord.Guild, after: discord.Guild):
    if before.name != after.name:
        await send_log(after, "🏰 Изменено название сервера",
                       f"**Было:** `{before.name}`\n**Стало:** `{after.name}`", discord.Color.purple())

@bot.event
async def on_invite_create(invite: discord.Invite):
    if invite.guild:
        inviter = invite.inviter.mention if invite.inviter else "Неизвестно"
        await send_log(invite.guild, "🔗 Создано приглашение",
                       f"**Код:** `{invite.code}`\n**Создал:** {inviter}\n**Канал:** {invite.channel.mention}",
                       discord.Color.blue())

@bot.event
async def on_invite_delete(invite: discord.Invite):
    if invite.guild:
        await send_log(invite.guild, "✂️ Удалено приглашение",
                       f"**Код:** `{invite.code}`", discord.Color.orange())

@bot.event
async def on_thread_create(thread: discord.Thread):
    await send_log(thread.guild, "🧵 Создана ветка",
                   f"**Ветка:** {thread.mention} (`{thread.name}`)\n**Создал:** <@{thread.owner_id}>",
                   discord.Color.green())

@bot.event
async def on_thread_delete(thread: discord.Thread):
    await send_log(thread.guild, "🗑️ Удалена ветка",
                   f"**Ветка:** `{thread.name}`", discord.Color.red())

@bot.event
async def on_guild_emojis_update(guild, before, after):
    added = [e for e in after if e not in before]
    removed = [e for e in before if e not in after]
    if added:
        await send_log(guild, "😀 Добавлены эмодзи",
                       " ".join(str(e) for e in added), discord.Color.green())
    if removed:
        await send_log(guild, "😶 Удалены эмодзи",
                       ", ".join(e.name for e in removed), discord.Color.red())

@bot.event
async def on_app_command_completion(interaction: discord.Interaction, command: app_commands.Command):
    if not interaction.guild or interaction.user.bot:
        return
    channel_text = interaction.channel.mention if interaction.channel else "Неизвестно"
    await send_log(interaction.guild, "⚡ Использована команда",
                   f"**Команда:** `/{command.qualified_name}`\n**Использовал:** {interaction.user.mention}\n**Канал:** {channel_text}",
                   discord.Color.light_grey(), interaction.user)

# ==========================================
# АДМИН-КОМАНДЫ ЧЕРЕЗ ! (СТАРЫЕ)
# ==========================================

@bot.command(name="tech")
async def tech_commands(ctx: commands.Context):
    embed = discord.Embed(
        title="🛠️ Панель команд бота",
        description="Админ-настройка через `!`, пользовательские — через `/`.",
        color=discord.Color.from_rgb(43, 45, 49))
    embed.add_field(name="👑 Админ-настройка (через !)", value="\n".join([
        "`!members` — Список людей и статус",
        "`!voiceafk [дни]` — Кого давно не было в войсах",
        "`!setlogs [#канал]` — Тотальный аудит",
        "`!setvoice` — Канал для приватных комнат",
        "`!setupafk` — Создать/обновить AFK-канал",
        "`!nick @юзер [Ник]` — Сменить/сбросить ник",
        "`!nickall [Ник]` | `!resetnickall` — Массово ники",
        "`!addshop @роль [цена]` | `!delshop @роль` — Магазин",
        "`!addrole @юзер @роль` | `!removerole @юзер @роль` — Роли",
        "`!createrole [название]` | `!deleterole @роль` — Роли",
        "`!givecoins @юзер [сумма]` — Выдать монеты",
        "`!clear [кол-во]` — Очистить чат",
        "`!say [текст]` — Написать от бота"
    ]), inline=False)
    embed.add_field(name="🛡️ Модерация (через !)", value="\n".join([
        "`!ban @юзер [причина]` | `!unban ID` — Бан/разбан",
        "`!massban ID1 ID2 ...` — Массовый бан",
        "`!masskick @u1 @u2 ...` — Массовый кик",
        "`!mute @юзер [мин] [причина]` | `!unmute @юзер` — Мут",
        "`!jail @юзер [причина]` | `!unjail @юзер` — Тюрьма",
        "`!purge [кол-во] [@юзер] [текст]` — Умная очистка",
        "`!resetwarns @юзер` — Сброс варнов",
        "`!funnycase @юзер` — Весёлое наказание",
        "`!staffstats` — Статистика модерации",
        "`!report @юзер причина` — Жалоба в лог",
        "`!announce #канал текст` — Объявление",
        "`!userinfo [@юзер]` | `!roleinfo @роль` — Инфа"
    ]), inline=False)
    embed.add_field(name="📩 Система заявок", value="\n".join([
        "`!ticketpanel [#канал]` — Установить панель заявок",
        "📌 Пользователь выбирает тип → создаётся канал",
        "🔒 Закрыть — кнопка внутри заявки (транскрипт в лог)",
        "➕ Добавить участника — кнопка для админов",
        "📄 Мои заявки — список своих заявок"
    ]), inline=False)
    embed.add_field(name="💰 Экономика (слэш)", value="\n".join([
        "`/profile` — Профиль, баланс, войс",
        "`/daily` | `/work` — Бонусы",
        "`/pay` | `/coinflip` — Переводы и игры",
        "`/shop` | `/buy` — Магазин ролей"
    ]), inline=False)
    embed.add_field(name="🎭 Соц., Модерация (слэш)", value="\n".join([
        "`/members` | `/voiceafk` — Активность",
        "`/rep` | `/top` — Репутация и топ",
        "`/remind` | `/giveaway` — Напоминания и розыгрыши",
        "`/warn` | `/warns` | `/timeout` | `/kick` — Модерация",
        "`/purge` `/jail` `/unjail` `/mute` `/unmute` `/report`",
        "`/funnycase` `/userinfo` `/roleinfo` `/staffstats`",
        "`/hug` `/pat` `/slap` `/kiss` `/cuddle` `/8ball`"
    ]), inline=False)
    embed.add_field(name="☃️ Авто-фишки", value="Анти-спам «Снежный ком» (6 сообщений / 5 сек = мут 5 мин)\n"
                                               "Авто-мут на 1 час за 3 варна (счётчик сбрасывается)",
                     inline=False)
    embed.set_footer(text=f"Запросил: {ctx.author.display_name}", icon_url=ctx.author.display_avatar.url)
    await ctx.send(embed=embed)

async def build_members_embeds(guild: discord.Guild):
    humans = [m for m in guild.members if not m.bot]
    humans.sort(key=lambda m: (m.status == discord.Status.offline, m.display_name.lower()))
    lines = []
    status_icons = {discord.Status.online: "🟢", discord.Status.idle: "🟡",
                    discord.Status.dnd: "🔴", discord.Status.offline: "⚫"}
    for idx, m in enumerate(humans, 1):
        icon = status_icons.get(m.status, "⚫")
        data = db.get_user(m.id, guild.id)
        voice_info = f"🔊 сейчас в **{m.voice.channel.name}**" if (m.voice and m.voice.channel) else f"войс: {format_time_ago(data['last_voice'])}"
        lines.append(f"**{idx}.** {icon} {m.mention} (`{m.name}`) — {voice_info}")
    embeds = []
    for i in range(0, len(lines), 25):
        chunk = lines[i:i+25]
        embeds.append(discord.Embed(
            title=f"👥 Все люди ({len(humans)} чел.) — стр. {i//25+1}",
            description="\n".join(chunk) or "Участников нет.",
            color=discord.Color.blurple()))
    return embeds

async def build_voiceafk_embeds(guild: discord.Guild, min_days: int = 0):
    humans = [m for m in guild.members if not m.bot]
    now = int(time.time()); min_seconds = min_days * 86400
    inactive_list = []
    for m in humans:
        if m.voice and m.voice.channel: continue
        data = db.get_user(m.id, guild.id)
        last_v = data["last_voice"]
        diff = now - last_v if last_v > 0 else 999999999
        if diff >= min_seconds:
            inactive_list.append((m, last_v, diff))
    inactive_list.sort(key=lambda x: x[1])
    lines = [f"**{idx}.** {m.mention} (`{m.display_name}`) — **{format_time_ago(last_v)}**"
             for idx, (m, last_v, _) in enumerate(inactive_list, 1)]
    title_suffix = f" (более {min_days} дн.)" if min_days > 0 else ""
    if not lines:
        return [discord.Embed(title=f"🔇 Неактивные{title_suffix}",
                              description="Все недавно были в войсе!", color=discord.Color.green())]
    embeds = []
    for i in range(0, len(lines), 25):
        embeds.append(discord.Embed(
            title=f"🔇 Давно не были в войсах{title_suffix} ({len(lines)} чел.) — стр. {i//25+1}",
            description="\n".join(lines[i:i+25]), color=discord.Color.orange()))
    return embeds

@bot.command(name="members")
async def members_prefix(ctx: commands.Context):
    for emb in (await build_members_embeds(ctx.guild))[:5]:
        await ctx.send(embed=emb)

@bot.tree.command(name="members", description="Показать всех людей и их войс-активность")
async def members_slash(interaction: discord.Interaction):
    await interaction.response.defer()
    await interaction.followup.send(embeds=(await build_members_embeds(interaction.guild))[:5])

@bot.command(name="voiceafk")
async def voiceafk_prefix(ctx: commands.Context, days: int = 0):
    for emb in (await build_voiceafk_embeds(ctx.guild, days))[:5]:
        await ctx.send(embed=emb)

@bot.tree.command(name="voiceafk", description="Кто давно не был в войсах")
async def voiceafk_slash(interaction: discord.Interaction, days: int = 0):
    await interaction.response.defer()
    await interaction.followup.send(embeds=(await build_voiceafk_embeds(interaction.guild, days))[:5])

@bot.command(name="setlogs")
@commands.has_permissions(administrator=True)
async def setlogs_prefix(ctx: commands.Context, channel: discord.TextChannel = None):
    try:
        if channel is None:
            overwrites = {
                ctx.guild.default_role: discord.PermissionOverwrite(read_messages=False),
                ctx.guild.me: discord.PermissionOverwrite(read_messages=True, send_messages=True, embed_links=True)
            }
            channel = await ctx.guild.create_text_channel(name="📜・аудит-логи", overwrites=overwrites)
        db.set_log_channel(ctx.guild.id, channel.id)
        await ctx.send(f"✅ Логи включены: {channel.mention}")
        await send_log(ctx.guild, "✅ Аудит активирован",
                       f"Администратор {ctx.author.mention} включил запись.", discord.Color.green(), ctx.author)
    except discord.Forbidden:
        await ctx.send("❌ Нет прав на создание канала.")

@bot.command(name="setvoice")
@commands.has_permissions(administrator=True)
async def setvoice_prefix(ctx: commands.Context):
    try:
        channel = await ctx.guild.create_voice_channel(name="➕ Создать комнату")
        await ctx.send(f"✅ Готово! {channel.mention} — зайдите, чтобы создать комнату.")
    except discord.Forbidden:
        await ctx.send("❌ Нет прав на создание голосовых каналов.")

@bot.command(name="setupafk")
@commands.has_permissions(administrator=True)
async def setupafk_prefix(ctx: commands.Context):
    channel, created = await setup_afk_channel(ctx.guild)
    if not channel:
        return await ctx.send("❌ Не удалось создать AFK-канал. Проверь права бота.")
    status = "создан" if created else "обновлён (права перезаписаны)"
    await ctx.send(f"✅ AFK-канал {status}: {channel.mention}\nВ нём никто не может говорить или слышать.")

@bot.command(name="ticketpanel")
@commands.has_permissions(administrator=True)
async def ticketpanel_prefix(ctx: commands.Context, channel: discord.TextChannel = None):
    target = channel or ctx.channel
    embed = discord.Embed(
        title="📩 Система заявок",
        description=("Выберите тип в меню ниже — бот создаст приватный канал.\n\n" +
                     "\n".join(f"{i['emoji']} **{i['label']}**" for i in TICKET_TYPES.values())),
        color=discord.Color.blurple())
    embed.set_footer(text="По вопросам — к администрации.")
    await target.send(embed=embed, view=TicketPanelView())
    if channel and channel != ctx.channel:
        await ctx.send(f"✅ Панель отправлена в {channel.mention}.")

@bot.command(name="nick")
@commands.has_permissions(manage_nicknames=True)
async def nick_prefix(ctx: commands.Context, member: discord.Member, *, new_nick: str = None):
    try:
        old_name = member.display_name
        await member.edit(nick=new_nick)
        if new_nick:
            await ctx.send(f"✅ `{old_name}` → **{new_nick}**.")
        else:
            await ctx.send(f"✅ Ник {member.mention} сброшен.")
    except discord.Forbidden:
        await ctx.send("❌ Не могу сменить ник (иерархия/владелец).")

@bot.command(name="nickall")
@commands.has_permissions(administrator=True)
async def nickall_prefix(ctx: commands.Context, *, new_nick: str):
    msg = await ctx.send(f"⏳ Меняю ники на **{new_nick}**...")
    changed = failed = 0
    for member in ctx.guild.members:
        if member.bot: continue
        try:
            await member.edit(nick=new_nick); changed += 1; await asyncio.sleep(0.3)
        except Exception:
            failed += 1
    await msg.edit(content=f"✅ Изменено: **{changed}**, пропущено: **{failed}**.")

@bot.command(name="resetnickall")
@commands.has_permissions(administrator=True)
async def resetnickall_prefix(ctx: commands.Context):
    msg = await ctx.send("⏳ Сбрасываю ники...")
    changed = 0
    for member in ctx.guild.members:
        if member.bot or member.nick is None: continue
        try:
            await member.edit(nick=None); changed += 1; await asyncio.sleep(0.3)
        except Exception:
            pass
    await msg.edit(content=f"✅ Сброшено у **{changed}** участников.")

@bot.command(name="addshop")
@commands.has_permissions(administrator=True)
async def addshop_prefix(ctx: commands.Context, role: discord.Role, price: int):
    db.cursor.execute("INSERT OR REPLACE INTO shop (role_id, guild_id, price) VALUES (?, ?, ?)",
                      (role.id, ctx.guild.id, price))
    db.conn.commit()
    await ctx.send(f"✅ {role.mention} в магазине за **{price} монет**.")

@bot.command(name="delshop")
@commands.has_permissions(administrator=True)
async def delshop_prefix(ctx: commands.Context, role: discord.Role):
    db.cursor.execute("DELETE FROM shop WHERE role_id = ? AND guild_id = ?", (role.id, ctx.guild.id))
    db.conn.commit()
    await ctx.send(f"🗑️ {role.mention} удалена из магазина.")

@bot.command(name="givecoins")
@commands.has_permissions(administrator=True)
async def givecoins_prefix(ctx: commands.Context, member: discord.Member, amount: int):
    if member.bot:
        return await ctx.send("❌ Ботам нельзя.")
    data = db.get_user(member.id, ctx.guild.id)
    db.update_user(member.id, ctx.guild.id, coins=data["coins"] + amount)
    await ctx.send(f"💰 {member.mention} получил **{amount} монет**.")

@bot.command(name="clear")
@commands.has_permissions(manage_messages=True)
async def clear_prefix(ctx: commands.Context, amount: int = 10):
    deleted = await ctx.channel.purge(limit=amount + 1)
    await ctx.send(f"🧹 Удалено: **{len(deleted) - 1}**", delete_after=5)

@bot.command(name="say")
@commands.has_permissions(administrator=True)
async def say_prefix(ctx: commands.Context, *, text: str):
    try:
        await ctx.message.delete()
    except Exception:
        pass
    await ctx.send(text)

# ==========================================
# СЛЭШ-КОМАНДЫ (СТАРЫЕ)
# ==========================================

@bot.tree.command(name="nick", description="Сменить ник участнику")
@app_commands.checks.has_permissions(manage_nicknames=True)
async def nick_slash(interaction: discord.Interaction, member: discord.Member, new_nick: str = None):
    try:
        await member.edit(nick=new_nick)
        text = f"✅ Ник {member.mention} → **{new_nick}**." if new_nick else f"✅ Ник {member.mention} сброшен."
        await interaction.response.send_message(text, ephemeral=True)
    except discord.Forbidden:
        await interaction.response.send_message("❌ Не хватает прав.", ephemeral=True)

@bot.tree.command(name="profile", description="Профиль, баланс, репутация, войс")
async def profile(interaction: discord.Interaction, member: discord.Member = None):
    target = member or interaction.user
    if target.bot:
        return await interaction.response.send_message("❌ У ботов нет профиля.", ephemeral=True)
    data = db.get_user(target.id, interaction.guild.id)
    voice_status = (f"Сейчас в {target.voice.channel.mention}"
                    if (target.voice and target.voice.channel)
                    else format_time_ago(data["last_voice"]))
    embed = discord.Embed(title=f"Карточка: {target.display_name}", color=discord.Color.blurple())
    embed.set_thumbnail(url=target.display_avatar.url)
    embed.add_field(name="⭐ Уровень", value=f"**{data['lvl']}** ({data['xp']}/{data['lvl']*100} XP)", inline=True)
    embed.add_field(name="🪙 Баланс", value=f"**{data['coins']}** монет", inline=True)
    embed.add_field(name="❤️ Репутация", value=f"**+{data['rep']}**", inline=True)
    embed.add_field(name="🔊 В войсе", value=voice_status, inline=True)
    embed.add_field(name="⚠️ Варны", value=f"{data['warns']} шт.", inline=True)
    await interaction.response.send_message(embed=embed)

@bot.tree.command(name="daily", description="Ежедневная награда")
@app_commands.checks.cooldown(1, 86400)
async def daily(interaction: discord.Interaction):
    data = db.get_user(interaction.user.id, interaction.guild.id)
    bonus = random.randint(250, 500)
    db.update_user(interaction.user.id, interaction.guild.id, coins=data["coins"] + bonus)
    await interaction.response.send_message(f"🎁 Ежедневный бонус: **+{bonus} монет**!")

@bot.tree.command(name="work", description="Подработка")
@app_commands.checks.cooldown(1, 3600)
async def work(interaction: discord.Interaction):
    data = db.get_user(interaction.user.id, interaction.guild.id)
    earned = random.randint(60, 180)
    db.update_user(interaction.user.id, interaction.guild.id, coins=data["coins"] + earned)
    await interaction.response.send_message(f"💼 Заработано: **{earned} монет**!")

@bot.tree.command(name="pay", description="Перевести монеты")
async def pay(interaction: discord.Interaction, member: discord.Member, amount: int):
    if amount <= 0 or member.bot or member.id == interaction.user.id:
        return await interaction.response.send_message("❌ Некорректно.", ephemeral=True)
    sender = db.get_user(interaction.user.id, interaction.guild.id)
    if sender["coins"] < amount:
        return await interaction.response.send_message("❌ Недостаточно монет.", ephemeral=True)
    receiver = db.get_user(member.id, interaction.guild.id)
    db.update_user(interaction.user.id, interaction.guild.id, coins=sender["coins"] - amount)
    db.update_user(member.id, interaction.guild.id, coins=receiver["coins"] + amount)
    await interaction.response.send_message(f"💸 {interaction.user.mention} → **{amount} монет** → {member.mention}!")

@bot.tree.command(name="coinflip", description="Орёл или решка")
async def coinflip(interaction: discord.Interaction, bet: int):
    data = db.get_user(interaction.user.id, interaction.guild.id)
    if bet <= 0 or data["coins"] < bet:
        return await interaction.response.send_message("❌ Неверная ставка.", ephemeral=True)
    if random.choice([True, False]):
        db.update_user(interaction.user.id, interaction.guild.id, coins=data["coins"] + bet)
        await interaction.response.send_message(f"🪙 Орёл! **+{bet}**!")
    else:
        db.update_user(interaction.user.id, interaction.guild.id, coins=data["coins"] - bet)
        await interaction.response.send_message(f"🪙 Решка! **-{bet}**.")

@bot.tree.command(name="shop", description="Магазин ролей")
async def shop(interaction: discord.Interaction):
    db.cursor.execute("SELECT role_id, price FROM shop WHERE guild_id = ?", (interaction.guild.id,))
    items = db.cursor.fetchall()
    if not items:
        return await interaction.response.send_message("🛒 Магазин пуст.")
    embed = discord.Embed(title="🛒 Магазин", color=discord.Color.gold())
    for role_id, price in items:
        role = interaction.guild.get_role(role_id)
        if role:
            embed.add_field(name=role.name, value=f"**{price} монет** — `/buy`", inline=False)
    await interaction.response.send_message(embed=embed)

@bot.tree.command(name="buy", description="Купить роль")
async def buy(interaction: discord.Interaction, role: discord.Role):
    db.cursor.execute("SELECT price FROM shop WHERE role_id = ? AND guild_id = ?",
                      (role.id, interaction.guild.id))
    item = db.cursor.fetchone()
    if not item:
        return await interaction.response.send_message("❌ Не продаётся.", ephemeral=True)
    price = item[0]
    data = db.get_user(interaction.user.id, interaction.guild.id)
    if data["coins"] < price:
        return await interaction.response.send_message("❌ Не хватает монет.", ephemeral=True)
    await interaction.user.add_roles(role)
    db.update_user(interaction.user.id, interaction.guild.id, coins=data["coins"] - price)
    await interaction.response.send_message(f"🎉 Куплена {role.mention} за **{price}**!")

@bot.tree.command(name="rep", description="+1 репутация")
@app_commands.checks.cooldown(1, 43200)
async def rep(interaction: discord.Interaction, member: discord.Member):
    if member.bot or member.id == interaction.user.id:
        return await interaction.response.send_message("❌ Себе/боту нельзя.", ephemeral=True)
    data = db.get_user(member.id, interaction.guild.id)
    db.update_user(member.id, interaction.guild.id, rep=data["rep"] + 1)
    await interaction.response.send_message(f"❤️ {interaction.user.mention} повысил репутацию {member.mention}! (Всего: **{data['rep']+1}**)")

@bot.tree.command(name="top", description="Топ-10 по уровню")
async def top(interaction: discord.Interaction):
    db.cursor.execute(
        "SELECT user_id, lvl, xp, coins FROM users WHERE guild_id = ? ORDER BY lvl DESC, xp DESC LIMIT 10",
        (interaction.guild.id,))
    rows = db.cursor.fetchall()
    embed = discord.Embed(title=f"🏆 Топ {interaction.guild.name}", color=discord.Color.gold())
    lines = []
    for idx, (uid, lvl, xp, coins) in enumerate(rows, 1):
        user = interaction.guild.get_member(uid)
        if user and user.bot: continue
        name = user.display_name if user else f"ID: {uid}"
        lines.append(f"**{idx}. {name}** — Ур. `{lvl}` ({xp} XP) | 🪙 `{coins}`")
    embed.description = "\n".join(lines) or "Нет данных."
    await interaction.response.send_message(embed=embed)

@bot.tree.command(name="remind", description="Напоминание через N минут")
async def remind(interaction: discord.Interaction, minutes: int, text: str):
    await interaction.response.send_message(f"⏰ Напомню через **{minutes} мин.**: *{text}*", ephemeral=True)
    await asyncio.sleep(minutes * 60)
    await interaction.channel.send(f"🔔 {interaction.user.mention}, напоминание: **{text}**")

class GiveawayView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        self.participants = set()

    @discord.ui.button(label="Участвовать 🎉", style=discord.ButtonStyle.green)
    async def join_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.bot: return
        if interaction.user.id in self.participants:
            await interaction.response.send_message("Вы уже участвуете!", ephemeral=True)
        else:
            self.participants.add(interaction.user.id)
            await interaction.response.send_message("✅ Записаны!", ephemeral=True)

@bot.tree.command(name="giveaway", description="Розыгрыш приза")
@app_commands.checks.has_permissions(manage_guild=True)
async def giveaway(interaction: discord.Interaction, minutes: int, prize: str):
    view = GiveawayView()
    embed = discord.Embed(title="🎉 РОЗЫГРЫШ!",
                          description=f"Приз: **{prize}**\nДлительность: **{minutes} мин.**\nЖмите кнопку!",
                          color=discord.Color.magenta())
    await interaction.response.send_message(embed=embed, view=view)
    await asyncio.sleep(minutes * 60)
    if not view.participants:
        await interaction.channel.send(f"😢 Розыгрыш **{prize}** — никто не участвовал.")
    else:
        winner_id = random.choice(list(view.participants))
        await interaction.channel.send(f"🎊 Поздравляем <@{winner_id}>! Вы выиграли **{prize}**!")

@bot.tree.command(name="serverinfo", description="Информация о сервере")
async def serverinfo(interaction: discord.Interaction):
    g = interaction.guild
    embed = discord.Embed(title=f"Сервер: {g.name}", color=discord.Color.teal())
    if g.icon: embed.set_thumbnail(url=g.icon.url)
    embed.add_field(name="👑 Владелец", value=g.owner.mention, inline=True)
    embed.add_field(name="👥 Участников", value=str(g.member_count), inline=True)
    embed.add_field(name="💬 Каналов", value=str(len(g.channels)), inline=True)
    await interaction.response.send_message(embed=embed)

# ==========================================
# МОДЕРАЦИЯ (СЛЭШ)
# ==========================================

@bot.tree.command(name="warn", description="Выдать предупреждение")
@app_commands.checks.has_permissions(moderate_members=True)
async def warn(interaction: discord.Interaction, member: discord.Member, reason: str = "Нарушение правил"):
    if member.bot:
        return await interaction.response.send_message("❌ Ботам нельзя.", ephemeral=True)
    data = db.get_user(member.id, interaction.guild.id)
    new_warns = data["warns"] + 1
    db.update_user(member.id, interaction.guild.id, warns=new_warns)
    staff_actions["warn"] += 1
    await interaction.response.send_message(f"⚠️ {member.mention} получил варн (**{new_warns}/3**). Причина: **{reason}**")
    await send_log(interaction.guild, "⚠️ Warn",
                   f"**Нарушитель:** {member.mention}\n**Модератор:** {interaction.user.mention}\n"
                   f"**Всего:** {new_warns}\n**Причина:** {reason}",
                   discord.Color.orange(), member)

    if new_warns >= 3:
        try:
            await member.timeout(datetime.timedelta(hours=1), reason="Авто-мут: 3 варна")
            db.update_user(member.id, interaction.guild.id, warns=0)
            await interaction.channel.send(
                f"⚖️ {member.mention} получил авто-мут на **1 час** за **3 предупреждения**. Счётчик сброшен.")
            await send_log(interaction.guild, "⚖️ Авто-мут за 3 варна",
                           f"**Нарушитель:** {member.mention}\n**Модератор:** {interaction.user.mention}\n"
                           f"**Причина:** {reason}", discord.Color.dark_red(), member)
        except discord.Forbidden:
            await interaction.channel.send("⚠️ Не смог выдать авто-мут (иерархия).")

@bot.tree.command(name="warns", description="Список предупреждений")
async def warns(interaction: discord.Interaction, member: discord.Member = None):
    target = member or interaction.user
    data = db.get_user(target.id, interaction.guild.id)
    await interaction.response.send_message(f"📋 У {target.mention} варнов: **{data['warns']}**")

@bot.tree.command(name="kick", description="Кикнуть участника")
@app_commands.checks.has_permissions(kick_members=True)
async def kick(interaction: discord.Interaction, member: discord.Member, reason: str = "Не указана"):
    await member.kick(reason=reason)
    staff_actions["kick"] += 1
    await interaction.response.send_message(f"👢 {member.mention} кикнут. Причина: **{reason}**")

@bot.tree.command(name="timeout", description="Мут в минутах")
@app_commands.checks.has_permissions(moderate_members=True)
async def timeout(interaction: discord.Interaction, member: discord.Member, minutes: int, reason: str = "Не указана"):
    await member.timeout(datetime.timedelta(minutes=minutes), reason=reason)
    staff_actions["timeout"] += 1
    await interaction.response.send_message(f"🔇 {member.mention} в муте на **{minutes} мин.** Причина: {reason}")

@bot.tree.command(name="purge", description="🧹 Умная очистка сообщений с фильтрами")
@app_commands.checks.has_permissions(manage_messages=True)
async def purge(
    interaction: discord.Interaction,
    amount: app_commands.Range[int, 1, 500] = 50,
    member: discord.Member = None,
    contains: str = None,
    bots_only: bool = False
):
    await interaction.response.defer(ephemeral=True)

    def check(msg: discord.Message):
        if member and msg.author.id != member.id: return False
        if bots_only and not msg.author.bot: return False
        if contains and contains.lower() not in msg.content.lower(): return False
        return True

    try:
        deleted = await interaction.channel.purge(limit=amount, check=check, bulk=True)
        await interaction.followup.send(
            f"🧹 Удалено **{len(deleted)}** сообщений "
            f"{f'от {member.mention} ' if member else ''}"
            f"{f'с текстом «{contains}»' if contains else ''}.",
            ephemeral=True)
        await send_log(interaction.guild, "🧹 Умная очистка",
                       f"**Модератор:** {interaction.user.mention}\n"
                       f"**Канал:** {interaction.channel.mention}\n"
                       f"**Удалено:** {len(deleted)}",
                       discord.Color.dark_orange(), interaction.user)
    except discord.Forbidden:
        await interaction.followup.send("❌ Нет прав на удаление.", ephemeral=True)

@bot.tree.command(name="jail", description="🚔 Посадить участника в тюрьму")
@app_commands.checks.has_permissions(administrator=True)
async def jail(interaction: discord.Interaction, member: discord.Member, reason: str = "Не указана"):
    if member.bot or member == interaction.user:
        return await interaction.response.send_message("❌ Нельзя.", ephemeral=True)

    jail_cat = discord.utils.get(interaction.guild.categories, name="🚔・Тюрьма")
    if not jail_cat:
        jail_cat = await interaction.guild.create_category("🚔・Тюрьма")

    overwrites = {
        interaction.guild.default_role: discord.PermissionOverwrite(view_channel=False),
        member: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True),
        interaction.guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_channels=True),
    }
    cell = await interaction.guild.create_text_channel(
        name=f"камера-{member.name}"[:50], category=jail_cat, overwrites=overwrites,
        topic=f"Заключённый: {member} | Причина: {reason}")

    for ch in interaction.guild.text_channels:
        if ch == cell: continue
        try:
            await ch.set_permissions(member, send_messages=False, view_channel=True)
        except Exception:
            pass

    staff_actions["jail"] += 1
    await cell.send(f"🔒 {member.mention}, вы арестованы.\n**Причина:** {reason}\n"
                    f"Освободить может администратор командой `/unjail`.")
    await interaction.response.send_message(f"🚔 {member.mention} отправлен в {cell.mention}.")
    await send_log(interaction.guild, "🚔 Арест",
                   f"**Нарушитель:** {member.mention}\n**Модератор:** {interaction.user.mention}\n"
                   f"**Причина:** {reason}", discord.Color.dark_red(), member)

@bot.tree.command(name="unjail", description="🔓 Освободить участника из тюрьмы")
@app_commands.checks.has_permissions(administrator=True)
async def unjail(interaction: discord.Interaction, member: discord.Member):
    jail_cat = discord.utils.get(interaction.guild.categories, name="🚔・Тюрьма")
    if not jail_cat:
        return await interaction.response.send_message("❌ Тюрьмы нет.", ephemeral=True)

    cell = discord.utils.get(jail_cat.text_channels, name=f"камера-{member.name}"[:50])
    if cell:
        await cell.delete(reason=f"Освобождён {interaction.user}")

    for ch in interaction.guild.text_channels:
        try:
            await ch.set_permissions(member, overwrite=None)
        except Exception:
            pass

    await interaction.response.send_message(f"🔓 {member.mention} освобождён. Свобода!")
    await send_log(interaction.guild, "🔓 Освобождение",
                   f"**Участник:** {member.mention}\n**Освободил:** {interaction.user.mention}",
                   discord.Color.green(), member)

@bot.tree.command(name="mute", description="🔇 Замутить участника на N минут")
@app_commands.checks.has_permissions(moderate_members=True)
async def mute(interaction: discord.Interaction, member: discord.Member,
               minutes: app_commands.Range[int, 1, 40320], reason: str = "Не указана"):
    if member.bot:
        return await interaction.response.send_message("❌ Ботам нельзя.", ephemeral=True)
    await member.timeout(datetime.timedelta(minutes=minutes), reason=reason)
    staff_actions["mute"] += 1
    await interaction.response.send_message(
        f"🔇 {member.mention} замучен на **{minutes} мин.**\n**Причина:** {reason}")
    await send_log(interaction.guild, "🔇 Мут",
                   f"**Нарушитель:** {member.mention}\n**Модератор:** {interaction.user.mention}\n"
                   f"**Время:** {minutes} мин.\n**Причина:** {reason}",
                   discord.Color.orange(), member)

@bot.tree.command(name="unmute", description="🔊 Снять мут")
@app_commands.checks.has_permissions(moderate_members=True)
async def unmute(interaction: discord.Interaction, member: discord.Member):
    await member.timeout(None, reason=f"Снято {interaction.user}")
    await interaction.response.send_message(f"🔊 {member.mention} размучен.")

class ReportModal(discord.ui.Modal, title="📢 Жалоба на участника"):
    target = discord.ui.TextInput(label="ID / @упоминание нарушителя", max_length=100)
    reason = discord.ui.TextInput(label="Что случилось?", style=discord.TextStyle.paragraph, max_length=800)

    async def on_submit(self, interaction: discord.Interaction):
        raw = self.target.value.strip().strip("<@!>")
        try:
            uid = int(raw)
        except ValueError:
            return await interaction.response.send_message("❌ Некорректный ID.", ephemeral=True)
        violator = interaction.guild.get_member(uid)
        name = violator.mention if violator else f"`ID {uid}`"
        desc = (f"**Нарушитель:** {name}\n"
                f"**Отправитель:** {interaction.user.mention} (`{interaction.user.id}`)\n"
                f"**Канал:** {interaction.channel.mention}\n\n"
                f"**Причина:**\n{self.reason.value}")
        await send_log(interaction.guild, "🚨 Жалоба", desc, discord.Color.red(), interaction.user)
        await interaction.response.send_message("✅ Жалоба отправлена администрации. Спасибо!", ephemeral=True)

@bot.tree.command(name="report", description="📢 Пожаловаться на нарушителя")
async def report(interaction: discord.Interaction):
    await interaction.response.send_modal(ReportModal())

@bot.tree.command(name="funnycase", description="🎲 Случайное весёлое наказание (для настроения)")
@app_commands.checks.has_permissions(administrator=True)
async def funnycase(interaction: discord.Interaction, member: discord.Member):
    if member.bot or member == interaction.user:
        return await interaction.response.send_message("❌ Нельзя.", ephemeral=True)
    cases = [
        ("🍌 Банан", f"{member.mention} получает банан-пощёчину! 🍌", discord.Color.gold(), None),
        ("🦆 Утёнок", f"{member.mention} переименован в Утёнка на 10 минут!", discord.Color.yellow(), "🦆 Утёнок"),
        ("🎩 Шляпа", f"{member.mention} должен носить шляпу (шутка, но осадочек остался).", discord.Color.purple(), None),
        ("🧦 Носки", f"{member.mention} получает титул «Хранитель грязных носков».", discord.Color.dark_green(), None),
        ("🐸 Жаба", f"Ква! {member.mention} теперь официально Жаба на 5 минут.", discord.Color.green(), None),
        ("🍕 Пицца", f"{member.mention} лишён пиццы навсегда (шутка).", discord.Color.orange(), None),
    ]
    title, text, color, nick = random.choice(cases)
    if nick:
        try:
            await member.edit(nick=nick)
            asyncio.create_task(_restore_nick(member, 600))
        except Exception:
            pass
    embed = discord.Embed(title=f"🎲 Случайный приговор: {title}", description=text, color=color)
    await interaction.response.send_message(embed=embed)

async def _restore_nick(member: discord.Member, seconds: int):
    await asyncio.sleep(seconds)
    try:
        await member.edit(nick=None)
    except Exception:
        pass

@bot.tree.command(name="userinfo", description="📊 Подробная инфа о пользователе")
async def userinfo(interaction: discord.Interaction, member: discord.Member = None):
    target = member or interaction.user
    data = db.get_user(target.id, interaction.guild.id)
    roles = [r.mention for r in target.roles if not r.is_default()][:15]
    flags = [f.name for f in target.public_flags if f.value][:5]
    embed = discord.Embed(title=f"👤 {target.display_name}",
                          color=target.color if target.color != discord.Color.default() else discord.Color.blurple())
    embed.set_thumbnail(url=target.display_avatar.url)
    embed.add_field(name="🆔 ID", value=f"`{target.id}`", inline=True)
    embed.add_field(name="📅 Аккаунт создан", value=discord.utils.format_dt(target.created_at, "R"), inline=True)
    embed.add_field(name="📥 Зашёл на сервер",
                    value=discord.utils.format_dt(target.joined_at, "R") if target.joined_at else "?", inline=True)
    embed.add_field(name="⭐ Уровень", value=f"**{data['lvl']}**", inline=True)
    embed.add_field(name="⚠️ Варны", value=f"**{data['warns']}**", inline=True)
    embed.add_field(name="🔊 Войс",
                    value=target.voice.channel.mention if (target.voice and target.voice.channel) else "не в войсе",
                    inline=True)
    embed.add_field(name=f"🎭 Роли ({len(roles)})", value=" ".join(roles) or "нет", inline=False)
    if flags:
        embed.add_field(name="🏷️ Флаги", value=", ".join(flags), inline=False)
    await interaction.response.send_message(embed=embed)

@bot.tree.command(name="roleinfo", description="📊 Информация о роли")
async def roleinfo(interaction: discord.Interaction, role: discord.Role):
    embed = discord.Embed(title=f"🎭 {role.name}",
                          color=role.color if role.color != discord.Color.default() else discord.Color.blurple())
    embed.add_field(name="🆔 ID", value=f"`{role.id}`", inline=True)
    embed.add_field(name="👥 Участников", value=str(len(role.members)), inline=True)
    embed.add_field(name="📅 Создана", value=discord.utils.format_dt(role.created_at, "R"), inline=True)
    embed.add_field(name="🎨 Цвет", value=f"`{role.color}`", inline=True)
    embed.add_field(name="🔒 Управляемая", value="да" if role.managed else "нет", inline=True)
    embed.add_field(name="📌 Позиция", value=f"#{role.position}", inline=True)
    perms = [p[0].replace('_', ' ') for p in role.permissions if p[1]][:15]
    embed.add_field(name="⚙️ Ключевые права", value=", ".join(perms) or "нет", inline=False)
    await interaction.response.send_message(embed=embed)

@bot.tree.command(name="staffstats", description="👑 Статистика модерации сервера (по сессии)")
@app_commands.checks.has_permissions(administrator=True)
async def staffstats(interaction: discord.Interaction):
    embed = discord.Embed(title="👑 Статистика модерации (с момента запуска бота)",
                          color=discord.Color.gold())
    embed.description = "\n".join(
        f"**{k.capitalize()}:** {v}" for k, v in staff_actions.items()) or "Пока пусто."
    embed.set_footer(text="Сбрасывается при рестарте бота")
    await interaction.response.send_message(embed=embed)

# ==========================================
# СОЦ-КОМАНДЫ (СЛЭШ)
# ==========================================

async def _fetch_anime_img(category: str) -> str:
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(f"https://nekos.best/api/v2/{category}",
                                   timeout=aiohttp.ClientTimeout(total=5)) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    return data["results"][0]["url"]
    except Exception:
        pass
    return ""

def _social_cmd(name: str, category: str, emoji: str, verb: str, self_verb: str = None):
    @bot.tree.command(name=name, description=f"{emoji} {verb}")
    async def _cmd(interaction: discord.Interaction, member: discord.Member = None):
        target = member or interaction.user
        img = await _fetch_anime_img(category)
        if target.id == interaction.user.id:
            text = f"{interaction.user.mention} {self_verb or verb} сам себя {emoji}"
        else:
            text = f"{interaction.user.mention} {verb} {target.mention} {emoji}"
        embed = discord.Embed(description=text, color=discord.Color.pink())
        if img:
            embed.set_image(url=img)
        await interaction.response.send_message(embed=embed)

_social_cmd("hug", "hug", "🤗", "обнимает")
_social_cmd("pat", "pat", "🫳", "гладит")
_social_cmd("slap", "slap", "👋", "шлёпает")
_social_cmd("kiss", "kiss", "💋", "целует")
_social_cmd("cuddle", "cuddle", "🫂", "обнимается с")

@bot.tree.command(name="8ball", description="🎱 Задай вопрос магическому шару")
async def ball8(interaction: discord.Interaction, question: str):
    answers = [
        "✅ Да, определенно.", "✅ Без сомнений.", "✅ Определённо да.",
        "🤔 Не могу сказать сейчас.", "🤔 Спроси позже.", "🤔 Не уверен.",
        "❌ Нет.", "❌ Определённо нет.", "❌ Даже не думай.",
        "😅 Лучше не знать ответ.", "🎲 50/50.", "🔮 Всё в твоих руках."
    ]
    embed = discord.Embed(title="🎱 Магический шар",
                          description=f"**Вопрос:** {question}\n**Ответ:** {random.choice(answers)}",
                          color=discord.Color.dark_purple())
    await interaction.response.send_message(embed=embed)

# ==========================================
# УПРАВЛЕНИЕ РОЛЯМИ
# ==========================================

def can_manage_target_role(guild: discord.Guild, actor: discord.Member, role: discord.Role) -> bool:
    bot_member = guild.me
    if role.is_default() or role.managed: return False
    if bot_member is None or not bot_member.guild_permissions.manage_roles: return False
    if role >= bot_member.top_role: return False
    if actor.id != guild.owner_id and role >= actor.top_role: return False
    return True

@bot.command(name="addrole")
@commands.has_permissions(manage_roles=True)
async def addrole_prefix(ctx: commands.Context, member: discord.Member, role: discord.Role):
    if not can_manage_target_role(ctx.guild, ctx.author, role):
        return await ctx.send("❌ Нельзя выдать: проверь иерархию.")
    if role in member.roles:
        return await ctx.send(f"ℹ️ У {member.mention} уже есть {role.mention}.")
    try:
        await member.add_roles(role, reason=f"Выдано {ctx.author}")
        await ctx.send(f"✅ {role.mention} → {member.mention}.")
    except discord.Forbidden:
        await ctx.send("❌ Нет прав.")
    except discord.HTTPException as e:
        await ctx.send(f"❌ Ошибка: {e}")

@bot.command(name="removerole")
@commands.has_permissions(manage_roles=True)
async def removerole_prefix(ctx: commands.Context, member: discord.Member, role: discord.Role):
    if not can_manage_target_role(ctx.guild, ctx.author, role):
        return await ctx.send("❌ Нельзя снять: проверь иерархию.")
    if role not in member.roles:
        return await ctx.send(f"ℹ️ У {member.mention} нет {role.mention}.")
    try:
        await member.remove_roles(role, reason=f"Снято {ctx.author}")
        await ctx.send(f"✅ {role.mention} снята с {member.mention}.")
    except discord.Forbidden:
        await ctx.send("❌ Нет прав.")
    except discord.HTTPException as e:
        await ctx.send(f"❌ Ошибка: {e}")

@bot.command(name="createrole")
@commands.has_permissions(manage_roles=True)
async def createrole_prefix(ctx: commands.Context, *, name: str):
    if not ctx.guild.me.guild_permissions.manage_roles:
        return await ctx.send("❌ Нет права «Управлять ролями».")
    try:
        role = await ctx.guild.create_role(name=name[:100], reason=f"Создано {ctx.author}")
        await ctx.send(f"✅ Создана {role.mention}.")
    except discord.Forbidden:
        await ctx.send("❌ Нет прав.")
    except discord.HTTPException as e:
        await ctx.send(f"❌ Ошибка: {e}")

@bot.command(name="deleterole")
@commands.has_permissions(manage_roles=True)
async def deleterole_prefix(ctx: commands.Context, role: discord.Role):
    if not can_manage_target_role(ctx.guild, ctx.author, role):
        return await ctx.send("❌ Нельзя удалить: проверь иерархию.")
    try:
        rn = role.name
        await role.delete(reason=f"Удалено {ctx.author}")
        await ctx.send(f"🗑️ Роль **{rn}** удалена.")
    except discord.Forbidden:
        await ctx.send("❌ Нет прав.")
    except discord.HTTPException as e:
        await ctx.send(f"❌ Ошибка: {e}")

@bot.tree.command(name="addrole", description="Выдать роль")
@app_commands.checks.has_permissions(manage_roles=True)
async def addrole_slash(interaction: discord.Interaction, member: discord.Member, role: discord.Role):
    if not can_manage_target_role(interaction.guild, interaction.user, role):
        return await interaction.response.send_message("❌ Нельзя выдать.", ephemeral=True)
    if role in member.roles:
        return await interaction.response.send_message(f"ℹ️ Уже есть {role.mention}.", ephemeral=True)
    try:
        await member.add_roles(role, reason=f"Выдано {interaction.user}")
        await interaction.response.send_message(f"✅ {role.mention} → {member.mention}.")
    except discord.Forbidden:
        await interaction.response.send_message("❌ Нет прав.", ephemeral=True)

@bot.tree.command(name="removerole", description="Снять роль")
@app_commands.checks.has_permissions(manage_roles=True)
async def removerole_slash(interaction: discord.Interaction, member: discord.Member, role: discord.Role):
    if not can_manage_target_role(interaction.guild, interaction.user, role):
        return await interaction.response.send_message("❌ Нельзя снять.", ephemeral=True)
    if role not in member.roles:
        return await interaction.response.send_message(f"ℹ️ Нет {role.mention}.", ephemeral=True)
    try:
        await member.remove_roles(role, reason=f"Снято {interaction.user}")
        await interaction.response.send_message(f"✅ {role.mention} снята с {member.mention}.")
    except discord.Forbidden:
        await interaction.response.send_message("❌ Нет прав.", ephemeral=True)

@bot.tree.command(name="createrole", description="Создать роль")
@app_commands.checks.has_permissions(manage_roles=True)
async def createrole_slash(interaction: discord.Interaction, name: str):
    if not interaction.guild.me.guild_permissions.manage_roles:
        return await interaction.response.send_message("❌ Нет права.", ephemeral=True)
    try:
        role = await interaction.guild.create_role(name=name[:100], reason=f"Создано {interaction.user}")
        await interaction.response.send_message(f"✅ Создана {role.mention}.")
    except discord.Forbidden:
        await interaction.response.send_message("❌ Нет прав.", ephemeral=True)

@bot.tree.command(name="deleterole", description="Удалить роль")
@app_commands.checks.has_permissions(manage_roles=True)
async def deleterole_slash(interaction: discord.Interaction, role: discord.Role):
    if not can_manage_target_role(interaction.guild, interaction.user, role):
        return await interaction.response.send_message("❌ Нельзя удалить.", ephemeral=True)
    try:
        rn = role.name
        await role.delete(reason=f"Удалено {interaction.user}")
        await interaction.response.send_message(f"🗑️ Роль **{rn}** удалена.")
    except discord.Forbidden:
        await interaction.response.send_message("❌ Нет прав.", ephemeral=True)

@bot.tree.command(name="clear", description="Очистить сообщения")
@app_commands.checks.has_permissions(manage_messages=True)
async def clear_slash(interaction: discord.Interaction, amount: app_commands.Range[int, 1, 100]):
    await interaction.response.defer(ephemeral=True)
    try:
        deleted = await interaction.channel.purge(limit=amount)
        await interaction.followup.send(f"🧹 Удалено: **{len(deleted)}**.", ephemeral=True)
    except discord.Forbidden:
        await interaction.followup.send("❌ Нет права «Управлять сообщениями».", ephemeral=True)

# ==========================================
# НОВЫЕ !-КОМАНДЫ ДЛЯ МОДЕРАЦИИ
# ==========================================

@bot.command(name="purge")
@commands.has_permissions(manage_messages=True)
async def purge_prefix(ctx: commands.Context, amount: int = 50,
                       member: discord.Member = None,
                       *, contains: str = None):
    if amount < 1 or amount > 500:
        return await ctx.send("❌ Кол-во от 1 до 500.", delete_after=5)

    def check(msg: discord.Message):
        if member and msg.author.id != member.id: return False
        if contains and contains.lower() not in msg.content.lower(): return False
        return True

    try:
        deleted = await ctx.channel.purge(limit=amount + 1, check=check)
        text = f"🧹 Удалено **{len(deleted) - 1}** сообщений"
        if member: text += f" от {member.mention}"
        if contains: text += f" с текстом «{contains}»"
        await ctx.send(text + ".", delete_after=6)
        await send_log(ctx.guild, "🧹 Умная очистка",
                       f"**Модератор:** {ctx.author.mention}\n"
                       f"**Канал:** {ctx.channel.mention}\n"
                       f"**Удалено:** {len(deleted) - 1}",
                       discord.Color.dark_orange(), ctx.author)
    except discord.Forbidden:
        await ctx.send("❌ Нет прав на удаление.", delete_after=6)

@bot.command(name="jail")
@commands.has_permissions(administrator=True)
async def jail_prefix(ctx: commands.Context, member: discord.Member, *, reason: str = "Не указана"):
    if member.bot or member == ctx.author:
        return await ctx.send("❌ Нельзя.", delete_after=5)

    jail_cat = discord.utils.get(ctx.guild.categories, name="🚔・Тюрьма")
    if not jail_cat:
        jail_cat = await ctx.guild.create_category("🚔・Тюрьма")

    overwrites = {
        ctx.guild.default_role: discord.PermissionOverwrite(view_channel=False),
        member: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True),
        ctx.guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_channels=True),
    }
    cell = await ctx.guild.create_text_channel(
        name=f"камера-{member.name}"[:50], category=jail_cat, overwrites=overwrites,
        topic=f"Заключённый: {member} | Причина: {reason}")

    for ch in ctx.guild.text_channels:
        if ch == cell: continue
        try:
            await ch.set_permissions(member, send_messages=False, view_channel=True)
        except Exception:
            pass

    staff_actions["jail"] += 1
    await cell.send(f"🔒 {member.mention}, вы арестованы.\n**Причина:** {reason}\n"
                    f"Освободить — `!unjail @{member.name}`.")
    await ctx.send(f"🚔 {member.mention} отправлен в {cell.mention}.")
    await send_log(ctx.guild, "🚔 Арест",
                   f"**Нарушитель:** {member.mention}\n**Модератор:** {ctx.author.mention}\n"
                   f"**Причина:** {reason}", discord.Color.dark_red(), member)

@bot.command(name="unjail")
@commands.has_permissions(administrator=True)
async def unjail_prefix(ctx: commands.Context, member: discord.Member):
    jail_cat = discord.utils.get(ctx.guild.categories, name="🚔・Тюрьма")
    if not jail_cat:
        return await ctx.send("❌ Тюрьмы нет.", delete_after=5)

    cell = discord.utils.get(jail_cat.text_channels, name=f"камера-{member.name}"[:50])
    if cell:
        await cell.delete(reason=f"Освобождён {ctx.author}")

    for ch in ctx.guild.text_channels:
        try:
            await ch.set_permissions(member, overwrite=None)
        except Exception:
            pass

    await ctx.send(f"🔓 {member.mention} освобождён. Свобода!")
    await send_log(ctx.guild, "🔓 Освобождение",
                   f"**Участник:** {member.mention}\n**Освободил:** {ctx.author.mention}",
                   discord.Color.green(), member)

@bot.command(name="mute")
@commands.has_permissions(moderate_members=True)
async def mute_prefix(ctx: commands.Context, member: discord.Member, minutes: int = 10, *, reason: str = "Не указана"):
    if member.bot:
        return await ctx.send("❌ Ботам нельзя.", delete_after=5)
    if minutes < 1 or minutes > 40320:
        return await ctx.send("❌ Минуты от 1 до 40320.", delete_after=5)
    try:
        await member.timeout(datetime.timedelta(minutes=minutes), reason=reason)
        staff_actions["mute"] += 1
        await ctx.send(f"🔇 {member.mention} замучен на **{minutes} мин.** Причина: {reason}")
        await send_log(ctx.guild, "🔇 Мут",
                       f"**Нарушитель:** {member.mention}\n**Модератор:** {ctx.author.mention}\n"
                       f"**Время:** {minutes} мин.\n**Причина:** {reason}",
                       discord.Color.orange(), member)
    except discord.Forbidden:
        await ctx.send("❌ Не могу замутить (иерархия).", delete_after=6)

@bot.command(name="unmute")
@commands.has_permissions(moderate_members=True)
async def unmute_prefix(ctx: commands.Context, member: discord.Member):
    await member.timeout(None, reason=f"Снято {ctx.author}")
    await ctx.send(f"🔊 {member.mention} размучен.")

@bot.command(name="funnycase")
@commands.has_permissions(administrator=True)
async def funnycase_prefix(ctx: commands.Context, member: discord.Member):
    if member.bot or member == ctx.author:
        return await ctx.send("❌ Нельзя.", delete_after=5)

    cases = [
        ("🍌 Банан", f"{member.mention} получает банан-пощёчину! 🍌", discord.Color.gold(), None),
        ("🦆 Утёнок", f"{member.mention} переименован в Утёнка на 10 минут!", discord.Color.yellow(), "🦆 Утёнок"),
        ("🎩 Шляпа", f"{member.mention} должен носить шляпу (шутка, но осадочек остался).", discord.Color.purple(), None),
        ("🧦 Носки", f"{member.mention} получает титул «Хранитель грязных носков».", discord.Color.dark_green(), None),
        ("🐸 Жаба", f"Ква! {member.mention} теперь официально Жаба на 5 минут.", discord.Color.green(), None),
        ("🍕 Пицца", f"{member.mention} лишён пиццы навсегда (шутка).", discord.Color.orange(), None),
    ]
    title, text, color, nick = random.choice(cases)

    if nick:
        try:
            await member.edit(nick=nick)
            asyncio.create_task(_restore_nick(member, 600))
        except Exception:
            pass

    embed = discord.Embed(title=f"🎲 Случайный приговор: {title}", description=text, color=color)
    await ctx.send(embed=embed)

@bot.command(name="userinfo")
@commands.has_permissions(manage_messages=True)
async def userinfo_prefix(ctx: commands.Context, member: discord.Member = None):
    target = member or ctx.author
    data = db.get_user(target.id, ctx.guild.id)
    roles = [r.mention for r in target.roles if not r.is_default()][:15]
    flags = [f.name for f in target.public_flags if f.value][:5]
    embed = discord.Embed(title=f"👤 {target.display_name}",
                          color=target.color if target.color != discord.Color.default() else discord.Color.blurple())
    embed.set_thumbnail(url=target.display_avatar.url)
    embed.add_field(name="🆔 ID", value=f"`{target.id}`", inline=True)
    embed.add_field(name="📅 Аккаунт создан", value=discord.utils.format_dt(target.created_at, "R"), inline=True)
    embed.add_field(name="📥 Зашёл на сервер",
                    value=discord.utils.format_dt(target.joined_at, "R") if target.joined_at else "?", inline=True)
    embed.add_field(name="⭐ Уровень", value=f"**{data['lvl']}**", inline=True)
    embed.add_field(name="⚠️ Варны", value=f"**{data['warns']}**", inline=True)
    embed.add_field(name="🔊 Войс",
                    value=target.voice.channel.mention if (target.voice and target.voice.channel) else "не в войсе",
                    inline=True)
    embed.add_field(name=f"🎭 Роли ({len(roles)})", value=" ".join(roles) or "нет", inline=False)
    if flags:
        embed.add_field(name="🏷️ Флаги", value=", ".join(flags), inline=False)
    await ctx.send(embed=embed)

@bot.command(name="roleinfo")
@commands.has_permissions(manage_roles=True)
async def roleinfo_prefix(ctx: commands.Context, role: discord.Role):
    embed = discord.Embed(title=f"🎭 {role.name}",
                          color=role.color if role.color != discord.Color.default() else discord.Color.blurple())
    embed.add_field(name="🆔 ID", value=f"`{role.id}`", inline=True)
    embed.add_field(name="👥 Участников", value=str(len(role.members)), inline=True)
    embed.add_field(name="📅 Создана", value=discord.utils.format_dt(role.created_at, "R"), inline=True)
    embed.add_field(name="🎨 Цвет", value=f"`{role.color}`", inline=True)
    embed.add_field(name="🔒 Управляемая", value="да" if role.managed else "нет", inline=True)
    embed.add_field(name="📌 Позиция", value=f"#{role.position}", inline=True)
    perms = [p[0].replace('_', ' ') for p in role.permissions if p[1]][:15]
    embed.add_field(name="⚙️ Ключевые права", value=", ".join(perms) or "нет", inline=False)
    await ctx.send(embed=embed)

@bot.command(name="staffstats")
@commands.has_permissions(administrator=True)
async def staffstats_prefix(ctx: commands.Context):
    embed = discord.Embed(title="👑 Статистика модерации (с момента запуска бота)",
                          color=discord.Color.gold())
    embed.description = "\n".join(
        f"**{k.capitalize()}:** {v}" for k, v in staff_actions.items()) or "Пока пусто."
    embed.set_footer(text="Сбрасывается при рестарте бота")
    await ctx.send(embed=embed)

@bot.command(name="report")
async def report_prefix(ctx: commands.Context, member: discord.Member, *, reason: str):
    if not reason.strip():
        return await ctx.send("❌ Укажи причину.", delete_after=5)
    desc = (f"**Нарушитель:** {member.mention}\n"
            f"**Отправитель:** {ctx.author.mention} (`{ctx.author.id}`)\n"
            f"**Канал:** {ctx.channel.mention}\n\n"
            f"**Причина:**\n{reason}")
    await send_log(ctx.guild, "🚨 Жалоба", desc, discord.Color.red(), ctx.author)
    try:
        await ctx.message.delete()
    except Exception:
        pass
    await ctx.send("✅ Жалоба отправлена администрации.", delete_after=6)

@bot.command(name="resetwarns")
@commands.has_permissions(administrator=True)
async def resetwarns_prefix(ctx: commands.Context, member: discord.Member):
    db.update_user(member.id, ctx.guild.id, warns=0)
    await ctx.send(f"✅ У {member.mention} сброшены варны.")
    await send_log(ctx.guild, "♻️ Сброс варнов",
                   f"**Участник:** {member.mention}\n**Сбросил:** {ctx.author.mention}",
                   discord.Color.green(), ctx.author)

@bot.command(name="ban")
@commands.has_permissions(ban_members=True)
async def ban_prefix(ctx: commands.Context, member: discord.Member, *, reason: str = "Не указана"):
    if member == ctx.author:
        return await ctx.send("❌ Себя нельзя.", delete_after=5)
    try:
        await member.ban(reason=reason)
        staff_actions["ban"] += 1
        await ctx.send(f"🔨 {member.mention} забанен. Причина: {reason}")
        await send_log(ctx.guild, "🔨 Бан",
                       f"**Нарушитель:** {member.mention}\n**Модератор:** {ctx.author.mention}\n"
                       f"**Причина:** {reason}", discord.Color.dark_red(), member)
    except discord.Forbidden:
        await ctx.send("❌ Не могу забанить (иерархия).", delete_after=6)

@bot.command(name="unban")
@commands.has_permissions(ban_members=True)
async def unban_prefix(ctx: commands.Context, user_id: int, *, reason: str = "Не указана"):
    try:
        user = await bot.fetch_user(user_id)
        await ctx.guild.unban(user, reason=reason)
        await ctx.send(f"🕊️ {user.mention} разбанен. Причина: {reason}")
        await send_log(ctx.guild, "🕊️ Разбан",
                       f"**Пользователь:** {user.mention} (`{user.id}`)\n"
                       f"**Разбанил:** {ctx.author.mention}\n**Причина:** {reason}",
                       discord.Color.green(), user)
    except discord.NotFound:
        await ctx.send("❌ Пользователь не в бане.", delete_after=6)
    except discord.Forbidden:
        await ctx.send("❌ Нет прав.", delete_after=6)

@bot.command(name="massban")
@commands.has_permissions(administrator=True)
async def massban_prefix(ctx: commands.Context, *user_ids: int):
    if not user_ids:
        return await ctx.send("❌ Укажи хотя бы один ID.", delete_after=5)
    msg = await ctx.send(f"⏳ Баню **{len(user_ids)}** пользователей...")
    ok = fail = 0
    for uid in user_ids:
        try:
            user = await bot.fetch_user(uid)
            await ctx.guild.ban(user, reason=f"Массовый бан от {ctx.author}", delete_message_days=0)
            ok += 1
            await asyncio.sleep(0.4)
        except Exception:
            fail += 1
    await msg.edit(content=f"🔨 Забанено: **{ok}**, ошибок: **{fail}**.")
    await send_log(ctx.guild, "🔨 Массовый бан",
                   f"**Модератор:** {ctx.author.mention}\n**Забанено:** {ok}",
                   discord.Color.dark_red(), ctx.author)

@bot.command(name="masskick")
@commands.has_permissions(administrator=True)
async def masskick_prefix(ctx: commands.Context, *members: discord.Member):
    if not members:
        return await ctx.send("❌ Укажи хотя бы одного участника.", delete_after=5)
    msg = await ctx.send(f"⏳ Кикаю **{len(members)}**...")
    ok = fail = 0
    for m in members:
        try:
            await m.kick(reason=f"Массовый кик от {ctx.author}")
            ok += 1
            await asyncio.sleep(0.4)
        except Exception:
            fail += 1
    await msg.edit(content=f"👢 Кикнуто: **{ok}**, ошибок: **{fail}**.")

@bot.command(name="announce")
@commands.has_permissions(administrator=True)
async def announce_prefix(ctx: commands.Context, channel: discord.TextChannel, *, text: str):
    embed = discord.Embed(title="📢 Объявление",
                          description=text,
                          color=discord.Color.blurple(),
                          timestamp=datetime.datetime.now(datetime.timezone.utc))
    embed.set_footer(text=f"От {ctx.author.display_name}", icon_url=ctx.author.display_avatar.url)
    await channel.send(embed=embed)
    try:
        await ctx.message.delete()
    except Exception:
        pass
    await ctx.send(f"✅ Отправлено в {channel.mention}.", delete_after=5)

# ==========================================
# ОБРАБОТКА ОШИБОК
# ==========================================

@bot.event
async def on_command_error(ctx: commands.Context, error):
    if isinstance(error, commands.MissingPermissions):
        await ctx.send("❌ Нет прав администратора.", delete_after=5)
    elif isinstance(error, commands.BadArgument):
        await ctx.send("❌ Неверные аргументы. См. `!tech`.", delete_after=7)
    elif isinstance(error, commands.CommandNotFound):
        pass
    elif isinstance(error, commands.MissingRequiredArgument):
        await ctx.send(f"❌ Не хватает аргумента: `{error.param.name}`. См. `!tech`.", delete_after=7)

@bot.tree.error
async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    if isinstance(error, app_commands.CommandOnCooldown):
        minutes = max(1, int(error.retry_after // 60))
        try:
            await interaction.response.send_message(f"⏳ Перезарядка: **{minutes} мин.**", ephemeral=True)
        except discord.InteractionResponded:
            await interaction.followup.send(f"⏳ Перезарядка: **{minutes} мин.**", ephemeral=True)
    elif isinstance(error, app_commands.MissingPermissions):
        try:
            await interaction.response.send_message("❌ Недостаточно прав.", ephemeral=True)
        except discord.InteractionResponded:
            await interaction.followup.send("❌ Недостаточно прав.", ephemeral=True)
    else:
        try:
            await interaction.response.send_message(f"Ошибка: {error}", ephemeral=True)
        except discord.InteractionResponded:
            await interaction.followup.send(f"Ошибка: {error}", ephemeral=True)

# ==========================================
# ЗАПУСК
# ==========================================

# ⚠️ ОБЯЗАТЕЛЬНО: вставь свой НОВЫЙ токен!
# Старый засвечен — отзови его в Developer Portal → Bot → Reset Token
bot.run("MTU0MDAzMzg0MTcwNjU3MzgzNg.G97eO-.uOBmt0eYN19HkPuRhVBxuMV_uodA4UdYYU5foY")
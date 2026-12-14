import discord
from discord.ext import commands
import re
import time
import logging
import os
from collections import defaultdict
from datetime import timedelta, datetime, timezone

# ==================== ЛОГИРОВАНИЕ ====================
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
)
log = logging.getLogger("SotaBot")

# ==================== КОНФИГ ====================
TOKEN = os.getenv("DISCORD_TOKEN", "ВСТАВЬ_ТОКЕН_СЮДА")

# Запрещённые паттерны (реклама IP, бренды и т.д.)
FORBIDDEN_PATTERNS = [
    r"\bmc\b", r"\bru[\s\-_.]?me\b", r"\bfun\b", r"\bnet\.io\b", r"\bsu\b",
    r"\bpw\b", r"\bwww\b", r"\brise\b", r"\btopka\b", r"\bdonttime\b",
    r"донт[\s\-]?тайм", r"райстопка", r"фантайм", r"спейстайм",
    r"копия[\s\-]?рв", r"\bкопия\b", r"\bговно\b",
    r"ᴍᴄ", r"ʀᴜ[\s\-]?ᴍᴇ", r"ꜰᴜɴ", r"ɴᴇᴛ\.ɪᴏ", r"ꜱᴜ", r"ᴘᴡ", r"ᴡᴡᴡ"
]

# Исключения — если в сообщении есть это, реклама НЕ считается
ALLOWED_SUBSTRINGS = [
    "sotacube.pw", "mc.sotacube.pw", "yt.sotacube.pw",
    "tt.sotacube.pw", "sotacube"
]

# Оскорбления
INSULTS = [
    "хуй", "хуя", "хуе", "пизда", "пизд", "блядь", "блят", "сука", "суки",
    "ебать", "ебал", "ебу", "мудак", "мудила", "дебил", "лох", "чмо",
    "тварь", "ублюдок", "долбоёб", "долбоеб", "пидор", "пидар", "гандон",
    "шалава", "мразь", "уёбок", "уебок", "нахуй", "пошёл нахуй"
]

# ==================== ПОРОГИ НАКАЗАНИЙ ====================
WINDOW_SECONDS = 300          # окно 5 минут
WARN_LIMIT = 5                # 5 предупреждений → мут
MUTE_LIMIT = 2                # 2 мута за 5 мин → бан 24ч
BAN_LIMIT = 3                 # 3 бана за 5 мин → бессрочный бан

MUTE_DURATION = timedelta(hours=1)
BAN_DURATION = timedelta(hours=24)

# Рейд-джойн
RAID_JOIN_WINDOW = 10         # сек
RAID_JOIN_THRESHOLD = 5       # >5 входов за 10 сек
NEW_ACCOUNT_DAYS = 7          # баним аккаунты младше 7 дней при рейде

# Массовое создание каналов/ролей
MASS_CREATE_WINDOW = 10
MASS_CREATE_THRESHOLD = 3

# ==================== БОТ ====================
intents = discord.Intents.default()
intents.message_content = True
intents.members = True
intents.guilds = True

bot = commands.Bot(command_prefix="!", intents=intents, help_command=None)

# Хранилища
violations = defaultdict(list)     # (guild_id, user_id) -> [(ts, action), ...]
join_times = defaultdict(list)     # guild_id -> [ts, ...]
channel_creates = defaultdict(list)  # guild_id -> [ts, ...]
role_creates = defaultdict(list)     # guild_id -> [ts, ...]
recent_raid_users = defaultdict(dict)  # guild_id -> {user_id: ts} — кто недавно вступил

# ==================== ХЕЛПЕРЫ ====================

def is_allowed(text: str) -> bool:
    lowered = text.lower()
    return any(sub in lowered for sub in ALLOWED_SUBSTRINGS)


def contains_forbidden_ip(text: str) -> bool:
    if is_allowed(text):
        return False
    lowered = text.lower()
    return any(re.search(p, lowered) for p in FORBIDDEN_PATTERNS)


def contains_insult(text: str) -> bool:
    lowered = text.lower()
    return any(word in lowered for word in INSULTS)


def add_violation(guild_id: int, user_id: int, action: str):
    now = time.time()
    key = (guild_id, user_id)
    violations[key].append((now, action))
    # чистим старше окна
    violations[key] = [(t, a) for t, a in violations[key] if now - t < WINDOW_SECONDS]
    return violations[key]


def count_actions(guild_id: int, user_id: int, action: str) -> int:
    now = time.time()
    key = (guild_id, user_id)
    return sum(1 for t, a in violations[key] if a == action and now - t < WINDOW_SECONDS)


def is_protected(member: discord.Member) -> bool:
    """Не наказываем ботов, администраторов и владельца."""
    if member.bot:
        return True
    if member.id == member.guild.owner_id:
        return True
    if member.guild_permissions.administrator:
        return True
    # Если роль бота не выше — не сможем наказать
    if member.top_role >= member.guild.me.top_role:
        return True
    return False


async def safe_delete(message: discord.Message):
    try:
        await message.delete()
    except (discord.NotFound, discord.Forbidden):
        pass


async def notify(channel: discord.TextChannel, text: str, delete_after: int = 5):
    try:
        await channel.send(text, delete_after=delete_after)
    except (discord.Forbidden, discord.NotFound):
        pass


async def apply_punishment(member: discord.Member, action: str, reason: str):
    """Применяет наказание."""
    if is_protected(member):
        log.info(f"Пропуск наказания для {member} ({reason})")
        return

    guild = member.guild
    try:
        if action == "mute":
            until = discord.utils.utcnow() + MUTE_DURATION
            await member.timeout(until, reason=reason)
            add_violation(guild.id, member.id, "mute")
            log.info(f"MUTE {member} | {reason}")

            # эскалация: 2 мута за 5 мин → бан 24ч
            if count_actions(guild.id, member.id, "mute") >= MUTE_LIMIT:
                await apply_punishment(member, "ban_24h", "2 мута за 5 минут")

        elif action == "ban_24h":
            await member.ban(reason=reason, delete_message_days=1)
            add_violation(guild.id, member.id, "ban")
            log.info(f"BAN24 {member} | {reason}")

            # эскалация: 3 бана за 5 мин → бессрочный
            if count_actions(guild.id, member.id, "ban") >= BAN_LIMIT:
                log.info(f"PERMA-кандидат: {member} (3 бана за 5 мин)")

        elif action == "ban":
            await member.ban(reason=reason, delete_message_days=1)
            add_violation(guild.id, member.id, "ban")
            log.info(f"BAN {member} | {reason}")

        elif action == "strip_roles":
            roles = [r for r in member.roles if r.name != "@everyone" and r < guild.me.top_role]
            if roles:
                await member.remove_roles(*roles, reason=reason)
                log.info(f"STRIP {member} | {reason}")

    except discord.Forbidden:
        log.warning(f"Нет прав наказать {member}")
    except discord.HTTPException as e:
        log.warning(f"HTTP ошибка при наказании {member}: {e}")


async def on_raid_detected(guild: discord.Guild):
    """Уведомляем админов в системный канал."""
    log.warning(f"RAID DETECTED in {guild.name}")
    # Можно послать в первый попавшийся текстовый канал с правами
    for ch in guild.text_channels:
        if ch.permissions_for(guild.me).send_messages:
            await notify(ch, "⚠️ Обнаружена рейд-активность. Применяю меры.", delete_after=10)
            break


# ==================== СОБЫТИЯ ====================

@bot.event
async def on_ready():
    log.info(f"Бот {bot.user} ({bot.user.id}) запущен.")
    log.info(f"Серверов: {len(bot.guilds)}")


@bot.event
async def on_message(message: discord.Message):
    if message.author.bot or not message.guild:
        return

    # Пропускаем админов
    if is_protected(message.author):
        await bot.process_commands(message)
        return

    content = message.content
    guild_id = message.guild.id
    user_id = message.author.id

    # --- Реклама IP ---
    if contains_forbidden_ip(content):
        await safe_delete(message)
        await notify(message.channel, f"{message.author.mention}, реклама запрещена.")
        add_violation(guild_id, user_id, "warn")
        if count_actions(guild_id, user_id, "warn") >= WARN_LIMIT:
            await apply_punishment(message.author, "mute", "5 предупреждений за 5 минут")
        return

    # --- Оскорбления ---
    if contains_insult(content):
        await safe_delete(message)
        await notify(message.channel, f"{message.author.mention}, оскорбления запрещены.")
        add_violation(guild_id, user_id, "warn")
        if count_actions(guild_id, user_id, "warn") >= WARN_LIMIT:
            await apply_punishment(message.author, "mute", "5 предупреждений за 5 минут")
        return

    await bot.process_commands(message)


@bot.event
async def on_member_join(member: discord.Member):
    """Рейд-джойн: отслеживаем массовые входы."""
    guild = member.guild
    now = time.time()

    join_times[guild.id].append(now)
    join_times[guild.id] = [t for t in join_times[guild.id] if now - t < RAID_JOIN_WINDOW]

    # Запоминаем "свежих" участников — их можно банить при рейде
    recent_raid_users[guild.id][member.id] = now

    if len(join_times[guild.id]) > RAID_JOIN_THRESHOLD:
        await on_raid_detected(guild)
        # Баним только новорегов и только тех, кто вступил в окне рейда
        for uid, ts in list(recent_raid_users[guild.id].items()):
            if now - ts > RAID_JOIN_WINDOW:
                continue
            target = guild.get_member(uid)
            if not target:
                continue
            account_age = (datetime.now(timezone.utc) - target.created_at).days
            if account_age < NEW_ACCOUNT_DAYS and not is_protected(target):
                try:
                    await target.ban(reason="Raid join: new account", delete_message_days=1)
                    log.info(f"RAID-BAN {target} (возраст {account_age}д)")
                except discord.Forbidden:
                    pass
        # чистим
        recent_raid_users[guild.id].clear()


@bot.event
async def on_guild_channel_create(channel: discord.abc.GuildChannel):
    """Массовое создание каналов → рейд."""
    guild = channel.guild
    now = time.time()
    channel_creates[guild.id].append(now)
    channel_creates[guild.id] = [t for t in channel_creates[guild.id] if now - t < MASS_CREATE_WINDOW]

    if len(channel_creates[guild.id]) > MASS_CREATE_THRESHOLD:
        await on_raid_detected(guild)
        # Ищем в аудит-логе кто создал
        try:
            async for entry in guild.audit_logs(limit=5, action=discord.AuditLogAction.channel_create):
                if entry.user and entry.target and entry.target.id == channel.id:
                    culprit = guild.get_member(entry.user.id)
                    if culprit and not is_protected(culprit):
                        await apply_punishment(culprit, "ban", "Массовое создание каналов (рейд)")
                    break
        except discord.Forbidden:
            log.warning("Нет доступа к audit_logs")
        channel_creates[guild.id].clear()


@bot.event
async def on_guild_role_create(role: discord.Role):
    """Массовое создание ролей → рейд."""
    guild = role.guild
    now = time.time()
    role_creates[guild.id].append(now)
    role_creates[guild.id] = [t for t in role_creates[guild.id] if now - t < MASS_CREATE_WINDOW]

    if len(role_creates[guild.id]) > MASS_CREATE_THRESHOLD:
        await on_raid_detected(guild)
        try:
            async for entry in guild.audit_logs(limit=5, action=discord.AuditLogAction.role_create):
                if entry.user and entry.target and entry.target.id == role.id:
                    culprit = guild.get_member(entry.user.id)
                    if culprit and not is_protected(culprit):
                        await apply_punishment(culprit, "strip_roles", "Массовое создание ролей (рейд)")
                        await apply_punishment(culprit, "ban", "Массовое создание ролей (рейд)")
                    break
        except discord.Forbidden:
            log.warning("Нет доступа к audit_logs")
        role_creates[guild.id].clear()


# ==================== КОМАНДЫ АДМИНА ====================

@bot.command()
@commands.has_permissions(administrator=True)
async def sotastatus(ctx):
    """Показать статистику бота."""
    embed = discord.Embed(title="SotaBot — статус", color=discord.Color.green())
    embed.add_field(name="Серверов", value=len(bot.guilds), inline=True)
    embed.add_field(name="Пинг", value=f"{round(bot.latency * 1000)} ms", inline=True)
    embed.add_field(name="Окно наказаний", value=f"{WINDOW_SECONDS} сек", inline=True)
    embed.add_field(name="Порог мута", value=f"{WARN_LIMIT} предупреждений", inline=True)
    embed.add_field(name="Порог бана", value=f"{MUTE_LIMIT} мута / {BAN_LIMIT} бана", inline=True)
    await ctx.send(embed=embed)


@bot.command()
@commands.has_permissions(administrator=True)
async def sotaclear(ctx, member: discord.Member):
    """Очистить историю нарушений участника."""
    violations.pop((ctx.guild.id, member.id), None)
    await ctx.send(f"История {member.mention} очищена.", delete_after=5)


# ==================== ЗАПУСК ====================

if __name__ == "__main__":
    if TOKEN == "ВСТАВЬ_ТОКЕН_СЮДА":
        log.error("Укажи токен: либо в переменной окружения DISCORD_TOKEN, либо в TOKEN.")
        raise SystemExit(1)
    bot.run(TOKEN, log_handler=None)

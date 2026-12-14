import discord
from discord.ext import commands
import asyncio
import re
import time
from collections import defaultdict

# ==================== КОНФИГ ====================
TOKEN = "ВАШ_ТОКЕН_ЗДЕСЬ"

# Список запрещённых подстрок (реклама IP)
FORBIDDEN_PATTERNS = [
    r"\bmc\b", r"\bru[\s\-]?me\b", r"\bfun\b", r"\bnet\.io\b", r"\bsu\b",
    r"\bpw\b", r"\bwww\b", r"\brise\b", r"\btopka\b", r"\bdonttime\b",
    r"донт[\s\-]?тайм", r"райстопка", r"фантайм", r"спейстайм",
    r"копия[\s\-]?рв", r"\bкопия\b", r"\bговно\b",
    r"ᴍᴄ", r"ʀᴜ[\s\-]?ᴍᴇ", r"ꜰᴜɴ", r"ɴᴇᴛ\.ɪᴏ", r"ꜱᴜ", r"ᴘᴡ", r"ᴡᴡᴡ"
]

# Разрешённые подстроки (исключения)
ALLOWED_SUBSTRINGS = [
    "sotacube.pw", "mc.sotacube.pw", "yt.sotacube.pw", "tt.sotacube.pw", "sotacube"
]

# Базовый список оскорблений (дополняйте)
INSULTS = [
    "хуй", "пизда", "блядь", "сука", "ебать", "мудак", "дебил", "лох",
    "чмо", "тварь", "ублюдок", "долбоёб", "пидор", "гандон", "шалава"
]

# ==================== БОТ ====================
intents = discord.Intents.default()
intents.message_content = True
intents.members = True

bot = commands.Bot(command_prefix="!", intents=intents)

# Хранилище нарушений: ключ = (guild_id, user_id), значение = список (timestamp, action)
violations = defaultdict(list)

# Для рейд-джойна: ключ = guild_id, значение = список timestamp входов
join_times = defaultdict(list)

# ==================== ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ ====================

def is_allowed(text: str) -> bool:
    """Проверяет, содержит ли текст разрешённые подстроки (sotacube)."""
    lowered = text.lower()
    return any(sub in lowered for sub in ALLOWED_SUBSTRINGS)

def contains_forbidden_ip(text: str) -> bool:
    """Проверяет наличие рекламы IP по паттернам."""
    if is_allowed(text):
        return False
    lowered = text.lower()
    for pattern in FORBIDDEN_PATTERNS:
        if re.search(pattern, lowered):
            return True
    return False

def contains_insult(text: str) -> bool:
    """Проверяет наличие оскорблений."""
    lowered = text.lower()
    return any(insult in lowered for insult in INSULTS)

def add_violation(guild_id: int, user_id: int, action: str):
    """Добавляет запись о нарушении и возвращает список за последние 5 минут."""
    now = time.time()
    key = (guild_id, user_id)
    violations[key].append((now, action))
    # Очищаем старые записи (старше 5 минут)
    violations[key] = [(t, a) for t, a in violations[key] if now - t < 300]
    return violations[key]

def count_actions(guild_id: int, user_id: int, action: str, window: int = 300) -> int:
    """Считает количество действий указанного типа за окно (сек)."""
    now = time.time()
    key = (guild_id, user_id)
    return sum(1 for t, a in violations[key] if a == action and now - t < window)

async def apply_punishment(member: discord.Member, action: str, reason: str):
    """Применяет наказание к участнику."""
    if member.bot or member.guild_permissions.administrator:
        return
    try:
        if action == "mute":
            await member.timeout(discord.utils.utcnow() + discord.timedelta(hours=1), reason=reason)
        elif action == "ban":
            await member.ban(reason=reason, delete_message_days=1)
        elif action == "strip_roles":
            roles_to_remove = [r for r in member.roles if r.name != "@everyone"]
            await member.remove_roles(*roles_to_remove, reason=reason)
    except discord.Forbidden:
        print(f"Нет прав для наказания {member}")

# ==================== СОБЫТИЯ ====================

@bot.event
async def on_ready():
    print(f"Бот {bot.user} запущен и готов к работе.")

@bot.event
async def on_message(message: discord.Message):
    if message.author.bot:
        return

    guild_id = message.guild.id
    user_id = message.author.id
    content = message.content

    # ---- Проверка рекламы IP ----
    if contains_forbidden_ip(content):
        await message.delete()
        await message.channel.send(
            f"{message.author.mention}, реклама IP-адресов запрещена.",
            delete_after=5
        )
        # Записываем нарушение как "warn"
        actions = add_violation(guild_id, user_id, "warn")
        warns_5m = count_actions(guild_id, user_id, "warn", 300)
        if warns_5m >= 5:
            await apply_punishment(message.author, "mute", "5 предупреждений за 5 минут")
        return

    # ---- Проверка оскорблений ----
    if contains_insult(content):
        await message.delete()
        await message.channel.send(
            f"{message.author.mention}, оскорбления запрещены.",
            delete_after=5
        )
        actions = add_violation(guild_id, user_id, "warn")
        warns_5m = count_actions(guild_id, user_id, "warn", 300)
        if warns_5m >= 5:
            await apply_punishment(message.author, "mute", "5 предупреждений за 5 минут")
        return

    await bot.process_commands(message)

@bot.event
async def on_member_join(member: discord.Member):
    """Обнаружение рейд-джойна: много входов за короткое время."""
    guild_id = member.guild.id
    now = time.time()
    join_times[guild_id].append(now)
    # Очищаем старые
    join_times[guild_id] = [t for t in join_times[guild_id] if now - t < 10]

    if len(join_times[guild_id]) > 5:
        # Рейд! Баним новых участников с аккаунтами младше 7 дней
        account_age = (discord.utils.utcnow() - member.created_at).days
        if account_age < 7:
            try:
                await member.ban(reason="Raid join detected: new account")
            except discord.Forbidden:
                pass

@bot.event
async def on_guild_channel_create(channel: discord.abc.GuildChannel):
    """Массовое создание каналов — признак рейда."""
    guild = channel.guild
    # Проверяем, сколько каналов создано за последние 10 секунд
    now = time.time()
    # Упрощённо: если создано >3 каналов за 10 сек — снимаем роли с создателя (если известен)
    # В discord.py нет прямого указания, кто создал канал, поэтому можно отслеживать через аудит-лог
    # Для простоты: если количество каналов в гильдии резко выросло, можно временно ограничить создание.
    # Здесь оставим заглушку, так как для полноценной реализации нужен audit log.
    pass

# ==================== ЗАПУСК ====================
if __name__ == "__main__":
    bot.run(TOKEN)

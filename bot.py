import discord
from discord.ext import commands, tasks
import re
import time
import logging
import os
import asyncio
from collections import defaultdict
from datetime import timedelta, datetime, timezone

# ==================== ЛОГИРОВАНИЕ ====================
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
)
log = logging.getLogger("SotaBot")

# ==================== КОНФИГ ====================
TOKEN = os.getenv("API_TOKEN") or os.getenv("DISCORD_TOKEN") or ""

FORBIDDEN_PATTERNS = [
    r"\bmc\b", r"\bmc\.", r"m[\W_]*c[\W_]*\.",
    r"\bru[\s\-_.]?me\b", r"\bfun\b", r"\bnet\.io\b", r"\bsu\b",
    r"\bpw\b", r"\bwww\b", r"\brise\b", r"\btopka\b", r"\bdonttime\b",
    r"донт[\s\-]?тайм", r"райстопка", r"фантайм", r"спейстайм",
    r"копия[\s\-]?рв", r"\bкопия\b", r"\bговно\b",
    r"blackgrief", r"\bgrief\b", r"бесплатн\w*[\s\-]?донат",
    r"ᴍᴄ", r"ʀᴜ[\s\-]?ᴍᴇ", r"ꜰᴜɴ", r"ɴᴇᴛ\.ɪᴏ", r"ꜱᴜ", r"ᴘᴡ", r"ᴡᴡᴡ",
    r"\b[a-z0-9\-]+\.(?:ru|me|fun|net|io|su|pw|space|com|org|xyz|gg|top|site|online|shop|club|info|pro|tech|link)\b",
    r"discord\.(?:gg|com/invite)/\S+",
    r"https?://\S+"
]

ALLOWED_SUBSTRINGS = [
    "sotacube.pw", "mc.sotacube.pw", "yt.sotacube.pw",
    "tt.sotacube.pw", "sotacube"
]

INSULTS = [
    r"хуй", r"хуя", r"хуе", r"хуен", r"хуйн", r"ахуе", r"охуе", r"нахуй",
    r"пизд", r"пизда", r"пиздец",
    r"бляд", r"блят",
    r"еба[нтл]", r"ёба[нтл]", r"ебал", r"ебуч", r"ебу",
    r"сук[аи]", r"сука",
    r"мудак", r"мудил",
    r"дебил", r"лох", r"чмо", r"тварь", r"твар",
    r"ублюд", r"долбо[её]б", r"пидор", r"пидар", r"гандон",
    r"шалав", r"мраз", r"у[ёе]бок", r"шлюх", r"говн"
]

WINDOW_SECONDS = 300
WARN_LIMIT = 5
MUTE_LIMIT = 2
BAN_LIMIT = 3

MUTE_DURATION = timedelta(hours=1)
BAN_DURATION = timedelta(hours=24)

RAID_JOIN_WINDOW = 10
RAID_JOIN_THRESHOLD = 5
NEW_ACCOUNT_DAYS = 7

MASS_CREATE_WINDOW = 10
MASS_CREATE_THRESHOLD = 3

SCAN_INTERVAL_MINUTES = 1
SCAN_HISTORY_LIMIT = 50

# Опасные права, которые снимаем у @everyone
DANGEROUS_PERMS_VALUE = (
    discord.Permissions(administrator=True).value
    | discord.Permissions(manage_guild=True).value
    | discord.Permissions(manage_roles=True).value
    | discord.Permissions(manage_channels=True).value
    | discord.Permissions(ban_members=True).value
    | discord.Permissions(kick_members=True).value
    | discord.Permissions(manage_webhooks=True).value
    | discord.Permissions(mention_everyone=True).value
)

# ==================== БОТ ====================
intents = discord.Intents.default()
intents.message_content = True
intents.members = True
intents.guilds = True

bot = commands.Bot(command_prefix="!", intents=intents, help_command=None)

violations = defaultdict(list)
join_times = defaultdict(list)
channel_creates = defaultdict(list)
role_creates = defaultdict(list)
recent_raid_users = defaultdict(dict)
processed_ids = {}  # id -> timestamp, чтобы не обрабатывать одно и то же дважды

LAST_SCAN_TS = time.time() - 120

# ==================== ХЕЛПЕРЫ ====================

def normalize(text: str) -> str:
    t = text.lower().replace("ё", "е")
    t_compact = re.sub(r"[\s\-_.,/\\|]+", "", t)
    return t + " " + t_compact


def is_allowed(text: str) -> bool:
    lowered = text.lower()
    return any(sub in lowered for sub in ALLOWED_SUBSTRINGS)


def contains_forbidden_ip(text: str) -> bool:
    if is_allowed(text):
        return False
    norm = normalize(text)
    return any(re.search(p, norm, flags=re.IGNORECASE) for p in FORBIDDEN_PATTERNS)


def contains_insult(text: str) -> bool:
    norm = normalize(text)
    return any(re.search(p, norm, flags=re.IGNORECASE) for p in INSULTS)


def check_text(text: str):
    if not text:
        return None
    if contains_forbidden_ip(text):
        return "реклама/ссылка запрещена"
    if contains_insult(text):
        return "оскорбления запрещены"
    return None


def add_violation(guild_id: int, user_id: int, action: str):
    now = time.time()
    key = (guild_id, user_id)
    violations[key].append((now, action))
    violations[key] = [(t, a) for t, a in violations[key] if now - t < WINDOW_SECONDS]
    return violations[key]


def count_actions(guild_id: int, user_id: int, action: str) -> int:
    now = time.time()
    key = (guild_id, user_id)
    return sum(1 for t, a in violations[key] if a == action and now - t < WINDOW_SECONDS)


def is_punish_protected(member: discord.Member) -> bool:
    if member.bot:
        return True
    if member.id == member.guild.owner_id:
        return True
    if member.guild_permissions.administrator:
        return True
    if member.top_role >= member.guild.me.top_role:
        return True
    return False


def is_recent(member: discord.Member) -> bool:
    return (datetime.now(timezone.utc) - member.created_at).days < NEW_ACCOUNT_DAYS


async def safe_delete_message(message: discord.Message):
    try:
        await message.delete()
    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
        pass


async def notify(channel, text: str, delete_after: int = 5):
    if not channel:
        return
    try:
        await channel.send(text, delete_after=delete_after)
    except (discord.Forbidden, discord.NotFound, discord.HTTPException):
        pass


async def apply_punishment(member: discord.Member, action: str, reason: str):
    if is_punish_protected(member):
        log.info(f"Пропуск наказания для {member} ({reason})")
        return

    guild = member.guild
    try:
        if action == "mute":
            await member.timeout(discord.utils.utcnow() + MUTE_DURATION, reason=reason)
            add_violation(guild.id, member.id, "mute")
            log.info(f"MUTE {member} | {reason}")
            if count_actions(guild.id, member.id, "mute") >= MUTE_LIMIT:
                await apply_punishment(member, "ban_24h", "2 мута за 5 минут")

        elif action == "ban_24h":
            await member.ban(reason=reason)
            add_violation(guild.id, member.id, "ban")
            log.info(f"BAN24 {member} | {reason}")
            if count_actions(guild.id, member.id, "ban") >= BAN_LIMIT:
                log.info(f"PERMA-кандидат: {member} (3 бана за 5 мин)")

        elif action == "ban":
            await member.ban(reason=reason)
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


async def register_and_punish(guild: discord.Guild, author: discord.Member, reason: str, severe: bool = False):
    """Считает нарушение и применяет наказание. Severe (реклама) от новорега -> бан/снятие ролей сразу."""
    if author.bot:
        return
    add_violation(guild.id, author.id, "warn")

    if severe and not is_punish_protected(author) and is_recent(author):
        await apply_punishment(author, "strip_roles", f"Реклама/нарушение от нового аккаунта: {reason}")
        await apply_punishment(author, "ban", f"Реклама/нарушение от нового аккаунта: {reason}")
        return

    if count_actions(guild.id, author.id, "warn") >= WARN_LIMIT:
        await apply_punishment(author, "mute", "5 предупреждений за 5 минут")


async def on_raid_detected(guild: discord.Guild):
    log.warning(f"RAID DETECTED in {guild.name}")
    for ch in guild.text_channels:
        if ch.permissions_for(guild.me).send_messages:
            await notify(ch, "⚠️ Обнаружена рейд-активность. Применяю меры.", delete_after=10)
            break


# ==================== ЗАЩИТА СЕРВЕРА ====================

async def ensure_guild_protection(guild: discord.Guild):
    """Авто-защита: снимает опасные права у @everyone, проверяет подозрительных админов."""
    # 1. Опасные права у @everyone
    try:
        everyone = guild.default_role
        current_value = everyone.permissions.value
        new_value = current_value & ~DANGEROUS_PERMS_VALUE
        if new_value != current_value:
            await everyone.edit(
                permissions=discord.Permissions(new_value),
                reason="SotaBot: авто-защита сервера (@everyone)"
            )
            log.info(f"[{guild.name}] Сняты опасные права у @everyone")
    except discord.Forbidden:
        log.debug(f"[{guild.name}] Нет прав изменить @everyone")
    except discord.HTTPException as e:
        log.warning(f"[{guild.name}] Ошибка @everyone: {e}")

    # 2. Подозрительные участники с админ-правами (новые аккаунты)
    for member in list(guild.members):
        if member.bot or member.id == guild.owner_id:
            continue
        if member.top_role >= guild.me.top_role:
            continue
        if is_recent(member) and (
            member.guild_permissions.administrator
            or member.guild_permissions.manage_guild
            or member.guild_permissions.manage_roles
            or member.guild_permissions.manage_channels
        ):
            age = (datetime.now(timezone.utc) - member.created_at).days
            log.warning(f"[{guild.name}] Подозрительный админ {member} (возраст {age} дн.) — снимаю роли и баню")
            await apply_punishment(member, "strip_roles", "Подозрительные права на новом аккаунте")
            await apply_punishment(member, "ban", "Подозрительные права на новом аккаунте")

    # 3. Проверка позиции роли бота
    me = guild.me
    if me and me.top_role.position < len(guild.roles) - 2:
        log.debug(f"[{guild.name}] Роль бота не на самом верху — часть наказаний может не сработать")


# ==================== СКАНЕР КАНАЛОВ И ФОРУМОВ ====================

async def scan_text_channel(channel: discord.TextChannel, since_dt: datetime):
    try:
        async for msg in channel.history(limit=SCAN_HISTORY_LIMIT, after=since_dt):
            if msg.author.bot:
                continue
            if msg.id in processed_ids:
                continue
            reason = check_text(msg.content)
            if not reason:
                continue
            processed_ids[msg.id] = time.time()
            await safe_delete_message(msg)
            await notify(channel, f"{msg.author.mention}, {reason}.")
            severe = contains_forbidden_ip(msg.content)
            await register_and_punish(msg.guild, msg.author, reason, severe=severe)
            await asyncio.sleep(0.2)
    except (discord.Forbidden, discord.NotFound, discord.HTTPException) as e:
        log.debug(f"Не могу просканировать канал {channel}: {e}")


async def scan_thread(thread: discord.Thread):
    """Проверяет ветку/форумный пост. При нарушении удаляет публикацию и всё содержимое."""
    if thread.id in processed_ids and time.time() - processed_ids[thread.id] < 30:
        return

    texts = [thread.name]
    starter = None
    try:
        starter = await thread.fetch_message(thread.id)
        if starter and starter.content:
            texts.append(starter.content)
    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
        pass

    offending_messages = []
    try:
        async for msg in thread.history(limit=30):
            if msg.author.bot:
                continue
            reason = check_text(msg.content)
            if reason:
                offending_messages.append((msg, reason))
    except (discord.Forbidden, discord.NotFound, discord.HTTPException):
        pass

    starter_reason = check_text("\n".join(texts))
    if not starter_reason and not offending_messages:
        return

    reason = starter_reason or offending_messages[0][1]
    processed_ids[thread.id] = time.time()

    # Удаляем публикацию целиком (в форуме удаление ветки удаляет и стартовый пост, и все сообщения)
    deleted = False
    try:
        await thread.delete()
        deleted = True
        log.info(f"Удалена ветка/публикация '{thread.name}' | {reason}")
    except (discord.Forbidden, discord.HTTPException):
        pass

    if not deleted:
        # Фоллбэк: удаляем стартовое сообщение и все нарушающие сообщения
        if starter:
            await safe_delete_message(starter)
        for msg, _ in offending_messages:
            await safe_delete_message(msg)
        log.info(f"Удалено содержимое ветки '{thread.name}' по частям | {reason}")

    author = starter.author if starter else (offending_messages[0][0].author if offending_messages else None)
    if author:
        parent_channel = thread.parent if isinstance(thread.parent, (discord.TextChannel, discord.ForumChannel)) else None
        await notify(parent_channel, f"{author.mention}, публикация удалена: {reason}.")
        await register_and_punish(thread.guild, author, reason, severe=contains_forbidden_ip("\n".join(texts)))


async def scan_forum_channel(forum: discord.ForumChannel):
    # Активные ветки форума
    for thread in list(forum.threads):
        await scan_thread(thread)
    # Архивные ветки (до 20 последних)
    try:
        async for thread in forum.archived_threads(limit=20):
            await scan_thread(thread)
    except (discord.Forbidden, discord.HTTPException):
        pass


@tasks.loop(minutes=SCAN_INTERVAL_MINUTES)
async def periodic_scanner():
    global LAST_SCAN_TS
    await bot.wait_until_ready()
    now = time.time()
    since_dt = datetime.fromtimestamp(max(LAST_SCAN_TS - 30, 0), tz=timezone.utc)

    for guild in bot.guilds:
        try:
            await ensure_guild_protection(guild)
        except Exception as e:
            log.warning(f"[{guild.name}] Ошибка авто-защиты: {e}")

        for channel in guild.text_channels:
            if channel.permissions_for(guild.me).read_message_history:
                await scan_text_channel(channel, since_dt)
                await asyncio.sleep(0.2)

        for forum in guild.forums:
            await scan_forum_channel(forum)
            await asyncio.sleep(0.2)

        # Активные ветки вне форумов
        for thread in list(guild.threads):
            if isinstance(thread.parent, discord.ForumChannel):
                continue
            await scan_thread(thread)
            await asyncio.sleep(0.1)

    LAST_SCAN_TS = now
    log.info(f"Скан завершён. Следующий через {SCAN_INTERVAL_MINUTES} мин.")


# ==================== СОБЫТИЯ ====================

@bot.event
async def on_ready():
    log.info(f"Бот {bot.user} ({bot.user.id}) запущен.")
    log.info(f"Серверов: {len(bot.guilds)}")
    if not periodic_scanner.is_running():
        periodic_scanner.start()


@bot.event
async def on_message(message: discord.Message):
    if message.author.bot or not message.guild:
        return

    if message.content.startswith("!"):
        await bot.process_commands(message)
        return

    reason = check_text(message.content)
    if reason:
        processed_ids[message.id] = time.time()
        await safe_delete_message(message)
        await notify(message.channel, f"{message.author.mention}, {reason}.")
        await register_and_punish(message.guild, message.author, reason, severe=contains_forbidden_ip(message.content))
        # Если сообщение в форумной ветке — удаляем всю публикацию
        if isinstance(message.channel, discord.Thread) and isinstance(message.channel.parent, discord.ForumChannel):
            try:
                await message.channel.delete()
            except (discord.Forbidden, discord.HTTPException):
                pass
        return

    await bot.process_commands(message)


@bot.event
async def on_thread_create(thread: discord.Thread):
    await asyncio.sleep(1)
    await scan_thread(thread)


@bot.event
async def on_member_join(member: discord.Member):
    guild = member.guild
    now = time.time()
    join_times[guild.id].append(now)
    join_times[guild.id] = [t for t in join_times[guild.id] if now - t < RAID_JOIN_WINDOW]
    recent_raid_users[guild.id][member.id] = now

    if len(join_times[guild.id]) > RAID_JOIN_THRESHOLD:
        await on_raid_detected(guild)
        for uid, ts in list(recent_raid_users[guild.id].items()):
            if now - ts > RAID_JOIN_WINDOW:
                continue
            target = guild.get_member(uid)
            if not target:
                continue
            if is_recent(target) and not is_punish_protected(target):
                try:
                    await target.ban(reason="Raid join: new account")
                    log.info(f"RAID-BAN {target}")
                except discord.Forbidden:
                    pass
        recent_raid_users[guild.id].clear()


@bot.event
async def on_guild_channel_create(channel: discord.abc.GuildChannel):
    guild = channel.guild
    now = time.time()
    channel_creates[guild.id].append(now)
    channel_creates[guild.id] = [t for t in channel_creates[guild.id] if now - t < MASS_CREATE_WINDOW]

    if len(channel_creates[guild.id]) > MASS_CREATE_THRESHOLD:
        await on_raid_detected(guild)
        try:
            async for entry in guild.audit_logs(limit=5, action=discord.AuditLogAction.channel_create):
                if entry.user and entry.target and entry.target.id == channel.id:
                    culprit = guild.get_member(entry.user.id)
                    if culprit and not is_punish_protected(culprit):
                        await apply_punishment(culprit, "strip_roles", "Массовое создание каналов (рейд)")
                        await apply_punishment(culprit, "ban", "Массовое создание каналов (рейд)")
                    break
        except discord.Forbidden:
            pass
        channel_creates[guild.id].clear()


@bot.event
async def on_guild_role_create(role: discord.Role):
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
                    if culprit and not is_punish_protected(culprit):
                        await apply_punishment(culprit, "strip_roles", "Массовое создание ролей (рейд)")
                        await apply_punishment(culprit, "ban", "Массовое создание ролей (рейд)")
                    break
        except discord.Forbidden:
            pass
        role_creates[guild.id].clear()


# ==================== КОМАНДЫ ====================

@bot.command()
@commands.has_permissions(administrator=True)
async def sotastatus(ctx):
    embed = discord.Embed(title="SotaBot — статус", color=discord.Color.green())
    embed.add_field(name="Серверов", value=len(bot.guilds), inline=True)
    embed.add_field(name="Пинг", value=f"{round(bot.latency * 1000)} ms", inline=True)
    embed.add_field(name="Скан", value=f"каждые {SCAN_INTERVAL_MINUTES} мин", inline=True)
    embed.add_field(name="Окно наказаний", value=f"{WINDOW_SECONDS} сек", inline=True)
    embed.add_field(name="Порог мута", value=f"{WARN_LIMIT} предупреждений", inline=True)
    embed.add_field(name="Порог бана", value=f"{MUTE_LIMIT} мута / {BAN_LIMIT} бана", inline=True)
    await ctx.send(embed=embed)


@bot.command()
@commands.has_permissions(administrator=True)
async def sotaclear(ctx, member: discord.Member):
    violations.pop((ctx.guild.id, member.id), None)
    await ctx.send(f"История {member.mention} очищена.", delete_after=5)


@bot.command()
@commands.has_permissions(administrator=True)
async def sotatest(ctx, *, text: str):
    reason = check_text(text)
    if reason:
        await ctx.send(f"❌ Будет удалено: **{reason}**")
    else:
        await ctx.send("✅ Текст прошёл фильтр.")


@bot.command()
@commands.has_permissions(administrator=True)
async def sotascan(ctx):
    """Принудительный запуск скана прямо сейчас."""
    global LAST_SCAN_TS
    LAST_SCAN_TS = time.time() - 3600
    await ctx.send("🔍 Запускаю внеочередной скан сервера...", delete_after=5)
    await periodic_scanner()


# ==================== ЗАПУСК ====================

if __name__ == "__main__":
    if not TOKEN:
        log.error("Токен не найден! Проверь переменную API_TOKEN.")
        raise SystemExit(1)
    bot.run(TOKEN, log_handler=None)

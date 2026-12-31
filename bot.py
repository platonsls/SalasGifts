import asyncio, html, logging, os, random, time
from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart, Command
from aiogram.types import Message, CallbackQuery, BotCommand, BotCommandScopeDefault, BotCommandScopeChat
from aiogram.enums import ChatType
from aiogram.utils.keyboard import InlineKeyboardBuilder
from dotenv import load_dotenv
import aiosqlite

load_dotenv()
TOKEN = os.getenv("BOT_TOKEN")
DB = os.getenv("DB_PATH", "salasgifts.db")
OWNER_ID = int(os.getenv("OWNER_ID", "955851100"))
if not TOKEN:
    raise RuntimeError("BOT_TOKEN environment variable is required")
logging.basicConfig(level=logging.INFO)
bot = Bot(TOKEN)
dp = Dispatcher()
pending = {}
timers = {}
bump_states = {}
# Cache group member roles briefly to avoid one Telegram API call per message.
member_role_cache = {}
member_role_locks = {}

async def is_group_admin(chat_id, user_id):
    key=(chat_id,user_id)
    now=time.monotonic()
    cached=member_role_cache.get(key)
    if cached and now-cached[1] < 60:
        return cached[0]
    lock=member_role_locks.setdefault(key,asyncio.Lock())
    async with lock:
        now=time.monotonic()
        cached=member_role_cache.get(key)
        if cached and now-cached[1] < 60:
            return cached[0]
        try:
            member=await bot.get_chat_member(chat_id,user_id)
            is_admin=member.status in ("administrator","creator")
            member_role_cache[key]=(is_admin,time.monotonic())
            return is_admin
        except Exception:
            # Reuse a previously verified role during a transient Telegram API error.
            if cached:
                return cached[0]
            logging.exception("Could not verify group role for user %s in chat %s",user_id,chat_id)
            return None

async def db_exec(sql, args=(), fetch=False):
    async with aiosqlite.connect(DB) as db:
        cur = await db.execute(sql, args)
        result = await cur.fetchall() if fetch else None
        await db.commit()
        return result

async def is_allowed(uid):
    if uid == OWNER_ID:
        return True
    rows = await db_exec("SELECT 1 FROM allowed_users WHERE user_id=?", (uid,), True)
    return bool(rows)

async def access_denied(target):
    await target.answer("⛔ Доступ закрыт. Обратитесь к владельцу бота.")

async def init_db():
    os.makedirs(os.path.dirname(DB) or ".", exist_ok=True)
    await db_exec("""CREATE TABLE IF NOT EXISTS chats(
        chat_id INTEGER PRIMARY KEY, title TEXT, admin_id INTEGER,
        raffle_on INTEGER DEFAULT 0, description TEXT DEFAULT '',
        ticket_limit INTEGER DEFAULT 20, winners INTEGER DEFAULT 1,
        bump_on INTEGER DEFAULT 0, bump_seconds INTEGER DEFAULT 180,
        bump_prize TEXT DEFAULT '',
        total_ticket_limit INTEGER DEFAULT 100,
        photo_file_id TEXT DEFAULT '')""")
    async with aiosqlite.connect(DB) as db:
        cur = await db.execute("PRAGMA table_info(chats)")
        columns = {r[1] for r in await cur.fetchall()}
        if "total_ticket_limit" not in columns:
            await db.execute("ALTER TABLE chats ADD COLUMN total_ticket_limit INTEGER DEFAULT 100")
        if "photo_file_id" not in columns:
            await db.execute("ALTER TABLE chats ADD COLUMN photo_file_id TEXT DEFAULT ''")
        await db.commit()
    await db_exec("""CREATE TABLE IF NOT EXISTS tickets(
        chat_id INTEGER, user_id INTEGER, username TEXT, count INTEGER DEFAULT 0,
        warning_count INTEGER DEFAULT 0,
        PRIMARY KEY(chat_id,user_id))""")
    async with aiosqlite.connect(DB) as db:
        cur = await db.execute("PRAGMA table_info(tickets)")
        ticket_columns = {r[1] for r in await cur.fetchall()}
        if "warning_count" not in ticket_columns:
            await db.execute("ALTER TABLE tickets ADD COLUMN warning_count INTEGER DEFAULT 0")
        await db.commit()
    await db_exec("""CREATE TABLE IF NOT EXISTS raffle_winners(
        chat_id INTEGER, position INTEGER, user_id INTEGER, username TEXT, count INTEGER,
        PRIMARY KEY(chat_id,position))""")
    await db_exec("""CREATE TABLE IF NOT EXISTS selected(
        user_id INTEGER PRIMARY KEY, chat_id INTEGER)""")
    await db_exec("""CREATE TABLE IF NOT EXISTS user_chats(
        user_id INTEGER, chat_id INTEGER, PRIMARY KEY(user_id,chat_id))""")
    # Preserve groups connected before multi-group support.
    await db_exec("""INSERT OR IGNORE INTO user_chats(user_id,chat_id)
        SELECT user_id,chat_id FROM selected""")
    await db_exec("""CREATE TABLE IF NOT EXISTS allowed_users(
        user_id INTEGER PRIMARY KEY, added_by INTEGER)""")

async def chat_row(cid):
    async with aiosqlite.connect(DB) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM chats WHERE chat_id=?", (cid,))
        return await cur.fetchone()

async def selected(uid):
    rows = await db_exec("SELECT chat_id FROM selected WHERE user_id=?", (uid,), True)
    return rows[0][0] if rows else None

async def setv(cid, field, value):
    allowed = {"raffle_on","description","ticket_limit","winners","bump_on","bump_seconds","bump_prize","total_ticket_limit","photo_file_id"}
    if field not in allowed: return
    await db_exec(f"UPDATE chats SET {field}=? WHERE chat_id=?", (value,cid))

def main_kb():
    b=InlineKeyboardBuilder()
    b.button(text="📋 Мои группы", callback_data="my_groups")
    b.button(text="⚙️ Настройки", callback_data="settings")
    b.button(text="📊 Статистика", callback_data="stats")
    b.button(text="➕ Как подключить группу", callback_data="connect")
    b.adjust(1)
    return b.as_markup()

def settings_kb(c):
    b=InlineKeyboardBuilder()
    b.button(text=f"🎟️ Лотерея: {'ВКЛ' if c['raffle_on'] else 'ВЫКЛ'}",callback_data="toggle_raffle")
    b.button(text=f"⚔️ Перебивы: {'ВКЛ' if c['bump_on'] else 'ВЫКЛ'}",callback_data="toggle_bump")
    b.button(text=f"🎟️ Билетов всего: {c['total_ticket_limit'] or 'без лимита'}",callback_data="total_limit")
    b.button(text=f"Лимит на участника: {c['ticket_limit'] or 'без лимита'}",callback_data="limit")
    b.button(text=f"Количество победителей: {c['winners']}",callback_data="winners")
    b.button(text="📝 Описание лотереи",callback_data="description")
    b.button(text="🖼️ Фото публикации",callback_data="photo")
    b.button(text=f"⏱️ Длительность перебива: {c['bump_seconds']} сек.",callback_data="duration")
    b.button(text="🎁 Приз перебива",callback_data="prize")
    b.button(text="📣 Опубликовать условия",callback_data="publish")
    if c["raffle_on"] or c["bump_on"]:
        b.button(text="⏹ Завершить ивент",callback_data="end_event")
    b.adjust(1)
    return b.as_markup()

@dp.message(CommandStart(), F.chat.type == ChatType.PRIVATE)
async def start(m):
    if not await is_allowed(m.from_user.id):
        return await access_denied(m)
    owner_help = "\n\n👑 Управление доступом:\n/grant ID — разрешить доступ\n/revoke ID — запретить доступ" if m.from_user.id == OWNER_ID else ""
    await m.answer("🎁 <b>SalasGifts</b>\nДобавьте бота в группу, отключите Privacy Mode через @BotFather, выдайте права администратора и выполните /setup в группе. Затем настройте ивенты здесь."+owner_help,parse_mode="HTML",reply_markup=main_kb())

@dp.message(Command("grant"), F.chat.type == ChatType.PRIVATE)
async def grant(m):
    if m.from_user.id != OWNER_ID: return await access_denied(m)
    parts=(m.text or "").split()
    if len(parts)!=2 or not parts[1].isdigit(): return await m.answer("Использование: /grant TELEGRAM_ID")
    uid=int(parts[1])
    if uid==OWNER_ID: return await m.answer("Ты уже владелец.")
    await db_exec("INSERT OR IGNORE INTO allowed_users(user_id,added_by) VALUES(?,?)",(uid,OWNER_ID))
    await m.answer(f"✅ Доступ разрешён для ID {uid}.")

@dp.message(Command("revoke"), F.chat.type == ChatType.PRIVATE)
async def revoke(m):
    if m.from_user.id != OWNER_ID: return await access_denied(m)
    parts=(m.text or "").split()
    if len(parts)!=2 or not parts[1].isdigit(): return await m.answer("Использование: /revoke TELEGRAM_ID")
    uid=int(parts[1])
    if uid==OWNER_ID: return await m.answer("Нельзя удалить владельца.")
    await db_exec("DELETE FROM allowed_users WHERE user_id=?",(uid,))
    pending.pop(uid,None)
    await m.answer(f"✅ Доступ отозван для ID {uid}.")

@dp.message(Command("setup"), F.chat.type.in_({ChatType.GROUP,ChatType.SUPERGROUP}))
async def setup(m):
    if not m.from_user or not await is_allowed(m.from_user.id): return
    member=await bot.get_chat_member(m.chat.id,m.from_user.id)
    if member.status not in ("administrator","creator"):
        return await m.reply("Настроить бота может только администратор группы.")
    await db_exec("""INSERT INTO chats(chat_id,title,admin_id) VALUES(?,?,?)
        ON CONFLICT(chat_id) DO UPDATE SET title=excluded.title,admin_id=excluded.admin_id""",
        (m.chat.id,m.chat.title or "Группа",m.from_user.id))
    await db_exec("INSERT OR IGNORE INTO user_chats(user_id,chat_id) VALUES(?,?)",(m.from_user.id,m.chat.id))
    await db_exec("INSERT INTO selected(user_id,chat_id) VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET chat_id=excluded.chat_id",(m.from_user.id,m.chat.id))
    await m.reply("✅ Группа подключена. Откройте ЛС с ботом и нажмите /start.")
    try: await bot.send_message(m.from_user.id,"Группа подключена. Настройки доступны ниже.",reply_markup=main_kb())
    except Exception: pass

@dp.callback_query(F.data == "connect")
async def connect(c):
    await c.message.answer("Добавьте меня в группу, выдайте права администратора и выполните /setup от имени администратора.")

@dp.callback_query(F.data == "my_groups")
async def my_groups(c):
    rows=await db_exec("""SELECT ch.chat_id,ch.title
        FROM user_chats uc JOIN chats ch ON ch.chat_id=uc.chat_id
        WHERE uc.user_id=? ORDER BY ch.title""",(c.from_user.id,),True)
    if not rows:
        await c.message.answer("Пока нет подключённых групп. Добавь бота в группу, выдай ему права администратора и выполни там /setup.")
        return
    b=InlineKeyboardBuilder()
    for chat_id,title in rows:
        b.button(text=f"📍 {title}",callback_data=f"choose_group:{chat_id}")
    b.adjust(1)
    await c.message.answer("📋 Твои группы. Выбери группу для управления:",reply_markup=b.as_markup())

@dp.callback_query(F.data.startswith("choose_group:"))
async def choose_group(c):
    try: cid=int(c.data.split(":",1)[1])
    except ValueError:
        await c.answer("Некорректная группа.",show_alert=True); return
    rows=await db_exec("SELECT 1 FROM user_chats WHERE user_id=? AND chat_id=?",(c.from_user.id,cid),True)
    if not rows:
        await c.answer("У тебя нет доступа к этой группе.",show_alert=True); return
    await db_exec("INSERT INTO selected(user_id,chat_id) VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET chat_id=excluded.chat_id",(c.from_user.id,cid))
    row=await chat_row(cid)
    await c.message.answer(f"✅ Выбрана группа: {row['title']}\nТеперь можно открыть настройки.",reply_markup=main_kb())

@dp.callback_query(F.data == "settings")
async def settings(c):
    cid=await selected(c.from_user.id)
    row=await chat_row(cid) if cid else None
    access=await db_exec("SELECT 1 FROM user_chats WHERE user_id=? AND chat_id=?",(c.from_user.id,cid),True) if cid else []
    if not row or not access:
        await c.answer("Сначала подключи группу через /setup, затем выбери её в «Мои группы».",show_alert=True); return
    await c.message.answer(f"⚙️ Настройки: {row['title']}",reply_markup=settings_kb(row))

@dp.callback_query(F.data == "stats")
async def stats(c):
    cid=await selected(c.from_user.id)
    access=await db_exec("SELECT 1 FROM user_chats WHERE user_id=? AND chat_id=?",(c.from_user.id,cid),True) if cid else []
    if not cid or not access: await c.answer("Сначала подключите и выберите группу в «Мои группы».",show_alert=True); return
    rows=await db_exec("SELECT COUNT(*),COALESCE(SUM(count),0) FROM tickets WHERE chat_id=?",(cid,),True)
    await c.message.answer(f"📊 Участников: {rows[0][0]}\n🎟️ Билетов: {rows[0][1]}")

@dp.callback_query(F.data.startswith(("toggle_","limit","total_limit","photo","winners","description","duration","prize","publish","end_event")))
async def actions(c):
    cid=await selected(c.from_user.id); row=await chat_row(cid) if cid else None
    access=await db_exec("SELECT 1 FROM user_chats WHERE user_id=? AND chat_id=?",(c.from_user.id,cid),True) if cid else []
    if not row or not access:
        await c.answer("Нет доступа к выбранной группе. Открой «Мои группы».",show_alert=True); return
    action=c.data
    if action=="end_event":
        await c.answer("Завершаю активные ивенты…")
        messages=[]
        if row["raffle_on"]:
            await setv(cid,"raffle_on",0)
            entries=await db_exec("SELECT user_id,username,count FROM tickets WHERE chat_id=?",(cid,),True)
            pool=[uid for uid,username,count in entries for _ in range(count)]
            winners=[]
            remaining=list(entries)
            for _ in range(min(row["winners"],len(remaining))):
                chosen=random.choice(pool)
                uid,username,count=next(item for item in remaining if item[0]==chosen)
                winners.append((uid,username,count))
                pool=[candidate for candidate in pool if candidate!=chosen]
                remaining=[item for item in remaining if item[0]!=chosen]
            await db_exec("DELETE FROM raffle_winners WHERE chat_id=?",(cid,))
            for position,(uid,username,count) in enumerate(winners,1):
                await db_exec("INSERT INTO raffle_winners(chat_id,position,user_id,username,count) VALUES(?,?,?,?,?)",(cid,position,uid,username,count))
            result="🏁 <b>Лотерея завершена досрочно!</b>"
            if winners:
                result+="\n\n🎉 <b>Победители:</b>\n"+ "\n".join(f"{i}. {html.escape(username)} — {count} билет(ов)" for i,(uid,username,count) in enumerate(winners,1))
            else:
                result+="\\n\\nНедостаточно участников для выбора победителей."
            messages.append(result)
        if row["bump_on"]:
            await setv(cid,"bump_on",0)
            task=timers.pop(cid,None)
            state=bump_states.pop(cid,None)
            if task and not task.done():
                task.cancel()
            if state:
                messages.append(f"⏹ <b>Перебив завершён досрочно!</b>\nПобедитель: {state['name']}")
            else:
                messages.append("⏹ Перебив завершён досрочно.")
        for message in messages:
            await bot.send_message(cid,message,parse_mode="HTML")
    elif action=="toggle_raffle":
        if not row["raffle_on"]:
            await db_exec("DELETE FROM tickets WHERE chat_id=?",(cid,))
            await db_exec("DELETE FROM raffle_winners WHERE chat_id=?",(cid,))
            await setv(cid,"raffle_on",1)
        else:
            await setv(cid,"raffle_on",0)
    elif action=="toggle_bump": await setv(cid,"bump_on",1-row["bump_on"])
    elif action in ("limit","total_limit","winners","description","duration","prize","photo"):
        pending[c.from_user.id]=(action,cid)
        prompts={"limit":"Лимит билетов на одного участника (0 = без лимита):","total_limit":"Общее количество билетов в лотерее (0 = без лимита):","winners":"Количество победителей (1–20):","description":"Описание лотереи (отправьте - чтобы очистить):","duration":"Длительность перебива в секундах (например 180):","prize":"Название приза перебива (или - чтобы очистить):","photo":"Отправьте фото для публикации или «-», чтобы удалить фото."}
        await c.message.answer(prompts[action]); return
    elif action=="publish":
        row=await chat_row(cid)
        text="🎁 <b>SalasGifts — условия ивентов</b>\n\n"
        if row["raffle_on"]:
            text+="🎟️ <b>ЛОТЕРЕЯ</b>\n"+html.escape(row["description"] or "Участвуйте и получайте билеты за сообщения.")+f"\nЗа каждое сообщение: 1 билет\nВсего билетов: {row['total_ticket_limit'] or 'без лимита'}\nЛимит на участника: {row['ticket_limit'] or 'без лимита'}\nПобедителей: {row['winners']}\n\n"
        if row["bump_on"]:
            text+=f"⚔️ <b>ПЕРЕБИВЫ</b>\nУдержите последнее сообщение {row['bump_seconds']} секунд и победите.\n"
            if row["bump_prize"]: text+="Приз: "+html.escape(row["bump_prize"])
        if row["photo_file_id"] and len(text)<=1024:
            await bot.send_photo(cid,row["photo_file_id"],caption=text,parse_mode="HTML")
        elif row["photo_file_id"]:
            await bot.send_photo(cid,row["photo_file_id"])
            await bot.send_message(cid,text,parse_mode="HTML")
        else:
            await bot.send_message(cid,text,parse_mode="HTML")
    row=await chat_row(cid)
    await c.message.answer("⚙️ Настройки",reply_markup=settings_kb(row))

@dp.callback_query()
async def guard_callbacks(c):
    if not await is_allowed(c.from_user.id):
        await c.answer("⛔ Доступ закрыт.",show_alert=True)
        return
    await c.answer()

@dp.message(F.chat.type == ChatType.PRIVATE)
async def private_values(m):
    if not m.from_user or not await is_allowed(m.from_user.id): return await access_denied(m)
    if m.from_user.id not in pending: return
    action,cid=pending.pop(m.from_user.id)
    try:
        if action=="photo":
            if m.photo: await setv(cid,"photo_file_id",m.photo[-1].file_id)
            elif m.text and m.text.strip()=="-": await setv(cid,"photo_file_id","")
            else:
                pending[m.from_user.id]=(action,cid)
                await m.answer("Отправьте фотографию или «-» для удаления.")
                return
        elif action in ("limit","total_limit","winners","duration"):
            if not m.text: raise ValueError()
            n=int(m.text)
            if action in ("limit","total_limit") and n<0: raise ValueError()
            if action=="winners" and not 1<=n<=20: raise ValueError()
            if action=="duration" and not 10<=n<=86400: raise ValueError()
            field={"limit":"ticket_limit","total_limit":"total_ticket_limit","winners":"winners","duration":"bump_seconds"}[action]
            await setv(cid,field,n)
        else:
            if not m.text: raise ValueError()
            field={"description":"description","prize":"bump_prize"}[action]
            await setv(cid,field,"" if m.text.strip()=="-" else m.text[:1000])
    except ValueError:
        pending[m.from_user.id]=(action,cid)
        await m.answer("Некорректное значение. Попробуйте ещё раз."); return
    await m.answer("✅ Сохранено.",reply_markup=settings_kb(await chat_row(cid)))

async def issue_ticket(cid, uid, username, per_user_limit, total_limit, winners_count):
    async with aiosqlite.connect(DB) as db:
        await db.execute("BEGIN IMMEDIATE")
        cur=await db.execute("SELECT raffle_on FROM chats WHERE chat_id=?",(cid,))
        state=await cur.fetchone()
        if not state or not state[0]:
            await db.commit()
            return {"issued":False,"reason":"closed"}
        cur=await db.execute("SELECT count FROM tickets WHERE chat_id=? AND user_id=?",(cid,uid))
        row=await cur.fetchone()
        old=row[0] if row else 0
        cur=await db.execute("SELECT COALESCE(SUM(count),0) FROM tickets WHERE chat_id=?",(cid,))
        total=(await cur.fetchone())[0]
        if per_user_limit and old>=per_user_limit:
            cur=await db.execute("SELECT warning_count FROM tickets WHERE chat_id=? AND user_id=?",(cid,uid))
            warning_row=await cur.fetchone()
            warning_count=warning_row[0] if warning_row else 0
            if warning_count<2:
                await db.execute("UPDATE tickets SET warning_count=warning_count+1 WHERE chat_id=? AND user_id=?",(cid,uid))
            await db.commit()
            return {"issued":False,"reason":"user_limit" if warning_count<2 else "user_limit_silent","user_count":old}
        if total_limit and total>=total_limit:
            await db.execute("UPDATE chats SET raffle_on=0 WHERE chat_id=?",(cid,))
            await db.commit()
            return {"issued":False,"reason":"closed"}
        new=old+1
        await db.execute("""INSERT INTO tickets(chat_id,user_id,username,count) VALUES(?,?,?,?)
            ON CONFLICT(chat_id,user_id) DO UPDATE SET username=excluded.username,count=excluded.count""",(cid,uid,username,new))
        total+=1
        drawn=None
        if total_limit and total>=total_limit:
            await db.execute("UPDATE chats SET raffle_on=0 WHERE chat_id=?",(cid,))
            cur=await db.execute("SELECT user_id,username,count FROM tickets WHERE chat_id=?",(cid,))
            entries=await cur.fetchall()
            pool=[user_id for user_id,name,count in entries for _ in range(count)]
            drawn=[]
            for _ in range(min(winners_count,len(entries))):
                chosen=random.choice(pool)
                user_id,name,count=next(row for row in entries if row[0]==chosen)
                drawn.append({"user_id":user_id,"username":name,"count":count})
                pool=[candidate for candidate in pool if candidate!=chosen]
                entries=[row for row in entries if row[0]!=chosen]
        remaining_tickets = max(0, total_limit - total) if total_limit else None
        await db.commit()
        return {"issued":True,"user_count":new,"total_count":total,"remaining_tickets":remaining_tickets,"winners":drawn}

async def bump_clock(cid, uid, name, msgid, duration):
    countdown=None
    started=time.monotonic()
    try:
        while True:
            left=max(0,duration-int(time.monotonic()-started))
            if left==30:
                try: await bot.send_message(cid,f"⚠️ Осталось 30 секунд до победы {name}!",reply_to_message_id=msgid)
                except Exception: pass
            if left<=10:
                if countdown is None:
                    try:
                        msg=await bot.send_message(cid,f"🏆 Победа через {left} сек. — {name}",reply_to_message_id=msgid)
                        countdown=msg.message_id
                    except Exception: pass
                elif countdown:
                    try: await bot.edit_message_text(f"🏆 Победа через {left} сек. — {name}",chat_id=cid,message_id=countdown)
                    except Exception: pass
            if left<=0:
                try: await bot.send_message(cid,f"🏆 <b>Победа в перебивах!</b>\n{name} удержал последнее сообщение.",reply_to_message_id=msgid,parse_mode="HTML")
                except Exception: pass
                if bump_states.get(cid,{}).get("message_id")==msgid:
                    bump_states.pop(cid,None)
                    timers.pop(cid,None)
                return
            await asyncio.sleep(1)
    except asyncio.CancelledError:
        if countdown:
            try: await bot.edit_message_text("↩️ Перебив обновлён.",chat_id=cid,message_id=countdown)
            except Exception: pass
        raise

@dp.message(Command("ticket"), F.chat.type.in_({ChatType.GROUP,ChatType.SUPERGROUP}))
async def manual_ticket(m):
    if not m.from_user:
        return
    admin = await bot.get_chat_member(m.chat.id, m.from_user.id)
    if admin.status not in ("administrator", "creator"):
        return await m.reply("⛔ Выдать билет может только администратор группы.")
    if not m.reply_to_message or not m.reply_to_message.from_user:
        return await m.reply("Использование: ответьте на сообщение участника командой /ticket.")
    target = m.reply_to_message.from_user
    if target.is_bot or target.id == OWNER_ID or m.reply_to_message.sender_chat:
        return await m.reply("⛔ Этому отправителю нельзя выдать билет.")
    target_admin = await is_group_admin(m.chat.id, target.id)
    if target_admin is None:
        return await m.reply("⚠️ Не удалось проверить статус участника. Попробуйте ещё раз.")
    if target_admin:
        return await m.reply("⛔ Администраторы группы не участвуют в лотерее.")
    c = await chat_row(m.chat.id)
    if not c:
        return await m.reply("Сначала подключите группу командой /setup.")
    if not c["raffle_on"]:
        return await m.reply("Сейчас лотерея выключена.")
    username = "@" + target.username if target.username else target.full_name
    result = await issue_ticket(m.chat.id, target.id, username, c["ticket_limit"], c["total_ticket_limit"], c["winners"])
    if not result["issued"]:
        if result["reason"] == "user_limit":
            return await m.reply(f"⚠️ У участника уже максимальное количество билетов: {result['user_count']}.")
        if result["reason"] == "user_limit_silent":
            return await m.reply("Участник достиг лимита билетов.")
        return await m.reply("Лотерея уже завершена или достигнут общий лимит билетов.")
    remaining_text = (f"Осталось билетов: {result['remaining_tickets']}" if result["remaining_tickets"] is not None else "Осталось билетов: без общего лимита")
    ticket_text = f"🎟️ Администратор выдал билет участнику {html.escape(username)}. Всего у него: {result['user_count']}.\\n{remaining_text}."
    if result.get("winners") is not None:
        await db_exec("DELETE FROM raffle_winners WHERE chat_id=?", (m.chat.id,))
        for position, winner in enumerate(result["winners"], 1):
            await db_exec("INSERT INTO raffle_winners(chat_id,position,user_id,username,count) VALUES(?,?,?,?,?)",
                          (m.chat.id, position, winner["user_id"], winner["username"], winner["count"]))
        lines = [ticket_text, "", "🏁 <b>Лотерея завершена! Все билеты разобраны.</b>", "", "🎉 <b>Победители:</b>"]
        if result["winners"]:
            lines.extend(f"{i}. {html.escape(w['username'])} — {w['count']} билет(ов)" for i, w in enumerate(result["winners"], 1))
        else:
            lines.append("Недостаточно участников для выбора победителей.")
        return await m.reply("\\n".join(lines), parse_mode="HTML")
    await m.reply(ticket_text, parse_mode="HTML")

@dp.message(Command("reroll"), F.chat.type.in_({ChatType.GROUP,ChatType.SUPERGROUP}))
async def reroll(m):
    if not m.from_user:
        return
    member=await bot.get_chat_member(m.chat.id,m.from_user.id)
    if member.status not in ("administrator","creator"):
        return await m.reply("⛔ Переиграть победителя может только администратор группы.")
    chat=await chat_row(m.chat.id)
    if not chat:
        return await m.reply("Сначала подключите группу командой /setup.")
    if chat["raffle_on"]:
        return await m.reply("Сначала завершите текущую лотерею.")
    async with aiosqlite.connect(DB) as db:
        await db.execute("BEGIN IMMEDIATE")
        cur=await db.execute("SELECT position,user_id,username FROM raffle_winners WHERE chat_id=? ORDER BY position DESC LIMIT 1",(m.chat.id,))
        previous=await cur.fetchone()
        if not previous:
            await db.rollback()
            return await m.reply("Нет сохранённого победителя для переигровки. Переигровка доступна для розыгрышей, завершённых после обновления бота.")
        position,old_uid,old_name=previous
        cur=await db.execute("SELECT user_id,username,count FROM tickets WHERE chat_id=? AND count>0",(m.chat.id,))
        entries=await cur.fetchall()
        cur=await db.execute("SELECT user_id FROM raffle_winners WHERE chat_id=? AND position<>?",(m.chat.id,position))
        excluded={row[0] for row in await cur.fetchall()}
        eligible=[entry for entry in entries if entry[0] not in excluded and entry[0]!=old_uid]
        pool=[uid for uid,username,count in eligible for _ in range(count)]
        if not pool:
            await db.rollback()
            return await m.reply("Нет других участников с билетами для выбора нового победителя.")
        new_uid=random.choice(pool)
        new_entry=next(entry for entry in eligible if entry[0]==new_uid)
        await db.execute("UPDATE raffle_winners SET user_id=?,username=?,count=? WHERE chat_id=? AND position=?",(new_entry[0],new_entry[1],new_entry[2],m.chat.id,position))
        await db.commit()
    await m.reply(f"🔄 <b>Победитель переигран!</b>\nПредыдущий: {html.escape(old_name)}\nНовый победитель: {html.escape(new_entry[1])} — {new_entry[2]} билет(ов).",parse_mode="HTML")

@dp.message(F.chat.type.in_({ChatType.GROUP,ChatType.SUPERGROUP}))
async def group_events(m):
    # Messages sent on behalf of a channel/chat are not individual participants.
    if m.sender_chat or not m.from_user or m.from_user.is_bot: return
    # Owner is never an event participant.
    if m.from_user.id == OWNER_ID: return
    # Use a short-lived role cache instead of calling Telegram for every message.
    admin_status=await is_group_admin(m.chat.id,m.from_user.id)
    if admin_status is None or admin_status: return
    c=await chat_row(m.chat.id)
    if not c or (m.text and m.text.startswith("/")): return
    if not (m.text or m.photo or m.video or m.document or m.animation or m.sticker or m.voice or m.video_note): return
    u=m.from_user
    name="@"+u.username if u.username else u.full_name
    if c["raffle_on"]:
        result=await issue_ticket(m.chat.id,u.id,name,c["ticket_limit"],c["total_ticket_limit"],c["winners"])
        if result["issued"]:
            # The event may have been ended after issue_ticket committed but
            # before this reply was sent. Do not announce a ticket for a closed raffle.
            current_chat = await chat_row(m.chat.id)
            if current_chat and (current_chat["raffle_on"] or result.get("winners") is not None):
                remaining_text = (f"Осталось билетов: {result['remaining_tickets']}" if result["remaining_tickets"] is not None else "Осталось билетов: без общего лимита")
                try: await m.reply(f"🎟️ Вам начислен 1 билет! Всего у вас: {result['user_count']}.\\n{remaining_text}.")
                except Exception: pass
        elif result["reason"]=="user_limit":
            try: await m.reply(f"⚠️ Вы достигли лимита билетов: {result['user_count']}.")
            except Exception: pass
        if result.get("winners") is not None:
            lines=["🏁 <b>Лотерея завершена! Все билеты разобраны.</b>",""]
            if result["winners"]:
                lines.append("🎉 <b>Победители:</b>")
                lines.extend(f"{i}. {html.escape(w['username'])} — {w['count']} билет(ов)" for i,w in enumerate(result["winners"],1))
            else: lines.append("Недостаточно участников для выбора победителей.")
            if result["winners"]:
                await db_exec("DELETE FROM raffle_winners WHERE chat_id=?",(m.chat.id,))
                for position,winner in enumerate(result["winners"],1):
                    await db_exec("INSERT INTO raffle_winners(chat_id,position,user_id,username,count) VALUES(?,?,?,?,?)",(m.chat.id,position,winner["user_id"],winner["username"],winner["count"]))
            try: await m.reply("\n".join(lines),parse_mode="HTML")
            except Exception: pass
    if c["bump_on"]:
        task=timers.get(m.chat.id)
        if task and not task.done(): task.cancel()
        bump_states[m.chat.id]={"user_id":u.id,"name":html.escape(name),"message_id":m.message_id}
        timers[m.chat.id]=asyncio.create_task(bump_clock(m.chat.id,u.id,html.escape(name),m.message_id,int(c["bump_seconds"])))

async def main():
    await init_db()
    # Publish commands in Telegram's slash-command menu.
    await bot.set_my_commands([
        BotCommand(command="start", description="Открыть главное меню"),
        BotCommand(command="setup", description="Подключить группу (для администраторов)"),
        BotCommand(command="reroll", description="Переиграть победителя лотереи"),
        BotCommand(command="ticket", description="Выдать билет участнику (ответом на сообщение)"),
    ], scope=BotCommandScopeDefault())
    await bot.set_my_commands([
        BotCommand(command="start", description="Открыть главное меню"),
        BotCommand(command="setup", description="Подключить группу"),
        BotCommand(command="grant", description="Разрешить доступ: /grant ID"),
        BotCommand(command="revoke", description="Запретить доступ: /revoke ID"),
    ], scope=BotCommandScopeChat(chat_id=OWNER_ID))
    logging.info("SalasGifts polling started")
    await dp.start_polling(bot)

if __name__=="__main__":
    asyncio.run(main())

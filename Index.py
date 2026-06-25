#!/usr/bin/env python3
"""
Telegram-бот для грузоперевозок на Газели (Москва и МО)
- Калькулятор цен с учётом всех факторов
- Автоответы на запросы клиентов из Авито
- Интеграция с Avito Messenger API
- Квалификация лидов
"""

import os
import json
import asyncio
import logging
import math
from datetime import datetime, time as dt_time
from enum import Enum
from dataclasses import dataclass
from typing import Optional

# pip install python-telegram-bot aiohttp python-dotenv
from telegram import (
    Update, InlineKeyboardButton, InlineKeyboardMarkup,
    ReplyKeyboardMarkup, KeyboardButton
)
from telegram.ext import (
    Application, CommandHandler, MessageHandler, CallbackQueryHandler,
    ConversationHandler, filters, ContextTypes
)
from dotenv import load_dotenv
import aiohttp

load_dotenv()

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# ═══════════════════════════════════════════════════════════════════
# КОНФИГУРАЦИЯ — НАСТРОЙТЕ ПОД СЕБЯ
# ═══════════════════════════════════════════════════════════════════

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "YOUR_BOT_TOKEN")
AVITO_CLIENT_ID = os.getenv("AVITO_CLIENT_ID", "")
AVITO_CLIENT_SECRET = os.getenv("AVITO_CLIENT_SECRET", "")
ADMIN_CHAT_ID = os.getenv("ADMIN_CHAT_ID", "")  # Ваш Telegram ID для уведомлений

# Имя компании для бота
COMPANY_NAME = os.getenv("COMPANY_NAME", "ГрузМосква")
PHONE_NUMBER = os.getenv("PHONE_NUMBER", "+7 (XXX) XXX-XX-XX")


# ═══════════════════════════════════════════════════════════════════
# КАЛЬКУЛЯТОР ЦЕН — ТАРИФНАЯ СЕТКА
# ═══════════════════════════════════════════════════════════════════

class VehicleType(Enum):
    GAZEL_STANDARD = "gazel_standard"       # Газель стандарт (тент/фургон) 3м
    GAZEL_EXTENDED = "gazel_extended"        # Газель удлинённая 4м
    GAZEL_LONG = "gazel_long"               # Газель длинная 5-6м (Next)
    GAZEL_OPEN = "gazel_open"               # Газель открытый борт


class ServiceType(Enum):
    HOURLY = "hourly"               # Почасовая (по городу)
    FIXED_ROUTE = "fixed_route"     # Фиксированный маршрут
    MOVING = "moving"               # Переезд под ключ
    DELIVERY = "delivery"           # Доставка стройматериалов / товаров
    INTERCITY = "intercity"         # Межгород


@dataclass
class PriceConfig:
    """Тарифная сетка — ИЗМЕНИТЕ ПОД СВОИ ЦЕНЫ"""
    # === Почасовые тарифы (₽/час) ===
    hourly_rates = {
        VehicleType.GAZEL_STANDARD: {
            "weekday_day": 800,      # Пн-Пт 08:00–20:00
            "weekday_night": 950,    # Пн-Пт 20:00–08:00
            "weekend": 950,          # Сб-Вс целый день
        },
        VehicleType.GAZEL_EXTENDED: {
            "weekday_day": 950,
            "weekday_night": 1100,
            "weekend": 1100,
        },
        VehicleType.GAZEL_LONG: {
            "weekday_day": 1100,
            "weekday_night": 1300,
            "weekend": 1300,
        },
        VehicleType.GAZEL_OPEN: {
            "weekday_day": 900,
            "weekday_night": 1050,
            "weekend": 1050,
        },
    }

    # === Минимальный заказ (часов) ===
    min_hours = {
        VehicleType.GAZEL_STANDARD: 2,
        VehicleType.GAZEL_EXTENDED: 3,
        VehicleType.GAZEL_LONG: 3,
        VehicleType.GAZEL_OPEN: 3,
    }

    # === Грузчики ===
    loader_hourly_rate = 600         # ₽/час за 1 грузчика (лифт / 1 этаж)
    loader_stairs_rate = 700         # ₽/час за 1 грузчика (ручной подъём/спуск)
    loader_min_hours = 2             # Минимум часов для грузчиков

    # === Километраж за МКАД ===
    km_outside_mkad = 35             # ₽ за км в одну сторону
    km_outside_mkad_return = True    # Оплата в оба конца

    # === Пробег свыше нормы по Москве ===
    km_over_norm_city = 30           # ₽ за км свыше 30 км в черте Москвы
    km_norm_city = 30                # Норма пробега включена (км)

    # === Доплаты за зону ===
    ttk_surcharge = 500              # Въезд в ТТК
    sadovoe_surcharge = 800          # Въезд в Садовое кольцо
    bulvar_surcharge = 1000          # Въезд в Бульварное кольцо

    # === Дополнительные услуги ===
    packing_per_item = 150           # Упаковка за 1 единицу (стрейч/пупырка)
    furniture_disassembly = 800      # Разборка мебели (за предмет)
    furniture_assembly = 800         # Сборка мебели (за предмет)
    trash_removal = 2000             # Вывоз мусора (за рейс)
    cargo_insurance_pct = 0.5        # Страхование груза (% от заявл. стоимости)
    urgent_surcharge_pct = 30        # Наценка за срочность (подача < 1 час), %
    night_delivery_pct = 20          # Наценка за ночную доставку (22:00–07:00), %

    # === Межгород ===
    intercity_per_km = 25            # ₽ за км (межгород, в одну сторону)
    intercity_min_price = 5000       # Минимальная стоимость межгорода

    # === Фиксированные переезды (под ключ) ===
    moving_prices = {
        "studio": 4500,              # Студия
        "1room": 6000,               # 1-комнатная
        "2room": 9000,               # 2-комнатная
        "3room": 13000,              # 3-комнатная
        "4room": 17000,              # 4+ комнатная
        "office_small": 8000,        # Офис до 30 м²
        "office_medium": 15000,      # Офис 30-80 м²
        "office_large": 25000,       # Офис 80+ м²
        "dacha": 7000,               # Дачный переезд
    }


PRICES = PriceConfig()

# Описания машин
VEHICLE_INFO = {
    VehicleType.GAZEL_STANDARD: {
        "name": "Газель стандарт (тент/фургон)",
        "length": "3.0 м",
        "width": "1.9 м",
        "height": "1.8 м",
        "volume": "~10 м³",
        "capacity": "до 1.5 т",
        "emoji": "🚛",
    },
    VehicleType.GAZEL_EXTENDED: {
        "name": "Газель удлинённая (тент/фургон)",
        "length": "4.2 м",
        "width": "2.0 м",
        "height": "2.0 м",
        "volume": "~16 м³",
        "capacity": "до 1.5 т",
        "emoji": "🚛",
    },
    VehicleType.GAZEL_LONG: {
        "name": "Газель Next (длинная)",
        "length": "5.2 м",
        "width": "2.1 м",
        "height": "2.1 м",
        "volume": "~22 м³",
        "capacity": "до 2.0 т",
        "emoji": "🚚",
    },
    VehicleType.GAZEL_OPEN: {
        "name": "Газель открытый борт",
        "length": "4.0 м",
        "width": "2.0 м",
        "height": "без тента",
        "volume": "открытый",
        "capacity": "до 1.5 т",
        "emoji": "🛻",
    },
}


def calculate_price(
    vehicle: VehicleType = VehicleType.GAZEL_STANDARD,
    service: ServiceType = ServiceType.HOURLY,
    hours: int = 2,
    loaders: int = 0,
    loader_with_stairs: bool = False,
    km_outside: float = 0,
    zone: str = "outside_ttk",  # outside_ttk, ttk, sadovoe, bulvar
    is_weekend: bool = False,
    is_night: bool = False,
    is_urgent: bool = False,
    packing_items: int = 0,
    furniture_items: int = 0,
    moving_type: str = "",       # для ServiceType.MOVING
    intercity_km: float = 0,     # для ServiceType.INTERCITY
    cargo_value: float = 0,      # заявленная стоимость (для страховки)
) -> dict:
    """Рассчитывает стоимость грузоперевозки."""

    breakdown = []
    total = 0

    # --- 1. Базовая стоимость ---
    if service == ServiceType.MOVING and moving_type:
        base = PRICES.moving_prices.get(moving_type, 6000)
        breakdown.append(f"📦 Переезд ({moving_type}): {base:,} ₽")
        total += base

    elif service == ServiceType.INTERCITY:
        base = max(
            intercity_km * PRICES.intercity_per_km,
            PRICES.intercity_min_price
        )
        breakdown.append(f"🛣 Межгород ({intercity_km:.0f} км × {PRICES.intercity_per_km} ₽): {base:,.0f} ₽")
        total += base

    else:
        # Почасовая
        if is_weekend:
            rate_key = "weekend"
        elif is_night:
            rate_key = "weekday_night"
        else:
            rate_key = "weekday_day"

        rate = PRICES.hourly_rates[vehicle][rate_key]
        min_h = PRICES.min_hours[vehicle]
        actual_hours = max(hours, min_h)

        base = rate * actual_hours
        period_label = {"weekday_day": "будний день", "weekday_night": "вечер/ночь", "weekend": "выходной"}
        breakdown.append(
            f"🚛 {VEHICLE_INFO[vehicle]['name']}\n"
            f"   {actual_hours} ч × {rate:,} ₽/ч ({period_label[rate_key]}): {base:,} ₽"
        )
        if actual_hours > hours:
            breakdown.append(f"   ⚠️ Минимальный заказ: {min_h} ч")
        total += base

    # --- 2. Грузчики ---
    if loaders > 0:
        loader_rate = PRICES.loader_stairs_rate if loader_with_stairs else PRICES.loader_hourly_rate
        loader_hours = max(hours, PRICES.loader_min_hours)
        loader_cost = loaders * loader_rate * loader_hours
        stairs_note = " (ручной подъём)" if loader_with_stairs else " (лифт/1 этаж)"
        breakdown.append(
            f"💪 Грузчики: {loaders} чел × {loader_rate:,} ₽/ч × {loader_hours} ч{stairs_note}: {loader_cost:,} ₽"
        )
        total += loader_cost

    # --- 3. Километраж за МКАД ---
    if km_outside > 0:
        km_cost = km_outside * PRICES.km_outside_mkad
        if PRICES.km_outside_mkad_return:
            km_cost *= 2
            breakdown.append(
                f"🗺 За МКАД: {km_outside:.0f} км × {PRICES.km_outside_mkad} ₽ × 2 (туда-обратно): {km_cost:,.0f} ₽"
            )
        else:
            breakdown.append(f"🗺 За МКАД: {km_outside:.0f} км × {PRICES.km_outside_mkad} ₽: {km_cost:,.0f} ₽")
        total += km_cost

    # --- 4. Доплата за зону ---
    zone_cost = 0
    if zone == "ttk":
        zone_cost = PRICES.ttk_surcharge
        breakdown.append(f"🏙 Въезд в ТТК: +{zone_cost:,} ₽")
    elif zone == "sadovoe":
        zone_cost = PRICES.sadovoe_surcharge
        breakdown.append(f"🏙 Въезд в Садовое кольцо: +{zone_cost:,} ₽")
    elif zone == "bulvar":
        zone_cost = PRICES.bulvar_surcharge
        breakdown.append(f"🏙 Въезд в Бульварное кольцо: +{zone_cost:,} ₽")
    total += zone_cost

    # --- 5. Упаковка ---
    if packing_items > 0:
        pack_cost = packing_items * PRICES.packing_per_item
        breakdown.append(f"📋 Упаковка: {packing_items} ед. × {PRICES.packing_per_item} ₽: {pack_cost:,} ₽")
        total += pack_cost

    # --- 6. Сборка/разборка мебели ---
    if furniture_items > 0:
        furn_cost = furniture_items * (PRICES.furniture_disassembly + PRICES.furniture_assembly)
        breakdown.append(
            f"🔧 Разборка + сборка мебели: {furniture_items} ед. × "
            f"{PRICES.furniture_disassembly + PRICES.furniture_assembly:,} ₽: {furn_cost:,} ₽"
        )
        total += furn_cost

    # --- 7. Страховка ---
    if cargo_value > 0:
        insurance = cargo_value * PRICES.cargo_insurance_pct / 100
        breakdown.append(f"🛡 Страхование груза ({PRICES.cargo_insurance_pct}% от {cargo_value:,.0f} ₽): {insurance:,.0f} ₽")
        total += insurance

    # --- 8. Наценка за срочность ---
    if is_urgent:
        urgent_add = total * PRICES.urgent_surcharge_pct / 100
        breakdown.append(f"⚡ Срочная подача (< 1 час): +{PRICES.urgent_surcharge_pct}% = +{urgent_add:,.0f} ₽")
        total += urgent_add

    # --- Итого ---
    total = math.ceil(total / 100) * 100  # Округление до 100 ₽

    return {
        "total": total,
        "breakdown": breakdown,
        "vehicle": VEHICLE_INFO[vehicle],
    }


# ═══════════════════════════════════════════════════════════════════
# TELEGRAM-БОТ: ОБРАБОТЧИКИ
# ═══════════════════════════════════════════════════════════════════

# Состояния ConversationHandler для калькулятора
(CALC_SERVICE, CALC_VEHICLE, CALC_HOURS, CALC_LOADERS,
 CALC_LOCATION, CALC_EXTRAS, CALC_CONFIRM) = range(7)

# Состояния для формы заявки
(ORDER_NAME, ORDER_PHONE, ORDER_FROM, ORDER_TO,
 ORDER_DATE, ORDER_DETAILS, ORDER_CONFIRM) = range(10, 17)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Команда /start"""
    keyboard = [
        [KeyboardButton("📱 Рассчитать стоимость")],
        [KeyboardButton("📋 Оставить заявку"), KeyboardButton("📞 Позвонить")],
        [KeyboardButton("🚛 Наш автопарк"), KeyboardButton("💰 Прайс-лист")],
        [KeyboardButton("❓ Частые вопросы"), KeyboardButton("📍 О компании")],
    ]
    reply_markup = ReplyKeyboardMarkup(keyboard, resize_keyboard=True)

    welcome = (
        f"🚛 *{COMPANY_NAME}* — грузоперевозки на Газели\n"
        f"📍 Москва и Московская область\n\n"
        f"✅ Свои машины и грузчики\n"
        f"✅ Подача от 30 минут\n"
        f"✅ Работаем 24/7 без выходных\n"
        f"✅ Квартирные и офисные переезды\n"
        f"✅ Перевозка стройматериалов и мебели\n\n"
        f"👇 *Выберите действие:*"
    )
    await update.message.reply_text(welcome, reply_markup=reply_markup, parse_mode="Markdown")


async def price_list(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Быстрый прайс-лист"""
    text = (
        f"💰 *Прайс-лист {COMPANY_NAME}*\n\n"
        f"*Газель стандарт (тент/фургон, 3м):*\n"
        f"• Будни (08–20): {PRICES.hourly_rates[VehicleType.GAZEL_STANDARD]['weekday_day']:,} ₽/ч (мин. 2ч)\n"
        f"• Вечер/ночь/выходные: {PRICES.hourly_rates[VehicleType.GAZEL_STANDARD]['weekend']:,} ₽/ч\n\n"
        f"*Газель удлинённая (4м):*\n"
        f"• Будни: {PRICES.hourly_rates[VehicleType.GAZEL_EXTENDED]['weekday_day']:,} ₽/ч (мин. 3ч)\n"
        f"• Вечер/ночь/выходные: {PRICES.hourly_rates[VehicleType.GAZEL_EXTENDED]['weekend']:,} ₽/ч\n\n"
        f"*Газель Next (5м):*\n"
        f"• Будни: {PRICES.hourly_rates[VehicleType.GAZEL_LONG]['weekday_day']:,} ₽/ч (мин. 3ч)\n"
        f"• Вечер/ночь/выходные: {PRICES.hourly_rates[VehicleType.GAZEL_LONG]['weekend']:,} ₽/ч\n\n"
        f"*Грузчики:*\n"
        f"• Лифт/1 этаж: {PRICES.loader_hourly_rate:,} ₽/ч за чел.\n"
        f"• Ручной подъём: {PRICES.loader_stairs_rate:,} ₽/ч за чел.\n\n"
        f"*Дополнительно:*\n"
        f"• За МКАД: {PRICES.km_outside_mkad} ₽/км (туда-обратно)\n"
        f"• Въезд в ТТК: +{PRICES.ttk_surcharge:,} ₽\n"
        f"• Въезд в Садовое: +{PRICES.sadovoe_surcharge:,} ₽\n"
        f"• Упаковка: от {PRICES.packing_per_item} ₽/ед.\n"
        f"• Сборка/разборка мебели: от {PRICES.furniture_disassembly:,} ₽/ед.\n\n"
        f"*Переезды «под ключ»:*\n"
        f"• Студия: от {PRICES.moving_prices['studio']:,} ₽\n"
        f"• 1-комнатная: от {PRICES.moving_prices['1room']:,} ₽\n"
        f"• 2-комнатная: от {PRICES.moving_prices['2room']:,} ₽\n"
        f"• 3-комнатная: от {PRICES.moving_prices['3room']:,} ₽\n"
        f"• Офис: от {PRICES.moving_prices['office_small']:,} ₽\n\n"
        f"📱 Для точного расчёта нажмите «Рассчитать стоимость»"
    )
    await update.message.reply_text(text, parse_mode="Markdown")


async def fleet_info(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Информация об автопарке"""
    text = "🚛 *Наш автопарк:*\n\n"
    for vtype, info in VEHICLE_INFO.items():
        text += (
            f"{info['emoji']} *{info['name']}*\n"
            f"   📏 Кузов: {info['length']} × {info['width']} × {info['height']}\n"
            f"   📦 Объём: {info['volume']}\n"
            f"   ⚖️ Грузоподъёмность: {info['capacity']}\n\n"
        )
    text += (
        "💡 *Подсказка:*\n"
        "• Студия / 1-комн. → Газель стандарт\n"
        "• 2-комн. / мебель → Газель удлинённая\n"
        "• 3+ комн. / офис → Газель Next\n"
        "• Стройматериалы → открытый борт"
    )
    await update.message.reply_text(text, parse_mode="Markdown")


async def faq(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Частые вопросы"""
    text = (
        "❓ *Частые вопросы:*\n\n"
        "*Как быстро подадите машину?*\n"
        "От 30 минут по Москве. Срочная подача — от 15 мин (наценка 30%).\n\n"
        "*Работаете по безналу?*\n"
        "Да, нал/безнал/перевод. Для юрлиц — закрывающие документы.\n\n"
        "*Грузчики ваши или наёмные?*\n"
        "Свои штатные грузчики, работают с нами постоянно.\n\n"
        "*Что входит в стоимость?*\n"
        "Подача машины по Москве, пробег по городу до 30 км. "
        "Грузчики, пробег за МКАД — отдельно.\n\n"
        "*Как оплатить?*\n"
        "Наличные водителю, перевод на карту, безнал для юрлиц.\n\n"
        "*Страхуете ли груз?*\n"
        "Да, по желанию — 0.5% от заявленной стоимости.\n\n"
        "*Работаете в выходные/праздники?*\n"
        "Да, 24/7 без выходных.\n\n"
        f"📞 Остались вопросы? Звоните: {PHONE_NUMBER}"
    )
    await update.message.reply_text(text, parse_mode="Markdown")


async def about(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """О компании"""
    text = (
        f"📍 *О компании {COMPANY_NAME}*\n\n"
        "🏢 Грузоперевозки по Москве и Московской области\n\n"
        "✅ Собственный автопарк Газелей\n"
        "✅ Штатные грузчики с опытом\n"
        "✅ Работаем 24/7 без выходных\n"
        "✅ Бережное отношение к вещам\n"
        "✅ Пунктуальная подача\n"
        "✅ Нал / безнал / перевод\n\n"
        "*Наши услуги:*\n"
        "• Квартирные переезды\n"
        "• Офисные переезды\n"
        "• Дачные переезды\n"
        "• Перевозка мебели и техники\n"
        "• Доставка стройматериалов\n"
        "• Перевозка грузов по МО\n"
        "• Грузчики на час\n"
        "• Вывоз мусора / старой мебели\n\n"
        f"📞 {PHONE_NUMBER}\n"
        f"📍 Москва и МО"
    )
    await update.message.reply_text(text, parse_mode="Markdown")


# ═══════════════════════════════════════════════════════════════════
# КАЛЬКУЛЯТОР — ПОШАГОВЫЙ ДИАЛОГ
# ═══════════════════════════════════════════════════════════════════

async def calc_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Начало калькулятора — выбор услуги"""
    keyboard = [
        [InlineKeyboardButton("🚛 Перевозка (почасовая)", callback_data="svc_hourly")],
        [InlineKeyboardButton("📦 Квартирный переезд", callback_data="svc_moving_flat")],
        [InlineKeyboardButton("🏢 Офисный переезд", callback_data="svc_moving_office")],
        [InlineKeyboardButton("🏡 Дачный переезд", callback_data="svc_moving_dacha")],
        [InlineKeyboardButton("🧱 Доставка стройматериалов", callback_data="svc_delivery")],
        [InlineKeyboardButton("🛣 Межгород", callback_data="svc_intercity")],
    ]
    await update.message.reply_text(
        "📱 *Калькулятор стоимости*\n\nВыберите тип услуги:",
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode="Markdown"
    )
    return CALC_SERVICE


async def calc_service_chosen(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка выбора услуги"""
    query = update.callback_query
    await query.answer()
    choice = query.data

    context.user_data["calc"] = {}

    if choice == "svc_hourly":
        context.user_data["calc"]["service"] = ServiceType.HOURLY
        # Выбор машины
        keyboard = []
        for vtype, info in VEHICLE_INFO.items():
            keyboard.append([InlineKeyboardButton(
                f"{info['emoji']} {info['name']} ({info['volume']}, {info['capacity']})",
                callback_data=f"veh_{vtype.value}"
            )])
        await query.edit_message_text(
            "🚛 *Выберите тип машины:*",
            reply_markup=InlineKeyboardMarkup(keyboard),
            parse_mode="Markdown"
        )
        return CALC_VEHICLE

    elif choice.startswith("svc_moving"):
        context.user_data["calc"]["service"] = ServiceType.MOVING
        if "flat" in choice:
            keyboard = [
                [InlineKeyboardButton("Студия", callback_data="mv_studio")],
                [InlineKeyboardButton("1-комнатная", callback_data="mv_1room")],
                [InlineKeyboardButton("2-комнатная", callback_data="mv_2room")],
                [InlineKeyboardButton("3-комнатная", callback_data="mv_3room")],
                [InlineKeyboardButton("4+ комнатная", callback_data="mv_4room")],
            ]
            await query.edit_message_text(
                "🏠 *Какая квартира?*",
                reply_markup=InlineKeyboardMarkup(keyboard),
                parse_mode="Markdown"
            )
        elif "office" in choice:
            keyboard = [
                [InlineKeyboardButton("До 30 м²", callback_data="mv_office_small")],
                [InlineKeyboardButton("30–80 м²", callback_data="mv_office_medium")],
                [InlineKeyboardButton("80+ м²", callback_data="mv_office_large")],
            ]
            await query.edit_message_text(
                "🏢 *Площадь офиса?*",
                reply_markup=InlineKeyboardMarkup(keyboard),
                parse_mode="Markdown"
            )
        elif "dacha" in choice:
            context.user_data["calc"]["moving_type"] = "dacha"
            return await calc_ask_loaders(query, context)
        return CALC_HOURS  # reuse this state for moving subtype

    elif choice == "svc_delivery":
        context.user_data["calc"]["service"] = ServiceType.HOURLY
        context.user_data["calc"]["vehicle"] = VehicleType.GAZEL_OPEN
        await query.edit_message_text(
            "⏰ *Сколько часов нужна машина?*\n\n"
            "Введите число (например: 3)",
            parse_mode="Markdown"
        )
        return CALC_HOURS

    elif choice == "svc_intercity":
        context.user_data["calc"]["service"] = ServiceType.INTERCITY
        await query.edit_message_text(
            "🛣 *Межгород: расстояние в км?*\n\n"
            "Введите количество километров в одну сторону (например: 200)",
            parse_mode="Markdown"
        )
        return CALC_HOURS

    return CALC_SERVICE


async def calc_vehicle_chosen(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка выбора машины"""
    query = update.callback_query
    await query.answer()

    veh_value = query.data.replace("veh_", "")
    context.user_data["calc"]["vehicle"] = VehicleType(veh_value)

    min_h = PRICES.min_hours[VehicleType(veh_value)]
    await query.edit_message_text(
        f"⏰ *Сколько часов нужна машина?*\n\n"
        f"Минимальный заказ: {min_h} ч\n"
        f"Введите число (например: 4)",
        parse_mode="Markdown"
    )
    return CALC_HOURS


async def calc_hours_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка ввода часов / подтипа переезда"""
    text = update.message.text.strip()

    calc = context.user_data.get("calc", {})
    service = calc.get("service")

    if service == ServiceType.INTERCITY:
        try:
            km = float(text)
            calc["intercity_km"] = km
            return await calc_ask_loaders_msg(update, context)
        except ValueError:
            await update.message.reply_text("⚠️ Введите число (км), например: 200")
            return CALC_HOURS

    try:
        hours = int(text)
        if hours < 1:
            raise ValueError
        calc["hours"] = hours
    except ValueError:
        await update.message.reply_text("⚠️ Введите число от 1, например: 3")
        return CALC_HOURS

    return await calc_ask_loaders_msg(update, context)


async def calc_moving_subtype(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка выбора подтипа переезда"""
    query = update.callback_query
    await query.answer()

    mv_type = query.data.replace("mv_", "")
    context.user_data["calc"]["moving_type"] = mv_type
    return await calc_ask_loaders(query, context)


async def calc_ask_loaders(query, context):
    """Спрашиваем про грузчиков (callback version)"""
    keyboard = [
        [InlineKeyboardButton("Без грузчиков", callback_data="load_0")],
        [InlineKeyboardButton("1 грузчик", callback_data="load_1")],
        [InlineKeyboardButton("2 грузчика", callback_data="load_2")],
        [InlineKeyboardButton("3 грузчика", callback_data="load_3")],
        [InlineKeyboardButton("4 грузчика", callback_data="load_4")],
    ]
    await query.edit_message_text(
        "💪 *Нужны грузчики?*",
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode="Markdown"
    )
    return CALC_LOADERS


async def calc_ask_loaders_msg(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Спрашиваем про грузчиков (message version)"""
    keyboard = [
        [InlineKeyboardButton("Без грузчиков", callback_data="load_0")],
        [InlineKeyboardButton("1 грузчик", callback_data="load_1")],
        [InlineKeyboardButton("2 грузчика", callback_data="load_2")],
        [InlineKeyboardButton("3 грузчика", callback_data="load_3")],
        [InlineKeyboardButton("4 грузчика", callback_data="load_4")],
    ]
    await update.message.reply_text(
        "💪 *Нужны грузчики?*",
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode="Markdown"
    )
    return CALC_LOADERS


async def calc_loaders_chosen(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка выбора грузчиков"""
    query = update.callback_query
    await query.answer()

    loaders = int(query.data.replace("load_", ""))
    context.user_data["calc"]["loaders"] = loaders

    if loaders > 0:
        keyboard = [
            [InlineKeyboardButton("🛗 Лифт / 1 этаж", callback_data="stairs_no")],
            [InlineKeyboardButton("🪜 Ручной подъём (без лифта)", callback_data="stairs_yes")],
        ]
        await query.edit_message_text(
            "🏢 *Есть лифт?*",
            reply_markup=InlineKeyboardMarkup(keyboard),
            parse_mode="Markdown"
        )
        return CALC_LOCATION  # reuse
    else:
        context.user_data["calc"]["loader_stairs"] = False
        return await calc_ask_location(query, context)


async def calc_stairs_chosen(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка — есть ли лифт"""
    query = update.callback_query
    await query.answer()

    context.user_data["calc"]["loader_stairs"] = query.data == "stairs_yes"
    return await calc_ask_location(query, context)


async def calc_ask_location(query, context):
    """Спрашиваем про локацию"""
    keyboard = [
        [InlineKeyboardButton("📍 Москва (за ТТК)", callback_data="loc_outside_ttk")],
        [InlineKeyboardButton("🏙 Внутри ТТК", callback_data="loc_ttk")],
        [InlineKeyboardButton("🏙 Внутри Садового", callback_data="loc_sadovoe")],
        [InlineKeyboardButton("🗺 За МКАД", callback_data="loc_outside_mkad")],
    ]
    await query.edit_message_text(
        "📍 *Где погрузка/разгрузка?*",
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode="Markdown"
    )
    return CALC_EXTRAS


async def calc_location_chosen(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка выбора локации"""
    query = update.callback_query
    await query.answer()

    loc = query.data.replace("loc_", "")
    calc = context.user_data["calc"]

    if loc == "outside_mkad":
        calc["zone"] = "outside_ttk"
        await query.edit_message_text(
            "🗺 *Сколько км за МКАД?*\n\nВведите число (например: 15)",
            parse_mode="Markdown"
        )
        return CALC_EXTRAS  # ждём ввода км
    else:
        calc["zone"] = loc
        calc["km_outside"] = 0
        return await calc_show_result(query, context)


async def calc_km_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Ввод км за МКАД"""
    try:
        km = float(update.message.text.strip())
        context.user_data["calc"]["km_outside"] = km
    except ValueError:
        await update.message.reply_text("⚠️ Введите число, например: 15")
        return CALC_EXTRAS

    return await calc_show_result_msg(update, context)


async def calc_show_result(query, context):
    """Показываем результат (callback version)"""
    calc = context.user_data["calc"]

    now = datetime.now()
    is_weekend = now.weekday() >= 5

    result = calculate_price(
        vehicle=calc.get("vehicle", VehicleType.GAZEL_STANDARD),
        service=calc.get("service", ServiceType.HOURLY),
        hours=calc.get("hours", 2),
        loaders=calc.get("loaders", 0),
        loader_with_stairs=calc.get("loader_stairs", False),
        km_outside=calc.get("km_outside", 0),
        zone=calc.get("zone", "outside_ttk"),
        is_weekend=is_weekend,
        moving_type=calc.get("moving_type", ""),
        intercity_km=calc.get("intercity_km", 0),
    )

    text = "📊 *Расчёт стоимости:*\n\n"
    for line in result["breakdown"]:
        text += f"{line}\n"
    text += f"\n{'─' * 30}\n"
    text += f"💰 *ИТОГО: {result['total']:,} ₽*\n\n"
    text += (
        "⚠️ Цена ориентировочная. Точная стоимость зависит от объёма груза, "
        "этажности, удалённости и других факторов.\n\n"
        f"📞 Для заказа: {PHONE_NUMBER}\n"
        "или нажмите «Оставить заявку» в меню"
    )

    keyboard = [
        [InlineKeyboardButton("📋 Оставить заявку", callback_data="order_start")],
        [InlineKeyboardButton("🔄 Пересчитать", callback_data="calc_restart")],
    ]

    await query.edit_message_text(
        text,
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode="Markdown"
    )
    return ConversationHandler.END


async def calc_show_result_msg(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Показываем результат (message version)"""
    calc = context.user_data["calc"]

    now = datetime.now()
    is_weekend = now.weekday() >= 5

    result = calculate_price(
        vehicle=calc.get("vehicle", VehicleType.GAZEL_STANDARD),
        service=calc.get("service", ServiceType.HOURLY),
        hours=calc.get("hours", 2),
        loaders=calc.get("loaders", 0),
        loader_with_stairs=calc.get("loader_stairs", False),
        km_outside=calc.get("km_outside", 0),
        zone=calc.get("zone", "outside_ttk"),
        is_weekend=is_weekend,
        moving_type=calc.get("moving_type", ""),
        intercity_km=calc.get("intercity_km", 0),
    )

    text = "📊 *Расчёт стоимости:*\n\n"
    for line in result["breakdown"]:
        text += f"{line}\n"
    text += f"\n{'─' * 30}\n"
    text += f"💰 *ИТОГО: {result['total']:,} ₽*\n\n"
    text += (
        "⚠️ Цена ориентировочная. Точная стоимость зависит от объёма груза, "
        "этажности, удалённости и других факторов.\n\n"
        f"📞 Для заказа: {PHONE_NUMBER}\n"
        "или нажмите «Оставить заявку» в меню"
    )

    keyboard = [
        [InlineKeyboardButton("📋 Оставить заявку", callback_data="order_start")],
        [InlineKeyboardButton("🔄 Пересчитать", callback_data="calc_restart")],
    ]

    await update.message.reply_text(
        text,
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode="Markdown"
    )
    return ConversationHandler.END


# ═══════════════════════════════════════════════════════════════════
# ФОРМА ЗАЯВКИ
# ═══════════════════════════════════════════════════════════════════

async def order_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Начало заявки"""
    if update.callback_query:
        query = update.callback_query
        await query.answer()
        await query.edit_message_text(
            "📋 *Оформление заявки*\n\nКак вас зовут?",
            parse_mode="Markdown"
        )
    else:
        await update.message.reply_text(
            "📋 *Оформление заявки*\n\nКак вас зовут?",
            parse_mode="Markdown"
        )
    context.user_data["order"] = {}
    return ORDER_NAME


async def order_name(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["order"]["name"] = update.message.text.strip()

    keyboard = [[KeyboardButton("📱 Отправить номер", request_contact=True)]]
    await update.message.reply_text(
        "📞 Ваш номер телефона?\n\n"
        "Нажмите кнопку ниже или введите вручную:",
        reply_markup=ReplyKeyboardMarkup(keyboard, resize_keyboard=True, one_time_keyboard=True)
    )
    return ORDER_PHONE


async def order_phone(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message.contact:
        phone = update.message.contact.phone_number
    else:
        phone = update.message.text.strip()
    context.user_data["order"]["phone"] = phone

    await update.message.reply_text(
        "📍 Откуда забираем? (адрес загрузки)",
        reply_markup=ReplyKeyboardMarkup([[KeyboardButton("📍 Отправить геолокацию", request_location=True)]],
                                         resize_keyboard=True, one_time_keyboard=True)
    )
    return ORDER_FROM


async def order_from(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message.location:
        context.user_data["order"]["from"] = f"📍 {update.message.location.latitude}, {update.message.location.longitude}"
    else:
        context.user_data["order"]["from"] = update.message.text.strip()

    await update.message.reply_text("📍 Куда везём? (адрес разгрузки)")
    return ORDER_TO


async def order_to(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["order"]["to"] = update.message.text.strip()

    await update.message.reply_text(
        "📅 Когда нужна машина?\n\n"
        "Например: завтра в 10:00, 15 июня в 14:00, сегодня через 2 часа"
    )
    return ORDER_DATE


async def order_date(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["order"]["date"] = update.message.text.strip()

    await update.message.reply_text(
        "📝 Что перевозим? Опишите груз:\n\n"
        "Например: переезд 1-комн. квартиры, нужны 2 грузчика, "
        "есть шкаф и диван, 3 этаж без лифта"
    )
    return ORDER_DETAILS


async def order_details(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["order"]["details"] = update.message.text.strip()
    order = context.user_data["order"]

    summary = (
        f"📋 *Проверьте заявку:*\n\n"
        f"👤 Имя: {order['name']}\n"
        f"📞 Телефон: {order['phone']}\n"
        f"📍 Откуда: {order['from']}\n"
        f"📍 Куда: {order['to']}\n"
        f"📅 Когда: {order['date']}\n"
        f"📝 Груз: {order['details']}\n\n"
        f"Всё верно?"
    )

    keyboard = [
        [InlineKeyboardButton("✅ Отправить заявку", callback_data="order_confirm")],
        [InlineKeyboardButton("❌ Отменить", callback_data="order_cancel")],
    ]

    await update.message.reply_text(
        summary,
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode="Markdown"
    )
    return ORDER_CONFIRM


async def order_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if query.data == "order_cancel":
        await query.edit_message_text("❌ Заявка отменена. Напишите /start для нового расчёта.")
        return ConversationHandler.END

    order = context.user_data["order"]

    # Отправляем уведомление администратору
    if ADMIN_CHAT_ID:
        admin_text = (
            f"🔔 *НОВАЯ ЗАЯВКА!*\n\n"
            f"👤 {order['name']}\n"
            f"📞 {order['phone']}\n"
            f"📍 {order['from']} → {order['to']}\n"
            f"📅 {order['date']}\n"
            f"📝 {order['details']}\n\n"
            f"⏰ {datetime.now().strftime('%d.%m.%Y %H:%M')}"
        )
        try:
            await context.bot.send_message(
                chat_id=int(ADMIN_CHAT_ID),
                text=admin_text,
                parse_mode="Markdown"
            )
        except Exception as e:
            logger.error(f"Ошибка отправки админу: {e}")

    await query.edit_message_text(
        "✅ *Заявка принята!*\n\n"
        f"Мы свяжемся с вами в ближайшие 5-10 минут.\n"
        f"📞 Или позвоните сами: {PHONE_NUMBER}\n\n"
        "Спасибо за выбор нашей компании! 🚛",
        parse_mode="Markdown"
    )
    return ConversationHandler.END


# ═══════════════════════════════════════════════════════════════════
# АВИТО API — ПОЛУЧЕНИЕ СООБЩЕНИЙ
# ═══════════════════════════════════════════════════════════════════

class AvitoAPI:
    """Интеграция с Avito Messenger API"""

    BASE_URL = "https://api.avito.ru"
    TOKEN_URL = "https://api.avito.ru/token"

    def __init__(self, client_id: str, client_secret: str):
        self.client_id = client_id
        self.client_secret = client_secret
        self.access_token = None
        self.token_expires = 0

    async def get_token(self):
        """Получение OAuth2 токена"""
        if self.access_token and datetime.now().timestamp() < self.token_expires:
            return self.access_token

        async with aiohttp.ClientSession() as session:
            data = {
                "grant_type": "client_credentials",
                "client_id": self.client_id,
                "client_secret": self.client_secret,
            }
            async with session.post(self.TOKEN_URL, data=data) as resp:
                result = await resp.json()
                self.access_token = result["access_token"]
                self.token_expires = datetime.now().timestamp() + result.get("expires_in", 3600) - 60
                return self.access_token

    async def get_chats(self, user_id: str):
        """Получить список чатов"""
        token = await self.get_token()
        headers = {"Authorization": f"Bearer {token}"}

        async with aiohttp.ClientSession() as session:
            url = f"{self.BASE_URL}/messenger/v3/accounts/{user_id}/chats"
            async with session.get(url, headers=headers) as resp:
                return await resp.json()

    async def get_messages(self, user_id: str, chat_id: str):
        """Получить сообщения из чата"""
        token = await self.get_token()
        headers = {"Authorization": f"Bearer {token}"}

        async with aiohttp.ClientSession() as session:
            url = f"{self.BASE_URL}/messenger/v3/accounts/{user_id}/chats/{chat_id}/messages/"
            async with session.get(url, headers=headers) as resp:
                return await resp.json()

    async def send_message(self, user_id: str, chat_id: str, text: str):
        """Отправить сообщение в чат Авито"""
        token = await self.get_token()
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }

        async with aiohttp.ClientSession() as session:
            url = f"{self.BASE_URL}/messenger/v1/accounts/{user_id}/chats/{chat_id}/messages"
            payload = {"message": {"text": text}, "type": "text"}
            async with session.post(url, headers=headers, json=payload) as resp:
                return await resp.json()

    async def read_chat(self, user_id: str, chat_id: str):
        """Пометить чат как прочитанный"""
        token = await self.get_token()
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }

        async with aiohttp.ClientSession() as session:
            url = f"{self.BASE_URL}/messenger/v1/accounts/{user_id}/chats/{chat_id}/read"
            async with session.post(url, headers=headers) as resp:
                return await resp.json()


# Автоответы для Авито
AVITO_AUTO_REPLIES = {
    "цена": (
        "Здравствуйте! Спасибо за обращение 🚛\n\n"
        "Стоимость зависит от нескольких факторов:\n"
        "• Тип перевозки (переезд, доставка, почасовая)\n"
        "• Нужны ли грузчики\n"
        "• Адреса загрузки и разгрузки\n"
        "• Объём и характер груза\n\n"
        "Подскажите:\n"
        "1️⃣ Что нужно перевезти?\n"
        "2️⃣ Откуда и куда?\n"
        "3️⃣ Когда нужна машина?\n\n"
        "Рассчитаю точную стоимость за 2 минуты!"
    ),
    "переезд": (
        "Здравствуйте! Делаем переезды «под ключ» 📦\n\n"
        "✅ Свои грузчики (аккуратные, опытные)\n"
        "✅ Упаковка мебели и вещей\n"
        "✅ Разборка и сборка мебели\n"
        "✅ Подача машины от 30 минут\n\n"
        "Ориентировочные цены:\n"
        "• Студия/1-комн: от 4,500 ₽\n"
        "• 2-комн: от 9,000 ₽\n"
        "• 3-комн: от 13,000 ₽\n\n"
        "Подскажите адреса (откуда → куда) и этажность — "
        "назову точную цену!"
    ),
    "грузчик": (
        "Здравствуйте! Да, у нас свои штатные грузчики 💪\n\n"
        "• 1 грузчик: от 600 ₽/час\n"
        "• 2 грузчика: от 1,200 ₽/час\n"
        "• Ручной подъём без лифта: от 700 ₽/час за чел.\n\n"
        "Минимальный заказ: 2 часа\n\n"
        "Что нужно перевезти? Подберём оптимальный вариант!"
    ),
    "default": (
        "Здравствуйте! Спасибо за обращение 🚛\n\n"
        "Мы занимаемся грузоперевозками на Газели по Москве и МО:\n"
        "• Квартирные и офисные переезды\n"
        "• Перевозка мебели и техники\n"
        "• Доставка стройматериалов\n"
        "• Свои грузчики\n\n"
        "Подскажите, что нужно перевезти? "
        "Рассчитаю стоимость за пару минут!"
    ),
}


def get_avito_auto_reply(message_text: str) -> str:
    """Подбор автоответа по ключевым словам"""
    text_lower = message_text.lower()

    keywords_map = {
        "цена": ["цен", "стоим", "скольк", "почём", "прайс", "тариф", "расценк"],
        "переезд": ["переезд", "переех", "квартир", "офис", "комнат"],
        "грузчик": ["грузчик", "грузчиков", "погрузк", "разгрузк", "подъём"],
    }

    for key, keywords in keywords_map.items():
        if any(kw in text_lower for kw in keywords):
            return AVITO_AUTO_REPLIES[key]

    return AVITO_AUTO_REPLIES["default"]


# ═══════════════════════════════════════════════════════════════════
# ФОНОВАЯ ПРОВЕРКА АВИТО СООБЩЕНИЙ
# ═══════════════════════════════════════════════════════════════════

async def check_avito_messages(context: ContextTypes.DEFAULT_TYPE):
    """
    Периодическая проверка новых сообщений в Авито.
    Пересылает в Telegram-группу админа.
    Для работы нужен AVITO_CLIENT_ID, AVITO_CLIENT_SECRET и AVITO_USER_ID.
    """
    if not AVITO_CLIENT_ID or not AVITO_CLIENT_SECRET:
        return

    avito = AvitoAPI(AVITO_CLIENT_ID, AVITO_CLIENT_SECRET)
    avito_user_id = os.getenv("AVITO_USER_ID", "")

    if not avito_user_id:
        return

    try:
        chats_data = await avito.get_chats(avito_user_id)
        chats = chats_data.get("chats", [])

        for chat in chats[:10]:  # Последние 10 чатов
            chat_id = chat.get("id")
            unread = chat.get("unread_count", 0)

            if unread > 0:
                messages = await avito.get_messages(avito_user_id, chat_id)
                msgs = messages.get("messages", [])

                for msg in msgs[:unread]:
                    if msg.get("direction") == "in":
                        text = msg.get("content", {}).get("text", "")
                        author = msg.get("author", {}).get("name", "Клиент")

                        # Пересылаем в Telegram админу
                        if ADMIN_CHAT_ID:
                            notify = (
                                f"📩 *Новое сообщение с Авито*\n\n"
                                f"👤 {author}\n"
                                f"💬 {text}\n\n"
                                f"Чат: {chat_id}"
                            )
                            await context.bot.send_message(
                                chat_id=int(ADMIN_CHAT_ID),
                                text=notify,
                                parse_mode="Markdown"
                            )

                        # Автоответ
                        reply = get_avito_auto_reply(text)
                        await avito.send_message(avito_user_id, chat_id, reply)

                # Помечаем как прочитанное
                await avito.read_chat(avito_user_id, chat_id)

    except Exception as e:
        logger.error(f"Ошибка проверки Авито: {e}")


# ═══════════════════════════════════════════════════════════════════
# ОБРАБОТКА ТЕКСТОВЫХ СООБЩЕНИЙ ОТ КНОПОК МЕНЮ
# ═══════════════════════════════════════════════════════════════════

async def menu_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка нажатий кнопок главного меню"""
    text = update.message.text

    if "Рассчитать" in text:
        return await calc_start(update, context)
    elif "заявку" in text.lower():
        return await order_start(update, context)
    elif "Позвонить" in text:
        await update.message.reply_text(
            f"📞 Наш телефон: {PHONE_NUMBER}\n\n"
            "Звоните — мы работаем 24/7!",
            parse_mode="Markdown"
        )
    elif "автопарк" in text.lower():
        await fleet_info(update, context)
    elif "Прайс" in text:
        await price_list(update, context)
    elif "вопрос" in text.lower():
        await faq(update, context)
    elif "компании" in text.lower():
        await about(update, context)
    else:
        # Свободное сообщение — пересылаем админу как лид
        if ADMIN_CHAT_ID:
            try:
                user = update.message.from_user
                await context.bot.send_message(
                    chat_id=int(ADMIN_CHAT_ID),
                    text=(
                        f"💬 *Сообщение от клиента в боте:*\n\n"
                        f"👤 {user.first_name} {user.last_name or ''} (@{user.username or 'нет'})\n"
                        f"💬 {update.message.text}\n\n"
                        f"ID: {user.id}"
                    ),
                    parse_mode="Markdown"
                )
            except Exception:
                pass

        await update.message.reply_text(
            "Спасибо за сообщение! Менеджер свяжется с вами в ближайшее время.\n\n"
            f"Или позвоните: {PHONE_NUMBER}\n\n"
            "Для расчёта стоимости нажмите «📱 Рассчитать стоимость»"
        )


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Отмена диалога"""
    await update.message.reply_text(
        "Отменено. Напишите /start для начала.",
        reply_markup=ReplyKeyboardMarkup(
            [["📱 Рассчитать стоимость"], ["📋 Оставить заявку", "📞 Позвонить"]],
            resize_keyboard=True
        )
    )
    return ConversationHandler.END


# ═══════════════════════════════════════════════════════════════════
# MAIN — ЗАПУСК БОТА
# ═══════════════════════════════════════════════════════════════════

def main():
    """Запуск бота"""
    app = Application.builder().token(BOT_TOKEN).build()

    # ConversationHandler для калькулятора
    calc_conv = ConversationHandler(
        entry_points=[
            MessageHandler(filters.Regex("Рассчитать"), calc_start),
            CallbackQueryHandler(lambda u, c: calc_start(u, c), pattern="^calc_restart$"),
        ],
        states={
            CALC_SERVICE: [
                CallbackQueryHandler(calc_service_chosen, pattern="^svc_"),
            ],
            CALC_VEHICLE: [
                CallbackQueryHandler(calc_vehicle_chosen, pattern="^veh_"),
            ],
            CALC_HOURS: [
                CallbackQueryHandler(calc_moving_subtype, pattern="^mv_"),
                MessageHandler(filters.TEXT & ~filters.COMMAND, calc_hours_input),
            ],
            CALC_LOADERS: [
                CallbackQueryHandler(calc_loaders_chosen, pattern="^load_"),
            ],
            CALC_LOCATION: [
                CallbackQueryHandler(calc_stairs_chosen, pattern="^stairs_"),
                CallbackQueryHandler(calc_ask_location, pattern="^loc_"),
            ],
            CALC_EXTRAS: [
                CallbackQueryHandler(calc_location_chosen, pattern="^loc_"),
                MessageHandler(filters.TEXT & ~filters.COMMAND, calc_km_input),
            ],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
        allow_reentry=True,
    )

    # ConversationHandler для заявки
    order_conv = ConversationHandler(
        entry_points=[
            MessageHandler(filters.Regex("заявку"), order_start),
            CallbackQueryHandler(order_start, pattern="^order_start$"),
        ],
        states={
            ORDER_NAME: [MessageHandler(filters.TEXT & ~filters.COMMAND, order_name)],
            ORDER_PHONE: [
                MessageHandler(filters.CONTACT, order_phone),
                MessageHandler(filters.TEXT & ~filters.COMMAND, order_phone),
            ],
            ORDER_FROM: [
                MessageHandler(filters.LOCATION, order_from),
                MessageHandler(filters.TEXT & ~filters.COMMAND, order_from),
            ],
            ORDER_TO: [MessageHandler(filters.TEXT & ~filters.COMMAND, order_to)],
            ORDER_DATE: [MessageHandler(filters.TEXT & ~filters.COMMAND, order_date)],
            ORDER_DETAILS: [MessageHandler(filters.TEXT & ~filters.COMMAND, order_details)],
            ORDER_CONFIRM: [CallbackQueryHandler(order_confirm, pattern="^order_")],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
        allow_reentry=True,
    )

    # Команды
    app.add_handler(CommandHandler("start", start))

    # Калькулятор и заявка (порядок важен!)
    app.add_handler(calc_conv)
    app.add_handler(order_conv)

    # Кнопки меню
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, menu_handler))

    # Периодическая проверка Авито (каждые 60 секунд)
    if AVITO_CLIENT_ID and AVITO_CLIENT_SECRET:
        app.job_queue.run_repeating(check_avito_messages, interval=60, first=10)
        logger.info("✅ Авито интеграция активна — проверка каждые 60 сек")

    logger.info(f"🚛 Бот {COMPANY_NAME} запущен!")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()

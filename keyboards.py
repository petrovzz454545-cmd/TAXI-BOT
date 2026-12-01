"""Клавиатуры VK."""
from vk_api.keyboard import VkKeyboard, VkKeyboardColor

# Подписи кнопок меню
BTN_ORDER = "🚕 Заказать такси"
BTN_MY_ORDER = "📋 Мой заказ"
BTN_HELP = "ℹ️ Помощь"
BTN_CANCEL = "❌ Отмена"

BTN_DRV_ORDERS = "📥 Заказы на аукционе"
BTN_DRV_CURRENT = "🚘 Текущая поездка"
BTN_DRV_ONLINE = "🟢 Выйти на линию"
BTN_DRV_OFFLINE = "🔴 Уйти с линии"
BTN_DRV_PROFILE = "👤 Мой профиль"

BTN_ADM_DRIVERS = "👥 Водители"
BTN_ADM_ADD = "➕ Добавить водителя"
BTN_ADM_DEL = "➖ Удалить водителя"
BTN_ADM_STATS = "📊 Статистика"

ALL_BUTTONS = {
    BTN_ORDER, BTN_MY_ORDER, BTN_HELP, BTN_CANCEL,
    BTN_DRV_ORDERS, BTN_DRV_CURRENT, BTN_DRV_ONLINE, BTN_DRV_OFFLINE, BTN_DRV_PROFILE,
    BTN_ADM_DRIVERS, BTN_ADM_ADD, BTN_ADM_DEL, BTN_ADM_STATS,
}

GREEN = VkKeyboardColor.POSITIVE
RED = VkKeyboardColor.NEGATIVE
BLUE = VkKeyboardColor.PRIMARY
GRAY = VkKeyboardColor.SECONDARY


def client_menu():
    kb = VkKeyboard(one_time=False)
    kb.add_button(BTN_ORDER, GREEN)
    kb.add_line()
    kb.add_button(BTN_MY_ORDER, BLUE)
    kb.add_button(BTN_HELP, GRAY)
    return kb.get_keyboard()


def driver_menu(online):
    kb = VkKeyboard(one_time=False)
    kb.add_button(BTN_DRV_ORDERS, BLUE)
    kb.add_button(BTN_DRV_CURRENT, BLUE)
    kb.add_line()
    if online:
        kb.add_button(BTN_DRV_OFFLINE, RED)
    else:
        kb.add_button(BTN_DRV_ONLINE, GREEN)
    kb.add_line()
    kb.add_button(BTN_DRV_PROFILE, GRAY)
    kb.add_button(BTN_HELP, GRAY)
    return kb.get_keyboard()


def admin_menu():
    kb = VkKeyboard(one_time=False)
    kb.add_button(BTN_ORDER, GREEN)
    kb.add_button(BTN_MY_ORDER, BLUE)
    kb.add_line()
    kb.add_button(BTN_ADM_DRIVERS, BLUE)
    kb.add_button(BTN_ADM_STATS, BLUE)
    kb.add_line()
    kb.add_button(BTN_ADM_ADD, GREEN)
    kb.add_button(BTN_ADM_DEL, RED)
    return kb.get_keyboard()


def cancel_kb():
    kb = VkKeyboard(one_time=False)
    kb.add_button(BTN_CANCEL, RED)
    return kb.get_keyboard()


def _inline():
    return VkKeyboard(inline=True)


def driver_order_kb(order):
    kb = _inline()
    kb.add_callback_button(
        "✅ Согласен за {} ₽".format(order["price"]), GREEN, {"a": "accept", "o": order["id"]}
    )
    kb.add_line()
    kb.add_callback_button("💰 Своя цена", BLUE, {"a": "counter", "o": order["id"]})
    kb.add_callback_button("Пропустить", GRAY, {"a": "skip", "o": order["id"]})
    return kb.get_keyboard()


def eta_kb(order_id, price):
    kb = _inline()
    minutes = [3, 5, 7, 10, 15, 20]
    for i, m in enumerate(minutes):
        if i == 3:
            kb.add_line()
        kb.add_callback_button(
            "{} мин".format(m), BLUE, {"a": "eta", "o": order_id, "p": price, "m": m}
        )
    return kb.get_keyboard()


def pick_offer_kb(order_id, driver_id):
    kb = _inline()
    kb.add_callback_button("✅ Выбрать", GREEN, {"a": "pick", "o": order_id, "d": driver_id})
    return kb.get_keyboard()


def client_cancel_kb(order_id):
    kb = _inline()
    kb.add_callback_button("❌ Отменить заказ", RED, {"a": "cancel", "o": order_id})
    return kb.get_keyboard()


def ride_kb(order):
    """Кнопки водителя в зависимости от статуса поездки."""
    kb = _inline()
    oid = order["id"]
    if order["status"] == "assigned":
        kb.add_callback_button("📍 Я на месте", GREEN, {"a": "arrived", "o": oid})
        kb.add_line()
        kb.add_callback_button("✖ Отказаться", RED, {"a": "drvcancel", "o": oid})
    elif order["status"] == "arrived":
        kb.add_callback_button("▶️ Начать поездку", GREEN, {"a": "start", "o": oid})
        kb.add_line()
        kb.add_callback_button("✖ Отказаться", RED, {"a": "drvcancel", "o": oid})
    elif order["status"] == "in_progress":
        kb.add_callback_button("🏁 Завершить поездку", GREEN, {"a": "finish", "o": oid})
    else:
        return None
    return kb.get_keyboard()


def rate_kb(order_id):
    kb = _inline()
    for s in range(1, 6):
        kb.add_callback_button("{}⭐".format(s), BLUE, {"a": "rate", "o": order_id, "s": s})
    return kb.get_keyboard()

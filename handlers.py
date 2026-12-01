"""Вся логика бота: клиент, водитель, администратор, аукцион."""
import json
import logging
import re
import threading
import time

import vk_api
from vk_api.bot_longpoll import VkBotEventType
from vk_api.utils import get_random_id

import db
import keyboards as kb
from config import ADMIN_IDS, AUCTION_MINUTES, MAX_PRICE, MIN_PRICE

log = logging.getLogger("taxi.handlers")

RESET_WORDS = {"начать", "/start", "start", "меню", "/menu", "отмена", "❌ отмена"}

STATUS_RU = {
    "auction": "идёт аукцион",
    "assigned": "водитель выбран, едет к вам",
    "arrived": "водитель на месте",
    "in_progress": "в пути",
    "done": "завершён",
    "cancelled": "отменён",
    "expired": "аукцион закончился без выбора",
}


def rating_str(d):
    if d.get("rating_count"):
        return "⭐ {:.1f} ({} оц.)".format(d["rating_sum"] / float(d["rating_count"]), d["rating_count"])
    return "⭐ пока нет оценок"


def car_str(d):
    parts = [d.get("car_model"), d.get("car_color"), d.get("plate")]
    return ", ".join(p for p in parts if p)


def link(uid):
    return "https://vk.com/id{}".format(uid)


def parse_price(text):
    m = re.fullmatch(r"\s*(\d{1,7})\s*(₽|р|р\.|руб|руб\.|рублей|rub)?\s*", (text or "").lower())
    if not m:
        return None
    return int(m.group(1))


class Bot:
    def __init__(self, vk):
        self.vk = vk  # vk_api.VkApiMethod
        self.lock = threading.RLock()

    # ------------------------------------------------------------------ отправка

    def send(self, uid, text, keyboard=None):
        try:
            params = dict(user_id=uid, message=text, random_id=get_random_id(), dont_parse_links=1)
            if keyboard:
                params["keyboard"] = keyboard
            self.vk.messages.send(**params)
            return True
        except vk_api.ApiError as e:
            log.warning("Не удалось отправить сообщение %s: %s", uid, e)
        except Exception:
            log.exception("Ошибка отправки сообщения %s", uid)
        return False

    def answer_event(self, obj, text=None):
        try:
            params = dict(
                event_id=obj.get("event_id"),
                user_id=obj.get("user_id"),
                peer_id=obj.get("peer_id"),
            )
            if text:
                params["event_data"] = json.dumps(
                    {"type": "show_snackbar", "text": text[:90]}, ensure_ascii=False
                )
            self.vk.messages.sendMessageEventAnswer(**params)
        except Exception:
            log.exception("Не удалось ответить на callback")

    def menu_keyboard(self, uid):
        if uid in ADMIN_IDS:
            return kb.admin_menu()
        drv = db.get_driver(uid)
        if drv:
            return kb.driver_menu(bool(drv["online"]))
        return kb.client_menu()

    def send_menu(self, uid, text="Главное меню"):
        self.send(uid, text, self.menu_keyboard(uid))

    def ensure_user(self, uid):
        if db.get_user(uid):
            return
        first, last = "", ""
        try:
            info = self.vk.users.get(user_ids=uid)
            if info:
                first, last = info[0].get("first_name", ""), info[0].get("last_name", "")
        except Exception:
            log.exception("users.get failed")
        db.upsert_user(uid, first, last)

    # ------------------------------------------------------------------ события

    def handle(self, event):
        with self.lock:
            try:
                if event.type == VkBotEventType.MESSAGE_NEW:
                    msg = event.obj.get("message") or event.obj
                    self.on_message(msg)
                elif event.type == VkBotEventType.MESSAGE_EVENT:
                    self.on_callback(event.obj)
            except Exception:
                log.exception("Ошибка обработки события")

    # ------------------------------------------------------------------ сообщения

    def on_message(self, msg):
        uid = msg.get("from_id")
        if not uid or uid < 0:
            return
        text = (msg.get("text") or "").strip()
        low = text.lower()
        self.ensure_user(uid)

        if low in RESET_WORDS:
            db.clear_state(uid)
            self.send_menu(uid, "Главное меню")
            return

        if text in kb.ALL_BUTTONS:
            db.clear_state(uid)
            self.on_button(uid, text)
            return

        state, data = db.get_state(uid)
        if state:
            self.on_state(uid, state, data, msg, text)
            return

        self.send_menu(uid, "Не понял вас 🙂 Воспользуйтесь кнопками меню.")

    def on_button(self, uid, text):
        is_admin = uid in ADMIN_IDS
        drv = db.get_driver(uid)

        if text == kb.BTN_ORDER:
            return self.start_order(uid)
        if text == kb.BTN_MY_ORDER:
            return self.show_my_order(uid)
        if text == kb.BTN_HELP:
            return self.send_help(uid)

        if text in (kb.BTN_ADM_DRIVERS, kb.BTN_ADM_ADD, kb.BTN_ADM_DEL, kb.BTN_ADM_STATS):
            if not is_admin:
                return self.send_menu(uid, "Эта функция доступна только администратору.")
            if text == kb.BTN_ADM_DRIVERS:
                return self.admin_list_drivers(uid)
            if text == kb.BTN_ADM_STATS:
                return self.admin_stats(uid)
            if text == kb.BTN_ADM_ADD:
                db.set_state(uid, "adm_add_id", {})
                return self.send(
                    uid,
                    "Добавление водителя.\n\nПришлите ссылку на страницу ВКонтакте, короткое имя или числовой ID водителя.\n"
                    "Например: https://vk.com/id12345 или durov",
                    kb.cancel_kb(),
                )
            if text == kb.BTN_ADM_DEL:
                db.set_state(uid, "adm_del_id", {})
                return self.send(
                    uid,
                    "Пришлите ссылку / ID водителя, которого нужно удалить.",
                    kb.cancel_kb(),
                )

        if text in (kb.BTN_DRV_ORDERS, kb.BTN_DRV_CURRENT, kb.BTN_DRV_ONLINE,
                    kb.BTN_DRV_OFFLINE, kb.BTN_DRV_PROFILE):
            if not drv:
                return self.send_menu(uid, "Эта функция доступна только водителям.")
            if text == kb.BTN_DRV_ORDERS:
                return self.show_open_orders(uid, force=True)
            if text == kb.BTN_DRV_CURRENT:
                return self.driver_current(uid)
            if text == kb.BTN_DRV_PROFILE:
                return self.driver_profile(uid, drv)
            if text == kb.BTN_DRV_ONLINE:
                db.set_online(uid, True)
                self.send_menu(uid, "🟢 Вы на линии. Новые заказы будут приходить сюда.")
                return self.show_open_orders(uid, force=False)
            if text == kb.BTN_DRV_OFFLINE:
                db.set_online(uid, False)
                return self.send_menu(uid, "🔴 Вы ушли с линии. Новые заказы приходить не будут.")

    def send_help(self, uid):
        text = (
            "🚕 Как это работает\n\n"
            "1. Нажмите «Заказать такси», укажите точку А, точку Б и цену, которую готовы заплатить.\n"
            "2. Заказ уходит на аукцион всем водителям на линии (на {} мин).\n"
            "3. Водители соглашаются с вашей ценой или предлагают свою и указывают, через сколько минут приедут.\n"
            "4. Вы видите предложения с ценой, временем подачи, авто и рейтингом водителя и выбираете лучшее.\n"
            "5. После поездки поставьте оценку водителю.\n\n"
            "Точки можно указывать текстом или отправить геопозицию 📎."
        ).format(AUCTION_MINUTES)
        self.send(uid, text, self.menu_keyboard(uid))

    # ------------------------------------------------------------------ состояния (диалоги)

    def on_state(self, uid, state, data, msg, text):
        if state == "order_a":
            return self.step_order_a(uid, data, msg, text)
        if state == "order_b":
            return self.step_order_b(uid, data, msg, text)
        if state == "order_price":
            return self.step_order_price(uid, data, text)
        if state == "drv_price":
            return self.step_driver_price(uid, data, text)
        if state.startswith("adm_"):
            if uid not in ADMIN_IDS:
                db.clear_state(uid)
                return self.send_menu(uid, "Нет доступа.")
            return self.admin_state(uid, state, data, text)
        db.clear_state(uid)
        self.send_menu(uid)

    @staticmethod
    def extract_place(msg, text):
        geo = msg.get("geo")
        if geo and geo.get("coordinates"):
            lat = geo["coordinates"].get("latitude")
            lon = geo["coordinates"].get("longitude")
            if lat is not None and lon is not None:
                place = "📌 {:.5f}, {:.5f} (https://yandex.ru/maps/?pt={:.5f},{:.5f}&z=17&l=map)".format(
                    lat, lon, lon, lat
                )
                return (text + " " + place).strip() if text else place
        if text:
            return text[:200]
        return None

    # ------------------------------------------------------------------ клиент: заказ

    def start_order(self, uid):
        active = db.active_order_of_client(uid)
        if active:
            return self.send(
                uid,
                "У вас уже есть активный заказ №{} ({}).\nОткройте «Мой заказ», чтобы посмотреть или отменить его.".format(
                    active["id"], STATUS_RU.get(active["status"], active["status"])
                ),
                self.menu_keyboard(uid),
            )
        db.set_state(uid, "order_a", {})
        self.send(
            uid,
            "📍 Откуда вас забрать? Укажите точку А (адрес текстом или геопозицией).",
            kb.cancel_kb(),
        )

    def step_order_a(self, uid, data, msg, text):
        place = self.extract_place(msg, text)
        if not place:
            return self.send(uid, "Не получил адрес. Напишите его текстом или отправьте геопозицию.")
        data["a"] = place
        db.set_state(uid, "order_b", data)
        self.send(uid, "🏁 Куда поедем? Укажите точку Б.", kb.cancel_kb())

    def step_order_b(self, uid, data, msg, text):
        place = self.extract_place(msg, text)
        if not place:
            return self.send(uid, "Не получил адрес. Напишите его текстом или отправьте геопозицию.")
        data["b"] = place
        db.set_state(uid, "order_price", data)
        self.send(
            uid,
            "💰 Сколько вы готовы заплатить? Напишите сумму в рублях (от {} до {}).".format(MIN_PRICE, MAX_PRICE),
            kb.cancel_kb(),
        )

    def step_order_price(self, uid, data, text):
        price = parse_price(text)
        if price is None or price < MIN_PRICE or price > MAX_PRICE:
            return self.send(
                uid, "Введите сумму числом, от {} до {} ₽. Например: 350".format(MIN_PRICE, MAX_PRICE)
            )
        if db.active_order_of_client(uid):
            db.clear_state(uid)
            return self.send_menu(uid, "У вас уже есть активный заказ.")
        order_id = db.create_order(uid, data["a"], data["b"], price, AUCTION_MINUTES * 60)
        db.clear_state(uid)
        order = db.get_order(order_id)

        sent = self.broadcast_order(order)
        if sent:
            info = "Заказ отправлен {} водител{} на линии.".format(sent, "ю" if sent == 1 else "ям")
        else:
            info = ("Сейчас нет свободных водителей на линии, но заказ останется на аукционе — "
                    "водители увидят его, как только выйдут на линию.")
        self.send(
            uid,
            "✅ Заказ №{} создан\n📍 Откуда: {}\n🏁 Куда: {}\n💰 Ваша цена: {} ₽\n\n{}\n"
            "Предложения водителей будут приходить сюда. Аукцион длится {} мин.".format(
                order_id, order["point_a"], order["point_b"], price, info, AUCTION_MINUTES
            ),
            kb.client_cancel_kb(order_id),
        )
        self.send_menu(uid, "Ожидайте предложений 🚕")

    def show_my_order(self, uid):
        order = db.active_order_of_client(uid)
        if not order:
            return self.send(uid, "У вас нет активных заказов.", self.menu_keyboard(uid))
        text = "📋 Заказ №{}\nСтатус: {}\n📍 {}\n🏁 {}\n💰 Ваша цена: {} ₽".format(
            order["id"], STATUS_RU.get(order["status"], order["status"]),
            order["point_a"], order["point_b"], order["price"],
        )
        if order["driver_id"]:
            drv = db.get_driver(order["driver_id"])
            if drv:
                text += "\n\n🚘 Водитель: {}\n🚗 {}\n📞 {}\n💰 Итоговая цена: {} ₽".format(
                    drv["full_name"], car_str(drv), drv["phone"], order["final_price"]
                )
        if order["status"] == "auction":
            left = max(0, (order["expires_at"] - int(time.time())) // 60)
            text += "\n\n⏳ До конца аукциона ≈ {} мин.".format(left)
        keyboard = kb.client_cancel_kb(order["id"]) if order["status"] != "in_progress" else None
        self.send(uid, text, keyboard)
        if order["status"] == "auction":
            offers = db.get_offers(order["id"])
            if not offers:
                self.send(uid, "Предложений от водителей пока нет.")
            for o in offers:
                self.send_offer_to_client(order, o, new=False)

    # ------------------------------------------------------------------ аукцион: рассылка

    @staticmethod
    def order_text_for_driver(order):
        left = max(0, (order["expires_at"] - int(time.time())) // 60)
        return (
            "🚕 Новый заказ №{}\n📍 Откуда: {}\n🏁 Куда: {}\n💰 Клиент предлагает: {} ₽\n"
            "⏳ Аукцион ещё ≈ {} мин."
        ).format(order["id"], order["point_a"], order["point_b"], order["price"], left)

    def broadcast_order(self, order):
        count = 0
        for d in db.online_free_drivers():
            if self.send(d["vk_id"], self.order_text_for_driver(order), kb.driver_order_kb(order)):
                db.mark_notified(order["id"], d["vk_id"])
                count += 1
        return count

    def show_open_orders(self, uid, force):
        if db.driver_is_busy(uid):
            if force:
                self.send(uid, "Вы сейчас на заказе. Завершите его, чтобы брать новые.", self.menu_keyboard(uid))
            return
        orders = db.open_orders()
        if not orders:
            if force:
                self.send(uid, "Сейчас нет заказов на аукционе.", self.menu_keyboard(uid))
            return
        for o in orders:
            text = self.order_text_for_driver(o)
            offer = db.get_offer(o["id"], uid)
            if offer:
                text += "\n\n✔ Ваше предложение: {} ₽, подача {} мин.".format(offer["price"], offer["eta"])
            if self.send(uid, text, kb.driver_order_kb(o)):
                db.mark_notified(o["id"], uid)

    def close_order_for_drivers(self, order, text, except_driver=None):
        ids = set(db.notified_drivers(order["id"])) | set(db.offered_drivers(order["id"]))
        for did in ids:
            if did != except_driver:
                self.send(did, text)

    # ------------------------------------------------------------------ callback-кнопки

    def on_callback(self, obj):
        uid = obj.get("user_id")
        payload = obj.get("payload") or {}
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except ValueError:
                payload = {}
        action = payload.get("a")
        oid = payload.get("o")
        self.ensure_user(uid)

        handlers = {
            "accept": self.cb_accept,
            "counter": self.cb_counter,
            "skip": self.cb_skip,
            "eta": self.cb_eta,
            "pick": self.cb_pick,
            "cancel": self.cb_client_cancel,
            "arrived": self.cb_arrived,
            "start": self.cb_start,
            "finish": self.cb_finish,
            "drvcancel": self.cb_driver_cancel,
            "rate": self.cb_rate,
        }
        fn = handlers.get(action)
        if not fn or oid is None:
            return self.answer_event(obj, "Действие недоступно")
        order = db.get_order(oid)
        if not order:
            return self.answer_event(obj, "Заказ не найден")
        try:
            result = fn(uid, order, payload)
        except Exception:
            log.exception("Ошибка в callback %s", action)
            result = "Произошла ошибка, попробуйте ещё раз"
        self.answer_event(obj, result or "Готово")

    # --- водитель: аукцион

    def _check_driver_auction(self, uid, order):
        drv = db.get_driver(uid)
        if not drv:
            return None, "Вы не зарегистрированы как водитель"
        if order["status"] != "auction" or order["expires_at"] <= int(time.time()):
            return None, "Аукцион по этому заказу закончен"
        if db.driver_is_busy(uid):
            return None, "Сначала завершите текущий заказ"
        return drv, None

    def cb_accept(self, uid, order, p):
        drv, err = self._check_driver_auction(uid, order)
        if err:
            return err
        self.send(
            uid,
            "Заказ №{}: цена {} ₽. Через сколько минут сможете подать машину?".format(order["id"], order["price"]),
            kb.eta_kb(order["id"], order["price"]),
        )
        return "Выберите время подачи"

    def cb_counter(self, uid, order, p):
        drv, err = self._check_driver_auction(uid, order)
        if err:
            return err
        db.set_state(uid, "drv_price", {"o": order["id"]})
        self.send(
            uid,
            "Заказ №{}: клиент предлагает {} ₽.\nНапишите вашу цену в рублях:".format(order["id"], order["price"]),
            kb.cancel_kb(),
        )
        return "Введите цену сообщением"

    def cb_skip(self, uid, order, p):
        return "Заказ пропущен"

    def step_driver_price(self, uid, data, text):
        order = db.get_order(data.get("o"))
        drv, err = (None, "Заказ не найден") if not order else self._check_driver_auction(uid, order)
        if err:
            db.clear_state(uid)
            return self.send_menu(uid, err)
        price = parse_price(text)
        if price is None or price < MIN_PRICE or price > MAX_PRICE:
            return self.send(uid, "Введите цену числом, от {} до {} ₽.".format(MIN_PRICE, MAX_PRICE))
        db.clear_state(uid)
        self.send(
            uid,
            "Ваша цена: {} ₽. Через сколько минут сможете подать машину?".format(price),
            kb.eta_kb(order["id"], price),
        )

    def cb_eta(self, uid, order, p):
        drv, err = self._check_driver_auction(uid, order)
        if err:
            return err
        price, eta = p.get("p"), p.get("m")
        if not isinstance(price, int) or not isinstance(eta, int):
            return "Некорректные данные"
        db.upsert_offer(order["id"], uid, price, eta)
        offer = db.get_offer(order["id"], uid)
        self.send(
            uid,
            "✅ Предложение по заказу №{} отправлено: {} ₽, подача через {} мин.\n"
            "Если клиент выберет вас — вам придёт уведомление.".format(order["id"], price, eta),
            kb.driver_menu(bool(drv["online"])),
        )
        d = dict(drv)
        d["offer_price"], d["offer_eta"] = offer["price"], offer["eta"]
        self.send_offer_to_client(order, d, new=True)
        return "Предложение отправлено"

    def send_offer_to_client(self, order, d, new=True):
        title = "💬 Новое предложение по заказу №{}" if new else "💬 Предложение по заказу №{}"
        cmp_txt = ""
        if d["offer_price"] < order["price"]:
            cmp_txt = " (дешевле вашей на {} ₽)".format(order["price"] - d["offer_price"])
        elif d["offer_price"] > order["price"]:
            cmp_txt = " (дороже вашей на {} ₽)".format(d["offer_price"] - order["price"])
        text = (
            "{}\n\n🚘 {}\n🚗 {}\n{} • поездок: {}\n\n💰 Цена: {} ₽{}\n⏱ Подача через {} мин."
        ).format(
            title.format(order["id"]), d["full_name"], car_str(d), rating_str(d), d["trips"],
            d["offer_price"], cmp_txt, d["offer_eta"],
        )
        self.send(order["client_id"], text, kb.pick_offer_kb(order["id"], d["vk_id"]))

    # --- клиент: выбор и отмена

    def cb_pick(self, uid, order, p):
        if order["client_id"] != uid:
            return "Это не ваш заказ"
        if order["status"] != "auction":
            return "Заказ уже не на аукционе"
        did = p.get("d")
        offer = db.get_offer(order["id"], did)
        drv = db.get_driver(did) if did else None
        if not offer or not drv:
            return "Предложение больше недоступно"
        if db.driver_is_busy(did):
            return "Водитель уже занят, выберите другого"
        if not db.assign_order(order["id"], did, offer["price"], offer["eta"]):
            return "Заказ уже не на аукционе"
        order = db.get_order(order["id"])

        self.send(
            uid,
            "🎉 Вы выбрали водителя по заказу №{}\n\n🚘 {}\n🚗 {}\n📞 {}\n💰 Цена: {} ₽\n⏱ Подача через {} мин.\n\n"
            "Водитель уже едет к вам. Мы сообщим, когда он приедет.".format(
                order["id"], drv["full_name"], car_str(drv), drv["phone"],
                order["final_price"], order["eta"],
            ),
            kb.client_cancel_kb(order["id"]),
        )
        self.send(
            did,
            "🎉 Клиент выбрал вас! Заказ №{}\n\n📍 Откуда: {}\n🏁 Куда: {}\n💰 Цена: {} ₽\n"
            "⏱ Обещанная подача: {} мин.\n👤 Клиент: {}".format(
                order["id"], order["point_a"], order["point_b"], order["final_price"],
                order["eta"], link(uid),
            ),
            kb.ride_kb(order),
        )
        self.close_order_for_drivers(
            order, "Заказ №{} уже выбран другим водителем.".format(order["id"]), except_driver=did
        )
        return "Водитель выбран!"

    def cb_client_cancel(self, uid, order, p):
        if order["client_id"] != uid:
            return "Это не ваш заказ"
        if not db.set_status(order["id"], "cancelled", expect=("auction", "assigned", "arrived")):
            return "Заказ нельзя отменить"
        self.send(uid, "Заказ №{} отменён.".format(order["id"]), self.menu_keyboard(uid))
        if order["driver_id"]:
            self.send(order["driver_id"], "❌ Клиент отменил заказ №{}.".format(order["id"]),
                      self.menu_keyboard(order["driver_id"]))
        self.close_order_for_drivers(
            order, "Заказ №{} отменён клиентом.".format(order["id"]), except_driver=order["driver_id"]
        )
        return "Заказ отменён"

    # --- водитель: ход поездки

    def _driver_order(self, uid, order):
        if order["driver_id"] != uid:
            return "Это не ваш заказ"
        return None

    def cb_arrived(self, uid, order, p):
        err = self._driver_order(uid, order)
        if err:
            return err
        if not db.set_status(order["id"], "arrived", expect=("assigned",)):
            return "Статус заказа уже изменился"
        order = db.get_order(order["id"])
        self.send(uid, "📍 Отмечено: вы на месте. Когда клиент сядет — начните поездку.", kb.ride_kb(order))
        self.send(order["client_id"], "🚘 Водитель приехал и ждёт вас!\n{}".format(car_str(db.get_driver(uid))),
                  kb.client_cancel_kb(order["id"]))
        return "Клиент уведомлён"

    def cb_start(self, uid, order, p):
        err = self._driver_order(uid, order)
        if err:
            return err
        if not db.set_status(order["id"], "in_progress", expect=("arrived", "assigned")):
            return "Статус заказа уже изменился"
        order = db.get_order(order["id"])
        self.send(uid, "▶️ Поездка началась. По прибытии нажмите «Завершить».", kb.ride_kb(order))
        self.send(order["client_id"], "▶️ Поездка началась. Приятного пути!")
        return "Поездка началась"

    def cb_finish(self, uid, order, p):
        err = self._driver_order(uid, order)
        if err:
            return err
        if not db.finish_order(order["id"]):
            return "Статус заказа уже изменился"
        self.send(
            uid,
            "🏁 Поездка по заказу №{} завершена. К оплате: {} ₽. Спасибо!".format(order["id"], order["final_price"]),
            self.menu_keyboard(uid),
        )
        self.send(
            order["client_id"],
            "🏁 Поездка завершена. К оплате: {} ₽.\nПоставьте оценку водителю:".format(order["final_price"]),
            kb.rate_kb(order["id"]),
        )
        return "Поездка завершена"

    def cb_driver_cancel(self, uid, order, p):
        err = self._driver_order(uid, order)
        if err:
            return err
        if not db.set_status(order["id"], "cancelled", expect=("assigned", "arrived")):
            return "Заказ нельзя отменить"
        self.send(uid, "Вы отказались от заказа №{}.".format(order["id"]), self.menu_keyboard(uid))
        self.send(
            order["client_id"],
            "😔 Водитель отказался от заказа №{}. Пожалуйста, создайте заказ заново.".format(order["id"]),
            self.menu_keyboard(order["client_id"]),
        )
        return "Вы отказались от заказа"

    def cb_rate(self, uid, order, p):
        if order["client_id"] != uid:
            return "Это не ваш заказ"
        score = p.get("s")
        if not isinstance(score, int) or not 1 <= score <= 5:
            return "Некорректная оценка"
        if not db.rate_order(order["id"], score):
            return "Оценка уже поставлена"
        self.send(uid, "Спасибо за оценку: {}⭐".format(score), self.menu_keyboard(uid))
        return "Спасибо!"

    # ------------------------------------------------------------------ водитель: прочее

    def driver_current(self, uid):
        order = db.active_order_of_driver(uid)
        if not order:
            return self.send(uid, "Сейчас у вас нет активной поездки.", self.menu_keyboard(uid))
        text = "🚘 Заказ №{} ({})\n📍 {}\n🏁 {}\n💰 {} ₽\n👤 Клиент: {}".format(
            order["id"], STATUS_RU.get(order["status"], order["status"]),
            order["point_a"], order["point_b"], order["final_price"], link(order["client_id"]),
        )
        self.send(uid, text, kb.ride_kb(order))

    def driver_profile(self, uid, drv):
        self.send(
            uid,
            "👤 {}\n🚗 {}\n📞 {}\n{}\n🏁 Поездок: {}\nСтатус: {}".format(
                drv["full_name"], car_str(drv), drv["phone"], rating_str(drv), drv["trips"],
                "🟢 на линии" if drv["online"] else "🔴 не на линии",
            ),
            self.menu_keyboard(uid),
        )

    # ------------------------------------------------------------------ администратор

    def resolve_user(self, raw):
        """Возвращает (vk_id, first, last) или None."""
        s = (raw or "").strip()
        s = re.sub(r"^(?:https?://)?(?:m\.)?vk\.(?:com|ru)/", "", s, flags=re.I).strip("/ @")
        if not s:
            return None
        m = re.fullmatch(r"id(\d+)", s, flags=re.I)
        if m:
            s = m.group(1)
        try:
            info = self.vk.users.get(user_ids=s)
        except Exception:
            return None
        if not info:
            return None
        u = info[0]
        return u["id"], u.get("first_name", ""), u.get("last_name", "")

    def admin_state(self, uid, state, data, text):
        if state == "adm_add_id":
            res = self.resolve_user(text)
            if not res:
                return self.send(uid, "Не нашёл такого пользователя. Проверьте ссылку или ID и пришлите снова.")
            vk_id, first, last = res
            if vk_id in ADMIN_IDS:
                return self.send(uid, "Это администратор. Укажите другого пользователя.")
            data.update(vk_id=vk_id, vk_name="{} {}".format(first, last).strip())
            db.set_state(uid, "adm_add_name", data)
            return self.send(
                uid,
                "Найден: {} ({}).\n\nВведите ФИО водителя или «-», чтобы использовать имя из VK.".format(
                    data["vk_name"], link(vk_id)
                ),
            )
        if state == "adm_add_name":
            data["name"] = data["vk_name"] if text == "-" else text[:100]
            db.set_state(uid, "adm_add_car", data)
            return self.send(uid, "Марка и модель автомобиля (например, Kia Rio):")
        if state == "adm_add_car":
            data["car"] = text[:60]
            db.set_state(uid, "adm_add_color", data)
            return self.send(uid, "Цвет автомобиля:")
        if state == "adm_add_color":
            data["color"] = text[:30]
            db.set_state(uid, "adm_add_plate", data)
            return self.send(uid, "Госномер (например, А123ВС 77):")
        if state == "adm_add_plate":
            data["plate"] = text[:20].upper()
            db.set_state(uid, "adm_add_phone", data)
            return self.send(uid, "Телефон водителя (его увидит клиент после выбора):")
        if state == "adm_add_phone":
            data["phone"] = text[:25]
            db.add_driver(
                data["vk_id"], data["name"], data["car"], data["color"], data["plate"], data["phone"]
            )
            db.upsert_user(data["vk_id"], *(data["vk_name"].split(" ", 1) + [""])[:2])
            db.clear_state(uid)
            notified = self.send(
                data["vk_id"],
                "🚕 Администратор добавил вас как водителя!\n\nНажмите «Выйти на линию», чтобы получать заказы.",
                kb.driver_menu(False),
            )
            msg = "✅ Водитель добавлен: {} ({}), {} {} {}.".format(
                data["name"], link(data["vk_id"]), data["car"], data["color"], data["plate"]
            )
            if not notified:
                msg += ("\n\n⚠ Не удалось отправить водителю сообщение: он должен сначала написать в сообщество "
                        "(или разрешить сообщения). После этого пусть отправит боту «Начать».")
            return self.send_menu(uid, msg)
        if state == "adm_del_id":
            res = self.resolve_user(text)
            if not res:
                return self.send(uid, "Не нашёл такого пользователя. Проверьте ссылку или ID.")
            vk_id = res[0]
            if db.driver_is_busy(vk_id):
                db.clear_state(uid)
                return self.send_menu(uid, "У водителя сейчас активная поездка — удалить его нельзя.")
            ok = db.remove_driver(vk_id)
            db.clear_state(uid)
            if ok:
                self.send(vk_id, "Вы больше не являетесь водителем.", kb.client_menu())
                return self.send_menu(uid, "✅ Водитель {} удалён.".format(link(vk_id)))
            return self.send_menu(uid, "Такого водителя нет в списке.")
        db.clear_state(uid)
        self.send_menu(uid)

    def admin_list_drivers(self, uid):
        drivers = db.list_drivers()
        if not drivers:
            return self.send(uid, "Водителей пока нет. Нажмите «Добавить водителя».", self.menu_keyboard(uid))
        lines = ["👥 Водители ({}):".format(len(drivers))]
        for i, d in enumerate(drivers, 1):
            lines.append(
                "\n{}. {} {}\n   {}\n   🚗 {}\n   📞 {}\n   {} • поездок: {}".format(
                    i, "🟢" if d["online"] else "⚪", d["full_name"], link(d["vk_id"]),
                    car_str(d), d["phone"], rating_str(d), d["trips"],
                )
            )
        text = "\n".join(lines)
        # VK ограничивает длину сообщения ~4000 символов
        while text:
            chunk, text = text[:3800], text[3800:]
            self.send(uid, chunk, self.menu_keyboard(uid))

    def admin_stats(self, uid):
        s = db.stats()
        self.send(
            uid,
            "📊 Статистика\n\n"
            "Водителей: {drivers} (на линии: {online})\nПользователей: {clients}\n\n"
            "Заказов всего: {orders}\n• на аукционе: {auction}\n• в работе: {work}\n"
            "• завершено: {done}\n• отменено: {cancelled}\n• без выбора: {expired}\n\n"
            "Сумма завершённых поездок: {revenue} ₽".format(
                work=s["assigned"] + s["arrived"] + s["in_progress"], **s
            ),
            self.menu_keyboard(uid),
        )

    # ------------------------------------------------------------------ фоновые задачи

    def expire_orders(self):
        for order in db.expired_orders():
            if not db.set_status(order["id"], "expired", expect=("auction",)):
                continue
            n = len(db.offered_drivers(order["id"]))
            self.send(
                order["client_id"],
                "⌛ Аукцион по заказу №{} завершён{}. Создайте заказ заново — можно предложить другую цену.".format(
                    order["id"], "" if n else ": никто не откликнулся"
                ),
                self.menu_keyboard(order["client_id"]),
            )
            self.close_order_for_drivers(order, "Аукцион по заказу №{} завершён.".format(order["id"]))

    def expire_loop(self):
        while True:
            time.sleep(20)
            try:
                with self.lock:
                    self.expire_orders()
            except Exception:
                log.exception("Ошибка в expire_loop")

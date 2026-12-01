#!/usr/bin/env python3
"""Точка входа: бот заказа такси ВКонтакте с аукционом цен."""
import logging
import sys
import threading
import time

import vk_api
from vk_api.bot_longpoll import VkBotLongPoll

import config
import db
from handlers import Bot

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    stream=sys.stdout,
)
log = logging.getLogger("taxi")


def main():
    if not config.VK_TOKEN or not config.VK_GROUP_ID:
        log.error("Заполните VK_TOKEN и VK_GROUP_ID в файле bot/.env")
        sys.exit(1)
    if not config.ADMIN_IDS:
        log.warning("ADMIN_IDS пуст — добавлять водителей будет некому!")

    db.init_db()
    session = vk_api.VkApi(token=config.VK_TOKEN)
    bot = Bot(session.get_api())

    threading.Thread(target=bot.expire_loop, daemon=True).start()
    log.info("Бот запущен. Администраторы: %s", sorted(config.ADMIN_IDS))

    while True:
        try:
            longpoll = VkBotLongPoll(session, config.VK_GROUP_ID, wait=25)
            for event in longpoll.listen():
                bot.handle(event)
        except KeyboardInterrupt:
            log.info("Остановлено")
            break
        except Exception:
            log.exception("Сбой Long Poll, переподключение через 5 секунд")
            time.sleep(5)


if __name__ == "__main__":
    main()

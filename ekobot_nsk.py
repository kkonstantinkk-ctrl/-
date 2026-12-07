"""Эковикторина для личных сообщений сообщества ВКонтакте."""

import json
import logging
import os
import sys
import time
from dataclasses import dataclass, replace
from getpass import getpass
from random import choice
from uuid import uuid4

import vk_api
from requests.exceptions import RequestException
from vk_api.bot_longpoll import VkBotEventType, VkBotLongPoll
from vk_api.exceptions import ApiError, ApiHttpError
from vk_api.keyboard import VkKeyboard, VkKeyboardColor
from vk_api.utils import get_random_id


API_VERSION = "5.199"
TEMPORARY_API_ERRORS = {6, 9, 10, 29}
MENU_BUTTONS = (
    ("quiz", "Пройти викторину"),
    ("fact", "Эко-факт дня"),
    ("points", "Где сдать вторсырье в НСК"),
)
MENU_COMMANDS = {
    **{label.casefold(): action for action, label in MENU_BUTTONS},
    "начать": "menu",
    "старт": "menu",
    "start": "menu",
    "/start": "menu",
    "меню": "menu",
    "в меню": "menu",
}
WELCOME = (
    "Привет! Здесь можно пройти эковикторину, получить совет "
    "или найти, где сдать вторсырьё в Новосибирске. Выбери кнопку ниже."
)

# Карту контейнеров публикует АО «САХ», карту спецприёма ведёт мэрия.
RECYCLING_POINTS = (
    "Где сдать вторсырьё в Новосибирске\n\n"
    "Контейнеры для раздельного сбора (карта АО «САХ»)\n"
    "https://go.avtonavix.ru/locator/index.html?"
    "t=4fe597cec1ed070f40e80405ebb94fc0528AA7BE6A1F26E39F5F25B14DF3B5D64FD100F9\n\n"
    "Приём батареек, крышек, ламп и других отдельных фракций (карта мэрии)\n"
    "https://map.novo-sibirsk.ru/portal/recyclable\n\n"
    "Проверь, принимают ли нужный материал. Если это пункт приёма, "
    "сверь часы работы по его контактам."
)


@dataclass(frozen=True)
class Question:
    text: str
    options: tuple[str, str, str]
    correct: int
    explanation: str


QUESTIONS = (
    Question(
        "Что означает предупреждение о режиме «чёрного неба» в Новосибирске?",
        (
            "Погода мешает рассеиванию примесей в воздухе.",
            "Всё загрязнение воздуха связано с одним предприятием.",
            "Все станции показали одинаковую концентрацию загрязняющих веществ.",
        ),
        1,
        "При слабом ветре и температурной инверсии примеси могут накапливаться "
        "у земли. Предупреждение описывает условия рассеивания.",
    ),
    Question(
        "Куда дождевой или талый сток может перенести мусор с улицы?",
        (
            "На площадку, куда приезжает обычный мусоровоз.",
            "В ручей или реку, куда поступает сток.",
            "На линию сортировки вторсырья.",
        ),
        2,
        "Поток воды переносит лёгкую упаковку и другой мусор. "
        "Часть этих отходов может достигнуть водоёма, поэтому после отдыха "
        "на Оби уноси отходы с берега.",
    ),
    Question(
        "Пункт принимает ПЭТ-бутылки. Как подготовить бутылку к сдаче?",
        (
            "Оставить немного напитка внутри и закрутить крышку.",
            "Положить её в один пакет с пищевыми остатками.",
            "Опустошить, при необходимости ополоснуть и дать высохнуть.",
        ),
        3,
        "Пустая сухая тара меньше пачкает другие материалы при сборе. "
        "Требования к крышкам и сминанию проверь на табличке или у пункта.",
    ),
    Question(
        "Куда отнести использованные бытовые батарейки?",
        (
            "В место, где отдельно принимают батарейки.",
            "В синий бак для бумаги, пластика, стекла и металла.",
            "В обычный бак со смешанными отходами.",
        ),
        1,
        "Для батареек нужен отдельный приём. Такие точки есть на муниципальной "
        "карте в разделе «Где сдать вторсырье в НСК».",
    ),
    Question(
        "Что остановит постоянную утечку воды из крана?",
        (
            "Установка насадки для уменьшения расхода воды.",
            "Ремонт крана или заявка тому, кто обслуживает сантехнику.",
            "Более короткое использование крана во время мытья рук.",
        ),
        2,
        "Из протекающего крана вода уходит даже между включениями. "
        "Дома устрани протечку, а в общежитии оставь заявку на ремонт.",
    ),
    Question(
        "Какая привычка поможет реже брать одноразовые пакеты на кассе?",
        (
            "Брать новый бумажный пакет при каждом походе.",
            "Покупать новую сумку при каждой большой покупке.",
            "Носить с собой уже имеющуюся многоразовую сумку.",
        ),
        3,
        "Сумка в рюкзаке пригодится, даже если зайдёшь в магазин без плана.",
    ),
    Question(
        "В магазине по скидке предлагают вещь, которая пока не нужна. "
        "Что сделать перед покупкой?",
        (
            "Отложить покупку и проверить, есть ли дома подходящая вещь.",
            "Купить сейчас и потом поискать ей применение.",
            "Взять две про запас, пока действует скидка.",
        ),
        1,
        "Пауза даёт время понять, пригодится ли вещь и можно ли использовать "
        "ту, что уже есть. Так проще избежать лишних покупок и отходов.",
    ),
)

ECO_FACTS = (
    "Начни сортировку с одного материала. Храни чистый сухой картон отдельно "
    "и отнеси его в контейнер, где указан приём картона.",
    "Перед сдачей вторсырья освободи упаковку от остатков еды и напитков. "
    "При необходимости ополосни её и дай высохнуть.",
    "Храни использованные бытовые батарейки отдельно до сдачи. "
    "Ближайший специальный пункт ищи на муниципальной карте «Мой Новосибирск».",
    "Положи имеющуюся многоразовую сумку в рюкзак и возвращай её туда после магазина.",
    "Наполняй многоразовую бутылку питьевой водой перед учёбой или работой. "
    "Так реже понадобится покупать воду в одноразовой таре.",
    "Закрывай кран во время чистки зубов и открывай его для ополаскивания.",
    "Если кран капает или течёт бачок, устрани протечку либо оставь заявку "
    "на ремонт. Так вода перестанет уходить между включениями.",
    "Для одной привычной поездки попробуй добраться на метро, автобусе "
    "или пешком, если маршрут подходит. Так можно сократить число поездок на машине.",
    "На прогулке у Оби или в Заельцовском бору пользуйся обозначенными тропами, "
    "а свою упаковку забирай с собой до подходящего контейнера.",
    "Перед походом в магазин составь список покупок. Если вещь нужна на один раз, "
    "проверь, можно ли одолжить подходящую у знакомых.",
)


@dataclass(frozen=True)
class QuizProgress:
    attempt: str
    index: int = 0
    score: int = 0


def make_menu() -> str:
    keyboard = VkKeyboard(one_time=False)
    for index, (action, label) in enumerate(MENU_BUTTONS):
        if index:
            keyboard.add_line()
        keyboard.add_button(label, VkKeyboardColor.PRIMARY, payload={"action": action})
    return keyboard.get_keyboard()


def make_quiz_keyboard(progress: QuizProgress) -> str:
    keyboard = VkKeyboard(one_time=False)
    for option in range(1, 4):
        keyboard.add_button(
            str(option),
            VkKeyboardColor.PRIMARY,
            payload={
                "action": "answer",
                "attempt": progress.attempt,
                "index": progress.index,
                "option": option,
            },
        )
    keyboard.add_line()
    keyboard.add_button("В меню", VkKeyboardColor.SECONDARY, payload={"action": "menu"})
    return keyboard.get_keyboard()


def button_payload(raw_payload) -> dict:
    if isinstance(raw_payload, str):
        try:
            raw_payload = json.loads(raw_payload)
        except json.JSONDecodeError:
            return {}
    return raw_payload if isinstance(raw_payload, dict) else {}


class EcoBot:
    def __init__(self, api):
        self.api = api
        self.menu = make_menu()
        self.progress: dict[int, QuizProgress] = {}

    def send(self, peer_id: int, message: str, keyboard: str) -> None:
        random_id = get_random_id()
        for attempt in range(3):
            try:
                self.api.messages.send(
                    peer_id=peer_id,
                    random_id=random_id,
                    message=message,
                    keyboard=keyboard,
                    dont_parse_links=1,
                )
                return
            except ApiError as error:
                if error.code not in TEMPORARY_API_ERRORS or attempt == 2:
                    raise
            except (RequestException, ApiHttpError):
                if attempt == 2:
                    raise
            time.sleep(attempt + 1)

    def send_question(
        self, peer_id: int, progress: QuizProgress, introduction: str = ""
    ) -> None:
        question = QUESTIONS[progress.index]
        options = "\n".join(
            f"{number}. {option}"
            for number, option in enumerate(question.options, start=1)
        )
        message = (
            f"Вопрос {progress.index + 1} из {len(QUESTIONS)}\n"
            f"{question.text}\n\n{options}"
        )
        if introduction:
            message = f"{introduction}\n\n{message}"
        self.send(peer_id, message, make_quiz_keyboard(progress))

    def grade(self, peer_id: int, progress: QuizProgress, option: int) -> None:
        question = QUESTIONS[progress.index]
        correct = option == question.correct
        if correct:
            comment = "Верно!"
        else:
            correct_option = question.options[question.correct - 1]
            comment = f"Неверно. Правильный ответ — {correct_option}"
        feedback = f"{comment}\n{question.explanation}"
        updated = replace(progress, index=progress.index + 1, score=progress.score + correct)

        if updated.index == len(QUESTIONS):
            self.send(
                peer_id,
                f"{feedback}\n\nВикторина завершена. Итог — {updated.score} из {len(QUESTIONS)}.",
                self.menu,
            )
            self.progress.pop(peer_id)
        else:
            self.send_question(peer_id, updated, feedback)
            self.progress[peer_id] = updated

    def handle(self, message: dict) -> None:
        peer_id = message["peer_id"]
        if peer_id <= 0 or message["from_id"] != peer_id:
            return

        text = message.get("text", "").strip().casefold().replace("ё", "е")
        payload = button_payload(message.get("payload"))
        action = payload.get("action") or MENU_COMMANDS.get(text)
        progress = self.progress.get(peer_id)

        if action == "quiz":
            new_attempt = QuizProgress(attempt=uuid4().hex)
            self.send_question(peer_id, new_attempt)
            self.progress[peer_id] = new_attempt
            return

        if action == "menu":
            self.send(peer_id, WELCOME, self.menu)
            self.progress.pop(peer_id, None)
            return

        if action in ("fact", "points"):
            info = f"Эко-факт дня\n\n{choice(ECO_FACTS)}" if action == "fact" else RECYCLING_POINTS
            if progress is None:
                self.send(peer_id, info, self.menu)
            else:
                self.send_question(peer_id, progress, info)
            return

        if progress is None:
            self.send(peer_id, WELCOME, self.menu)
            return

        if action == "answer":
            option = payload.get("option")
            if (
                payload.get("attempt") == progress.attempt
                and payload.get("index") == progress.index
                and type(option) is int
                and 1 <= option <= 3
            ):
                self.grade(peer_id, progress, option)
            else:
                self.send_question(peer_id, progress, "Выбери вариант текущего вопроса.")
        elif text in ("1", "2", "3"):
            self.grade(peer_id, progress, int(text))
        else:
            self.send_question(peer_id, progress, "Нажми кнопку 1, 2 или 3 либо введи номер ответа.")


def run(group_id: int, token: str) -> int:
    session = vk_api.VkApi(token=token, api_version=API_VERSION)
    bot = EcoBot(session.get_api())
    long_poll = None
    reconnecting = False

    while True:
        try:
            if long_poll is None:
                long_poll = VkBotLongPoll(session, group_id, wait=25)
                logging.info("Бот принимает личные сообщения сообщества %s.", group_id)

            # Тот же экземпляр Long Poll сохраняет позицию чтения при сетевом сбое.
            events = long_poll.check()
            if reconnecting:
                logging.info("Связь с Long Poll восстановлена.")
                reconnecting = False
            for event in events:
                if event.type != VkBotEventType.MESSAGE_NEW:
                    continue
                message = event.object.get("message")
                if not message:
                    continue
                try:
                    bot.handle(message)
                except (RequestException, ApiHttpError):
                    logging.warning("Не удалось отправить ответ. Проверьте соединение.")
                except ApiError as error:
                    if error.code in (5, 27):
                        raise
                    logging.warning("Не удалось отправить ответ. Код API ВК %s.", error.code)
            continue
        except (RequestException, ApiHttpError) as error:
            reconnecting = long_poll is not None
            logging.warning(
                "Ошибка соединения с Long Poll (%s). Повтор через 5 секунд.",
                type(error).__name__,
            )
        except ApiError as error:
            if error.code not in TEMPORARY_API_ERRORS:
                logging.error(
                    "Подключение к ВК не удалось. Код API %s. "
                    "Проверьте ID, права ключа на управление сообществом и сообщения, "
                    "а также настройки Long Poll.",
                    error.code,
                )
                return 1
            logging.warning("Временная ошибка API ВК %s. Повтор через 5 секунд.", error.code)
        time.sleep(5)


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        group_id = int(os.getenv("VK_GROUP_ID", ""))
        if group_id <= 0:
            raise ValueError
    except ValueError:
        logging.error("Укажите числовой положительный ID сообщества в VK_GROUP_ID.")
        return 2

    token = os.getenv("VK_GROUP_TOKEN", "").strip()
    if not token and sys.stdin.isatty():
        token = getpass("Вставьте ключ доступа сообщества ВК и нажмите Enter. ").strip()
    if not token:
        logging.error("Укажите ключ доступа сообщества при запуске или в VK_GROUP_TOKEN.")
        return 2
    return run(group_id, token)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nБот остановлен.")


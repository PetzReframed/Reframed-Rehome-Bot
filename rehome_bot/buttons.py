"""The arrow buttons under a pet's drawn pictures, and the answers to their presses.

A message shows one picture at a time: the still first, then each animation, round in a circle. Its buttons carry all
a press needs, so nothing about them is stored: "rehome:prev:<pet ID>:<n>" and "rehome:next:<pet ID>:<n>" ask for
picture n of that pet. A press is served only when it comes from the bot's channel, the pet still waits with exactly
that message, and the pet's current set has picture n. Nothing else from a press is used, and nothing a person typed
is ever shown.

Discord takes an answer to a press only within three seconds, and a picture of up to 4 MiB can take longer to upload.
So every press is answered at once with a deferred update (no file; the presser sees nothing yet), by threads that
never upload. The picture follows in an edit of the message, made with the press's own token (valid for 15 minutes)
by one other thread. Presses that reach a message before its edit is made are served by one edit, for the newest of
them, so a burst of presses costs at most two edits for each message. Both calls go to the interaction's own
endpoints, which Discord keeps outside the bot's global rate limit, and a rate limit met there is waited out by the
thread that met it: posting and editing pets in the channel go on as before.
"""
from dataclasses import dataclass
import logging
import queue
import re
import threading
import time

from .discord import DiscordError, answer_interaction, edit_original
from .drawn import DrawnError, load_set, read
from .gateway import Gateway

LOG = logging.getLogger('rehome-bot')
CUSTOM_ID = re.compile(r'rehome:(?:prev|next):([0-9a-f]{24}):([0-9])')
SNOWFLAKE = re.compile(r'[0-9]{1,25}')
TOKEN = re.compile(r'[A-Za-z0-9._=-]{1,1000}')  # It becomes part of a URL path.
PREVIOUS, NEXT = chr(0x2b05) + chr(0xfe0f), chr(0x27a1) + chr(0xfe0f)  # The left and the right arrow emoji.
DEFER = {'type': 6}  # Discord's DEFERRED_UPDATE_MESSAGE
GONE = 'This pet is no longer waiting at the Adoption Center.'
UNAVAILABLE = 'This picture can\'t be shown right now. Please try again in a moment.'
ANSWER_WITHIN = 2.5  # seconds after a press arrived; Discord takes no answer after three
ANSWERERS = 4
BACKLOG = 64


@dataclass(frozen=True)
class Press:
    interaction: str
    application: str
    token: str
    message: str
    pet: str
    index: int


def note(text: str) -> dict:
    """An answer that only the presser sees."""
    return {'type': 4, 'data': {'content': text, 'flags': 64, 'allowed_mentions': {'parse': []}}}


def components(pet: str, index: int, count: int) -> list:
    """One row under the picture: back, where in the set it is (a button nobody can press), and forward. Both arrows
    go round: back from the still shows the last animation."""
    def button(custom_id, **look):
        return {'type': 2, 'style': 2, 'custom_id': custom_id, **look}
    return [{'type': 1, 'components': [
        button(f'rehome:prev:{pet}:{(index - 1) % count}', emoji={'name': PREVIOUS}),
        button(f'rehome:at:{pet}:{index}', label=f'{index + 1} / {count}', disabled=True),
        button(f'rehome:next:{pet}:{(index + 1) % count}', emoji={'name': NEXT})]}]


def show(pet: str, pictures: list, index: int, buttons: bool) -> tuple[list, list] | None:
    """How a message shows picture index of a pet's drawn set: its file, as the message's only attachment, and the
    buttons (none for a set of one picture, or with buttons off). None when the file no longer passes its checks."""
    data = read(pictures[index])
    if data is None:
        return None
    name = f'pet-{index}.gif' if pictures[index].gif else 'pet.png'
    return [(name, data)], components(pet, index, len(pictures)) if buttons and len(pictures) > 1 else []


def parse(interaction, channel_id: str) -> Press | None:
    """The press of a picture button in the bot's channel; None for anything else."""
    if not isinstance(interaction, dict) or interaction.get('type') != 3:  # 3: a press on a message's component
        return None
    data, message = interaction.get('data'), interaction.get('message')
    if not isinstance(data, dict) or data.get('component_type') != 2 or not isinstance(message, dict):
        return None
    custom_id, token = data.get('custom_id'), interaction.get('token')
    match = CUSTOM_ID.fullmatch(custom_id) if isinstance(custom_id, str) else None
    ids = interaction.get('id'), interaction.get('application_id'), message.get('id')
    channel = interaction.get('channel_id', message.get('channel_id'))
    if (match is None or channel != channel_id or not isinstance(token, str) or not TOKEN.fullmatch(token)
            or not all(isinstance(i, str) and SNOWFLAKE.fullmatch(i) for i in ids)):
        return None
    return Press(ids[0], ids[1], token, ids[2], match[1], int(match[2]))


class Buttons:
    """Answers the presses the gateway hands over (receive), in threads of their own (start)."""
    def __init__(self, config, tracker, *, answer=answer_interaction, edit=edit_original, monotonic=time.monotonic,
                 sleep=time.sleep):
        self.config, self.tracker, self.answer, self.edit = config, tracker, answer, edit
        self.monotonic, self.sleep = monotonic, sleep
        self.presses = queue.Queue(BACKLOG)
        self.pending, self.changed = {}, threading.Condition()

    def receive(self, interaction) -> None:
        """Takes a press on the gateway's thread, which must not wait: other threads answer it."""
        press = parse(interaction, self.config.channel_id)
        if press is not None:
            try:
                self.presses.put_nowait((self.monotonic(), press))
            except queue.Full:
                pass  # So many presses wait already that this one could not be answered in time.

    def _set(self, pet: str):
        try:
            return load_set(self.config.pictures_dir, pet)
        except DrawnError:
            return None

    def answer_next(self, wait=True) -> bool:
        """Answers the next press; False when there was none (only when told not to wait for one)."""
        try:
            received, press = self.presses.get(wait)
        except queue.Empty:
            return False
        if self.monotonic() - received > ANSWER_WITHIN:
            return True  # Too late for Discord: the presser sees that the press failed, and can press again.
        if self.tracker.waiting.get(press.pet) != press.message:
            reply = note(GONE)
        else:
            pictures = self._set(press.pet)
            reply = DEFER if pictures and press.index < len(pictures) else note(UNAVAILABLE)
        try:
            self.answer(press.interaction, press.token, reply)
        except DiscordError as error:
            LOG.info('A button press could not be answered: %s', error)
            return True
        if reply is DEFER:
            with self.changed:
                self.pending[press.pet] = press  # It replaces an older press on the same message not yet shown.
                self.changed.notify()
        return True

    def edit_next(self, wait=True) -> bool:
        """Shows the picture of the newest press on one message; False when there was none (only when told not to
        wait for one)."""
        with self.changed:
            if not wait and not self.pending:
                return False
            while not self.pending:
                self.changed.wait()
            press = self.pending.pop(next(iter(self.pending)))
        pictures = self._set(press.pet)
        shown = pictures and press.index < len(pictures) and show(press.pet, pictures, press.index, True)
        if not shown:
            return True  # The picture has gone since the press was answered: the message keeps what it shows.
        try:
            with self.tracker.lock:
                # A pet that has left meanwhile is the tracker's to edit, without buttons.
                if self.tracker.waiting.get(press.pet) == press.message:
                    self.edit(press.application, press.token, *shown)
        except DiscordError as error:
            LOG.warning('A picture could not be shown: %s', error)
            if error.retry_after is not None:
                with self.changed:
                    self.pending.setdefault(press.pet, press)
                self.sleep(min(error.retry_after, 60))
        return True

    def start(self) -> None:
        for work in [self.answer_next] * ANSWERERS + [self.edit_next]:
            threading.Thread(target=_forever, args=(work,), daemon=True).start()


def _forever(work) -> None:
    while True:
        try:
            work()
        except Exception as error:  # A thread that ended would leave every later press unanswered.
            LOG.warning('A button press failed: %s', type(error).__name__)
            time.sleep(1)


def listen(config, tracker) -> None:
    """From now on, presses of the picture buttons are heard and answered, for as long as the bot runs."""
    buttons = Buttons(config, tracker)
    buttons.start()
    threading.Thread(target=Gateway(config.token, buttons.receive).run, daemon=True).start()

"""Read the village troop bar during a battle (or while scouting, where it already shows).

Each card in the bar is found by its two long vertical sides: a card's outline runs the
whole height of the bar, while the empty dashed slots after the last card only give
half-height dashes and the grass behind gives short bits. The cards are then sorted left
to right, so card 0 is the leftmost, the same numbering as an army's `slot`.

For each card it tells:
  - kind: troop (blue frame), clan (the Clan Castle's teal frame), hero (purple frame, no
    "x12" count) or spell (purple frame with a count);
  - used: the game turns a card grey once every unit on it is down.

MEASURED on logan's 1600x900 screenshots (2026-12-07): cards are 91-100 px wide (the
selected card is drawn a little bigger), 9-10 px apart, about 28 px apart where the type
changes (troops to Clan Castle, Clan Castle to heroes, heroes to spells). Bottom frame
hues (OpenCV, 0-180): troop 105-108, Clan Castle 94-99, hero and spell 120-124. A grey
card's saturation is 0, a card in colour 99 and up.

The "x12" counts are not read: the game's digits on the cards don't match the digit
templates cut from the other screens, and a card going grey says when to stop anyway.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

import cv2
import numpy as np

from .coords import BASE_H, BASE_W, TROOP_BAR_Y

log = logging.getLogger(__name__)

EDGE_ROWS = (795, 875)       # rows where every card's sides run unbroken
BAR_X = (150, 1450)          # where the bar's cards can be
EDGE_STRENGTH = 60           # Sobel x response that counts as an edge pixel
EDGE_FULL = 0.95             # share of EDGE_ROWS a card side covers (dashed slots: 0.6-0.7)
CARD_W = (86, 102)           # card width range (measured 91-98)
CARD_W_TYPICAL = 92
FIRST_CARD_X = (222, 262)    # the first card's left side (measured 231-249)
MAX_GAP = 45                 # px between one card and the next (measured 9-28)
FRAME_ROWS = (884, 897)      # the coloured frame along the card's bottom
TEXT_ROWS = (768, 792)       # the "x12" count, top right of the card
GREY_SATURATION = 40         # a card's mean saturation below this: grey (used)
CLAN_HUE_BELOW = 101         # frame hue under this: Clan Castle (teal)
PURPLE_HUE_FROM = 115        # frame hue from this: hero or spell
COUNT_TEXT_SHARE = 0.08      # white share of the count area above this: it has a count


@dataclass
class Card:
    index: int     # 0 = leftmost
    left: int      # x of its sides, 1600x900 game picture
    right: int
    kind: str      # troop | clan | hero | spell
    used: bool     # grey: every unit on it is down

    @property
    def centre_x(self) -> int:
        return (self.left + self.right) // 2


def _base(img: np.ndarray) -> np.ndarray:
    """The screenshot at the 1600x900 size the numbers above were measured at."""
    if img.shape[1] == BASE_W and img.shape[0] == BASE_H:
        return img
    return cv2.resize(img, (BASE_W, BASE_H), interpolation=cv2.INTER_AREA)


def _edges(img: np.ndarray) -> list[float]:
    """x of every full-height vertical edge in the bar (neighbouring columns merged)."""
    y0, y1 = EDGE_ROWS
    x0, x1 = BAR_X
    gray = cv2.cvtColor(img[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY).astype(np.float32)
    gx = np.abs(cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3))
    full = np.flatnonzero((gx > EDGE_STRENGTH).mean(axis=0) >= EDGE_FULL)
    out: list[list[int]] = []
    for x in full:
        if out and x - out[-1][-1] <= 3:
            out[-1].append(int(x))
        else:
            out.append([int(x)])
    return [x0 + sum(g) / len(g) for g in out]


def _pairs(edges: list[float]) -> list[tuple[int, int]]:
    """Pair edges into cards: each left side with the next edge a card's width away
    (closest to the usual width), starting at the first card and stopping at a gap."""
    cards: list[tuple[int, int]] = []
    i = 0
    while i < len(edges):
        left = edges[i]
        fits = [j for j in range(i + 1, len(edges))
                if CARD_W[0] <= edges[j] - left <= CARD_W[1]]
        if not fits:
            i += 1
            continue
        j = min(fits, key=lambda k: abs(edges[k] - left - CARD_W_TYPICAL))
        if not cards and not FIRST_CARD_X[0] <= left <= FIRST_CARD_X[1]:
            i += 1             # scenery before the bar: keep looking for the first card
            continue
        if cards and left - cards[-1][1] > MAX_GAP:
            break              # past the last card (scenery further right)
        cards.append((round(left), round(edges[j])))
        i = j + 1
    return cards


def _classify(img: np.ndarray, left: int, right: int) -> tuple[str, bool]:
    hsv = cv2.cvtColor(img[TEXT_ROWS[0]:FRAME_ROWS[1], left:right], cv2.COLOR_BGR2HSV)
    w = right - left
    inner = hsv[(EDGE_ROWS[0] - TEXT_ROWS[0]):(EDGE_ROWS[1] - TEXT_ROWS[0]), 8:w - 8]
    used = float(inner[..., 1].mean()) < GREY_SATURATION
    frame = hsv[(FRAME_ROWS[0] - TEXT_ROWS[0]):, w // 10:w - w // 10].reshape(-1, 3)
    coloured = frame[(frame[:, 1] > 70) & (frame[:, 2] > 50)
                     & (frame[:, 0] >= 85) & (frame[:, 0] <= 150)]
    if used or len(coloured) < 20:
        return "troop", used     # a grey card's kind can't be told; it isn't dropped anyway
    hue = float(np.median(coloured[:, 0]))
    if hue < CLAN_HUE_BELOW:
        return "clan", used
    if hue < PURPLE_HUE_FROM:
        return "troop", used
    text = hsv[:(TEXT_ROWS[1] - TEXT_ROWS[0]), int(w * 0.45):w - 6]
    white = ((text[..., 1] < 60) & (text[..., 2] > 170)).mean()
    return ("spell" if white > COUNT_TEXT_SHARE else "hero"), used


def read(img: np.ndarray) -> list[Card]:
    """Every card in the troop bar, left to right. [] if no card is found (not a battle
    screen, or a bar that doesn't look like the measured one)."""
    img = _base(img)
    cards = []
    for i, (left, right) in enumerate(_pairs(_edges(img))):
        kind, used = _classify(img, left, right)
        cards.append(Card(i, left, right, kind, used))
    return cards


def state(img: np.ndarray, card: Card) -> str:
    """'colour', 'grey' (every unit on it is down) or 'gone' (no card there any more: the
    battle ended, or another screen is up)."""
    img = _base(img)
    edges = _edges(img)
    near = 6   # the selected card is drawn a few px bigger
    if not (any(abs(e - card.left) <= near for e in edges)
            and any(abs(e - card.right) <= near for e in edges)):
        return "gone"
    part = img[EDGE_ROWS[0]:EDGE_ROWS[1], card.left + 8:card.right - 8]
    if part.size == 0:
        return "gone"
    grey = float(cv2.cvtColor(part, cv2.COLOR_BGR2HSV)[..., 1].mean()) < GREY_SATURATION
    return "grey" if grey else "colour"


def is_used(img: np.ndarray, card: Card) -> bool:
    """Whether `card` has gone grey in this screenshot."""
    return state(img, card) == "grey"


def describe(cards: list[Card]) -> str:
    """'troop, troop, clan, hero, spell (used)' for the log."""
    return ", ".join(c.kind + (" (used)" if c.used else "") for c in cards) or "nothing"


def tap_point(card: Card, coords) -> tuple[int, int]:
    """Where to tap to select `card`, in the screenshot's own pixels."""
    return coords.scale(card.centre_x, TROOP_BAR_Y)

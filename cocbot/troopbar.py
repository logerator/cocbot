"""Read the village troop bar during a battle (or while scouting, where it already shows).

Each card in the bar is found by its two long vertical sides: a card's outline runs the
whole height of the bar, while the empty dashed slots after the last card only give
half-height dashes and the grass behind gives short bits. The cards are then sorted left
to right, so card 0 is the leftmost, the same numbering as an army's `slot`.

For each card it tells:
  - kind: troop (blue frame), siege (a siege machine's teal frame), hero (purple frame,
    no "x12" count) or spell (purple frame with a count, or any card after the heroes:
    Freeze is light blue);
  - used: the game turns a card grey once every unit on it is down.

MEASURED on logan's 1600x900 screenshots (2026-12-07): cards are 91-100 px wide (the
selected card is drawn a little bigger), 9-10 px apart, about 28 px apart where the type
changes (troops to siege machine, siege machine to heroes, heroes to spells). Bottom frame
hues (OpenCV, 0-180): troop 105-108, siege machine (Battle Blimp) 94-99, hero and Rage
120-124, Freeze light blue. A grey card's saturation is 0, a card in colour 99 and up.
Clan Castle troops aren't told apart yet (no screenshot of one): they read as troops.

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
EDGE_FULL = 0.95             # share of EDGE_ROWS a card's left side covers (dashed slots:
                             # 0.6-0.7; lower let a selected building's panel through)
EDGE_RIGHT = 0.85            # ...and its right side (measured 0.93 on the Minion Prince)
CARD_W = (86, 102)           # card width range (measured 91-98)
CARD_W_TYPICAL = 92
FIRST_CARD_X = (222, 262)    # the first card's left side (measured 231-249)
MAX_GAP = 60                 # px between one card and the next (measured 9-28)
FRAME_ROWS = (884, 897)      # the coloured frame along the card's bottom
TEXT_ROWS = (768, 792)       # the "x12" count, top right of the card
GREY_SATURATION = 40         # a card's mean saturation below this: grey (used)
SIEGE_HUE_BELOW = 101        # frame hue under this (before the heroes): siege machine (teal)
PURPLE_HUE_FROM = 115        # frame hue from this: hero or spell
COUNT_TEXT_SHARE = 0.08      # white share of the count area above this: it has a count


@dataclass
class Card:
    index: int     # 0 = leftmost
    left: int      # x of its sides, 1600x900 game picture
    right: int
    kind: str      # troop | siege | hero | spell
    used: bool     # grey: every unit on it is down

    @property
    def centre_x(self) -> int:
        return (self.left + self.right) // 2


def _base(img: np.ndarray) -> np.ndarray:
    """The screenshot at the 1600x900 size the numbers above were measured at."""
    if img.shape[1] == BASE_W and img.shape[0] == BASE_H:
        return img
    return cv2.resize(img, (BASE_W, BASE_H), interpolation=cv2.INTER_AREA)


def _edges(img: np.ndarray, full: float = EDGE_FULL) -> list[tuple[float, float]]:
    """(x, strength) of every full-height vertical edge in the bar, neighbouring columns
    merged; strength is the share of EDGE_ROWS the edge covers."""
    y0, y1 = EDGE_ROWS
    x0, x1 = BAR_X
    gray = cv2.cvtColor(img[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY).astype(np.float32)
    gx = np.abs(cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3))
    cover = (gx > EDGE_STRENGTH).mean(axis=0)
    out: list[list[int]] = []
    for x in np.flatnonzero(cover >= full):
        if out and x - out[-1][-1] <= 3:
            out[-1].append(int(x))
        else:
            out.append([int(x)])
    return [(x0 + sum(g) / len(g), float(cover[g].max())) for g in out]


def _partner(found, left: float) -> float | None:
    """The right side for a card whose left side is at `left`: the edge a card's width
    away, closest to the usual width."""
    fits = [x for x, _ in found if CARD_W[0] <= x - left <= CARD_W[1]]
    return min(fits, key=lambda x: abs(x - left - CARD_W_TYPICAL)) if fits else None


def _looks_like_card(img: np.ndarray, left: int, right: int) -> bool:
    """A coloured card frame along the bottom, or a grey card. Not grass or forest (an
    empty dashed slot) and not a building's panel on the village."""
    if left < 0 or right > img.shape[1] or right - left < CARD_W[0]:
        return False
    hsv = cv2.cvtColor(img[EDGE_ROWS[0]:FRAME_ROWS[1], left:right], cv2.COLOR_BGR2HSV)
    w = right - left
    inner = hsv[:EDGE_ROWS[1] - EDGE_ROWS[0], 8:w - 8]
    if float(inner[..., 1].mean()) < GREY_SATURATION:
        return float(inner[..., 2].mean()) > 20
    frame = hsv[FRAME_ROWS[0] - EDGE_ROWS[0]:, w // 10:w - w // 10].reshape(-1, 3)
    coloured = ((frame[:, 1] > 45) & (frame[:, 2] > 40)       # the frame can be dimmed
                & (frame[:, 0] >= 85) & (frame[:, 0] <= 150))
    return coloured.mean() > 0.15


def _pairs(found: list[tuple[float, float]], img: np.ndarray) -> list[tuple[int, int]]:
    """Walk the bar card by card. The first card: a strong left side where the bar starts
    and its right side a card's width away. Each next card: its left side just after the
    last card (or, if that side is faint, its right side a card's width further on). A
    left side must be a strong edge; a right side may be weaker (0.93 measured on the
    Minion Prince; skipping it took the next card's left side instead)."""
    cards: list[tuple[int, int]] = []
    for x, strength in found:
        if strength >= EDGE_FULL and FIRST_CARD_X[0] <= x <= FIRST_CARD_X[1]:
            right = _partner(found, x)
            if right is not None and _looks_like_card(img, round(x), round(right)):
                cards.append((round(x), round(right)))
                break
    while cards:
        last = cards[-1][1]
        nxt = None
        for x, strength in found:
            if 4 < x - last <= MAX_GAP:
                right = _partner(found, x)
                if right is not None:
                    nxt = (x, right)
                    break
                if strength >= EDGE_FULL:
                    nxt = (x, x + CARD_W_TYPICAL)
                    break
        if nxt is None:      # faint left side: a right side where the card would end
            rights = [x for x, _ in found
                      if 4 + CARD_W[0] < x - last <= MAX_GAP + CARD_W[1]]
            if rights:
                nxt = (rights[0] - CARD_W_TYPICAL, rights[0])
        if nxt is None or not _looks_like_card(img, round(nxt[0]), round(nxt[1])):
            break
        cards.append((round(nxt[0]), round(nxt[1])))
    return cards


def _classify(img: np.ndarray, left: int, right: int,
              after_heroes: bool = False) -> tuple[str, bool]:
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
    text = hsv[:(TEXT_ROWS[1] - TEXT_ROWS[0]), int(w * 0.45):w - 6]
    counted = ((text[..., 1] < 60) & (text[..., 2] > 170)).mean() > COUNT_TEXT_SHARE
    if hue >= PURPLE_HUE_FROM:
        return ("spell" if counted else "hero"), used
    if after_heroes:     # spells come last; a Freeze card is light blue, not purple
        return "spell", used
    if hue < SIEGE_HUE_BELOW:
        return "siege", used
    return "troop", used


def read(img: np.ndarray) -> list[Card]:
    """Every card in the troop bar, left to right. [] if no card is found (not a battle
    screen, or a bar that doesn't look like the measured one)."""
    img = _base(img)
    cards = []
    after_heroes = False
    for i, (left, right) in enumerate(_pairs(_edges(img, EDGE_RIGHT), img)):
        kind, used = _classify(img, left, right, after_heroes)
        after_heroes = after_heroes or kind in ("hero", "spell")
        cards.append(Card(i, left, right, kind, used))
    return cards


def look(img: np.ndarray, card: Card) -> tuple[bool, bool]:
    """(seen, grey) for `card` in this screenshot. seen: its two sides are still where they
    were read (within a few px: the selected card is drawn ~10 px wider). grey: the inside
    of its spot has lost its colour. Once a card is used up its outline can fade into the
    ground behind, so a grey spot counts even when its sides aren't seen."""
    img = _base(img)
    part = img[EDGE_ROWS[0]:EDGE_ROWS[1], card.left + 8:card.right - 8]
    grey = part.size > 0 and \
        float(cv2.cvtColor(part, cv2.COLOR_BGR2HSV)[..., 1].mean()) < GREY_SATURATION
    edges = [x for x, _ in _edges(img, EDGE_RIGHT)]
    near = 14
    seen = (any(abs(e - card.left) <= near for e in edges)
            and any(abs(e - card.right) <= near for e in edges))
    return seen, grey


def state(img: np.ndarray, card: Card) -> str:
    """'colour' or 'grey' when the card's sides are seen; otherwise 'unsure-grey' (the spot
    is grey: most likely the used-up card with its outline faded) or 'unsure' (the battle
    may have ended, or the bar changed). The caller checks the screen for the unsure ones."""
    seen, grey = look(img, card)
    if seen:
        return "grey" if grey else "colour"
    return "unsure-grey" if grey else "unsure"


def is_used(img: np.ndarray, card: Card) -> bool:
    """Whether `card` has gone grey in this screenshot."""
    return state(img, card) in ("grey", "unsure-grey")


def describe(cards: list[Card]) -> str:
    """'troop, troop, siege, hero, spell (used)' for the log."""
    return ", ".join(c.kind + (" (used)" if c.used else "") for c in cards) or "nothing"


def tap_point(card: Card, coords) -> tuple[int, int]:
    """Where to tap to select `card`, in the screenshot's own pixels."""
    return coords.scale(card.centre_x, TROOP_BAR_Y)

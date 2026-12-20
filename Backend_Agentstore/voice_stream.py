"""Turn a streamed LLM answer into speakable sentences as the text arrives.

The voice screen speaks each sentence as soon as it exists, so the first words are heard while the
rest of the answer is still being written.  Mirrors chatbot/src/components/voice/speechChunks.js.
"""
from __future__ import annotations

import re

_SENTENCE_END = re.compile(r"[.!?…෴]+[\"')\]]*(?=\s)")
_ABBREVIATION_END = re.compile(r"(?:^|\s)(?:rs|mr|mrs|ms|dr|no|st|vs|etc|e\.g|i\.e|approx|[a-z])\.$", re.I)
_SOFT_BREAK = re.compile(r"[,;:،]\s|\s[-–—]\s")


# Emoji and pictographs. The speech engines read them aloud by name ("lion face"), so they are
# removed. Sinhala (U+0D80-0DFF) and the joiner Sinhala conjuncts need (U+200D) are kept.
_EMOJI = re.compile(
    "[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U00002B00-\U00002BFF\U00002300-\U000023FF"
    "\U0000FE00-\U0000FE0F\U000020E3\U0001F1E6-\U0001F1FF\U000E0020-\U000E007F]"
)
_STRAY_JOINER = re.compile("(?<![\u0d80-\u0dff])\u200d")


def strip_emoji(text: str) -> str:
    return _STRAY_JOINER.sub("", _EMOJI.sub("", text or ""))


def clean_for_speech(text: str) -> str:
    """Plain words for the speech engine: no Markdown, links, bullets, emphasis marks or emoji."""
    text = strip_emoji(text)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text or "")
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"(?m)^\s{0,3}#{1,6}\s+", "", text)
    text = re.sub(r"(?m)^\s*[-*+•]\s+", "", text)
    text = re.sub(r"(?m)^\s*\d+[.)]\s+", "", text)
    text = re.sub(r"[*_`~]", "", text)
    return re.sub(r"\s+", " ", text).strip()


class SentenceStreamer:
    """feed() text pieces as they arrive; it returns the sentences that are complete.

    * A line break or sentence-ending punctuation followed by a space ends a sentence.
    * Fragments shorter than ``min_chars`` ("Rs.", "OK.") are merged into the next sentence.
    * The first chunk may end at a comma once it is ``first_soft_chars`` long, so speech starts sooner
      when the model opens with a long sentence.
    """

    # The first chunk is kept short (it may end at a comma after 40 characters) because the screen
    # waits for its speech before saying anything; later chunks are synthesized while earlier ones play.
    def __init__(self, *, min_chars: int = 15, max_chars: int = 280, first_soft_chars: int = 40) -> None:
        self.min_chars = min_chars
        self.max_chars = max_chars
        self.first_soft_chars = first_soft_chars
        self._buffer = ""
        self._pending = ""
        self._emitted = 0

    def feed(self, piece: str) -> list[str]:
        self._buffer += piece or ""
        return self._drain(final=False)

    def flush(self) -> list[str]:
        return self._drain(final=True)

    def _split_point(self) -> int | None:
        """Index just past the first complete sentence in the buffer, or None."""
        buf = self._buffer
        newline = buf.find("\n")
        candidates = []
        if newline >= 0:
            candidates.append(newline + 1)
        for match in _SENTENCE_END.finditer(buf):
            head = buf[: match.end()]
            if _ABBREVIATION_END.search(head.rstrip()):
                continue
            candidates.append(match.end())
            break
        if candidates:
            return min(candidates)
        if len(buf) >= self.max_chars:
            space = buf.rfind(" ", 0, self.max_chars)
            return space + 1 if space > 0 else self.max_chars
        if self._emitted == 0 and not self._pending and len(buf) >= self.first_soft_chars:
            last = None
            for match in _SOFT_BREAK.finditer(buf):
                if match.end() >= self.min_chars:
                    last = match.end()
            if last:
                return last
        return None

    def _emit(self, text: str, *, final: bool) -> str | None:
        cleaned = clean_for_speech(text)
        if not cleaned:
            return None
        combined = f"{self._pending} {cleaned}".strip() if self._pending else cleaned
        if len(combined) < self.min_chars and not final:
            self._pending = combined
            return None
        self._pending = ""
        self._emitted += 1
        return combined

    def _drain(self, *, final: bool) -> list[str]:
        out: list[str] = []
        while True:
            point = self._split_point()
            if point is None:
                break
            chunk, self._buffer = self._buffer[:point], self._buffer[point:]
            sentence = self._emit(chunk, final=False)
            if sentence:
                out.append(sentence)
        if final:
            rest, self._buffer = self._buffer, ""
            tail = self._emit(rest, final=True) if clean_for_speech(rest) else None
            if tail:
                out.append(tail)
            elif self._pending:
                out.append(self._pending)
                self._pending = ""
        return out

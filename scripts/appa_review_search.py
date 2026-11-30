"""Search Korean review cues and their aligned words without a remote service."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import lru_cache
import math
import re
import threading
import unicodedata


_WORDS = re.compile(r"[^\W_]+")
_TERMS = re.compile(r'"([^"]+)"|“([^”]+)”|([^\s"“”]+)')
_ENGINE_LOCK = threading.Lock()
Span = tuple[int, int]


def _normalize(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


@lru_cache(maxsize=1)
def _engine():
    try:
        from kiwipiepy import Kiwi
        return Kiwi(num_workers=1)
    except ImportError:
        return None


def _tokenize(texts: Sequence[str]):
    with _ENGINE_LOCK:
        engine = _engine()
        if engine is None:
            return [()] * len(texts)
        return list(engine.tokenize(texts))


def _kind(tag: str) -> str | None:
    tag = tag.split("-")[0]
    if tag.startswith("N"):
        return "noun"
    if tag.startswith("V"):
        return "predicate"
    if tag in {"MAG", "MAJ", "MM", "IC", "SL", "SH", "SN", "XR"}:
        return tag
    return None


@dataclass(frozen=True)
class _Lexeme:
    form: str
    kind: str
    start: int
    end: int
    word: int


def _lexemes(text: str, tokens) -> tuple[_Lexeme, ...]:
    words = list(_WORDS.finditer(text))
    result: list[_Lexeme] = []
    word_index = 0
    prefix, prefix_word = "", -1
    for token in tokens:
        tag = token.tag.split("-")[0]
        kind = _kind(tag)
        derives_predicate = tag in {"XSV", "XSA"}
        if not kind and not derives_predicate and tag != "XPN":
            continue
        offset = token.start
        while word_index < len(words) and words[word_index].end() <= offset:
            word_index += 1
        if word_index >= len(words) or words[word_index].start() > offset:
            continue
        start, end = words[word_index].span()
        form = _normalize(token.form)
        if tag == "XPN":
            prefix = prefix + form if prefix_word == word_index else form
            prefix_word = word_index
            continue
        if prefix_word == word_index:
            form = prefix + form
            prefix, prefix_word = "", -1
        if derives_predicate:
            if result and result[-1].word == word_index:
                head = result.pop()
                result.append(_Lexeme(head.form + form, "predicate", start, end, word_index))
            continue
        result.append(_Lexeme(form, kind, start, end, word_index))
    return tuple(result)


def _merge(spans: Sequence[Span]) -> list[Span]:
    result: list[Span] = []
    for start, end in sorted(spans):
        if result and start <= result[-1][1]:
            result[-1] = (result[-1][0], max(result[-1][1], end))
        else:
            result.append((start, end))
    return result


def _utf16(text: str, spans: Sequence[Span]) -> list[list[int]]:
    if not spans:
        return []
    offsets = [0]
    for character in text:
        offsets.append(offsets[-1] + (2 if ord(character) > 0xFFFF else 1))
    return [[offsets[start], offsets[end]] for start, end in spans]


def _literal(text: str, pattern: re.Pattern[str]) -> list[Span]:
    return [match.span() for match in pattern.finditer(text)]


def _pattern(text: str) -> re.Pattern[str]:
    words = list(_WORDS.finditer(text))
    if len(words) == 1 and len(_normalize(words[0].group())) == 1:
        word = words[0]
        body = (re.escape(text[:word.start()]) + r"(?<![^\W_])" + re.escape(word.group())
                + r"(?![^\W_])" + re.escape(text[word.end():]))
    else:
        body = r"\s+".join(re.escape(part) for part in text.split())
    return re.compile(body, re.IGNORECASE)


@dataclass(frozen=True)
class _Term:
    pattern: re.Pattern[str]
    sequence: tuple[tuple[str, str], ...]


@lru_cache(maxsize=256)
def _terms(query: str) -> tuple[_Term, ...]:
    pieces = [next(part for part in match.groups() if part is not None).strip() for match in _TERMS.finditer(query)]
    pieces = [part for part in pieces if part]
    tokenized = _tokenize(pieces)
    result = []
    for piece, tokens in zip(pieces, tokenized):
        # Treat the standalone interjection as a surface word. A copula ending
        # such as 뭐야 or an unrelated noun like 야구 is not that utterance.
        standalone = _WORDS.findall(piece) == ["야"]
        sequence = () if standalone else tuple((item.form, item.kind) for item in _lexemes(piece, tokens))
        result.append(_Term(_pattern(piece), sequence))
    return tuple(result)


def _hits(text: str, lexemes: tuple[_Lexeme, ...], terms: tuple[_Term, ...]) -> list[Span] | None:
    spans = []
    if not terms:
        return spans
    keys = tuple((item.form, item.kind) for item in lexemes)
    for term in terms:
        exact = _literal(text, term.pattern)
        matches = list(exact)
        size = len(term.sequence)
        if size:
            for index in range(len(keys) - size + 1):
                last = index + size - 1
                if keys[index:last + 1] != term.sequence:
                    continue
                start, end = lexemes[index].start, lexemes[last].end
                if size > 1 and any(character in text[start:end] for character in ".!?。！？\n"):
                    continue
                if not any(start < hi and lo < end for lo, hi in exact):
                    matches.append((start, end))
        if not matches:
            return None
        spans.extend(matches)
    return _merge(spans)


def _level(value) -> float | None:
    if type(value) in (int, float) and math.isfinite(value):
        return float(value)
    return None


@dataclass(frozen=True)
class _Detail:
    start: float
    end: float
    text: str
    rms: float | None
    cue_chars: Span | None
    timing: str | None


@dataclass(frozen=True)
class _Cue:
    index: int
    track: str
    start: float
    end: float
    text: str
    search_text: str
    char_map: tuple[Span, ...]
    lexemes: tuple[_Lexeme, ...]
    rms: float | None
    details: tuple[_Detail, ...]


def _original_chars(original: str, normalized: str) -> tuple[Span, ...]:
    if original == normalized:
        return ()
    mapping = []
    for tag, start, end, left, right in SequenceMatcher(None, original, normalized, autojunk=False).get_opcodes():
        if tag == "equal":
            mapping.extend((index, index + 1) for index in range(start, end))
        else:
            mapping.extend([(start, end)] * (right - left))
    return tuple(mapping)


def _details(text: str, cue_start: float, cue_end: float, items) -> tuple[_Detail, ...]:
    result = []
    cursor = 0
    for item in items or ():
        word = item.get("text")
        start, end = item.get("start"), item.get("end")
        if not isinstance(word, str) or not word.strip() or not all(
            type(t) in (int, float) and math.isfinite(t) for t in (start, end)
        ) or not cue_start <= start < end <= cue_end:
            continue
        left, right = item.get("textStart"), item.get("textEnd")
        if not (type(left) is int and type(right) is int and 0 <= left < right <= len(text) and text[left:right] == word):
            left = text.find(word, cursor)
            right = left + len(word)
        bounds = (left, right) if left >= 0 else None
        if bounds is not None:
            cursor = right
        timing = "single-cue" if item.get("timing") == "single-cue" else None
        result.append(_Detail(start, end, word, _level(item.get("rmsDbfs")), bounds, timing))
    return tuple(result)


class SearchIndex:
    """Index stable cue-array positions once, then search cue or aligned-word text."""

    def __init__(
        self,
        segments: Sequence[Mapping],
        measurements: Sequence[Mapping] | None = None,
        track_names: Mapping[str, str] | None = None,
    ):
        if measurements is not None and len(segments) != len(measurements):
            raise ValueError("Search measurements must match the cue array.")
        self._track_names = dict(track_names or {})
        self._cues = []
        texts = [unicodedata.normalize("NFC", cue["text"]) for cue in segments]
        for index, (cue, text, tokens) in enumerate(zip(segments, texts, _tokenize(texts))):
            metrics = measurements[index] if measurements is not None else cue
            self._cues.append(_Cue(
                index, cue["trackId"], cue["start"], cue["end"], cue["text"], text,
                _original_chars(cue["text"], text), _lexemes(text, tokens),
                _level(metrics.get("rmsDbfs")),
                _details(cue["text"], cue["start"], cue["end"], metrics.get("details")),
            ))

    def search(
        self,
        query: str = "",
        *,
        mode: str = "cue",
        track_id: str | None = None,
        min_rms: float | None = None,
        offset: int = 0,
        limit: int | None = None,
    ) -> list[dict]:
        """Require every query term in one cue, then optionally return its matching aligned words."""
        if mode not in {"cue", "detail"}:
            raise ValueError("Unknown transcript search mode.")
        if offset < 0 or (limit is not None and limit < 0):
            raise ValueError("Invalid search result range.")
        if min_rms is not None and _level(min_rms) is None:
            raise ValueError("Invalid RMS cutoff.")
        query = unicodedata.normalize("NFC", query.strip())
        terms = _terms(query)
        if query and not terms:
            return []
        full_phrase = _pattern(query) if len(terms) > 1 and not any(c in query for c in '"“”') else None
        track_query = _pattern(query) if query else None
        matches = []
        for cue in self._cues:
            if track_id and cue.track != track_id:
                continue
            if mode == "cue" and min_rms is not None and (cue.rms is None or cue.rms < min_rms):
                continue
            spans = _hits(cue.search_text, cue.lexemes, terms)
            if spans is None:
                if mode != "cue" or not track_query or not _literal(self._track_names.get(cue.track, ""), track_query):
                    continue
                spans = []
            elif full_phrase:
                spans = _merge([*spans, *_literal(cue.search_text, full_phrase)])
            if cue.char_map and spans:
                spans = _merge([(cue.char_map[start][0], cue.char_map[end - 1][1]) for start, end in spans])
            if mode == "cue":
                matches.append(self._result(cue, cue.start, cue.end, cue.text, cue.rms, spans))
                continue
            for word in cue.details:
                if min_rms is not None and (word.rms is None or word.rms < min_rms):
                    continue
                marks = []
                if query:
                    if word.cue_chars is None:
                        continue
                    left, right = word.cue_chars
                    marks = [(max(start, left) - left, min(end, right) - left)
                             for start, end in spans if start < right and left < end]
                    if not marks:
                        continue
                match = self._result(cue, word.start, word.end, word.text, word.rms, marks)
                if word.timing:
                    match["timing"] = word.timing
                matches.append(match)
        matches.sort(key=lambda item: (item["start"], item["end"], item["cueIndex"]))
        return matches[offset:] if limit is None else matches[offset:offset + limit]

    @staticmethod
    def _result(cue: _Cue, start: float, end: float, text: str, rms: float | None, spans: Sequence[Span]) -> dict:
        return {
            "cueIndex": cue.index, "trackId": cue.track, "start": start, "end": end,
            "text": text, "rmsDbfs": rms, "matchSpans": _utf16(text, spans),
        }

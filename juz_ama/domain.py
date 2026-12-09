from collections.abc import Callable, Iterator
from dataclasses import dataclass
from unicodedata import category, normalize


@dataclass(frozen=True, slots=True)
class Surah:
    number: int
    name: str
    arabic_name: str
    slug: str
    object_key: str
    size_bytes: int

    @property
    def filename(self) -> str:
        return f"{self.number:03d}-{self.slug}.mp3"


@dataclass(frozen=True, slots=True)
class ByteRange:
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class Audio:
    chunks: Iterator[bytes]
    close: Callable[[], None]
    size_bytes: int
    content_range: str | None


def search_term(value: str) -> str:
    letters = []
    for char in normalize("NFKD", value.casefold()):
        if char in "'’ʻʿʼـ" or category(char).startswith("M"):
            continue
        letters.append(char if char.isalnum() else " ")
    term = " ".join("".join(letters).split())
    for prefix in ("surah ", "سورة "):
        if term.startswith(prefix):
            return term.removeprefix(prefix)
    return term

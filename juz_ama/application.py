from typing import Protocol

from juz_ama.domain import Audio, ByteRange, Surah, search_term


class SurahNotFound(Exception):
    pass


class BackendUnavailable(Exception):
    pass


class SurahCatalog(Protocol):
    def list(self, term: str | None = None) -> list[Surah]: ...

    def get(self, number: int) -> Surah | None: ...


class AudioStore(Protocol):
    def open(self, key: str, byte_range: ByteRange | None) -> Audio: ...


class SurahService:
    def __init__(self, catalog: SurahCatalog, storage: AudioStore):
        self._catalog = catalog
        self._storage = storage

    def search(self, query: str | None) -> list[Surah]:
        if not query or not query.strip():
            return self._catalog.list()
        term = search_term(query)
        if term.isdecimal():
            surah = self._catalog.get(int(term))
            return [surah] if surah is not None else []
        return self._catalog.list(term) if term else []

    def get(self, number: int) -> Surah:
        surah = self._catalog.get(number)
        if surah is None:
            raise SurahNotFound
        return surah

    def stream(self, surah: Surah, byte_range: ByteRange | None) -> Audio:
        return self._storage.open(surah.object_key, byte_range)

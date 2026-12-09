import re
from collections.abc import AsyncGenerator, Iterator
from contextlib import ExitStack, asynccontextmanager
from typing import Annotated, Any

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Path, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ValidationError
from starlette.routing import NoMatchFound

from juz_ama.application import BackendUnavailable, SurahNotFound, SurahService
from juz_ama.config import DatabaseConfig, R2Config, environment
from juz_ama.database import SQLAlchemySurahCatalog, catalog_engine
from juz_ama.domain import ByteRange, Surah
from juz_ama.storage import R2AudioStore, r2_client
from juz_ama.verse_surah import QuranVerseSource

router = APIRouter()


class SurahResponse(BaseModel):
    number: int
    name: str
    arabic_name: str
    slug: str
    size_bytes: int
    stream_url: str
    download_url: str
    verses_url: str | None = None

    @classmethod
    def for_surah(cls, surah: Surah, request: Request) -> "SurahResponse":
        try:
            verses_url = str(request.url_for("get_surah_verses", number=surah.number))
        except NoMatchFound:
            verses_url = None
        return cls(
            number=surah.number,
            name=surah.name,
            arabic_name=surah.arabic_name,
            slug=surah.slug,
            size_bytes=surah.size_bytes,
            stream_url=str(request.url_for("stream_surah", number=surah.number)),
            download_url=str(request.url_for("download_surah", number=surah.number)),
            verses_url=verses_url,
        )


class VersePagination(BaseModel):
    per_page: int
    current_page: int
    next_page: int | None = None
    total_pages: int
    total_records: int


class SurahVersesResponse(BaseModel):
    surah_number: int
    verses: list[dict[str, Any]]
    pagination: VersePagination


def get_service(request: Request) -> SurahService:
    return request.app.state.surah_service


def get_verse_source(request: Request) -> QuranVerseSource:
    return request.app.state.verse_source


def audio_resources() -> Iterator[ExitStack]:
    with ExitStack() as resources:
        yield resources


Service = Annotated[SurahService, Depends(get_service)]
VerseSource = Annotated[QuranVerseSource, Depends(get_verse_source)]
AudioResources = Annotated[ExitStack, Depends(audio_resources, scope="request")]
RangeHeader = Annotated[str | None, Header(alias="Range", max_length=128)]


# @router.get("/health")
# def health() -> dict[str, str]:
#     return {"status": "ok"}

@router.get("/surahs")
def list_surahs(
    request: Request,
    service: Service,
    query: Annotated[str | None, Query(alias="q", max_length=100)] = None,
) -> list[SurahResponse]:
    return [SurahResponse.for_surah(surah, request) for surah in service.search(query)]


@router.get("/surahs/{number}")
def get_surah(number: int, request: Request, service: Service) -> SurahResponse:
    return SurahResponse.for_surah(service.get(number), request)

#============================== DONT TOUCH THIS =========================================
# @router.get("/surahs/{number}/verses", responses={503: {"description": "Verse service unavailable"}})
# def get_surah_verses(
#     number: Annotated[int, Path(ge=1, le=114)],
#     source: VerseSource,
#     page: Annotated[int, Query(ge=1)] = 1,
#     per_page: Annotated[int, Query(ge=1, le=50)] = 50,
# ) -> SurahVersesResponse:
#     payload = source.get_by_surah(number, page=page, per_page=per_page)
#     try:
#         return SurahVersesResponse.model_validate(payload | {"surah_number": number})
#     except ValidationError as error:
#         raise BackendUnavailable("Quran Foundation returned an invalid verse response") from error

#--------------------------------------------------------------------------------------

def resolve_range(header: str, size: int) -> ByteRange:
    match = re.fullmatch(r"bytes=([0-9]*)-([0-9]*)", header.strip(), flags=re.IGNORECASE)
    if match:
        first, last = match.groups()
        if first:
            start = int(first)
            end = min(int(last), size - 1) if last else size - 1
            if start <= end:
                return ByteRange(start, end)
        elif last and int(last) > 0:
            return ByteRange(max(0, size - int(last)), size - 1)
    raise HTTPException(
        status_code=416,
        detail="Expected a single satisfiable byte range",
        headers={"Accept-Ranges": "bytes", "Content-Range": f"bytes */{size}"},
    )


def audio_response(
    surah: Surah,
    request: Request,
    service: SurahService,
    resources: ExitStack,
    range_header: str | None,
    *,
    disposition: str,
) -> Response:
    headers = {
        "Accept-Ranges": "bytes",
        "Content-Disposition": f'{disposition}; filename="{surah.filename}"',
        "Content-Length": str(surah.size_bytes),
    }
    if request.method == "HEAD":
        return Response(media_type="audio/mpeg", headers=headers)

    byte_range = resolve_range(range_header, surah.size_bytes) if range_header is not None else None
    audio = service.stream(surah, byte_range)
    resources.callback(audio.close)
    headers["Content-Length"] = str(audio.size_bytes)
    if audio.content_range:
        headers["Content-Range"] = audio.content_range
    return StreamingResponse(
        audio.chunks,
        status_code=206 if audio.content_range else 200,
        media_type="audio/mpeg",
        headers=headers,
    )


AUDIO_RESPONSES: dict[int | str, dict[str, object]] = {
    200: {"content": {"audio/mpeg": {"schema": {"type": "string", "format": "binary"}}}},
    206: {"description": "A single byte range", "content": {"audio/mpeg": {}}},
    404: {"description": "Surah or audio not found"},
    416: {"description": "Range not satisfiable"},
    503: {"description": "Catalog or audio storage unavailable"},
}


@router.head("/surahs/{number}/stream", include_in_schema=False)
@router.get("/surahs/{number}/stream", response_class=Response, responses=AUDIO_RESPONSES)
def stream_surah(
    number: int,
    request: Request,
    service: Service,
    resources: AudioResources,
    range_header: RangeHeader = None,
) -> Response:
    return audio_response(
        service.get(number), request, service, resources, range_header, disposition="inline"
    )


@router.head("/surahs/{number}/download", include_in_schema=False)
@router.get("/surahs/{number}/download", response_class=Response, responses=AUDIO_RESPONSES)
def download_surah(
    number: int,
    request: Request,
    service: Service,
    resources: AudioResources,
    range_header: RangeHeader = None,
) -> Response:
    return audio_response(
        service.get(number), request, service, resources, range_header, disposition="attachment"
    )


def create_app(service: SurahService | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        with ExitStack() as resources:
            verse_source = QuranVerseSource()
            resources.callback(verse_source.close)
            app.state.verse_source = verse_source

            if service is not None:
                app.state.surah_service = service
            else:
                values = environment()
                database = DatabaseConfig.from_env(values)
                storage = R2Config.from_env(values)
                engine = catalog_engine(database)
                resources.callback(engine.dispose)
                client = r2_client(storage)
                resources.callback(client.close)
                app.state.surah_service = SurahService(
                    SQLAlchemySurahCatalog(engine), R2AudioStore(client, storage.bucket)
                )
            yield

    app = FastAPI(title="Juz 'Amma - Sheikh Noreen Tribute", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["GET", "HEAD"],
        allow_headers=["Range"],
        expose_headers=["Accept-Ranges", "Content-Disposition", "Content-Range"],
    )

    @app.exception_handler(SurahNotFound)
    async def not_found(request: Request, error: SurahNotFound) -> JSONResponse:
        return JSONResponse({"detail": "Surah audio not found"}, status_code=404)

    @app.exception_handler(BackendUnavailable)
    async def unavailable(request: Request, error: BackendUnavailable) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=503)

    app.include_router(router, prefix="/api/v1", tags=["Surahs"])
    return app

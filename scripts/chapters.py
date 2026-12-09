from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Chapter:
    number: int
    name: str
    arabic_name: str
    source_name: str | None = None

    @property
    def filename(self) -> str:
        return f"{self.number:03d} Surah {self.source_name or self.name}.mp3"


CHAPTERS = (
    Chapter(78, "An-Naba", "النبإ"),
    Chapter(79, "An-Nazi'at", "النازعات", "An-Naazi'aat"),
    Chapter(80, "'Abasa", "عبس", "Abasa"),
    Chapter(81, "At-Takwir", "التكوير"),
    Chapter(82, "Al-Infitar", "الإنفطار", "Al-Infitaar"),
    Chapter(83, "Al-Mutaffifin", "المطففين"),
    Chapter(84, "Al-Inshiqaq", "الإنشقاق", "Al-Inshiqaaq"),
    Chapter(85, "Al-Buruj", "البروج", "Al-Burooj"),
    Chapter(86, "At-Tariq", "الطارق", "At-Taariq"),
    Chapter(87, "Al-A'la", "الأعلى", "Al-A'laa"),
    Chapter(88, "Al-Ghashiyah", "الغاشية", "Al-Ghaashiya"),
    Chapter(89, "Al-Fajr", "الفجر"),
    Chapter(90, "Al-Balad", "البلد"),
    Chapter(91, "Ash-Shams", "الشمس"),
    Chapter(92, "Al-Layl", "الليل", "Al-Lail"),
    Chapter(93, "Ad-Duhaa", "الضحى", "Ad-Dhuhaa"),
    Chapter(94, "Ash-Sharh", "الشرح"),
    Chapter(95, "At-Tin", "التين"),
    Chapter(96, "Al-'Alaq", "العلق", "Al-Alaq"),
    Chapter(97, "Al-Qadr", "القدر"),
    Chapter(98, "Al-Bayyinah", "البينة", "Al-Bayyina"),
    Chapter(99, "Az-Zalzalah", "الزلزلة", "Az-Zalzala"),
    Chapter(100, "Al-'Adiyat", "العاديات", "Al-Aadiyaat"),
    Chapter(101, "Al-Qari'ah", "القارعة", "Al-Qaari'a"),
    Chapter(102, "At-Takathur", "التكاثر", "At-Takaathur"),
    Chapter(103, "Al-'Asr", "العصر", "Al-Asr"),
    Chapter(104, "Al-Humazah", "الهمزة", "Al-Humaza"),
    Chapter(105, "Al-Fil", "الفيل"),
    Chapter(106, "Quraysh", "قريش", "Quraish"),
    Chapter(107, "Al-Ma'un", "الماعون", "Al-Maa'un"),
    Chapter(108, "Al-Kawthar", "الكوثر"),
    Chapter(109, "Al-Kafirun", "الكافرون", "Al-Kaafiroon"),
    Chapter(110, "An-Nasr", "النصر"),
    Chapter(111, "Al-Masad", "المسد"),
    Chapter(112, "Al-Ikhlas", "الإخلاص", "Al-Ikhlaas"),
    Chapter(113, "Al-Falaq", "الفلق"),
    Chapter(114, "An-Nas", "الناس", "An-Naas"),
)

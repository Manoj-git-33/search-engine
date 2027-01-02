"""Country-to-locale and localized search vocabulary registry.

Maps any chosen country code to its search-engine geolocation (`gl`), language (`hl`),
and neutral product-research terms (price, datasheet, replacement, buyers) in that
country's local language — with zero assumptions about product type.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CountryLocale:
    country: str      # User-facing code, e.g. "DE", "JP", "US"
    gl: str           # Google/Serper country code, e.g. "de", "jp", "gb"
    hl: str           # Language code, e.g. "de", "ja", "en"
    lang_name: str
    price_term: str
    spec_term: str
    replacement_term: str
    buyer_term: str


_LOCALES: dict[str, CountryLocale] = {
    "US": CountryLocale("US", "us", "en", "English", "price", "datasheet specifications", "replacement equivalent", "buyers distributors"),
    "UK": CountryLocale("UK", "gb", "en", "English", "price", "datasheet specifications", "replacement equivalent", "buyers distributors"),
    "GB": CountryLocale("GB", "gb", "en", "English", "price", "datasheet specifications", "replacement equivalent", "buyers distributors"),
    "CA": CountryLocale("CA", "ca", "en", "English", "price", "datasheet specifications", "replacement equivalent", "buyers distributors"),
    "AU": CountryLocale("AU", "au", "en", "English", "price", "datasheet specifications", "replacement equivalent", "buyers distributors"),
    "IN": CountryLocale("IN", "in", "en", "English", "price", "datasheet specifications", "replacement equivalent", "buyers dealers"),
    "SG": CountryLocale("SG", "sg", "en", "English", "price", "datasheet specifications", "replacement equivalent", "buyers distributors"),
    "AE": CountryLocale("AE", "ae", "en", "English", "price", "datasheet specifications", "replacement equivalent", "buyers distributors"),
    "DE": CountryLocale("DE", "de", "de", "German", "Preis kaufen", "Datenblatt Spezifikation", "Ersatz Äquivalent", "Käufer Händler"),
    "AT": CountryLocale("AT", "at", "de", "German", "Preis kaufen", "Datenblatt Spezifikation", "Ersatz Äquivalent", "Käufer Händler"),
    "CH": CountryLocale("CH", "ch", "de", "German", "Preis kaufen", "Datenblatt Spezifikation", "Ersatz Äquivalent", "Käufer Händler"),
    "FR": CountryLocale("FR", "fr", "fr", "French", "prix acheter", "fiche technique", "équivalent remplacement", "acheteurs distributeurs"),
    "ES": CountryLocale("ES", "es", "es", "Spanish", "precio comprar", "hoja técnica", "reemplazo equivalente", "compradores distribuidores"),
    "MX": CountryLocale("MX", "mx", "es", "Spanish", "precio comprar", "hoja técnica", "reemplazo equivalente", "compradores distribuidores"),
    "IT": CountryLocale("IT", "it", "it", "Italian", "prezzo acquista", "scheda tecnica", "equivalente ricambio", "acquirenti distributori"),
    "NL": CountryLocale("NL", "nl", "nl", "Dutch", "prijs kopen", "datasheet specificaties", "vervanging equivalent", "inkopers distributeurs"),
    "BE": CountryLocale("BE", "be", "fr", "French", "prix acheter", "fiche technique", "équivalent remplacement", "acheteurs distributeurs"),
    "SE": CountryLocale("SE", "se", "sv", "Swedish", "pris köpa", "datablad specifikationer", "ersättning ekvivalent", "köpare distributörer"),
    "NO": CountryLocale("NO", "no", "no", "Norwegian", "pris kjøp", "datablad spesifikasjoner", "erstatning ekvivalent", "kjøpere distributører"),
    "DK": CountryLocale("DK", "dk", "da", "Danish", "pris køb", "datablad specifikationer", "erstatning ækvivalent", "købere distributører"),
    "PL": CountryLocale("PL", "pl", "pl", "Polish", "cena kup", "karta katalogowa", "zamiennik odpowiednik", "kupujący dystrybutorzy"),
    "CZ": CountryLocale("CZ", "cz", "cs", "Czech", "cena koupit", "katalogový list", "náhrada ekvivalent", "kupující distributoři"),
    "PT": CountryLocale("PT", "pt", "pt", "Portuguese", "preço comprar", "ficha técnica", "substituto equivalente", "compradores distribuidores"),
    "BR": CountryLocale("BR", "br", "pt", "Portuguese", "preço comprar", "ficha técnica", "substituto equivalente", "compradores distribuidores"),
    "JP": CountryLocale("JP", "jp", "ja", "Japanese", "価格 販売", "データシート 仕様", "代替 互換", "買取 調達"),
    "CN": CountryLocale("CN", "cn", "zh-cn", "Chinese", "价格 购买", "规格书 参数", "替代 兼容", "采购 收购"),
    "TW": CountryLocale("TW", "tw", "zh-tw", "Chinese", "價格 購買", "規格書 參數", "替代 相容", "採購 收購"),
    "KR": CountryLocale("KR", "kr", "ko", "Korean", "가격 구매", "데이터시트 사양", "대체 호환", "구매 유통"),
    "TR": CountryLocale("TR", "tr", "tr", "Turkish", "fiyat satın al", "teknik özellikler", "muadil yedek", "alıcı distribütör"),
    "RU": CountryLocale("RU", "ru", "ru", "Russian", "цена купить", "технические характеристики", "аналог замена", "покупатели дистрибьюторы"),
}

# Explicit replacement / cross-reference phrases across multiple languages.
# A candidate part number is only accepted as a replacement when the page quote uses one of these.
REPLACEMENT_PHRASES: tuple[str, ...] = (
    "replaces",
    "replacement for",
    "replacement part",
    "equivalent to",
    "equivalent",
    "supersedes",
    "superseded by",
    "cross-reference",
    "cross reference",
    "cross-ref",
    "interchangeable with",
    "compatible alternative",
    "direct substitute",
    "substitute for",
    "ersatz für",
    "ersatzteil für",
    "entspricht",
    "ersetzt",
    "äquivalent",
    "remplace",
    "remplacement de",
    "équivalent",
    "sostituisce",
    "ricambio per",
    "equivalente",
    "reemplaza",
    "sustituye",
    "substitui",
    "vervangt",
    "ersätter",
    "zamiennik",
    "náhrada",
    "muadili",
    "代替",
    "互換",
    "相当品",
    "替代",
    "兼容",
    "대체",
    "호환",
)


def get_locale(country_code: str) -> CountryLocale:
    """Return locale metadata for any country code, defaulting cleanly to global English if unknown."""
    cc = (country_code or "US").strip().upper()
    if cc in _LOCALES:
        return _LOCALES[cc]
    gl = cc.lower() if len(cc) == 2 and cc.isalpha() else "us"
    return CountryLocale(
        country=cc or "US",
        gl=gl,
        hl="en",
        lang_name="English",
        price_term="price",
        spec_term="datasheet specifications",
        replacement_term="replacement equivalent",
        buyer_term="buyers distributors",
    )


def has_replacement_phrase(text: str) -> bool:
    """Return True if text explicitly states a replacement/equivalent/cross-reference relationship."""
    low = (text or "").lower()
    return any(phrase in low for phrase in REPLACEMENT_PHRASES)

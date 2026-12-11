"""Domain -> ISO2 country. Rules: curated outlet map (publisher HQ country) > ccTLD. Unmapped -> None (reported, never dropped silently).
Choices: reuters.com->GB (Reuters news HQ London), bloomberg/nytimes/cnn->US, aljazeera->QA, dw.com->DE,
france24/rfi->FR, rt.com->RU, xinhua/globaltimes/chinadaily->CN, bbc.com/.co.uk->GB, scmp.com->HK, theguardian.com->GB."""
from collections import Counter
from functools import lru_cache

_CUR = {
 "US": "nytimes.com washingtonpost.com cnn.com foxnews.com nbcnews.com cbsnews.com abcnews.go.com usatoday.com wsj.com bloomberg.com "
       "huffpost.com npr.org politico.com apnews.com latimes.com nypost.com chicagotribune.com time.com forbes.com businessinsider.com "
       "cnbc.com msn.com yahoo.com axios.com theatlantic.com newsweek.com thehill.com vox.com buzzfeed.com bostonglobe.com sfgate.com "
       "seattletimes.com houstonchronicle.com dallasnews.com denverpost.com miamiherald.com startribune.com usnews.com marketwatch.com "
       "salon.com slate.com rollingstone.com variety.com hollywoodreporter.com techcrunch.com wired.com theverge.com cnet.com "
       "foxbusiness.com breitbart.com dailywire.com newsmax.com pbs.org voanews.com medium.com reddit.com",
 "GB": "bbc.com bbc.co.uk theguardian.com telegraph.co.uk independent.co.uk dailymail.co.uk mirror.co.uk thesun.co.uk "
       "express.co.uk reuters.com ft.com economist.com sky.com skynews.com metro.co.uk standard.co.uk thetimes.co.uk "
       "inews.co.uk newscientist.com itv.com channel4.com theconversation.com",
 "QA": "aljazeera.com aljazeera.net",
 "DE": "dw.com spiegel.de bild.de zeit.de faz.net sueddeutsche.de tagesschau.de welt.de focus.de handelsblatt.com",
 "FR": "france24.com rfi.fr lemonde.fr lefigaro.fr liberation.fr afp.com euronews.com",
 "RU": "rt.com sputniknews.com tass.com tass.ru interfax.ru kommersant.ru themoscowtimes.com",
 "CN": "xinhuanet.com xinhua.net globaltimes.cn chinadaily.com.cn cgtn.com people.com.cn",
 "HK": "scmp.com",
 "JP": "japantimes.co.jp nhk.or.jp asahi.com mainichi.jp kyodonews.net nikkei.com",
 "IN": "ndtv.com hindustantimes.com thehindu.com timesofindia.indiatimes.com indiatimes.com indianexpress.com "
       "livemint.com firstpost.com news18.com business-standard.com economictimes.com",
 "CA": "cbc.ca theglobeandmail.com nationalpost.com ctvnews.ca globalnews.ca thestar.com",
 "AU": "abc.net.au smh.com.au theage.com.au news.com.au theaustralian.com.au",
 "SG": "straitstimes.com channelnewsasia.com",
 "AE": "gulfnews.com khaleejtimes.com thenationalnews.com",
 "SA": "arabnews.com alarabiya.net",
 "IL": "haaretz.com timesofisrael.com jpost.com ynetnews.com",
 "IE": "rte.ie irishtimes.com independent.ie",
 "TR": "dailysabah.com hurriyetdailynews.com trtworld.com aa.com.tr",
 "ZA": "news24.com iol.co.za dailymaverick.co.za",
 "NG": "punchng.com vanguardngr.com premiumtimesng.com",
 "KE": "nation.africa",
 "KR": "koreaherald.com koreatimes.co.kr yna.co.kr",
 "PK": "dawn.com geo.tv",
 "NL": "nos.nl dutchnews.nl",
 "ES": "elpais.com elmundo.es",
 "IT": "corriere.it repubblica.it ansa.it",
 "BR": "globo.com folha.uol.com.br",
 "MX": "eluniversal.com.mx milenio.com",
 "AR": "clarin.com lanacion.com.ar",
 "SE": "thelocal.se",
 "CH": "swissinfo.ch",
 "PH": "inquirer.net rappler.com",
 "BD": "thedailystar.net",
 "EG": "ahram.org.eg",
 "UA": "kyivindependent.com pravda.com.ua",
}
MAP = {d: cc for cc, ds in _CUR.items() for d in ds.split()}
# ccTLDs used generically or not a country: ignore
_GENERIC_CC = {"io", "fm", "ai", "me", "tv", "to", "ly", "cc", "ws", "nu", "eu", "co", "ac", "su"}
_CC_SPECIAL = {"uk": "GB"}
NAMES = dict(p.split("=") for p in (
    "US=United States;GB=United Kingdom;QA=Qatar;DE=Germany;FR=France;RU=Russia;CN=China;HK=Hong Kong;JP=Japan;IN=India;"
    "CA=Canada;AU=Australia;SG=Singapore;AE=United Arab Emirates;SA=Saudi Arabia;IL=Israel;IE=Ireland;TR=Turkey;"
    "ZA=South Africa;NG=Nigeria;KE=Kenya;KR=South Korea;PK=Pakistan;NL=Netherlands;ES=Spain;IT=Italy;BR=Brazil;"
    "MX=Mexico;AR=Argentina;SE=Sweden;CH=Switzerland;PH=Philippines;BD=Bangladesh;EG=Egypt;UA=Ukraine;NZ=New Zealand;"
    "PL=Poland;NO=Norway;DK=Denmark;FI=Finland;BE=Belgium;AT=Austria;PT=Portugal;GR=Greece;CZ=Czechia;RO=Romania;"
    "HU=Hungary;ID=Indonesia;MY=Malaysia;TH=Thailand;VN=Vietnam;TW=Taiwan;CL=Chile;CO=Colombia;PE=Peru;GH=Ghana").split(";"))


@lru_cache(maxsize=None)
def country_of(domain):
    """ISO2 code or None. Subdomains resolve via registrable suffix (edition.cnn.com -> cnn.com)."""
    d = (domain or "").strip().lower().rstrip(".")
    labels = d.split(".")
    for i in range(len(labels) - 1):
        if ".".join(labels[i:]) in MAP:
            return MAP[".".join(labels[i:])]
    tld = labels[-1]
    if tld in _CC_SPECIAL and len(labels) > 1:
        return _CC_SPECIAL[tld]
    if len(labels) > 1 and len(tld) == 2 and tld.isalpha() and tld not in _GENERIC_CC:
        return tld.upper()
    return None


def aggregate(rows):
    """rows: iterable of (day, domain, n) -> ({(country, day): n}, Counter{unmapped_domain: n})."""
    agg, unmapped = Counter(), Counter()
    for day, dom, n in rows:
        cc = country_of(dom)
        if cc is None:
            unmapped[dom or ""] += n
        else:
            agg[(cc, day)] += n
    return agg, unmapped


def coverage(domains):
    """(share of domains mapped, list of unmapped) (S3-22)."""
    domains = list(domains)
    un = [d for d in domains if country_of(d) is None]
    return (1 - len(un) / len(domains) if domains else 1.0), un

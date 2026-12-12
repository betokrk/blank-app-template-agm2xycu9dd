"""ANALYTICS do portal — quem entrou, de onde veio, o que abriu.

O que este módulo resolve:

  1. ROBÔ NÃO É VISITA. Nenhuma automação (Googlebot, bingbot, o robô do
     WhatsApp ao montar a prévia de um link, verificador de SEO, monitor de
     disponibilidade, cliente HTTP de linha de comando) entra no número. A
     classificação é feita AQUI, no servidor, olhando a assinatura de quem
     pediu — o navegador não tem como se declarar humano.

  2. USUÁRIO ÚNICO de verdade. Cada navegador recebe um id anônimo e
     aleatório, guardado no armazenamento local. Quando o navegador bloqueia
     o armazenamento, o mesmo aparelho é reconhecido pelo hash do IP (que
     não é guardado, só o hash com sal) somado ao navegador.

  3. ORIGEM. Vem do referrer (o site de onde a pessoa clicou), com os
     buscadores e as redes sociais agrupados, mais utm_source quando o link
     é de campanha.

  4. FILTRO de período, página, origem, aparelho e robô, com o mesmo
     recorte aplicado a todos os números da tela.

Privacidade: não se guarda IP, e-mail nem nome. Do IP fica só o hash.
"""
import hashlib
import os
import re
from datetime import datetime, timedelta

# ---------------------------------------------------------------- robô


# Assinaturas de quem NÃO é pessoa. A lista é de prefixo/substring e roda
# sobre o User-Agent em minúsculas.
ROBOS = (
    "bot", "crawler", "spider", "crawling", "slurp", "archiver",
    "facebookexternalhit", "facebookcatalog", "whatsapp", "telegrambot",
    "linkedinbot", "twitterbot", "slackbot", "discordbot", "embedly",
    "pinterest", "redditbot", "applebot", "bingpreview", "skypeuripreview",
    "google-inspectiontool", "googleother", "google-read-aloud",
    "lighthouse", "pagespeed", "gtmetrix", "pingdom", "uptimerobot",
    "statuscake", "site24x7", "newrelicpinger", "datadog",
    "curl/", "wget/", "python-requests", "python-urllib", "aiohttp",
    "httpx", "axios", "node-fetch", "go-http-client", "java/", "okhttp",
    "apache-httpclient", "libwww-perl", "php/", "guzzle",
    "headlesschrome", "phantomjs", "puppeteer", "playwright", "selenium",
    "scrapy", "mechanize", "httpclient", "postman", "insomnia",
    "ahrefs", "semrush", "mj12bot", "dotbot", "petalbot", "bytespider",
    "yandex", "baiduspider", "sogou", "exabot", "ia_archiver",
    "feedfetcher", "feedburner", "validator", "w3c_", "censys", "shodan",
    "zgrab", "masscan", "nmap", "nikto", "sqlmap",
)

# cliente que se declara robô explicitamente
ROBO_DECLARADO = re.compile(r"bot\b|crawler|spider|slurp", re.I)


def eh_robo(user_agent: str, papel: str = "") -> bool:
    """True quando NÃO é pessoa navegando.

    Critérios, nesta ordem:
      - User-Agent vazio: nenhum navegador de pessoa manda vazio.
      - Assinatura conhecida de robô/cliente HTTP.
      - Documento que não se declara navegador (sem "mozilla").
      - Perfil de administração/editor logado: o dono e a equipe não inflam
        a audiência do portal.
    """
    ua = (user_agent or "").strip()
    if not ua:
        return True
    baixo = ua.lower()
    for marca in ROBOS:
        if marca in baixo:
            return True
    # navegador de pessoa sempre começa com Mozilla; cliente que se diz
    # "curl", "python" etc. já caiu acima. Um UA sem Mozilla é script.
    if "mozilla" not in baixo:
        return True
    # automação que usa navegador de verdade e se identifica
    if ROBO_DECLARADO.search(ua):
        return True
    # equipe logada não conta como audiência
    if papel in ("admin", "superadmin", "editor"):
        return True
    return False


# ---------------------------------------------------------------- origem


BUSCADORES = {
    "google": "Google", "bing": "Bing", "yahoo": "Yahoo", "duckduckgo": "DuckDuckGo",
    "ecosia": "Ecosia", "yandex": "Yandex", "baidu": "Baidu",
    "search.brave": "Brave", "qwant": "Qwant", "ask.com": "Ask",
}
REDES = {
    "facebook": "Facebook", "instagram": "Instagram", "l.facebook": "Facebook",
    "lm.facebook": "Facebook", "m.facebook": "Facebook", "t.co": "X/Twitter",
    "twitter": "X/Twitter", "x.com": "X/Twitter", "whatsapp": "WhatsApp",
    "wa.me": "WhatsApp", "api.whatsapp": "WhatsApp", "web.whatsapp": "WhatsApp",
    "t.me": "Telegram", "telegram": "Telegram", "linkedin": "LinkedIn",
    "youtube": "YouTube", "youtu.be": "YouTube", "tiktok": "TikTok",
    "pinterest": "Pinterest", "reddit": "Reddit", "threads": "Threads",
}


def classificar_origem(referrer: str, utm: str, host_proprio: str) -> str:
    """Nome curto e estável da origem da visita.

    'Direto' é quem digitou o endereço, usou o atalho/app instalado ou veio
    de um lugar que o navegador esconde (WhatsApp no celular costuma não
    mandar referrer; nesse caso a marca do app fica em outra coluna).
    """
    if utm:
        u = utm.strip().lower()[:40]
        if u:
            return "Campanha: " + u
    if not referrer:
        return "Direto"
    try:
        de = re.sub(r"^https?://", "", referrer).split("/")[0].lower()
    except Exception:
        return "Direto"
    if not de:
        return "Direto"
    if host_proprio and (de == host_proprio or de.endswith("." + host_proprio)):
        return "Interno"
    for chave, nome in BUSCADORES.items():
        if chave in de:
            return "Busca: " + nome
    for chave, nome in REDES.items():
        if chave in de:
            return "Rede: " + nome
    return "Site: " + de[:40]


# ---------------------------------------------------------------- aparelho


def classificar_dispositivo(user_agent: str, largura: str = "") -> str:
    ua = (user_agent or "").lower()
    if "ipad" in ua or "tablet" in ua or ("android" in ua and "mobile" not in ua):
        return "tablet"
    if "mobi" in ua or "iphone" in ua or "android" in ua:
        return "celular"
    return "desktop"


def classificar_navegador(user_agent: str) -> str:
    ua = (user_agent or "").lower()
    if "edg/" in ua or "edge/" in ua:
        return "Edge"
    if "opr/" in ua or "opera" in ua:
        return "Opera"
    if "samsungbrowser" in ua:
        return "Samsung"
    if "firefox" in ua:
        return "Firefox"
    if "chrome" in ua or "crios" in ua:
        return "Chrome"
    if "safari" in ua:
        return "Safari"
    return "Outro"


# ---------------------------------------------------------------- sessão


JANELA_SESSAO = timedelta(minutes=30)


def sessao_do_visitante(ultimo_iso: str, agora: datetime) -> bool:
    """A visita continua a mesma sessão? (menos de 30 min de silêncio)"""
    if not ultimo_iso:
        return False
    try:
        ultimo = datetime.fromisoformat(ultimo_iso.replace("Z", "+00:00"))
    except Exception:
        return False
    if ultimo.tzinfo is None:
        return (agora - ultimo) < JANELA_SESSAO
    return (agora.astimezone(ultimo.tzinfo) - ultimo) < JANELA_SESSAO


# ---------------------------------------------------------------- hash do IP


def hash_ip(ip: str, sal: str) -> str:
    """Hash curto do IP, com sal do próprio servidor.

    Serve só para reconhecer o MESMO aparelho quando o navegador bloqueia o
    armazenamento local. Não é reversível e não é guardado em claro.
    """
    if not ip:
        return ""
    return hashlib.sha256((sal + "|" + ip).encode()).hexdigest()[:24]


# ---------------------------------------------------------------- recortes


PERIODOS = {
    "hoje": 1, "7": 7, "30": 30, "90": 90, "365": 365,
}


def intervalo(periodo: str, de: str = "", ate: str = ""):
    """De/até (date) do recorte pedido. Aceita intervalo explícito."""
    hoje = datetime.now().date()
    if de or ate:
        try:
            d0 = datetime.strptime(de, "%Y-%m-%d").date() if de else hoje - timedelta(days=29)
            d1 = datetime.strptime(ate, "%Y-%m-%d").date() if ate else hoje
        except ValueError:
            d0, d1 = hoje - timedelta(days=29), hoje
        if d1 < d0:
            d0, d1 = d1, d0
        return d0, d1
    dias = PERIODOS.get(str(periodo), 30)
    return hoje - timedelta(days=dias - 1), hoje

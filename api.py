#!/usr/bin/env python3
"""
API do Portal Freio do Proprietário.

Princípios:
  - Postgres puro, sem recurso proprietário de provedor.
  - A leitura pública vem de VIEWS (vw_*), nunca de tabela crua.
  - Toda escrita passa por aqui: permissão decidida no servidor, não na tela.
  - Senha guarda hash (pbkdf2), nunca texto.
  - Sessão é token opaco em tabela, com validade.
"""
import json
import os
import re
import secrets
import sys
from datetime import datetime, timedelta
from functools import wraps
from hashlib import pbkdf2_hmac

from flask import Flask, jsonify, request, send_from_directory, g

RAIZ = os.path.dirname(os.path.abspath(__file__))
ESTATICO = os.path.join(RAIZ, "static")

app = Flask(__name__, static_folder=None)
app.config["JSON_SORT_KEYS"] = False

# --------------------------------------------------------------------- banco


def db():
    if "db" not in g:
        import psycopg2
        import psycopg2.extras
        url = os.environ.get("DATABASE_URL")
        if not url:
            raise RuntimeError("DATABASE_URL não definida")
        g.db = psycopg2.connect(url)
        g.db.autocommit = False
    return g.db


@app.teardown_appcontext
def fecha_db(exc):
    con = g.pop("db", None)
    if con is not None:
        con.close()


def consultar(sql, params=(), um=False):
    import psycopg2.extras
    with db().cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(sql, params)
        linhas = cur.fetchall()
        return (linhas[0] if linhas else None) if um else linhas


def executar(sql, params=()):
    """Executa e devolve o cursor AINDA ABERTO (o caller precisa do
    returning). Quem chama usa fetchone() e o cursor é fechado no fim da
    requisição, junto com a conexão."""
    cur = db().cursor()
    cur.execute(sql, params)
    return cur


# --------------------------------------------------------------------- senha


def hash_senha(senha, sal=None):
    sal = sal or secrets.token_hex(16)
    h = pbkdf2_hmac("sha256", senha.encode(), sal.encode(), 200_000).hex()
    return f"pbkdf2${sal}${h}"


def confere_senha(senha, guardado):
    try:
        _, sal, h = guardado.split("$")
    except ValueError:
        return False
    calc = pbkdf2_hmac("sha256", senha.encode(), sal.encode(), 200_000).hex()
    return secrets.compare_digest(calc, h)


# --------------------------------------------------------------------- sessão

PAPEIS_ESCRITA = ("editor", "admin", "superadmin")


def usuario_atual():
    tok = request.headers.get("Authorization", "").replace("Bearer ", "").strip()
    if not tok:
        return None
    linha = consultar(
        """select u.id, u.nome, u.email, u.papel
             from sessao s join usuario u on u.id = s.usuario_id
            where s.token = %s and s.expira_em > now() and u.ativo""",
        (tok,), um=True)
    return linha


def exige(*papeis):
    def deco(fn):
        @wraps(fn)
        def wrapper(*a, **kw):
            u = usuario_atual()
            if not u:
                return jsonify(erro="Entre para continuar."), 401
            if papeis and u["papel"] not in papeis:
                return jsonify(erro="Seu perfil não permite esta ação."), 403
            g.usuario = u
            return fn(*a, **kw)
        return wrapper
    return deco


def auditar(acao, entidade, entidade_id=None, anterior=None, novo=None, motivo=None, fonte=None):
    u = getattr(g, "usuario", None)
    executar(
        """insert into auditoria (usuario_id, usuario_nome, acao, entidade, entidade_id,
                                  anterior, novo, motivo, fonte)
           values (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (u["id"] if u else None, u["nome"] if u else "sistema", acao, entidade,
         str(entidade_id) if entidade_id is not None else None,
         json.dumps(anterior, default=str) if anterior else None,
         json.dumps(novo, default=str) if novo else None, motivo, fonte))


# --------------------------------------------------------------------- saúde


@app.get("/api/saude")
def saude():
    try:
        n = consultar("select count(*) c from animal", um=True)["c"]
        v = consultar("select max(versao) v from schema_version", um=True)["v"]
        # DIAGNÓSTICO DO ANALYTICS: só contagens, nenhum dado de pessoa.
        # Serve para provar, do lado de fora, se a visita está chegando e se
        # está sendo classificada — sem precisar de login no painel.
        vis = {}
        try:
            vis = consultar("""
                select count(*) filter (where not eh_robo)::int as pessoas,
                       count(*) filter (where eh_robo)::int     as robos,
                       count(distinct visitante) filter (where not eh_robo)::int as visitantes,
                       coalesce(to_char(max(quando) at time zone 'America/Sao_Paulo',
                                        'DD/MM HH24:MI'),'-') as ultima
                  from visita_evento""", um=True) or {}
            vis["por_dia"] = consultar("""
                select to_char(dia,'DD/MM') as dia,
                       count(*) filter (where not eh_robo)::int as pessoas,
                       count(distinct visitante) filter (where not eh_robo)::int as visitantes
                  from visita_evento
                 where dia >= current_date - 7
                 group by dia order by dia""")
        except Exception as e:
            vis = {"erro": str(e)[:150]}
        return jsonify(ok=True, animais=n, versao_banco=v, visitas=vis)
    except Exception as e:
        return jsonify(ok=False, erro=str(e)[:200]), 500


# --------------------------------------------------------------------- leitura


@app.get("/api/ciclos")
def ciclos():
    return jsonify(consultar("""
        select c.id, c.nome, c.disponivel, c.documento,
               coalesce(n.conjuntos,0) as conjuntos,
               coalesce(n.habilitados,0) as habilitados,
               coalesce(n.animais,0) as animais,
               coalesce(n.pessoas,0) as pessoas
          from ciclo c
          left join vw_ciclo_numeros n on n.ciclo = c.id
         order by c.id desc"""))


@app.get("/api/categorias")
def categorias():
    return jsonify(consultar("select id, nome, grupo, idade from categoria order by ordem"))


@app.get("/api/ranking")
def ranking():
    ciclo = request.args.get("ciclo", "2026")
    cat = request.args.get("categoria")
    sql = """select * from vw_ranking
             where ciclo = %s and origem <> 'final'"""
    p = [ciclo]
    if cat:
        sql += " and categoria = %s"
        p.append(cat)
    sql += " order by categoria, posicao nulls last, media desc"
    return jsonify(consultar(sql, p))


@app.get("/api/final")
def final():
    ciclo = request.args.get("ciclo", "2026")
    return jsonify({
        "evento": consultar("""
            select e.nome, e.local, e.data_inicio, e.data_fim, e.documento,
                   f.conjuntos_inscritos, f.tem_classificacao
              from evento e left join final f on f.ciclo_id = e.ciclo_id
             where e.tipo='final' and e.ciclo_id = %s""", (ciclo,), um=True),
        "resultados": consultar("""
            select * from vw_ranking
             where ciclo = %s and origem='final'
             order by categoria, posicao nulls last, media desc""", (ciclo,)),
        "comercializados": consultar(
            "select * from vw_comercializados where ciclo = %s order by animal", (ciclo,)),
        "multi": consultar(
            "select * from vw_ginetes_multi where ciclo = %s order by animais desc", (ciclo,)),
    })


@app.get("/api/comparativo")
def comparativo():
    ciclo = request.args.get("ciclo", "2026")
    return jsonify(consultar("""
        select * from vw_comparativo_final where ciclo = %s
        order by categoria, posicao_final nulls last""", (ciclo,)))


@app.get("/api/calendario")
def calendario():
    return jsonify(consultar(
        "select cidade, data, tipo from calendario_prova where data >= current_date order by data"))


@app.get("/api/cavalos")
def cavalos():
    busca = request.args.get("q", "").strip()
    limite = min(int(request.args.get("limite", 50)), 200)
    if busca:
        return jsonify(consultar("""
            select id, nome, registro, rg, sexo, pelagem, criador
              from animal where nome_norm like %s order by nome limit %s""",
            ("%" + re.sub(r"\s+", " ", busca.lower()) + "%", limite)))
    return jsonify(consultar(
        "select id, nome, registro from animal order by nome limit %s", (limite,)))


@app.get("/api/pessoas")
def pessoas():
    busca = request.args.get("q", "").strip()
    limite = min(int(request.args.get("limite", 50)), 200)
    p = "%" + busca.lower() + "%"
    return jsonify(consultar("""
        select id, nome, profissao, cidade, uf from pessoa
         where (%s = '' or nome_norm like %s) order by nome limit %s""",
        (busca, p, limite)))


def _data_iso(v):
    """Data em AAAA-MM-DD, nunca no formato de e-mail (Mon, 30 Nov 2026...).

    O PostgreSQL devolve `date` como objeto de data e o jsonify transformava
    em "Mon, 30 Nov 2026 00:00:00 GMT". O app comparava isso com texto
    (inicio <= '2026-11-30') e a comparação dava falso: banner cadastrado
    com data de início simplesmente NÃO aparecia.
    """
    if v is None:
        return None
    try:
        return v.isoformat()[:10]
    except Exception:
        return str(v)[:10]


@app.get("/api/banners")
def banners():
    # devolve período e métricas; datas SEMPRE em ISO (ver _data_iso)
    linhas = consultar(
        "select id, titulo, texto, link, imagem_url, cor, posicao, inicio, fim, "
        "ativo, impressoes, cliques from vw_banner_ativo")
    for r in linhas:
        r["inicio"] = _data_iso(r.get("inicio"))
        r["fim"] = _data_iso(r.get("fim"))
    return jsonify(linhas)


@app.post("/api/banner/<int:bid>/clique")
def banner_clique(bid):
    executar("update banner set cliques = cliques + 1 where id = %s", (bid,))
    db().commit()
    return jsonify(ok=True)


@app.post("/api/busca")
def busca_log():
    d = request.get_json(silent=True) or {}
    termo = (d.get("termo") or "").strip()[:60]
    if termo:
        executar("insert into busca_log (termo) values (%s)", (termo,))
        db().commit()
    return jsonify(ok=True)


@app.get("/api/config")
def config_publica():
    c = consultar("select logo_url, logo_letra, nome_exibido, foto_hero from config_portal where id=1", um=True)
    return jsonify(c or {})


@app.get("/api/noticias")
def noticias_publicas():
    """Notícias da ABCCC lidas do site oficial.

    A ABCCC não publica RSS, então o servidor lê a página de notícias e
    entrega já tratada (título, data, resumo, link). O cache fica aqui,
    não no navegador: um visitante a mais não vira uma leitura a mais no
    site da Associação. Em falha, devolve o último resultado bom e avisa.
    """
    try:
        import noticias_abccc
        itens, erro = noticias_abccc.noticias(12)
    except Exception as e:
        return jsonify(itens=[], fonte="ABCCC — cavalocrioulo.org.br",
                       erro=f"leitor indisponível ({type(e).__name__})"), 200
    return jsonify(itens=itens, fonte="ABCCC — cavalocrioulo.org.br", erro=erro)


@app.get("/api/noticias/<nid>")
def noticia_completa(nid):
    """A matéria inteira, lida do site da ABCCC para ser lida DENTRO do
    portal. O texto é da Associação: a tela mostra autor, data e o link da
    fonte original. Cache de 6 h por notícia."""
    try:
        import noticias_abccc
        url = (request.args.get("url") or "").strip()
        if url and not re.match(r"^https://(www\.)?cavalocrioulo\.org\.br/", url):
            url = ""
        m, erro = noticias_abccc.materia(nid, url)
    except Exception as e:
        return jsonify(materia=None, erro=f"leitor indisponível ({type(e).__name__})"), 200
    if not m:
        return jsonify(materia=None, erro=erro or "matéria não encontrada",
                       url_original=url or None), 200
    return jsonify(materia=m, erro=None)


@app.put("/api/admin/config")
@exige(*PAPEIS_ESCRITA)
def admin_config_salvar():
    d = request.get_json(silent=True) or {}
    antes = consultar("select * from config_portal where id=1", um=True)
    executar("""
        insert into config_portal (id, logo_url, logo_letra, nome_exibido, foto_hero, atualizado_em)
        values (1,%s,%s,%s,%s, now())
        on conflict (id) do update set
          logo_url = coalesce(excluded.logo_url, config_portal.logo_url),
          logo_letra = coalesce(excluded.logo_letra, config_portal.logo_letra),
          nome_exibido = coalesce(excluded.nome_exibido, config_portal.nome_exibido),
          foto_hero = coalesce(excluded.foto_hero, config_portal.foto_hero),
          atualizado_em = now()""",
        (d.get("logo_url"), d.get("logo_letra"), d.get("nome_exibido"), d.get("foto_hero")))
    auditar("editar", "config_portal", 1, antes, d, "Logo do portal")
    db().commit()
    return jsonify(ok=True)


@app.post("/api/visita")
def visita():
    """Registra UMA visita.

    Toda a decisão do que conta fica no servidor (analytics.py): robô,
    cliente HTTP e a própria equipe logada não entram. O navegador manda o
    id anônimo do visitante e a página; nada de IP, nome ou e-mail vai para
    a tabela.
    """
    import analytics as an

    d = request.get_json(silent=True) or {}
    pagina = re.sub(r"[^a-zA-Z0-9/_-]", "", str(d.get("pagina", "inicio")))[:60] or "inicio"
    ua = request.headers.get("User-Agent", "")
    papel = ""
    try:
        atual = usuario_atual()
        papel = (atual or {}).get("papel") or ""
    except Exception:
        papel = ""

    # ROBÔ NÃO ENTRA NO NÚMERO, mas fica REGISTRADO com a marca.
    # Assim a tela sabe dizer quanto foi descartado ("o Google passou aqui
    # 40 vezes hoje") em vez de mostrar zero para sempre. Todas as consultas
    # de audiência filtram `not eh_robo`.
    robo = an.eh_robo(ua, papel)

    if robo:
        try:
            executar("""
                insert into visita_evento (pagina, origem, dispositivo, navegador,
                                           papel, eh_robo, ua)
                values (%s, %s, %s, %s, %s, true, %s)""",
                     (pagina, (request.headers.get("Referer", "") or "")[:40],
                      an.classificar_dispositivo(ua), an.classificar_navegador(ua),
                      papel or "", ua[:300]))
            db().commit()
        except Exception:
            try:
                db().rollback()
            except Exception:
                pass
        return jsonify(ok=True, contado=False, motivo="robo")

    visitante = re.sub(r"[^A-Za-z0-9_-]", "", str(d.get("visitante") or ""))[:40]
    ip = (request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
          or request.remote_addr or "")
    sal = os.environ.get("ANALYTICS_SAL") or "portal-freio"
    iph = an.hash_ip(ip, sal)

    # mesma pessoa com armazenamento bloqueado: o hash do IP segura a contagem
    if not visitante:
        visitante = "ip-" + iph[:16]

    host_proprio = (request.headers.get("Host", "") or "").split(":")[0].lower()
    origem = an.classificar_origem(
        request.headers.get("Referer", "") or d.get("referrer") or "",
        str(d.get("utm") or ""), host_proprio)

    # sessão: 30 minutos de silêncio abrem outra
    sessao = str(d.get("sessao") or "")[:40]
    agora = datetime.now()
    try:
        ultimo = consultar("""
            select quando from visita_evento
             where visitante = %s order by quando desc limit 1""", (visitante,), um=True)
        iso = ultimo["quando"].isoformat() if ultimo else ""
    except Exception:
        iso = ""
    if not sessao or not an.sessao_do_visitante(iso, agora):
        sessao = secrets.token_hex(8)

    try:
        executar("""
            insert into visita_evento
              (pagina, visitante, sessao, origem, utm, dispositivo, navegador,
               papel, eh_robo, ip_hash, ua)
            values (%s,%s,%s,%s,%s,%s,%s,%s,false,%s,%s)""",
                 (pagina, visitante, sessao, origem, (str(d.get("utm") or "")[:40] or None),
                  an.classificar_dispositivo(ua, str(d.get("largura") or "")),
                  an.classificar_navegador(ua), papel or "visitante", iph, ua[:300]))
        db().commit()
    except Exception as e:
        try:
            db().rollback()
        except Exception:
            pass
        print("[analytics] falhou ao gravar visita:", e, flush=True)
        return jsonify(ok=True, contado=False, motivo="erro"), 200

    return jsonify(ok=True, contado=True, sessao=sessao)


# --------------------------------------------------------------------- login


@app.get("/api/primeiro-acesso")
def primeiro_acesso_estado():
    """Diz se o portal ainda não tem administrador.

    Sem esta rota, o portal publicado ficava sem NENHUM usuário e toda
    gravação ia só para o navegador de quem transcrevia — a ficha era lida,
    dizia "gravada", e não entrava na base nem no ranking.
    """
    r = consultar("""select count(*) as n,
                          count(ultimo_acesso) as entraram,
                          min(email) as email
                     from usuario""", (), um=True)
    if not r or not r["n"]:
        return jsonify(necessario=True, dica=None)
    # dica do login existente: o dono precisa reconhecer a conta para entrar.
    # Só o começo e o domínio, nunca o endereço inteiro.
    try:
        ult = consultar("select max(ultimo_acesso) as u from usuario", (), um=True)
        ultimo = str(ult["u"]) if ult and ult["u"] else None
    except Exception:
        ultimo = None
    mail = (r["email"] or "")
    if "@" in mail:
        usuario, dominio = mail.split("@", 1)
        dica = (usuario[:2] + "*" * max(1, len(usuario) - 2) + "@" + dominio)
    else:
        dica = "***"
    return jsonify(necessario=(not r["entraram"]), dica=dica, ultimo_acesso=ultimo)


@app.post("/api/primeiro-acesso")
def primeiro_acesso_criar():
    """Cria o PRIMEIRO administrador, uma única vez, com o portal vazio.

    Só funciona enquanto não existe nenhum usuário: depois disso, quem cria
    usuário é o painel, com sessão. A senha é escolhida aqui e guardada em
    hash (pbkdf2), nunca em texto.
    """
    d = request.get_json(silent=True) or {}
    nome = (d.get("nome") or "").strip()
    email = (d.get("email") or "").strip().lower()
    senha = d.get("senha") or ""
    if len(nome) < 3:
        return jsonify(erro="Informe o nome."), 400
    if "@" not in email or len(email) < 6:
        return jsonify(erro="E-mail inválido."), 400
    if len(senha) < 6:
        return jsonify(erro="A senha precisa de pelo menos 6 caracteres."), 400
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]{2,}", email):
        return jsonify(erro="E-mail inválido."), 400

    con = db()
    import psycopg2.extras
    with con.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute("""select count(*) as n, count(ultimo_acesso) as entraram
                         from usuario""")
        c = cur.fetchone()
        if c["entraram"]:
            return jsonify(erro="Este portal já tem usuário ativo. Entre com a sua conta."), 409
        if c["n"]:
            # existe usuário criado no boot mas NUNCA usado (sem ultimo_acesso):
            # é o caso do portal publicado com ADMIN_EMAIL/ADMIN_SENHA definidos
            # e ninguém sabendo a senha. Redefine esse primeiro acesso em vez
            # de travar o portal para sempre.
            cur.execute("""update usuario
                              set nome = %s, email = %s, senha_hash = %s,
                                  papel = 'superadmin', ativo = true
                            where id = (select id from usuario order by id limit 1)
                        returning id""", (nome, email, hash_senha(senha)))
            uid = cur.fetchone()["id"]
            con.commit()
            return jsonify(ok=True, id=uid, email=email, redefinido=True)
        cur.execute("""
            insert into usuario (nome, email, senha_hash, papel)
            values (%s,%s,%s,'superadmin') returning id""",
            (nome, email, hash_senha(senha)))
        uid = cur.fetchone()["id"]
    con.commit()
    return jsonify(ok=True, id=uid, email=email)


@app.post("/api/link-sessao")
def link_sessao():
    """Loga uma vez pelo link e devolve o token — para o administrador acertar
    o app de outro aparelho (celular) sem digitar a senha nele.

    O token sai no fragmento (#), que o servidor nunca recebe nem registra.
    Só funciona para conta de escrita (editor/admin/superadmin).
    """
    d = request.get_json(silent=True) or {}
    email = (d.get("email") or "").strip().lower()
    senha = d.get("senha") or ""
    u = consultar("select * from usuario where lower(email) = %s and ativo", (email,), um=True)
    if not u or not confere_senha(senha, u["senha_hash"]):
        return jsonify(erro="E-mail ou senha não conferem."), 401
    if u["papel"] not in PAPEIS_ESCRITA:
        return jsonify(erro="Esta conta não pode gravar na base."), 403
    tok = secrets.token_urlsafe(32)
    executar("insert into sessao (token, usuario_id, expira_em) values (%s,%s,%s)",
             (tok, u["id"], datetime.now() + timedelta(days=7)))
    executar("update usuario set ultimo_acesso = now() where id = %s", (u["id"],))
    db().commit()
    return jsonify(token=tok, usuario={"nome": u["nome"], "papel": u["papel"]})


@app.post("/api/entrar")
def entrar():
    d = request.get_json(silent=True) or {}
    email = (d.get("email") or "").strip().lower()
    senha = d.get("senha") or ""
    u = consultar("select * from usuario where lower(email) = %s and ativo", (email,), um=True)
    if not u or not confere_senha(senha, u["senha_hash"]):
        return jsonify(erro="E-mail ou senha não conferem."), 401
    tok = secrets.token_urlsafe(32)
    executar("insert into sessao (token, usuario_id, expira_em) values (%s,%s,%s)",
             (tok, u["id"], datetime.now() + timedelta(days=7)))
    executar("update usuario set ultimo_acesso = now() where id = %s", (u["id"],))
    db().commit()
    return jsonify(token=tok, usuario={"id": u["id"], "nome": u["nome"], "papel": u["papel"]})


@app.post("/api/sair")
def sair():
    tok = request.headers.get("Authorization", "").replace("Bearer ", "").strip()
    if tok:
        executar("delete from sessao where token = %s", (tok,))
        db().commit()
    return jsonify(ok=True)


@app.get("/api/eu")
def eu():
    return jsonify(usuario=usuario_atual())


# --------------------------------------------------------------------- admin


@app.get("/api/admin/visao")
@exige(*PAPEIS_ESCRITA)
def admin_visao():
    return jsonify({
        "animais": consultar("select count(*) c from animal", um=True)["c"],
        "pessoas": consultar("select count(*) c from pessoa", um=True)["c"],
        "inscricoes": consultar("select count(*) c from inscricao", um=True)["c"],
        "importacoes": consultar(
            "select id, arquivo, formato, linhas, criados, atualizados, rejeitados, criado_em"
            " from importacao order by id desc limit 10"),
        "banners": consultar("select count(*) c from banner", um=True)["c"],
        "auditoria": consultar(
            "select quando, usuario_nome, acao, entidade, motivo from auditoria"
            " order by id desc limit 10"),
    })


# ---------------------------- banners do admin


@app.get("/api/admin/banners")
@exige(*PAPEIS_ESCRITA)
def admin_banners():
    linhas = consultar("select * from banner order by posicao, id")
    for r in linhas:
        r["inicio"] = _data_iso(r.get("inicio"))
        r["fim"] = _data_iso(r.get("fim"))
        r["criado_em"] = str(r.get("criado_em") or "")[:19]
        r["atualizado_em"] = str(r.get("atualizado_em") or "")[:19]
    return jsonify(linhas)


@app.post("/api/admin/banners")
@exige(*PAPEIS_ESCRITA)
def admin_banner_criar():
    d = request.get_json(silent=True) or {}
    if not (d.get("titulo") or "").strip():
        return jsonify(erro="Informe o título."), 400
    # POSIÇÕES: o app oferece sete (as três da home + topo/listas/lateral/rodapé).
    # O servidor só aceitava quatro, então banner na Home 1, 2 ou 3 voltava
    # "Posição inválida" e o banner nunca entrava - era o defeito relatado.
    POSICOES_BANNER = ("home1", "home2", "home3", "topo", "listas", "lateral", "rodape")
    pos = d.get("posicao", "topo")
    if pos not in POSICOES_BANNER:
        return jsonify(erro="Posição inválida."), 400
    try:
        cur = executar("""
            insert into banner (titulo, texto, link, imagem_url, cor, posicao, inicio, fim, ativo)
            values (%s,%s,%s,%s,%s,%s,%s,%s,%s) returning id""",
            (d["titulo"].strip(), d.get("texto"), d.get("link"), d.get("imagem_url"),
             d.get("cor"), pos, d.get("inicio") or None, d.get("fim") or None,
             d.get("ativo", True)))
        novo_id = cur.fetchone()[0]
        auditar("criar", "banner", novo_id, None, d)
        db().commit()
    except Exception as e:
        db().rollback()
        msg = str(e)
        print("[banner] falha ao criar:", msg[:300], flush=True)
        if "banner_posicao_check" in msg:
            return jsonify(erro="A tabela ainda não aceita a posição '" + pos
                                + "'. Falta aplicar a migração db/008 (posições do banner)."), 400
        if "too long" in msg or "exceeds" in msg:
            return jsonify(erro="A imagem é grande demais para o banco. Envie um arquivo menor "
                                "(até 200 KB) ou use um endereço de imagem (URL)."), 400
        return jsonify(erro="Não gravei o banner: " + msg[:200]), 400
    return jsonify(ok=True, id=novo_id)


@app.put("/api/admin/banners/<int:bid>")
@exige(*PAPEIS_ESCRITA)
def admin_banner_editar(bid):
    d = request.get_json(silent=True) or {}
    antes = consultar("select * from banner where id = %s", (bid,), um=True)
    if not antes:
        return jsonify(erro="Banner não encontrado."), 404
    def campo(chave, atual):
        """Usa o que veio; se veio vazio/ausente, MANTÉM o que já estava.

        Antes, editar um banner (inclusive só ligar/desligar) mandava
        inicio/fim vazios e APAGAVA o período. O banner então ficava sem
        prazo, ou saía do ar, sem ninguém ter pedido.
        """
        v = d.get(chave, None)
        if v is None or (isinstance(v, str) and not v.strip()):
            return atual
        return v

    pos_nova = campo("posicao", antes["posicao"])
    if pos_nova not in ("home1", "home2", "home3", "topo", "listas", "lateral", "rodape"):
        pos_nova = antes["posicao"]
    try:
        executar("""update banner set titulo=%s, texto=%s, link=%s, imagem_url=%s, cor=%s,
                    posicao=%s, inicio=%s, fim=%s, ativo=%s, atualizado_em=now()
                    where id=%s""",
                 (campo("titulo", antes["titulo"]), campo("texto", antes["texto"]),
                  campo("link", antes["link"]), campo("imagem_url", antes["imagem_url"]),
                  campo("cor", antes["cor"]), pos_nova,
                  campo("inicio", antes["inicio"]), campo("fim", antes["fim"]),
                  d.get("ativo", antes["ativo"]), bid))
        auditar("editar", "banner", bid, antes, d)
        db().commit()
    except Exception as e:
        db().rollback()
        msg = str(e)
        print("[banner] falha ao editar:", msg[:300], flush=True)
        if "banner_posicao_check" in msg:
            return jsonify(erro="A tabela ainda não aceita a posição '" + str(pos_nova)
                                + "'. Falta aplicar a migração db/008 (posições do banner)."), 400
        if "too long" in msg or "exceeds" in msg:
            return jsonify(erro="A imagem é grande demais para o banco. Envie um arquivo menor "
                                "(até 200 KB) ou use um endereço de imagem (URL)."), 400
        return jsonify(erro="Não gravei o banner: " + msg[:200]), 400
    return jsonify(ok=True)


@app.delete("/api/admin/banners/<int:bid>")
@exige(*PAPEIS_ESCRITA)
def admin_banner_apagar(bid):
    antes = consultar("select * from banner where id = %s", (bid,), um=True)
    if not antes:
        return jsonify(erro="Banner não encontrado."), 404
    executar("delete from banner where id = %s", (bid,))
    auditar("apagar", "banner", bid, antes, None)
    db().commit()
    return jsonify(ok=True)


# ---------------------------- analytics


@app.get("/api/admin/analytics")
@exige(*PAPEIS_ESCRITA)
def admin_analytics():
    """Relatório de audiência, com o MESMO recorte em todos os números.

    Filtros (query string):
      periodo   hoje | 7 | 30 | 90 | 365     (padrão 30)
      de, ate    AAAA-MM-DD (substitui o periodo)
      pagina     uma página específica
      origem     uma origem específica
      aparelho   celular | tablet | desktop
      robos      1 traz TAMBÉM os robôs (padrão: fora)
    """
    import analytics as an

    periodo = request.args.get("periodo", "30")
    de = request.args.get("de", "") or ""
    ate = request.args.get("ate", "") or ""
    d0, d1 = an.intervalo(periodo, de, ate)

    filtros = ["dia between %s and %s"]
    valores = [d0, d1]
    if request.args.get("robos") not in ("1", "true", "sim"):
        filtros.append("not eh_robo")
    for campo in ("pagina", "origem", "dispositivo"):
        # "+" na query é ESPAÇO; sem trocar, o filtro "Busca: Google" chega
        # como "Busca:+Google" e não acha nada.
        v = (request.args.get(campo) or "").replace("+", " ").strip()
        if v:
            filtros.append(f"{campo} = %s")
            valores.append(v)
    onde = " and ".join(filtros)
    V = tuple(valores)

    def q(sql, extra=()):
        return consultar(sql, V + tuple(extra))

    resumo = consultar(f"""
        select count(*)::int                                    as pageviews,
               count(distinct visitante)::int                    as visitantes,
               count(distinct sessao)::int                       as sessoes,
               count(distinct dia)::int                          as dias
          from visita_evento where {onde}""", V, um=True) or {}

    # VISITANTES NOVOS: a primeira visita da pessoa no portal caiu dentro
    # do recorte. O recorte de filtros vale para quem aparece na lista.
    novos = consultar(f"""
        select count(*)::int as n from (
          select visitante from visita_evento
           where {onde} and visitante is not null
             and visitante not in (
               select distinct visitante from visita_evento
                where quando < %s::date and not eh_robo and visitante is not null)
           group by visitante) t""", V + (d0,), um=True) or {}

    serie = q(f"""
        select to_char(dia,'YYYY-MM-DD') as dia, count(*)::int as pageviews,
               count(distinct visitante)::int as visitantes
          from visita_evento where {onde}
         group by dia order by dia""")

    paginas = q(f"""
        select pagina, count(*)::int as pageviews,
               count(distinct visitante)::int as visitantes
          from visita_evento where {onde}
         group by pagina order by pageviews desc limit 40""")

    origens = q(f"""
        select coalesce(nullif(origem,''),'Direto') as origem,
               count(*)::int as pageviews,
               count(distinct visitante)::int as visitantes
          from visita_evento where {onde}
         group by 1 order by visitantes desc limit 40""")

    aparelhos = q(f"""
        select coalesce(dispositivo,'desconhecido') as dispositivo, count(*)::int as pageviews
          from visita_evento where {onde} group by 1 order by pageviews desc""")

    navegadores = q(f"""
        select coalesce(navegador,'Outro') as navegador, count(*)::int as pageviews
          from visita_evento where {onde} group by 1 order by pageviews desc limit 12""")

    # hora do dia (fuso de Brasília) — mostra quando o público entra
    horas = q(f"""
        select extract(hour from (quando at time zone 'America/Sao_Paulo'))::int as hora,
               count(*)::int as pageviews
          from visita_evento where {onde} group by 1 order by 1""")

    # quantos voltaram: visitante com mais de um dia distinto no recorte
    recorrentes = q(f"""
        select count(*)::int as n from (
          select visitante from visita_evento where {onde}
           group by visitante having count(distinct dia) > 1) t""", ())
    rec = (recorrentes[0]["n"] if recorrentes else 0)

    robo_n = consultar("""
        select count(*)::int as n from visita_evento
         where dia between %s and %s and eh_robo""", (d0, d1), um=True) or {}
    # separa por tipo, para a tela explicar o que foi barrado
    robo_tipos = consultar("""
        select case
                 when ua ilike '%%whatsapp%%' then 'WhatsApp (prévia de link)'
                 when ua ilike '%%facebook%%' then 'Facebook (prévia de link)'
                 when ua ilike '%%googlebot%%' or ua ilike '%%google%%' then 'Google'
                 when ua ilike '%%bing%%' then 'Bing'
                 when ua ilike '%%headless%%' or ua ilike '%%puppeteer%%'
                   or ua ilike '%%playwright%%' then 'Teste automatizado'
                 when ua ilike '%%curl%%' or ua ilike '%%python%%'
                   or ua ilike '%%wget%%' or ua ilike '%%http%%' then 'Cliente HTTP / script'
                 else 'Outra automação' end as tipo,
               count(*)::int as n
          from visita_evento
         where dia between %s and %s and eh_robo
         group by 1 order by n desc limit 8""", (d0, d1))

    buscas = consultar("""
        select termo, count(*)::int as n from busca_log
         where dia between %s and %s group by termo order by n desc limit 15""", (d0, d1))

    return jsonify({
        "periodo": {"de": str(d0), "ate": str(d1)},
        "resumo": {
            "pageviews": resumo.get("pageviews", 0),
            "visitantes": resumo.get("visitantes", 0),
            "sessoes": resumo.get("sessoes", 0),
            "novos": novos.get("n", 0),
            "recorrentes": rec,
            "dias": resumo.get("dias", 0),
            "robos_ignorados": robo_n.get("n", 0),
            "robos_tipos": robo_tipos,
            "paginas_por_visita": round(
                (resumo.get("pageviews", 0) or 0) / (resumo.get("sessoes", 0) or 1), 2),
        },
        "serie": serie, "paginas": paginas, "origens": origens,
        "aparelhos": aparelhos, "navegadores": navegadores, "horas": horas,
        "buscas": buscas,
    })


# ---------------------------- importação (Maestro)


@app.post("/api/admin/importar")
@exige(*PAPEIS_ESCRITA)
def admin_importar():
    """Recebe linhas já interpretadas pelo app (CSV lido no navegador ou
    resposta da IA) e grava no banco. Nada entra sem esta chamada, e cada
    linha é validada antes do insert."""
    d = request.get_json(silent=True) or {}
    linhas = d.get("linhas") or []
    modelo = d.get("modelo")
    evento_chave = d.get("evento_chave")
    arquivo = (d.get("arquivo") or "importação")[:120]

    if not linhas:
        return jsonify(erro="Nenhuma linha para importar."), 400

    ev = consultar("select id, ciclo_id from evento where chave = %s", (evento_chave,), um=True)
    if not ev:
        return jsonify(erro="Evento de destino não encontrado."), 400

    criados = atualizados = rejeitados = 0
    erros = []

    fim_cobertura = consultar("select 1 from evento where chave='final-2026'")

    for i, ln in enumerate(linhas):
        try:
            cat = (ln.get("categoria") or "").strip()
            if not consultar("select 1 from categoria where id=%s", (cat,), um=True):
                rejeitados += 1
                erros.append({"linha": i + 2, "motivo": "categoria desconhecida"})
                continue
            nome_animal = (ln.get("cavalo") or "").strip()
            if not nome_animal:
                rejeitados += 1
                erros.append({"linha": i + 2, "motivo": "cavalo vazio"})
                continue

            nome_norm = re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ",
                                                     nome_animal.lower())).strip()
            cur = executar("""
                insert into animal (nome, nome_norm, fonte, selo)
                values (%s,%s,%s,'informado')
                on conflict (nome_norm) do update set atualizado_em = now()
                returning id""", (nome_animal, nome_norm, arquivo))
            animal_id = cur.fetchone()[0]

            pessoa_id = None
            if (ln.get("ginete") or "").strip():
                pn = (ln["ginete"]).strip()
                pnn = re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", pn.lower())).strip()
                cur = executar("""
                    insert into pessoa (nome, nome_norm, fonte, selo)
                    values (%s,%s,%s,'informado')
                    on conflict (nome_norm) do update set atualizado_em = now()
                    returning id""", (pn, pnn, arquivo))
                pessoa_id = cur.fetchone()[0]

            cur = executar("""
                insert into inscricao (evento_id, ciclo_id, categoria_id, animal_id,
                                       pessoa_id, box, status, fonte, selo)
                values (%s,%s,%s,%s,%s,%s,'importado',%s,'informado')
                on conflict (evento_id, categoria_id, animal_id) do update set
                  pessoa_id = coalesce(excluded.pessoa_id, inscricao.pessoa_id),
                  box = coalesce(excluded.box, inscricao.box),
                  atualizado_em = now()
                returning id, (xmax = 0) as novo""",
                (ev["id"], ev["ciclo_id"], cat, animal_id, pessoa_id,
                 ln.get("box"), arquivo))
            ins_id, novo = cur.fetchone()
            if novo:
                criados += 1
            else:
                atualizados += 1

            orig = "final" if evento_chave and "final" in evento_chave else "credenciadora"
            executar("""
                insert into resultado (inscricao_id, evento_id, ciclo_id, categoria_id,
                    posicao, posicao_oficial, media, soma, pontos, pontos_oficiais,
                    habilitado, concluiu, origem, fonte, selo)
                values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'informado')
                on conflict (inscricao_id) do update set
                  posicao = coalesce(excluded.posicao, resultado.posicao),
                  posicao_oficial = coalesce(excluded.posicao_oficial, resultado.posicao_oficial),
                  media = coalesce(excluded.media, resultado.media),
                  soma = coalesce(excluded.soma, resultado.soma),
                  pontos = coalesce(excluded.pontos, resultado.pontos),
                  habilitado = coalesce(excluded.habilitado, resultado.habilitado),
                  atualizado_em = now()""",
                (ins_id, ev["id"], ev["ciclo_id"], cat,
                 ln.get("posicao"), ln.get("posicao"), ln.get("media"), ln.get("soma"),
                 ln.get("pontos"), ln.get("pontos"),
                 (ln["pontos"] >= 12) if ln.get("pontos") is not None else None,
                 ln.get("media") is not None, orig, arquivo))
        except Exception as e:
            db().rollback()
            rejeitados += 1
            erros.append({"linha": i + 2, "motivo": str(e)[:120]})
            continue

    executar("""insert into importacao (arquivo, formato, linhas, criados, atualizados,
                                  rejeitados, usuario_id, evento_id, detalhe)
                values (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
             (arquivo, d.get("formato", "texto"), len(linhas), criados, atualizados,
              rejeitados, g.usuario["id"], ev["id"], json.dumps(erros[:20])))
    auditar("importar", "maestro", None, None,
            {"arquivo": arquivo, "linhas": len(linhas), "criados": criados},
            "Importação pelo painel", arquivo)
    db().commit()
    return jsonify(ok=True, criados=criados, atualizados=atualizados,
                   rejeitados=rejeitados, erros=erros[:20])


@app.get("/api/admin/importacoes")
@exige(*PAPEIS_ESCRITA)
def admin_importacoes():
    return jsonify(consultar("""
        select i.id, i.arquivo, i.formato, i.linhas, i.criados, i.atualizados,
               i.rejeitados, i.status, i.criado_em, u.nome as usuario, e.nome as evento
          from importacao i
          left join usuario u on u.id = i.usuario_id
          left join evento e on e.id = i.evento_id
         order by i.id desc limit 30"""))


# ---------------------------- dados de cadastro (sincroniza o navegador)


@app.get("/api/dados")
def dados_ler():
    """Devolve o pacote de cadastros feitos pela operação.
    A base oficial NÃO vem por aqui: ela vive no site."""
    linhas = consultar("select chave, valor, atualizado_em from dados_app order by chave")
    return jsonify({r["chave"]: r["valor"] for r in linhas})


@app.post("/api/diag")
def diag_gravar():
    """Registra um passo da gravação para diagnóstico.

    Guarda em `dados_app` na chave `diag_log` (a mesma tabela das coleções),
    para não depender de migração nova: migração que não roda deixaria o
    diagnóstico inútil justamente quando ele é necessário.
    """
    d = request.get_json(silent=True) or {}
    linha = {
        "quando": datetime.now().isoformat(timespec="seconds"),
        "origem": (d.get("origem") or "app")[:40],
        "passo": d.get("passo"),
        "dados": {k: v for k, v in d.items() if k not in ("origem", "passo", "quando")},
    }
    try:
        atual = consultar("select valor from dados_app where chave = 'diag_log'", (), um=True)
        lista = atual["valor"] if atual and isinstance(atual["valor"], list) else []
        lista.append(linha)
        lista = lista[-200:]
        executar("""insert into dados_app (chave, valor, atualizado_em)
                    values ('diag_log', %s, now())
                    on conflict (chave) do update
                       set valor = excluded.valor, atualizado_em = now()""",
                 (json.dumps(lista, ensure_ascii=False, default=str),))
        db().commit()
    except Exception as e:
        db().rollback()
        return jsonify(ok=False, erro=str(e)[:200])
    return jsonify(ok=True)


@app.get("/api/diag")
def diag_ler():
    """Últimos passos registrados, do mais novo para o mais antigo."""
    try:
        atual = consultar("select valor from dados_app where chave = 'diag_log'", (), um=True)
        lista = atual["valor"] if atual and isinstance(atual["valor"], list) else []
    except Exception:
        lista = []
    return jsonify(itens=list(reversed(lista))[:80])


@app.get("/api/estado-base")
def estado_base():
    """Tamanho e data de cada coleção da base — só agregado, sem dado de pessoa.

    Serve para saber, de fora, se uma gravação chegou: se o atualizado_em não
    muda depois de alguém clicar em Gravar, a requisição nunca entrou; se
    muda, o problema é na leitura, não na escrita.
    """
    # `valor` pode ser lista (coleção) ou objeto (config): conta só quando é
    # lista, senão o jsonb_array_length estoura e a rota inteira dá 500.
    linhas = consultar("""select chave,
                                 case when jsonb_typeof(valor) = 'array'
                                      then jsonb_array_length(valor) else null end as itens,
                                 atualizado_em
                            from dados_app
                        order by chave""")
    saida = {r["chave"]: {
        "itens": r["itens"],
        "atualizado_em": r["atualizado_em"].isoformat() if r["atualizado_em"] else None
    } for r in linhas}
    # marcador de versão: confere de fora se o merge por id está no ar
    saida["_gravacao"] = {"modo": "merge-por-id", "versao": 2}
    return jsonify(saida)


def _itens(v):
    return v if isinstance(v, list) else None


@app.errorhandler(500)
def erro_500(e):
    """Erro interno responde JSON, nunca página HTML.

    O app trata "veio página em vez de dados" como falha genérica — foi
    assim que um defeito meu nesta rota apareceu como "o servidor devolveu
    uma página em vez dos dados (500)" na tela do ranking. Com JSON, a
    mensagem tem o motivo e o registro fica claro.
    """
    try:
        db().rollback()
    except Exception:
        pass
    return jsonify(erro="Erro interno do servidor. Nada foi gravado; "
                        "tente de novo e, se repetir, me avise com o horário."), 500


@app.errorhandler(400)
def erro_400(e):
    return jsonify(erro="Requisição inválida."), 400


@app.put("/api/admin/dados")
@exige(*PAPEIS_ESCRITA)
def dados_gravar():
    """Grava o pacote de cadastros por MERGE, nunca por substituição.

    O APP ENVIAVA A BASE INTEIRA e o servidor trocava a coleção inteira pelo
    que chegou. Bastava um aparelho com a base velha em memória (aba aberta
    antes da gravação, ou cache local) mandar um PUT para as fichas
    recém-gravadas DESAPARECEREM: aconteceu em 29/11 às 21:28 — 6 fichas
    gravadas e apagadas por um envio com 1262 inscrições, contra 1266 que
    havia no banco.

    Agora cada coleção é fundida por id:
      * o que chega é acrescentado ou atualizado;
      * o que já está no banco e NÃO veio no pacote é mantido;
      * exclusão precisa chegar explícita em `exclusoes` (o app manda).
    Assim nenhum envio parcial apaga o trabalho de outro aparelho.
    """
    d = request.get_json(silent=True) or {}
    colecoes = d.get("colecoes") or {}
    if not isinstance(colecoes, dict):
        return jsonify(erro="Formato inválido."), 400

    exclusoes = d.get("exclusoes") or {}
    apagados = {}
    for tipo, ids in (exclusoes.items() if isinstance(exclusoes, dict) else []):
        if isinstance(ids, list):
            apagados[tipo] = set(str(i) for i in ids)

    # Registra todo envio que chega: o apagamento de 29/11 21:28 veio de um
    # PUT de `salvar()` (nao da fila de fichas) e nao deixou rastro nenhum.
    try:
        quem = (g.get("usuario") or {}).get("email") or "?"
    except Exception:
        quem = "?"
    chegaram = {k: (len(v) if isinstance(v, list) else "obj")
                for k, v in colecoes.items() if k in ("inscricoes", "notas", "resultados")}
    try:
        atual_log = consultar("select valor from dados_app where chave = 'diag_log'", (), um=True)
        log = atual_log["valor"] if atual_log and isinstance(atual_log["valor"], list) else []
        log.append({"quando": datetime.now().isoformat(timespec="seconds"),
                    "origem": "servidor", "passo": "put-recebido",
                    "dados": {"quem": quem, "chegaram": chegaram}})
        executar("""insert into dados_app (chave, valor, atualizado_em)
                    values ('diag_log', %s, now())
                    on conflict (chave) do update set valor = excluded.valor""",
                 (json.dumps(log[-200:], ensure_ascii=False, default=str),))
    except Exception:
        pass

    gravadas = 0
    somados = 0
    for chave, valor in colecoes.items():
        if not re.fullmatch(r"[a-z_]{3,30}", str(chave)):
            continue
        novos = _itens(valor)
        atual = consultar("select valor from dados_app where chave = %s", (chave,), um=True)
        antigo = atual["valor"] if atual else None

        if novos is None:
            # config/exclusoes: objeto pequeno, substitui como antes
            final = valor
            if chave == "exclusoes" and isinstance(valor, dict):
                # EXCLUSÃO ÓRFÃ NÃO VALE: inscrição marcada como excluída cuja
                # prova NÃO está excluída continua na base. Foi o que apagou 4
                # fichas recém-gravadas (ins-imp-1263..1266 na lista, prova
                # Esteio viva). Apagar inscrição de prova viva se faz no painel
                # da inscrição, não na lista de exclusões.
                ev_fora = set(str(x) for x in (valor.get("eventos") or []))
                if ev_fora:
                    # `um=True` devolve UM registro (dict), não uma lista:
                    # iterar sobre ele dava 500 em qualquer gravação.
                    linha = consultar(
                        "select valor from dados_app where chave = 'inscricoes'", (), um=True)
                    vivos = {}
                    for i in (_itens(linha["valor"] if linha else None) or []):
                        vivos[str(i.get("id"))] = str(i.get("eventoId"))
                    antes = len(valor.get("inscricoes") or [])
                    valor = dict(valor)
                    valor["inscricoes"] = [x for x in (valor.get("inscricoes") or [])
                                           if vivos.get(str(x)) in ev_fora
                                           or str(x) not in vivos]
                    final = valor
                    if antes != len(valor["inscricoes"]):
                        print("[dados] exclusoes orfas descartadas:", antes - len(valor["inscricoes"]),
                              flush=True)
        else:
            # MERGE por id, preservando o que não veio no pacote
            mapa = {}
            ordem = []
            for item in (_itens(antigo) or []):
                if item and item.get("id") is not None:
                    k = str(item["id"])
                    if k not in mapa:
                        ordem.append(k)
                    mapa[k] = item
            removidos = apagados.get(chave, set())
            for k in list(mapa.keys()):
                if k in removidos:
                    mapa.pop(k)
                    if k in ordem:
                        ordem.remove(k)
            for item in novos:
                if not item or item.get("id") is None:
                    continue
                k = str(item["id"])
                if k in removidos:
                    continue
                if k not in mapa:
                    ordem.append(k)
                    somados += 1
                mapa[k] = item
            final = [mapa[k] for k in ordem if k in mapa]

        executar("""
            insert into dados_app (chave, valor, atualizado_em)
            values (%s, %s, now())
            on conflict (chave) do update
               set valor = excluded.valor, atualizado_em = now()""",
            (chave, json.dumps(final, ensure_ascii=False, default=str)))
        gravadas += 1
    db().commit()
    return jsonify(ok=True, colecoes=gravadas, acrescentados=somados)


# --------------------------------------------------------------------- estático
#
# SEO: o app é uma página só (SPA) e o servidor devolvia o MESMO HTML para
# toda rota. O Google então via uma única página e não enxergava as abas.
# Aqui o servidor injeta, no HTML, o título, a descrição, o canonical e os
# dados estruturados CERTOS para cada caminho. Nada muda na construção do
# site: o HTML é o mesmo, só com as etiquetas do <head> preenchidas.
#
# Se algo falhar, serve o index.html como está — o site nunca cai por causa
# de SEO.

SITE = "https://proprietario.net"

# dados estruturados que valem para o site inteiro
JSONLD_SITE = {
    "@context": "https://schema.org",
    "@graph": [
        {
            "@type": "WebSite",
            "@id": SITE + "/#site",
            "url": SITE + "/",
            "name": "Freio do Proprietário",
            "alternateName": ["Portal Freio do Proprietário", "Freio do Proprietário - Cavalo Crioulo"],
            "description": "Rankings, provas, resultados, cavalos e ginetes do Freio do Proprietário, "
                           "modalidade do Cavalo Crioulo da ABCCC. Pontuação pelas regras do regulamento.",
            "inLanguage": "pt-BR",
            "publisher": {"@id": SITE + "/#organizacao"}
        },
        {
            "@type": "Organization",
            "@id": SITE + "/#organizacao",
            "name": "Freio do Proprietário",
            "url": SITE + "/",
            "logo": {"@type": "ImageObject", "url": SITE + "/logo-fp-512.png",
                     "width": 512, "height": 512, "caption": "Freio do Proprietário"},
            "image": SITE + "/logo-fp-512.png",
            "sameAs": ["https://www.cavalocrioulo.org.br/"]
        }
    ]
}


def _jsonld(dados):
    return json.dumps(dados, ensure_ascii=False).replace("</", "<" + chr(92) + "/")


def _paginas_seo():
    """Título, descrição e dados estruturados de cada caminho público.

    As palavras que importam para quem procura estão no título e na
    descrição: cavalo crioulo, ABCCC, Freio do Proprietário, Freio de Ouro.
    """
    return {
        "": {
            "titulo": "Freio do Proprietário | Cavalo Crioulo — rankings, provas e resultados",
            "descricao": "Rankings do Freio do Proprietário (Cavalo Crioulo, ABCCC) por ciclo e "
                         "categoria, com provas, resultados, cavalos e ginetes. Pontuação e "
                         "habilitação conforme o regulamento, com a fonte de cada número.",
            "prio": "1.0"
        },
        "/rankings": {
            "titulo": "Rankings do Freio do Proprietário 2027 | Cavalo Crioulo ABCCC",
            "descricao": "Ranking de todas as categorias do Freio do Proprietário — Amador, Master, "
                         "Sênior e Feminina — com pontos, médias e situação de habilitação de cada "
                         "conjunto no ciclo. Cavalo Crioulo, ABCCC.",
            "prio": "0.9"
        },
        "/provas": {
            "titulo": "Provas e calendário do Freio do Proprietário | Cavalo Crioulo",
            "descricao": "Calendário das etapas credenciadoras do Freio do Proprietário: datas, "
                         "cidades e resultados das provas realizadas. Cavalo Crioulo, ABCCC.",
            "prio": "0.8"
        },
        "/credenciadoras": {
            "titulo": "Etapas credenciadoras do Freio do Proprietário | Cavalo Crioulo",
            "descricao": "Todas as etapas credenciadoras do Freio do Proprietário no ciclo: onde "
                         "acontecem, quando e quem pontua para a Final.",
            "prio": "0.7"
        },
        "/final": {
            "titulo": "Final do Freio do Proprietário | Cavalo Crioulo ABCCC",
            "descricao": "Classificação da Final do Freio do Proprietário por categoria, com notas, "
                         "posições e a trajetória de cada conjunto até a decisão.",
            "prio": "0.8"
        },
        "/competidores": {
            "titulo": "Competidores e ginetes do Freio do Proprietário | Cavalo Crioulo",
            "descricao": "Ginetes e competidores do Freio do Proprietário: histórico em provas, "
                         "cavalos montados e desempenho no ciclo.",
            "prio": "0.7"
        },
        "/cavalos": {
            "titulo": "Cavalos Crioulos do Freio do Proprietário | genealogia e resultados",
            "descricao": "Fichas de cavalos crioulos do Freio do Proprietário: genealogia, "
                         "resultados, médias por etapa e histórico em provas.",
            "prio": "0.7"
        },
        "/jurados": {
            "titulo": "Jurados do Freio do Proprietário | Cavalo Crioulo",
            "descricao": "Jurados que atuam nas etapas credenciadoras do Freio do Proprietário.",
            "prio": "0.5"
        },
        "/estatisticas": {
            "titulo": "Estatísticas do Freio do Proprietário | Cavalo Crioulo",
            "descricao": "Números do Freio do Proprietário: provas, inscrições, médias e evolução "
                         "por ciclo e categoria.",
            "prio": "0.6"
        },
        "/como-funciona": {
            "titulo": "Como funciona o Freio do Proprietário | regras e pontuação",
            "descricao": "Etapas, pontuação e habilitação do Freio do Proprietário explicadas a "
                         "partir do regulamento da ABCCC: Tabela 4 do Art. 14 e Art. 15.",
            "prio": "0.6"
        },
        "/noticias": {
            "titulo": "Notícias do Cavalo Crioulo e do Freio do Proprietário",
            "descricao": "Notícias do Cavalo Crioulo, do Freio do Proprietário e das provas da "
                         "ABCCC na Serra Catarinense.",
            "prio": "0.7"
        },
        "/historia": {
            "titulo": "História do Freio do Proprietário | Cavalo Crioulo",
            "descricao": "A história do Freio do Proprietário e da modalidade dentro do Cavalo Crioulo.",
            "prio": "0.5"
        },
        "/sobre": {
            "titulo": "Sobre o portal do Freio do Proprietário | Cavalo Crioulo",
            "descricao": "O que este portal publica, de onde vêm os números e como cada resultado "
                         "é conferido.",
            "prio": "0.5"
        },
        "/classificados": {
            "titulo": "Classificados do Cavalo Crioulo | Freio do Proprietário",
            "descricao": "Classificados de cavalos crioulos e produtos para criadores.",
            "prio": "0.4"
        },
        "/videos": {
            "titulo": "Vídeos do Freio do Proprietário | Cavalo Crioulo",
            "descricao": "Vídeos de provas e finais do Freio do Proprietário no Cavalo Crioulo.",
            "prio": "0.5"
        },
        "/genealogia": {
            "titulo": "Genealogia de cavalos crioulos | Freio do Proprietário",
            "descricao": "Árvore genealógica de cavalos crioulos do Freio do Proprietário.",
            "prio": "0.5"
        }
    }


def _html_com_seo(caminho):
    """Lê o index.html e troca as etiquetas de SEO daquele caminho."""
    arquivo = os.path.join(ESTATICO, "index.html")
    with open(arquivo, encoding="utf-8") as f:
        html = f.read()

    paginas = _paginas_seo()
    dada = paginas.get(caminho) or paginas.get("/" + caminho.strip("/") if caminho else "")
    if not dada:
        # rota de detalhe (prova, cavalo, competidor): título genérico mas correto
        pedaco = caminho.strip("/").split("/")
        tipo = pedaco[0] if pedaco else ""
        nomes = {"prova": "Prova", "cavalo": "Cavalo Crioulo", "competidor": "Competidor",
                 "jurado": "Jurado", "conjunto": "Conjunto", "ciclo": "Ciclo",
                 "busca": "Busca"}
        if tipo in nomes:
            dada = {
                "titulo": nomes[tipo] + " | Freio do Proprietário — Cavalo Crioulo",
                "descricao": nomes[tipo] + " do Freio do Proprietário, modalidade do Cavalo "
                             "Crioulo da ABCCC: resultados, médias e histórico.",
                "prio": "0.6"
            }
        else:
            dada = paginas[""]

    url = SITE + ("/" + caminho.strip("/") if caminho.strip("/") else "/")

    # título e descrição
    html = re.sub(r"<title>.*?</title>", "<title>" + dada["titulo"] + "</title>",
                  html, count=1, flags=re.S)
    html = re.sub(r'<meta name="description" content="[^"]*">',
                  '<meta name="description" content="' + dada["descricao"] + '">',
                  html, count=1)
    html = re.sub(r'<meta property="og:title" content="[^"]*">',
                  '<meta property="og:title" content="' + dada["titulo"] + '">',
                  html, count=1)
    html = re.sub(r'<meta property="og:description" content="[^"]*">',
                  '<meta property="og:description" content="' + dada["descricao"] + '">',
                  html, count=1)
    html = re.sub(r'<meta property="og:url" content="[^"]*">',
                  '<meta property="og:url" content="' + url + '">',
                  html, count=1)
    html = re.sub(r'<meta name="twitter:title" content="[^"]*">',
                  '<meta name="twitter:title" content="' + dada["titulo"] + '">',
                  html, count=1)
    html = re.sub(r'<meta name="twitter:description" content="[^"]*">',
                  '<meta name="twitter:description" content="' + dada["descricao"] + '">',
                  html, count=1)

    bloco = (
        '\n<link rel="canonical" href="' + url + '">'
        '\n<meta name="robots" content="index,follow,max-image-preview:large">'
        '\n<script type="application/ld+json">' + _jsonld(JSONLD_SITE) + '</script>'
        '\n</head>'
    )
    html = html.replace("</head>", bloco, 1)
    return html


@app.get("/")
def raiz():
    try:
        return _html_com_seo(""), 200, {"Content-Type": "text/html; charset=utf-8"}
    except Exception as e:
        print("[seo] falhou na home:", e, flush=True)
        return send_from_directory(ESTATICO, "index.html")


@app.get("/sitemap.xml")
def sitemap_dinamico():
    """Sitemap gerado do banco: inclui as provas, que mudam toda semana."""
    base = ["", "/rankings", "/provas", "/credenciadoras", "/final", "/competidores",
            "/cavalos", "/jurados", "/estatisticas", "/como-funciona", "/noticias",
            "/historia", "/sobre", "/videos", "/genealogia", "/classificados"]
    urls = []
    try:
        # `chave` é o identificador que o app usa na rota /prova/<id>
        for e in consultar("select chave, atualizado_em from evento order by atualizado_em desc limit 400"):
            chave = e["chave"]
            if not chave:
                continue
            urls.append(("/prova/" + str(chave), str(e["atualizado_em"] or "")[:10]))
    except Exception:
        pass
    linhas = ['<?xml version="1.0" encoding="UTF-8"?>',
              '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    for b in base:
        linhas.append("<url><loc>" + SITE + (b or "/") + "</loc>"
                      "<changefreq>" + ("daily" if b in ("", "/rankings", "/provas") else "weekly") + "</changefreq>"
                      "<priority>" + ("1.0" if not b else "0.8") + "</priority></url>")
    for u, quando in urls:
        linhas.append("<url><loc>" + SITE + u + "</loc>"
                      + ("<lastmod>" + quando + "</lastmod>" if quando else "")
                      + "<changefreq>weekly</changefreq><priority>0.6</priority></url>")
    linhas.append("</urlset>")
    return "\n".join(linhas), 200, {"Content-Type": "application/xml; charset=utf-8"}


@app.get("/robots.txt")
def robots_dinamico():
    return ("User-agent: *\nAllow: /\nDisallow: /api/\nDisallow: /admin/\n"
            "Disallow: /admin\n\nSitemap: " + SITE + "/sitemap.xml\n",
            200, {"Content-Type": "text/plain; charset=utf-8"})


@app.get("/<path:arquivo>")
def estatico(arquivo):
    caminho = os.path.join(ESTATICO, arquivo)
    if os.path.isfile(caminho):
        return send_from_directory(ESTATICO, arquivo)
    # rota do app (SPA): mesma página, com o SEO daquele caminho
    try:
        return _html_com_seo(arquivo), 200, {"Content-Type": "text/html; charset=utf-8"}
    except Exception as e:
        print("[seo] falhou em /" + str(arquivo) + ":", e, flush=True)
        return send_from_directory(ESTATICO, "index.html")


def autopreparar():
    """Ao subir no servidor, prepara o banco sozinho (tabelas, dados, admin).
    Assim publicar não exige rodar comando no computador de ninguém."""
    try:
        import iniciar
        iniciar.iniciar()
    except Exception as e:
        print("[api] aviso: preparação automática não concluiu:", e, flush=True)


autopreparar()


if __name__ == "__main__":
    porta = int(os.environ.get("PORT", 8000))
    app.run(host="0.0.0.0", port=porta, debug=False)

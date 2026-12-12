-- ANALYTICS DE VERDADE — usuário único, origem e exclusão de robô
--
-- A tabela antiga (visita_dia) só somava pageviews por página e dia. Com ela
-- era impossível responder "quantas pessoas entraram", "de onde vieram" e
-- não havia como tirar robô do número. Aqui cada visita vira UMA LINHA, com
-- o visitante (id anônimo gerado no navegador), a origem, o aparelho e a
-- marca de robô. Os relatórios saem por consulta, com filtro de período.
--
-- Privacidade: NÃO se guarda IP, e-mail nem nome. Do IP fica só um hash com
-- sal, usado para não contar a mesma pessoa duas vezes quando o navegador
-- bloqueia o armazenamento local. É dado de contagem, não de identificação.

create table if not exists visita_evento (
  id            bigint generated always as identity primary key,
  quando        timestamptz not null default now(),
  dia           date not null default current_date,
  pagina        text not null default 'inicio',
  visitante     text,                       -- id anônimo do navegador
  sessao        text,                       -- id da sessão (30 min)
  origem        text,                       -- host de onde veio (referrer)
  utm           text,                       -- utm_source quando existe
  dispositivo   text,                       -- celular | tablet | desktop
  navegador     text,
  papel         text,                       -- visitante | admin | editor ...
  eh_robo       boolean not null default false,
  ip_hash       text,                       -- só o hash, com sal
  ua            text
);

create index if not exists ix_visita_evento_dia   on visita_evento (dia);
create index if not exists ix_visita_evento_quando on visita_evento (quando);
create index if not exists ix_visita_evento_origem on visita_evento (origem);
create index if not exists ix_visita_evento_bot    on visita_evento (eh_robo);

-- a view antiga passa a ler a tabela nova, para nada ficar contando duas vezes
create or replace view vw_analytics_pagina as
select pagina, count(*) as visitas
from visita_evento
where not eh_robo and dia >= current_date - interval '30 days'
group by pagina
order by visitas desc;

-- Registro de passos do app para diagnóstico de gravação.
-- Só texto técnico (contagens, ids, mensagens de erro), sem dado de pessoa.
create table if not exists diag_app (
  id bigserial primary key,
  origem text not null default 'app',
  texto text not null,
  criado_em timestamptz not null default now()
);
create index if not exists diag_app_criado_idx on diag_app (criado_em desc);
